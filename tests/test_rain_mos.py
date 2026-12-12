"""MOS: online logistic regression for the precipitation probability."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from custom_components.local_weather_forecast.verification import (
    MOS_MIN_SAMPLES,
    rain_mos_features,
)


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


def _f(dp3, raw=50.0):
    return rain_mos_features(raw, dp3, None, None, None, None, None)


class TestFeatures:
    def test_full_inputs(self):
        f = rain_mos_features(50.0, -3.0, 90.0, 12.0, 7.0, 90.0, 50.0)
        assert len(f) == 13
        assert f[0] == 1.0
        assert f[1] == pytest.approx(0.0)  # logit(0.5)
        assert f[2] == pytest.approx(-1.0)  # dp3 / 3
        assert f[3] == pytest.approx(1.0)  # (rh - 75) / 15
        assert f[4] == pytest.approx(1.0)  # (temp - dewpoint) / 5
        assert f[5] == pytest.approx(1.0) and f[6] == pytest.approx(0.0, abs=1e-9)  # sin, cos of 90°
        assert f[7] == pytest.approx(0.5)
        assert f[8:] == [1.0, 1.0, 1.0, 1.0, 1.0]

    def test_missing_inputs_use_indicators(self):
        f = rain_mos_features(50.0, None, None, 12.0, None, None, None)
        assert f[2:8] == [0.0] * 6
        assert f[8:] == [0.0] * 5

    def test_probability_is_clipped(self):
        assert rain_mos_features(0.0, None, None, None, None, None, None)[1] == pytest.approx(-3.8918, abs=1e-3)
        assert rain_mos_features(100.0, None, None, None, None, None, None)[1] == pytest.approx(3.8918, abs=1e-3)


class TestMosLearning:
    def test_mos_inactive_until_200(self):
        v = _verifier()
        for _ in range(MOS_MIN_SAMPLES - 1):
            v.learn_rain_mos(3, _f(-4.0), True, baseline_prob=50.0)
        assert MOS_MIN_SAMPLES == 200
        assert v.rain_mos_probability(3, _f(-4.0)) is None

    def test_mos_learns_separable_signal(self):
        v = _verifier()
        rng = random.Random(1)
        for _ in range(2000):
            dp3 = rng.uniform(-6.0, 4.0)
            v.learn_rain_mos(3, _f(dp3), dp3 < -3.0, baseline_prob=50.0)
        # plain SGD (step 0.02) is still smoothing the edge 1 hPa past it
        assert v.rain_mos_probability(3, _f(-5.0)) > 80
        assert v.rain_mos_probability(3, _f(-4.0)) > 60
        assert v.rain_mos_probability(3, _f(2.0)) < 20

    def test_mos_stays_off_when_not_better(self):
        v = _verifier()
        rng = random.Random(2)
        for _ in range(600):
            dp3 = rng.uniform(-6.0, 4.0)
            rained = dp3 < -3.0
            # a perfect baseline cannot be beaten
            v.learn_rain_mos(3, _f(dp3), rained, baseline_prob=100.0 if rained else 0.0)
        assert v.rain_mos_probability(3, _f(-4.0)) is None

    def test_lead_buckets_learn_separately(self):
        v = _verifier()
        rng = random.Random(3)
        for _ in range(2000):
            dp3 = rng.uniform(-6.0, 4.0)
            v.learn_rain_mos(3, _f(dp3), dp3 < -3.0, baseline_prob=50.0)
        assert v.rain_mos_probability(20, _f(-4.0)) is None
        assert v.rain_mos_probability(30, _f(-4.0)) is None

    def test_learn_rain_feeds_mos_from_recorded_features(self):
        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = issue + timedelta(hours=3)
        v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 15.0,
                               "precipitation_probability": 40}],
                 now=issue, mos_inputs={"dp3": -2.0, "rh": 80.0, "temp": 12.0,
                                        "dewpoint": 9.0, "wd": 200.0, "cloud": None})
        v.learn_rain("enhanced", target, True)
        assert v.rain_mos_summary("enhanced")["samples"] == 1

    def test_mos_never_without_rain_sensor(self):
        """No rain judged (no sensor) -> nothing learned."""
        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = issue + timedelta(hours=3)
        v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 15.0,
                               "precipitation_probability": 40}],
                 now=issue, mos_inputs={"dp3": -2.0})
        v.learn_rain("enhanced", target, None)
        assert v.rain_mos_summary("enhanced")["samples"] == 0


# ---------------------------------------------------------------------------
# C2: the weather entity uses MOS when it is active
# ---------------------------------------------------------------------------


def _weather(data):
    from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

    w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
    w.hass = SimpleNamespace(data={}, config=SimpleNamespace(latitude=48.0, language="en"),
                             config_entries=SimpleNamespace(async_entries=lambda domain: []))
    w._entry = SimpleNamespace(entry_id="e", data=data, options={})
    w._verifier = _verifier()
    return w


class TestWeatherMos:
    def test_correction_prefers_active_mos(self):
        w = _weather({"rain_rate_sensor": "sensor.r"})
        w._verifier.rain_mos_probability = Mock(return_value=77.0)
        w._verifier.rain_probability = Mock(return_value=33.0)
        correction = w._rain_probability_correction("enhanced", {"dp3": -4.0})
        assert correction(3, 50.0) == 77.0

    def test_correction_falls_back_to_bins(self):
        w = _weather({"rain_rate_sensor": "sensor.r"})
        w._verifier.rain_mos_probability = Mock(return_value=None)
        w._verifier.rain_probability = Mock(return_value=33.0)
        correction = w._rain_probability_correction("enhanced", {"dp3": -4.0})
        assert correction(3, 50.0) == 33.0

    def test_mos_disabled_uses_bins(self):
        w = _weather({"rain_rate_sensor": "sensor.r", "enable_rain_mos": False})
        w._verifier.rain_mos_probability = Mock(return_value=77.0)
        w._verifier.rain_probability = Mock(return_value=33.0)
        assert w._rain_probability_correction("enhanced", {"dp3": -4.0})(3, 50.0) == 33.0
        assert w._mos_inputs() is None

    def test_no_correction_without_rain_sensor(self):
        w = _weather({})
        assert w._rain_probability_correction("enhanced", {"dp3": -4.0}) is None

    def test_attributes_present(self):
        w = _weather({"rain_rate_sensor": "sensor.r"})
        attrs = w._rain_mos_attributes("enhanced")
        assert attrs == {"rain_mos_samples": 0, "rain_mos_brier": None, "rain_mos_active": False}

    def test_attributes_absent_without_rain_sensor(self):
        assert _weather({})._rain_mos_attributes("enhanced") == {}


class TestHeatedGaugeOption:
    def test_option_key_default_and_translations(self):
        import json
        from pathlib import Path

        from custom_components.local_weather_forecast import const

        assert const.CONF_RAIN_GAUGE_HEATED == "rain_gauge_heated"
        assert const.DEFAULT_RAIN_GAUGE_HEATED is False
        root = Path(__file__).parent.parent / "custom_components" / "local_weather_forecast"
        for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
            step = json.loads(path.read_text(encoding="utf-8"))["options"]["step"]["init"]
            assert "rain_gauge_heated" in step["data"], path.name
            assert "rain_gauge_heated" in step["data_description"], path.name

    def test_off_by_default_on_when_set(self):
        assert _weather({"rain_rate_sensor": "sensor.r"})._rain_gauge_heated() is False
        assert _weather({"rain_rate_sensor": "sensor.r", "rain_gauge_heated": True})._rain_gauge_heated() is True


class TestMosOption:
    def test_option_key_default_and_translations(self):
        import json
        from pathlib import Path

        from custom_components.local_weather_forecast import const

        assert const.CONF_ENABLE_RAIN_MOS == "enable_rain_mos"
        assert const.DEFAULT_ENABLE_RAIN_MOS is True
        root = Path(__file__).parent.parent / "custom_components" / "local_weather_forecast"
        for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
            labels = json.loads(path.read_text(encoding="utf-8"))["options"]["step"]["init"]["data"]
            assert "enable_rain_mos" in labels, path.name
