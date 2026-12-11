"""Entity IDs stay sensor.<unique_id> on new installs.

Home Assistant 2026.12 builds the entity ID of a new entity with a device from
the device name plus the entity name, so a new sensor would get
``sensor.local_weather_forecast_local_forecast_...``. The README and users'
dashboards use ``sensor.local_forecast_...``.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast import sensor as sensor_mod


@pytest.mark.asyncio
async def test_sensors_suggest_entity_id_from_unique_id():
    hass = MagicMock()
    entry = SimpleNamespace(
        entry_id="e1",
        data={"pressure_sensor": "sensor.p", "wind_direction_sensor": "sensor.wd"},
        options={},
    )
    added = []
    await sensor_mod.async_setup_entry(hass, entry, lambda ents, *_: added.extend(ents))

    unique_ids = {e.unique_id for e in added}
    assert "local_forecast_sager_detail" in unique_ids
    for entity in added:
        assert entity.entity_id == f"sensor.{entity.unique_id}"
