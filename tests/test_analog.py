"""Analog forecast: k nearest past situations of this station."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.local_weather_forecast.analog import find_analogs
from custom_components.local_weather_forecast.station_log import HourRecord

BASE = datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc)


def _log(days: int, start: datetime = BASE, p_fn=None, rain_fn=None, temp_fn=None) -> list[HourRecord]:
    p_fn = p_fn or (lambda h: 1010.0 + 0.5 * (h % 24))
    out = []
    for h in range(days * 24):
        p = p_fn(h)
        out.append(HourRecord(
            t=(start + timedelta(hours=h)).isoformat(),
            p=p,
            dp3=None if h < 3 else round(p - p_fn(h - 3), 2),
            temp=temp_fn(h) if temp_fn else None,
            rain_mm=rain_fn(h) if rain_fn else None,
        ))
    return out


def _now(records: list[HourRecord], hours_after_start: int) -> HourRecord:
    return next(r for r in records if r.t == (BASE + timedelta(hours=hours_after_start)).isoformat())


class TestFindAnalogs:
    def test_none_when_short_history(self):
        records = _log(20)
        assert find_analogs(records, records[-1]) is None

    def test_identical_situation_predicts_its_future(self):
        # pressure rises 0.5 hPa/h from midnight: at 06:00 the next 6 h bring +3 hPa
        records = _log(60)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        result = find_analogs(records, now)
        assert result is not None
        assert result.n == 30
        assert result.pressure_delta[6] == pytest.approx(3.0, abs=0.01)
        assert result.pressure_delta[3] == pytest.approx(1.5, abs=0.01)

    def test_temperature_delta_from_analogs(self):
        records = _log(60, temp_fn=lambda h: 5.0 + (h % 24) * 0.5)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5, temp=8.0)
        result = find_analogs(records, now)
        assert result.temp_delta[3] == pytest.approx(1.5, abs=0.01)

    def test_rain_none_without_rain_data(self):
        records = _log(60)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now).rain_prob is None

    def test_rain_probability_is_share_of_wet_analogs(self):
        # every second day it rains 10:00-11:00 (the log flags it at 11:00):
        # for the 06:00 analogs that is the forecast hour at lead 4
        records = _log(60, rain_fn=lambda h: 1.0 if (h // 24) % 2 == 0 and h % 24 == 11 else 0.0)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        result = find_analogs(records, now)
        assert set(result.rain_prob) == set(range(1, 25))
        assert result.rain_prob[3] == pytest.approx(0.0, abs=0.01)
        assert result.rain_prob[5] == pytest.approx(0.0, abs=0.01)
        assert 30.0 <= result.rain_prob[4] <= 70.0

    def test_season_window_wraps_new_year(self):
        december = datetime(2025, 12, 1, tzinfo=timezone.utc)
        records = _log(31, start=december)
        now = HourRecord(t=datetime(2026, 1, 5, 6, tzinfo=timezone.utc).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now) is not None

    def test_out_of_season_history_gives_none(self):
        july = datetime(2026, 7, 1, tzinfo=timezone.utc)
        records = _log(40, start=july)
        now = HourRecord(t=datetime(2027, 1, 5, 6, tzinfo=timezone.utc).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now) is None


class TestInterpolateLead:
    def test_linear_between_leads_from_zero(self):
        from custom_components.local_weather_forecast.analog import interpolate_lead

        values = {3: 1.5, 6: 3.0, 12: 3.0, 24: 0.0}
        assert interpolate_lead(values, 1.5) == pytest.approx(0.75)
        assert interpolate_lead(values, 4.5) == pytest.approx(2.25)
        assert interpolate_lead(values, 18) == pytest.approx(1.5)
        assert interpolate_lead(values, 0) is None
        assert interpolate_lead(values, 25) is None
        assert interpolate_lead({}, 3) is None
        assert interpolate_lead({3: 1.0}, 6) is None
