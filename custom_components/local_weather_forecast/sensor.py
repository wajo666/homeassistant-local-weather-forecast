"""Sensor platform for Local Weather Forecast integration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.start import async_at_start
from homeassistant.helpers import entity_registry as er
from homeassistant.components.recorder import get_instance, history
from homeassistant.util import dt as dt_util

from .const import (
    VERSION,
    CONF_ELEVATION,
    CONF_ENABLE_SAGER,
    CONF_HEMISPHERE,
    DEFAULT_ENABLE_SAGER,
    CONF_HUMIDITY_SENSOR,
    CONF_PRESSURE_TYPE,
    CONF_PRESSURE_SENSOR,
    CONF_RAIN_RATE_SENSOR,
    CONF_SOLAR_RADIATION_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_WIND_DIRECTION_SENSOR,
    CONF_WIND_GUST_SENSOR,
    CONF_WIND_SPEED_SENSOR,
    DEFAULT_ELEVATION,
    DEFAULT_HEMISPHERE,
    DEFAULT_PRESSURE_TYPE,
    DOMAIN,
    GRAVITY_CONSTANT,
    KELVIN_OFFSET,
    LAPSE_RATE,
    PRESSURE_QC_MAX,
    PRESSURE_QC_MIN,
    PRESSURE_SPIKE_LIMIT,
    PRESSURE_TREND_FALLING,
    RAINING_PROBABILITY,
    RAINING_THRESHOLD,
    PRESSURE_TREND_RISING,
    SENSOR_QC_LIMITS,
    TEMPERATURE_QC_MIN,
    TEMPERATURE_QC_MAX,
    PRESSURE_TYPE_RELATIVE,
    PRESSURE_MIN_RECORDS,
    TEMPERATURE_MIN_RECORDS,
    TEMPERATURE_SPIKE_LIMIT,
    CONF_FORECAST_MODEL,
    FORECAST_MODEL_ENHANCED,
    FORECAST_MODEL_NEGRETTI,
    FORECAST_MODEL_ZAMBRETTI,
)
from .forecast_data import PRESSURE_SYSTEMS, CONDITIONS
from .zambretti import calculate_zambretti_forecast, zambretti_wind_factors
from .negretti_zambra import calculate_negretti_zambra_forecast
from .calculations import (
    classify_precipitation_type,
    calculate_dewpoint,
    calculate_sea_level_pressure,
    get_atmosphere_stability,
    get_beaufort_number,
    fog_adjustment_key,
    get_fog_risk,
    get_snow_risk,
    get_frost_risk,
    get_convective_risk,
)
from .language import (
    get_language_index,
    get_wind_type,
    get_adjustment_text,
    get_atmosphere_stability_text,
    get_fog_risk_text,
    get_snow_risk_text,
    get_frost_risk_text,
    get_convective_risk_text,
)
from .forecast_cache import hourly_signal, latest_hourly, rain_summary, temperature_at
from .sager import (
    ensemble_sager_vote,
    entry_sager_forecast,
    get_sager_tracker,
    models_used,
    rain_rate_is_raining,
    sager_attributes,
    sager_condition_from_pressure,
    sager_latitude,
    sager_model_current,
)
from .combined_model import (
    calculate_combined_forecast,
    calculate_weather_aware_temperature,
    get_combined_forecast_text,
)
from .unit_conversion import UnitConverter
from .entity_ids import resolve_entity_id

_LOGGER = logging.getLogger(__name__)


# Forecast code (0-25) → expected weather in the next 6 h and the 6-12 h after,
# from the forecast text. States: 0 sunny, 1 partly cloudy, 2 showers,
# 3 cloudy, 4 rainy, 5 pouring. A barometer cannot tell thunderstorms (that
# needs convection), so "stormy" codes are heavy rain, not lightning.
FORECAST_CODE_STATES: dict[int, list[int]] = {
    0: [0, 0],   # Settled fine
    1: [0, 0],   # Fine weather
    2: [1, 0],   # Becoming fine
    3: [0, 1],   # Fine, becoming less settled
    4: [1, 2],   # Fine, possible showers
    5: [1, 0],   # Fairly fine, improving
    6: [2, 1],   # Fairly fine, possible showers early
    7: [1, 2],   # Fairly fine, showery later
    8: [2, 1],   # Showery early, improving
    9: [2, 1],   # Changeable, mending
    10: [1, 2],  # Fairly fine, showers likely
    11: [3, 1],  # Rather unsettled, clearing later
    12: [3, 2],  # Unsettled, probably improving
    13: [2, 2],  # Showery, bright intervals
    14: [2, 4],  # Showery, becoming more unsettled
    15: [2, 4],  # Changeable, some rain
    16: [4, 2],  # Unsettled, short fine intervals
    17: [3, 4],  # Unsettled, rain later
    18: [4, 4],  # Unsettled, rain at times
    19: [4, 2],  # Very unsettled, finer at times
    20: [4, 5],  # Rain at times, worse later
    21: [4, 5],  # Rain at times, becoming very unsettled
    22: [4, 4],  # Rain at frequent intervals
    23: [4, 5],  # Very unsettled, rain
    24: [5, 4],  # Stormy, possibly improving
    25: [5, 5],  # Stormy, much rain
}

# Precipitation chance per expected weather state. General values for any
# location (what the state means for people), not tuned to a station:
# sunny 2 %, partly cloudy 15 %, showers 40 %, cloudy 30 %, rainy 70 %,
# pouring 90 %, lightning 95 %
STATE_RAIN_PROBABILITY = {0: 2, 1: 15, 2: 40, 3: 30, 4: 70, 5: 90, 6: 95}


def forecast_code_to_states(forecast_num: int) -> list[int]:
    """Weather states [next 6 h, 6-12 h] for a forecast code (0-25)."""
    return list(FORECAST_CODE_STATES.get(forecast_num, [3, 3]))


def estimate_rain_probability(forecast_states: list[int]) -> list[int]:
    """Precipitation chance [6 h, 12 h] from the forecast states.

    The 12 h value moves with the trend between the two periods
    (improving -10/-15 %, worsening +10/+20 %).
    """
    state_6h = forecast_states[0] if len(forecast_states) > 0 else 3
    state_12h = forecast_states[1] if len(forecast_states) > 1 else 3
    prob_6h = STATE_RAIN_PROBABILITY.get(state_6h, 30)
    prob_12h = STATE_RAIN_PROBABILITY.get(state_12h, 30)
    trend = state_12h - state_6h
    if trend < -1:
        prob_12h = max(5, prob_12h - 15)
    elif trend == -1:
        prob_12h = max(5, prob_12h - 10)
    elif trend == 1:
        prob_12h = min(95, prob_12h + 10)
    elif trend > 1:
        prob_12h = min(95, prob_12h + 20)
    return [prob_6h, prob_12h]

# Spike filter: readings needed (and minimum time span) to accept a level step
LEVEL_STEP_CONFIRMATIONS = 3
LEVEL_STEP_MIN_SPAN = timedelta(minutes=10)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Local Weather Forecast sensors."""
    config = config_entry.data

    entities = [
        LocalForecastMainSensor(hass, config_entry),
        LocalForecastPressureSensor(hass, config_entry),
        LocalForecastTemperatureSensor(hass, config_entry),
        LocalForecastPressureChangeSensor(hass, config_entry),
        LocalForecastTemperatureChangeSensor(hass, config_entry),
        LocalForecastZambrettiDetailSensor(hass, config_entry),
        LocalForecastNegZamDetailSensor(hass, config_entry),
        LocalForecastEnhancedSensor(hass, config_entry),
        LocalForecastRainProbabilitySensor(hass, config_entry),
    ]
    if sager_detail_enabled({**config_entry.data, **config_entry.options}):
        entities.append(LocalForecastSagerDetailSensor(hass, config_entry))
    else:
        # Sager switched off: drop its detail sensor from the entity registry
        registry = er.async_get(hass)
        if entity_id := registry.async_get_entity_id("sensor", DOMAIN, "local_forecast_sager_detail"):
            registry.async_remove(entity_id)

    # Suggest sensor.<unique_id>: since HA 2026.12 a new entity with a device
    # otherwise gets the device name in front (sensor.local_weather_forecast_...).
    # Already registered entities keep their entity ID.
    for entity in entities:
        entity.entity_id = f"sensor.{entity.unique_id}"

    async_add_entities(entities, False)


def _parse_history_timestamp(value: str) -> datetime:
    """Parse a stored history timestamp as a timezone-aware UTC datetime.

    Versions up to 3.1.27 stored naive local-time timestamps; those are
    interpreted in the Home Assistant time zone so restored history keeps
    working after the upgrade (and across DST changes).
    """
    ts = datetime.fromisoformat(value)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(ts)


# Trend sensors are recomputed this often, also when the source holds its value
TREND_REFRESH = timedelta(minutes=5)
# Shortest span (minutes) a temperature trend is computed from
TEMPERATURE_TREND_MIN_SPAN = 30.0
# Step of the resampled temperature series (minutes)
TEMPERATURE_TREND_STEP = 5.0


def held_series(history: list, now: datetime, minutes: float) -> list:
    """The readings of the last ``minutes`` as a sample-and-hold series.

    Home Assistant writes a new state only when the value changes, so a
    sensor that holds its value sends no readings: the last value still
    applies. The value read before the window therefore applies at the
    window start, and the last value applies up to ``now``.
    """
    start = now - timedelta(minutes=minutes)
    before = [(ts, v) for ts, v in history if ts <= start]
    series = [(start, before[-1][1])] if before else []
    series.extend((ts, v) for ts, v in history if start < ts <= now)
    if series and series[-1][0] < now:
        series.append((now, series[-1][1]))
    return series


def join_forecast_text(base: str, details: list[str]) -> str:
    """Forecast text followed by its adjustments, with one sentence end."""
    if not details:
        return base
    text = base.rstrip()
    if not text.endswith((".", "!", "?")):
        text += "."
    return f"{text} {', '.join(details)}"


def _prune_history(history: list, now: datetime, minutes: float, min_records: int) -> list:
    """Readings inside the window plus the last one before it (its held start).

    At least ``min_records`` readings are kept, also when they are older.
    """
    cutoff = now - timedelta(minutes=minutes)
    inside = [(ts, v) for ts, v in history if ts > cutoff]
    older = [(ts, v) for ts, v in history if ts <= cutoff]
    kept = older[-1:] + inside
    if len(kept) < min_records:
        kept = history[-min_records:]
    return kept


class _SagerSkyMixin:
    """Sager forecast for sensors (needs self.hass and self.config_entry)."""

    def _sager_latitude(self) -> float:
        return sager_latitude({**self.config_entry.data, **self.config_entry.options}, self.hass)

    def _sager_forecast(self, weather_state, p0: float | None, now=None):
        """Sager forecast with the best available sky state.

        Sky: rain sensor (raining) > LWF weather entity (measured cloud cover,
        else its condition) > rough sky from sea-level pressure.
        """
        data = {**self.config_entry.data, **self.config_entry.options}
        raining = False
        if rain_id := data.get(CONF_RAIN_RATE_SENSOR):
            rain_state = self.hass.states.get(rain_id)
            if rain_state is not None:
                raining = rain_rate_is_raining(rain_state.state)
        if p0 is None:
            p0 = get_sager_tracker(self.hass, self.config_entry.entry_id).latest_pressure
        pressure_condition = sager_condition_from_pressure(p0)
        if weather_state is not None and weather_state.state not in ("unknown", "unavailable"):
            cloud = weather_state.attributes.get("cloud_coverage")
            condition, condition_source = weather_state.state, "condition"
        else:
            cloud = None
            condition, condition_source = pressure_condition, "pressure"
        latitude = self._sager_latitude()
        return entry_sager_forecast(
            self.hass,
            self.config_entry.entry_id,
            data,
            now or dt_util.utcnow(),
            latitude,
            cloud_cover=cloud,
            raining=raining,
            condition=condition,
            condition_source=condition_source,
            fallback_condition=pressure_condition,
        )


    def _sager_state(self, now=None):
        """Sager forecast from the LWF weather entity and pressure sensor."""
        weather_state = self.hass.states.get(
            resolve_entity_id(self.hass, "weather.local_weather_forecast_weather")
        )
        p0 = None
        p_state = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressure"))
        if p_state is not None:
            try:
                p0 = float(p_state.state)
            except (TypeError, ValueError):
                p0 = None
        return self._sager_forecast(weather_state, p0, now=now)


def sager_detail_enabled(data) -> bool:
    """Whether the Sager detail sensor is created for this config."""
    return bool(data.get(CONF_ENABLE_SAGER, DEFAULT_ENABLE_SAGER))


