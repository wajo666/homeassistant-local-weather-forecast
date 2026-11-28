"""Resolve the entity_ids of this integration's own entities.

The sensors read each other's states (e.g. the weather entity reads
``sensor.local_forecast_pressurechange``). Hard-coding those entity_ids breaks
as soon as a user renames an entity in the UI. The unique_ids never change,
so the current entity_id is looked up in the entity registry by unique_id and
the default entity_id is used only as a fallback (fresh install, tests).
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

WEATHER_ENTITY_ID = "weather.local_weather_forecast_weather"


def resolve_entity_id(hass: HomeAssistant | None, default_entity_id: str) -> str:
    """Return the current entity_id of one of this integration's entities.

    Args:
        hass: Home Assistant instance (may be None or a test double)
        default_entity_id: The entity_id the entity gets on a fresh install,
            e.g. "sensor.local_forecast_pressure" or
            "weather.local_weather_forecast_weather"

    Returns:
        The entity_id currently registered for that entity, or the default.
    """
    if hass is None:
        return default_entity_id

    domain, _, object_id = default_entity_id.partition(".")
    try:
        registry = er.async_get(hass)
        if domain == "weather":
            # Weather unique_id is "<entry_id>_weather"
            for entry in hass.config_entries.async_entries(DOMAIN):
                found = registry.async_get_entity_id(
                    "weather", DOMAIN, f"{entry.entry_id}_weather"
                )
                if isinstance(found, str):
                    return found
        else:
            # Sensor unique_ids equal the default object_id
            found = registry.async_get_entity_id(domain, DOMAIN, object_id)
            if isinstance(found, str):
                return found
    except Exception:  # noqa: BLE001 - registry unavailable (tests, early startup)
        pass
    return default_entity_id
