"""Constants for the Local Weather Forecast integration."""
from typing import Final

DOMAIN: Final = "local_weather_forecast"
# Keep in sync with manifest.json "version" (used for device sw_version)
VERSION: Final = "3.1.29"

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
PRESSURE_EXTREME_HIGH_THRESHOLD: Final = 1050.0  # hPa - Extreme anticyclone
PRESSURE_BOMB_CYCLONE_CHANGE: Final = 24.0  # hPa/3h - Rapid pressure drop (bomb cyclone)

# Hail detection thresholds (Brooks et al. 2003, Allen & Karoly 2014, ESSL, Bradbury et al. 1994)
HAIL_PRESSURE_MAX: Final = 1015.0  # hPa - Thunderstorm with hail (ESSL: significant hail <1000, general hail up to 1015 hPa)
HAIL_TEMP_MIN: Final = 18.0  # °C - Min CAPE proxy (Brooks et al. 2003, Allen & Karoly 2014)
HAIL_TEMP_MAX: Final = 35.0  # °C - Max before freezing level too high (NOAA "Florida effect")
HAIL_HUMIDITY_MIN: Final = 65.0  # % - Surface moisture for thunderstorm (SPC: Td>13°C equivalent)
HAIL_GUST_RATIO_MIN: Final = 2.0  # ratio - Severe convective outflow (Bradbury et al. 1994)
HAIL_GUST_MIN: Final = 15.0  # m/s - Min gust speed to prevent false ratio at light wind (WMO severe)

# Lightning-rainy detection threshold (Groenemeijer & van Delden 2007)
LIGHTNING_PRESSURE_MAX: Final = 980.0  # hPa - Deep cyclone, embedded thunderstorms

# Fog detection thresholds (WMO compliant)
FOG_DEWPOINT_CRITICAL: Final = 0.5  # °C - Dense fog (vis <400m)
FOG_DEWPOINT_LIKELY: Final = 1.0  # °C - Fog (vis 400-1000m)
FOG_DEWPOINT_POSSIBLE: Final = 1.5  # °C - Dense mist (night or weak sun)
FOG_DEWPOINT_MIST: Final = 4.0  # °C - Mist (vis 1-5km)
FOG_HUMIDITY_CRITICAL: Final = 95.0  # % - Dense fog threshold
FOG_HUMIDITY_HIGH: Final = 90.0  # % - Fog threshold
FOG_HUMIDITY_MEDIUM: Final = 90.0  # % - Fog/mist threshold
FOG_HUMIDITY_MIST: Final = 85.0  # % - Mist threshold
FOG_WIND_CALM: Final = 1.0  # m/s - Very calm (fog forms easily)
FOG_WIND_LIGHT: Final = 3.0  # m/s - Light wind (fog dissipates)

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

# Weather conditions mapping (Zambretti -> Home Assistant standard conditions)
# https://developers.home-assistant.io/docs/core/entity/weather/#recommended-values-for-state-and-condition
ZAMBRETTI_TO_CONDITION: Final = {
    # Zambretti codes A-Z mapped to HA weather conditions
    # clear-night, cloudy, exceptional, fog, hail, lightning, lightning-rainy,
    # partlycloudy, pouring, rainy, snowy, snowy-rainy, sunny, windy
    "A": "sunny",             # Settled fine (code 0) - stable, clear skies
    "B": "partlycloudy",      # Fine weather (code 1) - mostly clear with some clouds
    "C": "partlycloudy",      # Becoming fine (code 2) - improving conditions
    "D": "partlycloudy",      # Fine, becoming less settled (code 3)
    "E": "partlycloudy",      # Fine, possible showers (code 4)
    "F": "cloudy",            # Fairly fine, improving (code 5)
    "G": "cloudy",            # Fairly fine, possible showers early (code 6)
    "H": "rainy",             # Fairly fine, showery later (code 7)
    "I": "rainy",             # Showery early, improving (code 8)
    "J": "rainy",             # Changeable, mending (code 9)
    "K": "rainy",             # Fairly fine, showers likely (code 10)
    "L": "rainy",             # Rather unsettled clearing later (code 11)
    "M": "rainy",             # Unsettled, probably improving (code 12)
    "N": "rainy",             # Showery, bright intervals (code 13)
    "O": "rainy",             # Showery, becoming more unsettled (code 14)
    "P": "rainy",             # Changeable, some rain (code 15)
    "Q": "rainy",             # Unsettled, short fine intervals (code 16)
    "R": "rainy",             # Unsettled, rain later (code 17)
    "S": "rainy",             # Unsettled, some rain (code 18)
    "T": "pouring",           # Mostly very unsettled (code 19)
    "U": "pouring",           # Occasional rain, worsening (code 20)
    "V": "pouring",           # Rain at times, very unsettled (code 21)
    "W": "pouring",           # Rain at frequent intervals (code 22)
    "X": "pouring",           # Very unsettled, rain (code 23)
    "Y": "pouring",           # Stormy, may improve (code 24)
    "Z": "lightning-rainy",   # Stormy, much rain (code 25)
}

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