class LocalWeatherForecastEntity(RestoreEntity, SensorEntity):
    """Base class for Local Weather Forecast entities."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self.config_entry = config_entry
        self._attr_has_entity_name = False  # Don't prefix with device name
        self._attr_should_poll = False
        self._last_update_time = None
        self._update_throttle_seconds = 30  # Minimum seconds between updates
        self._pending_update_unsub = None  # Trailing update scheduled by the throttle

    async def _throttled_update(self, update_coro, *, throttle: bool = True):
        """Run an update coroutine with optional throttle, then write state.

        Updates closer together than the throttle interval are not dropped:
        one trailing update is scheduled for the end of the interval, so the
        entity always ends up reflecting the latest source values.
        """
        if throttle:
            now = dt_util.now()
            if self._last_update_time is not None:
                elapsed = (now - self._last_update_time).total_seconds()
                if elapsed < self._update_throttle_seconds:
                    if self._pending_update_unsub is None and self.hass is not None:
                        delay = self._update_throttle_seconds - elapsed

                        async def _trailing_update(_now) -> None:
                            self._pending_update_unsub = None
                            await self._throttled_update(update_coro)

                        self._pending_update_unsub = async_call_later(
                            self.hass, delay, _trailing_update
                        )
                    _LOGGER.debug(
                        "Throttled update for %s (%.1fs since last), trailing update scheduled",
                        self.entity_id, elapsed,
                    )
                    return
            self._last_update_time = now
        await update_coro()
        self.async_write_ha_state()

    def _confirm_level_step(self, timestamp, value: float, tolerance: float) -> bool:
        """Collect readings rejected as spikes; True once they confirm a new level.

        A single far-off reading is a spike. LEVEL_STEP_CONFIRMATIONS readings
        in a row that agree with each other (within ``tolerance``) and span at
        least LEVEL_STEP_MIN_SPAN are a real step (sensor replaced, recalibrated,
        unit changed). Without this the history stayed on the old level and
        every new reading was rejected until Home Assistant was restarted.
        """
        candidates = getattr(self, "_step_candidates", [])
        if candidates and abs(value - candidates[-1][1]) > tolerance:
            candidates = []
        candidates.append((timestamp, value))
        self._step_candidates = candidates[-LEVEL_STEP_CONFIRMATIONS:]
        if len(self._step_candidates) < LEVEL_STEP_CONFIRMATIONS:
            return False
        values = [v for _, v in self._step_candidates]
        span = self._step_candidates[-1][0] - self._step_candidates[0][0]
        return (max(values) - min(values)) <= tolerance and span >= LEVEL_STEP_MIN_SPAN

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending trailing update when the entity is removed."""
        if self._pending_update_unsub is not None:
            self._pending_update_unsub()
            self._pending_update_unsub = None
        await super().async_will_remove_from_hass()

    def _get_main_sensor_id(self) -> str:
        """Get the entity_id of the main sensor."""
        # The registered entity_id, which may carry a prefix (device name) or
        # have been renamed; listening to the default id instead never fires
        new_id = "sensor.local_forecast"
        resolved = resolve_entity_id(self.hass, new_id)
        if resolved != new_id:
            return resolved

        # Try new format first (after migration)
        if self.hass.states.get(new_id):
            return new_id

        # Fallback to old format (before migration)
        # Entity registry generates: sensor.{domain}_{unique_id}
        old_id = f"sensor.{DOMAIN}_{self.config_entry.entry_id}_main"
        if self.hass.states.get(old_id):
            return old_id

        # Default to new format
        return new_id

    def _get_entity_id(self, suffix: str) -> str:
        """Get entity_id for a given suffix."""
        # Try new format first
        new_id = f"sensor.local_forecast_{suffix}"
        if self.hass.states.get(new_id):
            return new_id

        # Fallback to old format
        old_id = f"sensor.{DOMAIN}_local_forecast_{suffix}"
        if self.hass.states.get(old_id):
            return old_id

        # Default to new format
        return new_id

    @property
    def device_info(self):
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self.config_entry.entry_id)},
            "name": "Local Weather Forecast",
            "manufacturer": "Local Weather Forecast",
            "model": "Zambretti Forecaster",
            "sw_version": VERSION,
        }

    async def _get_sensor_value(
        self,
        sensor_id: str,
        default: float | None = 0.0,
        use_history: bool = True,
        sensor_type: str | None = None
    ) -> float | None:
        """Get sensor value with automatic unit conversion and fallback to history if unavailable.

        Args:
            sensor_id: Entity ID of the sensor
            default: Default value if sensor unavailable
            use_history: Whether to use historical data as fallback
            sensor_type: Type for unit conversion (pressure, temperature, wind_speed, humidity)

        Returns:
            Sensor value converted to required unit
        """
        if not sensor_id:
            return default

        state = self.hass.states.get(sensor_id)

        if state is None or state.state in ("unknown", "unavailable"):
            if use_history:
                _LOGGER.debug(
                    f"Sensor {sensor_id} unavailable, attempting to fetch from history"
                )
                return await self._get_historical_value(sensor_id, default, sensor_type)
            return default

        try:
            value = float(state.state)
        except (ValueError, TypeError):
            # Check if this is an optional sensor (wind direction/speed)
            sensor_label = "sensor"
            if "wind" in sensor_id.lower():
                sensor_label = "optional wind sensor"
            _LOGGER.debug(
                "Could not convert %s %s state '%s' to float, using default %s",
                sensor_label, sensor_id, state.state, default,
            )
            if use_history:
                return await self._get_historical_value(sensor_id, default, sensor_type)
            return default

        value = self._convert_and_validate(
            value, state.attributes.get("unit_of_measurement"), sensor_type, sensor_id
        )
        return default if value is None else value

    @staticmethod
    def _convert_and_validate(
        value: float,
        unit: str | None,
        sensor_type: str | None,
        sensor_id: str = "",
    ) -> float | None:
        """Convert a raw reading to the integration's units and apply QC.

        Used for live states AND for values taken from the recorder, so a
        history fallback is converted exactly like a live reading (e.g. a
        km/h wind sensor is never read as m/s).

        Returns:
            The converted value, or None if it fails quality control.
        """
        if sensor_type and unit:
            value = UnitConverter.convert_sensor_value(value, sensor_type, unit)

        # QC validation: reject NaN/Inf and out-of-range values
        if math.isnan(value) or math.isinf(value):
            _LOGGER.debug("QC: Rejected %s reading (reason: NaN/Inf)", sensor_id)
            return None
        if sensor_type and sensor_type in SENSOR_QC_LIMITS:
            qc_min, qc_max = SENSOR_QC_LIMITS[sensor_type]
            if value < qc_min or value > qc_max:
                _LOGGER.debug(
                    "QC: Rejected %s reading %.2f (reason: out of range [%.1f-%.1f])",
                    sensor_id, value, qc_min, qc_max,
                )
                return None
        return value

    async def _get_historical_value(
        self,
        sensor_id: str,
        default: float | None = 0.0,
        sensor_type: str | None = None,
    ) -> float | None:
        """Get the last known good value from the recorder, or return default.

        The recorded value is converted to the integration's units (using the
        unit stored with that state, or the entity registry unit as fallback)
        and passes the same quality control as a live reading.
        """
        try:
            entity_reg = er.async_get(self.hass)
            entity_entry = entity_reg.async_get(sensor_id)

            if entity_entry:
                recorder = get_instance(self.hass)
                if recorder:
                    # Recorder expects timezone-aware UTC datetimes
                    end_time = dt_util.utcnow()
                    start_time = end_time - timedelta(hours=24)

                    states = await recorder.async_add_executor_job(
                        history.state_changes_during_period,
                        self.hass,
                        start_time,
                        end_time,
                        sensor_id
                    )

                    registry_unit = getattr(entity_entry, "unit_of_measurement", None)
                    if states and sensor_id in states:
                        # Most recent valid state first
                        for state in reversed(states[sensor_id]):
                            if state.state in ("unknown", "unavailable", None):
                                continue
                            try:
                                raw = float(str(state.state))
                            except (ValueError, TypeError):
                                continue
                            unit = state.attributes.get("unit_of_measurement") or registry_unit
                            value = self._convert_and_validate(raw, unit, sensor_type, sensor_id)
                            if value is None:
                                continue
                            _LOGGER.debug(
                                "Retrieved historical value %s for %s (raw %s %s)",
                                value, sensor_id, raw, unit,
                            )
                            return value

            _LOGGER.debug(
                "No historical data found for %s, using default %s", sensor_id, default
            )
        except Exception as e:  # noqa: BLE001
            _LOGGER.error(
                "Error retrieving historical data for %s: %s", sensor_id, e
            )

        return default


