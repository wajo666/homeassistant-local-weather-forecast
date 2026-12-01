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
        cc = _entity(_state("108.4")).cloud_coverage
        assert 30 <= cc <= 45
