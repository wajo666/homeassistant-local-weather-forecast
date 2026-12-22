"""Weather entity for Local Weather Forecast integration."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any

from homeassistant.components.weather import (
    ATTR_CONDITION_CLEAR_NIGHT,
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_EXCEPTIONAL,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_HAIL,
    ATTR_CONDITION_LIGHTNING,
    ATTR_CONDITION_LIGHTNING_RAINY,
    ATTR_CONDITION_PARTLYCLOUDY,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SNOWY_RAINY,
    ATTR_CONDITION_SUNNY,
    ATTR_CONDITION_WINDY,
    ATTR_CONDITION_WINDY_VARIANT,
    ATTR_FORECAST_CLOUD_COVERAGE,
    ATTR_FORECAST_CONDITION,
    ATTR_FORECAST_HUMIDITY,
    ATTR_FORECAST_IS_DAYTIME,
    ATTR_FORECAST_NATIVE_APPARENT_TEMP,
    ATTR_FORECAST_NATIVE_DEW_POINT,
    ATTR_FORECAST_NATIVE_PRECIPITATION,
    ATTR_FORECAST_NATIVE_PRESSURE,
    ATTR_FORECAST_NATIVE_TEMP,
    ATTR_FORECAST_NATIVE_TEMP_LOW,
    ATTR_FORECAST_NATIVE_WIND_GUST_SPEED,
    ATTR_FORECAST_NATIVE_WIND_SPEED,
    ATTR_FORECAST_PRECIPITATION_PROBABILITY,
    ATTR_FORECAST_WIND_BEARING,
    Forecast,
    WeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.event import (
    async_call_later,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from . import solar
from .turbidity import DEFAULT_LINKE_TURBIDITY, TurbidityClimatology
from .calculations import (
    classify_precipitation_type,
    calculate_apparent_temperature,
    calculate_dewpoint,
    calculate_sea_level_pressure,
    calculate_theoretical_max_solar_radiation,
    cloud_cover_from_clear_sky_index,
    sky_cover_from_clear_sky_indices,
    cloud_cover_to_condition,
    calculate_uv_index_from_solar_radiation,
    calculate_visibility_from_humidity,
    apply_fog_visibility,
    classify_fog_held,
    get_atmosphere_stability,
    get_beaufort_number,
    get_comfort_level,
    get_fog_risk,
    get_frost_risk,
    get_snow_risk,
    get_convective_risk,
)
from .const import (
    CONF_ANALOG_HISTORY_IMPORT,
    CONF_ELEVATION,
    CONF_ENABLE_ANALOG,
    CONF_ENABLE_RAIN_MOS,
    CONF_RAIN_GAUGE_HEATED,
    CONF_ENABLE_WEATHER_ENTITY,
    CONF_FORECAST_MODEL,
    CONF_HEMISPHERE,
    CONF_HUMIDITY_SENSOR,
    CONF_LATITUDE,
    CONF_PRESSURE_SENSOR,
    CONF_PRESSURE_TYPE,
    CONF_RAIN_RATE_SENSOR,
    CONF_SOLAR_RADIATION_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_VISIBILITY_SENSOR,
    CONF_WIND_DIRECTION_SENSOR,
    CONF_WIND_GUST_SENSOR,
    CONF_WIND_SPEED_SENSOR,
    DEFAULT_ANALOG_HISTORY_IMPORT,
    DEFAULT_ELEVATION,
    DEFAULT_ENABLE_ANALOG,
    DEFAULT_ENABLE_RAIN_MOS,
    DEFAULT_RAIN_GAUGE_HEATED,
    DEFAULT_ENABLE_WEATHER_ENTITY,
    DEFAULT_FORECAST_MODEL,
    DEFAULT_PRESSURE_TYPE,
    DOMAIN,
    VERSION,
    FORECAST_MODEL_ENHANCED,
    FORECAST_MODEL_NEGRETTI,
    FORECAST_MODEL_SAGER,
    FORECAST_MODEL_ZAMBRETTI,
    GRAVITY_CONSTANT,
    KELVIN_OFFSET,
    LAPSE_RATE,
    PRESSURE_TYPE_RELATIVE,
    SENSOR_QC_LIMITS,
    FOG_LEVEL_MIST,
    FOG_LEVELS_CONDITION,
    FOG_LEVELS_FOG,
    FOG_RISK_HIGH,
    FOG_SUN_TRANSPARENCY_MAX,
    CLEAR_SKY_INDEX_WINDOW_MIN,
    HAIL_GUST_MIN,
    CONVECTIVE_RISK_HIGH,
    HAIL_GUST_RATIO_MIN,
    HAIL_HUMIDITY_MIN,
    HAIL_PRESSURE_MAX,
    HAIL_TEMP_MAX,
    HAIL_TEMP_MIN,
    PRECIP_POURING_THRESHOLD,
    PRESSURE_BOMB_CYCLONE_CHANGE,
    WINDY_GUST_SPEED_MIN,
    WINDY_MEAN_SPEED_MIN,
    PRESSURE_HURRICANE_THRESHOLD,
)
from .daily_forecast import DailyForecastGenerator, DailyTemperatureSmoother, today_extremes
from .diurnal_persistence import diurnal_persistence
from .forecast_calculator import (
    HourlyForecastGenerator,
    PressureModel,
    TemperatureModel,
    ZambrettiForecaster,
)
from .language import get_language_index, get_wind_type, get_visibility_estimate
from .unit_conversion import UnitConverter
from .entity_ids import resolve_entity_id
from .forecast_cache import hourly_signal, store_hourly
from .sager import (
    entry_sager_forecast,
    get_sager_tracker,
    models_used,
    sager_attributes,
    sager_condition_from_pressure,
    sager_latitude,
)
from .analog import AnalogForecast, find_analogs
from .station_log import RAIN_JUDGE_MIN_TEMP, HourRecord, StationLog
from .verification import ForecastVerifier, rain_mos_features

_LOGGER = logging.getLogger(__name__)

# Below this sun height the solar sensor says nothing about clouds: the sun
# is often behind buildings, trees or hills, and every sensor reads its worst
# at grazing light. The last reading from a higher sun is kept for a while.
SOLAR_CLOUD_MIN_ELEVATION = 10.0  # °
SOLAR_CLOUD_HOLD = timedelta(hours=3)

# Sky cover carried into the night (see _temperature_cloud_cover)
NIGHT_CLOUD_MIN_ELEVATION = SOLAR_CLOUD_MIN_ELEVATION
NIGHT_CLOUD_MAX_AGE = timedelta(hours=15)

# Debounce for pushing forecasts after sensor changes, and periodic push
FORECAST_PUSH_DEBOUNCE_S = 60
FORECAST_PUSH_INTERVAL_S = 600


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Local Weather Forecast weather entity."""
    # Check if weather entity is enabled in options (or data for backwards compatibility)
    enabled = entry.options.get(
        CONF_ENABLE_WEATHER_ENTITY,
        entry.data.get(CONF_ENABLE_WEATHER_ENTITY, DEFAULT_ENABLE_WEATHER_ENTITY)
    )

    if not enabled:
        _LOGGER.debug("Weather entity is disabled in configuration")
        return

    _LOGGER.debug("Setting up Local Weather Forecast weather entity")

    async_add_entities([LocalWeatherForecastWeather(entry)], False)


def _sensor_cloud_coverage(state) -> float | None:
    """Cloud cover (0-100 %) published by the solar sensor itself, if any.

    A solar sensor (or a template/helper wrapping it) that measures cloud
    cover itself can expose it as the ``cloud_coverage`` attribute; it then
    takes precedence. Otherwise LWF estimates the cloud cover from the
    clear-sky index (cloud_cover_from_clear_sky_index).
    """
    try:
        value = float(state.attributes.get("cloud_coverage"))
    except (TypeError, ValueError):
        return None
    if value != value or not 0 <= value <= 100:  # NaN or out of range
        return None
    return value


def text_forecast_attributes(
    model: str,
    zambretti: list | None,
    negretti: list | None,
    enhanced_text: str | None,
    enhanced_base: str | None,
    sager: list | None,
) -> dict[str, Any]:
    """The text forecast this entity uses, with the Enhanced text.

    ``forecast_text`` is the forecast of the selected model: Zambretti or
    Negretti-Zambra text, the Enhanced ensemble text (without the humidity/
    fog/frost notes), or the Sager text (the ensemble while Sager does not
    run). The other models' texts are in forecast_zambretti,
    forecast_negretti_zambra and forecast_sager.
    """
    def _text(value: list | None) -> str | None:
        return value[0] if isinstance(value, (list, tuple)) and value else None

    if model == FORECAST_MODEL_ZAMBRETTI:
        text = _text(zambretti)
    elif model == FORECAST_MODEL_NEGRETTI:
        text = _text(negretti)
    elif model == FORECAST_MODEL_SAGER:
        text = _text(sager) or enhanced_base
    else:
        text = enhanced_base
    return {
        "forecast_model": model,
        "forecast_text": text,
        "forecast_enhanced": enhanced_text,
    }