class LocalForecastMainSensor(LocalWeatherForecastEntity):
    """Main Local Forecast sensor with all attributes."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the main sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast"  # Match original YAML entity_id
        self._attr_name = "Local forecast"
        self._attr_icon = "mdi:weather-cloudy"
        self._state = None
        self._attributes = {}
        self._temp_history: list[tuple[datetime, float]] = []

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state
        if (last_state := await self.async_get_last_state()) is not None:
            self._state = last_state.state
            self._attributes = dict(last_state.attributes)

        # Track source sensor changes
        sensors_to_track = [
            self.config_entry.data.get(CONF_PRESSURE_SENSOR),
            self.config_entry.data.get(CONF_TEMPERATURE_SENSOR),
            self.config_entry.data.get(CONF_WIND_DIRECTION_SENSOR),
            self.config_entry.data.get(CONF_WIND_SPEED_SENSOR),
        ]

        # Filter out None values
        sensors_to_track = [s for s in sensors_to_track if s]

        # Also track internal sensors - they update independently and feed into Zambretti
        # and temperature forecast calculations
        sensors_to_track += [
            resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"),
            resolve_entity_id(self.hass, "sensor.local_forecast_temperaturechange"),
            resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"),
        ]

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, sensors_to_track, self._handle_sensor_update
            )
        )

        # Schedule initial update after HA has finished starting up
        async def _initial_update(_hass):
            wind_dir_id = self.config_entry.data.get(CONF_WIND_DIRECTION_SENSOR)
            if wind_dir_id and sager_detail_enabled(self.config_entry.data):
                await get_sager_tracker(self.hass, self.config_entry.entry_id).async_bootstrap(
                    self.hass,
                    resolve_entity_id(self.hass, "sensor.local_forecast_pressure"),
                    wind_dir_id,
                    dt_util.utcnow(),
                )
            await self.async_update()
            self.async_write_ha_state()

        self.async_on_remove(async_at_start(self.hass, _initial_update))

    async def _handle_sensor_update(self, event):
        """Handle source sensor state changes."""
        await self._throttled_update(self.async_update)

    async def _feed_sager(self, p0: float | None) -> None:
        """Store sea-level pressure and wind for the Sager 6-hour changes."""
        config = self.config_entry.data
        wind_dir_id = config.get(CONF_WIND_DIRECTION_SENSOR)
        if not wind_dir_id or not p0:
            return
        # Only a live pressure reading: p0 may come from history or the
        # 1013.25 default while the sensor is down, which would fake a change
        p_state = self.hass.states.get(config.get(CONF_PRESSURE_SENSOR) or "")
        try:
            float(p_state.state)
        except (AttributeError, TypeError, ValueError):
            return
        bearing = await self._get_sensor_value(wind_dir_id, default=None, use_history=False)
        speed = None
        if wind_speed_id := config.get(CONF_WIND_SPEED_SENSOR):
            speed = await self._get_sensor_value(
                wind_speed_id, default=None, use_history=False, sensor_type="wind_speed"
            )
        get_sager_tracker(self.hass, self.config_entry.entry_id).add(
            dt_util.utcnow(), p0, bearing, speed
        )

    async def async_update(self) -> None:
        """Update the sensor."""
        config = self.config_entry.data

        # Get language index from centralized helper
        lang_index = get_language_index(self.hass)

        # Get sensor values with automatic unit conversion
        pressure = await self._get_sensor_value(
            config.get(CONF_PRESSURE_SENSOR) or "", default=1013.25, sensor_type="pressure"
        )
        temperature = await self._get_sensor_value(
            config.get(CONF_TEMPERATURE_SENSOR) or "", default=15.0, sensor_type="temperature"
        )
        # None = no direction measured: Zambretti/Negretti get no wind correction
        wind_direction = await self._get_sensor_value(
            config.get(CONF_WIND_DIRECTION_SENSOR) or "", default=None
        )
        wind_speed = await self._get_sensor_value(
            config.get(CONF_WIND_SPEED_SENSOR) or "", default=0.0, sensor_type="wind_speed"
        )

        elevation = config.get(CONF_ELEVATION, DEFAULT_ELEVATION)
        pressure_type = config.get(CONF_PRESSURE_TYPE, DEFAULT_PRESSURE_TYPE)

        # Calculate sea level pressure based on pressure type
        if pressure_type == PRESSURE_TYPE_RELATIVE:
            # Sensor already provides sea level pressure (QNH)
            p0 = pressure
        else:
            # Sensor provides station pressure (QFE) - need to convert
            # Use 1h rolling average temperature to prevent QNH artifacts from rapid temp changes
            now = dt_util.utcnow()
            self._temp_history.append((now, 15.0 if temperature is None else temperature))
            cutoff = now - timedelta(minutes=60)
            self._temp_history = [(ts, t) for ts, t in self._temp_history if ts > cutoff]
            avg_temp = sum(t for _, t in self._temp_history) / len(self._temp_history)
            p0 = self._calculate_sea_level_pressure(pressure or 1013.25, avg_temp, elevation)

        await self._feed_sager(p0)
        # Zambretti/Negretti wind correction from the 30-minute mean wind, so a
        # wavering vane in light wind does not flip the forecast text
        mean_dir, mean_speed = get_sager_tracker(
            self.hass, self.config_entry.entry_id
        ).mean_wind(dt_util.utcnow())
        if mean_dir is not None:
            wind_direction = mean_dir
        if mean_speed is not None:
            wind_speed = mean_speed

        # Calculate wind factors
        hemisphere = self.config_entry.data.get(CONF_HEMISPHERE, DEFAULT_HEMISPHERE)
        wind_data = self._calculate_wind_data(wind_direction, wind_speed or 0.0, hemisphere)

        # Get pressure change from statistics sensor
        pressure_change = await self._get_sensor_value(
            resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"),  # Match original YAML entity_id
            default=0.0,
            use_history=False
        )

        # Calculate current conditions based on pressure
        # This is kept in sensor for reference/debugging, but NOT used in weather.py priority chain
        current_condition = self._get_current_condition(p0 or 1013.25, lang_index)

        # Calculate Zambretti forecast
        zambretti_forecast = calculate_zambretti_forecast(
            p0 or 1013.25, pressure_change or 0.0, wind_data, lang_index, hemisphere
        )

        # Calculate Negretti & Zambra forecast
        neg_zam_forecast = calculate_negretti_zambra_forecast(
            p0 or 1013.25, pressure_change or 0.0, wind_data, lang_index, elevation, hemisphere
        )

        # Calculate pressure trend
        pressure_trend = self._get_pressure_trend(pressure_change, lang_index)

        # Update state and attributes
        # Format: [German, English, Greek, Italian, Slovak]
        titles = [
            "Lokale Wettervorhersage",
            "12hr Local Weather Forecast",
            "Τοπική πρόγνωση καιρού",
            "Previsione meteorologica locale",
            "Lokálna predpoveď počasia",  # Slovak
        ]
        self._state = titles[lang_index]

        # Calculate short-term temperature forecast
        temp_short = await self._calculate_temp_short_forecast(temperature)

        # Keep original list/array formats for full compatibility with original YAML code
        self._attributes = {
            "language": lang_index,
            "temperature": round(temperature, 1) if temperature is not None else None,
            "p0": round(p0, 1) if p0 is not None else 1013.2,
            "wind_direction": wind_data,  # List: [wind_fak, dir, dir_text, speed_fak]
            "forecast_short_term": current_condition,  # List: [condition, pressure_system] - kept for reference, not used in weather.py
            "forecast_zambretti": zambretti_forecast,  # ✅ SIMPLIFIED: [text, code]
            "forecast_neg_zam": neg_zam_forecast,  # ✅ SIMPLIFIED: [text, code]
            "forecast_pressure_trend": pressure_trend,  # List: [text, index]
            "forecast_temp_short": temp_short,  # List: [predicted_temp, interval_index] or string if unavailable
        }

    async def _calculate_temp_short_forecast(self, current_temp: float) -> list | str:
        """Calculate short-term temperature forecast using advanced TemperatureModel.

        Combines:
        - Temperature trend (from sensor.local_forecast_temperaturechange)
        - Diurnal cycle (solar position based on sun.sun entity)
        - Solar radiation warming (if sensor configured)
        - Cloud cover reduction (if sensor configured or estimated from humidity)
        - Hemisphere and seasonal adjustments

        Returns: [predicted_temp, interval_index] where interval: 0=first_time, 1=second_time, -1=unavailable
        """
        # Get temperature change sensor
        temp_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_temperaturechange"))
        if not temp_change_sensor or temp_change_sensor.state in ("unknown", "unavailable"):
            _LOGGER.debug(
                f"Temperature change sensor not available: {temp_change_sensor.state if temp_change_sensor else 'not found'}"
            )
            return ["unavailable", -1]

        try:
            temp_change = float(temp_change_sensor.state)
        except (ValueError, TypeError):
            _LOGGER.debug(f"Could not convert temperature change to float: {temp_change_sensor.state}")
            return ["unavailable", -1]

        # Get Zambretti detail sensor for timing information
        zambretti_detail = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"))
        if not zambretti_detail or zambretti_detail.state in ("unknown", "unavailable"):
            _LOGGER.debug(
                f"Zambretti detail sensor not available: {zambretti_detail.state if zambretti_detail else 'not found'}"
            )
            return ["unavailable", -1]

        attrs = zambretti_detail.attributes
        _LOGGER.debug(f"Zambretti detail attributes: {attrs}")

        # The weather entity's hourly forecast at the Zambretti time: the same
        # temperature as the forecast card (learned correction, continuity)
        now = dt_util.utcnow()
        snapshot = latest_hourly(self.hass, self.config_entry.entry_id, now)
        if snapshot is not None:
            for interval, key in enumerate(("first_time", "second_time")):
                when = attrs.get(key)
                if not isinstance(when, (list, tuple)) or len(when) < 2:
                    continue
                try:
                    minutes = float(when[1])
                except (TypeError, ValueError):
                    continue
                if minutes <= 0:
                    continue
                forecast_temp = temperature_at(snapshot, now + timedelta(minutes=minutes))
                if forecast_temp is not None:
                    return [round(forecast_temp, 1), interval]

        # Get optional sensors for enhanced temperature modeling
        config = self.config_entry

        # Solar radiation (if configured)
        solar_radiation = None
        solar_sensor_id = config.options.get(CONF_SOLAR_RADIATION_SENSOR) or config.data.get(CONF_SOLAR_RADIATION_SENSOR)
        if solar_sensor_id:
            solar_radiation = await self._get_sensor_value(
                solar_sensor_id, None, use_history=False, sensor_type="solar_radiation"
            )

        # Humidity (for cloud cover estimation if no direct sensor)
        humidity = None
        humidity_sensor_id = config.options.get(CONF_HUMIDITY_SENSOR) or config.data.get(CONF_HUMIDITY_SENSOR)
        if humidity_sensor_id:
            humidity = await self._get_sensor_value(
                humidity_sensor_id, None, use_history=False, sensor_type="humidity"
            )

        # Wind speed (affects nighttime radiative cooling)
        wind_speed = None
        wind_sensor_id = config.options.get(CONF_WIND_SPEED_SENSOR) or config.data.get(CONF_WIND_SPEED_SENSOR)
        if wind_sensor_id:
            wind_speed = await self._get_sensor_value(
                wind_sensor_id, None, use_history=False, sensor_type="wind_speed"
            )

        # Dew point (limits night cooling in the temperature model)
        dewpoint = None
        if humidity is not None and current_temp is not None:
            dewpoint = calculate_dewpoint(current_temp, humidity)

        # Get location and hemisphere
        elevation = config.data.get(CONF_ELEVATION, DEFAULT_ELEVATION)
        hemisphere = config.data.get(CONF_HEMISPHERE, DEFAULT_HEMISPHERE)
        latitude = self.hass.config.latitude
        longitude = self.hass.config.longitude

        # Get forecast code for forecast-aware temperature (from Zambretti detail)
        # The detail sensor exposes the code as "forecast_number" (there is no
        # "zambretti_number" attribute; reading that key always fell back to 13
        # = "unsettled", which biased the short-term temperature cold).
        forecast_code = attrs.get("forecast_number", 13)
        _LOGGER.debug(f"Using forecast code {forecast_code} for temperature bias")

        # Try to get first_time
        first_time = attrs.get("first_time")
        if first_time and isinstance(first_time, list) and len(first_time) > 1:
            try:
                minutes_to_first = float(first_time[1])
                _LOGGER.debug(f"first_time minutes: {minutes_to_first}")

                if minutes_to_first > 0:
                    # Use forecast-aware temperature model with forecast bias
                    hours_to_first = minutes_to_first / 60.0
                    predicted_temp = calculate_weather_aware_temperature(
                        hour=int(round(hours_to_first)),
                        current_temp=current_temp,
                        temp_trend=temp_change,
                        forecast_code=forecast_code,
                        current_hour=datetime.now(timezone.utc).hour,
                        latitude=latitude,
                        longitude=longitude,
                        humidity=humidity,
                        cloud_cover=None,  # Will be estimated from humidity
                        solar_radiation=solar_radiation,
                        wind_speed=wind_speed,
                        elevation=elevation,
                        dewpoint=dewpoint,
                    )
                    _LOGGER.debug(
                        f"Forecast-aware temp using first_time: {predicted_temp:.1f}°C "
                        f"(current: {current_temp:.1f}, hours: {hours_to_first:.1f}, "
                        f"forecast_code: {forecast_code}, temp_trend: {temp_change:+.3f}°C/h, "
                        f"solar: {solar_radiation if solar_radiation else 'N/A'} W/m², "
                        f"humidity: {humidity if humidity else 'N/A'}%)"
                    )
                    return [round(predicted_temp, 1), 0]
                else:
                    _LOGGER.debug(
                        f"first_time has negative minutes: {minutes_to_first}. "
                        f"This indicates old forecast data. Detail sensor needs to update."
                    )
            except (ValueError, TypeError, IndexError) as e:
                _LOGGER.debug(f"Error calculating from first_time: {e}")

        # Try second_time if first_time failed
        second_time = attrs.get("second_time")
        if second_time and isinstance(second_time, list) and len(second_time) > 1:
            try:
                minutes_to_second = float(second_time[1])
                _LOGGER.debug(f"second_time minutes: {minutes_to_second}")

                if minutes_to_second > 0:
                    # Use forecast-aware temperature model with forecast bias
                    hours_to_second = minutes_to_second / 60.0
                    predicted_temp = calculate_weather_aware_temperature(
                        hour=int(round(hours_to_second)),
                        current_temp=current_temp,
                        temp_trend=temp_change,
                        forecast_code=forecast_code,
                        current_hour=datetime.now(timezone.utc).hour,
                        latitude=latitude,
                        longitude=longitude,
                        humidity=humidity,
                        cloud_cover=None,  # Will be estimated from humidity
                        solar_radiation=solar_radiation,
                        wind_speed=wind_speed,
                        elevation=elevation,
                        dewpoint=dewpoint,
                    )
                    _LOGGER.debug(
                        f"Forecast-aware temp using second_time: {predicted_temp:.1f}°C "
                        f"(current: {current_temp:.1f}, hours: {hours_to_second:.1f}, "
                        f"forecast_code: {forecast_code}, temp_trend: {temp_change:+.3f}°C/h, "
                        f"solar: {solar_radiation if solar_radiation else 'N/A'} W/m², "
                        f"humidity: {humidity if humidity else 'N/A'}%)"
                    )
                    return [round(predicted_temp, 1), 1]
                else:
                    _LOGGER.debug(
                        f"second_time has negative minutes: {minutes_to_second}. "
                        f"This indicates old forecast data. Detail sensor needs to update."
                    )
            except (ValueError, TypeError, IndexError) as e:
                _LOGGER.debug(f"Error calculating from second_time: {e}")

        _LOGGER.debug(
            "No valid time intervals found for temperature forecast. "
            "Check that detail sensors are updating correctly."
        )
        return ["unavailable", -1]

    def _calculate_sea_level_pressure(
        self, pressure: float, temperature: float, elevation: float
    ) -> float:
        """Calculate sea level pressure from station pressure."""
        return calculate_sea_level_pressure(pressure, temperature, elevation)

    def _calculate_wind_data(
        self, wind_direction: float | None, wind_speed: float, hemisphere: str = "north"
    ) -> list:
        """Calculate wind direction data (direction None: no wind correction)."""
        wind_fak, wind_speed_fak = zambretti_wind_factors(wind_direction, wind_speed, hemisphere)
        if wind_direction is None:
            wind_direction = 0.0

        # Wind direction text
        dir_text = self._get_wind_direction_text(wind_direction)

        return [wind_fak, wind_direction, dir_text, wind_speed_fak]

    def _get_wind_direction_text(self, degrees: float) -> str:
        """Convert degrees to compass direction."""
        directions = [
            ("N", 348.75, 11.25),
            ("NNE", 11.25, 33.75),
            ("NE", 33.75, 56.25),
            ("ENE", 56.25, 78.75),
            ("E", 78.75, 101.25),
            ("ESE", 101.25, 123.75),
            ("SE", 123.75, 146.25),
            ("SSE", 146.25, 168.75),
            ("S", 168.75, 191.25),
            ("SSW", 191.25, 213.75),
            ("SW", 213.75, 236.25),
            ("WSW", 236.25, 258.75),
            ("W", 258.75, 281.25),
            ("WNW", 281.25, 303.75),
            ("NW", 303.75, 326.25),
            ("NNW", 326.25, 348.75),
        ]

        for direction, start, end in directions:
            if start > end:  # Handle wraparound for North
                if degrees > start or degrees <= end:
                    return direction
            elif start < degrees <= end:
                return direction

        return "N"

    def _get_current_condition(self, p0: float, lang_index: int) -> list:
        """Get current weather condition based on pressure.

        Pressure ranges based on WMO meteorological standards:
        - < 980 hPa: Stormy (deep cyclone, storms)
        - 980-1008 hPa: Rainy (low pressure, precipitation likely)
        - 1008-1015 hPa: Cloudy (slightly reduced pressure, cloudy)
        - 1015-1023 hPa: Mixed/Partly cloudy (normal pressure, variable cloudiness)
        - ≥ 1023 hPa: Sunny (high/very high pressure, clear)

        Note: 1013.25 hPa = standard atmospheric pressure at sea level

        NOTE: This is kept in sensor.py for reference/debugging (forecast_short_term attribute).
        However, weather.py does NOT use it in priority chain - it uses forecast models instead.

        Condition indices:
        0 = Stormy, 1 = Rainy, 2 = Cloudy, 3 = Mixed, 4 = Sunny, 5 = Extra Dry
        """
        if p0 < 980:
            condition_idx = 0  # Stormy
            pressure_idx = 0  # Low
        elif 980 <= p0 < 1008:
            condition_idx = 1  # Rainy
            pressure_idx = 0  # Low
        elif 1008 <= p0 < 1015:
            condition_idx = 2  # Cloudy
            pressure_idx = 1  # Normal
        elif 1015 <= p0 < 1023:
            condition_idx = 3  # Mixed/Partly cloudy
            pressure_idx = 1  # Normal
        else:  # p0 >= 1023
            condition_idx = 4  # Sunny
            pressure_idx = 2  # High

        return [
            CONDITIONS[condition_idx][lang_index],
            PRESSURE_SYSTEMS[pressure_idx][lang_index],
        ]

    def _get_pressure_trend(self, pressure_change: float, lang_index: int) -> list:
        """Get pressure trend text."""
        # Format: [German, English, Greek, Italian, Slovak]
        trend_texts = [
            ("fallend", "Falling", "πέφτοντας", "In diminuzione", "Klesajúci"),
            ("steigend", "Rising", "αυξανόμενη", "In aumento", "Stúpajúci"),
            ("stabil", "Steady", "σταθερή", "Stabile", "Stabilný"),
        ]

        if pressure_change <= PRESSURE_TREND_FALLING:
            trend_idx = 0
        elif pressure_change >= PRESSURE_TREND_RISING:
            trend_idx = 1
        else:
            trend_idx = 2

        return [trend_texts[trend_idx][lang_index], trend_idx]

    @property
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes


class LocalForecastPressureSensor(LocalWeatherForecastEntity):
    """Pressure sensor with proper device class."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_pressure"  # Match original YAML entity_id
        self._attr_name = "Local forecast Pressure"
        self._attr_device_class = SensorDeviceClass.ATMOSPHERIC_PRESSURE
        self._attr_native_unit_of_measurement = UnitOfPressure.HPA
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._state = None

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state
        if (last_state := await self.async_get_last_state()) is not None:
            try:
                self._state = float(last_state.state)
            except (ValueError, TypeError):
                pass

        # Track main sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._get_main_sensor_id()],
                self._handle_main_update,
            )
        )

        # Initial update
        await self._update_from_main()

    async def _update_from_main(self):
        """Update from main sensor."""
        main_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast"))
        if main_sensor and main_sensor.state != "unknown":
            p0 = main_sensor.attributes.get("p0")
            if p0 is not None:
                self._state = float(p0)

    async def _handle_main_update(self, event):
        """Handle main sensor updates."""
        await self._throttled_update(self._update_from_main)

    @property
    def native_value(self) -> float | None:
        """Return the state."""
        return self._state


