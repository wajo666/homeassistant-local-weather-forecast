"""Cloud cover published by the solar sensor itself (``cloud_coverage`` attribute)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast.weather import (
    LocalWeatherForecastWeather,
    _sensor_cloud_coverage,
)


def _state(value: str, **attrs):
    return SimpleNamespace(state=value, attributes={"unit_of_measurement": "W/m²", **attrs})


class TestSensorCloudCoverage:
    def test_attribute_read(self):
        assert _sensor_cloud_coverage(_state("108", cloud_coverage=91.4)) == pytest.approx(91.4)

    @pytest.mark.parametrize("value", [None, "unknown", float("nan"), -1, 101])
    def test_missing_or_invalid_ignored(self, value):
        assert _sensor_cloud_coverage(_state("108", cloud_coverage=value)) is None

    def test_no_attribute(self):
        assert _sensor_cloud_coverage(_state("108")) is None


def _entity(solar_state):
    ent = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
    hass = MagicMock()
    hass.config.elevation = 300
    sun = SimpleNamespace(state="above_horizon", attributes={"elevation": 17.4})
    hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else solar_state
    hass.states.is_state.return_value = True
    ent.hass = hass
    ent._get_config = lambda key: "sensor.solar"
    ent._validate_sensor_value = lambda value, kind, eid: value
    return ent


class TestCloudCoverageProperty:
    def test_bright_overcast_uses_sensor_value(self):
        # 108 W/m² of 173 W/m² looks like 37 % cloud; the sensor knows it is overcast
        assert _entity(_state("108.4", cloud_coverage=91.0)).cloud_coverage == 91

    def test_fallback_to_transparency(self):
        # Clear sky at 17.4° (Ineichen-Perez, TL 3) is ~265 W/m²; 108 W/m² is
        # k ≈ 0.41 → Kasten-Czeplak ≈ 90 % (the old linear ratio said 37 %)
        cc = _entity(_state("108.4")).cloud_coverage
        assert 85 <= cc <= 95

    def test_clear_sky_reads_clear(self):
        assert _entity(_state("250")).cloud_coverage == 0

    def test_mean_over_window(self):
        """Sun between clouds: the mean of the readings counts, not the last one."""
        from datetime import timedelta
        from homeassistant.util import dt as dt_util
        now = dt_util.utcnow()
        states = [
            SimpleNamespace(state=v, attributes={"unit_of_measurement": "W/m²"},
                            last_updated=now - timedelta(minutes=m))
            for v, m in [("265", 15), ("60", 10), ("265", 5), ("60", 0)]
        ]
        ent = _entity(states[0])
        for st in states:
            ent.hass.states.get.side_effect = (
                lambda eid, st=st: SimpleNamespace(state="above_horizon", attributes={"elevation": 17.4})
                if eid == "sun.sun" else st
            )
            cc = ent.cloud_coverage
        # mean k ≈ (1 + 0.23) / 2 ≈ 0.61 → broken clouds, not overcast and not clear
        assert 60 <= cc <= 85


def _sun_at(ent, elevation, solar_state):
    sun = SimpleNamespace(state="above_horizon", attributes={"elevation": elevation})
    ent.hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else solar_state


class TestLowSun:
    """Below 10° the sun is often behind buildings, trees or hills, and every
    sensor reads its worst there, so a low-sun reading says nothing about clouds."""

    def test_low_sun_without_earlier_reading_is_unknown(self):
        # Sunrise behind a building: 9 W/m² of ~30 W/m² clear sky would read overcast
        ent = _entity(_state("9"))
        _sun_at(ent, 2.3, _state("9"))
        assert ent.cloud_coverage is None

    def test_sensor_attribute_ignored_at_low_sun(self):
        ent = _entity(_state("9", cloud_coverage=96.0))
        _sun_at(ent, 2.3, _state("9", cloud_coverage=96.0))
        assert ent.cloud_coverage is None

    def test_low_sun_keeps_the_last_reading_from_higher_sun(self):
        # Clear afternoon, then the sun sets behind a building
        ent = _entity(_state("250"))
        assert ent.cloud_coverage == 0
        _sun_at(ent, 4.0, _state("9"))
        assert ent.cloud_coverage == 0

    def test_kept_reading_expires(self):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util
        from custom_components.local_weather_forecast import weather as wmod

        ent = _entity(_state("9"))
        ent._solar_cloud_hold = (dt_util.utcnow() - wmod.SOLAR_CLOUD_HOLD - timedelta(minutes=1), 0.0)
        _sun_at(ent, 4.0, _state("9"))
        assert ent.cloud_coverage is None

    def test_low_sun_readings_do_not_enter_the_mean(self):
        # The 20-minute mean after the sun climbs past 10° holds only readings from above 10°
        ent = _entity(_state("9"))
        _sun_at(ent, 8.0, _state("9"))
        ent.cloud_coverage
        _sun_at(ent, 17.4, _state("250"))
        assert ent.cloud_coverage == 0


def _feed(ks, elevation=17.4):
    """Readings spread over the last 18 minutes, as clear-sky index k values."""
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from custom_components.local_weather_forecast.calculations import (
        calculate_theoretical_max_solar_radiation,
    )

    clear = calculate_theoretical_max_solar_radiation(
        solar_elevation_deg=elevation, elevation_m=300, linke_turbidity=3.0
    )
    now = dt_util.utcnow()
    step = 18 / max(1, len(ks) - 1)
    ent = None
    cover = None
    for i, k in enumerate(ks):
        st = SimpleNamespace(
            state=str(k * clear), attributes={"unit_of_measurement": "W/m²"},
            last_updated=now - timedelta(minutes=18 - i * step),
        )
        if ent is None:
            ent = _entity(st)
        _sun_at(ent, elevation, st)
        cover = ent.cloud_coverage
    return cover


class TestSkyFromLevelAndSteadiness:
    """Clear sky: high and steady. Sun between clouds: high moments, varying.
    Overcast: never high. Haze or a model/sensor error up to ~25 % stays clear."""

    def test_steady_hazy_clear_sky_is_clear(self):
        # Clear sky in haze reads ~0.78 of the model (Linke turbidity 5 at 18°)
        assert _feed([0.78, 0.79, 0.78, 0.77, 0.78, 0.79, 0.78]) == 0

    def test_sun_between_clouds_with_high_mean_is_partly_cloudy(self):
        cover = _feed([1.0, 1.0, 1.0, 0.3, 1.0, 1.0, 1.0, 1.0, 0.3, 1.0])
        assert 37.5 <= cover <= 75

    def test_mostly_shaded_with_sun_breaks_is_partly_cloudy(self):
        cover = _feed([0.25, 0.25, 1.0, 0.25, 0.25, 0.25, 1.0, 0.25, 0.25, 0.25])
        assert 37.5 <= cover <= 75

    def test_steady_overcast_is_cloudy(self):
        assert _feed([0.3, 0.32, 0.29, 0.31, 0.3, 0.28, 0.3]) >= 82

    def test_dim_varying_overcast_stays_cloudy(self):
        # Thickness of an overcast varies too, but the sun never shines through
        assert _feed([0.1, 0.2, 0.12, 0.25, 0.1, 0.18, 0.11]) >= 82
