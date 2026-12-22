"""Constants for the Local Weather Forecast integration."""
from typing import Final

DOMAIN: Final = "local_weather_forecast"
# Keep in sync with manifest.json "version" (used for device sw_version)
VERSION: Final = "3.4.0"

# Configuration keys - Required sensors
CONF_PRESSURE_SENSOR: Final = "pressure_sensor"
CONF_TEMPERATURE_SENSOR: Final = "temperature_sensor"
CONF_WIND_DIRECTION_SENSOR: Final = "wind_direction_sensor"
CONF_WIND_SPEED_SENSOR: Final = "wind_speed_sensor"
CONF_ELEVATION: Final = "elevation"
CONF_LANGUAGE: Final = "language"
CONF_PRESSURE_TYPE: Final = "pressure_type"

# Configuration keys - Optional extended sensors (v3.1.0+)
CONF_HUMIDITY_SENSOR: Final = "humidity_sensor"

CONF_SOLAR_RADIATION_SENSOR: Final = "solar_radiation_sensor"
CONF_VISIBILITY_SENSOR: Final = "visibility_sensor"
CONF_WIND_GUST_SENSOR: Final = "wind_gust_sensor"
CONF_RAIN_RATE_SENSOR: Final = "rain_rate_sensor"
# Note: CONF_PRECIPITATION_SENSOR removed - use CONF_RAIN_RATE_SENSOR instead (supports both mm/h and mm accumulation)
CONF_LATITUDE: Final = "latitude"
CONF_HEMISPHERE: Final = "hemisphere"  # v3.1.4+ - Hemisphere for seasonal adjustments

# Configuration keys - Feature flags
CONF_ENABLE_WEATHER_ENTITY: Final = "enable_weather_entity"
CONF_ENABLE_EXTENDED_SENSORS: Final = "enable_extended_sensors"
CONF_FORECAST_INTERVAL: Final = "forecast_interval"
CONF_FORECAST_MODEL: Final = "forecast_model"  # v3.1.4+ - Which forecast model to use
CONF_ENABLE_SAGER: Final = "enable_sager"  # v3.2.0+ - Sager Weathercaster (needs wind direction)
CONF_ENABLE_ANALOG: Final = "enable_analog"  # v3.3.0+ - Analog forecast from the station log
CONF_ANALOG_HISTORY_IMPORT: Final = "analog_history_import"  # v3.3.0+ - Fill the log from recorder statistics
CONF_ENABLE_RAIN_MOS: Final = "enable_rain_mos"  # v3.3.0+ - Rain probability MOS (needs rain sensor)
CONF_RAIN_GAUGE_HEATED: Final = "rain_gauge_heated"  # v3.4.0+ - Gauge melts snow: cold hours are judged

# Hemisphere options (v3.1.4+)
HEMISPHERE_NORTH: Final = "north"  # Northern hemisphere (latitude >= 0)
HEMISPHERE_SOUTH: Final = "south"  # Southern hemisphere (latitude < 0)

# Pressure types
PRESSURE_TYPE_ABSOLUTE: Final = "absolute"  # QFE - Station pressure
PRESSURE_TYPE_RELATIVE: Final = "relative"  # QNH - Sea level pressure

# Forecast models (v3.1.4+)
FORECAST_MODEL_ZAMBRETTI: Final = "zambretti"  # Original Zambretti algorithm
FORECAST_MODEL_NEGRETTI: Final = "negretti"    # Negretti & Zambra slide rule algorithm
FORECAST_MODEL_ENHANCED: Final = "enhanced"    # Dynamic weighting: adapts based on pressure change rate (best accuracy)
FORECAST_MODEL_SAGER: Final = "sager"          # v3.2.0+ Sager Weathercaster (needs wind direction sensor)

# Defaults
DEFAULT_ELEVATION: Final = 0
DEFAULT_LATITUDE: Final = 50.0  # Europe middle latitude
DEFAULT_LANGUAGE: Final = "en"
DEFAULT_PRESSURE_TYPE: Final = PRESSURE_TYPE_ABSOLUTE
DEFAULT_ENABLE_WEATHER_ENTITY: Final = False
DEFAULT_ENABLE_EXTENDED_SENSORS: Final = False
DEFAULT_FORECAST_INTERVAL: Final = 3  # hours
DEFAULT_FORECAST_MODEL: Final = FORECAST_MODEL_ENHANCED  # v3.1.4+ - Default to enhanced (best accuracy)
DEFAULT_HEMISPHERE: Final = HEMISPHERE_NORTH  # v3.1.4+ - Default to northern hemisphere
DEFAULT_ENABLE_SAGER: Final = True
DEFAULT_ENABLE_ANALOG: Final = True
DEFAULT_ANALOG_HISTORY_IMPORT: Final = True
DEFAULT_ENABLE_RAIN_MOS: Final = True
DEFAULT_RAIN_GAUGE_HEATED: Final = False