class LocalForecastTemperatureSensor(LocalWeatherForecastEntity):
    """Temperature sensor with proper device class."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_temperature"  # Match original YAML entity_id
        self._attr_name = "Local forecast temperature"
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._state = None

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state
        if (last_state := await self.async_get_last_state()) is not None:
            try:
                self._state = float(last_state.state)
            except (ValueError, TypeError):
                pass

        # Track main sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._get_main_sensor_id()],
                self._handle_main_update,
            )
        )

        # Initial update
        await self._update_from_main()

    async def _update_from_main(self):
        """Update from main sensor."""
        main_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast"))
        if main_sensor and main_sensor.state != "unknown":
            temp = main_sensor.attributes.get("temperature")
            if temp is not None:
                self._state = float(temp)

    async def _handle_main_update(self, event):
        """Handle main sensor updates."""
        await self._throttled_update(self._update_from_main)

    @property
    def native_value(self) -> float | None:
        """Return the state."""
        return self._state


class LocalForecastPressureChangeSensor(LocalWeatherForecastEntity):
    """Pressure change statistics sensor."""

    # The rolling history is needed only for restore after restart (restore
    # state keeps all attributes); don't write it to the recorder database
    # on every state change.
    _unrecorded_attributes = frozenset(
        {"history", "history_count", "oldest_reading", "newest_reading"}
    )

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_pressurechange"  # Match original YAML entity_id (no underscore!)
        self._attr_name = "Local forecast PressureChange"
        self._attr_device_class = SensorDeviceClass.ATMOSPHERIC_PRESSURE
        self._attr_native_unit_of_measurement = UnitOfPressure.HPA
        self._attr_state_class = SensorStateClass.MEASUREMENT  # Enable statistics recording
        self._attr_icon = "mdi:trending-up"
        self._state = 0.0
        self._history = []
        self._step_candidates = []  # readings far from history (possible level step)
        self._time_span_min = None

        # Determine pressure source: track QFE (source sensor) when ABSOLUTE
        # to avoid temperature-dependent QNH conversion artifact at high elevations.
        # When RELATIVE, track internal QNH sensor (no conversion artifact).
        pressure_type = config_entry.data.get(CONF_PRESSURE_TYPE, DEFAULT_PRESSURE_TYPE)
        if pressure_type == PRESSURE_TYPE_RELATIVE:
            self._use_qfe = False
            self._source_sensor_id = resolve_entity_id(self.hass, "sensor.local_forecast_pressure")
        else:
            self._use_qfe = True
            self._source_sensor_id = config_entry.data.get(CONF_PRESSURE_SENSOR, resolve_entity_id(self.hass, "sensor.local_forecast_pressure"))

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state AND history
        if (last_state := await self.async_get_last_state()) is not None:
            try:
                self._state = float(last_state.state)

                # Restore history from attributes
                if last_state.attributes.get("history"):
                    restored_history = []
                    for entry in last_state.attributes["history"]:
                        try:
                            # entry format: [timestamp_iso, pressure_value]
                            timestamp = _parse_history_timestamp(entry[0])
                            pressure = float(entry[1])
                            restored_history.append((timestamp, pressure))
                        except (ValueError, TypeError, IndexError):
                            continue

                    if restored_history:
                        self._history = restored_history
                        _LOGGER.debug(
                            f"PressureChange: Restored {len(self._history)} historical values from previous session"
                        )
            except (ValueError, TypeError):
                pass

        # Upgrade guard: restored history may contain QNH values (~1021 hPa)
        # while sensor now tracks QFE (~897 hPa). The 124 hPa gap would trigger
        # spike rejection on every new reading, permanently blocking updates.
        if self._use_qfe and self._history:
            source_state = self.hass.states.get(self._source_sensor_id)
            if source_state and source_state.state not in ("unknown", "unavailable"):
                try:
                    current_qfe = float(source_state.state)
                    unit = source_state.attributes.get("unit_of_measurement")
                    if unit and unit != UnitOfPressure.HPA:
                        current_qfe = UnitConverter.convert_pressure(current_qfe, unit)
                    last_stored = self._history[-1][1]
                    if abs(current_qfe - last_stored) > PRESSURE_SPIKE_LIMIT:
                        _LOGGER.info(
                            "PressureChange: Clearing restored history — stored values ~%.1f hPa "
                            "but source sensor reads %.1f hPa (QNH→QFE transition after upgrade)",
                            last_stored, current_qfe,
                        )
                        self._history = []
                        self._state = 0.0
                except (ValueError, TypeError):
                    pass

        # Track pressure sensor — source QFE when ABSOLUTE, internal QNH when RELATIVE
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._source_sensor_id],
                self._handle_pressure_update,
            )
        )
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_refresh, TREND_REFRESH)
        )

        # Add initial pressure value to history (only if history is empty)
        if not self._history:
            pressure_sensor = self.hass.states.get(self._source_sensor_id)
            if pressure_sensor and pressure_sensor.state not in ("unknown", "unavailable"):
                try:
                    pressure = float(pressure_sensor.state)
                    # Convert to hPa if tracking source sensor with non-hPa unit
                    if self._use_qfe:
                        unit = pressure_sensor.attributes.get("unit_of_measurement")
                        if unit and unit != UnitOfPressure.HPA:
                            pressure = UnitConverter.convert_pressure(pressure, unit)
                    timestamp = dt_util.utcnow()
                    self._history.append((timestamp, pressure))
                    _LOGGER.debug(
                        f"Pressure change sensor initialized with {pressure} hPa at {timestamp}"
                    )
                except (ValueError, TypeError):
                    pass

    @callback
    def _handle_pressure_update(self, event):
        """Handle pressure sensor updates."""
        new_state = event.data.get("new_state")
        if new_state and new_state.state not in ("unknown", "unavailable"):
            try:
                pressure = float(new_state.state)

                # Convert to hPa if tracking source QFE sensor with non-hPa unit
                if self._use_qfe:
                    unit = new_state.attributes.get("unit_of_measurement")
                    if unit and unit != UnitOfPressure.HPA:
                        pressure = UnitConverter.convert_pressure(pressure, unit)

                timestamp = dt_util.utcnow()

                # AWS Quality Control: reject invalid readings
                if math.isnan(pressure) or math.isinf(pressure):
                    _LOGGER.debug("PressureChange: Rejected reading (reason: NaN/Inf)")
                    return
                if pressure <= 0:
                    _LOGGER.debug("PressureChange: Rejected reading %.1f hPa (reason: non-positive)", pressure)
                    return
                if pressure < PRESSURE_QC_MIN or pressure > PRESSURE_QC_MAX:
                    _LOGGER.debug(
                        "PressureChange: Rejected reading %.1f hPa (reason: out of range [%.0f-%.0f])",
                        pressure, PRESSURE_QC_MIN, PRESSURE_QC_MAX,
                    )
                    return
                if self._history and abs(pressure - self._history[-1][1]) > PRESSURE_SPIKE_LIMIT:
                    if self._confirm_level_step(timestamp, pressure, tolerance=1.0):
                        _LOGGER.info(
                            "PressureChange: accepted new pressure level %.1f hPa after %d "
                            "consistent readings (previous %.1f) - sensor replaced/recalibrated",
                            pressure, LEVEL_STEP_CONFIRMATIONS, self._history[-1][1],
                        )
                        self._history = list(self._step_candidates)
                        self._step_candidates = []
                        self._state = 0.0
                        self.async_write_ha_state()
                        return
                    _LOGGER.debug(
                        "PressureChange: Rejected reading %.1f hPa (reason: spike from previous %.1f)",
                        pressure, self._history[-1][1],
                    )
                    return
                self._step_candidates = []

                _LOGGER.debug(f"PressureChange: New pressure reading: {pressure} hPa at {timestamp}")

                # Add to history
                self._history.append((timestamp, pressure))

                # Readings of the last 3 hours (plus the one before them, which
                # holds until the next reading); at least PRESSURE_MIN_RECORDS
                self._history = _prune_history(self._history, timestamp, 180, PRESSURE_MIN_RECORDS)
                if self._recalculate(timestamp):
                    self.async_write_ha_state()

            except (ValueError, TypeError) as e:
                _LOGGER.debug(f"PressureChange: Error processing update: {e}")
                pass

    def _recalculate(self, now: datetime) -> bool:
        """3-hour pressure tendency (WMO SYNOP group 5appp) at ``now``.

        P(now) - P(3 h ago), both from the sample-and-hold series. A shorter
        span (right after the first start) is scaled to 3 h from 60 minutes
        on. Returns True if the tendency was computed.
        """
        series = held_series(self._history, now, 180)
        if len(series) < 2:
            return False
        time_span = (series[-1][0] - series[0][0]).total_seconds() / 60.0
        if time_span <= 0:
            return False
        change = series[-1][1] - series[0][1]
        if time_span >= 60.0:
            change *= 180.0 / time_span
        self._state = round(change, 2) + 0.0  # + 0.0: no -0.0
        self._time_span_min = round(time_span, 1)
        return True

    async def _async_refresh(self, now=None) -> None:
        """Recompute while the pressure holds its value (no new readings)."""
        if self._recalculate(dt_util.utcnow()):
            self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """Return the state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        # Save history in ISO format for persistence across restarts
        history_data = [
            [ts.isoformat(), pressure]
            for ts, pressure in self._history
        ]
        return {
            "history": history_data,
            "history_count": len(self._history),
            "oldest_reading": self._history[0][0].isoformat() if self._history else None,
            "newest_reading": self._history[-1][0].isoformat() if self._history else None,
            "time_span_minutes": self._time_span_min,
        }


