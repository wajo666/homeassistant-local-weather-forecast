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
