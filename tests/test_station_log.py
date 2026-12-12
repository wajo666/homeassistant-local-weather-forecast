"""Hourly station log (analog forecast input) and its import from recorder statistics."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from custom_components.local_weather_forecast.station_log import (
    MAX_RECORDS,
    HourRecord,
    StationLog,
)

BASE = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)


def _log(stored=None):
    with patch("custom_components.local_weather_forecast.station_log.Store") as store:
        store.return_value.async_delay_save = Mock()
        store.return_value.async_load = AsyncMock(return_value=stored)
        log = StationLog(MagicMock(), "e")
    return log


def _rec(hours: int, p: float = 1013.0, **kw) -> HourRecord:
    return HourRecord(t=(BASE + timedelta(hours=hours)).isoformat(), p=p, **kw)


class TestStationLog:
    def test_record_same_hour_once(self):
        log = _log()
        assert log.record(_rec(0, 1013.0)) is True
        assert log.record(_rec(0, 1020.0)) is False
        assert len(log.records()) == 1
        assert log.records()[0].p == 1013.0

    def test_cap_two_years(self):
        log = _log()
        for h in range(MAX_RECORDS + 80):
            log.record(_rec(h))
        records = log.records()
        assert MAX_RECORDS == 17520
        assert len(records) == MAX_RECORDS
        assert records[0].t == (BASE + timedelta(hours=80)).isoformat()

    def test_rain_none_without_sensor(self):
        rec = _rec(0)
        assert rec.rain_mm is None

    def test_days_counts_calendar_days(self):
        log = _log()
        for h in range(49):
            log.record(_rec(h))
        assert log.days() == 3

    def test_get_by_hour(self):
        log = _log()
        log.record(_rec(5, 1001.0))
        assert log.get((BASE + timedelta(hours=5)).isoformat()).p == 1001.0
        assert log.get(BASE.isoformat()) is None

    async def test_roundtrip_store(self):
        log = _log()
        log.record(_rec(0, 1013.0, dp3=-1.2, temp=12.5, rh=80.0, wd=200.0, ws=3.0, rain_mm=1.0, cloud=60.0))
        saved = log._store.async_delay_save.call_args[0][0]()
        log2 = _log(saved)
        await log2.async_load()
        assert log2.records() == log.records()

    async def test_load_ignores_garbage(self):
        log = _log({"records": [["bad"], None, 5]})
        await log.async_load()
        assert log.records() == []


# ---------------------------------------------------------------------------
# Import from recorder statistics
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 11, 12, 30, tzinfo=timezone.utc)


def _stats_rows(hours: int, value_fn, key="mean"):
    end = NOW.replace(minute=0)
    return [
        {"start": (end - timedelta(hours=hours - i)).timestamp(), key: value_fn(i)}
        for i in range(hours)
    ]


def _hass(units: dict[str, str]):
    return SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: SimpleNamespace(attributes={"unit_of_measurement": units[eid]})
            if eid in units else None
        ),
    )


def _patch_stats(result):
    recorder = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda f, *a: f(*a)))
    return (
        patch("custom_components.local_weather_forecast.station_log.get_instance", return_value=recorder),
        patch("custom_components.local_weather_forecast.station_log.statistics_during_period",
              return_value=result),
    )


class TestImportStatistics:
    async def test_import_pressure_only(self):
        log = _log()
        rows = _stats_rows(48, lambda i: 1000.0 + i * 0.5)
        p1, p2 = _patch_stats({"sensor.p": rows})
        with p1, p2:
            n = await log.async_import_statistics(
                _hass({"sensor.p": "hPa"}), {"pressure": "sensor.p", "temperature": None},
                now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert n == 48
        records = log.records()
        assert records[0].temp is None and records[0].rain_mm is None
        assert records[-1].p == pytest.approx(1023.5)
        # 3-hour tendency from the hourly means
        assert records[-1].dp3 == pytest.approx(1.5)
        assert records[0].dp3 is None
        # the hour ending at the statistics hour's end
        assert records[-1].t == NOW.replace(minute=0).isoformat()

    async def test_import_converts_station_pressure(self):
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _stats_rows(3, lambda i: 980.0),
            "sensor.t": _stats_rows(3, lambda i: 10.0),
        })
        with p1, p2:
            await log.async_import_statistics(
                _hass({"sensor.p": "hPa", "sensor.t": "°C"}),
                {"pressure": "sensor.p", "temperature": "sensor.t"},
                now=NOW, pressure_type="absolute", elevation=300.0,
            )
        assert log.records()[0].p > 1010.0
        assert log.records()[0].temp == 10.0

    async def test_import_skips_missing(self):
        log = _log()
        p1, p2 = _patch_stats({})
        with p1, p2:
            n = await log.async_import_statistics(
                _hass({}), {"pressure": "sensor.p"}, now=NOW,
                pressure_type="relative", elevation=0.0,
            )
        assert n == 0
        assert log.records() == []

    async def test_import_recorder_error_is_not_raised(self):
        log = _log()
        with patch("custom_components.local_weather_forecast.station_log.get_instance",
                   side_effect=KeyError("recorder")):
            n = await log.async_import_statistics(
                _hass({}), {"pressure": "sensor.p"}, now=NOW,
                pressure_type="relative", elevation=0.0,
            )
        assert n == 0

    async def test_wind_direction_not_imported(self):
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _stats_rows(2, lambda i: 1013.0),
            "sensor.wd": _stats_rows(2, lambda i: 180.0),
        })
        with p1, p2 as stats:
            await log.async_import_statistics(
                _hass({"sensor.p": "hPa", "sensor.wd": "°"}),
                {"pressure": "sensor.p", "wind_direction": "sensor.wd"},
                now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert all(r.wd is None for r in log.records())
        assert "sensor.wd" not in stats.call_args[0][3]

    async def test_import_rain_flag_from_rate_max(self):
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _stats_rows(3, lambda i: 1013.0),
            "sensor.t": _stats_rows(3, lambda i: 10.0 if i < 2 else 0.0),
            "sensor.r": _stats_rows(3, lambda i: [0.0, 2.0, 1.0][i], key="max"),
        })
        with p1, p2:
            await log.async_import_statistics(
                _hass({"sensor.p": "hPa", "sensor.t": "°C", "sensor.r": "mm/h"}),
                {"pressure": "sensor.p", "temperature": "sensor.t", "rain_rate": "sensor.r"},
                now=NOW, pressure_type="relative", elevation=0.0,
            )
        # dry, wet, and a cold hour an unheated gauge cannot judge
        assert [r.rain_mm for r in log.records()] == [0.0, 1.0, None]

    async def test_import_heated_gauge_keeps_cold_hours(self):
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _stats_rows(3, lambda i: 1013.0),
            "sensor.t": _stats_rows(3, lambda i: 10.0 if i < 2 else 0.0),
            "sensor.r": _stats_rows(3, lambda i: [0.0, 2.0, 1.0][i], key="max"),
        })
        with p1, p2:
            await log.async_import_statistics(
                _hass({"sensor.p": "hPa", "sensor.t": "°C", "sensor.r": "mm/h"}),
                {"pressure": "sensor.p", "temperature": "sensor.t", "rain_rate": "sensor.r"},
                now=NOW, pressure_type="relative", elevation=0.0, heated_gauge=True,
            )
        assert [r.rain_mm for r in log.records()] == [0.0, 1.0, 1.0]