class LocalForecastTemperatureChangeSensor(LocalWeatherForecastEntity):
    """Temperature change statistics sensor."""

    # The rolling history is needed only for restore after restart (restore
    # state keeps all attributes); don't write it to the recorder database
    # on every state change.
    _unrecorded_attributes = frozenset(
        {"history", "history_count", "oldest_reading", "newest_reading"}
    )

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_temperaturechange"  # Match original YAML entity_id (no underscore!)
        self._attr_name = "Local forecast TemperatureChange"
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        self._attr_state_class = SensorStateClass.MEASUREMENT  # Enable statistics recording
        self._attr_icon = "mdi:thermometer-lines"
        self._state = 0.0
        self._history = []
        self._step_candidates = []  # readings far from history (possible level step)
        self._time_span_min = None

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state AND history
        if (last_state := await self.async_get_last_state()) is not None:
            try:
                self._state = float(last_state.state)

                # Restore history from attributes
                if last_state.attributes.get("history"):
                    restored_history = []
                    for entry in last_state.attributes["history"]:
                        try:
                            # entry format: [timestamp_iso, temperature_value]
                            timestamp = _parse_history_timestamp(entry[0])
                            temperature = float(entry[1])
                            restored_history.append((timestamp, temperature))
                        except (ValueError, TypeError, IndexError):
                            continue

                    if restored_history:
                        self._history = restored_history
                        _LOGGER.debug(
                            f"TemperatureChange: Restored {len(self._history)} historical values from previous session"
                        )
            except (ValueError, TypeError):
                pass

        # Track temperature sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [resolve_entity_id(self.hass, "sensor.local_forecast_temperature")],
                self._handle_temperature_update,
            )
        )
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_refresh, TREND_REFRESH)
        )

        # Add initial temperature value to history (only if history is empty)
        if not self._history:
            temp_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_temperature"))
            if temp_sensor and temp_sensor.state not in ("unknown", "unavailable"):
                try:
                    temperature = float(temp_sensor.state)
                    timestamp = dt_util.utcnow()
                    self._history.append((timestamp, temperature))
                    _LOGGER.debug(
                        f"Temperature change sensor initialized with {temperature}°C at {timestamp}"
                    )
                except (ValueError, TypeError):
                    pass

    @callback
    def _handle_temperature_update(self, event):
        """Handle temperature sensor updates."""
        new_state = event.data.get("new_state")
        if new_state and new_state.state not in ("unknown", "unavailable"):
            try:
                temperature = float(new_state.state)
                timestamp = dt_util.utcnow()

                # QC checks: reject invalid readings
                if math.isnan(temperature) or math.isinf(temperature):
                    _LOGGER.debug("TemperatureChange: Rejected reading (reason: NaN/Inf)")
                    return
                if temperature < TEMPERATURE_QC_MIN or temperature > TEMPERATURE_QC_MAX:
                    _LOGGER.debug(
                        "TemperatureChange: Rejected reading %.1f°C (reason: out of range [%.1f-%.1f])",
                        temperature, TEMPERATURE_QC_MIN, TEMPERATURE_QC_MAX,
                    )
                    return
                if self._history and abs(temperature - self._history[-1][1]) > TEMPERATURE_SPIKE_LIMIT:
                    if self._confirm_level_step(timestamp, temperature, tolerance=1.0):
                        _LOGGER.info(
                            "TemperatureChange: accepted new temperature level %.1f°C after %d "
                            "consistent readings (previous %.1f)",
                            temperature, LEVEL_STEP_CONFIRMATIONS, self._history[-1][1],
                        )
                        self._history = list(self._step_candidates)
                        self._step_candidates = []
                        self._state = 0.0
                        self.async_write_ha_state()
                        return
                    _LOGGER.debug(
                        "TemperatureChange: Rejected reading %.1f°C (reason: spike from previous %.1f)",
                        temperature, self._history[-1][1],
                    )
                    return
                self._step_candidates = []

                _LOGGER.debug(f"TemperatureChange: New temperature reading: {temperature}°C at {timestamp}")

                # Add to history
                self._history.append((timestamp, temperature))

                # Readings of the last hour (plus the one before it, which
                # holds until the next reading); at least TEMPERATURE_MIN_RECORDS
                self._history = _prune_history(self._history, timestamp, 60, TEMPERATURE_MIN_RECORDS)
                if self._recalculate(timestamp):
                    self.async_write_ha_state()

            except (ValueError, TypeError) as e:
                _LOGGER.debug(f"TemperatureChange: Error processing update: {e}")
                pass

    def _recalculate(self, now: datetime) -> bool:
        """Temperature trend (°C/h) over the last hour at ``now``.

        Least-squares slope of the sample-and-hold series resampled every
        TEMPERATURE_TREND_STEP minutes, so two readings a few minutes apart
        after a steady hour count as what they are (a small change), and the
        trend falls to 0 while the temperature holds. Needs at least
        TEMPERATURE_TREND_MIN_SPAN minutes. Returns True if computed.
        """
        series = held_series(self._history, now, 60)
        if len(series) < 2:
            return False
        t0 = series[0][0]
        span = (series[-1][0] - t0).total_seconds() / 60.0
        if span < TEMPERATURE_TREND_MIN_SPAN:
            return False
        times, values = [], []
        x, i = 0.0, 0
        while x <= span + 1e-9:
            when = t0 + timedelta(minutes=x)
            while i + 1 < len(series) and series[i + 1][0] <= when:
                i += 1
            times.append(x)
            values.append(series[i][1])
            x += TEMPERATURE_TREND_STEP
        n = len(times)
        t_mean = sum(times) / n
        v_mean = sum(values) / n
        denominator = sum((t - t_mean) ** 2 for t in times)
        if denominator <= 0:
            return False
        slope = sum((t - t_mean) * (v - v_mean) for t, v in zip(times, values)) / denominator
        self._state = round(slope * 60.0, 2) + 0.0  # + 0.0: no -0.0
        return True

    async def _async_refresh(self, now=None) -> None:
        """Recompute while the temperature holds its value (no new readings)."""
        if self._recalculate(dt_util.utcnow()):
            self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """Return the state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        # Save history in ISO format for persistence across restarts
        history_data = [
            [ts.isoformat(), temperature]
            for ts, temperature in self._history
        ]
        return {
            "history": history_data,
            "history_count": len(self._history),
            "oldest_reading": self._history[0][0].isoformat() if self._history else None,
            "newest_reading": self._history[-1][0].isoformat() if self._history else None,
        }


class LocalForecastZambrettiDetailSensor(LocalWeatherForecastEntity):
    """Zambretti forecast detail sensor."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_zambretti_detail"  # Match original YAML entity_id
        self._attr_name = "Local forecast zambretti detail"
        self._attr_icon = "mdi:weather-cloudy-arrow-right"
        self._state = None
        self._attributes = {}
        self._last_update_time = None

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state
        if (last_state := await self.async_get_last_state()) is not None:
            if last_state.state not in ("unknown", "unavailable"):
                self._state = last_state.state
                self._attributes = dict(last_state.attributes)
                # DO NOT restore last_update_time from old state - always use current time
                # to prevent negative time intervals in forecasts
                self._last_update_time = dt_util.now()

        # Track main sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._get_main_sensor_id()],
                self._handle_main_update,
            )
        )

        # Schedule periodic updates every 10 minutes to keep forecast times current
        from homeassistant.helpers.event import async_track_time_interval
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                self._periodic_update,
                timedelta(minutes=10),
            )
        )

        # Initial update
        await self._update_from_main()
        # Write state immediately
        self.async_write_ha_state()

    @callback
    def _periodic_update(self, now: datetime) -> None:
        """Periodic update to refresh forecast times."""
        if self._state and self._attributes:
            # Recalculate forecast times with current time
            current_time = dt_util.now()

            # SYNC: Re-synchronize reference time from pressure change sensor
            # This ensures consistent timing even during periodic updates
            pressure_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
            if pressure_change_sensor and pressure_change_sensor.last_updated:
                # Only update if pressure sensor was updated more recently
                if self._last_update_time is None or pressure_change_sensor.last_updated > self._last_update_time:
                    self._last_update_time = pressure_change_sensor.last_updated

            # Check if sun is below horizon for icon selection
            sun_state = self.hass.states.get("sun.sun")
            is_night = sun_state and sun_state.state == "below_horizon"

            # Get forecast states
            forecast_states = self._attributes.get("forecast", [3, 3])

            # Update icons based on current time of day
            icon_now = self._get_icon_for_forecast(forecast_states[0], is_night)
            icon_later = self._get_icon_for_forecast(forecast_states[1], is_night)

            # Recalculate dynamic timing
            first_time_data = self._calculate_interval_time(3, current_time)
            second_time_data = self._calculate_interval_time(9, current_time)

            # Update only the time-dependent attributes
            self._attributes["first_time"] = first_time_data
            self._attributes["second_time"] = second_time_data
            self._attributes["icons"] = (icon_now, icon_later)

            # Write updated state
            self.async_write_ha_state()

            _LOGGER.debug(
                f"Zambretti detail periodic update: first_time={first_time_data}, second_time={second_time_data}"
            )

    async def _update_from_main(self):
        """Update from main sensor."""
        main_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast"))
        if not main_sensor or main_sensor.state in ("unknown", "unavailable"):
            return

        attrs = main_sensor.attributes

        # Parse Zambretti forecast - expect list format: [text, number, letter]
        zambretti = attrs.get("forecast_zambretti")
        if not zambretti:
            return

        # Handle list format (original format)
        if isinstance(zambretti, list) and len(zambretti) >= 3:
            forecast_text = str(zambretti[0])
            try:
                forecast_num = int(zambretti[1])
            except (ValueError, TypeError):
                forecast_num = 0
            letter_code = str(zambretti[2])
        # Fallback: handle string format "text, number, letter" for compatibility
        elif isinstance(zambretti, str) and ", " in zambretti:
            parts = zambretti.split(", ")
            forecast_text = parts[0] if len(parts) > 0 else ""
            try:
                forecast_num = int(parts[1]) if len(parts) > 1 else 0
            except (ValueError, IndexError):
                forecast_num = 0
            letter_code = parts[2] if len(parts) > 2 else ""
        else:
            # Invalid format
            self._state = str(zambretti)
            self._attributes = {}
            return

        # SYNCHRONIZED TIME: Use main sensor's last update time for consistent timing
        # This ensures Zambretti and Negretti-Zambra detail sensors show same forecast times
        now = dt_util.now()

        # Try to get pressure change sensor's last update time as reference
        # This is when the forecast was actually calculated
        pressure_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
        if pressure_change_sensor and pressure_change_sensor.last_updated:
            reference_time = pressure_change_sensor.last_updated
        else:
            reference_time = now

        # Check if forecast actually changed (different number)
        forecast_changed = False
        if self._attributes:
            old_forecast_num = self._attributes.get("forecast_number")
            if old_forecast_num != forecast_num:
                forecast_changed = True

        # Update last_update_time if forecast changed OR if it's None
        # Use reference_time instead of now() for consistency
        if self._last_update_time is None or forecast_changed:
            self._last_update_time = reference_time

        # Map forecast number to weather states
        forecast_states = forecast_code_to_states(forecast_num)

        # Estimate rain probability based on states
        rain_prob = estimate_rain_probability(forecast_states)

        # Check if sun is below horizon for icon selection
        sun_state = self.hass.states.get("sun.sun")
        is_night = sun_state and sun_state.state == "below_horizon"

        # Get icons for both periods
        icon_now = self._get_icon_for_forecast(forecast_states[0], is_night)
        icon_later = self._get_icon_for_forecast(forecast_states[1], is_night)

        # Calculate dynamic timing
        first_time_data = self._calculate_interval_time(3, now)  # 3h for first interval
        second_time_data = self._calculate_interval_time(9, now)  # 9h for second interval

        # Set state and attributes
        self._state = forecast_text
        self._attributes = {
            "forecast_text": forecast_text,
            "forecast_number": forecast_num,
            "letter_code": letter_code,
            "forecast": forecast_states,  # List format [state_6h, state_12h]
            "icons": (icon_now, icon_later),  # Tuple format
            "rain_prob": rain_prob,  # List format [prob_6h, prob_12h]
            "first_time": first_time_data,  # List format ["HH:MM", minutes]
            "second_time": second_time_data,  # List format ["HH:MM", minutes]
        }

    def _calculate_interval_time(self, base_hours: int, current_time: datetime) -> list:
        """Calculate time to forecast interval with correction for old forecasts."""
        if self._last_update_time is None:
            self._last_update_time = current_time

        # Calculate time since last update in minutes
        time_since_update = (current_time - self._last_update_time).total_seconds() / 60

        # If forecast is very old (more than base_hours), reset the forecast time
        # This prevents negative time intervals and keeps forecasts current
        if time_since_update >= base_hours * 60:
            # Reset the update time to current - treat forecast as starting now
            self._last_update_time = current_time
            time_since_update = 0
            _LOGGER.debug(
                f"Zambretti forecast interval passed ({time_since_update:.1f} min > {base_hours * 60} min). "
                f"Resetting forecast reference time to current time."
            )

        # Calculate minutes remaining to this interval
        time_to_interval = base_hours * 60 - time_since_update
        target_time = current_time + timedelta(minutes=time_to_interval)
        time_string = target_time.strftime("%H:%M")

        return [time_string, round(time_to_interval, 2)]

    async def _handle_main_update(self, event):
        """Handle main sensor updates."""
        await self._throttled_update(self._update_from_main, throttle=False)

    def _get_icon_for_forecast(self, state: int, is_night: bool = False) -> str:
        """Map weather state to icon."""
        # Icon mapping: [day_icon, night_icon]
        icon_map = {
            0: ("mdi:weather-sunny", "mdi:weather-night"),
            1: ("mdi:weather-partly-cloudy", "mdi:weather-night-partly-cloudy"),
            2: ("mdi:weather-partly-rainy", "mdi:weather-partly-rainy"),
            3: ("mdi:weather-cloudy", "mdi:weather-cloudy"),
            4: ("mdi:weather-rainy", "mdi:weather-rainy"),
            5: ("mdi:weather-pouring", "mdi:weather-pouring"),
            6: ("mdi:weather-lightning-rainy", "mdi:weather-lightning-rainy"),
        }
        icons = icon_map.get(state, ("mdi:weather-cloudy", "mdi:weather-cloudy"))
        return icons[1] if is_night else icons[0]

    @property
    def native_value(self) -> str | None:
        """Return the state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes


class LocalForecastSagerDetailSensor(_SagerSkyMixin, LocalWeatherForecastEntity):
    """Sager Weathercaster forecast detail sensor."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_sager_detail"
        self._attr_name = "Local forecast Sager detail"
        self._attr_icon = "mdi:weather-windy"
        self._state = None
        self._attributes = {}

    async def async_added_to_hass(self) -> None:
        """Follow the main sensor (it feeds the Sager tracker) and the weather entity."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [
                    self._get_main_sensor_id(),
                    resolve_entity_id(self.hass, "weather.local_weather_forecast_weather"),
                ],
                self._handle_main_update,
            )
        )
        await self.async_update()
        self.async_write_ha_state()

    async def _handle_main_update(self, event) -> None:
        await self._throttled_update(self.async_update, throttle=False)

    async def async_update(self, now=None) -> None:
        """Sager forecast: the weather entity's, else computed here.

        Showing the weather entity's own result keeps both identical (they
        were computed minutes apart, and the sky can change in between).
        """
        weather = self.hass.states.get(
            resolve_entity_id(self.hass, "weather.local_weather_forecast_weather")
        )
        w_attrs = weather.attributes if weather is not None else {}
        if now is None and w_attrs.get("sager_status") is not None:
            forecast = w_attrs.get("forecast_sager")
            ok = isinstance(forecast, (list, tuple)) and len(forecast) >= 3
            self._state = forecast[0] if ok else None
            self._attributes = {
                "letter": forecast[2] if ok else None,
                "code": forecast[1] if ok else None,
                "wind_forecast": w_attrs.get("sager_wind_forecast"),
                "status": w_attrs.get("sager_status"),
                "sky_source": w_attrs.get("sager_sky_source"),
            }
            return
        result, status, sky_source = self._sager_state(now=now)
        attrs = sager_attributes(
            result,
            status,
            sky_source,
            self._sager_latitude(),
            get_language_index(self.hass),
            get_sager_tracker(self.hass, self.config_entry.entry_id).latest_wind_speed,
        )
        forecast = attrs["forecast_sager"]
        self._state = forecast[0] if forecast else None
        self._attributes = {
            "letter": result.letter if result is not None else None,
            "code": result.code if result is not None else None,
            "wind_forecast": attrs["sager_wind_forecast"],
            "status": status,
            "sky_source": sky_source,
        }

    @property
    def native_value(self) -> str | None:
        """Return the Sager forecast text."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes


