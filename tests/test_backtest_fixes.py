"""Fixes from the one-year backtest and the world-wide edge-case sweep."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast import solar


# ---------------------------------------------------------------- day / night
@pytest.mark.parametrize(
    ("when", "lat", "lon", "up"),
    [
        # Sydney: 07:00 local on 16 Jan is 20:00 UTC on 15 Jan (day)
        (datetime(2026, 1, 15, 20, 0, tzinfo=timezone.utc), -33.87, 151.21, True),
        # Sydney: 23:00 local (12:00 UTC) is night
        (datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc), -33.87, 151.21, False),
        # Los Angeles: 16:00 local on 15 Jan is 00:00 UTC on 16 Jan (day)
        (datetime(2026, 1, 16, 0, 0, tzinfo=timezone.utc), 34.05, -118.24, True),
        # Tromso polar night at local noon
        (datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc), 69.65, 18.96, False),
        # Tromso midnight sun at local midnight
        (datetime(2026, 6, 15, 23, 0, tzinfo=timezone.utc), 69.65, 18.96, True),
        # Kosice winter: 08:30 local day, 17:00 local night
        (datetime(2026, 12, 11, 7, 30, tzinfo=timezone.utc), 48.72, 21.21, True),
        (datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc), 48.72, 21.21, False),
    ],
)
def test_is_sun_up_any_place(when, lat, lon, up):
    assert solar.is_sun_up(when, lat, lon) is up


def _generator(lat, lon, now_state="below_horizon"):
    from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator
    hass = MagicMock()
    hass.config = SimpleNamespace(latitude=lat, longitude=lon, elevation=0)
    hass.states.get.return_value = SimpleNamespace(state=now_state, attributes={})
    gen = HourlyForecastGenerator.__new__(HourlyForecastGenerator)
    gen.hass = hass
    gen.latitude = lat
    gen.longitude = lon
    return gen


def test_hourly_night_uses_sun_position_not_utc_date():
    gen = _generator(-33.87, 151.21)
    # Sydney morning (UTC evening of the previous date) must be day
    assert gen._is_night(datetime(2030, 1, 15, 21, 0, tzinfo=timezone.utc)) is False
    assert gen._is_night(datetime(2030, 1, 15, 13, 0, tzinfo=timezone.utc)) is True


def test_hourly_night_polar():
    gen = _generator(69.65, 18.96)
    assert gen._is_night(datetime(2030, 1, 15, 11, 0, tzinfo=timezone.utc)) is True
    assert gen._is_night(datetime(2030, 6, 15, 23, 0, tzinfo=timezone.utc)) is False


# ------------------------------------------------- continuous temperature
_KW = dict(current_temp=5.0, temp_trend=0.0, current_hour=20, latitude=48.72, longitude=21.25,
           humidity=80.0, current_month=12, wind_speed=2.0)


def test_rain_cooling_builds_up_instead_of_jumping_at_hour_one():
    from custom_components.local_weather_forecast.combined_model import calculate_weather_aware_temperature
    dry = calculate_weather_aware_temperature(hour=1, forecast_code=10, **_KW)
    wet = calculate_weather_aware_temperature(hour=1, forecast_code=22, **_KW)
    assert dry - wet < 1.5  # was ~3.3 °C at once


def test_code_change_between_hours_does_not_step_the_curve():
    from custom_components.local_weather_forecast.combined_model import continue_temperature
    # Evening and night (from 21 h local): no strong sun-driven change
    kw = {**_KW, "current_hour": 20}
    codes = [5] * 4 + [20] * 4 + [2] * 4
    temps = [kw["current_temp"]]
    for hour in range(1, len(codes)):
        temps.append(continue_temperature(temps[-1], hour, 1, forecast_code=codes[hour], **kw))
    steps = [abs(b - a) for a, b in zip(temps, temps[1:])]
    assert max(steps) < 1.0, [round(t, 1) for t in temps]


def test_continue_temperature_equals_direct_value_for_one_code():
    from custom_components.local_weather_forecast.combined_model import (
        calculate_weather_aware_temperature, continue_temperature,
    )
    temps = [_KW["current_temp"]]
    for hour in range(1, 13):
        temps.append(continue_temperature(temps[-1], hour, 1, forecast_code=8, precise=True, **_KW))
    direct = calculate_weather_aware_temperature(hour=12, forecast_code=8, **_KW)
    assert abs(temps[-1] - direct) <= 0.05


# ------------------------------------------- humidity after a temperature shift
def _gen_for_corrections():
    from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator
    return HourlyForecastGenerator.__new__(HourlyForecastGenerator)


def _hour(lead, temp, rh, dew):
    from datetime import timedelta
    t = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=lead)
    return {"datetime": t.isoformat(), "temperature": temp, "humidity": rh, "dew_point": dew,
            "apparent_temperature": temp - 1, "precipitation_probability": 20}


def test_learned_correction_keeps_dew_point_and_lowers_humidity():
    gen = _gen_for_corrections()
    f = _hour(3, -1.0, 99.0, -1.1)
    gen._apply_corrections([f], lambda lead, target: 2.0, None)
    assert f["temperature"] == 1.0
    assert f["dew_point"] == -1.1
    assert 85 <= f["humidity"] <= 89  # was left at 99 %


def test_cooling_correction_caps_dew_point_at_temperature():
    gen = _gen_for_corrections()
    f = _hour(3, 5.0, 95.0, 4.3)
    gen._apply_corrections([f], lambda lead, target: -2.0, None)
    assert f["temperature"] == 3.0
    assert f["dew_point"] <= 3.0
    assert f["humidity"] == 100


# --------------------------------------- correction without bucket steps
def test_correction_is_smooth_across_lead_buckets():
    from unittest.mock import Mock, patch
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        ver = ForecastVerifier(MagicMock(), "e")
    target = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    import homeassistant.util.dt as dt_util
    hour = dt_util.as_local(target).hour
    bias = ver._model("enhanced")["bias"]
    for bucket, mean in (("1-3", 0.0), ("4-6", 1.0), ("7-12", 2.0), ("13-24", 3.0)):
        bias[f"{bucket}|{hour}"] = {"n": 1000, "mean": mean}
    values = [ver.correction("enhanced", lead, target) for lead in range(1, 25)]
    steps = [abs(b - a) for a, b in zip(values, values[1:])]
    assert max(steps) < 0.5, values
    assert values[0] < 0.2 and values[-1] > 2.8


# --------------------------------------- Sager wind direction smoothing
def _sager_directions(bearings_fn, minutes=7 * 60, check_from=6 * 60):
    from datetime import timedelta
    from unittest.mock import patch
    from custom_components.local_weather_forecast import sager as sg
    tr = sg.SagerTracker()
    base = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    seen = []
    with patch.object(sg, "sager_lookup", wraps=sg.sager_lookup) as lookup:
        for i, minute in enumerate(range(0, minutes, 5)):
            now = base + timedelta(minutes=minute)
            tr.add(now, 1012.0, bearings_fn(i), 1.5)
            if minute >= check_from:
                lookup.reset_mock()
                tr.predict(now, 48.7, 3)
                seen.append(lookup.call_args[0][0])
    return seen


def test_sager_direction_does_not_flip_with_a_wavering_vane():
    # light wind wavering 55-80 deg around the NE/E sector edge (67.5 deg)
    seen = _sager_directions(lambda i: 55 if i % 2 else 80)
    assert len(set(seen)) == 1, seen


def test_sager_direction_follows_a_real_wind_shift():
    # wind turns from NE (45) to SE (135) and stays there
    seen = _sager_directions(lambda i: 45 if i < 75 else 135, minutes=8 * 60, check_from=7 * 60)
    from custom_components.local_weather_forecast import sager as sg
    assert seen[-1] == sg.sager_direction_index(135, 48.7)


# ------------------------------------------ same hours for every model
@pytest.mark.parametrize("count", [24, 25])
def test_weather_hourly_has_the_same_hours_for_every_model(count):
    from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather
    ent = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
    gen = MagicMock()
    gen.generate.return_value = [{"datetime": str(i)} for i in range(count)]
    ent._create_hourly_generator = lambda: gen
    forecasts, _ = ent._generate_hourly_with_generator(24)
    assert len(forecasts) == 24


# ------------------------------------ rain cooling and morning curve
def test_rain_cools_dry_air_more_than_saturated_air():
    from custom_components.local_weather_forecast.combined_model import calculate_weather_aware_temperature
    kw = {**_KW, "current_hour": 22}
    dry = calculate_weather_aware_temperature(hour=6, forecast_code=20, **{**kw, "humidity": 50.0})
    wet = calculate_weather_aware_temperature(hour=6, forecast_code=20, **{**kw, "humidity": 99.0})
    fair_dry = calculate_weather_aware_temperature(hour=6, forecast_code=8, **{**kw, "humidity": 50.0})
    fair_wet = calculate_weather_aware_temperature(hour=6, forecast_code=8, **{**kw, "humidity": 99.0})
    cooling_dry, cooling_wet = fair_dry - dry, fair_wet - wet
    assert cooling_dry > 1.5
    assert cooling_wet < 0.5


def test_temperature_minimum_comes_after_sunrise():
    from custom_components.local_weather_forecast import solar
    lat, lon, doy = 48.72, 21.25, 349  # sunrise ~06:25 UTC
    curve = {h / 4: solar.diurnal_position(h / 4, lat, lon, doy) for h in range(0, 96)}
    t_min = min(curve, key=curve.get)
    sunrise_utc = 12.0 - solar.day_length_hours(lat, doy) / 2 - lon / 15 - solar.equation_of_time_min(doy) / 60
    assert sunrise_utc + 0.5 <= t_min <= sunrise_utc + 1.5