class LocalWeatherForecastWeather(WeatherEntity):
    """Representation of Local Weather Forecast weather entity."""

    _attr_has_entity_name = True
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_native_visibility_unit = "km"  # HA auto-converts km ↔ mi based on user settings
    _attr_supported_features = WeatherEntityFeature.FORECAST_DAILY | WeatherEntityFeature.FORECAST_HOURLY

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the weather entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_weather"
        self._attr_name = "Weather"
        self._attr_device_info: DeviceInfo = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Local Weather Forecast",
            manufacturer="Local Weather Forecast",
            model="Zambretti/Negretti-Zambra",
            sw_version=VERSION,
        )
        self._forecast_push_unsub = None  # Pending debounced forecast push
        self._verifier: ForecastVerifier | None = None  # Learns own forecast error
        self._station_log: StationLog | None = None  # Hourly station log (analog input)
        self._analog: AnalogForecast | None = None  # Analog forecast of the last hour
        # Hours (UTC ISO, hour start) in which the rain sensor measured precipitation
        self._wet_hours: set[str] = set()
        self._station_climate: tuple[float, float] | None = None  # (mean max, mean min)
        self._station_climate_updated = None
        # Measured (min, max) since local midnight: (local date, (min, max))
        self._measured_today: tuple | None = None
        self._measured_today_updated = None
        self._daily_smoother = DailyTemperatureSmoother()
        self._daily_raw: list | None = None  # daily forecast before the learned correction
        self._day_cloud: tuple | None = None  # (time, sky cover %) last measured by day
        self._hail_conditions_present = False  # Track if atmospheric conditions favor hail (v3.1.10)
        self._theoretical_max_solar = None  # Cache calculated theoretical max (for solar_radiation_enhanced.yaml)
        # (last_updated, clear-sky index) samples for the time-averaged sky cover
        self._clear_sky_index_history: list[tuple] = []

        # Log rain sensor configuration at startup
        rain_sensor_id = self._get_config(CONF_RAIN_RATE_SENSOR)
        if rain_sensor_id:
            _LOGGER.debug(f"Weather: Rain sensor configured: {rain_sensor_id}")

    async def async_added_to_hass(self) -> None:
        """Run when entity is added to hass - set up sensor tracking."""
        await super().async_added_to_hass()

        from homeassistant.helpers.event import async_track_state_change_event

        # Collect ALL configured sensors from config_flow
        all_sensor_keys = [
            CONF_PRESSURE_SENSOR,       # Required
            CONF_TEMPERATURE_SENSOR,    # Optional (uses defaults)
            CONF_HUMIDITY_SENSOR,       # Optional (enhanced features)
            CONF_WIND_SPEED_SENSOR,     # Optional (wind analysis)
            CONF_WIND_DIRECTION_SENSOR, # Optional (wind direction)
            CONF_WIND_GUST_SENSOR,      # Optional (atmosphere stability)
            CONF_RAIN_RATE_SENSOR,      # Optional (precipitation detection)
            CONF_SOLAR_RADIATION_SENSOR,# Optional (cloudiness detection)
            CONF_VISIBILITY_SENSOR,     # Optional (visibility)
        ]

        configured_sensors = {}
        for sensor_key in all_sensor_keys:
            sensor_id = self._get_config(sensor_key)
            if sensor_id:
                configured_sensors[sensor_key] = sensor_id

        if not configured_sensors:
            _LOGGER.debug(
                "Weather: No sensors configured! Weather entity will use defaults. "
                "If you add sensors later through config, they will be used automatically."
            )

        # Log configured sensors (no blocking wait — entity updates reactively)
        if configured_sensors:
            _LOGGER.debug(
                f"Weather: Found {len(configured_sensors)} configured sensors. "
                f"Entity will update reactively as sensors become available."
            )
            for key, sensor_id in configured_sensors.items():
                is_required = "(REQUIRED)" if key == CONF_PRESSURE_SENSOR else "(optional)"
                _LOGGER.debug(f"  - {key}: {sensor_id} {is_required}")

        # Set up state change listeners for auto-refresh when sensors update
        # This handles both:
        # 1. Sensors that didn't load during startup (will auto-refresh when they appear)
        # 2. Normal sensor updates during operation
        sensors_to_track = list(configured_sensors.values())
        sensors_to_track += [
            resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"),
            resolve_entity_id(self.hass, "sensor.local_forecast_temperaturechange"),
        ]

        if sensors_to_track:
            _LOGGER.debug(
                f"Weather: 📡 Tracking {len(sensors_to_track)} sensors for auto-refresh "
                f"(includes sensors not yet available)"
            )

            async def sensor_state_changed(event):
                """Handle sensor state changes - trigger weather entity update."""
                entity_id = event.data.get("entity_id")
                old_state = event.data.get("old_state")
                new_state = event.data.get("new_state")

                self._note_rain()

                # Only update if state actually changed (not just attributes)
                if old_state and new_state and old_state.state != new_state.state:
                    # Check if transitioning from unavailable/unknown to valid
                    if old_state.state in ("unknown", "unavailable") and new_state.state not in ("unknown", "unavailable"):
                        _LOGGER.debug(
                            f"Weather: 🔄 Sensor {entity_id} became available "
                            f"({old_state.state} → {new_state.state}), triggering refresh"
                        )

                    # Trigger weather entity state update
                    self.async_write_ha_state()
                    # ...and push fresh forecasts to subscribed cards
                    self._schedule_forecast_push()

            self.async_on_remove(
                async_track_state_change_event(self.hass, sensors_to_track, sensor_state_changed)
            )

        # Forecast verification: learn the station-specific forecast error.
        # Every hour (hh:02) the predictions for this hour are checked against
        # the measured temperature, then the new forecast is recorded.
        self._verifier = ForecastVerifier(self.hass, self._entry.entry_id)
        await self._verifier.async_load()

        # Clear-sky turbidity: monthly values of the station's grid cell,
        # fetched once (NASA POWER) and stored; TL 3 until then or offline
        self._turbidity = TurbidityClimatology(self.hass)
        await self._turbidity.async_load()
        latitude, longitude = self.hass.config.latitude, self.hass.config.longitude
        if latitude is not None and longitude is not None:
            self._turbidity.set_location(latitude, longitude)
            if self._turbidity.needs_fetch(latitude, longitude):
                self._entry.async_create_background_task(
                    self.hass,
                    self._turbidity.async_fetch(
                        async_get_clientsession(self.hass), latitude, longitude,
                        self.hass.config.elevation or 0,
                    ),
                    "lwf_turbidity_fetch",
                )

        # Analog forecast: hourly station log, filled once from the recorder
        if self._analog_enabled():
            self._station_log = StationLog(self.hass, self._entry.entry_id)
            await self._station_log.async_load()
            import_history = not self._station_log.records() and self._get_config_default(
                CONF_ANALOG_HISTORY_IMPORT, DEFAULT_ANALOG_HISTORY_IMPORT
            )

            async def _analog_at_started(_hass) -> None:
                # After start-up: all source sensors have their states
                if import_history:
                    self._entry.async_create_background_task(
                        self.hass, self._async_import_station_history(), "lwf_station_log_import"
                    )
                await self._async_initial_analog(dt_util.utcnow())

            self.async_on_remove(async_at_started(self.hass, _analog_at_started))
        self.async_on_remove(
            async_track_time_change(
                self.hass, self._async_hourly_verification, minute=2, second=0
            )
        )

        # Forecasts also change with time (diurnal cycle, day/night icons),
        # so push them periodically even when no sensor changed. The hourly
        # forecast is made also without subscribers: the sensors show it.
        async def _periodic_push(_now) -> None:
            self._generate_hourly_with_generator(24)
            await self.async_update_listeners(None)

        async def _hourly_at_started(_hass) -> None:
            self._generate_hourly_with_generator(24)

        self.async_on_remove(async_at_started(self.hass, _hourly_at_started))

        self.async_on_remove(
            async_track_time_interval(
                self.hass, _periodic_push, timedelta(seconds=FORECAST_PUSH_INTERVAL_S)
            )
        )

    def _schedule_forecast_push(self) -> None:
        """Push updated forecasts to subscribers, at most once per debounce window.

        Weather cards subscribe to forecasts over the websocket. Home Assistant
        sends them the forecast once on subscribe and afterwards only when the
        entity calls async_update_listeners(); without this the cards kept
        showing the forecast from the moment the page was opened.
        """
        if self._forecast_push_unsub is not None or self.hass is None:
            return

        async def _push(_now) -> None:
            self._forecast_push_unsub = None
            await self.async_update_listeners(None)

        self._forecast_push_unsub = async_call_later(
            self.hass, FORECAST_PUSH_DEBOUNCE_S, _push
        )

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending forecast push."""
        if self._forecast_push_unsub is not None:
            self._forecast_push_unsub()
            self._forecast_push_unsub = None
        await super().async_will_remove_from_hass()


    def _get_config(self, key: str) -> Any:
        """Get configuration value from options or data."""
        return self._entry.options.get(key, self._entry.data.get(key))

    @property
    def native_temperature(self) -> float | None:
        """Return the temperature."""
        if not self.hass:
            return None
        temp_sensor = self._get_config(CONF_TEMPERATURE_SENSOR)
        if temp_sensor:
            state = self.hass.states.get(temp_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    # Apply unit conversion
                    unit = state.attributes.get("unit_of_measurement")
                    if unit:
                        return UnitConverter.convert_sensor_value(value, "temperature", unit)
                    return value
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def native_pressure(self) -> float | None:
        """Return the pressure (sea-level / QNH).

        Prefers the value from sensor.local_forecast_pressure (which already has
        temp smoothing for QFE→QNH). Falls back to direct calculation if unavailable.
        """
        if not self.hass:
            return None

        # Prefer sensor entity (benefits from temp smoothing and input validation)
        sensor_state = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressure"))
        if sensor_state and sensor_state.state not in ("unknown", "unavailable"):
            try:
                return float(sensor_state.state)
            except (ValueError, TypeError):
                pass

        # Fallback: calculate directly from source sensor
        pressure_sensor = self._get_config(CONF_PRESSURE_SENSOR)
        if pressure_sensor:
            state = self.hass.states.get(pressure_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    # Apply unit conversion
                    unit = state.attributes.get("unit_of_measurement")
                    if unit:
                        value = UnitConverter.convert_sensor_value(value, "pressure", unit)

                    # Convert station pressure (QFE) to sea-level pressure (QNH) if needed
                    pressure_type = self._get_config(CONF_PRESSURE_TYPE) or DEFAULT_PRESSURE_TYPE
                    if pressure_type != PRESSURE_TYPE_RELATIVE:
                        elevation = self._get_config(CONF_ELEVATION) or DEFAULT_ELEVATION
                        temperature = self.native_temperature or 15.0
                        value = self._calculate_sea_level_pressure(value, temperature, elevation)

                    return value
                except (ValueError, TypeError):
                    pass
        return None

    def _calculate_sea_level_pressure(
        self, pressure: float, temperature: float, elevation: float
    ) -> float:
        """Calculate sea level pressure from station pressure."""
        return calculate_sea_level_pressure(pressure, temperature, elevation)

    def _validate_sensor_value(
        self, value: float, sensor_type: str, sensor_id: str = ""
    ) -> float | None:
        """Validate sensor value against QC limits. Returns value or None."""
        import math
        if math.isnan(value) or math.isinf(value):
            _LOGGER.debug("QC: Rejected %s reading (reason: NaN/Inf)", sensor_id)
            return None
        if sensor_type in SENSOR_QC_LIMITS:
            qc_min, qc_max = SENSOR_QC_LIMITS[sensor_type]
            if value < qc_min or value > qc_max:
                _LOGGER.debug(
                    "QC: Rejected %s reading %.2f (reason: out of range [%.1f-%.1f])",
                    sensor_id, value, qc_min, qc_max,
                )
                return None
        return value

    @property
    def humidity(self) -> float | None:
        """Return the humidity."""
        if not self.hass:
            return None
        humidity_sensor = self._get_config(CONF_HUMIDITY_SENSOR)
        if humidity_sensor:
            state = self.hass.states.get(humidity_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    return self._validate_sensor_value(value, "humidity", humidity_sensor)
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def native_wind_speed(self) -> float | None:
        """Return the wind speed."""
        if not self.hass:
            return None
        wind_speed_sensor = self._get_config(CONF_WIND_SPEED_SENSOR)
        if wind_speed_sensor:
            state = self.hass.states.get(wind_speed_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    unit = state.attributes.get("unit_of_measurement")
                    if unit:
                        value = UnitConverter.convert_sensor_value(value, "wind_speed", unit)
                    return self._validate_sensor_value(value, "wind_speed", wind_speed_sensor)
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def wind_bearing(self) -> float | str | None:
        """Return the wind bearing."""
        if not self.hass:
            return None
        wind_direction_sensor = self._get_config(CONF_WIND_DIRECTION_SENSOR)
        if wind_direction_sensor:
            state = self.hass.states.get(wind_direction_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    return self._validate_sensor_value(value, "wind_direction", wind_direction_sensor)
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def native_wind_gust_speed(self) -> float | None:
        """Return the wind gust speed."""
        if not self.hass:
            return None
        wind_gust_sensor = self._get_config(CONF_WIND_GUST_SENSOR)
        if wind_gust_sensor:
            state = self.hass.states.get(wind_gust_sensor)
            if state and state.state not in ("unknown", "unavailable"):
                try:
                    value = float(state.state)
                    unit = state.attributes.get("unit_of_measurement")
                    if unit:
                        value = UnitConverter.convert_sensor_value(value, "wind_speed", unit)
                    return self._validate_sensor_value(value, "wind_speed", wind_gust_sensor)
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def native_dew_point(self) -> float | None:
        """Return the dew point temperature."""
        if not self.hass:
            return None

        # Calculate from temperature and humidity if available
        temp = self.native_temperature
        humidity = self.humidity
        if temp is not None and humidity is not None:
            return calculate_dewpoint(temp, humidity)

        return None

    @property
    def feels_like(self) -> float | None:
        """Return the feels like temperature (alias for native_apparent_temperature).

        This is an alias to ensure compatibility with templates that use
        state_attr("weather.entity", "feels_like").

        Returns:
            Apparent temperature, or actual temperature as fallback.
            Never returns None to prevent template errors.
        """
        apparent = self.native_apparent_temperature
        if apparent is not None:
            return apparent

        # Fallback to actual temperature if apparent temperature unavailable
        temp = self.native_temperature
        if temp is not None:
            return temp

        # Last resort - return 0 to prevent None errors in templates
        return 0.0


    @property
    def native_apparent_temperature(self) -> float | None:
        """Return the apparent temperature (feels like).

        Uses all available sensors dynamically:
        - Temperature (required)
        - Humidity (optional)
        - Wind speed (optional)
        - Solar radiation (optional)
        - Cloud cover (optional)
        """
        if not self.hass:
            return None
        temp = self.native_temperature
        if temp is None:
            return None

        # Get humidity (optional)
        humidity = self.humidity

        # Get wind speed (optional, convert m/s to km/h)
        wind_speed = self.native_wind_speed
        wind_speed_kmh = (wind_speed * 3.6) if wind_speed else None

        # Get solar radiation (optional)
        solar_radiation = None
        solar_sensor_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        if solar_sensor_id:
            solar_state = self.hass.states.get(solar_sensor_id)
            if solar_state and solar_state.state not in ("unknown", "unavailable"):
                try:
                    raw_value = float(solar_state.state)
                    unit = solar_state.attributes.get("unit_of_measurement", "W/m²")
                    # Convert to W/m² (from lux if needed)
                    converted = UnitConverter.convert_solar_radiation(raw_value, unit)
                    solar_radiation = self._validate_sensor_value(converted, "solar_radiation", solar_sensor_id)
                except (ValueError, TypeError):
                    pass

        # Calculate with all available sensors
        return calculate_apparent_temperature(
            temp,
            humidity,
            wind_speed_kmh,
            solar_radiation
        )

    @property
    def cloud_coverage(self) -> int | None:
        """Cloud coverage (0-100 %) from the solar sensor, daytime only.

        The sensor's own ``cloud_coverage`` attribute if it has one, else
        estimated from the 20-minute mean clear-sky index (Kasten & Czeplak).
        """
        if not self.hass:
            return None
        solar_sensor_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        if not solar_sensor_id or not self.hass.states.is_state('sun.sun', 'above_horizon'):
            return None
        cover = self._solar_cloud_cover(
            self.hass.states.get(solar_sensor_id), self.hass.states.get("sun.sun")
        )
        return None if cover is None else int(round(cover))

    def _temperature_cloud_cover(self) -> int | None:
        """Sky cover for the temperature forecast.

        By day the measured value. At night the solar sensor sees nothing, so
        the last value measured with the sun at least NIGHT_CLOUD_MIN_ELEVATION
        high is used for up to NIGHT_CLOUD_MAX_AGE: an overcast evening usually
        stays overcast (no strong night cooling), a clear one stays clear.
        """
        cover = self.cloud_coverage
        now = dt_util.utcnow()
        if cover is not None:
            sun = self.hass.states.get("sun.sun") if self.hass else None
            elevation = sun.attributes.get("elevation") if sun is not None else None
            if isinstance(elevation, (int, float)) and elevation >= NIGHT_CLOUD_MIN_ELEVATION:
                self._day_cloud = (now, cover)
            return cover
        last = getattr(self, "_day_cloud", None)
        if last is not None and now - last[0] <= NIGHT_CLOUD_MAX_AGE:
            return last[1]
        return None

    def _solar_cloud_cover(self, solar_state, sun_state) -> float | None:
        """Cloud cover in % from the solar sensor (None at night / no data).

        Measured value from the sensor's ``cloud_coverage`` attribute, else
        Kasten & Czeplak from the clear-sky index averaged over the last
        CLEAR_SKY_INDEX_WINDOW_MIN minutes. One instantaneous reading only
        tells whether the sun disc is covered right now (sun between cumulus
        reads clear, a passing cloud reads overcast); the mean over ~20 min
        reflects the fraction of the sky (Duchon & O'Malley 1999).

        With the sun below SOLAR_CLOUD_MIN_ELEVATION the reading is not used:
        the last value from a higher sun is kept for up to SOLAR_CLOUD_HOLD
        (a clear afternoon stays clear at sunset), else None (pressure path).
        """
        transparency, theoretical_max = self._solar_transparency(solar_state, sun_state)
        if theoretical_max is not None:
            self._theoretical_max_solar = theoretical_max
        if transparency is None:
            return None
        elevation = sun_state.attributes.get("elevation") if sun_state is not None else None
        if not isinstance(elevation, (int, float)) or elevation < SOLAR_CLOUD_MIN_ELEVATION:
            hold = getattr(self, "_solar_cloud_hold", None)
            if hold is not None and dt_util.utcnow() - hold[0] <= SOLAR_CLOUD_HOLD:
                return hold[1]
            return None
        cover = self._measured_cloud_cover(solar_state, transparency)
        self._solar_cloud_hold = (dt_util.utcnow(), cover)
        return cover

    def _measured_cloud_cover(self, solar_state, transparency: float) -> float:
        """Sensor's own cloud cover, else Kasten & Czeplak from the 20-min mean index."""
        measured = _sensor_cloud_coverage(solar_state)
        if measured is not None:
            return measured

        now = dt_util.utcnow()
        stamp = getattr(solar_state, "last_updated", None) or now
        history = getattr(self, "_clear_sky_index_history", [])
        if not history or history[-1][0] != stamp:
            history.append((stamp, transparency))
        cutoff = now - timedelta(minutes=CLEAR_SKY_INDEX_WINDOW_MIN)
        recent = [k for ts, k in history if not isinstance(ts, datetime) or ts >= cutoff]
        self._clear_sky_index_history = [
            (ts, k) for ts, k in history if not isinstance(ts, datetime) or ts >= cutoff
        ][-200:]
        if not recent:
            recent = [transparency]
        return sky_cover_from_clear_sky_indices(recent)

    @property
    def native_visibility(self) -> float | None:
        """Return the visibility in km (native unit).

        Home Assistant will automatically convert to miles if user has imperial system.

        WMO-compliant visibility estimation:
        1. Base calculation from humidity (8 WMO categories)
        2. Further reduced if fog conditions detected (dewpoint spread)

        Visibility categories (WMO-No. 8):
        - Excellent: > 40 km (RH < 50%)
        - Very good: 20-40 km (RH 50-60%)
        - Good: 10-20 km (RH 60-70%)
        - Moderate: 4-10 km (RH 70-80%)
        - Poor: 2-4 km (RH 80-85%)
        - Very poor: 1-2 km (RH 85-90%)
        - Mist: 1-5 km (RH 90-95%)
        - Fog: < 1 km (RH > 95%)
        """
        if not self.hass:
            return None

        # Get humidity and temperature for visibility estimation
        humidity = self.humidity
        temp = self.native_temperature

        if humidity is None or temp is None:
            return None

        # Calculate visibility from humidity and temperature (returns km)
        visibility_km = calculate_visibility_from_humidity(humidity, temp)

        # Match the observed fog level (same rule as the condition):
        # fog < 1 km, otherwise >= 1 km, mist 1-5 km
        dewpoint = self.native_dew_point
        if dewpoint is not None:
            fog_level = self._fog_level(temp, dewpoint, humidity, self.native_wind_speed)
            visibility_km = apply_fog_visibility(visibility_km, fog_level, temp - dewpoint)

        # Return km (Home Assistant auto-converts to miles for imperial users)
        if visibility_km is not None:
            return round(visibility_km, 1)
        return None

    @property
    def uv_index(self) -> float | None:
        """Return the UV index.

        Estimated from the sun height and the solar sensor (clouds).
        Scale: 0-15+ (0-2 low, 3-5 moderate, 6-7 high, 8-10 very high, 11+ extreme)
        """
        if not self.hass:
            return None

        solar_sensor_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        if not solar_sensor_id:
            return None

        solar_state = self.hass.states.get(solar_sensor_id)
        if not solar_state or solar_state.state in ("unknown", "unavailable"):
            return None

        try:
            raw_value = float(solar_state.state)
            unit = solar_state.attributes.get("unit_of_measurement", "W/m²")
            converted = UnitConverter.convert_solar_radiation(raw_value, unit)
            solar_radiation = self._validate_sensor_value(converted, "solar_radiation", solar_sensor_id)
            if solar_radiation is None:
                return None

            sun_state = self.hass.states.get("sun.sun")
            elevation_deg = sun_state.attributes.get("elevation") if sun_state else None
            if elevation_deg is None:
                return None
            elevation_m = self.hass.config.elevation or 0
            uv = calculate_uv_index_from_solar_radiation(
                solar_radiation,
                float(elevation_deg),
                calculate_theoretical_max_solar_radiation(
                    solar_elevation_deg=float(elevation_deg),
                    elevation_m=elevation_m,
                    linke_turbidity=self._linke_turbidity(),
                ),
                elevation_m,
            )

            return round(uv, 1) if uv is not None else None

        except (ValueError, TypeError):
            pass

        return None

    def _cache_sensor_values(self) -> dict:
        """Cache frequently-accessed sensor values to avoid repeated state reads.
        
        PERFORMANCE OPTIMIZATION (Task 1.3):
        Before: condition() method performed ~25 sensor reads (12 unique + 13 duplicates)
        After: ~8 unique sensor reads cached once at start
        Impact: ~68% reduction in sensor reads (17 duplicates eliminated)
        
        Returns:
            dict: Cached sensor states and computed values
        """
        cache = {}
        
        # Read each sensor ONCE and cache for entire condition() execution
        cache['pressure_change'] = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"))
        cache['enhanced'] = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_enhanced"))
        rain_rate_sensor = self._get_config(CONF_RAIN_RATE_SENSOR)
        cache['rain_rate'] = self.hass.states.get(rain_rate_sensor) if rain_rate_sensor else None
        solar_sensor = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        cache['solar'] = self.hass.states.get(solar_sensor) if solar_sensor else None
        cache['sun'] = self.hass.states.get("sun.sun")
        cache['rain_prob'] = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_rain_probability"))
        
        # Cache native values (from properties that don't call hass.states.get)
        cache['temp'] = self.native_temperature
        cache['pressure'] = self.native_pressure
        cache['humidity'] = self.humidity
        cache['dewpoint'] = self.native_dew_point
        cache['wind_speed'] = self.native_wind_speed
        cache['wind_gust'] = self.native_wind_gust_speed
        
        return cache

    def _check_exceptional_conditions(self, cache: dict) -> str | None:
        """Check for exceptional weather conditions (PRIORITY 0).
        
        REFACTORING (Task 1.4): Extracted from condition() method
        
        Args:
            cache: Cached sensor values from _cache_sensor_values()
            
        Returns:
            str: "exceptional" if detected, None otherwise
        """
        pressure = cache['pressure']
        if pressure is None:
            return None
            
        # 3-hour pressure change for the storm-rate check
        pressure_change_sensor = cache['pressure_change']
        pressure_change = 0.0
        if pressure_change_sensor and pressure_change_sensor.state not in ("unknown", "unavailable", None):
            try:
                pressure_change = float(pressure_change_sensor.state)
            except (ValueError, TypeError):
                pass

        # EXCEPTIONAL: hurricane-force low, or storm-rate pressure change.
        # (A strong anticyclone is calm, settled weather - not exceptional.)
        if pressure < PRESSURE_HURRICANE_THRESHOLD:
            _LOGGER.debug(
                f"⚠️ EXCEPTIONAL WEATHER: Hurricane-force low pressure detected! "
                f"Pressure={pressure:.1f} hPa < {PRESSURE_HURRICANE_THRESHOLD} hPa"
            )
            return "exceptional"

        if abs(pressure_change) > PRESSURE_BOMB_CYCLONE_CHANGE:
            _LOGGER.debug(
                f"⚠️ EXCEPTIONAL WEATHER: Storm-rate pressure change! "
                f"Rapid pressure change: {pressure_change:+.1f} hPa/3h"
            )
            return "exceptional"

        # HAIL: Check atmospheric conditions (actual detection in PRIORITY 1)
        temp = cache['temp']
        humidity = cache['humidity']
        enhanced_sensor = cache['enhanced']
        
        gust_ratio = None
        if enhanced_sensor and enhanced_sensor.state not in ("unknown", "unavailable"):
            gust_ratio = enhanced_sensor.attributes.get("gust_ratio")

        # Wind gust from dedicated sensor (via cache)
        wind_gust = cache['wind_gust']

        # Set internal flag if atmospheric conditions favor hail
        # ALL values must be non-None — if any sensor is missing, flag stays False
        if (pressure is not None and temp is not None and humidity is not None
                and gust_ratio is not None and wind_gust is not None):
            self._hail_conditions_present = (
                pressure < HAIL_PRESSURE_MAX and
                HAIL_TEMP_MIN <= temp <= HAIL_TEMP_MAX and
                humidity > HAIL_HUMIDITY_MIN and
                gust_ratio > HAIL_GUST_RATIO_MIN and
                wind_gust >= HAIL_GUST_MIN
            )

            if self._hail_conditions_present:
                _LOGGER.debug(
                    f"Weather: ⚠️ HAIL-FAVORABLE conditions detected! "
                    f"Pressure={pressure:.1f} hPa (<{HAIL_PRESSURE_MAX}), "
                    f"Temp={temp:.1f}°C (convective zone), Humidity={humidity:.0f}% (high), "
                    f"Gust ratio={gust_ratio:.2f} (very unstable), "
                    f"Wind gust={wind_gust:.1f} m/s (>={HAIL_GUST_MIN}). "
                    f"Will return HAIL if active precipitation is detected."
                )
        else:
            self._hail_conditions_present = False
            
        return None

    @property
    def condition(self) -> str | None:
        """Return the current condition based on Zambretti forecast and current weather."""
        try:
            if not self.hass:
                return ATTR_CONDITION_PARTLYCLOUDY

            # Read each sensor once for all stages
            _cache = self._cache_sensor_values()

            # PRIORITY 0: exceptional weather (extreme pressure, hail conditions)
            exceptional = self._check_exceptional_conditions(_cache)
            if exceptional:
                return exceptional

            # PRIORITY 1: active precipitation from the rain sensor
            precipitation = self._condition_from_active_precipitation(_cache)
            if precipitation is not None:
                return precipitation

            # PRIORITY 2: fog
            fog = self._condition_from_fog(_cache)
            if fog is not None:
                return fog

            # PRIORITY 3+: sky cover and forecast models
            return self._condition_from_sky_and_models(_cache)
        except Exception as e:
            _LOGGER.error(f"Error determining weather condition: {e}", exc_info=True)
            # Partlycloudy is safe fallback for both day and night (HA shows correct icon)
            return ATTR_CONDITION_PARTLYCLOUDY

    def _condition_from_active_precipitation(self, _cache: dict) -> str | None:
        """PRIORITY 1: condition from an active rain sensor (rain/snow/hail/storm).

        Returns the condition, or None when it is not precipitating.
        """

        # PRIORITY 1: Check if currently raining
        rain_rate_sensor_id = self._get_config(CONF_RAIN_RATE_SENSOR)
        if rain_rate_sensor_id:
            rain_sensor = _cache['rain_rate']  # Use cached value
            if rain_sensor and rain_sensor.state not in ("unknown", "unavailable", None):
                try:
                    current_rain = float(rain_sensor.state)
                    # QC: validate rain rate
                    validated = self._validate_sensor_value(current_rain, "precipitation", rain_rate_sensor_id)
                    if validated is None:
                        current_rain = 0.0
                    else:
                        current_rain = validated

                    # Detect sensor type by device_class
                    attrs = rain_sensor.attributes or {}
                    device_class = attrs.get("device_class", "")
                    unit = attrs.get("unit_of_measurement", "")


                    # precipitation_intensity (mm/h or in/h) — full support: rainy + pouring
                    # everything else (mm/in accumulation, unknown) — basic: rainy only
                    if device_class == "precipitation_intensity":
                        # Rate sensor: mm/h or in/h (auto-converted by UnitConverter)
                        is_raining_now = current_rain > 0.1
                        is_pouring_capable = True
                        if is_raining_now:
                            _LOGGER.debug(f"Weather: Rain rate sensor: {current_rain} mm/h → RAINING")
                    else:
                        # Accumulation sensor (mm/in) or unknown — value > 0 means raining
                        # Pouring not available: cannot determine rate without known interval
                        # For pouring support: create a mm/h template sensor (see README)
                        is_raining_now = current_rain > 0
                        is_pouring_capable = False
                        if is_raining_now:
                            _LOGGER.debug(
                                f"Weather: Accumulation sensor: {current_rain} {unit} → RAINING "
                                f"(pouring not available for device_class='{device_class}', see README)"
                            )

                    # If precipitation is detected, check temperature to determine if it's rain or snow
                    if is_raining_now:
                        temp = _cache['temp']  # Use cached value

                        # Check if fog is also present (secondary condition)
                        # Fog info will be added to attributes even though precipitation has priority
                        fog_also_present = False
                        dewpoint = _cache['dewpoint']  # Use cached value
                        humidity = _cache['humidity']  # Use cached value
                        dewpoint_spread = 0.0  # Initialize for logging
                        wind_speed = 0.0  # Initialize for logging

                        if temp is not None and dewpoint is not None and humidity is not None:
                            dewpoint_spread = temp - dewpoint
                            wind_speed = _cache['wind_speed'] or 0.0  # Use cached value

                            # Same rule as PRIORITY 2 (mist is not fog)
                            fog_also_present = (
                                self._fog_level(temp, dewpoint, humidity, _cache['wind_speed']) in FOG_LEVELS_FOG
                            )

                        # Precipitation type by wet-bulb temperature (classify_precipitation_type):
                        # Tw <= 0.5 °C snow, 0.5-1.5 °C mixed, >= 1.5 °C rain

                        if temp is not None:
                            precip_type = classify_precipitation_type(temp, humidity)

                            if precip_type in ("snow", "mixed"):
                                condition = (
                                    ATTR_CONDITION_SNOWY if precip_type == "snow"
                                    else ATTR_CONDITION_SNOWY_RAINY
                                )
                                if fog_also_present:
                                    _LOGGER.debug(
                                        f"Weather: ⚠️ {condition.upper()} + FOG detected simultaneously! "
                                        f"temp={temp:.1f}°C, humidity={humidity:.1f}%, "
                                        f"dewpoint_spread={dewpoint_spread:.1f}°C, wind={wind_speed:.1f} m/s. "
                                        f"Showing {condition} (precipitation priority), fog_detected=True in attributes."
                                    )
                                else:
                                    _LOGGER.debug(
                                        f"Weather: {precip_type.upper()} precipitation detected - "
                                        f"temp={temp:.1f}°C, humidity={humidity if humidity is not None else 'n/a'}%"
                                    )
                                return condition

                            # If we reach here, precipitation is liquid (RAIN or POURING):
                            # wet-bulb >= 1.5 °C

                            # Thunderstorms need convection: lightning-rainy only from the
                            # convective risk check below. Up to 3.1.30 any rain below
                            # 980 hPa was lightning-rainy, but a deep low brings frontal
                            # rain and wind, not necessarily thunder.
                            pressure = _cache['pressure']

                            # HAIL: Moderate low pressure + all hail conditions
                            if hasattr(self, '_hail_conditions_present') and self._hail_conditions_present:
                                _LOGGER.debug(
                                    f"🧊 HAIL DETECTED! Active precipitation + hail-favorable conditions. "
                                    f"Pressure={pressure} hPa, Temp={temp:.1f}°C. Returning HAIL."
                                )
                                return ATTR_CONDITION_HAIL

                            # CONVECTIVE LIGHTNING-RAINY: Local thunderstorm + active rain
                            # Complements barometric models — detects heat/moisture-driven storms
                            # that occur at normal pressure (1005-1022 hPa) with stable/rising trend
                            if temp is not None and humidity is not None and pressure is not None:
                                from homeassistant.util import dt as _dt_util
                                _pc = None
                                _pc_state = _cache.get('pressure_change')
                                if _pc_state is not None and _pc_state.state not in ("unknown", "unavailable"):
                                    try:
                                        _pc = float(_pc_state.state)
                                    except (ValueError, TypeError):
                                        _pc = None
                                _conv_risk = get_convective_risk(
                                    temp, humidity, pressure,
                                    _dt_util.now().hour,
                                    dewpoint,
                                    pressure_change=_pc,
                                )
                                if _conv_risk == CONVECTIVE_RISK_HIGH:
                                    _LOGGER.debug(
                                        f"⛈️ CONVECTIVE LIGHTNING-RAINY! Local thunderstorm conditions: "
                                        f"T={temp:.1f}°C, RH={humidity:.0f}%, P={pressure:.1f} hPa, "
                                        f"Td={dewpoint:.1f}°C. Returning LIGHTNING-RAINY."
                                    )
                                    return ATTR_CONDITION_LIGHTNING_RAINY

                            # RAIN or POURING - Liquid precipitation
                            # WMO: > 7.5 mm/h = heavy rain (pouring)
                            # Pouring only available for precipitation_intensity sensors (mm/h, in/h)
                            # Accumulation sensors (mm/in) report per-interval totals, not rate → rainy only

                            is_pouring = (
                                is_pouring_capable
                                and current_rain > PRECIP_POURING_THRESHOLD  # 7.5 mm/h
                            )

                            if is_pouring:
                                # POURING - Heavy convective rain
                                if fog_also_present and dewpoint is not None and humidity is not None:
                                    _LOGGER.debug(
                                        f"Weather: ⚠️ POURING + FOG detected simultaneously! "
                                        f"value={current_rain:.1f} {unit} (heavy rain), temp={temp:.1f}°C, "
                                        f"dewpoint_spread={dewpoint_spread:.1f}°C, humidity={humidity:.1f}%, wind={wind_speed:.1f} m/s. "
                                        f"Showing POURING (precipitation priority), fog_detected=True in attributes."
                                    )
                                else:
                                    _LOGGER.debug(
                                        f"Weather: Heavy rain (POURING) detected - "
                                        f"value={current_rain:.1f} {unit}, temp={temp:.1f}°C"
                                    )
                                return ATTR_CONDITION_POURING
                            else:
                                # RAINY - Light to moderate rain
                                if fog_also_present and dewpoint is not None and humidity is not None:
                                    _LOGGER.debug(
                                        f"Weather: ⚠️ RAINY + FOG detected simultaneously! "
                                        f"temp={temp:.1f}°C, "
                                        f"dewpoint_spread={dewpoint_spread:.1f}°C, humidity={humidity:.1f}%, wind={wind_speed:.1f} m/s. "
                                        f"Showing RAINY (precipitation priority), fog_detected=True in attributes."
                                    )
                                else:
                                    _LOGGER.debug(
                                        f"Weather: Rain detected - temp={temp:.1f}°C"
                                    )
                                return ATTR_CONDITION_RAINY

                        else:
                            # Temperature is None - cannot determine type, default to RAINY
                            _LOGGER.debug(
                                f"Weather: Precipitation detected but temperature unknown - defaulting to RAINY"
                            )
                            return ATTR_CONDITION_RAINY

                except (ValueError, TypeError) as e:
                    _LOGGER.debug(f"Weather: Error processing rain sensor: {e}")
                    pass
        return None

    def _condition_from_fog(self, _cache: dict) -> str | None:
        """PRIORITY 2: fog from dew point spread, humidity and wind (WMO).

        Returns ATTR_CONDITION_FOG, or None.
        """

        # PRIORITY 2: Check for snow/ice/fog conditions (current observable weather)
        # These are visible weather phenomena and should override forecast
        from datetime import datetime as dt
        temp = _cache['temp']  # Use cached value
        humidity = _cache['humidity']  # Use cached value
        dewpoint = _cache['dewpoint']  # Use cached value

        if temp is not None and dewpoint is not None and humidity is not None:
            dewpoint_spread = temp - dewpoint
            current_hour = dt.now().hour

            # Get rain/snow probability sensor value (used for multiple checks) - from cache
            rain_prob_sensor = _cache['rain_prob']
            rain_prob = 0
            if rain_prob_sensor and rain_prob_sensor.state not in ("unknown", "unavailable", None):
                try:
                    rain_prob = float(rain_prob_sensor.state)
                except (ValueError, TypeError):
                    pass

            # Get snow risk sensor if available (v3.1.3+) - from cache
            snow_risk = None
            snow_risk_sensor = _cache['enhanced']
            if snow_risk_sensor and snow_risk_sensor.state not in ("unknown", "unavailable", None):
                try:
                    snow_risk_attrs = snow_risk_sensor.attributes or {}
                    snow_risk = snow_risk_attrs.get("snow_risk", None)
                except (AttributeError, KeyError, TypeError):
                    pass

            # Snow risk is prediction, not current observation - logged only
            if snow_risk in ("high", "medium", "Vysoké riziko snehu", "Stredné riziko snehu"):
                _LOGGER.debug(
                    f"Weather: Snow risk detected ({snow_risk}) with rain_prob={rain_prob}% - "
                    f"temp={temp:.1f}°C, humidity={humidity:.1f}%, spread={dewpoint_spread:.1f}°C. "
                    f"Not showing snowy in PRIORITY 2 (no active precipitation). "
                    f"Will use forecast model to determine condition."
                )


            # FOG: WMO thresholds, one rule shared with fog_detected and
            # visibility (classify_fog). Dense mist (light) needs night or weak
            # sun and is shown as fog: HA has no mist condition.
            wind_speed = _cache['wind_speed'] or 0.0
            fog_level = self._fog_level(temp, dewpoint, humidity, _cache['wind_speed'])

            if fog_level in FOG_LEVELS_CONDITION:
                _LOGGER.debug(
                    f"Weather: FOG ({fog_level}) - spread={dewpoint_spread:.1f}°C, "
                    f"humidity={humidity:.1f}%, wind={wind_speed:.1f} m/s, hour={current_hour}"
                )
                return ATTR_CONDITION_FOG
            if fog_level == FOG_LEVEL_MIST:
                # WMO mist, visibility 1-5 km, humid but not calm/saturated: show sky
                _LOGGER.debug(
                    f"Weather: MIST (not fog) - spread={dewpoint_spread:.1f}°C, "
                    f"humidity={humidity:.1f}%, wind={wind_speed:.1f} m/s"
                )
        return None

    def _linke_turbidity(self) -> float:
        """Linke turbidity for today at the station (monthly climatology or 3)."""
        climatology = getattr(self, "_turbidity", None)
        if climatology is None:
            return DEFAULT_LINKE_TURBIDITY
        return climatology.value(dt_util.now())

    def _solar_transparency(self, solar_state, sun_state) -> tuple[float | None, float | None]:
        """(transparency 0-1, theoretical max W/m²) from the solar sensor.

        Transparency is the cloud cover the sensor measures itself, else
        measured / clear-sky radiation. None when the sun is too low
        (< 10 W/m² theoretical) or data is missing.
        """
        if not solar_state or not sun_state or solar_state.state in ("unknown", "unavailable", None):
            return None, None
        try:
            raw_value = float(solar_state.state)
        except (ValueError, TypeError):
            return None, None
        unit = solar_state.attributes.get("unit_of_measurement", "W/m²")
        converted = UnitConverter.convert_solar_radiation(raw_value, unit)
        solar_radiation = self._validate_sensor_value(
            converted, "solar_radiation", self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        )
        if solar_radiation is None or solar_radiation < 0:
            return None, None
        theoretical_max = calculate_theoretical_max_solar_radiation(
            solar_elevation_deg=sun_state.attributes.get("elevation", 0),
            elevation_m=self.hass.config.elevation or 0,
            linke_turbidity=self._linke_turbidity(),
        )
        if theoretical_max < 10:
            return None, theoretical_max
        measured = _sensor_cloud_coverage(solar_state)
        if measured is not None:
            return 1 - measured / 100, theoretical_max
        return solar_radiation / theoretical_max, theoretical_max

    def _fog_favourable(self) -> bool:
        """Night, or daytime sun too weak to burn fog off (solar sensor)."""
        if self._is_night():
            return True
        solar_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        if not solar_id:
            return False
        sun_state = self.hass.states.get("sun.sun")
        transparency, theoretical_max = self._solar_transparency(
            self.hass.states.get(solar_id), sun_state
        )
        if transparency is None:
            # Sun just above the horizon has no strength either
            return theoretical_max is not None and theoretical_max < 10
        return transparency < FOG_SUN_TRANSPARENCY_MAX

    def _fog_level(self, temp, dewpoint, humidity, wind_speed) -> str | None:
        """Observed fog level (classify_fog) for the current sun conditions."""
        if temp is None or dewpoint is None or humidity is None:
            return None
        level = classify_fog_held(
            temp - dewpoint,
            humidity,
            wind_speed or 0.0,
            self._fog_favourable(),
            getattr(self, "_fog_prev", None),
        )
        # Unknown wind is read as calm; such a level must not start a hold
        self._fog_prev = level if wind_speed is not None else None
        return level

    def _condition_from_sky_and_models(self, _cache: dict) -> str:
        """PRIORITY 3+: cloudiness from the solar sensor, forecast models, wind."""
        humidity = _cache['humidity']

        # PRIORITY 3: SOLAR RADIATION CLOUD DETECTION (WMO oktas)
        # Real-time cloudiness from solar sensor - highest accuracy
        solar_cloudiness = None
        solar_sensor_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        
        if solar_sensor_id and self.hass.states.is_state('sun.sun', 'above_horizon'):
            cloud_cover = self._solar_cloud_cover(_cache['solar'], _cache['sun'])
            if cloud_cover is not None:
                # Oktas: 0-2 sunny, 3-6 partly cloudy, 7-8 cloudy
                solar_cloudiness = cloud_cover_to_condition(cloud_cover)
                _LOGGER.debug(
                    f"Weather: SOLAR → {solar_cloudiness} "
                    f"(cloud cover {cloud_cover:.0f} % = {cloud_cover / 12.5:.1f} oktas)"
                )

        # ========================================================================
        # PHASE 2: PRESSURE-BASED CURRENT STATE
        # Direct pressure mapping (absolute values) - WMO thresholds
        # Forecast algorithms (Zambretti/Negretti) use trend for 6-12h prediction
        # ========================================================================


        # Check rain sensor availability for precipitation authority
        rain_sensor_id = self._get_config(CONF_RAIN_RATE_SENSOR)
        has_rain_sensor = False
        if rain_sensor_id:
            rain_sensor = _cache['rain_rate']  # Use cached value
            if rain_sensor and rain_sensor.state not in ("unknown", "unavailable", None):
                # Rain sensor is configured AND available → use it as authority
                has_rain_sensor = True
                _LOGGER.debug(
                    f"Weather: Rain sensor AVAILABLE ({rain_sensor_id}), "
                    f"pressure will show cloudiness only (precipitation from sensor)"
                )
            else:
                # Rain sensor configured but NOT available → pressure can indicate precipitation
                _LOGGER.debug(
                    f"Weather: Rain sensor configured ({rain_sensor_id}) but NOT AVAILABLE, "
                    f"pressure will indicate precipitation likelihood"
                )

        current_condition_from_pressure = None

        pressure = _cache['pressure']  # Use cached value
        if pressure is not None:
            # Get temperature for rain/snow determination (used in high-altitude snow logic) - from cache
            temperature = _cache['temp']
            # Precipitation type by wet-bulb (same rule as the rain-sensor path)
            precip_type = classify_precipitation_type(temperature, humidity)


            # WMO pressure thresholds: <970 intense low, 970-990 deep low, 990-1010 low,
            # 1010-1020 normal, 1020-1030 high, >1030 very high


            if pressure < 970:
                # WMO: INTENSE LOW (< 970 hPa)
                # Severe storms, hurricane-force winds
                # Precipitation probability: 90-100%
                if has_rain_sensor:
                    # Rain sensor will handle precipitation → show cloudiness only
                    current_condition_from_pressure = ATTR_CONDITION_CLOUDY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → cloudy "
                        f"(pressure={pressure:.1f} hPa < 970, WMO: Intense Low, rain sensor active → cloudiness only)"
                    )
                else:
                    # No rain sensor → predict precipitation type based on temperature
                    if temperature is not None:
                        if precip_type == "snow":
                            # Cold → SNOWY
                            current_condition_from_pressure = ATTR_CONDITION_SNOWY
                            _LOGGER.debug(
                                f"Weather: PRESSURE → snowy "
                                f"(pressure={pressure:.1f} hPa < 970, temp={temperature:.1f}°C, wet-bulb snow, WMO: Intense Low → snow, no rain sensor)"
                            )
                        elif precip_type == "mixed":
                            # Transition zone → MIXED
                            current_condition_from_pressure = ATTR_CONDITION_SNOWY_RAINY
                            _LOGGER.debug(
                                f"Weather: PRESSURE → snowy-rainy "
                                f"(pressure={pressure:.1f} hPa < 970, temp={temperature:.1f}°C, wet-bulb mixed, WMO: Intense Low → mixed, no rain sensor)"
                            )
                        else:
                            # Warm → heavy rain (a barometer cannot tell thunder)
                            current_condition_from_pressure = ATTR_CONDITION_POURING
                            _LOGGER.debug(
                                f"Weather: PRESSURE → pouring "
                                f"(pressure={pressure:.1f} hPa < 970, temp={temperature:.1f}°C, wet-bulb rain, intense low, no rain sensor)"
                            )
                    else:
                        # Temperature unknown → heavy rain
                        current_condition_from_pressure = ATTR_CONDITION_POURING
                        _LOGGER.debug(
                            f"Weather: PRESSURE → pouring "
                            f"(pressure={pressure:.1f} hPa < 970, temp unknown, intense low, no rain sensor)"
                        )

            elif pressure < 990:  # Deep low (970-990 hPa)
                # WMO: DEEP LOW (970-990 hPa)
                # Strong cyclone, heavy precipitation likely
                # Cloudiness: 80-100% (overcast)
                if has_rain_sensor:
                    # Rain sensor handles precipitation → show cloudiness only
                    current_condition_from_pressure = ATTR_CONDITION_CLOUDY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → cloudy "
                        f"(pressure={pressure:.1f} hPa 970-990, WMO: Deep Low, rain sensor active → cloudiness only)"
                    )
                else:
                    # No rain sensor → WMO Deep Low = HEAVY precipitation
                    # Check temperature to determine type
                    if temperature is not None:
                        if precip_type == "snow":
                            # Cold → SNOWY
                            current_condition_from_pressure = ATTR_CONDITION_SNOWY
                            _LOGGER.debug(
                                f"Weather: PRESSURE → snowy "
                                f"(pressure={pressure:.1f} hPa 970-990, temp={temperature:.1f}°C, wet-bulb snow, WMO: Deep Low → heavy snow, no rain sensor)"
                            )
                        elif precip_type == "mixed":
                            # Transition zone → MIXED
                            current_condition_from_pressure = ATTR_CONDITION_SNOWY_RAINY
                            _LOGGER.debug(
                                f"Weather: PRESSURE → snowy-rainy "
                                f"(pressure={pressure:.1f} hPa 970-990, temp={temperature:.1f}°C, wet-bulb mixed, WMO: Deep Low → heavy mixed, no rain sensor)"
                            )
                        else:
                            # Warm → POURING
                            current_condition_from_pressure = ATTR_CONDITION_POURING
                            _LOGGER.debug(
                                f"Weather: PRESSURE → pouring "
                                f"(pressure={pressure:.1f} hPa 970-990, temp={temperature:.1f}°C, wet-bulb rain, WMO: Deep Low → heavy precipitation, no rain sensor)"
                            )
                    else:
                        # Temperature unknown → default to rain
                        current_condition_from_pressure = ATTR_CONDITION_POURING
                        _LOGGER.debug(
                            f"Weather: PRESSURE → pouring "
                            f"(pressure={pressure:.1f} hPa 970-990, temp unknown, WMO: Deep Low → heavy precipitation, no rain sensor)"
                        )

            elif pressure < 1010:  # Low (990-1010 hPa)
                # WMO: LOW (990-1010 hPa)
                # Cyclonic activity, unsettled weather
                # Split at 1000 hPa: below = rain likely, above = unsettled/cloudy
                if has_rain_sensor:
                    # Rain sensor handles precipitation → show cloudiness only
                    current_condition_from_pressure = ATTR_CONDITION_CLOUDY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → cloudy "
                        f"(pressure={pressure:.1f} hPa 990-1010, WMO: Low, rain sensor active → cloudiness only)"
                    )
                else:
                    # No rain sensor → split at 1000 hPa
                    if pressure < 1000:
                        # 990-1000 hPa → precipitation likely
                        # Check temperature to determine type
                        if temperature is not None:
                            if precip_type == "snow":
                                # Cold → SNOWY
                                current_condition_from_pressure = ATTR_CONDITION_SNOWY
                                _LOGGER.debug(
                                    f"Weather: PRESSURE → snowy "
                                    f"(pressure={pressure:.1f} hPa 990-1000, temp={temperature:.1f}°C, wet-bulb snow, WMO: Low → snow likely, no rain sensor)"
                                )
                            elif precip_type == "mixed":
                                # Transition zone → MIXED
                                current_condition_from_pressure = ATTR_CONDITION_SNOWY_RAINY
                                _LOGGER.debug(
                                    f"Weather: PRESSURE → snowy-rainy "
                                    f"(pressure={pressure:.1f} hPa 990-1000, temp={temperature:.1f}°C, wet-bulb mixed, WMO: Low → mixed likely, no rain sensor)"
                                )
                            else:
                                # Warm → RAINY
                                current_condition_from_pressure = ATTR_CONDITION_RAINY
                                _LOGGER.debug(
                                    f"Weather: PRESSURE → rainy "
                                    f"(pressure={pressure:.1f} hPa 990-1000, temp={temperature:.1f}°C, wet-bulb rain, WMO: Low → rain likely, no rain sensor)"
                                )
                        else:
                            # Temperature unknown → default to rain
                            current_condition_from_pressure = ATTR_CONDITION_RAINY
                            _LOGGER.debug(
                                f"Weather: PRESSURE → rainy "
                                f"(pressure={pressure:.1f} hPa 990-1000, temp unknown, WMO: Low → rain likely, no rain sensor)"
                            )
                    else:
                        # 1000-1010 hPa → CLOUDY (unsettled, rain possible but not certain)
                        # Cloudiness: 60-80%
                        current_condition_from_pressure = ATTR_CONDITION_CLOUDY
                        _LOGGER.debug(
                            f"Weather: PRESSURE → cloudy "
                            f"(pressure={pressure:.1f} hPa 1000-1010, WMO: Low → unsettled/cloudy, no rain sensor)"
                        )

            elif pressure < 1020:
                # WMO: NORMAL (1010-1020 hPa)
                # Variable conditions, split at standard atmospheric pressure
                # Standard: 1013.25 hPa at sea level
                if pressure < 1013:
                    # Below standard → more clouds
                    # Cloudiness: 50-70%
                    current_condition_from_pressure = ATTR_CONDITION_CLOUDY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → cloudy "
                        f"(pressure={pressure:.1f} hPa < 1013, below standard pressure)"
                    )
                else:
                    # Above standard → less clouds
                    # Cloudiness: 20-50%
                    current_condition_from_pressure = ATTR_CONDITION_PARTLYCLOUDY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → partlycloudy "
                        f"(pressure={pressure:.1f} hPa 1013-1020, near standard pressure)"
                    )

            elif pressure < 1030:  # High (1020-1030 hPa)
                # WMO: HIGH (1020-1030 hPa)
                # Anticyclonic, fair weather
                # Cloudiness: 0-20%
                if self._is_night():
                    current_condition_from_pressure = ATTR_CONDITION_CLEAR_NIGHT
                    _LOGGER.debug(
                        f"Weather: PRESSURE → clear-night "
                        f"(pressure={pressure:.1f} hPa < 1030, WMO: High, anticyclone, nighttime)"
                    )
                else:
                    current_condition_from_pressure = ATTR_CONDITION_SUNNY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → sunny "
                        f"(pressure={pressure:.1f} hPa < 1030, WMO: High, anticyclone, daytime)"
                    )

            else:  # >= 1030 hPa
                # WMO: VERY HIGH (> 1030 hPa)
                # Strong anticyclone, settled fine weather
                # Cloudiness: 0-10%
                if self._is_night():
                    current_condition_from_pressure = ATTR_CONDITION_CLEAR_NIGHT
                    _LOGGER.debug(
                        f"Weather: PRESSURE → clear-night "
                        f"(pressure={pressure:.1f} hPa ≥ 1030, WMO: Very High, strong anticyclone, nighttime)"
                    )
                else:
                    current_condition_from_pressure = ATTR_CONDITION_SUNNY
                    _LOGGER.debug(
                        f"Weather: PRESSURE → sunny "
                        f"(pressure={pressure:.1f} hPa ≥ 1030, WMO: Very High, strong anticyclone, daytime)"
                    )


        # ========================================================================
        # PHASE 3: DETERMINE CURRENT CONDITION
        # Priority: 0.Exceptional 1.Solar 2.Pressure 3.Humidity
        # Forecast models (trend-based) reserved for 6-12h predictions
        # ========================================================================
        condition = None

        # PATH 1: SOLAR (if available) - Highest priority, real observation
        if solar_cloudiness is not None:
            # Solar is REAL OBSERVATION → use it directly for cloudiness
            condition = solar_cloudiness
            _LOGGER.debug(
                f"Weather: Using SOLAR cloudiness directly: {condition} "
                f"(real measurement, skipping pressure/humidity)"
            )

        # PATH 2: DIRECT PRESSURE + HUMIDITY (fallback if no solar)
        elif current_condition_from_pressure is not None:
            # We have pressure-based prediction → use it as baseline
            condition = current_condition_from_pressure
            _LOGGER.debug(
                f"Weather: Using PRESSURE cloudiness: {condition} (no solar or forecast model available)"
            )

            # HUMIDITY FINE-TUNING (only in PRESSURE PATH)
            # Humidity refines the pressure-based prediction
            humidity = self.humidity

            if humidity is not None:
                    # VALIDATION: Check if humidity sensor is valid
                    humidity_is_valid = True

                    # Check 1: Humidity should be 0-100%
                    if humidity < 0 or humidity > 100:
                        humidity_is_valid = False
                        _LOGGER.debug(
                            f"Weather: PHASE 3 - Humidity sensor INVALID: {humidity:.1f}% (out of range). "
                            f"Skipping humidity fine-tuning."
                        )

                    # Check 2: Don't override HARD OVERRIDES (fog, windy)
                    # But DO refine precipitation (rainy/pouring can be adjusted!)
                    if condition in (
                        ATTR_CONDITION_FOG,
                        "windy",
                        "windy-variant",
                    ):
                        _LOGGER.debug(
                            f"Weather: PHASE 4 - Skipping humidity for hard override: {condition}"
                        )
                        humidity_is_valid = False

                    if humidity_is_valid:
                        # Humidity refines only the pressure guess. It never
                        # creates or intensifies precipitation (RH is often
                        # > 90 % on dry nights), and at night high RH is the
                        # normal result of cooling, not a sign of cloud.
                        original_condition = condition
                        precipitation = (
                            ATTR_CONDITION_RAINY, ATTR_CONDITION_POURING,
                            ATTR_CONDITION_SNOWY, ATTR_CONDITION_SNOWY_RAINY,
                        )
                        if condition in precipitation and not has_rain_sensor and humidity < 80:
                            # Precipitation reaching the ground keeps the
                            # surface air near saturation; dry air means none.
                            condition = ATTR_CONDITION_CLOUDY
                        elif humidity < 50 and condition == ATTR_CONDITION_CLOUDY:
                            condition = ATTR_CONDITION_PARTLYCLOUDY
                        elif humidity > 80 and not self._is_night():
                            if condition == ATTR_CONDITION_PARTLYCLOUDY:
                                condition = ATTR_CONDITION_CLOUDY
                            elif condition == ATTR_CONDITION_SUNNY:
                                condition = ATTR_CONDITION_PARTLYCLOUDY
                        _LOGGER.debug(
                            f"Weather: PHASE 3 - Humidity fine-tuning: {original_condition} → "
                            f"{condition} (RH={humidity:.1f}%)"
                        )

                    # After humidity fine-tuning, we have: condition with humidity adjustments
                    _LOGGER.debug(
                        f"Weather: PHASE 3 result - After humidity fine-tuning: {condition}"
                    )


        # ========================================================================
        # PHASE 4: WIND CONDITIONS CHECK
        # Check wind AFTER cloudiness determination for best accuracy
        # Wind can ONLY override basic cloudiness conditions (sunny/partlycloudy/cloudy)
        # Wind CANNOT override precipitation/fog (they are more important)
        # ========================================================================
        wind_speed = self.native_wind_speed
        wind_gust = self.native_wind_gust_speed

        if (wind_speed is not None or wind_gust is not None) and condition is not None:
            # Mean wind Beaufort 6+, or gusts Beaufort 8+ (wind warning level)
            is_windy = (
                (wind_speed is not None and wind_speed >= WINDY_MEAN_SPEED_MIN)
                or (wind_gust is not None and wind_gust >= WINDY_GUST_SPEED_MIN)
            )
            if is_windy:
                # Wind can ONLY override basic cloudiness conditions
                # Check if current condition is basic cloudiness (not precipitation/fog)
                basic_cloudiness_conditions = (
                    ATTR_CONDITION_SUNNY,
                    ATTR_CONDITION_CLEAR_NIGHT,
                    ATTR_CONDITION_PARTLYCLOUDY,
                    ATTR_CONDITION_CLOUDY
                )

                if condition in basic_cloudiness_conditions:
                    # Basic cloudiness - wind can override
                    if condition in (ATTR_CONDITION_SUNNY, ATTR_CONDITION_CLEAR_NIGHT, ATTR_CONDITION_PARTLYCLOUDY):
                        # Clear/partly cloudy → windy
                        _LOGGER.debug(
                            f"Weather: PHASE 4 - Wind override → windy "
                            f"(wind={wind_speed:.1f if wind_speed else 0.0} m/s, "
                            f"gust={wind_gust:.1f if wind_gust else 0.0} m/s, "
                            f"wind={wind_speed} m/s, gust={wind_gust} m/s, "
                            f"condition={condition} → clear/partly cloudy)"
                        )
                        condition = "windy"
                    else:  # cloudy
                        # Cloudy → windy-variant
                        _LOGGER.debug(
                            f"Weather: PHASE 4 - Wind override → windy-variant "
                            f"(wind={wind_speed:.1f if wind_speed else 0.0} m/s, "
                            f"gust={wind_gust:.1f if wind_gust else 0.0} m/s, "
                            f"wind={wind_speed} m/s, gust={wind_gust} m/s, "
                            f"condition={condition} → cloudy)"
                        )
                        condition = "windy-variant"
                else:
                    # Precipitation/fog - wind CANNOT override!
                    # Rain, snow, fog are more important than wind
                    _LOGGER.debug(
                        f"Weather: PHASE 4 - Strong wind detected "
                        f"(wind={wind_speed:.1f if wind_speed else 0.0} m/s, "
                        f"gust={wind_gust:.1f if wind_gust else 0.0} m/s, "
                        f"wind={wind_speed} m/s, gust={wind_gust} m/s) "
                        f"but condition={condition} (precipitation/fog) - NOT overriding. "
                        f"Precipitation/fog has priority over wind."
                    )

        # ========================================================================
        # PHASE 5: ABSOLUTE FINAL FALLBACK (Only if pressure sensor missing)
        # This should NEVER happen in normal operation (pressure is REQUIRED sensor!)
        # If we reach here during startup, sensors may not be ready yet
        # ========================================================================
        if condition is None:
            pressure = self.native_pressure
            if pressure is None:
                # Likely startup - sensors not ready yet
                _LOGGER.debug(
                    f"Weather: PHASE 5 - Sensors not ready yet (startup). "
                    f"Pressure sensor not available. Using default condition (partlycloudy) "
                    f"until sensors initialize."
                )
                condition = ATTR_CONDITION_PARTLYCLOUDY  # ✅ Better default than exceptional
            else:
                # Runtime failure - this should never happen!
                _LOGGER.debug(
                    f"Weather: PHASE 5 - No condition could be determined! "
                    f"Pressure={pressure:.1f} hPa available, but no priority matched. "
                    f"This is unexpected - falling back to EXCEPTIONAL."
                )
                condition = ATTR_CONDITION_EXCEPTIONAL



        return condition

    def _is_night(self, check_time: datetime | None = None) -> bool:
        """True when the sun is below the horizon (now: sun.sun; else sun position)."""
        import homeassistant.util.dt as dt_util

        if check_time is None:
            sun_entity = self.hass.states.get("sun.sun")
            if sun_entity:
                return sun_entity.state == "below_horizon"
            check_time = dt_util.utcnow()
        elif check_time.tzinfo is None:
            check_time = dt_util.as_utc(dt_util.as_local(check_time))
        config = self.hass.config
        lat = config.latitude if config.latitude is not None else solar.FALLBACK_LATITUDE
        lon = config.longitude if config.longitude is not None else solar.FALLBACK_LONGITUDE
        return not solar.is_sun_up(check_time, lat, lon)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        if not self.hass:
            return {"attribution": "Local Weather Forecast based on Zambretti and Negretti-Zambra algorithms"}

        attrs = {}

        # Add forecast short term from main sensor
        main_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast"))
        if main_sensor and main_sensor.state not in ("unknown", "unavailable"):
            main_attrs = main_sensor.attributes
            attrs["forecast_short_term"] = main_attrs.get("forecast_short_term", "Unknown")

            # Add Zambretti and Negretti-Zambra forecasts
            zambretti = main_attrs.get("forecast_zambretti", ["Unknown", 0, "A"])
            attrs["forecast_zambretti"] = f"{zambretti[0]}, {zambretti[1]}, {zambretti[2]}"

            negretti = main_attrs.get("forecast_neg_zam", ["Unknown", 0, "A"])
            attrs["forecast_negretti_zambra"] = f"{negretti[0]}, {negretti[1]}, {negretti[2]}"

            # Add pressure trend
            pressure_trend = main_attrs.get("forecast_pressure_trend", ["Steady", 2])
            attrs["pressure_trend"] = f"{pressure_trend[0]}, {pressure_trend[1]}"

            # Add Zambretti numbers for reference
            attrs["zambretti_number"] = zambretti[1] if len(zambretti) > 1 else None
            attrs["neg_zam_number"] = negretti[1] if len(negretti) > 1 else None

        # Get temperature for comfort and fog calculations
        temp = self.native_temperature

        # Add comfort level and feels_like based on apparent temperature
        # Use feels_like property which has built-in fallback logic
        feels_like_temp = self.feels_like
        if feels_like_temp is not None:
            attrs["comfort_level"] = get_comfort_level(feels_like_temp)
            attrs["feels_like"] = round(feels_like_temp, 2)
            _LOGGER.debug(f"Weather: Comfort level={attrs['comfort_level']}, feels_like={attrs['feels_like']}°C")
        else:
            # Should never happen due to feels_like fallbacks, but keep as safety
            attrs["comfort_level"] = "unknown"
            attrs["feels_like"] = 0.0
            _LOGGER.debug("Weather: No feels_like temperature available")

        # Add fog risk if we have dewpoint
        dewpoint = self.native_dew_point
        if temp is not None and dewpoint is not None:
            spread = temp - dewpoint
            humidity = self.humidity
            fog_risk_level = get_fog_risk(temp, dewpoint, humidity)
            attrs["fog_risk"] = fog_risk_level
            attrs["dewpoint_spread"] = round(spread, 2)
            attrs["dew_point"] = round(dewpoint, 2)

            # WMO fog (< 1 km) CURRENTLY present (not just risk), same rule as
            # the condition; dense mist shows the fog icon but is not fog
            fog_level = self._fog_level(temp, dewpoint, humidity, self.native_wind_speed)
            fog_detected = fog_level in FOG_LEVELS_FOG

            attrs["fog_detected"] = fog_detected  # WMO fog, visibility < 1 km
            attrs["fog_level"] = fog_level or "none"  # dense / fog / light (mist) / mist

            _LOGGER.debug(
                f"Weather: Fog risk={fog_risk_level}, fog_detected={fog_detected}, "
                f"temp={temp:.1f}°C, dewpoint={dewpoint:.1f}°C, spread={spread:.1f}°C"
            )

        # Add snow risk and frost/ice risk
        humidity = self.humidity
        if temp is not None and humidity is not None and dewpoint is not None:
            # Calculate spread for use in logging
            spread = temp - dewpoint

            # Get rain probability for snow risk calculation
            rain_prob = 0
            rain_prob_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_rain_probability"))
            if rain_prob_sensor and rain_prob_sensor.state not in ("unknown", "unavailable", None):
                try:
                    rain_prob = float(rain_prob_sensor.state)
                except (ValueError, TypeError):
                    pass

            # Calculate snow risk (pass dewpoint, not spread - function calculates spread internally)
            snow_risk = get_snow_risk(temp, humidity, dewpoint, int(rain_prob) if rain_prob else None)
            attrs["snow_risk"] = snow_risk
            _LOGGER.debug(
                f"Weather: Snow risk={snow_risk}, temp={temp:.1f}°C, "
                f"humidity={humidity:.1f}%, rain_prob={rain_prob}%"
            )

            # Calculate frost/ice risk
            wind_speed = self.native_wind_speed or 0.0
            frost_risk = get_frost_risk(temp, dewpoint, wind_speed, humidity)
            attrs["frost_risk"] = frost_risk
            _LOGGER.debug(
                f"Weather: Frost risk={frost_risk}, temp={temp:.1f}°C, "
                f"dewpoint={dewpoint:.1f}°C, wind={wind_speed:.1f} m/s"
            )

            # Log CRITICAL warnings
            if frost_risk == "critical":
                _LOGGER.debug(
                    f"FrostRisk: CRITICAL BLACK ICE - Temperature={temp:.1f}°C, "
                    f"Humidity={humidity:.1f}%, Spread={spread:.1f}°C"
                )
            if snow_risk == "high":
                _LOGGER.debug(
                    f"❄️ High snow risk: Temperature={temp:.1f}°C, Humidity={humidity:.1f}%, "
                    f"Rain probability={rain_prob}%"
                )

        # Add wind classification (Beaufort Scale) and atmospheric stability
        wind_speed = self.native_wind_speed
        if wind_speed is not None:
            attrs["wind_beaufort_scale"] = self._get_beaufort_number(wind_speed)
            attrs["wind_type"] = self._get_beaufort_wind_type(wind_speed)

        # Add wind gust and gust ratio if available
        wind_gust_sensor_id = self._get_config(CONF_WIND_GUST_SENSOR)
        if wind_gust_sensor_id and wind_speed and wind_speed > 0.1:
            wind_gust_state = self.hass.states.get(wind_gust_sensor_id)
            if wind_gust_state and wind_gust_state.state not in ("unknown", "unavailable"):
                try:
                    value = float(wind_gust_state.state)
                    # Apply unit conversion
                    unit = wind_gust_state.attributes.get("unit_of_measurement")
                    wind_gust = UnitConverter.convert_sensor_value(value, "wind_speed", unit) if unit else value
                    # Gust is exposed via the standard wind_gust_speed attribute
                    # (user's unit). The extra m/s "wind_gust" duplicate was removed.
                    if wind_speed and wind_speed > 0:
                        gust_ratio = wind_gust / wind_speed
                        attrs["gust_ratio"] = round(gust_ratio, 2)
                    else:
                        gust_ratio = 1.0  # Default if wind_speed is 0 or None
                    stability = self._get_atmosphere_stability(wind_speed, gust_ratio)
                    attrs["atmosphere_stability"] = stability
                    _LOGGER.debug(
                        f"Weather: Wind gust={wind_gust:.2f} m/s, ratio={gust_ratio:.2f}, "
                        f"stability={stability}"
                    )
                except (ValueError, TypeError) as e:
                    _LOGGER.debug(f"Weather: Error processing wind gust: {e}")
                    pass

        # Add enhanced forecast details from Enhanced sensor
        enhanced_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_enhanced"))
        enhanced_ok = enhanced_sensor is not None and enhanced_sensor.state not in ("unknown", "unavailable")
        if enhanced_ok:
            enhanced_attrs = enhanced_sensor.attributes or {}

            # Add confidence and adjustments
            if "confidence" in enhanced_attrs:
                attrs["forecast_confidence"] = enhanced_attrs["confidence"]
            if "adjustments" in enhanced_attrs:
                attrs["forecast_adjustments"] = enhanced_attrs["adjustments"]
            if "adjustment_details" in enhanced_attrs:
                attrs["forecast_adjustment_details"] = enhanced_attrs["adjustment_details"]

        # Add rain probability if available
        rain_prob_sensor = self.hass.states.get(resolve_entity_id(self.hass, "sensor.local_forecast_rain_probability"))
        if rain_prob_sensor and rain_prob_sensor.state not in ("unknown", "unavailable"):
            try:
                attrs["rain_probability"] = int(float(rain_prob_sensor.state))
                rain_attrs = rain_prob_sensor.attributes or {}
                if "confidence" in rain_attrs:
                    attrs["rain_confidence"] = rain_attrs["confidence"]
            except (ValueError, TypeError):
                pass

        # Add humidity if available
        humidity = self.humidity
        if humidity is not None:
            attrs["humidity"] = round(humidity, 2)

        # Add visibility estimate based on fog risk
        if "fog_risk" in attrs:
            # Fog present means < 1 km whatever the risk level says
            fog_risk = FOG_RISK_HIGH if attrs.get("fog_detected") else attrs["fog_risk"]
            attrs["visibility_estimate"] = get_visibility_estimate(self.hass, fog_risk)

        # Export theoretical_max_solar for use in solar_radiation_enhanced.yaml
        # This ensures EXACT synchronization (Python math.sin/exp vs Jinja2 approximations)
        if self._theoretical_max_solar is not None:
            attrs["theoretical_max_solar"] = round(self._theoretical_max_solar, 1)
            attrs["linke_turbidity"] = round(self._linke_turbidity(), 2)

        attrs["attribution"] = "Local Weather Forecast based on Zambretti and Negretti-Zambra algorithms"

        # Forecast verification (learned from this station's own errors)
        if self._verifier is not None:
            summary = self._verifier.summary(self._forecast_model())
            attrs["forecast_verification_samples"] = summary["samples"]
            attrs["forecast_mae"] = summary["mae"]  # °C, forecast as shown
            attrs["forecast_mae_uncorrected"] = summary["mae_raw"]
            attrs["forecast_mean_error"] = summary["mean_error"]  # + = formulas too cold
            rain = self._verifier.rain_summary(self._forecast_model())
            if rain["samples"]:
                attrs["rain_verification_samples"] = rain["samples"]
                attrs["rain_brier_score"] = rain["brier"]  # 0 = perfect, lower is better
                attrs["rain_brier_score_uncorrected"] = rain["brier_raw"]
            wet = self._verifier.wet_day_frequency()
            if wet is not None:
                attrs["station_wet_day_share"] = round(wet, 2)
            persistence = self._verifier.pressure_persistence()
            if persistence:
                attrs["pressure_trend_persistence"] = {
                    f"{lead}h": round(factor, 2) for lead, (factor, _w) in persistence.items()
                }
        if self._station_climate is not None:
            attrs["station_mean_max_14d"], attrs["station_mean_min_14d"] = self._station_climate

        # Sager Weathercaster (status also when it does not vote)
        sager_attrs = self._sager_state_attributes(self._forecast_model())
        attrs.update(sager_attrs)
        # All text forecasts in one place: the one this entity uses + Enhanced
        main_attrs = main_sensor.attributes if main_sensor is not None else {}
        attrs.update(text_forecast_attributes(
            self._forecast_model(),
            main_attrs.get("forecast_zambretti"),
            main_attrs.get("forecast_neg_zam"),
            enhanced_sensor.state if enhanced_ok else None,
            (enhanced_sensor.attributes or {}).get("base_forecast") if enhanced_ok else None,
            sager_attrs.get("forecast_sager"),
        ))
        # Analog forecast from the station log
        attrs.update(self._analog_attributes())
        # Rain probability MOS
        attrs.update(self._rain_mos_attributes(self._forecast_model()))

        return attrs

    def _get_beaufort_number(self, wind_speed: float) -> int:
        """Get Beaufort scale number from wind speed (m/s)."""
        return get_beaufort_number(wind_speed)

    def _get_beaufort_wind_type(self, wind_speed: float) -> str:
        """Get wind type description from Beaufort scale in current HA language."""
        beaufort = get_beaufort_number(wind_speed)
        return get_wind_type(self.hass, beaufort)

    def _get_atmosphere_stability(self, wind_speed: float, gust_ratio: float | None) -> str:
        """Determine atmospheric stability based on wind speed and gust ratio."""
        return get_atmosphere_stability(wind_speed, gust_ratio)

    async def async_forecast_daily(self) -> list[Forecast] | None:
        """Return the daily forecast using advanced models."""
        await self._async_refresh_station_climate()
        await self._async_refresh_measured_today()
        result = self._generate_advanced_daily_forecast(3)
        _LOGGER.debug("async_forecast_daily returning %s days", len(result) if result else 0)
        return result

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        """Return the hourly forecast using advanced models."""
        result = self._generate_advanced_hourly_forecast(24)
        _LOGGER.debug("async_forecast_hourly returning %s hours", len(result) if result else 0)
        if result:
            # raw_temperature is internal (verification only)
            result = [{k: v for k, v in f.items() if k != "raw_temperature"} for f in result]
        return result

    # ------------------------------------------------------------------
    # Forecast generation (shared by daily and hourly forecasts)
    # ------------------------------------------------------------------
    def _read_float_state(self, entity_id: str | None, default: float | None = None) -> float | None:
        """Read a numeric state, or return default."""
        if not entity_id:
            return default
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return default
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return default

    def _current_solar_radiation(self) -> float | None:
        """Current solar radiation in W/m² (converted, validated) or None."""
        solar_sensor_id = self._get_config(CONF_SOLAR_RADIATION_SENSOR)
        if not solar_sensor_id:
            return None
        solar_state = self.hass.states.get(solar_sensor_id)
        if not solar_state or solar_state.state in ("unknown", "unavailable"):
            return None
        try:
            raw_value = float(solar_state.state)
        except (ValueError, TypeError):
            return None
        unit = solar_state.attributes.get("unit_of_measurement", "W/m²")
        converted = UnitConverter.convert_solar_radiation(raw_value, unit)
        return self._validate_sensor_value(converted, "solar_radiation", solar_sensor_id)

    def _current_rain_rate(self) -> float:
        """Current rain rate (validated) or 0."""
        rain_rate_sensor_id = self._get_config(CONF_RAIN_RATE_SENSOR)
        value = self._read_float_state(rain_rate_sensor_id)
        if value is None:
            return 0.0
        validated = self._validate_sensor_value(value, "precipitation", rain_rate_sensor_id)
        return validated if validated is not None else 0.0

    def _forecast_model(self) -> str:
        return self._get_config(CONF_FORECAST_MODEL) or DEFAULT_FORECAST_MODEL

    def _latitude(self) -> float:
        return sager_latitude({CONF_LATITUDE: self._get_config(CONF_LATITUDE)}, self.hass)

    def _sager_forecast(self, now=None):
        """Sager forecast (result, status, sky source) with this entity's sky."""
        return entry_sager_forecast(
            self.hass,
            self._entry.entry_id,
            {**self._entry.data, **self._entry.options},
            now or dt_util.utcnow(),
            self._latitude(),
            cloud_cover=self.cloud_coverage,
            raining=self._rain_sensor_ok() and self._current_rain_rate() > 0,
            condition=self.condition,
            fallback_condition=sager_condition_from_pressure(
                get_sager_tracker(self.hass, self._entry.entry_id).latest_pressure
            ),
        )

    def _sager_vote(self, forecast_model: str, now=None) -> int | None:
        """Sager code for the forecast ensemble (None = Sager does not vote)."""
        if forecast_model not in (FORECAST_MODEL_ENHANCED, FORECAST_MODEL_SAGER):
            return None
        result, _status, _source = self._sager_forecast(now)
        return result.code if result is not None else None

    def _sager_state_attributes(self, forecast_model: str, now=None) -> dict[str, Any]:
        result, status, source = self._sager_forecast(now)
        attrs = sager_attributes(
            result,
            status,
            source,
            self._latitude(),
            get_language_index(self.hass),
            get_sager_tracker(self.hass, self._entry.entry_id).latest_wind_speed,
        )
        attrs["models_used"] = models_used(forecast_model, result is not None)
        return attrs

    def _create_hourly_generator(self) -> HourlyForecastGenerator | None:
        """Build the hourly generator from the current sensors and settings.

        Used for the daily AND the hourly forecast, for all three forecast
        models (Zambretti, Negretti-Zambra, Enhanced). The learned
        temperature correction (forecast verification) is attached here.
        """
        pressure = self.native_pressure
        temperature = self.native_temperature
        if pressure is None or temperature is None:
            _LOGGER.debug("Missing pressure or temperature for advanced forecast")
            return None

        # 30-minute mean wind (as the main sensor), else the current reading
        mean_dir, mean_speed = get_sager_tracker(self.hass, self._entry.entry_id).mean_wind(
            dt_util.utcnow()
        )
        bearing = mean_dir if mean_dir is not None else self.wind_bearing
        wind_dir = bearing or 0
        wind_speed = mean_speed if mean_speed is not None else (self.native_wind_speed or 0.0)

        pressure_change_3h = self._read_float_state(
            resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange"), 0.0
        )
        # None when unknown: a missing trend must not be read as "measured flat"
        temp_change_1h = self._read_float_state(
            resolve_entity_id(self.hass, "sensor.local_forecast_temperaturechange"), None
        )

        solar_radiation = self._current_solar_radiation()
        cloud_cover = self._temperature_cloud_cover()  # measured; at night the last day value
        humidity = self.humidity

        latitude = self._latitude()
        longitude = self.hass.config.longitude if self.hass and self.hass.config.longitude is not None else solar.FALLBACK_LONGITUDE
        hemisphere = self._get_config(CONF_HEMISPHERE) or "north"

        elevation = self._get_config(CONF_ELEVATION)
        if elevation is None:
            elevation = self.hass.config.elevation if self.hass and self.hass.config.elevation else DEFAULT_ELEVATION

        forecast_model = self._forecast_model()

        pressure_model = PressureModel(pressure, pressure_change_3h)
        if self._verifier is not None:
            # How a 3-hour tendency really continued at this station
            pressure_model.persistence = self._verifier.pressure_persistence() or None
        temp_model = TemperatureModel(
            temperature,
            temp_change_1h,
            solar_radiation=solar_radiation,
            cloud_cover=cloud_cover,
            humidity=humidity,
            hass=self.hass,
            latitude=latitude,
            longitude=longitude,
            hemisphere=hemisphere,
        )
        # The same Zambretti forecaster serves all models; the model choice
        # is applied inside HourlyForecastGenerator (forecast_model).
        zambretti = ZambrettiForecaster(
            hass=self.hass,
            latitude=latitude,
            solar_radiation=solar_radiation,
        )

        hourly_gen = HourlyForecastGenerator(
            self.hass,
            pressure_model,
            temp_model,
            zambretti,
            # None = no direction measured: no wind correction
            wind_direction=int(round(wind_dir)) % 360 if bearing is not None else None,
            wind_speed=float(wind_speed),
            latitude=latitude,
            elevation=elevation,
            current_rain_rate=self._current_rain_rate(),
            forecast_model=forecast_model,
            current_condition=self.condition,
            longitude=longitude,
        )

        hourly_gen.sager_code = self._sager_vote(forecast_model)

        if self._analog is not None:
            hourly_gen.analog = self._analog
            if self._verifier is not None:
                w_rain, w_temp = self._verifier.analog_weights(forecast_model)
                if not self._get_config(CONF_RAIN_RATE_SENSOR):
                    w_rain = 0.0
                hourly_gen.analog_weights = (w_rain, w_temp)

        if getattr(self, "_station_log", None) is not None and self._analog_enabled():
            # Yesterday's curve at this station plus today's anomaly
            hourly_gen.persistence = diurnal_persistence(
                self._station_log.get, temperature, dt_util.utcnow(), 72
            )
            if self._verifier is not None:
                hourly_gen.persistence_weight = self._verifier.persistence_weight(forecast_model)

        if self._verifier is not None:
            verifier = self._verifier
            hourly_gen.temperature_correction = (
                lambda lead, target: verifier.correction(forecast_model, lead, target)
            )
            rain_correction = self._rain_probability_correction(forecast_model, self._mos_inputs())
            if rain_correction is not None:
                hourly_gen.rain_probability_correction = rain_correction

        _LOGGER.debug(
            "Forecast inputs: model=%s P=%s hPa ΔP=%s hPa/3h T=%s °C ΔT=%s °C/h RH=%s cloud=%s",
            forecast_model, pressure, pressure_change_3h, temperature, temp_change_1h,
            humidity, cloud_cover,
        )
        return hourly_gen

    def _generate_advanced_daily_forecast(self, days: int = 3) -> list[Forecast] | None:
        """Generate the daily forecast (aggregated from the hourly one)."""
        try:
            hourly_gen = self._create_hourly_generator()
            if hourly_gen is None:
                return None
            now = dt_util.utcnow()
            measured = getattr(self, "_measured_today", None)
            if measured is not None and measured[0] != dt_util.as_local(now).date():
                measured = None  # from a previous day
            daily_gen = DailyForecastGenerator(
                hourly_gen,
                climatology=self._station_climate,
                wet_day_frequency=(
                    self._verifier.wet_day_frequency() if self._verifier is not None else None
                ),
                measured_today=measured[1] if measured is not None else None,
            )
            result = daily_gen.generate(days)
            self._daily_raw = [dict(f) for f in result] if result else None
            if result and self._verifier is not None:
                # Learned error of the daily high/low (per lead day and issue hour)
                result = self._verifier.daily_learner(self._forecast_model()).apply(
                    result, now, measured_today=measured[1] if measured is not None else None
                )
            smoother = getattr(self, "_daily_smoother", None)
            if result and smoother is not None:
                result = smoother.apply(result, now)
            return result  # type: ignore[return-value]
        except Exception as e:  # noqa: BLE001
            _LOGGER.error("Error generating advanced daily forecast: %s", e, exc_info=True)
            return None

    def _generate_hourly_with_generator(self, hours: int = 24):
        """Hourly forecast and the generator that made it (for verification)."""
        try:
            hourly_gen = self._create_hourly_generator()
            if hourly_gen is None:
                return None, None
            forecasts = hourly_gen.generate(hours_count=hours, interval_hours=1)
            # The barometric models include hour `hours`, Enhanced stops one
            # hour earlier: show the same hours for every model
            forecasts = forecasts[:hours] if forecasts else forecasts
            entry = getattr(self, "_entry", None)
            if forecasts and hours >= 24 and entry is not None:
                # Shared with the rain probability and main sensors
                try:
                    store_hourly(self.hass, entry.entry_id, forecasts, dt_util.utcnow())
                    async_dispatcher_send(self.hass, hourly_signal(entry.entry_id))
                except Exception as err:  # noqa: BLE001 - sharing must not stop the forecast
                    _LOGGER.debug("Hourly forecast not shared with the sensors: %s", err)
            return forecasts, hourly_gen
        except Exception as e:  # noqa: BLE001
            _LOGGER.error("Error generating advanced hourly forecast: %s", e, exc_info=True)
            return None, None

    def _generate_advanced_hourly_forecast(self, hours: int = 24) -> list[Forecast] | None:
        """Generate the hourly forecast."""
        return self._generate_hourly_with_generator(hours)[0]  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Forecast verification (learning) and station climatology
    # ------------------------------------------------------------------
    def _rain_sensor_ok(self) -> bool:
        """Rain sensor configured and reporting a value."""
        sensor_id = self._get_config(CONF_RAIN_RATE_SENSOR)
        return bool(sensor_id) and self._read_float_state(sensor_id) is not None

    def _note_rain(self, now: datetime | None = None) -> None:
        """Remember the hour if the rain sensor measures precipitation now."""
        if not self._rain_sensor_ok() or self._current_rain_rate() <= 0:
            return
        hour = (now or dt_util.utcnow()).replace(minute=0, second=0, microsecond=0)
        self._wet_hours.add(hour.isoformat())

    def _hour_wet(self, hour_start: datetime) -> bool | None:
        """Was precipitation measured in this hour? None if it cannot be judged.

        Unheated rain gauges miss snow, so cold hours (≤ 2 °C) are not judged,
        unless the gauge is marked as heated (rain_gauge_heated).
        """
        if not self._rain_sensor_ok():
            return None
        temperature = self.native_temperature
        if temperature is not None and temperature <= RAIN_JUDGE_MIN_TEMP and not self._rain_gauge_heated():
            return None
        return hour_start.isoformat() in self._wet_hours

    # ------------------------------------------------------------------
    # Analog forecast (station log)
    # ------------------------------------------------------------------
    def _get_config_default(self, key: str, default):
        value = self._get_config(key)
        return default if value is None else value

    def _rain_gauge_heated(self) -> bool:
        return bool(self._get_config_default(CONF_RAIN_GAUGE_HEATED, DEFAULT_RAIN_GAUGE_HEATED))

    def _analog_enabled(self) -> bool:
        return bool(self._get_config_default(CONF_ENABLE_ANALOG, DEFAULT_ENABLE_ANALOG))

    def _station_hour_record(self, now: datetime) -> HourRecord | None:
        """This hour's station record (None without pressure)."""
        pressure = self.native_pressure
        if pressure is None:
            return None
        hour0 = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0)
        wet = self._hour_wet(hour0 - timedelta(hours=1))
        bearing = self.wind_bearing
        return HourRecord(
            t=hour0.isoformat(),
            p=round(float(pressure), 2),
            dp3=self._read_float_state(
                resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange")
            ),
            temp=self.native_temperature,
            rh=self.humidity,
            wd=float(bearing) if isinstance(bearing, (int, float)) else None,
            ws=self.native_wind_speed if self._get_config(CONF_WIND_SPEED_SENSOR) else None,
            rain_mm=None if wet is None else (1.0 if wet else 0.0),
            cloud=self.cloud_coverage,
        )

    async def _async_update_analog(self, now: datetime, measured: float | None) -> None:
        """Log this hour, verify the analog, and look up the new analogs."""
        log = self._station_log
        if log is None:
            return
        rec = self._station_hour_record(now)
        if rec is None:
            self._analog = None
            return
        log.record(rec)
        if self._verifier is not None:
            model = self._forecast_model()
            if measured is not None:
                self._verifier.verify_analog(measured, now, model=model)
                self._verifier.verify_persistence(measured, now, model=model)
            previous = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
            self._verifier.verify_analog_rain(previous, self._hour_wet(previous), model=model)
        self._analog = await self.hass.async_add_executor_job(find_analogs, log.records(), rec)

    async def _async_initial_analog(self, now: datetime) -> None:
        """Analogs for the current values right after start (not logged)."""
        log = self._station_log
        if log is None:
            return
        try:
            rec = self._station_hour_record(now)
            if rec is not None:
                self._analog = await self.hass.async_add_executor_job(find_analogs, log.records(), rec)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Analog forecast not ready at start: %s", err)
            self._analog = None

    async def _async_import_station_history(self) -> None:
        """Fill the empty station log from the recorder's long-term statistics."""
        log = self._station_log
        if log is None:
            return
        elevation = self._get_config(CONF_ELEVATION)
        if elevation is None:
            elevation = self.hass.config.elevation if self.hass.config.elevation else DEFAULT_ELEVATION
        sensors = {
            "pressure": self._get_config(CONF_PRESSURE_SENSOR),
            "temperature": self._get_config(CONF_TEMPERATURE_SENSOR),
            "humidity": self._get_config(CONF_HUMIDITY_SENSOR),
            "wind_speed": self._get_config(CONF_WIND_SPEED_SENSOR),
            "rain_rate": self._get_config(CONF_RAIN_RATE_SENSOR),
        }
        n = await log.async_import_statistics(
            self.hass,
            sensors,
            pressure_type=self._get_config(CONF_PRESSURE_TYPE) or DEFAULT_PRESSURE_TYPE,
            elevation=float(elevation),
            heated_gauge=self._rain_gauge_heated(),
        )
        _LOGGER.info("Station log: %d hours imported from recorder statistics (%d days)", n, log.days())
        await self._async_initial_analog(dt_util.utcnow())

    def _analog_attributes(self) -> dict[str, Any]:
        log = self._station_log
        if log is None or not self._analog_enabled():
            return {"analog_status": "disabled"}
        attrs: dict[str, Any] = {
            "analog_status": "ok" if self._analog is not None else "collecting",
            "analog_days": log.days(),
        }
        w_rain = w_temp = 0.0
        if self._verifier is not None:
            model = self._forecast_model()
            w_rain, w_temp = self._verifier.analog_weights(model)
            if not self._get_config(CONF_RAIN_RATE_SENSOR):
                w_rain = 0.0
            summary = self._verifier.analog_summary(model)
            attrs["analog_verification_samples"] = summary["temperature_samples"]
        attrs["analog_rain_weight"] = w_rain
        attrs["analog_temperature_weight"] = w_temp
        if self._verifier is not None:
            model = self._forecast_model()
            attrs["persistence_weight"] = self._verifier.persistence_weight(model)
            attrs["persistence_verification_samples"] = self._verifier.persistence_summary(model)["samples"]
        return attrs

    # ------------------------------------------------------------------
    # Rain probability MOS
    # ------------------------------------------------------------------
    def _rain_mos_enabled(self) -> bool:
        return bool(self._get_config(CONF_RAIN_RATE_SENSOR)) and bool(
            self._get_config_default(CONF_ENABLE_RAIN_MOS, DEFAULT_ENABLE_RAIN_MOS)
        )

    def _mos_inputs(self) -> dict[str, float | None] | None:
        """Current MOS predictors (None = MOS off or no rain sensor)."""
        if not self._rain_mos_enabled():
            return None
        bearing = self.wind_bearing
        return {
            "dp3": self._read_float_state(
                resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange")
            ),
            "rh": self.humidity,
            "temp": self.native_temperature,
            "dewpoint": self.native_dew_point,
            "wd": float(bearing) if isinstance(bearing, (int, float)) else None,
            "cloud": self.cloud_coverage,
        }

    def _rain_probability_correction(self, forecast_model: str, mos_inputs: dict | None):
        """Calibrated rain chance: MOS once it proved better, else the band calibration."""
        verifier = self._verifier
        if verifier is None or not self._get_config(CONF_RAIN_RATE_SENSOR):
            return None
        use_mos = mos_inputs is not None and self._rain_mos_enabled()

        def _correct(lead: int, prob: float) -> float:
            if use_mos:
                features = rain_mos_features(
                    prob,
                    mos_inputs.get("dp3"), mos_inputs.get("rh"), mos_inputs.get("temp"),
                    mos_inputs.get("dewpoint"), mos_inputs.get("wd"), mos_inputs.get("cloud"),
                )
                mos = verifier.rain_mos_probability(lead, features, model=forecast_model)
                if mos is not None:
                    return mos
            return verifier.rain_probability(forecast_model, lead, prob)

        return _correct

    def _rain_mos_attributes(self, forecast_model: str) -> dict[str, Any]:
        if self._verifier is None or not self._rain_mos_enabled():
            return {}
        summary = self._verifier.rain_mos_summary(forecast_model)
        return {
            "rain_mos_samples": summary["samples"],
            "rain_mos_brier": summary["brier"],
            "rain_mos_active": summary["active"],
        }

    def _learn_from_station(self, now: datetime) -> None:
        """Hourly learning from the station's own sensors (rain, pressure)."""
        verifier = self._verifier
        if verifier is None:
            return
        hour0 = now.replace(minute=0, second=0, microsecond=0)
        self._note_rain(now)
        # it was still raining at the end of the previous hour
        if self._rain_sensor_ok() and self._current_rain_rate() > 0:
            self._wet_hours.add((hour0 - timedelta(hours=1)).isoformat())

        previous = hour0 - timedelta(hours=1)
        verifier.learn_rain(self._forecast_model(), previous, self._hour_wet(previous))

        local_now = dt_util.as_local(now)
        if local_now.hour == 0 and self._get_config(CONF_RAIN_RATE_SENSOR):
            day_start = dt_util.as_utc(
                local_now.replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
            )
            day_hours = [(day_start + timedelta(hours=h)).isoformat() for h in range(24)]
            verifier.learn_wet_day(
                (local_now - timedelta(days=1)).date().isoformat(),
                any(h in self._wet_hours for h in day_hours) if self._rain_sensor_ok() else None,
            )

        cutoff = (hour0 - timedelta(hours=48)).isoformat()
        self._wet_hours = {h for h in self._wet_hours if h >= cutoff}

        pressure = self.native_pressure
        tendency = self._read_float_state(
            resolve_entity_id(self.hass, "sensor.local_forecast_pressurechange")
        )
        if pressure is not None and tendency is not None:
            verifier.learn_pressure(pressure, tendency, now)

    async def _async_hourly_verification(self, _now=None) -> None:
        """Verify the forecasts for this hour, then record the new forecast."""
        await self._async_refresh_station_climate()
        if self._verifier is None:
            return
        now = dt_util.utcnow()
        self._learn_from_station(now)
        model = self._forecast_model()
        measured = self.native_temperature
        if measured is not None:
            n = self._verifier.verify(model, measured)
            if n:
                _LOGGER.debug("Forecast verification: %s predictions checked (T=%.1f °C)", n, measured)
        try:
            await self._async_update_analog(now, measured)
        except Exception as err:  # noqa: BLE001 - optional model must not stop learning
            _LOGGER.warning("Analog forecast skipped this hour: %s", err)
            self._analog = None
        forecasts, hourly_gen = self._generate_hourly_with_generator(24)
        if forecasts:
            self._verifier.record(model, forecasts, mos_inputs=self._mos_inputs())
            if hourly_gen is not None and hourly_gen.analog_pairs:
                self._verifier.record_analog(hourly_gen.analog_pairs, model=model)
            if hourly_gen is not None and getattr(hourly_gen, "persistence_pairs", None):
                self._verifier.record_persistence(hourly_gen.persistence_pairs, model=model)
        try:
            await self._async_refresh_measured_today()
            self._generate_advanced_daily_forecast(3)
            await self._async_learn_daily_extremes(now, self._daily_raw)
        except Exception as err:  # noqa: BLE001 - daily learning must not stop the hourly one
            _LOGGER.debug("Daily high/low learning skipped this hour: %s", err)

    async def _async_learn_daily_extremes(self, now, daily_raw) -> None:
        """Verify the finished days, then store the new daily forecast.

        A day is verified once its last hour is in the statistics (from 01:00
        of the next day) by the measured high/low of the temperature sensor.
        The forecast is stored before the learned correction, so the learner
        sees the error of the formulas themselves.
        """
        if self._verifier is None:
            return
        learner = self._verifier.daily_learner(self._forecast_model())
        complete_before = dt_util.as_local(now - timedelta(hours=1)).date()
        for day in learner.pending_days(before=complete_before.isoformat()):
            measured = await self._async_measured_day(date.fromisoformat(day))
            if measured is None:
                learner.state["pending"].pop(day, None)  # no statistics for that day
                continue
            learner.verify(day, measured[0], measured[1])
        if daily_raw:
            learner.record(daily_raw, now)
        self._verifier.save()

    async def _async_measured_day(self, day) -> tuple[float, float] | None:
        """Measured (high, low) of a past local day from the recorder statistics."""
        temp_sensor = self._get_config(CONF_TEMPERATURE_SENSOR)
        if not temp_sensor:
            return None
        start_local = datetime.combine(day, datetime.min.time(), dt_util.DEFAULT_TIME_ZONE)
        start = dt_util.as_utc(start_local)
        end = dt_util.as_utc(start_local + timedelta(days=1))
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period

            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass, start, end, {temp_sensor}, "hour", None, {"min", "max"},
            )
        except Exception as err:  # noqa: BLE001 - recorder/statistics unavailable
            _LOGGER.debug("Measured high/low of %s unavailable: %s", day, err)
            return None
        rows = stats.get(temp_sensor, []) if stats else []
        highs = [r["max"] for r in rows if r.get("max") is not None]
        lows = [r["min"] for r in rows if r.get("min") is not None]
        if len(highs) < 20 or len(lows) < 20:
            return None  # sensor offline for part of the day
        state = self.hass.states.get(temp_sensor)
        unit = state.attributes.get("unit_of_measurement") if state is not None else None

        def _c(v: float) -> float:
            return UnitConverter.convert_sensor_value(v, "temperature", unit) if unit else v

        return _c(max(highs)), _c(min(lows))

    async def _async_refresh_measured_today(self) -> None:
        """Measured min/max of the temperature sensor since local midnight.

        Today's high/low then use what was measured for the hours already
        past instead of estimating them. Refreshed at most every 5 minutes;
        without recorder statistics the estimate stays in use.
        """
        now = dt_util.utcnow()
        if self._measured_today_updated and now - self._measured_today_updated < timedelta(minutes=5):
            return
        self._measured_today_updated = now
        temp_sensor = self._get_config(CONF_TEMPERATURE_SENSOR)
        if not temp_sensor:
            self._measured_today = None
            return
        local_now = dt_util.as_local(now)
        midnight = dt_util.as_utc(local_now.replace(hour=0, minute=0, second=0, microsecond=0))
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period

            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass, midnight, now, {temp_sensor}, "5minute", None, {"min", "max"},
            )
            rows = stats.get(temp_sensor, []) if stats else []
            unit = None
            state = self.hass.states.get(temp_sensor)
            if state is not None:
                unit = state.attributes.get("unit_of_measurement")

            def _c(v):
                if v is None or not unit:
                    return v
                return UnitConverter.convert_sensor_value(v, "temperature", unit)

            rows = [{"min": _c(r.get("min")), "max": _c(r.get("max"))} for r in rows]
            extremes = today_extremes(rows, self.native_temperature)
            self._measured_today = (local_now.date(), extremes) if extremes else None
        except Exception as err:  # noqa: BLE001 - recorder/statistics unavailable
            _LOGGER.debug("Measured temperatures of today unavailable: %s", err)
            self._measured_today = None

    async def _async_refresh_station_climate(self) -> None:
        """Mean daily max/min of the station's last 14 days (recorder statistics).

        Used to pull forecast days 2-3 towards the station's recent climate:
        a pressure-based forecast has little skill beyond ~24 h, and regressing
        towards the climatological mean is the standard way to keep a weak
        forecast honest. Refreshed at most every 6 hours.
        """
        now = dt_util.utcnow()
        if self._station_climate_updated and now - self._station_climate_updated < timedelta(hours=6):
            return
        self._station_climate_updated = now
        temp_sensor = self._get_config(CONF_TEMPERATURE_SENSOR)
        if not temp_sensor:
            return
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period

            start = (now - timedelta(days=14)).replace(minute=0, second=0, microsecond=0)
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass, start, now, {temp_sensor}, "day", None, {"min", "max"},
            )
            rows = stats.get(temp_sensor, []) if stats else []
            maxima = [r["max"] for r in rows if r.get("max") is not None]
            minima = [r["min"] for r in rows if r.get("min") is not None]
            if len(maxima) < 5 or len(minima) < 5:
                self._station_climate = None
                return
            unit = None
            state = self.hass.states.get(temp_sensor)
            if state is not None:
                unit = state.attributes.get("unit_of_measurement")

            def _c(v: float) -> float:
                return UnitConverter.convert_sensor_value(v, "temperature", unit) if unit else v

            self._station_climate = (
                round(_c(sum(maxima) / len(maxima)), 1),
                round(_c(sum(minima) / len(minima)), 1),
            )
            _LOGGER.debug(
                "Station climate (%s days): mean max %.1f °C, mean min %.1f °C",
                len(maxima), *self._station_climate,
            )
        except Exception as err:  # noqa: BLE001 - recorder/statistics unavailable
            _LOGGER.debug("Station climatology unavailable: %s", err)
            self._station_climate = None