class LocalForecastNegZamDetailSensor(LocalWeatherForecastEntity):
    """Negretti & Zambra forecast detail sensor."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_neg_zam_detail"  # Match original YAML entity_id
        self._attr_name = "Local forecast neg_zam detail"
        self._attr_icon = "mdi:weather-cloudy-clock"
        self._state = None
        self._attributes = {}
        self._last_update_time = None

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Restore previous state
        if (last_state := await self.async_get_last_state()) is not None:
            if last_state.state not in ("unknown", "unavailable"):
                self._state = last_state.state
                self._attributes = dict(last_state.attributes)
                # DO NOT restore last_update_time from old state - always use current time
                # to prevent negative time intervals in forecasts
                self._last_update_time = dt_util.now()

        # Track main sensor
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._get_main_sensor_id()],
                self._handle_main_update,
            )
        )

        # Schedule periodic updates every 10 minutes to keep forecast times current
        from homeassistant.helpers.event import async_track_time_interval
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                self._periodic_update,
                timedelta(minutes=10),
            )
        )

        # Initial update - always update from main sensor
        await self._update_from_main()
        # Write state immediately
        self.async_write_ha_state()

    @callback
    def _periodic_update(self, now: datetime) -> None:
        """Periodic update to refresh forecast times."""
        if self._state and self._attributes:
            # Recalculate forecast times with current time
            current_time = dt_util.now()

            # SYNC: Re-synchronize reference time from pressure change sensor
            # This ensures consistent timing even during periodic updates
            pressure_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
            if pressure_change_sensor and pressure_change_sensor.last_updated:
                # Only update if pressure sensor was updated more recently
                if self._last_update_time is None or pressure_change_sensor.last_updated > self._last_update_time:
                    self._last_update_time = pressure_change_sensor.last_updated

            # Check if sun is below horizon for icon selection
            sun_state = self.hass.states.get("sun.sun")
            is_night = sun_state and sun_state.state == "below_horizon"

            # Get forecast states
            forecast_states = self._attributes.get("forecast", [3, 3])

            # Update icons based on current time of day
            icon_now = self._get_icon_for_forecast(forecast_states[0], is_night)
            icon_later = self._get_icon_for_forecast(forecast_states[1], is_night)

            # Recalculate dynamic timing
            first_time_data = self._calculate_interval_time(3, current_time)
            second_time_data = self._calculate_interval_time(9, current_time)

            # Update only the time-dependent attributes
            self._attributes["first_time"] = first_time_data
            self._attributes["second_time"] = second_time_data
            self._attributes["icons"] = (icon_now, icon_later)

            # Write updated state
            self.async_write_ha_state()

            _LOGGER.debug(
                f"Negretti detail periodic update: first_time={first_time_data}, second_time={second_time_data}"
            )

    async def _update_from_main(self):
        """Update from main sensor."""
        main_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast"))
        if not main_sensor or main_sensor.state in ("unknown", "unavailable"):
            return

        attrs = main_sensor.attributes

        # Parse Negretti-Zambra forecast - expect list format: [text, number, letter]
        neg_zam = attrs.get("forecast_neg_zam")
        if not neg_zam:
            return

        # Handle list format (original format)
        if isinstance(neg_zam, list) and len(neg_zam) >= 3:
            forecast_text = str(neg_zam[0])
            try:
                forecast_num = int(neg_zam[1])
            except (ValueError, TypeError):
                forecast_num = 0
            letter_code = str(neg_zam[2])
        # Fallback: handle string format "text, number, letter" for compatibility
        elif isinstance(neg_zam, str) and ", " in neg_zam:
            parts = neg_zam.split(", ")
            forecast_text = parts[0] if len(parts) > 0 else ""
            try:
                forecast_num = int(parts[1]) if len(parts) > 1 else 0
            except (ValueError, IndexError):
                forecast_num = 0
            letter_code = parts[2] if len(parts) > 2 else ""
        else:
            # Invalid format
            self._state = str(neg_zam)
            self._attributes = {}
            return

        # SYNCHRONIZED TIME: Use main sensor's last update time for consistent timing
        # This ensures Zambretti and Negretti-Zambra detail sensors show same forecast times
        now = dt_util.now()

        # Try to get pressure change sensor's last update time as reference
        # This is when the forecast was actually calculated
        pressure_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
        if pressure_change_sensor and pressure_change_sensor.last_updated:
            reference_time = pressure_change_sensor.last_updated
        else:
            reference_time = now

        # Check if forecast actually changed (different number)
        forecast_changed = False
        if self._attributes:
            old_forecast_num = self._attributes.get("forecast_number")
            if old_forecast_num != forecast_num:
                forecast_changed = True

        # Update last_update_time if forecast changed OR if it's None
        # Use reference_time instead of now() for consistency
        if self._last_update_time is None or forecast_changed:
            self._last_update_time = reference_time

        # Map forecast number to weather states (slightly different from Zambretti)
        forecast_states = forecast_code_to_states(forecast_num)

        # Estimate rain probability based on states
        rain_prob = estimate_rain_probability(forecast_states)

        # Check if sun is below horizon for icon selection
        sun_state = self.hass.states.get("sun.sun")
        is_night = sun_state and sun_state.state == "below_horizon"

        # Get icons for both periods
        icon_now = self._get_icon_for_forecast(forecast_states[0], is_night)
        icon_later = self._get_icon_for_forecast(forecast_states[1], is_night)

        # Calculate dynamic timing
        first_time_data = self._calculate_interval_time(3, now)  # 3h for first interval
        second_time_data = self._calculate_interval_time(9, now)  # 9h for second interval

        # Set state and attributes
        self._state = forecast_text
        self._attributes = {
            "forecast_text": forecast_text,
            "forecast_number": forecast_num,
            "letter_code": letter_code,
            "forecast": forecast_states,  # List format [state_6h, state_12h]
            "icons": (icon_now, icon_later),  # Tuple format
            "rain_prob": rain_prob,  # List format [prob_6h, prob_12h]
            "first_time": first_time_data,  # List format ["HH:MM", minutes]
            "second_time": second_time_data,  # List format ["HH:MM", minutes]
        }

    def _calculate_interval_time(self, base_hours: int, current_time: datetime) -> list:
        """Calculate time to forecast interval with correction for old forecasts."""
        if self._last_update_time is None:
            self._last_update_time = current_time

        # Calculate time since last update in minutes
        time_since_update = (current_time - self._last_update_time).total_seconds() / 60

        # If forecast is very old (more than base_hours), reset the forecast time
        # This prevents negative time intervals and keeps forecasts current
        if time_since_update >= base_hours * 60:
            # Reset the update time to current - treat forecast as starting now
            self._last_update_time = current_time
            time_since_update = 0
            _LOGGER.debug(
                f"Negretti forecast interval passed ({time_since_update:.1f} min > {base_hours * 60} min). "
                f"Resetting forecast reference time to current time."
            )

        # Calculate minutes remaining to this interval
        time_to_interval = base_hours * 60 - time_since_update
        target_time = current_time + timedelta(minutes=time_to_interval)
        time_string = target_time.strftime("%H:%M")

        return [time_string, round(time_to_interval, 2)]

    async def _handle_main_update(self, event):
        """Handle main sensor updates."""
        await self._throttled_update(self._update_from_main, throttle=False)

    def _get_icon_for_forecast(self, state: int, is_night: bool = False) -> str:
        """Map weather state to icon."""
        # Icon mapping: [day_icon, night_icon]
        icon_map = {
            0: ("mdi:weather-sunny", "mdi:weather-night"),
            1: ("mdi:weather-partly-cloudy", "mdi:weather-night-partly-cloudy"),
            2: ("mdi:weather-partly-rainy", "mdi:weather-partly-rainy"),
            3: ("mdi:weather-cloudy", "mdi:weather-cloudy"),
            4: ("mdi:weather-rainy", "mdi:weather-rainy"),
            5: ("mdi:weather-pouring", "mdi:weather-pouring"),
            6: ("mdi:weather-lightning-rainy", "mdi:weather-lightning-rainy"),
        }
        icons = icon_map.get(state, ("mdi:weather-cloudy", "mdi:weather-cloudy"))
        return icons[1] if is_night else icons[0]

    @property
    def native_value(self) -> str | None:
        """Return the state."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes


# ==============================================================================
# ENHANCED SENSORS - Modern sensor integration with classical algorithms
# ==============================================================================


