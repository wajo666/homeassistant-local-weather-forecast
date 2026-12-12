"""Entities that follow the main sensor must find it under its real entity_id.

Issue #24: with entity_ids that carry a prefix (e.g. a device name,
sensor.home_local_forecast), the sea-level pressure sensor only updated when
the config entry was reloaded: it listened for changes of the default id
sensor.local_forecast, which does not exist, and kept its first value.
"""
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from custom_components.local_weather_forecast.sensor import (
    LocalForecastPressureSensor,
    LocalWeatherForecastEntity,
)


def _entry():
    entry = Mock()
    entry.data = {"pressure_sensor": "sensor.p"}
    entry.options = {}
    entry.entry_id = "entry1"
    return entry


def _registry(entity_id: str):
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = (
        lambda domain, platform, uid: entity_id if uid == "local_forecast" else None
    )
    return registry


def _hass(states: dict):
    hass = MagicMock()
    hass.states.get.side_effect = states.get
    return hass


def test_main_sensor_id_follows_entity_registry():
    hass = _hass({})
    entity = LocalWeatherForecastEntity(hass, _entry())
    with patch(
        "custom_components.local_weather_forecast.entity_ids.er.async_get",
        return_value=_registry("sensor.home_local_forecast"),
    ):
        assert entity._get_main_sensor_id() == "sensor.home_local_forecast"


def test_main_sensor_id_default_without_rename():
    hass = _hass({"sensor.local_forecast": Mock(state="ok")})
    entity = LocalWeatherForecastEntity(hass, _entry())
    assert entity._get_main_sensor_id() == "sensor.local_forecast"


@pytest.mark.asyncio
async def test_pressure_sensor_listens_to_renamed_main_sensor():
    main = Mock(state="ok", attributes={"p0": 1021.1})
    hass = _hass({"sensor.home_local_forecast": main})
    sensor = LocalForecastPressureSensor(hass, _entry())
    sensor.async_get_last_state = AsyncMock(return_value=None)
    sensor.async_on_remove = Mock()
    with patch(
        "custom_components.local_weather_forecast.entity_ids.er.async_get",
        return_value=_registry("sensor.home_local_forecast"),
    ), patch(
        "custom_components.local_weather_forecast.sensor.async_track_state_change_event"
    ) as track, patch.object(LocalWeatherForecastEntity, "async_added_to_hass", new_callable=AsyncMock):
        await sensor.async_added_to_hass()

    tracked = track.call_args.args[1]
    assert tracked == ["sensor.home_local_forecast"]
    assert sensor.native_value == 1021.1