# Languages (available in UI configuration)
LANGUAGES: Final = {
    "de": "Deutsch (German)",
    "en": "English",
    "gr": "Ελληνικά (Greek)",
    "it": "Italiano (Italian)",
    "sk": "Slovenčina (Slovak)",
}

# Language index mapping to forecast_data.py arrays
# forecast_data.py format: [German, English, Greek, Italian, Slovak]
LANGUAGE_INDEX: Final = {
    "de": 0,  # German
    "en": 1,  # English
    "gr": 2,  # Greek
    "it": 3,  # Italian
    "sk": 4,  # Slovak
}

# Sensor update intervals
# These define the time window for calculating changes
# Actual number of stored records depends on sensor update frequency
# e.g., if sensor updates every 5 minutes:
#   - PRESSURE: 180 min ÷ 5 min = ~36 records
#   - TEMPERATURE: 60 min ÷ 5 min = ~12 records
#
# IMPORTANT: We keep BOTH time-based AND count-based limits:
#   - Time limit ensures we don't use stale data (>3h old)
#   - Count limit ensures we have enough records even if sensor updates irregularly
PRESSURE_CHANGE_MINUTES: Final = 180  # 3 hours
TEMPERATURE_CHANGE_MINUTES: Final = 60  # 1 hour
PRESSURE_MIN_RECORDS: Final = 36  # Minimum records to keep (even if older than 180 min)
TEMPERATURE_MIN_RECORDS: Final = 12  # Minimum records to keep (even if older than 60 min)

# Pressure thresholds
PRESSURE_TREND_RISING: Final = 1.6
PRESSURE_TREND_FALLING: Final = -1.6

# Precipitation measured now: more than this (mm/h or mm) is "raining", and
# the probability for the current hour is then at least RAINING_PROBABILITY
RAINING_THRESHOLD: Final = 0.01
RAINING_PROBABILITY: Final = 95

# Pressure QC thresholds (AWS quality control)
PRESSURE_QC_MIN: Final = 870.0  # hPa - Lowest recorded sea-level pressure (Typhoon Tip, 1979)
PRESSURE_QC_MAX: Final = 1084.0  # hPa - Highest recorded sea-level pressure (Agata, Siberia, 1968)
PRESSURE_SPIKE_LIMIT: Final = 10.0  # hPa - Max allowed change between consecutive readings
TEMPERATURE_SPIKE_LIMIT: Final = 10.0  # °C - Max allowed change between consecutive readings

# Temperature QC thresholds
TEMPERATURE_QC_MIN: Final = -89.2  # °C - Lowest recorded (Vostok Station, Antarctica, 1983)
TEMPERATURE_QC_MAX: Final = 56.7  # °C - Highest recorded (Death Valley, USA, 1913)

# Humidity QC thresholds
HUMIDITY_QC_MIN: Final = 0.0  # %
HUMIDITY_QC_MAX: Final = 100.0  # %

# Wind QC thresholds
WIND_SPEED_QC_MIN: Final = 0.0  # m/s
WIND_SPEED_QC_MAX: Final = 114.0  # m/s - Highest recorded (Mt. Washington, 1934 + tropical cyclones)
WIND_DIRECTION_QC_MIN: Final = 0.0  # degrees
WIND_DIRECTION_QC_MAX: Final = 360.0  # degrees

# Solar radiation QC thresholds
SOLAR_RADIATION_QC_MIN: Final = 0.0  # W/m²
SOLAR_RADIATION_QC_MAX: Final = 1500.0  # W/m² - Above solar constant (1361) with margin

# Rain rate QC thresholds
RAIN_RATE_QC_MIN: Final = 0.0  # mm/h
RAIN_RATE_QC_MAX: Final = 500.0  # mm/h - Extreme tropical rainfall ceiling

# Centralized QC limits: sensor_type → (min, max)
SENSOR_QC_LIMITS: Final = {
    "pressure": (PRESSURE_QC_MIN, PRESSURE_QC_MAX),
    "temperature": (TEMPERATURE_QC_MIN, TEMPERATURE_QC_MAX),
    "humidity": (HUMIDITY_QC_MIN, HUMIDITY_QC_MAX),
    "wind_speed": (WIND_SPEED_QC_MIN, WIND_SPEED_QC_MAX),
    "wind_direction": (WIND_DIRECTION_QC_MIN, WIND_DIRECTION_QC_MAX),
    "solar_radiation": (SOLAR_RADIATION_QC_MIN, SOLAR_RADIATION_QC_MAX),
    "precipitation": (RAIN_RATE_QC_MIN, RAIN_RATE_QC_MAX),
}