class LocalForecastEnhancedSensor(_SagerSkyMixin, LocalWeatherForecastEntity):
    """Enhanced forecast sensor combining algorithms with modern sensors."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the enhanced forecast sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_enhanced"
        self._attr_name = "Local forecast Enhanced"
        self._attr_icon = "mdi:weather-partly-rainy"
        self._startup_retry_count = 0
        self._state = None  # Initialize state
        self._attributes = {}

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass - schedule delayed update for startup."""
        await super().async_added_to_hass()

        # Track weather entity and main sensor changes for automatic updates
        entities_to_track = [
            resolve_entity_id(self.hass, "weather.local_weather_forecast_weather"),  # Weather entity
            resolve_entity_id(self.hass, "sensor.local_forecast"),  # Main forecast sensor
            resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"),  # Detail sensor with 10-min timer
            resolve_entity_id(self.hass, "sensor.local_forecast_neg_zam_detail"),    # Detail sensor with 10-min timer
        ]

        # Track ALL configured sensors for automatic updates
        # Only PRESSURE is truly required (in config.data)
        # All others are optional enhancements (in config.options)
        sensors_to_check = [
            (CONF_PRESSURE_SENSOR, True),       # Only required sensor (config.data)
            (CONF_TEMPERATURE_SENSOR, False),   # Optional - for sea level pressure conversion
            (CONF_HUMIDITY_SENSOR, False),      # Optional - for dew point, fog detection
            (CONF_WIND_SPEED_SENSOR, False),    # Optional - for wind factor, Beaufort scale
            (CONF_WIND_DIRECTION_SENSOR, False),# Optional - for wind factor adjustment
            (CONF_WIND_GUST_SENSOR, False),     # Optional - for atmosphere stability
            (CONF_RAIN_RATE_SENSOR, False),     # Optional - for rain probability enhancement
        ]

        for sensor_key, use_data in sensors_to_check:
            if use_data:
                sensor_id = self.config_entry.data.get(sensor_key)
            else:
                sensor_id = self.config_entry.options.get(sensor_key) or self.config_entry.data.get(sensor_key)

            if sensor_id:
                entities_to_track.append(sensor_id)
                _LOGGER.debug(f"Enhanced: Tracking sensor {sensor_key}: {sensor_id}")

        # Set up state change tracking
        _LOGGER.debug(f"Enhanced: Tracking {len(entities_to_track)} entities for automatic updates")
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, entities_to_track, self._handle_sensor_update
            )
        )

        # Schedule initial update after HA has finished starting up
        async def _initial_update(_hass):
            _LOGGER.debug("Enhanced: Running startup update")
            await self.async_update()
            self.async_write_ha_state()

        self.async_on_remove(async_at_start(self.hass, _initial_update))

    async def _handle_sensor_update(self, event):
        """Handle source sensor state changes."""
        await self._throttled_update(self.async_update)

    @property
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes

    def _get_beaufort_number(self, wind_speed: float) -> int:
        """Get Beaufort scale number from wind speed (m/s)."""
        return get_beaufort_number(wind_speed)

    def _get_beaufort_wind_type(self, wind_speed: float) -> str:
        """Get wind type description from Beaufort scale (multilingual)."""
        beaufort = get_beaufort_number(wind_speed)
        return get_wind_type(self.hass, beaufort)

    def _get_atmosphere_stability(self, wind_speed: float, gust_ratio: float | None) -> str:
        """Determine atmospheric stability based on wind speed and gust ratio."""
        return get_atmosphere_stability(wind_speed, gust_ratio)

    async def async_update(self) -> None:
        """Update the enhanced forecast."""
        # Get forecast model from config (options first, then data fallback, then default)
        forecast_model = (
            self.config_entry.options.get(CONF_FORECAST_MODEL)
            or self.config_entry.data.get(CONF_FORECAST_MODEL)
            or FORECAST_MODEL_ENHANCED
        )
        _LOGGER.debug(f"Enhanced: Using forecast model: {forecast_model}")

        # Get base forecasts from detail sensors (they update independently)
        zambretti_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"))
        negretti_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_neg_zam_detail"))

        if zambretti_sensor and zambretti_sensor.state not in ("unknown", "unavailable"):
            # ✅ SIMPLIFIED: Format is now [text, code]
            zambretti = [
                zambretti_sensor.state,
                zambretti_sensor.attributes.get("forecast_number", 0)
            ]
            _LOGGER.debug(f"Enhanced: Zambretti from detail sensor - {zambretti[0]} (code={zambretti[1]})")
        else:
            _LOGGER.debug("Enhanced: Zambretti detail sensor unavailable, using defaults")
            zambretti = ["Unknown", 0]

        if negretti_sensor and negretti_sensor.state not in ("unknown", "unavailable"):
            # ✅ SIMPLIFIED: Format is now [text, code]
            negretti = [
                negretti_sensor.state,
                negretti_sensor.attributes.get("forecast_number", 0)
            ]
            _LOGGER.debug(f"Enhanced: Negretti from detail sensor - {negretti[0]} (code={negretti[1]})")
        else:
            _LOGGER.debug("Enhanced: Negretti detail sensor unavailable, using defaults")
            negretti = ["Unknown", 0]

        # Get sensor values from weather entity first for consistency
        # Weather entity handles dewpoint sensor priority: uses sensor if exists, else calculates
        temp = None
        dewpoint = None
        humidity = None

        weather_entity = self.hass.states.get(resolve_entity_id(self.hass, "weather.local_weather_forecast_weather"))
        if weather_entity and weather_entity.state not in ("unknown", "unavailable"):
            # Get temperature from weather entity
            temp_attr = weather_entity.attributes.get("temperature")
            if temp_attr is not None:
                try:
                    temp = float(temp_attr)
                    _LOGGER.debug(f"Enhanced: Using temperature from weather entity: {temp}°C")
                except (ValueError, TypeError):
                    pass

            # Get dewpoint from weather entity (already handles dewpoint sensor priority)
            dewpoint_attr = weather_entity.attributes.get("dew_point")
            if dewpoint_attr is not None:
                try:
                    dewpoint = float(dewpoint_attr)
                    _LOGGER.debug(f"Enhanced: Using dew_point from weather entity: {dewpoint}°C")
                except (ValueError, TypeError):
                    pass

            # Get humidity from weather entity
            humidity_attr = weather_entity.attributes.get("humidity")
            if humidity_attr is not None:
                try:
                    humidity = float(humidity_attr)
                    _LOGGER.debug(f"Enhanced: Using humidity from weather entity: {humidity}%")
                except (ValueError, TypeError):
                    pass

        # Fallback: use configured sensors if weather entity not available
        if temp is None:
            temp = await self._get_sensor_value(
                self.config_entry.data.get(CONF_TEMPERATURE_SENSOR) or "", 15.0, sensor_type="temperature"
            )
            _LOGGER.debug(f"Enhanced: Fallback - temperature from configured sensor: {temp}°C")

        if humidity is None:
            humidity_sensor = self.config_entry.options.get(CONF_HUMIDITY_SENSOR) or self.config_entry.data.get(CONF_HUMIDITY_SENSOR) or ""
            if humidity_sensor:
                _LOGGER.debug(f"Enhanced: Fallback - fetching humidity from {humidity_sensor}")
                humidity = await self._get_sensor_value(humidity_sensor, None, use_history=True, sensor_type="humidity")
                _LOGGER.debug(f"Enhanced: Fallback - humidity value = {humidity}")
            else:
                _LOGGER.debug("Enhanced: No humidity sensor configured!")

        # Calculate dewpoint if not available from weather entity
        if dewpoint is None and temp is not None and humidity is not None:
            # Type guard - ensure we have valid float values
            if isinstance(temp, (int, float)) and isinstance(humidity, (int, float)):
                dewpoint = calculate_dewpoint(temp, humidity)
                _LOGGER.debug(f"Enhanced: Fallback - calculated dewpoint: {dewpoint}°C")

        # Calculate spread
        dewpoint_spread = None
        if temp is not None and dewpoint is not None:
            dewpoint_spread = temp - dewpoint
            _LOGGER.debug(f"Enhanced: ✓ SPREAD: {temp}°C - {dewpoint}°C = {dewpoint_spread:.1f}°C")
        else:
            _LOGGER.debug(f"Enhanced: ✗ Cannot calculate spread - temp={temp}, dewpoint={dewpoint}, humidity={humidity}")

        # Get wind gust ratio
        wind_speed = await self._get_sensor_value(
            self.config_entry.data.get(CONF_WIND_SPEED_SENSOR) or "", 0.0, use_history=True, sensor_type="wind_speed"
        )
        # Enhanced sensors are in options, not data!
        wind_gust_sensor_id = self.config_entry.options.get(CONF_WIND_GUST_SENSOR) or self.config_entry.data.get(CONF_WIND_GUST_SENSOR) or ""
        _LOGGER.debug(f"Enhanced: Config wind gust sensor = {wind_gust_sensor_id}, wind_speed = {wind_speed} m/s")
        gust_ratio = None
        wind_gust = None
        if wind_gust_sensor_id and wind_speed and wind_speed > 0.1:
            _LOGGER.debug(f"Enhanced: Fetching wind gust from {wind_gust_sensor_id}, wind_speed={wind_speed} m/s")
            wind_gust = await self._get_sensor_value(wind_gust_sensor_id, None, use_history=True, sensor_type="wind_speed")
            if wind_gust is not None and isinstance(wind_gust, (int, float)) and wind_speed is not None and wind_speed > 0.1:
                gust_ratio = wind_gust / wind_speed
                _LOGGER.debug(f"Enhanced: Calculated gust_ratio={gust_ratio:.2f} (gust={wind_gust} m/s, speed={wind_speed} m/s)")
            else:
                _LOGGER.debug(f"Enhanced: Wind gust sensor returned None")
        else:
            if not wind_gust_sensor_id:
                _LOGGER.debug("Enhanced: No wind gust sensor configured!")
            else:
                _LOGGER.debug(f"Enhanced: Wind speed too low ({wind_speed} m/s), skipping gust ratio")

        # Determine wind type based on Beaufort scale
        wind_type = self._get_beaufort_wind_type(wind_speed or 0.0)
        wind_beaufort_number = self._get_beaufort_number(wind_speed or 0.0)

        # Determine atmospheric stability based on gust ratio and wind speed
        atmosphere_stability = self._get_atmosphere_stability(wind_speed or 0.0, gust_ratio)

        # Calculate adjustments
        adjustments = []
        adjustment_details = []

        # Humidity adjustment
        if humidity is not None:
            if humidity > 85:
                adjustments.append("high_humidity")
                adjustment_details.append(get_adjustment_text(self.hass, "high_humidity", f"{humidity:.1f}"))
            elif humidity < 40:
                adjustments.append("low_humidity")
                adjustment_details.append(get_adjustment_text(self.hass, "low_humidity", f"{humidity:.1f}"))

        # Dewpoint spread adjustment (fog/precipitation risk)
        # Same level as the fog_risk attribute (get_fog_risk, uses humidity);
        # spread alone said "high" while fog_risk said "medium"
        if dewpoint_spread is not None:
            fog_key = fog_adjustment_key(temp, dewpoint, humidity)
            if fog_key is not None:
                adjustments.append(fog_key)
                adjustment_details.append(get_adjustment_text(self.hass, fog_key, f"{dewpoint_spread:.1f}"))

        # Atmospheric stability (gust ratio)
        # Only evaluate for significant wind speeds (>3 m/s)
        # Low wind speeds naturally have higher gust ratios without indicating instability
        # Example: 0.8 m/s wind with 1.1 m/s gusts = ratio 1.375 = NORMAL, not unstable
        if gust_ratio is not None and wind_speed is not None and wind_speed > 3.0:
            if gust_ratio > 2.0:
                adjustments.append("very_unstable")
                adjustment_details.append(get_adjustment_text(self.hass, "very_unstable", f"{gust_ratio:.2f}"))
            elif gust_ratio > 1.6:
                adjustments.append("unstable")
                adjustment_details.append(get_adjustment_text(self.hass, "unstable", f"{gust_ratio:.2f}"))
        elif gust_ratio is not None and wind_speed <= 3.0:
            _LOGGER.debug(
                f"Enhanced: Skipping gust ratio check for low wind speed "
                f"(wind={wind_speed:.1f} m/s, gust_ratio={gust_ratio:.2f})"
            )

        # Sager Weathercaster (third vote in the Enhanced model)
        sager_result, sager_status, sager_sky = self._sager_state()
        sager_code = sager_result.code if sager_result is not None else None

        # Build enhanced forecast text
        # Select base forecast based on model configuration
        # Initialize weights for export
        zambretti_weight = 0.5
        negretti_weight = 0.5
        consensus = False

        if forecast_model == FORECAST_MODEL_ZAMBRETTI:
            # Use Zambretti exclusively
            base_text = zambretti[0] if len(zambretti) > 0 else "Unknown"
            export_forecast_num = zambretti[1] if len(zambretti) > 1 else 0
            zambretti_weight = 1.0
            negretti_weight = 0.0
            _LOGGER.debug(f"Enhanced: Using Zambretti exclusively: {base_text}")

        elif forecast_model == FORECAST_MODEL_NEGRETTI:
            # Use Negretti & Zambra exclusively
            base_text = negretti[0] if len(negretti) > 0 else "Unknown"
            export_forecast_num = negretti[1] if len(negretti) > 1 else 0
            zambretti_weight = 0.0
            negretti_weight = 1.0
            _LOGGER.debug(f"Enhanced: Using Negretti exclusively: {base_text}")

        else:
            # FORECAST_MODEL_ENHANCED - Use combined_model.py
            # Get current pressure for anticyclone detection
            current_pressure = 1013.25  # Default
            pressure_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressure"))
            if pressure_sensor and pressure_sensor.state not in ("unknown", "unavailable", None):
                try:
                    current_pressure = float(pressure_sensor.state)
                except (ValueError, TypeError):
                    pass

            # Get pressure change
            pressure_change_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
            pressure_change = 0.0
            if pressure_change_sensor and pressure_change_sensor.state not in ("unknown", "unavailable", None):
                try:
                    pressure_change = float(pressure_change_sensor.state)
                except (ValueError, TypeError):
                    pass

            # ✅ USE COMBINED MODEL MODULE (✅ SIMPLIFIED - no letter!)
            (
                export_forecast_num,
                zambretti_weight,
                negretti_weight,
                consensus
            ) = calculate_combined_forecast(
                zambretti_result=zambretti,
                negretti_result=negretti,
                current_pressure=current_pressure,
                pressure_change=pressure_change,
                source="EnhancedSensor",
                sager_code=ensemble_sager_vote(forecast_model, sager_code),
            )

            # Get forecast text from selected model
            base_text = get_combined_forecast_text(
                zambretti_result=zambretti,
                negretti_result=negretti,
                forecast_number=export_forecast_num,
                zambretti_weight=zambretti_weight,
                lang_index=get_language_index(self.hass)
            )

            # Sager model: Sager's own forecast while it runs (else Z+N mean)
            if sager_current := sager_model_current(
                forecast_model, sager_result, get_language_index(self.hass)
            ):
                base_text, export_forecast_num = sager_current

        # Get convective storm risk (búrka)
        convective_risk = "none"
        current_pressure = None
        pressure_sensor_id = self.config_entry.options.get(CONF_PRESSURE_SENSOR) or self.config_entry.data.get(CONF_PRESSURE_SENSOR)
        if pressure_sensor_id:
            pressure_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressure"))
            if pressure_sensor and pressure_sensor.state not in ("unknown", "unavailable"):
                try:
                    current_pressure = float(pressure_sensor.state)
                except (ValueError, TypeError):
                    pass
        if temp is not None and humidity is not None and current_pressure is not None:
            current_hour = dt_util.now().hour
            conv_pressure_change = None
            pc_state = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
            if pc_state and pc_state.state not in ("unknown", "unavailable"):
                try:
                    conv_pressure_change = float(pc_state.state)
                except (ValueError, TypeError):
                    pass
            convective_risk = get_convective_risk(
                temp, humidity, current_pressure, current_hour, dewpoint,
                pressure_change=conv_pressure_change,
            )
            if convective_risk != "none":
                risk_key = f"convective_risk_{convective_risk}"
                dewpoint_str = f"{dewpoint:.1f}" if dewpoint is not None else "?"
                adjustments.append(risk_key)
                adjustment_details.append(get_adjustment_text(self.hass, risk_key, dewpoint_str))
                _LOGGER.debug(f"Enhanced: Convective risk={convective_risk} (Td={dewpoint_str}°C)")

        # Add adjustments to forecast text
        enhanced_text = join_forecast_text(base_text, adjustment_details)

        # Calculate confidence
        zambretti_num = zambretti[1] if len(zambretti) > 1 else 0
        negretti_num = negretti[1] if len(negretti) > 1 else 0

        # Confidence depends on model selection
        if forecast_model == FORECAST_MODEL_ENHANCED:
            # Enhanced model - confidence based on consensus + adjustments
            if consensus and not adjustments:
                confidence = "very_high"
            elif consensus or len(adjustments) <= 1:
                confidence = "high"
            elif len(adjustments) <= 2:
                confidence = "medium"
            else:
                confidence = "low"
        else:
            # Single model (Zambretti or Negretti) - confidence based on adjustments only
            if not adjustments:
                confidence = "high"
            elif len(adjustments) <= 1:
                confidence = "high"
            elif len(adjustments) <= 2:
                confidence = "medium"
            else:
                confidence = "low"

        # Get fog risk
        fog_risk = "none"
        if dewpoint is not None and temp is not None:
            fog_risk = get_fog_risk(temp, dewpoint, humidity)

        # Get snow risk (only calculate if conditions are cold enough)
        snow_risk = "none"
        if temp is not None and temp <= 4 and dewpoint is not None and humidity is not None:
            # Get rain probability if available for better snow risk assessment
            rain_prob_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_rain_probability"))
            rain_prob = None
            if rain_prob_sensor and rain_prob_sensor.state not in ("unknown", "unavailable", None):
                try:
                    rain_prob = int(rain_prob_sensor.state.rstrip('%'))
                except (ValueError, AttributeError):
                    pass

            snow_risk = get_snow_risk(temp, humidity, dewpoint, rain_prob)
            _LOGGER.debug(
                f"Enhanced: Snow risk={snow_risk} (temp={temp:.1f}°C, humidity={humidity:.1f}%, "
                f"dewpoint={dewpoint:.1f}°C, rain_prob={rain_prob}%)"
            )

        # Get frost/ice risk (námraza)
        frost_risk = "none"
        if temp is not None and temp <= 4 and dewpoint is not None:
            frost_risk = get_frost_risk(temp, dewpoint, wind_speed, humidity)
            _LOGGER.debug(
                f"Enhanced: Frost risk={frost_risk} (temp={temp:.1f}°C, dewpoint={dewpoint:.1f}°C, "
                f"wind_speed={wind_speed:.1f} m/s)"
            )

        self._state = enhanced_text

        accuracy_estimate = None
        if weather_entity is not None:
            mae = weather_entity.attributes.get("forecast_mae")
            samples = weather_entity.attributes.get("forecast_verification_samples") or 0
            if isinstance(mae, (int, float)) and samples >= 48:
                accuracy_estimate = f"±{mae:.1f} °C"
        _LOGGER.debug(f"Enhanced: Setting state to: {enhanced_text}")

        # ✅ SIMPLIFIED: No more letter_code export - only forecast_number!
        # export_forecast_num is already set above based on model selection

        self._attributes = {
            "forecast_model": forecast_model,  # Show which model is being used
            "base_forecast": base_text,
            "forecast_number": export_forecast_num,  # For weather entity (CODE only!)
            "zambretti_number": zambretti_num,       # Keep originals for reference
            "negretti_number": negretti_num,         # Keep originals for reference
            "adjustments": adjustments,
            "adjustment_details": adjustment_details,
            "confidence": confidence,
            "consensus": consensus,
            "humidity": round(humidity, 2) if humidity is not None else None,
            "dew_point": round(dewpoint, 2) if dewpoint is not None else None,
            "dewpoint_spread": round(dewpoint_spread, 2) if dewpoint_spread is not None else None,
            # RAW values for automations (English keys)
            "fog_risk": fog_risk,  # "none", "low", "medium", "high", "critical"
            "snow_risk": snow_risk,  # "none", "low", "medium", "high"
            "frost_risk": frost_risk,  # "none", "low", "medium", "high", "critical"
            "convective_risk": convective_risk,  # "none", "low", "high"
            # Translated values for UI display
            "fog_risk_text": get_fog_risk_text(self.hass, fog_risk),
            "snow_risk_text": get_snow_risk_text(self.hass, snow_risk),
            "frost_risk_text": get_frost_risk_text(self.hass, frost_risk),
            "convective_risk_text": get_convective_risk_text(self.hass, convective_risk),
            "wind_speed": round(wind_speed, 2) if wind_speed is not None else None,
            "wind_gust": round(wind_gust, 2) if wind_gust is not None else None,
            "gust_ratio": round(gust_ratio, 2) if gust_ratio is not None else None,
            "wind_type": wind_type,
            "wind_beaufort_scale": wind_beaufort_number,
            "atmosphere_stability": get_atmosphere_stability_text(self.hass, atmosphere_stability),  # Translated
            # Measured accuracy of the temperature forecast (mean absolute
            # error learned by forecast verification). Up to 3.1.27 this was a
            # fixed "~98%"/"~94%" that was not based on any measurement.
            "accuracy_estimate": accuracy_estimate,
        }
        self._attributes.update(
            sager_attributes(
                sager_result,
                sager_status,
                sager_sky,
                self._sager_latitude(),
                get_language_index(self.hass),
                get_sager_tracker(self.hass, self.config_entry.entry_id).latest_wind_speed,
            )
        )
        self._attributes["models_used"] = models_used(
            forecast_model, sager_code is not None
        )
        # Note: Home Assistant automatically writes state after async_update() completes


