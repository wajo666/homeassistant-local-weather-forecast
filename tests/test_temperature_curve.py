"""Hourly temperature curve: continuity at sunrise, real-time anchor, correction lead."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

import homeassistant.util.dt as dt_util

from custom_components.local_weather_forecast.combined_model import (
    calculate_weather_aware_temperature,
    continue_temperature,
)

# Humid winter afternoon under high pressure (code 2 = settled fine)
_HUMID = dict(current_temp=0.3, temp_trend=-0.3, current_hour=11, latitude=48.72, longitude=21.21,
              humidity=97.0, current_month=12, wind_speed=1.0, dewpoint=-0.2)


def _curve(kw, code=2, hours=24):
    temps = [kw["current_temp"]]
    for hour in range(1, hours + 1):
        temps.append(continue_temperature(temps[-1], hour, 1, forecast_code=code, precise=True, **kw))
    return temps


def test_no_drop_at_sunrise_when_the_night_was_limited_by_the_dew_point():
    temps = _curve(_HUMID)
    drops = [a - b for a, b in zip(temps, temps[1:])]
    assert max(drops) < 1.0, [round(t, 1) for t in temps]


def test_humid_night_effect_is_not_added_on_top_of_the_measured_night_value():
    # 23:00 UTC in December, saturated air, no trend: the next hour stays close
    kw = {**_HUMID, "current_hour": 23, "current_temp": -2.0, "temp_trend": 0.0, "dewpoint": -2.0}
    nxt = calculate_weather_aware_temperature(hour=1, forecast_code=13, **kw)
    assert abs(nxt - kw["current_temp"]) < 0.35


def test_curve_starts_from_the_real_time_not_the_full_hour():
    # Summer morning, 05:45 UTC (07:45 local): the next full hour is 15 min away
    kw = dict(current_temp=18.0, temp_trend=1.2, latitude=48.72, longitude=21.21, humidity=60.0,
              current_month=7, wind_speed=1.0, dewpoint=10.0)
    late = calculate_weather_aware_temperature(hour=1, forecast_code=2, current_hour=5.75, **kw)
    full = calculate_weather_aware_temperature(hour=1, forecast_code=2, current_hour=5.0, **kw)
    assert late - kw["current_temp"] < 0.6
    assert full - kw["current_temp"] > 1.0


import pytest


@pytest.mark.parametrize("model", ["zambretti", "enhanced"])
def test_hourly_generator_passes_the_minutes_of_now(model):
    from custom_components.local_weather_forecast.forecast_calculator import (
        HourlyForecastGenerator, PressureModel, TemperatureModel, ZambrettiForecaster,
    )
    hass = MagicMock()
    hass.states.get.return_value = None
    gen = HourlyForecastGenerator(
        hass=hass, pressure_model=PressureModel(1015.0, 0.0),
        temperature_model=TemperatureModel(2.0, 0.0),
        zambretti=ZambrettiForecaster(hass=hass, latitude=48.7),
        wind_direction=None, wind_speed=1.0, latitude=48.7, elevation=314.0,
        current_rain_rate=0.0, forecast_model=model,
    )
    seen = []
    real = continue_temperature

    def spy(prev, hour, step, **kw):
        seen.append(kw["current_hour"])
        return real(prev, hour, step, **kw)

    with patch("custom_components.local_weather_forecast.combined_model.continue_temperature", spy):
        gen.generate(hours_count=3, interval_hours=1)
    now = datetime.now(timezone.utc)
    assert seen and abs(seen[0] - (now.hour + now.minute / 60.0)) < 0.05


def test_learned_correction_continues_after_24_hours():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        ver = ForecastVerifier(MagicMock(), "e")
    target = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    hour = dt_util.as_local(target).hour
    ver._model("enhanced")["bias"][f"13-24|{hour}"] = {"n": 1000, "mean": 2.0}
    at24 = ver.correction("enhanced", 24, target)
    at25 = ver.correction("enhanced", 25, target + timedelta(hours=1) - timedelta(hours=1))
    at48 = ver.correction("enhanced", 48, target)
    assert at24 > 1.8
    assert abs(at25 - at24) < 0.1 and abs(at48 - at24) < 0.1


# ------------------------------------------------- learned daily high/low error
def _learner():
    from custom_components.local_weather_forecast.verification import DailyExtremesLearner
    return DailyExtremesLearner({})


def _local(y, mo, d, h):
    """UTC time of a local wall-clock hour (the test time zone may vary)."""
    return dt_util.as_utc(datetime(y, mo, d, h, tzinfo=dt_util.DEFAULT_TIME_ZONE))


def _day(d, high, low):
    return {"datetime": f"{d}T12:00:00+01:00", "temperature": high, "templow": low}


def test_daily_learner_corrects_after_enough_days():
    lr = _learner()
    for i in range(30):
        day = f"2026-07-{i + 1:02d}"
        issue = _local(2026, 6, 30, 8) + timedelta(days=i)
        lr.record([_day(day, 25.0, 15.0)], issue, lead_of=lambda f: 0)
        lr.verify(day, 28.0, 14.0)   # forecast 3 °C too cold by day, 1 °C too warm at night
    dmax, dmin = lr.correction(0, 8)
    assert 2.0 < dmax <= 3.0
    assert -1.0 <= dmin < -0.6
    assert lr.correction(0, 20) == (0.0, 0.0)   # other issue hours not learned


def test_daily_learner_needs_ten_days():
    lr = _learner()
    for i in range(9):
        day = f"2026-07-{i + 1:02d}"
        lr.record([_day(day, 25.0, 15.0)], _local(2026, 6, 30, 8) + timedelta(days=i),
                  lead_of=lambda f: 0)
        lr.verify(day, 28.0, 14.0)
    assert lr.correction(0, 8) == (0.0, 0.0)


def test_daily_learner_counts_one_sample_per_day_and_bucket():
    lr = _learner()
    base = _local(2026, 6, 30, 6)
    for minute in (0, 60, 120):   # three hourly records in the same 3-h bucket (06-08 h)
        lr.record([_day("2026-07-01", 25.0, 15.0)], base + timedelta(minutes=minute), lead_of=lambda f: 1)
    lr.verify("2026-07-01", 28.0, 14.0)
    stats = list(lr.state["stats"].values())
    assert len(stats) == 1 and stats[0]["n"] == 1


def test_daily_learner_pending_days_before_today():
    lr = _learner()
    lr.record([_day("2026-07-01", 25.0, 15.0), _day("2026-07-02", 26.0, 16.0)],
              _local(2026, 6, 30, 8), lead_of=lambda f: 1)
    assert lr.pending_days(before="2026-07-02") == ["2026-07-01"]


def test_daily_learner_apply_keeps_measured_extremes_of_today():
    lr = _learner()
    lr.state["stats"]["0|2"] = {"max": -3.0, "min": 3.0, "n": 100}
    now = _local(2026, 7, 1, 7)   # bucket 2
    out = lr.apply([_day("2026-07-01", 25.0, 15.0)], now, measured_today=(14.0, 24.0))
    assert out[0]["temperature"] >= 24.0      # never below what was measured
    assert out[0]["templow"] <= 14.0
    assert out[0]["templow"] <= out[0]["temperature"]


def _weather_with_learner(stats):
    from custom_components.local_weather_forecast import weather as wmod
    from custom_components.local_weather_forecast.daily_forecast import DailyTemperatureSmoother
    from custom_components.local_weather_forecast.verification import ForecastVerifier

    w = wmod.LocalWeatherForecastWeather.__new__(wmod.LocalWeatherForecastWeather)
    w._station_climate = None
    w._measured_today = None
    w._daily_smoother = DailyTemperatureSmoother()
    verifier = ForecastVerifier.__new__(ForecastVerifier)
    verifier._data = {"models": {}}
    verifier._save = MagicMock()
    w._verifier = verifier
    w._forecast_model = lambda: "enhanced"
    verifier.daily_learner("enhanced").state["stats"].update(stats)
    return wmod, w


def test_weather_daily_applies_the_learned_high_low_correction():
    hour_key = dt_util.as_local(dt_util.utcnow()).hour // 3
    wmod, w = _weather_with_learner({f"1|{hour_key}": {"max": 2.0, "min": -1.0, "n": 1000}})
    tomorrow = (dt_util.as_local(dt_util.utcnow()) + timedelta(days=1)).replace(hour=12)

    class FakeDaily:
        def __init__(self, *a, **k):
            pass

        def generate(self, days):
            return [{"datetime": tomorrow.isoformat(), "temperature": 20.0, "templow": 10.0}]

    with patch.object(wmod.LocalWeatherForecastWeather, "_create_hourly_generator", return_value=object()), \
         patch.object(wmod, "DailyForecastGenerator", FakeDaily), \
         patch.object(type(w._daily_smoother), "apply", side_effect=lambda f, now: f):
        out = w._generate_advanced_daily_forecast(3)
    assert out[0]["temperature"] > 21.5 and out[0]["templow"] < 9.3
    # the forecast before the correction is kept for learning
    assert w._daily_raw[0]["temperature"] == 20.0


def test_weather_learns_finished_days_from_the_measured_high_low():
    import asyncio

    wmod, w = _weather_with_learner({})
    learner = w._verifier.daily_learner("enhanced")
    learner.state["pending"]["2026-07-01"] = {"1|2": [25.0, 15.0, 1]}
    w._async_measured_day = Mock(side_effect=lambda day: _async_value((28.0, 14.0)))
    asyncio.run(w._async_learn_daily_extremes(datetime(2026, 7, 2, 10, tzinfo=timezone.utc), []))
    assert learner.state["stats"]["1|2"]["n"] == 1
    assert learner.state["stats"]["1|2"]["max"] == 3.0


async def _async_value(v):
    return v


# ------------------------------------------------- sky cover at night
def _cloud_weather(cover, elevation):
    from custom_components.local_weather_forecast import weather as wmod

    w = wmod.LocalWeatherForecastWeather.__new__(wmod.LocalWeatherForecastWeather)
    w.hass = MagicMock()
    w.hass.states.get.return_value = Mock(attributes={"elevation": elevation})
    w._day_cloud = None
    return wmod, w, cover


def test_night_uses_the_last_daytime_sky_cover():
    wmod, w, _ = _cloud_weather(None, 30.0)
    with patch.object(wmod.LocalWeatherForecastWeather, "cloud_coverage", new=90):
        assert w._temperature_cloud_cover() == 90          # day: measured
    with patch.object(wmod.LocalWeatherForecastWeather, "cloud_coverage", new=None):
        assert w._temperature_cloud_cover() == 90          # night: carried


def test_low_sun_sky_cover_is_not_carried_into_the_night():
    wmod, w, _ = _cloud_weather(None, 4.0)
    with patch.object(wmod.LocalWeatherForecastWeather, "cloud_coverage", new=90):
        assert w._temperature_cloud_cover() == 90
    with patch.object(wmod.LocalWeatherForecastWeather, "cloud_coverage", new=None):
        assert w._temperature_cloud_cover() is None


def test_old_daytime_sky_cover_expires():
    wmod, w, _ = _cloud_weather(None, 30.0)
    w._day_cloud = (dt_util.utcnow() - wmod.NIGHT_CLOUD_MAX_AGE - timedelta(minutes=1), 80)
    with patch.object(wmod.LocalWeatherForecastWeather, "cloud_coverage", new=None):
        assert w._temperature_cloud_cover() is None


def test_daily_learner_leaves_today_alone_in_the_afternoon():
    lr = _learner()
    lr.state["stats"]["0|4"] = {"max": 3.0, "min": -2.0, "n": 1000}   # 12-14 h
    lr.state["stats"]["1|4"] = {"max": 3.0, "min": -2.0, "n": 1000}
    now = _local(2026, 7, 1, 13)
    out = lr.apply([_day("2026-07-01", 25.0, 15.0), _day("2026-07-02", 25.0, 15.0)], now)
    assert (out[0]["temperature"], out[0]["templow"]) == (25.0, 15.0)
    assert out[1]["temperature"] > 27.5 and out[1]["templow"] < 13.5


def test_learned_correction_is_smoothed_across_hours_of_the_day():
    """Neighbouring hours learned on different days must not step the curve."""
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        ver = ForecastVerifier(MagicMock(), "e")
    target = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    hour = dt_util.as_local(target).hour
    bias = ver._model("enhanced")["bias"]
    for h, mean in ((hour - 1, 0.0), (hour, 3.0), (hour + 1, -3.0), (hour + 2, 0.0)):
        bias[f"7-12|{h % 24}"] = {"n": 1000, "mean": mean}
    a = ver.correction("enhanced", 9, target)
    b = ver.correction("enhanced", 10, target + timedelta(hours=1))
    assert abs(a - b) < 2.0, (a, b)        # raw cells differ by 6 °C
    assert a > 0 > b                         # the learned signs stay


def test_single_learned_hour_keeps_its_correction():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        ver = ForecastVerifier(MagicMock(), "e")
    target = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    hour = dt_util.as_local(target).hour
    ver._model("enhanced")["bias"][f"7-12|{hour}"] = {"n": 1000, "mean": 2.0}
    assert ver.correction("enhanced", 9, target) > 1.8