# Exceptional weather thresholds
PRESSURE_HURRICANE_THRESHOLD: Final = 950.0  # hPa - Hurricane-force low pressure
# hPa/3h - Pressure change in a severe windstorm. Met Office calls > 6 hPa/3h
# "very rapid"; 10 hPa/3h is reached in damaging storms. (The bomb-cyclone
# rule is 24 hPa in 24 h; up to 3.1.30 that was misread as 24 hPa in 3 h,
# which never happens.)
PRESSURE_BOMB_CYCLONE_CHANGE: Final = 10.0

# Hail detection thresholds (Brooks et al. 2003, Allen & Karoly 2014, ESSL, Bradbury et al. 1994)
HAIL_PRESSURE_MAX: Final = 1015.0  # hPa - Thunderstorm with hail (ESSL: significant hail <1000, general hail up to 1015 hPa)
HAIL_TEMP_MIN: Final = 18.0  # °C - Min CAPE proxy (Brooks et al. 2003, Allen & Karoly 2014)
HAIL_TEMP_MAX: Final = 35.0  # °C - Max before freezing level too high (NOAA "Florida effect")
HAIL_HUMIDITY_MIN: Final = 65.0  # % - Surface moisture for thunderstorm (SPC: Td>13°C equivalent)
HAIL_GUST_RATIO_MIN: Final = 2.0  # ratio - Severe convective outflow (Bradbury et al. 1994)
HAIL_GUST_MIN: Final = 15.0  # m/s - Min gust speed to prevent false ratio at light wind (WMO severe)

# Lightning-rainy detection threshold (Groenemeijer & van Delden 2007)

# Fog detection thresholds (WMO compliant)
# Fog is near-saturated air. A station humidity sensor reads ±2-3 %, so
# 92-95 % (spread ~1 °C) is also overcast drizzle with km of visibility;
# fog in breeze needs RH > 97 %. Calm dense mist keeps the wider band.
FOG_DEWPOINT_CRITICAL: Final = 0.3  # °C - Dense fog (vis <200m)
FOG_DEWPOINT_FOG: Final = 0.5  # °C - Fog (vis <1km)
FOG_DEWPOINT_LIKELY: Final = 1.0  # °C - Mist visibility 1 km (interpolation start)
FOG_DEWPOINT_POSSIBLE: Final = 1.5  # °C - Dense mist (calm, night or weak sun)
FOG_DEWPOINT_MIST: Final = 4.0  # °C - Mist (vis 1-5km)
FOG_HUMIDITY_CRITICAL: Final = 98.0  # % - Dense fog threshold
FOG_HUMIDITY_FOG: Final = 97.0  # % - Fog threshold
FOG_HUMIDITY_MEDIUM: Final = 90.0  # % - Dense mist threshold
FOG_HUMIDITY_MIST: Final = 85.0  # % - Mist threshold
FOG_WIND_CALM: Final = 1.0  # m/s - Very calm (fog forms easily)
FOG_WIND_LIGHT: Final = 3.0  # m/s - Light wind (fog dissipates)
# Hysteresis: fog shown once ends only when the air is clearly drier
FOG_HOLD_SPREAD: Final = 0.3  # °C
FOG_HOLD_HUMIDITY: Final = 1.5  # %
FOG_HOLD_WIND: Final = 0.5  # m/s

# Precipitation type thresholds (wet-bulb temperature Tw)
# Surface rain/snow partitioning follows Tw, not air temperature: falling snow is
# cooled by evaporation in dry air and melts in humid air. 50 % snow at Tw ~1 °C
# (Ding et al. 2014, J. Hydrol. 513; Sims & Liu 2015, J. Hydrometeor. 16).
PRECIP_SNOW_WETBULB_MAX: Final = 0.5  # °C - Tw at or below: snow
PRECIP_RAIN_WETBULB_MIN: Final = 1.5  # °C - Tw at or above: rain; between: mixed (sleet)
PRECIP_POURING_THRESHOLD: Final = 7.5  # mm/h - Heavy rain threshold

# Barometric constants
LAPSE_RATE: Final = 0.0065  # K/m
GRAVITY_CONSTANT: Final = 5.257
KELVIN_OFFSET: Final = 273.15

