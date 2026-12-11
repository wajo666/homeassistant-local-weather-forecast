"""Fixes from the final review of the analog forecast and rain MOS (3.3.0)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

from custom_components.local_weather_forecast.station_log import HourRecord, StationLog
from custom_components.local_weather_forecast.verification import rain_mos_features

NOW = datetime(2026, 12, 11, 12, 30, tzinfo=timezone.utc)


def _log(stored=None):
    with patch("custom_components.local_weather_forecast.station_log.Store") as store:
        store.return_value.async_delay_save = Mock()
        store.return_value.async_load = AsyncMock(return_value=stored)
        return StationLog(MagicMock(), "e")


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


def _rows(hours, value_fn, key="mean"):
    end = NOW.replace(minute=0)
    return [{"start": (end - timedelta(hours=hours - i)).timestamp(), key: value_fn(i)} for i in range(hours)]


def _patch_stats(result):
    recorder = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda f, *a: f(*a)))
    return (
        patch("custom_components.local_weather_forecast.station_log.get_instance", return_value=recorder),
        patch("custom_components.local_weather_forecast.station_log.statistics_during_period",
              return_value=result),
    )


_HASS = SimpleNamespace(states=SimpleNamespace(get=lambda eid: None))


class TestImportUnits:
    async def test_recorder_converts_units(self):
        """The recorder converts from its own metadata unit; the state may not exist yet."""
        log = _log()
        p1, p2 = _patch_stats({"sensor.p": _rows(3, lambda i: 1013.0)})
        with p1, p2 as stats:
            await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p"}, now=NOW, pressure_type="relative", elevation=0.0,
            )
        units = stats.call_args[0][5]
        assert units == {"pressure": "hPa", "temperature": "°C", "speed": "m/s"}

    async def test_out_of_range_rows_dropped(self):
        """Unconvertible statistics (e.g. inHg stored without unit class) are not stored."""
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _rows(3, lambda i: [29.9, 1013.0, 1013.5][i]),
            "sensor.t": _rows(3, lambda i: [10.0, 500.0, 11.0][i]),
        })
        with p1, p2:
            n = await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p", "temperature": "sensor.t"},
                now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert n == 2
        assert [r.temp for r in log.records()] == [None, 11.0]

    async def test_import_next_to_newer_live_record_is_fast(self):
        """Older imported rows next to a newer live record: one sort, not one per row."""
        log = _log()
        log.record(HourRecord(t=(NOW + timedelta(hours=1)).replace(minute=0).isoformat(), p=1010.0))
        p1, p2 = _patch_stats({"sensor.p": _rows(6000, lambda i: 1000.0 + (i % 30))})
        start = time.perf_counter()
        with p1, p2:
            n = await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p"}, now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert time.perf_counter() - start < 1.0
        assert n == 6000
        records = log.records()
        assert records == sorted(records, key=lambda r: r.t)
        assert log.get(records[100].t) is records[100]


class TestNaiveTimestamps:
    async def test_naive_stored_records_rejected(self):
        log = _log({"records": [
            ["2026-06-01T00:00:00", 1013.0, None, None, None, None, None, None, None],
            ["2026-06-01T01:00:00+00:00", 1013.0, None, None, None, None, None, None, None],
        ]})
        await log.async_load()
        assert [r.t for r in log.records()] == ["2026-06-01T01:00:00+00:00"]


class TestHourlyCountsHours:
    def test_analog_counts_verified_hours_not_pairs(self):
        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
        pending = [(target.isoformat(), 6, 12.0, 10.0, 80.0, 20.0)]
        for i in range(6):
            v.record_analog(pending, now=issue - timedelta(hours=i))
        assert v.verify_analog(10.0, now=target) == 6
        assert v.verify_analog_rain(target, False) == 6
        summary = v.analog_summary()
        assert summary["temperature_samples"] == 1
        assert summary["rain_samples"] == 1

    def test_mos_counts_verified_hours_not_entries(self):
        v = _verifier()
        target = datetime(2026, 6, 2, 12, tzinfo=timezone.utc)
        for lead in range(13, 25):
            v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 15.0,
                                   "precipitation_probability": 40}],
                     now=target - timedelta(hours=lead), mos_inputs={"dp3": -2.0})
        v.learn_rain("enhanced", target, True)
        assert v.rain_mos_summary("enhanced")["samples"] == 1


class TestMosPrecision:
    def test_tiny_updates_are_not_rounded_away(self):
        v = _verifier()
        features = rain_mos_features(50.0, 0.0003, None, None, None, None, None)  # dp3/3 = 1e-4
        v.learn_rain_mos(3, features, True, baseline_prob=50.0)
        stat = v._model("enhanced")["mos"]["1-3"]
        assert stat["w"][2] != 0.0


class TestAnalogGuard:
    def _weather(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
        w.hass = SimpleNamespace(data={}, config=SimpleNamespace(latitude=48.0, language="en"),
                                 config_entries=SimpleNamespace(async_entries=lambda domain: []))
        w._entry = SimpleNamespace(entry_id="e", data={}, options={})
        w._verifier = Mock()
        w._verifier.verify.return_value = 0
        w._analog = "stale"
        return w

    async def test_analog_error_does_not_stop_learning(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = self._weather()
        gen = SimpleNamespace(analog_pairs=[])
        with patch.object(LocalWeatherForecastWeather, "native_temperature", new_callable=PropertyMock, return_value=10.0), \
             patch.object(LocalWeatherForecastWeather, "_async_refresh_station_climate", AsyncMock()), \
             patch.object(LocalWeatherForecastWeather, "_learn_from_station", Mock()), \
             patch.object(LocalWeatherForecastWeather, "_async_update_analog", AsyncMock(side_effect=TypeError("boom"))), \
             patch.object(LocalWeatherForecastWeather, "_generate_hourly_with_generator", return_value=([{"x": 1}], gen)), \
             patch.object(LocalWeatherForecastWeather, "_mos_inputs", return_value=None):
            await w._async_hourly_verification()
        w._verifier.record.assert_called_once()
        assert w._analog is None


class TestAnalogAfterStart:
    async def test_analog_ready_right_after_start(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = TestAnalogGuard._weather(None)
        w._analog = None
        rec = HourRecord(t=NOW.replace(minute=0).isoformat(), p=1013.0)
        w._station_log = SimpleNamespace(records=lambda: ["r"])
        w.hass.async_add_executor_job = AsyncMock(return_value="analog")
        with patch.object(LocalWeatherForecastWeather, "_station_hour_record", return_value=rec):
            await w._async_initial_analog(NOW)
        assert w._analog == "analog"
        w.hass.async_add_executor_job.assert_awaited_once()
