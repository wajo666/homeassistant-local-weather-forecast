"""One fog rule for the condition, fog_detected, visibility and adjustments."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast.calculations import (
    apply_fog_visibility,
    classify_fog,
    fog_adjustment_key,
)
from custom_components.local_weather_forecast.const import (
    FOG_LEVEL_DENSE,
    FOG_LEVEL_FOG,
    FOG_LEVEL_LIGHT,
    FOG_LEVEL_MIST,
)
from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather


class TestClassifyFog:
    def test_dense(self):
        assert classify_fog(0.2, 98.5, 5.0, False) == FOG_LEVEL_DENSE

    def test_dense_needs_near_saturation(self):
        assert classify_fog(0.3, 97, 5.0, False) == FOG_LEVEL_MIST

    def test_fog_needs_light_wind(self):
        assert classify_fog(0.4, 97.5, 1.0, False) == FOG_LEVEL_FOG
        assert classify_fog(0.4, 97.5, 4.0, False) == FOG_LEVEL_MIST

    def test_overcast_drizzle_is_mist_not_fog(self):
        # 2026-12-22: overcast and drizzle, photos showed several km, but
        # spread 0.7-1.1 °C at RH 92-95.5 % and wind ~1.2 m/s flipped
        # cloudy <-> fog every few minutes. A humidity sensor (±2-3 %)
        # cannot tell 93 % from saturation; fog needs RH > 97 %.
        assert classify_fog(0.97, 93.4, 1.4, True) == FOG_LEVEL_MIST
        assert classify_fog(0.7, 95.5, 1.4, True) == FOG_LEVEL_MIST
        assert classify_fog(0.8, 92, 1.0, False) == FOG_LEVEL_MIST

    def test_calm_radiation_fog_still_shown(self):
        # 2026-12-07 morning: spread 1.2 °C, RH 91.5 %, wind 0.56 m/s,
        # overcast, fog outside (dense mist shown as fog)
        assert classify_fog(1.2, 91.5, 0.56, True) == FOG_LEVEL_LIGHT

    def test_light_fog_when_favourable(self):
        assert classify_fog(1.2, 91.5, 0.5, True) == FOG_LEVEL_LIGHT

    def test_light_fog_not_in_strong_sun(self):
        assert classify_fog(1.2, 91.5, 0.5, False) == FOG_LEVEL_MIST

    def test_light_fog_needs_calm(self):
        assert classify_fog(1.2, 91.5, 2.0, True) == FOG_LEVEL_MIST

    def test_mist_range(self):
        assert classify_fog(2.0, 87, 0.5, True) == FOG_LEVEL_MIST
        assert classify_fog(3.9, 86, 0.5, True) == FOG_LEVEL_MIST

    def test_mist_is_not_fog_between_1_5_and_2_5(self):
        # fog_detected used to count this range as fog
        assert classify_fog(2.0, 90, 0.5, True) == FOG_LEVEL_MIST

    def test_dry(self):
        assert classify_fog(5.0, 60, 0.0, True) is None
        assert classify_fog(1.0, 80, 0.0, True) is None


class TestApplyFogVisibility:
    def test_fog_levels_cap(self):
        assert apply_fog_visibility(10.0, FOG_LEVEL_DENSE) == pytest.approx(0.2)
        assert apply_fog_visibility(10.0, FOG_LEVEL_FOG) == pytest.approx(0.5)

    def test_dense_mist_is_wmo_mist_not_fog(self):
        # 2026-12-07: spread 1.3 °C, photo showed ~1-3 km, not fog (< 1 km)
        vis = apply_fog_visibility(0.8, FOG_LEVEL_LIGHT, 1.31)
        assert 1.0 < vis < 2.0

    def test_mist_from_spread(self):
        assert apply_fog_visibility(0.8, FOG_LEVEL_MIST, 1.0) == pytest.approx(1.0)
        assert apply_fog_visibility(0.8, FOG_LEVEL_MIST, 2.5) == pytest.approx(3.0)
        assert apply_fog_visibility(0.8, FOG_LEVEL_MIST, 0.8) == pytest.approx(1.0)
        assert apply_fog_visibility(0.8, FOG_LEVEL_MIST, 3.99) == pytest.approx(4.99, abs=0.01)

    def test_no_fog_never_below_1_km(self):
        # humidity alone gave 0.8 km while the condition said cloudy
        assert apply_fog_visibility(0.8, FOG_LEVEL_MIST) == pytest.approx(1.0)
        assert apply_fog_visibility(0.5, None) == pytest.approx(1.0)

    def test_mist_at_most_5_km(self):
        assert apply_fog_visibility(10.0, FOG_LEVEL_MIST) == pytest.approx(5.0)

    def test_clear_untouched(self):
        assert apply_fog_visibility(20.0, None) == pytest.approx(20.0)

    def test_none(self):
        assert apply_fog_visibility(None, FOG_LEVEL_FOG) is None


class TestFogAdjustmentKey:
    def test_follows_fog_risk(self):
        # spread 1.2 °C at 91 % is medium risk, not "high_fog_risk"
        assert fog_adjustment_key(-2.8, -4.0, 91.3) == "medium_fog_risk"
        assert fog_adjustment_key(5.0, 4.5, 96) == "high_fog_risk"
        assert fog_adjustment_key(20.0, 10.0, 50) is None


def _state(value, **attrs):
    return SimpleNamespace(state=value, attributes=attrs)


def _entity(sun_state="above_horizon", elevation=9.1, solar=None, solar_configured=True):
    ent = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
    hass = MagicMock()
    hass.config.elevation = 300
    sun = _state(sun_state, elevation=elevation)
    hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else solar
    hass.states.is_state.side_effect = lambda eid, st: eid == "sun.sun" and st == sun_state
    ent.hass = hass
    ent._get_config = lambda key: "sensor.solar" if solar_configured else None
    ent._validate_sensor_value = lambda value, kind, eid: value
    return ent


class TestFogFavourable:
    def test_night(self):
        assert _entity(sun_state="below_horizon")._fog_favourable() is True

    def test_overcast_day_from_sensor_cloud_cover(self):
        # 2026-12-07 08:07: 9.4 W/m², sensor says 89 % cloud, fog outside
        solar = _state("9.4", unit_of_measurement="W/m²", cloud_coverage=89.4)
        assert _entity(solar=solar)._fog_favourable() is True

    def test_sunny_day(self):
        solar = _state("400", unit_of_measurement="W/m²", cloud_coverage=5)
        assert _entity(elevation=30, solar=solar)._fog_favourable() is False

    def test_day_without_solar_sensor(self):
        assert _entity(solar_configured=False)._fog_favourable() is False


class TestDaytimeFogCondition:
    def test_overcast_morning_shows_fog(self):
        solar = _state("9.4", unit_of_measurement="W/m²", cloud_coverage=89.4)
        ent = _entity(solar=solar)
        cache = {
            "temp": -2.8, "dewpoint": -4.0, "humidity": 91.5, "wind_speed": 0.56,
            "rain_prob": None, "enhanced": None, "solar": solar,
            "sun": _state("above_horizon", elevation=9.1),
        }
        assert ent._condition_from_fog(cache) == "fog"


class TestFogHysteresis:
    """Fog shown once stays until the air is clearly drier (no flapping)."""

    def _ent(self):
        ent = _entity(sun_state="below_horizon")
        ent._fog_prev = None
        return ent

    def test_fog_holds_just_above_threshold(self):
        ent = self._ent()
        assert ent._fog_level(8.0, 7.6, 97.5, 1.0) == FOG_LEVEL_FOG
        # spread 0.6 °C / RH 96 %: just outside the fog rule, still fog
        assert ent._fog_level(8.0, 7.4, 96.0, 1.0) == FOG_LEVEL_FOG

    def test_fog_ends_when_clearly_drier(self):
        ent = self._ent()
        ent._fog_level(8.0, 7.6, 97.5, 2.0)
        assert ent._fog_level(8.0, 7.0, 93.0, 2.0) == FOG_LEVEL_MIST

    def test_no_hold_without_previous_fog(self):
        ent = self._ent()
        assert ent._fog_level(8.0, 7.4, 96.0, 1.0) == FOG_LEVEL_MIST

    def test_light_fog_holds_in_slight_breeze(self):
        ent = self._ent()
        assert ent._fog_level(-2.8, -4.0, 91.5, 0.56) == FOG_LEVEL_LIGHT
        assert ent._fog_level(-2.8, -4.0, 91.5, 1.3) == FOG_LEVEL_LIGHT
        assert ent._fog_level(-2.8, -4.0, 91.5, 2.0) == FOG_LEVEL_MIST


class TestFogHoldUnknownWind:
    def test_unknown_wind_does_not_start_hold(self):
        # 2026-12-22 13:24: wind sensor not loaded yet after a restart, read
        # as calm -> dense mist, then held although the wind was 1.4 m/s
        ent = _entity(sun_state="below_horizon")
        ent._fog_prev = None
        assert ent._fog_level(9.1, 7.8, 91.6, None) == FOG_LEVEL_LIGHT
        assert ent._fog_level(9.1, 7.8, 91.6, 1.39) == FOG_LEVEL_MIST


class TestWmoSplit:
    def test_dense_mist_shown_as_fog_but_not_fog_detected(self):
        from custom_components.local_weather_forecast.const import (
            FOG_LEVELS_CONDITION,
            FOG_LEVELS_FOG,
        )

        assert FOG_LEVEL_LIGHT in FOG_LEVELS_CONDITION
        assert FOG_LEVEL_LIGHT not in FOG_LEVELS_FOG
        assert FOG_LEVEL_MIST not in FOG_LEVELS_CONDITION
