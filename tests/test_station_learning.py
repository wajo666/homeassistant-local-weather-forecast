"""Learning from the station's own sensors: rain probability, wet days, pressure trend."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

import pytest

from custom_components.local_weather_forecast.forecast_calculator import (
    DailyForecastGenerator,
    PressureModel,
)


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


BASE = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)


class TestRainProbabilityLearning:
    def _train(self, v, prob, rained_share, n=200):
        for i in range(n):
            issue = BASE + timedelta(hours=i)
            target = issue + timedelta(hours=3)
            v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 15.0,
                                   "precipitation_probability": prob}], now=issue)
            v.learn_rain("enhanced", target, (i % 100) < rained_share * 100)

    def test_general_value_until_enough_samples(self):
        v = _verifier()
        assert v.rain_probability("enhanced", 3, 60) == 60

    def test_learns_station_frequency(self):
        v = _verifier()
        self._train(v, 60, 0.2)  # forecast 60 %, rained only 20 % of the time
        calibrated = v.rain_probability("enhanced", 3, 60)
        assert 20 <= calibrated < 35
        assert v.rain_probability("enhanced", 3, 10) == 10   # other bins untouched
        assert v.rain_probability("zambretti", 3, 60) == 60  # per model
        summary = v.rain_summary("enhanced")
        assert summary["samples"] == 200 and summary["brier"] is not None

    def test_unjudged_hours_do_not_learn(self):
        v = _verifier()
        for i in range(100):
            issue = BASE + timedelta(hours=i)
            target = issue + timedelta(hours=3)
            v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 1.0,
                                   "precipitation_probability": 80}], now=issue)
            assert v.learn_rain("enhanced", target, None) == 0
        assert v.rain_probability("enhanced", 3, 80) == 80


class TestWetDays:
    def test_frequency_after_two_weeks(self):
        v = _verifier()
        for d in range(13):
            v.learn_wet_day(f"2026-06-{d + 1:02d}", d % 2 == 0)
        assert v.wet_day_frequency() is None
        v.learn_wet_day("2026-06-14", False)
        v.learn_wet_day("2026-06-14", True)  # same day counted once
        assert v.wet_day_frequency() == pytest.approx(7 / 14)


class TestPressurePersistence:
    def test_learns_that_trends_fade(self):
        v = _verifier()
        p = 1015.0
        # Saw-tooth: a 3 h fall of 3 hPa, then 3 h of steady, repeated: the
        # trend continues for 3 h at most, so the 6-12 h persistence is low.
        t = BASE
        for cycle in range(60):
            for h, dp in enumerate([-1.0, -1.0, -1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0]):
                p += dp
                tendency = -3.0 if h in (2, 3) else 3.0 if h in (8, 9) else 0.0
                v.learn_pressure(p, tendency, t)
                t += timedelta(hours=1)
        learned = v.pressure_persistence()
        assert 12 in learned
        factor_12, weight = learned[12]
        assert factor_12 < 0.4 and weight > 0.8

    def test_pressure_model_uses_learned_persistence(self):
        default = PressureModel(1010.0, -4.0)
        learned = PressureModel(1010.0, -4.0)
        learned.persistence = {3: (1.0, 1.0), 6: (0.5, 1.0), 12: (0.25, 1.0), 24: (0.1, 1.0)}
        assert learned.predict(3) == pytest.approx(1010.0 - 4.0, abs=0.01)
        assert learned.predict(12) == pytest.approx(1010.0 - 4.0, abs=0.01)  # 16 hPa × 0.25
        assert learned.predict(12) > default.predict(12)  # less extrapolation
        assert PressureModel(1010.0, -4.0).predict(5) == pytest.approx(default.predict(5))


class TestDaysTwoThreeProbability:
    def _daily(self, prob, wet=None):
        from homeassistant.util import dt as dt_util
        today = dt_util.as_local(dt_util.utcnow()).date()
        start = datetime(today.year, today.month, today.day, tzinfo=dt_util.DEFAULT_TIME_ZONE)
        hourly = [{
            "datetime": (start + timedelta(hours=h)).isoformat(), "condition": "rainy",
            "temperature": 12.0, "humidity": 90.0, "precipitation_probability": prob,
        } for h in range(24, 24 * 3)]
        gen = MagicMock()
        gen.generate.return_value = hourly
        return [d["precipitation_probability"] for d in
                DailyForecastGenerator(gen, wet_day_frequency=wet).generate(days=3)]

    def test_pulled_towards_unknown(self):
        assert self._daily(95) == [88, 82]  # 50 + 45 × 0.85 / × 0.7

    def test_pulled_towards_station_climate(self):
        assert self._daily(95, wet=0.2) == [84, 72]


class TestWeatherEntityRainTracking:
    @staticmethod
    def _entity(rate, temperature=12.0, heated=None):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        class Ent(LocalWeatherForecastWeather):
            native_temperature = temperature

        ent = Ent.__new__(Ent)
        ent._wet_hours = set()
        config = {"rain_rate_sensor": "sensor.rain", "rain_gauge_heated": heated}
        ent._get_config = config.get
        ent._read_float_state = lambda eid, default=None: rate
        ent._current_rain_rate = lambda: rate or 0.0
        return ent

    def test_wet_hour_is_remembered(self):
        ent = self._entity(1.2)
        now = datetime(2026, 6, 1, 14, 25, tzinfo=timezone.utc)
        ent._note_rain(now)
        assert ent._hour_wet(now.replace(minute=0)) is True
        assert ent._hour_wet(now.replace(hour=13, minute=0)) is False

    def test_cold_hours_not_judged(self):
        ent = self._entity(0.0, temperature=1.0)
        assert ent._hour_wet(datetime(2026, 1, 1, 5, tzinfo=timezone.utc)) is None

    def test_heated_gauge_judges_cold_hours(self):
        ent = self._entity(0.8, temperature=-3.0, heated=True)
        now = datetime(2026, 1, 1, 5, 20, tzinfo=timezone.utc)
        ent._note_rain(now)
        assert ent._hour_wet(now.replace(minute=0)) is True
        assert ent._hour_wet(now.replace(hour=4, minute=0)) is False

    def test_unheated_is_the_default(self):
        ent = self._entity(0.0, temperature=1.0, heated=False)
        assert ent._hour_wet(datetime(2026, 1, 1, 5, tzinfo=timezone.utc)) is None

    def test_unavailable_sensor_not_judged(self):
        ent = self._entity(None)
        assert ent._hour_wet(datetime(2026, 6, 1, 5, tzinfo=timezone.utc)) is None


class TestRainLearningCountsHours:
    """Each verified hour counts once per lead bucket, not once per forecast lead."""

    @staticmethod
    def _run(v, hours, prob, rained):
        """Issue a 24 h forecast every hour and verify every hour (rained(i) -> bool)."""
        for i in range(hours + 24):
            issue = BASE + timedelta(hours=i)
            v.record("enhanced", [
                {"datetime": (issue + timedelta(hours=lead)).isoformat(), "temperature": 15.0,
                 "precipitation_probability": prob(i)}
                for lead in range(1, 25)
            ], now=issue)
            if i >= 24:
                v.learn_rain("enhanced", issue, rained(i))

    def test_correlated_leads_do_not_fill_the_minimum(self):
        # 12 leads of one hour fall into the 13-24 h bucket: 10 dry hours are
        # 10 samples there, not 120, so the bin is not calibrated yet
        v = _verifier()
        self._run(v, 10, lambda i: 60, lambda i: False)
        assert v.rain_probability("enhanced", 18, 60) == 60

    def test_calibrates_after_enough_hours(self):
        v = _verifier()
        self._run(v, 60, lambda i: 60, lambda i: False)
        assert v.rain_probability("enhanced", 18, 60) < 50

    def test_brier_score_is_a_long_average(self):
        # 600 good hours, then 5 wrong ones: the score stays near the long-term value
        v = _verifier()
        self._run(v, 605, lambda i: 10, lambda i: i >= 600 + 24)
        summary = v.rain_summary("enhanced")
        assert summary["brier"] < 0.05
        assert summary["samples"] == 605 * 24

    def test_counts_stored_per_forecast_are_rescaled(self):
        # Stores from before this fix counted every lead: 13-24 h has 12 leads
        v = _verifier()
        v._data = {"models": {"enhanced": {
            "pending": {}, "bias": {}, "last_record": None, "bias_version": 2,
            "pending_rain": {}, "rain": {"13-24|6": {"n": 120.0, "wet": 12.0},
                                         "_all": {"n": 240, "brier": 0.2, "brier_raw": 0.25}},
        }}}
        assert v.rain_probability("enhanced", 18, 60) == 60  # 10 hours: not calibrated
        stat = v._data["models"]["enhanced"]["rain"]["13-24|6"]
        assert stat["n"] == pytest.approx(10.0) and stat["wet"] == pytest.approx(1.0)
        assert v.rain_summary("enhanced")["brier"] == 0.2