# Forecast intervals (hours)
FORECAST_INTERVALS: Final = [1, 3, 6, 12, 24]

# Comfort levels
COMFORT_VERY_COLD: Final = "very_cold"
COMFORT_COLD: Final = "cold"
COMFORT_COOL: Final = "cool"
COMFORT_COMFORTABLE: Final = "comfortable"
COMFORT_WARM: Final = "warm"
COMFORT_HOT: Final = "hot"
COMFORT_VERY_HOT: Final = "very_hot"

# Fog risk levels
FOG_RISK_NONE: Final = "none"
FOG_RISK_LOW: Final = "low"
FOG_RISK_MEDIUM: Final = "medium"
FOG_RISK_HIGH: Final = "high"

# Observed fog levels (classify_fog). WMO: fog < 1 km, mist (BR) 1-5 km.
FOG_LEVEL_DENSE: Final = "dense"  # dense fog, vis < 200 m
FOG_LEVEL_FOG: Final = "fog"  # fog, vis < 1 km
FOG_LEVEL_LIGHT: Final = "light"  # mist, calm + near saturation; night or weak sun
FOG_LEVEL_MIST: Final = "mist"  # mist, vis 1-5 km
# WMO fog (fog_detected, visibility < 1 km)
FOG_LEVELS_FOG: Final = (FOG_LEVEL_DENSE, FOG_LEVEL_FOG)
# Shown as the "fog" condition: HA has no mist condition, so dense mist
# uses the fog icon (as METAR BR does in weather apps)
FOG_LEVELS_CONDITION: Final = (FOG_LEVEL_DENSE, FOG_LEVEL_FOG, FOG_LEVEL_LIGHT)
# Sun weaker than this fraction of clear sky cannot burn the fog off
FOG_SUN_TRANSPARENCY_MAX: Final = 0.5

# Snow risk levels
SNOW_RISK_NONE: Final = "none"
SNOW_RISK_LOW: Final = "low"
SNOW_RISK_MEDIUM: Final = "medium"
SNOW_RISK_HIGH: Final = "high"

# Frost/Ice risk levels
FROST_RISK_NONE: Final = "none"
FROST_RISK_LOW: Final = "low"
FROST_RISK_MEDIUM: Final = "medium"
FROST_RISK_HIGH: Final = "high"
FROST_RISK_CRITICAL: Final = "critical"

# Convective risk levels
CONVECTIVE_RISK_NONE: Final = "none"
CONVECTIVE_RISK_LOW: Final = "low"    # Thunderstorm possible
CONVECTIVE_RISK_HIGH: Final = "high"  # Thunderstorm likely

# Trend states
TREND_IMPROVING: Final = "improving"
TREND_DETERIORATING: Final = "deteriorating"
TREND_STABLE: Final = "stable"
TREND_RISING: Final = "rising"
TREND_FALLING: Final = "falling"
TREND_STEADY: Final = "steady"

# Confidence levels
CONFIDENCE_LOW: Final = "low"
CONFIDENCE_MEDIUM: Final = "medium"
CONFIDENCE_HIGH: Final = "high"


# Solar sky cover: clear-sky index at or above this counts as a clear sky
# (turbidity and sensor calibration uncertainty, see cloud_cover_from_clear_sky_index)
# Windy condition: mean wind Beaufort 6+ (strong breeze), or gusts Beaufort 8+
# (~62 km/h, the usual threshold of a wind warning). Gusts of ~40 km/h occur
# on most breezy days and alone do not make the weather "windy".
WINDY_MEAN_SPEED_MIN: Final = 10.8  # m/s
WINDY_GUST_SPEED_MIN: Final = 17.2  # m/s

# 0.75 like Cumulus MX's sunshine threshold (75 % of the theoretical maximum):
# haze (Linke turbidity up to ~5 at 18° sun) or a model/sensor error up to
# ~25 % must not turn a clear sky partly cloudy - Kasten & Czeplak is steep
# near k = 1 (k 0.85 → 0 %, k 0.80 → 47 % when clear was 0.85).
CLEAR_SKY_INDEX_CLEAR: Final = 0.75
# Steady sky: lowest/highest k in the window at least this (5th/95th
# percentile). A clear sky follows the clear-sky curve smoothly; sun between
# clouds jumps (shape test of Reno & Hansen 2016, simplified).
CLEAR_SKY_INDEX_STEADY: Final = 0.85
# Time window for the mean clear-sky index (Duchon & O'Malley 1999: 21 min)
CLEAR_SKY_INDEX_WINDOW_MIN: Final = 20