class LocalForecastRainProbabilitySensor(LocalWeatherForecastEntity):
    """Enhanced precipitation probability sensor using multiple factors.

    Displays rain or snow icon based on temperature and conditions.
    """

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the precipitation probability sensor."""
        super().__init__(hass, config_entry)
        self._attr_unique_id = "local_forecast_rain_probability"
        self._attr_name = "Local Forecast Precipitation Probability"
        # Icon will be dynamic based on temperature (snow vs rain)
        self._attr_icon = "mdi:weather-rainy"  # Default, updated in async_update
        self._attr_native_unit_of_measurement = "%"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._state = None  # Initialize state
        self._attributes = {}

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass - schedule delayed update for startup."""
        await super().async_added_to_hass()

        # Track detail sensors for updates
        sensors_to_track = [
            resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"),
            resolve_entity_id(self.hass, "sensor.local_forecast_neg_zam_detail"),
        ]

        # Add optional sensors if configured
        humidity_sensor = self.config_entry.options.get(CONF_HUMIDITY_SENSOR) or self.config_entry.data.get(CONF_HUMIDITY_SENSOR)
        if humidity_sensor:
            sensors_to_track.append(humidity_sensor)

        temp_sensor = self.config_entry.options.get(CONF_TEMPERATURE_SENSOR) or self.config_entry.data.get(CONF_TEMPERATURE_SENSOR)
        if temp_sensor:
            sensors_to_track.append(temp_sensor)

        rain_sensor = self.config_entry.options.get(CONF_RAIN_RATE_SENSOR) or self.config_entry.data.get(CONF_RAIN_RATE_SENSOR)
        if rain_sensor:
            sensors_to_track.append(rain_sensor)


        self.async_on_remove(
            async_track_state_change_event(
                self.hass, sensors_to_track, self._handle_sensor_update
            )
        )

        # The weather entity made a new hourly forecast (this sensor shows it)
        async def _hourly_update() -> None:
            await self._throttled_update(self.async_update)

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, hourly_signal(self.config_entry.entry_id), _hourly_update
            )
        )

        # Schedule initial update after HA has finished starting up
        async def _initial_update(_hass):
            _LOGGER.debug("RainProb: Running startup update")
            await self.async_update()
            self.async_write_ha_state()

        self.async_on_remove(async_at_start(self.hass, _initial_update))

    async def _handle_sensor_update(self, event):
        """Handle source sensor state changes."""
        await self._throttled_update(self.async_update)

    @property
    def native_value(self) -> int | None:
        """Return the state of the sensor."""
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return self._attributes


    async def async_update(self) -> None:
        """Update the rain probability based on selected forecast model."""
        # ✅ FIXED v3.1.10: Respect forecast model selection from config_flow
        # Previously: Always averaged both Zambretti + Negretti (incorrect!)
        # Now: Use only the selected model's rain probability

        # Get forecast model from config (options first, then data fallback, then default)
        forecast_model = (
            self.config_entry.options.get(CONF_FORECAST_MODEL)
            or self.config_entry.data.get(CONF_FORECAST_MODEL)
            or FORECAST_MODEL_ENHANCED
        )
        _LOGGER.debug(f"RainProb: Using forecast model: {forecast_model}")

        # Get detail sensors
        zambretti_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_zambretti_detail"))
        negretti_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_neg_zam_detail"))

        # ✅ ALWAYS load BOTH probabilities (sensors run independently)
        # Only base_probability calculation respects model selection
        zambretti_prob = 0
        negretti_prob = 0

        # Load Zambretti probability (always)
        if zambretti_sensor and zambretti_sensor.state not in ("unknown", "unavailable"):
            zambretti_rain = zambretti_sensor.attributes.get("rain_prob", [0, 0])
            zambretti_prob = sum(zambretti_rain) / len(zambretti_rain) if zambretti_rain else 0
            _LOGGER.debug(f"RainProb: Zambretti rain_prob={zambretti_rain} → avg={zambretti_prob}%")
        else:
            _LOGGER.debug("RainProb: Zambretti detail sensor unavailable")

        # Load Negretti probability (always)
        if negretti_sensor and negretti_sensor.state not in ("unknown", "unavailable"):
            negretti_rain = negretti_sensor.attributes.get("rain_prob", [0, 0])
            negretti_prob = sum(negretti_rain) / len(negretti_rain) if negretti_rain else 0
            _LOGGER.debug(f"RainProb: Negretti rain_prob={negretti_rain} → avg={negretti_prob}%")
        else:
            _LOGGER.debug("RainProb: Negretti detail sensor unavailable")

        # Initialize weights (will be set based on model)
        zambretti_weight = 0.5
        negretti_weight = 0.5

        # Set weights based on selected model
        if forecast_model == FORECAST_MODEL_ZAMBRETTI:
            # Use ONLY Zambretti for base_probability calculation
            zambretti_weight = 1.0
            negretti_weight = 0.0
            _LOGGER.debug(f"RainProb: [ZAMBRETTI MODEL] Using only Zambretti (weight=1.0)")

        elif forecast_model == FORECAST_MODEL_NEGRETTI:
            # Use ONLY Negretti for base_probability calculation
            zambretti_weight = 0.0
            negretti_weight = 1.0
            _LOGGER.debug(f"RainProb: [NEGRETTI MODEL] Using only Negretti (weight=1.0)")

        else:  # FORECAST_MODEL_ENHANCED (default)
            # Both models with equal weights (same as the Enhanced forecast)
            zambretti_weight = 0.5
            negretti_weight = 0.5

        _LOGGER.debug(
            f"RainProb: Model={forecast_model}, "
            f"Zambretti={zambretti_prob}% (weight={zambretti_weight:.2f}), "
            f"Negretti={negretti_prob}% (weight={negretti_weight:.2f})"
        )

        # Get sensor values for enhancements
        temp = await self._get_sensor_value(
            self.config_entry.data.get(CONF_TEMPERATURE_SENSOR) or "", 15.0, sensor_type="temperature"
        )

        # Humidity is used only for the snow/rain icon decision below
        humidity_sensor = self.config_entry.options.get(CONF_HUMIDITY_SENSOR) or self.config_entry.data.get(CONF_HUMIDITY_SENSOR) or ""
        humidity = None
        if humidity_sensor:
            humidity = await self._get_sensor_value(humidity_sensor, None, use_history=True, sensor_type="humidity")

        # ✅ FIXED v3.1.17: Removed duplicate enhancement layer
        # Zambretti/Negretti already use RainProbabilityCalculator (pressure/trend adjustments)
        # Enhanced model already does sophisticated dynamic weighting
        # Additional humidity/dewpoint enhancement was TOO AGGRESSIVE (+50% increase)
        # 
        # Now: Use ONLY the weighted average from model outputs
        # Example: Z=10% (weight=0.1) + N=40% (weight=0.9) = 37% (final)
        
        # Apply weights to the rain probabilities loaded earlier
        weighted_zambretti = zambretti_prob * zambretti_weight
        weighted_negretti = negretti_prob * negretti_weight
        
        # Final probability is simply the weighted sum
        probability = weighted_zambretti + weighted_negretti
        
        _LOGGER.debug(
            f"RainProb: [{forecast_model}] Weighted average - "
            f"Z: {zambretti_prob}% × {zambretti_weight:.2f} = {weighted_zambretti:.1f}%, "
            f"N: {negretti_prob}% × {negretti_weight:.2f} = {weighted_negretti:.1f}%, "
            f"final={probability:.0f}%"
        )
        
        # The weather entity's hourly forecast (calibrated against the rain
        # sensor, analog and Sager included) when it is available; the
        # barometric models' value otherwise (startup, weather entity missing)
        barometric_probability = probability
        source = "barometric"
        max_6h = max_24h = None
        now = dt_util.utcnow()
        snapshot = latest_hourly(self.hass, self.config_entry.entry_id, now)
        summary = rain_summary(snapshot, now) if snapshot is not None else None
        if summary is not None:
            probability = summary["now"]
            max_6h, max_24h = summary["max_6h"], summary["max_24h"]
            source = "hourly_forecast"

        # Determine confidence based on model consensus (only meaningful when
        # both models are combined; a single selected model has no disagreement)
        if forecast_model in (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI):
            confidence = "high"
        elif abs(zambretti_prob - negretti_prob) <= 15:
            confidence = "high"  # Models agree
        elif abs(zambretti_prob - negretti_prob) <= 30:
            confidence = "medium"  # Some disagreement
        else:
            confidence = "low"  # Models disagree significantly

        # Get current rain rate
        rain_rate_sensor_id = self.config_entry.options.get(CONF_RAIN_RATE_SENSOR) or self.config_entry.data.get(CONF_RAIN_RATE_SENSOR)
        _LOGGER.debug(f"RainProb: Config rain rate sensor = {rain_rate_sensor_id}")
        current_rain = 0.0
        if rain_rate_sensor_id:
            # Extended debugging
            rain_state = self.hass.states.get(rain_rate_sensor_id)
            if rain_state:
                _LOGGER.debug(f"RainProb: Rain sensor state={rain_state.state}, attributes={rain_state.attributes}")
            else:
                _LOGGER.debug(f"RainProb: Rain sensor '{rain_rate_sensor_id}' not found in HA registry!")

            _LOGGER.debug(f"RainProb: Fetching rain rate from {rain_rate_sensor_id}")
            current_rain_value = await self._get_sensor_value(rain_rate_sensor_id, 0.0, use_history=False, sensor_type="precipitation")
            if current_rain_value is not None:
                current_rain = current_rain_value
                _LOGGER.debug(f"RainProb: Current rain rate = {current_rain} mm/h")
            else:
                _LOGGER.debug(f"RainProb: Rain rate sensor returned None (state={rain_state.state if rain_state else 'NOT_FOUND'})")
        else:
            _LOGGER.debug("RainProb: No rain rate sensor configured!")

        # If currently raining, override probability to HIGH
        if current_rain > RAINING_THRESHOLD:  # active precipitation (works for both mm and mm/h sensors)
            _LOGGER.debug(
                f"RainProb: Active precipitation detected ({current_rain:.3f} mm/h), "
                f"probability at least {RAINING_PROBABILITY}% (was {probability}%)"
            )
            probability = max(probability, RAINING_PROBABILITY)
            if max_6h is not None:
                max_6h, max_24h = max(max_6h, probability), max(max_24h, probability)
            confidence = "very_high"

        # Dynamic icon based on temperature and probability
        # Simple meteorological logic: if cold enough, precipitation will be snow
        temp_sensor_id = self.config_entry.options.get(CONF_TEMPERATURE_SENSOR) or self.config_entry.data.get(CONF_TEMPERATURE_SENSOR)
        temperature = None
        if temp_sensor_id:
            temp_state = self.hass.states.get(temp_sensor_id)
            if temp_state and temp_state.state not in ("unknown", "unavailable", None):
                try:
                    temperature = UnitConverter.convert_sensor_value(
                        float(temp_state.state),
                        "temperature",
                        temp_state.attributes.get("unit_of_measurement", "°C")
                    )
                except (ValueError, TypeError):
                    pass

        # Precipitation type by wet-bulb temperature, the same rule as the weather
        # entity (classify_precipitation_type: Tw <= 0.5 °C snow, 0.5-1.5 °C mixed)
        precipitation_type = classify_precipitation_type(temperature, humidity) or "rain"
        self._attr_icon = {
            "snow": "mdi:weather-snowy",
            "mixed": "mdi:weather-snowy-rainy",
        }.get(precipitation_type, "mdi:weather-rainy")
        _LOGGER.debug(
            f"RainProb: precipitation type {precipitation_type} - "
            f"temp={temperature if temperature is not None else 'unknown'}°C, "
            f"humidity={humidity if humidity is not None else 'unknown'}%, probability={probability}%"
        )

        self._state = round(probability)
        _LOGGER.debug(f"RainProb: Setting state to: {round(probability)}%")

        # ✅ v3.1.17: Simplified attributes - removed redundant intermediate values
        # Only show final probability and key factors that influenced it
        self._attributes = {
            "forecast_model": forecast_model,
            "probability": round(probability),  # Final weighted probability
            "confidence": confidence,
            "temperature": temperature,
            "precipitation_type": precipitation_type,
            "current_rain_rate": current_rain,
            # hourly_forecast: the weather entity's hourly forecast (this hour);
            # barometric: the Zambretti/Negretti 6/12-hour values below
            "source": source,
            "max_6h": max_6h,
            "max_24h": max_24h,
            "barometric_probability": round(barometric_probability),
            # Model weights (models that combine both barometric forecasts)
            "zambretti_weight": round(zambretti_weight, 2) if forecast_model not in (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI) else None,
            "negretti_weight": round(negretti_weight, 2) if forecast_model not in (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI) else None,
            # Individual model probabilities - always visible
            "zambretti_probability": round(zambretti_prob),
            "negretti_probability": round(negretti_prob),
        }

