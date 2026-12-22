"""Extended calculations for Local Weather Forecast integration."""
from __future__ import annotations

import logging
import math
from typing import Optional

from .const import (
    CLEAR_SKY_INDEX_CLEAR,
    CLEAR_SKY_INDEX_STEADY,
    COMFORT_VERY_COLD,
    COMFORT_COLD,
    COMFORT_COOL,
    COMFORT_COMFORTABLE,
    COMFORT_WARM,
    COMFORT_HOT,
    COMFORT_VERY_HOT,
    FOG_RISK_NONE,
    FOG_RISK_LOW,
    FOG_RISK_MEDIUM,
    FOG_RISK_HIGH,
    FOG_DEWPOINT_CRITICAL,
    FOG_DEWPOINT_FOG,
    FOG_DEWPOINT_LIKELY,
    FOG_DEWPOINT_MIST,
    FOG_DEWPOINT_POSSIBLE,
    FOG_HOLD_HUMIDITY,
    FOG_HOLD_SPREAD,
    FOG_HOLD_WIND,
    FOG_HUMIDITY_CRITICAL,
    FOG_HUMIDITY_FOG,
    FOG_HUMIDITY_MEDIUM,
    FOG_HUMIDITY_MIST,
    FOG_LEVEL_DENSE,
    FOG_LEVEL_FOG,
    FOG_LEVEL_LIGHT,
    FOG_LEVELS_CONDITION,
    PRECIP_RAIN_WETBULB_MIN,
    PRECIP_SNOW_WETBULB_MAX,
    FOG_LEVEL_MIST,
    FOG_WIND_CALM,
    FOG_WIND_LIGHT,
    GRAVITY_CONSTANT,
    KELVIN_OFFSET,
    LAPSE_RATE,
)

_LOGGER = logging.getLogger(__name__)


def calculate_dewpoint(temperature: float, humidity: float) -> Optional[float]:
    """
    Calculate dew point temperature using the Magnus formula with the WMO
    constants over water (WMO-No. 8, Annex 4.B: 17.62, 243.12 °C).

    Args:
        temperature: Temperature in °C
        humidity: Relative humidity in %

    Returns:
        Dew point temperature in °C, or None if calculation fails
    """
    if humidity <= 0 or humidity > 100:
        _LOGGER.debug(f"Dewpoint: Invalid humidity={humidity}% (must be 0-100)")
        return None

    try:
        # Magnus formula constants
        a = 17.62
        b = 243.12

        # Calculate alpha
        alpha = ((a * temperature) / (b + temperature)) + math.log(humidity / 100.0)

        # Calculate dew point
        dewpoint = (b * alpha) / (a - alpha)


        return round(dewpoint, 1)
    except (ValueError, ZeroDivisionError) as e:
        _LOGGER.debug(f"Dewpoint: Calculation failed - {e}")
        return None


def calculate_wet_bulb_temperature(
    temperature: float,
    humidity: float,
    pressure: Optional[float] = 1013.25
) -> Optional[float]:
    """
    Calculate wet-bulb temperature using simplified Stull formula (WMO-compliant).
    
    WMO COMPLIANCE (Task 2.1):
    Wet-bulb temperature is critical for determining precipitation type.
    More accurate than simple temperature thresholds for rain/snow boundary.
    
    SCIENTIFIC BASIS:
    - WMO-No. 8, Volume I (2018): "Guide to Instruments and Methods of Observation"
    - Stull, R. (2011): "Wet-Bulb Temperature from Relative Humidity and Air Temperature"
    - Accuracy: ±0.3°C for typical meteorological conditions
    
    Precipitation type thresholds: see get_precipitation_type_from_wet_bulb.

    Args:
        temperature: Air temperature in °C
        humidity: Relative humidity in %
        pressure: Atmospheric pressure in hPa (default: 1013.25 - sea level standard)
    
    Returns:
        Wet-bulb temperature in °C, or None if calculation fails
    """
    if humidity <= 0 or humidity > 100:
        _LOGGER.debug(f"WetBulb: Invalid humidity={humidity}% (must be 0-100)")
        return None
    
    if pressure is None:
        pressure = 1013.25  # Sea level standard
    
    try:
        # Stull (2011) simplified formula for meteorological accuracy
        # Valid for: -20°C < T < 50°C, 5% < RH < 99%
        tw = temperature * math.atan(0.151977 * math.sqrt(humidity + 8.313659)) + \
             math.atan(temperature + humidity) - \
             math.atan(humidity - 1.676331) + \
             0.00391838 * (humidity ** 1.5) * math.atan(0.023101 * humidity) - \
             4.686035
        
        _LOGGER.debug(
            f"WetBulb: T={temperature:.1f}°C, RH={humidity:.1f}%, P={pressure:.1f}hPa → "
            f"Tw={tw:.1f}°C (spread={temperature-tw:.1f}°C)"
        )
        
        return round(tw, 1)
    except (ValueError, ZeroDivisionError) as e:
        _LOGGER.debug(f"WetBulb: Calculation failed - {e}")
        return None


def get_precipitation_type_from_wet_bulb(wet_bulb_temp: float) -> str:
    """
    Precipitation type at the surface from the wet-bulb temperature.

    Falling snow is cooled by evaporation in dry air and melts in humid air, so
    the surface rain/snow boundary follows Tw, not the air temperature. Snow
    makes up half of the precipitation at Tw ~1 °C (Ding et al. 2014,
    J. Hydrol. 513; Sims & Liu 2015, J. Hydrometeor. 16).

    - Tw <= 0.5 °C: snow
    - 0.5 < Tw < 1.5 °C: mixed (sleet)
    - Tw >= 1.5 °C: rain

    Returns:
        str: 'snow', 'mixed', or 'rain'
    """
    if wet_bulb_temp <= PRECIP_SNOW_WETBULB_MAX:
        return 'snow'
    if wet_bulb_temp >= PRECIP_RAIN_WETBULB_MIN:
        return 'rain'
    return 'mixed'


def classify_precipitation_type(
    temperature: Optional[float],
    humidity: Optional[float],
) -> Optional[str]:
    """
    Precipitation type ('snow', 'mixed', 'rain') from air temperature and humidity.

    The single rule for the current condition, the pressure fallback and the
    forecasts. Without a valid humidity the air is taken as saturated
    (Tw = T), as it is in most precipitation; Tw never exceeds T.

    Returns:
        'snow', 'mixed', 'rain', or None without a temperature
    """
    if temperature is None:
        return None

    wet_bulb = None
    if humidity is not None and 0 < humidity <= 100:
        wet_bulb = calculate_wet_bulb_temperature(temperature, humidity)
    if wet_bulb is None:
        wet_bulb = temperature
    wet_bulb = min(wet_bulb, temperature)

    precip_type = get_precipitation_type_from_wet_bulb(wet_bulb)
    _LOGGER.debug(
        f"PrecipType: T={temperature:.1f}°C, RH={humidity if humidity is not None else 'n/a'}%, "
        f"Tw={wet_bulb:.1f}°C → {precip_type}"
    )
    return precip_type


def calculate_future_humidity(
    current_temperature: float,
    current_humidity: float,
    future_temperature: float,
    pressure_change: float = 0.0
) -> Optional[float]:
    """
    Calculate future relative humidity based on temperature change.
    
    PHYSICAL BASIS (Clausius-Clapeyron equation):
    - Absolute humidity (vapor content) stays relatively constant over short periods
    - Relative humidity changes with temperature due to saturation vapor pressure
    - RH = (actual vapor pressure / saturation vapor pressure) × 100%
    
    WHEN ABSOLUTE HUMIDITY CHANGES:
    - Precipitation/rain: adds moisture → increases absolute humidity
    - Evaporation: adds moisture → increases absolute humidity
    - Advection: new air mass → different moisture content
    - Condensation: removes moisture → decreases absolute humidity
    
    This function assumes NO MOISTURE ADDITION/REMOVAL (conservative estimate).
    For precipitation forecasts, additional adjustments should be applied.
    
    Args:
        current_temperature: Current air temperature in °C
        current_humidity: Current relative humidity in %
        future_temperature: Predicted future temperature in °C
        pressure_change: Pressure change in hPa (unused, kept for compatibility)
    
    Returns:
        Predicted relative humidity in %, or None if calculation fails
    """
    if current_humidity <= 0 or current_humidity > 100:
        _LOGGER.debug(f"FutureRH: Invalid current humidity={current_humidity}%")
        return None
    
    try:
        # Step 1: Calculate current saturation vapor pressure (Magnus formula)
        # es = 6.112 × exp((17.67 × T) / (T + 243.5))
        a = 17.67
        b = 243.5
        
        es_current = 6.112 * math.exp((a * current_temperature) / (b + current_temperature))
        
        # Step 2: Calculate actual vapor pressure (from current RH)
        # e = RH × es / 100
        e_actual = (current_humidity / 100.0) * es_current
        
        # Step 3: Calculate future saturation vapor pressure
        es_future = 6.112 * math.exp((a * future_temperature) / (b + future_temperature))
        
        # Step 4: Calculate future relative humidity (assuming constant absolute humidity)
        # RH_future = (e_actual / es_future) × 100
        future_humidity = (e_actual / es_future) * 100.0
        
        # Clamp to valid range [1, 100]
        future_humidity = max(1.0, min(100.0, future_humidity))
        
        # No pressure correction: at a fixed temperature and moisture content
        # the vapour pressure scales with pressure (a 10 hPa fall lowers RH by
        # ~1 % of its value). The correction used up to 3.1.30 had the opposite
        # sign; the effect is negligible either way.
        
        
        return round(future_humidity, 1)
        
    except (ValueError, ZeroDivisionError) as e:
        _LOGGER.debug(f"FutureRH: Calculation failed - {e}")
        return None


def degrees_to_cardinal(degrees: float) -> str:
    """
    Convert wind direction in degrees to cardinal direction.
    
    UNIFIED WIND DIRECTION (Task 2.3):
    Standardized conversion for consistent wind direction reporting.
    Uses 16-point compass rose for precision.
    
    Args:
        degrees: Wind direction in degrees (0-360)
    
    Returns:
        str: Cardinal direction (N, NNE, NE, ENE, E, ESE, SE, SSE, S, SSW, SW, WSW, W, WNW, NW, NNW)
    """
    if degrees < 0 or degrees > 360:
        return 'N'  # Default to North for invalid values
    
    # 16-point compass rose (22.5° per direction)
    directions = [
        'N', 'NNE', 'NE', 'ENE',
        'E', 'ESE', 'SE', 'SSE',
        'S', 'SSW', 'SW', 'WSW',
        'W', 'WNW', 'NW', 'NNW'
    ]
    
    # Normalize to 0-360 and add offset for rounding
    normalized = (degrees + 11.25) % 360
    index = int(normalized / 22.5)
    
    return directions[index]


def calculate_theoretical_max_solar_radiation(
    solar_elevation_deg: float,
    elevation_m: float = 0,
    linke_turbidity: float = 3.0,
    solar_constant: float = 1361.0,
    day_of_year: int | None = None,
) -> float:
    """Clear-sky global horizontal irradiance (W/m²), Ineichen & Perez (2002).

    GHI = cg1 · I0 · sin(h) · exp(-cg2 · AM · (fh1 + fh2 · (TL - 1))) · exp(0.01 · AM^1.8)
    with cg1 = 5.09e-5·z + 0.868, cg2 = 3.92e-5·z + 0.0387,
    fh1 = exp(-z/8000), fh2 = exp(-z/1250) (z = station altitude in m),
    AM = relative air mass (Kasten & Young 1989), TL = Linke turbidity,
    I0 = solar constant corrected for the Earth-Sun distance.

    This is the clear-sky model used e.g. by pvlib. Up to 3.1.30 a simple
    exp(-0.09·AM·TL) beam formula was used, which left out diffuse light and
    under-estimated the clear sky by ~35 % at low (winter) sun, so a partly
    cloudy winter sky read as clear.

    Args:
        solar_elevation_deg: Sun elevation in degrees (0-90)
        elevation_m: Station altitude in m
        linke_turbidity: Linke turbidity (2 very clean, 3 typical rural/
            mid-latitude, 4-5 hazy/urban)
        solar_constant: Solar constant in W/m²
        day_of_year: Day of year for the Earth-Sun distance (None = today)

    Returns:
        Clear-sky GHI in W/m² (0 when the sun is below the horizon)
    """
    if solar_elevation_deg <= 0:
        return 0.0
    if day_of_year is None:
        from datetime import date
        day_of_year = date.today().timetuple().tm_yday
    i0 = solar_constant * (1 + 0.033 * math.cos(2 * math.pi * day_of_year / 365.0))

    sin_elev = math.sin(math.radians(solar_elevation_deg))
    air_mass = 1.0 / (sin_elev + 0.50572 * (solar_elevation_deg + 6.07995) ** -1.6364)

    z = max(0.0, float(elevation_m or 0))
    cg1 = 5.09e-5 * z + 0.868
    cg2 = 3.92e-5 * z + 0.0387
    fh1 = math.exp(-z / 8000.0)
    fh2 = math.exp(-z / 1250.0)

    ghi = (
        cg1 * i0 * sin_elev
        * math.exp(-cg2 * air_mass * (fh1 + fh2 * (linke_turbidity - 1)))
        * math.exp(0.01 * air_mass ** 1.8)
    )
    _LOGGER.debug(
        f"ClearSky: elevation={solar_elevation_deg:.1f}°, altitude={z:.0f} m, "
        f"AM={air_mass:.2f}, TL={linke_turbidity} → GHI={ghi:.0f} W/m²"
    )
    return max(0.0, ghi)


def cloud_cover_from_clear_sky_index(clear_sky_index: float) -> float:
    """Cloud cover (0-100 %) from the clear-sky index k = GHI / clear-sky GHI.

    Kasten & Czeplak (1980): k = 1 - 0.75 · (N/8)^3.4, inverted for N.
    k is first divided by CLEAR_SKY_INDEX_CLEAR: a clear sky measures below
    the model when the air is hazier than the assumed turbidity or the sensor
    (e.g. lux converted to W/m²) reads a little low, so k >= 0.75 is clear.
    Use a time-averaged k: an instantaneous value only says whether the sun
    disc is covered right now.

    Args:
        clear_sky_index: Measured / clear-sky radiation

    Returns:
        Cloud cover in % (0 clear ... 100 overcast)
    """
    k = max(0.0, clear_sky_index) / CLEAR_SKY_INDEX_CLEAR
    if k >= 1.0:
        return 0.0
    if k <= 0.25:
        return 100.0
    return 100.0 * ((1.0 - k) / 0.75) ** (1 / 3.4)


def sky_cover_from_clear_sky_indices(indices: list[float]) -> float:
    """Cloud cover (0-100 %) from the clear-sky indices of the last ~20 minutes.

    Level and steadiness together (Cumulus MX sunshine threshold, simplified
    clear-sky shape test of Reno & Hansen 2016):
    - high (mean >= CLEAR_SKY_INDEX_CLEAR) and steady → clear, 0 %
    - the sun shone fully at times (95th percentile >= CLEAR_SKY_INDEX_CLEAR)
      but k varies → sun between clouds: partly cloudy (3-6 oktas)
    - otherwise Kasten & Czeplak from the mean (an overcast varies in
      thickness too, but the sun never shines through it)
    With fewer than 3 readings steadiness is unknown and only the level counts.
    """
    ks = sorted(min(max(0.0, k), 1.2) for k in indices)
    mean = sum(ks) / len(ks)
    cover = cloud_cover_from_clear_sky_index(mean)
    if len(ks) < 3:
        return cover
    low, high = ks[len(ks) // 20], ks[-1 - len(ks) // 20]
    steady = high > 0 and low / high >= CLEAR_SKY_INDEX_STEADY
    if high >= CLEAR_SKY_INDEX_CLEAR and not steady:
        return min(max(cover, 37.5), 75.0)
    return cover


def cloud_cover_to_condition(cloud_cover: float) -> str:
    """HA sky condition from cloud cover, by oktas.

    HA has three sky states for five WMO sky cover classes, and its "cloudy"
    icon is a fully grey sky, so it is kept for a nearly closed sky:
    0-2 oktas (clear, few) → "sunny", 3-6 oktas (scattered, broken) →
    "partlycloudy", 7-8 oktas (nearly closed, overcast) → "cloudy".
    """
    oktas = cloud_cover / 12.5
    if oktas < 2.5:
        return "sunny"
    if oktas < 6.5:
        return "partlycloudy"
    return "cloudy"


def calculate_heat_index(temperature: float, humidity: float) -> Optional[float]:
    """
    Calculate heat index (apparent temperature when hot).
    Based on US National Weather Service formula.

    Args:
        temperature: Temperature in °C
        humidity: Relative humidity in %

    Returns:
        Heat index in °C, or None if not applicable
    """
    # Heat index only applicable when temperature > 27°C
    if temperature <= 27 or humidity <= 0 or humidity > 100:
        _LOGGER.debug(f"HeatIndex: Not applicable - T={temperature:.1f}°C (need >27°C), RH={humidity:.1f}%")
        return None

    try:
        # Convert to Fahrenheit for calculation
        t_f = (temperature * 9/5) + 32
        rh = humidity

        # Simplified heat index formula
        hi_f = (
            -42.379 +
            2.04901523 * t_f +
            10.14333127 * rh -
            0.22475541 * t_f * rh -
            0.00683783 * t_f * t_f -
            0.05481717 * rh * rh +
            0.00122874 * t_f * t_f * rh +
            0.00085282 * t_f * rh * rh -
            0.00000199 * t_f * t_f * rh * rh
        )

        # Convert back to Celsius
        hi_c = (hi_f - 32) * 5/9

        _LOGGER.debug(f"HeatIndex: T={temperature:.1f}°C, RH={humidity:.1f}% → HI={hi_c:.1f}°C")

        return round(hi_c, 1)
    except (ValueError, ZeroDivisionError) as e:
        _LOGGER.debug(f"HeatIndex: Calculation failed - {e}")
        return None


def calculate_wind_chill(temperature: float, wind_speed: float) -> Optional[float]:
    """
    Calculate wind chill (apparent temperature when cold and windy).
    Based on US National Weather Service formula.

    Args:
        temperature: Temperature in °C
        wind_speed: Wind speed in m/s

    Returns:
        Wind chill in °C, or None if not applicable
    """
    # Wind chill only applicable when temperature < 10°C and wind > 1.3 m/s
    if temperature >= 10 or wind_speed <= 1.3:
        _LOGGER.debug(f"WindChill: Not applicable - T={temperature:.1f}°C (need <10°C), Wind={wind_speed:.1f} m/s (need >1.3)")
        return None

    try:
        # Convert wind speed to km/h for calculation
        wind_kmh = wind_speed * 3.6

        # Wind chill formula (metric)
        wc = 13.12 + 0.6215 * temperature - 11.37 * (wind_kmh ** 0.16) + 0.3965 * temperature * (wind_kmh ** 0.16)

        _LOGGER.debug(f"WindChill: T={temperature:.1f}°C, Wind={wind_speed:.1f} m/s → WC={wc:.1f}°C")

        return round(wc, 1)
    except (ValueError, ZeroDivisionError) as e:
        _LOGGER.debug(f"WindChill: Calculation failed - {e}")
        return None


def calculate_apparent_temperature(
    temperature: float,
    humidity: Optional[float] = None,
    wind_speed: Optional[float] = None,
    solar_radiation: Optional[float] = None
) -> float:
    """
    Calculate apparent temperature (feels like) - Steadman / Australian BoM.

    Australian Bureau of Meteorology Apparent Temperature (Steadman 1994),
    the same definition used by e.g. Open-Meteo "apparent_temperature":

        AT = Ta + 0.33·e − 0.70·ws − 4.00                     (shade)
        AT = Ta + 0.348·e − 0.70·ws + 0.70·Q/(ws+10) − 4.25   (with sun)

    e  = water vapour pressure (hPa) from temperature and humidity
    ws = wind speed at 10 m (m/s)
    Q  = net radiation absorbed by the body (W/m²), approximated here as
         10 % of the measured global solar radiation.

    Up to 3.1.27 the docstring claimed this formula but the code used ad-hoc
    coefficients (wind −0.15·ws instead of −0.70·ws), so wind had about a
    fifth of its real effect.

    Without a humidity sensor the vapour-pressure and constant terms are
    left out (they roughly cancel at typical humidity) and only the wind and
    sun terms are applied.

    Args:
        temperature: Temperature in °C
        humidity: Relative humidity in % (optional)
        wind_speed: Wind speed in km/h (optional)
        solar_radiation: Global solar radiation in W/m² (optional)

    Returns:
        Apparent temperature in °C
    """
    try:
        ws = (wind_speed / 3.6) if wind_speed is not None and wind_speed > 0 else 0.0
        q = 0.1 * solar_radiation if solar_radiation is not None and solar_radiation > 0 else 0.0

        if humidity is not None and 0 <= humidity <= 100:
            e = (humidity / 100.0) * 6.105 * math.exp((17.27 * temperature) / (237.7 + temperature))
            if q > 0:
                at = temperature + 0.348 * e - 0.70 * ws + 0.70 * q / (ws + 10.0) - 4.25
            else:
                at = temperature + 0.33 * e - 0.70 * ws - 4.00
        else:
            at = temperature - 0.70 * ws + (0.70 * q / (ws + 10.0) if q > 0 else 0.0)

        result = round(at, 1)
        return result
    except (ValueError, ZeroDivisionError, OverflowError) as e:
        _LOGGER.debug("ApparentTemp: Calculation failed - %s, returning temperature", e)
        return temperature


def get_comfort_level(apparent_temperature: float) -> str:
    """
    Get comfort level based on apparent temperature.

    Args:
        apparent_temperature: Apparent temperature in °C

    Returns:
        Comfort level string
    """
    if apparent_temperature < -10:
        return COMFORT_VERY_COLD
    elif apparent_temperature < 5:
        return COMFORT_COLD
    elif apparent_temperature < 15:
        return COMFORT_COOL
    elif apparent_temperature < 25:
        return COMFORT_COMFORTABLE
    elif apparent_temperature < 30:
        return COMFORT_WARM
    elif apparent_temperature < 35:
        return COMFORT_HOT
    else:
        return COMFORT_VERY_HOT


def get_fog_risk(
    temperature: float,
    dewpoint: float,
    humidity: Optional[float] = None
) -> str:
    """
    Calculate fog risk based on temperature-dewpoint spread and humidity.
    
    WMO (World Meteorological Organization) compliant fog detection:
    - FOG: Visibility < 1000m, requires RH > 90%, dewpoint spread < 1.5°C
    - MIST: Visibility 1-5km, RH 85-95%, dewpoint spread 1.5-4°C
    
    Without humidity sensor, uses conservative spread-only estimates.

    Args:
        temperature: Temperature in °C
        dewpoint: Dew point in °C
        humidity: Optional relative humidity in % (improves accuracy)

    Returns:
        Fog risk level: none, low, medium, high
    """
    spread = abs(temperature - dewpoint)

    # No fog if spread > 4°C (only light mist possible)
    if spread > 4:
        return FOG_RISK_NONE

    # If humidity not available, use conservative spread-only estimates
    # (Less accurate but better than nothing)
    if humidity is None:
        _LOGGER.debug(
            f"FogRisk: No humidity sensor - using spread-only estimate "
            f"(spread={spread:.1f}°C)"
        )
        if spread >= 2.5:
            return FOG_RISK_LOW  # Mist possible
        elif spread >= 1.5:
            return FOG_RISK_MEDIUM  # Light fog possible
        else:
            return FOG_RISK_HIGH  # Fog likely

    # WMO compliant fog risk with humidity (accurate)
    # Based on WMO-No. 8 (Guide to Instruments and Methods of Observation)
    
    if spread < 0.5 and humidity > 95:
        # WMO Code 12: Dense fog (visibility < 400m)
        _LOGGER.debug(
            f"FogRisk: HIGH - Dense fog conditions "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%, WMO code 12)"
        )
        return FOG_RISK_HIGH
    elif spread < 1.0 and humidity > 90:
        # WMO Code 11: Fog (visibility 400-1000m)
        _LOGGER.debug(
            f"FogRisk: HIGH - Fog likely "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%, WMO code 11)"
        )
        return FOG_RISK_HIGH
    elif spread < 1.5 and humidity > 90:
        # WMO Code 10: Light fog (visibility 500-1000m)
        _LOGGER.debug(
            f"FogRisk: MEDIUM - Light fog possible "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%, WMO code 10)"
        )
        return FOG_RISK_MEDIUM
    elif spread < 2.5 and humidity > 85:
        # WMO Code 30: Mist (visibility 1-5km)
        _LOGGER.debug(
            f"FogRisk: MEDIUM - Mist conditions "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%, WMO code 30)"
        )
        return FOG_RISK_MEDIUM
    elif spread < 4.0 and humidity > 75:
        # Light mist, reduced visibility
        _LOGGER.debug(
            f"FogRisk: LOW - Light mist possible "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%)"
        )
        return FOG_RISK_LOW
    else:
        # Dry air or spread too large
        _LOGGER.debug(
            f"FogRisk: NONE - Conditions not met "
            f"(spread={spread:.1f}°C, RH={humidity:.1f}%)"
        )
        return FOG_RISK_NONE


def classify_fog(
    spread: float,
    humidity: float,
    wind_speed: float,
    favourable: bool,
) -> Optional[str]:
    """Observed fog level from dew point spread, humidity and wind (WMO).

    The one rule for the weather condition, ``fog_detected`` and visibility.
    WMO: fog is visibility < 1 km, mist (BR) 1-5 km.

    Args:
        spread: Temperature minus dew point in °C
        humidity: Relative humidity in %
        wind_speed: Wind speed in m/s
        favourable: Night, or the sun too weak to burn mist off

    Returns:
        FOG_LEVEL_DENSE / FOG_LEVEL_FOG (fog), FOG_LEVEL_LIGHT (dense mist,
        shown as the fog condition), FOG_LEVEL_MIST (mist), or None
    """
    if spread < FOG_DEWPOINT_CRITICAL and humidity > FOG_HUMIDITY_CRITICAL:
        return FOG_LEVEL_DENSE
    if spread < FOG_DEWPOINT_FOG and humidity > FOG_HUMIDITY_FOG and wind_speed < FOG_WIND_LIGHT:
        return FOG_LEVEL_FOG
    if (
        favourable
        and spread < FOG_DEWPOINT_POSSIBLE
        and humidity > FOG_HUMIDITY_MEDIUM
        and wind_speed < FOG_WIND_CALM
    ):
        return FOG_LEVEL_LIGHT
    if spread < FOG_DEWPOINT_MIST and humidity > FOG_HUMIDITY_MIST:
        return FOG_LEVEL_MIST
    return None


def classify_fog_held(
    spread: float,
    humidity: float,
    wind_speed: float,
    favourable: bool,
    previous: Optional[str],
) -> Optional[str]:
    """classify_fog with hysteresis for the fog condition.

    Once a level shown as fog (FOG_LEVELS_CONDITION) was observed, it ends only
    when the air is clearly drier: the rule is re-checked with the spread
    FOG_HOLD_SPREAD lower, humidity FOG_HOLD_HUMIDITY higher and wind
    FOG_HOLD_WIND lower. Without it the condition flips fog <-> cloudy every
    few minutes when a reading wavers around a threshold.
    """
    level = classify_fog(spread, humidity, wind_speed, favourable)
    if level in FOG_LEVELS_CONDITION or previous not in FOG_LEVELS_CONDITION:
        return level
    held = classify_fog(
        spread - FOG_HOLD_SPREAD,
        humidity + FOG_HOLD_HUMIDITY,
        max(wind_speed - FOG_HOLD_WIND, 0.0),
        favourable,
    )
    return held if held in FOG_LEVELS_CONDITION else level


_FOG_VISIBILITY_CAP_KM = {
    FOG_LEVEL_DENSE: 0.2,
    FOG_LEVEL_FOG: 0.5,
}


def apply_fog_visibility(
    visibility_km: Optional[float],
    fog_level: Optional[str],
    spread: Optional[float] = None,
) -> Optional[float]:
    """Bring a humidity-based visibility in line with the observed fog level.

    Fog caps visibility below 1 km. Mist (WMO 1-5 km) is interpolated from the
    dew point spread: 1 km at 1.0 °C up to 5 km at 4.0 °C. Without fog or mist
    visibility is 1 km or more.
    """
    if visibility_km is None:
        return None
    cap = _FOG_VISIBILITY_CAP_KM.get(fog_level)
    if cap is not None:
        return min(visibility_km, cap)
    if fog_level in (FOG_LEVEL_LIGHT, FOG_LEVEL_MIST):
        if spread is None:
            return min(max(visibility_km, 1.0), 5.0)
        return min(max(1.0 + (spread - FOG_DEWPOINT_LIKELY) * 4.0 / 3.0, 1.0), 5.0)
    return max(visibility_km, 1.0)


def fog_adjustment_key(
    temperature: float,
    dewpoint: float,
    humidity: Optional[float],
) -> Optional[str]:
    """Forecast adjustment key matching get_fog_risk (e.g. "medium_fog_risk")."""
    risk = get_fog_risk(temperature, dewpoint, humidity)
    if risk == FOG_RISK_NONE:
        return None
    return f"{risk}_fog_risk"


def calculate_rain_probability_enhanced(
    zambretti_prob: int,
    negretti_prob: int,
    humidity: Optional[float] = None,
    dewpoint_spread: Optional[float] = None,
    temperature: Optional[float] = None,
) -> tuple[int, str]:
    """
    Calculate enhanced rain probability combining multiple factors.

    Enhanced logic (v3.1.0):
    - If base probability is LOW (0-10%), modifiers add small amounts (max +10%)
    - If base probability is MEDIUM (11-50%), modifiers scale normally
    - If base probability is HIGH (51-100%), modifiers boost significantly

    This prevents false positives when Zambretti says "Settled Fine" (0%)
    but humidity is high (which could just be morning dew/fog).

    Args:
        zambretti_prob: Zambretti rain probability (0-100)
        negretti_prob: Negretti-Zambra rain probability (0-100)
        humidity: Relative humidity in % (optional)
        dewpoint_spread: Temperature - Dewpoint in °C (optional)
        temperature: Current temperature in °C (optional, for snow/cold adjustments)


    Returns:
        Tuple of (probability %, confidence level)
    """
    # ✅ FIXED v3.1.12: Base probability from WEIGHTED models
    # Weighted probabilities already account for model weights (0.0-1.0)
    # Example 1 (Zambretti only): Z=40×1.0=40, N=60×0.0=0 → base=40+0=40 ✅
    # Example 2 (Negretti only): Z=40×0.0=0, N=60×1.0=60 → base=0+60=60 ✅
    # Example 3 (Enhanced 0.5/0.5): Z=40×0.5=20, N=60×0.5=30 → base=20+30=50 ✅
    # OLD BUG: Divided by 2, causing half the expected probability!
    base_prob = zambretti_prob + negretti_prob
    _LOGGER.debug(
        f"RainCalc: Input - Zambretti={zambretti_prob}%, Negretti={negretti_prob}% (already weighted), "
        f"humidity={humidity}, dewpoint_spread={dewpoint_spread}"
    )
    _LOGGER.debug(f"RainCalc: Base probability = {base_prob}%")

    # Determine scaling factor based on base probability
    # Special case: If dewpoint spread is critical (<1.0°C), use higher scale
    # because high saturation = likely precipitation, not just fog
    if base_prob <= 10:
        # Check if it's critical saturation (near 100% RH)
        if dewpoint_spread is not None and dewpoint_spread < 1.0:
            scale = 0.8  # High saturation = likely precipitation
            _LOGGER.debug(
                f"RainCalc: Using scale=0.8 (critical saturation despite low base, spread={dewpoint_spread:.1f}°C)"
            )
        else:
            # Low base probability - use minimal adjustments (fog/dew != rain)
            scale = 0.3
            _LOGGER.debug("RainCalc: Using scale=0.3 (low base probability, normal adjustments)")
    elif base_prob <= 30:
        # Medium-low - moderate adjustments
        scale = 0.6
    elif base_prob <= 50:
        # Medium - normal adjustments
        scale = 1.0
    else:
        # High - strong adjustments
        scale = 1.5

    _LOGGER.debug(f"RainCalc: Scale factor = {scale}")

    # Adjustment factors (before scaling)
    adjustments = []

    # Humidity factor
    # Adjust threshold based on temperature - cold air holds less moisture
    if humidity is not None:
        # Determine humidity threshold based on temperature
        if temperature is not None and temperature <= 0:
            high_humidity_threshold = 75  # Lower for freezing temps (80% at 0°C ≈ 90% at 10°C)
            medium_humidity_threshold = 65
        else:
            high_humidity_threshold = 85  # Normal for warmer temps
            medium_humidity_threshold = 70

        if humidity > high_humidity_threshold:
            adjustments.append(10)  # High humidity
            _LOGGER.debug(
                f"RainCalc: Adding +10 for high humidity ({humidity:.1f}%, "
                f"threshold={high_humidity_threshold}%, temp={temperature if temperature is not None else 'N/A'}°C)"
            )
        elif humidity > medium_humidity_threshold:
            adjustments.append(5)
            _LOGGER.debug(
                f"RainCalc: Adding +5 for humidity ({humidity:.1f}%, "
                f"threshold={medium_humidity_threshold}%, temp={temperature if temperature is not None else 'N/A'}°C)"
            )
        elif humidity < 40:
            adjustments.append(-15)  # Very dry
            _LOGGER.debug(f"RainCalc: Adding -15 for very dry ({humidity:.1f}%)")
        elif humidity < 60:
            adjustments.append(-5)
            _LOGGER.debug(f"RainCalc: Adding -5 for dry ({humidity:.1f}%)")


    # Dewpoint spread factor (saturation indicator)
    if dewpoint_spread is not None:
        if dewpoint_spread < 1.5:
            # Critical saturation - but scale down if base prob is low (fog != rain)
            adjustments.append(15)
            _LOGGER.debug(f"RainCalc: Adding +15 for critical saturation (spread={dewpoint_spread}°C)")
        elif dewpoint_spread < 3:
            adjustments.append(8)
            _LOGGER.debug(f"RainCalc: Adding +8 for high saturation (spread={dewpoint_spread}°C)")
        elif dewpoint_spread < 5:
            adjustments.append(3)
            _LOGGER.debug(f"RainCalc: Adding +3 for medium saturation (spread={dewpoint_spread}°C)")
        elif dewpoint_spread > 8:
            adjustments.append(-10)  # Very dry
            _LOGGER.debug(f"RainCalc: Adding -10 for very dry (spread={dewpoint_spread}°C)")

    # Apply scaling to adjustments
    scaled_adjustments = [adj * scale for adj in adjustments]
    total_adjustment = sum(scaled_adjustments)
    final_prob = base_prob + total_adjustment

    _LOGGER.debug(f"RainCalc: Raw adjustments = {adjustments}")
    _LOGGER.debug(f"RainCalc: Scaled adjustments = {scaled_adjustments}")
    _LOGGER.debug(f"RainCalc: Total adjustment = {total_adjustment}")
    _LOGGER.debug(f"RainCalc: Final probability (before clamp) = {final_prob}%")

    # Clamp to 0-100 range
    final_prob = max(0.0, min(100.0, final_prob))

    # Determine confidence based on data availability and consensus
    if len(adjustments) >= 3:
        confidence = "very_high"
    elif len(adjustments) >= 2:
        confidence = "high"
    elif len(adjustments) == 1:
        confidence = "medium"
    else:
        confidence = "low"

    _LOGGER.debug(
        f"RainCalc: RESULT - {int(final_prob)}% (confidence={confidence}, "
        f"base={base_prob}%, adjustment={total_adjustment:.1f}, scale={scale})"
    )

    return int(final_prob), confidence


def interpolate_forecast(
    current_value: float,
    forecast_value: float,
    hours_to_forecast: int,
    total_forecast_hours: int = 12
) -> float:
    """
    Linearly interpolate between current and forecast value.

    Args:
        current_value: Current sensor value
        forecast_value: Forecast value at total_forecast_hours
        hours_to_forecast: Hours into future for this interpolation
        total_forecast_hours: Total hours for the forecast (default 12)

    Returns:
        Interpolated value
    """
    if hours_to_forecast >= total_forecast_hours:
        return forecast_value

    # Linear interpolation
    ratio = hours_to_forecast / total_forecast_hours
    interpolated = current_value + (forecast_value - current_value) * ratio

    return round(interpolated, 1)


def calculate_visibility_from_humidity(humidity: float, temperature: float) -> Optional[float]:
    """Estimate visibility (km) from relative humidity.

    Gultepe et al. (2006), J. Appl. Meteor. Climatol. 45, 1469-1480:
    Vis = -5.19e-10 · RH^5.44 + 40 km, fitted to observations in fog and
    haze. RH 50 % → ~39 km, 80 % → ~28 km, 90 % → ~18 km, 95 % → ~10 km,
    98 % → ~5 km, 100 % → 0.6 km. Humidity alone does not make fog: fog
    and mist are decided from the dew point spread and applied on top
    (apply_fog_visibility), so without fog the result is never below 1 km.

    Up to 3.1.30 a step table gave 0.8 km (fog) from RH 90 % and 1.5 km
    from RH 85 %, so every humid night and every rain showed fog-level
    visibility.

    Args:
        humidity: Relative humidity in %
        temperature: Temperature in °C (not used)

    Returns:
        Estimated visibility in km, or None for invalid humidity
    """
    if humidity <= 0 or humidity > 100:
        return None
    return round(max(0.1, min(40.0, 40.0 - 5.19e-10 * humidity ** 5.44)), 1)


def calculate_uv_index_from_solar_radiation(
    solar_radiation: float,
    solar_elevation_deg: float,
    clear_sky_radiation: float,
    elevation_m: float = 0,
) -> Optional[float]:
    """Estimate the UV index from the sun height and the measured radiation.

    Clear sky: UVI = 12.5 · cos(SZA)^2.42 (Madronich 2007, total ozone
    ~300 DU), +10 % per 1000 m altitude (WHO Global Solar UV Index guide).
    Clouds: scaled by the clear-sky index k = measured / clear-sky radiation
    raised to 0.75, since clouds attenuate UV less than total radiation
    (Calbo et al. 2005), capped at 1.25 for cloud-edge enhancement.

    Up to 3.1.30 UVI was 0.04 · W/m², i.e. UV 8 at 200 W/m² and the
    maximum of 15 from 375 W/m² - about four times too high and blind to
    the sun height (ozone path).

    Args:
        solar_radiation: Measured global radiation in W/m²
        solar_elevation_deg: Sun elevation in degrees
        clear_sky_radiation: Clear-sky radiation for the same moment, W/m²
        elevation_m: Station altitude in m

    Returns:
        UV index (0-15), or None for invalid input
    """
    if solar_radiation is None or solar_radiation < 0:
        return None
    if solar_elevation_deg is None or solar_elevation_deg <= 0:
        return 0.0
    mu = math.sin(math.radians(min(90.0, solar_elevation_deg)))
    uvi_clear = 12.5 * mu ** 2.42 * (1 + 0.10 * max(0.0, elevation_m or 0) / 1000.0)
    if not clear_sky_radiation or clear_sky_radiation <= 0:
        return round(min(15.0, uvi_clear), 1)
    k = min(1.25, solar_radiation / clear_sky_radiation)
    return round(min(15.0, uvi_clear * k ** 0.75), 1)


def get_snow_risk(
    temperature: float,
    humidity: float,
    dewpoint: float,
    precipitation_prob: Optional[int] = None
) -> str:
    """
    Calculate snow risk based on temperature, humidity, dewpoint, and precipitation probability.

    Snow formation requires ALL of these conditions:
    - Cold temperature (≤ 4°C)
    - High humidity (> 60-75% depending on temperature)
    - Near saturation (dewpoint spread < 2-3°C)
    - **PRECIPITATION LIKELY** (> 40-60% depending on risk level)

    ⚠️ IMPORTANT: High humidity at freezing WITHOUT precipitation = FOG/FROST, not snow!

    Risk Levels:
    - HIGH: T≤0°C, RH>75%, spread<2°C, precipitation>60%
    - MEDIUM: T≤2°C, RH>65%, spread<3°C, precipitation>40%
    - LOW: T≤4°C, RH>60%, precipitation>50% OR marginal conditions
    - NONE: Temperature too warm or humidity too low or no precipitation

    Args:
        temperature: Temperature in °C
        humidity: Relative humidity in %
        dewpoint: Dew point in °C
        precipitation_prob: Optional precipitation probability (0-100%).
                           REQUIRED for HIGH/MEDIUM risk levels.

    Returns:
        Snow risk level: none, low, medium, high
    """
    from .const import (
        SNOW_RISK_NONE,
        SNOW_RISK_LOW,
        SNOW_RISK_MEDIUM,
        SNOW_RISK_HIGH,
    )

    # Snow is unlikely if temperature is above 4°C
    if temperature > 4:
        _LOGGER.debug(f"SnowRisk: none - T={temperature:.1f}°C (>4°C)")
        return SNOW_RISK_NONE

    dewpoint_spread = abs(temperature - dewpoint)

    # HIGH RISK: Very cold + high humidity + near saturation + precipitation likely
    # Temperature ≤ 0°C, humidity > 75%, spread < 2°C, precipitation > 60%
    # All conditions must be met for snow formation
    if temperature <= 0 and humidity > 75 and dewpoint_spread < 2:
        if precipitation_prob is not None and precipitation_prob > 60:
            _LOGGER.debug(
                f"SnowRisk: HIGH - T={temperature:.1f}°C (≤0°C), RH={humidity:.1f}% (>75%), "
                f"spread={dewpoint_spread:.1f}°C (<2°C), precip={precipitation_prob}% (>60%)"
            )
            return SNOW_RISK_HIGH
        else:
            # High humidity at freezing = FOG/FROST, not snow without precipitation
            _LOGGER.debug(
                f"SnowRisk: LOW - T={temperature:.1f}°C (≤0°C), RH={humidity:.1f}% (>75%), "
                f"spread={dewpoint_spread:.1f}°C (<2°C), but precip={precipitation_prob if precipitation_prob is not None else 'unknown'}% (≤60%) → fog/frost likely, not snow"
            )
            return SNOW_RISK_LOW

    # MEDIUM RISK: Cold, decent humidity, moderate precipitation
    # Temperature 0-2°C, humidity > 65%, spread < 3°C, precipitation > 40%
    if temperature <= 2 and humidity > 65 and dewpoint_spread < 3:
        if precipitation_prob is not None and precipitation_prob > 40:
            result = SNOW_RISK_MEDIUM
            _LOGGER.debug(f"SnowRisk: MEDIUM - T={temperature:.1f}°C (0-2°C), RH={humidity:.1f}%, spread={dewpoint_spread:.1f}°C, precip={precipitation_prob}% (>40%)")
        else:
            result = SNOW_RISK_LOW
            _LOGGER.debug(f"SnowRisk: LOW - T={temperature:.1f}°C (0-2°C), RH={humidity:.1f}%, spread={dewpoint_spread:.1f}°C, precip={precipitation_prob if precipitation_prob is not None else 'unknown'}% (≤40%)")
        return result

    # LOW RISK: Near freezing, moderate conditions
    # Temperature 2-4°C (not colder!), humidity > 60%, precipitation > 50%
    if 2 < temperature <= 4 and humidity > 60:
        if precipitation_prob is not None and precipitation_prob > 50:
            result = SNOW_RISK_LOW
            _LOGGER.debug(f"SnowRisk: LOW - T={temperature:.1f}°C (2-4°C), RH={humidity:.1f}%, precip={precipitation_prob}% (>50%)")
        else:
            result = SNOW_RISK_NONE
            _LOGGER.debug(f"SnowRisk: NONE - T={temperature:.1f}°C (2-4°C), RH={humidity:.1f}%, precip={precipitation_prob if precipitation_prob is not None else 'unknown'}% (≤50%)")
        return result

    _LOGGER.debug(f"SnowRisk: none - T={temperature:.1f}°C, RH={humidity:.1f}% (conditions not met)")
    return SNOW_RISK_NONE


def get_frost_risk(
    temperature: float,
    dewpoint: float,
    wind_speed: Optional[float] = None,
    humidity: Optional[float] = None
) -> str:
    """
    Calculate frost/ice (námraza) risk based on temperature and dewpoint.

    Frost/Ice conditions (meteorologically justified):
    - Temperature at or below 0°C
    - Dewpoint at or below 0°C (moisture will freeze)
    - Low wind speed favors frost formation
    - High humidity + freezing = ice formation

    Types of frost/ice warnings:
    - CRITICAL: Black ice risk (wet + freezing)
    - HIGH: Heavy frost/ice formation expected
    - MEDIUM: Light frost expected
    - LOW: Near-freezing, frost possible
    - NONE: No frost risk

    Args:
        temperature: Temperature in °C
        dewpoint: Dew point in °C
        wind_speed: Optional wind speed in m/s (low wind favors frost)
        humidity: Optional relative humidity in %

    Returns:
        Frost risk level: none, low, medium, high, critical
    """
    from .const import (
        FROST_RISK_NONE,
        FROST_RISK_LOW,
        FROST_RISK_MEDIUM,
        FROST_RISK_HIGH,
        FROST_RISK_CRITICAL,
    )

    # No frost risk if temperature is above 4°C
    if temperature > 4:
        _LOGGER.debug(f"FrostRisk: none - T={temperature:.1f}°C (>4°C)")
        return FROST_RISK_NONE

    dewpoint_spread = abs(temperature - dewpoint)

    # CRITICAL RISK: Black ice conditions
    # Temperature slightly below 0°C, very high humidity, near saturation
    # This creates conditions for ice formation on surfaces
    if -2 <= temperature <= 0 and humidity is not None and humidity > 90 and dewpoint_spread < 1:
        _LOGGER.debug(
            f"FrostRisk: CRITICAL - Black ice conditions - T={temperature:.1f}°C, "
            f"Dewpoint={dewpoint:.1f}°C, RH={humidity:.1f}%, spread={dewpoint_spread:.1f}°C"
        )
        return FROST_RISK_CRITICAL

    # HIGH RISK: Heavy frost/ice formation
    # Temperature well below 0°C, dewpoint also below 0°C
    if temperature < -2 and dewpoint < 0:
        # Low wind makes it worse (calm conditions = more frost)
        result = FROST_RISK_HIGH if (wind_speed is None or wind_speed < 2) else FROST_RISK_MEDIUM
        _LOGGER.debug(f"FrostRisk: {result} - T={temperature:.1f}°C (<-2°C), Dewpoint={dewpoint:.1f}°C, Wind={wind_speed if wind_speed else 'unknown'} m/s")
        return result

    # MEDIUM RISK: Frost formation likely
    # Temperature 0 to -2°C, dewpoint ALSO at or below 0°C (both must be freezing!)
    # WMO: Frost forms when both air temperature AND dewpoint are at/below 0°C
    if -2 < temperature <= 0 and dewpoint <= 0:
        result = FROST_RISK_MEDIUM if (wind_speed is not None and wind_speed < 3) else FROST_RISK_LOW
        _LOGGER.debug(
            f"FrostRisk: {result} - T={temperature:.1f}°C (-2 to 0°C), "
            f"Dewpoint={dewpoint:.1f}°C (≤0°C), Wind={wind_speed if wind_speed else 'unknown'} m/s "
            f"(WMO: both temp and dewpoint at/below freezing)"
        )
        return result

    # LOW RISK: Near-freezing conditions
    # Temperature 0-4°C, dewpoint below freezing possible
    if temperature <= 2 and dewpoint <= 0:
        _LOGGER.debug(f"FrostRisk: low - T={temperature:.1f}°C (0-2°C), Dewpoint={dewpoint:.1f}°C (≤0°C)")
        return FROST_RISK_LOW

    _LOGGER.debug(f"FrostRisk: none - T={temperature:.1f}°C, Dewpoint={dewpoint:.1f}°C (conditions not met)")
    return FROST_RISK_NONE


def get_convective_risk(
    temperature: float,
    humidity: float,
    pressure: float,
    hour: int,
    dewpoint: Optional[float] = None,
    pressure_change: Optional[float] = None,
) -> str:
    """
    Calculate convective thunderstorm risk from temperature, humidity, pressure and hour.

    Convective (local) storms are NOT detected by barometric models — they form from
    thermal instability and moisture, often with RISING pressure (mesohigh outflow).
    This function provides a complementary risk signal for the Enhanced sensor.

    Conditions required (all must be met):
    - Convective hours: 10–23 (solar heating needed)
    - Temperature >= 18°C (surface heating for CAPE)
    - Pressure 1005–1022 hPa (not anticyclone, not synoptic low)
    - Dewpoint >= 10°C (sufficient moisture)

    Risk levels:
    - HIGH: T>=22°C, Td>=14°C, RH>=65%, hour 12–21
    - LOW:  T>=20°C, Td>=12°C, RH>=55%
            (or T>=18°C, Td>=10°C, RH>=55% when pressure is falling ≥1 hPa/3h)
    - NONE: conditions not met

    The plain LOW thresholds were T>=18°C / Td>=10°C up to 3.1.27, which is
    met on most humid summer afternoons and produced a "storm possible"
    warning almost daily. Marginal moisture now needs a falling-pressure
    signal (approaching trough/front) before it counts as a risk.

    Args:
        temperature: Temperature in °C
        humidity: Relative humidity in %
        pressure: Sea-level pressure in hPa
        hour: Current hour (0–23)
        dewpoint: Dew point in °C (calculated from humidity if None)
        pressure_change: 3-hour pressure change in hPa (optional)

    Returns:
        Convective risk level: 'none', 'low', or 'high'
    """
    from .const import CONVECTIVE_RISK_NONE, CONVECTIVE_RISK_LOW, CONVECTIVE_RISK_HIGH

    # Calculate dewpoint if not provided: Magnus approximation
    if dewpoint is None:
        dewpoint = temperature - ((100.0 - humidity) / 5.0)

    # Guard: convective heating only during daytime hours
    if not (10 <= hour <= 23):
        _LOGGER.debug(f"ConvectiveRisk: none - hour={hour} (outside 10-23)")
        return CONVECTIVE_RISK_NONE

    # Guard: minimum temperature for convective available potential energy
    if temperature < 18.0:
        _LOGGER.debug(f"ConvectiveRisk: none - T={temperature:.1f}°C (<18°C)")
        return CONVECTIVE_RISK_NONE

    # Guard: anticyclone suppresses convection
    if pressure > 1022.0:
        _LOGGER.debug(f"ConvectiveRisk: none - P={pressure:.1f} hPa (anticyclone >1022)")
        return CONVECTIVE_RISK_NONE

    # Guard: synoptic low — different mechanism, not local convection
    if pressure < 1005.0:
        _LOGGER.debug(f"ConvectiveRisk: none - P={pressure:.1f} hPa (synoptic low <1005)")
        return CONVECTIVE_RISK_NONE

    # Guard: insufficient moisture
    if dewpoint < 10.0:
        _LOGGER.debug(f"ConvectiveRisk: none - Td={dewpoint:.1f}°C (<10°C, dry air)")
        return CONVECTIVE_RISK_NONE

    # HIGH risk: warm, moist, peak convective hours
    if temperature >= 22.0 and dewpoint >= 14.0 and humidity >= 65.0 and (12 <= hour <= 21):
        _LOGGER.debug(
            f"ConvectiveRisk: HIGH - T={temperature:.1f}°C, Td={dewpoint:.1f}°C, "
            f"RH={humidity:.1f}%, P={pressure:.1f} hPa, h={hour}"
        )
        return CONVECTIVE_RISK_HIGH

    # LOW risk: warm and moist enough for possible convection.
    # Marginal moisture (Td 10-12 °C, T 18-20 °C) only with falling pressure.
    falling = pressure_change is not None and pressure_change <= -1.0
    strong_moisture = temperature >= 20.0 and dewpoint >= 12.0
    if humidity >= 55.0 and (strong_moisture or falling):
        _LOGGER.debug(
            f"ConvectiveRisk: LOW - T={temperature:.1f}°C, Td={dewpoint:.1f}°C, "
            f"RH={humidity:.1f}%, P={pressure:.1f} hPa, h={hour}"
        )
        return CONVECTIVE_RISK_LOW

    _LOGGER.debug(
        f"ConvectiveRisk: none - conditions not met "
        f"(T={temperature:.1f}°C, Td={dewpoint:.1f}°C, RH={humidity:.1f}%, P={pressure:.1f} hPa)"
    )
    return CONVECTIVE_RISK_NONE


def get_uv_protection_level(uv_index: float) -> str:
    """
    Get sun protection recommendation based on UV Index.

    Args:
        uv_index: UV Index value (0-15+)

    Returns:
        Protection level description
    """
    if uv_index < 0:
        return "Invalid"
    elif uv_index < 3:
        return "Low - No protection required"
    elif uv_index < 6:
        return "Moderate - Protection required"
    elif uv_index < 8:
        return "High - Protection required"
    elif uv_index < 11:
        return "Very High - Extra protection required"
    else:
        return "Extreme - Avoid sun exposure"


def calculate_max_solar_radiation_for_location(
    latitude: float,
    month: Optional[int] = None
) -> float:
    """
    Calculate maximum solar radiation for a specific location and season.

    This accounts for:
    - Latitude (higher latitudes receive less radiation)
    - Season (summer vs winter differences)
    - Hemisphere (inverted seasons for southern hemisphere)

    Args:
        latitude: Location latitude in degrees (-90 to +90)
        month: Month (1-12), defaults to current month

    Returns:
        Maximum clear-sky solar radiation in W/m² at solar noon

    Examples:
        >>> calculate_max_solar_radiation_for_location(0, 6)  # Equator, June
        1300.0
        >>> calculate_max_solar_radiation_for_location(48.72, 6)  # Košice, June
        1050.0
        >>> calculate_max_solar_radiation_for_location(-33.87, 12)  # Sydney, December
        1150.0
    """
    from datetime import datetime

    if month is None:
        month = datetime.now().month

    abs_latitude = abs(latitude)
    is_northern = latitude >= 0

    # Hemisphere correction: Southern hemisphere has inverted seasons
    if not is_northern:
        # Shift months by 6 for southern hemisphere
        month = ((month + 6 - 1) % 12) + 1

    # Base maximum radiation at solar noon (at sea level, clear sky)
    # Equator: ~1300 W/m² (direct overhead sun)
    # Mid-latitudes (45°): ~1000 W/m² (angled sun)
    # High latitudes (70°): ~600 W/m² (very low sun)

    # Latitude factor: How much radiation is reduced due to sun angle
    # This is based on the cosine law of solar radiation
    # At equator (0°): factor = 1.0 (full radiation)
    # At 45°: factor = 0.77 (cos 30° effective angle)
    # At 70°: factor = 0.47 (very angled)

    if abs_latitude < 23.5:
        # Tropical zone: Sun can be directly overhead
        base_max = 1300.0
        lat_factor = 1.0 - (abs_latitude / 90.0) * 0.3  # Gentle reduction
    elif abs_latitude < 66.5:
        # Temperate zone: Sun is angled but predictable
        base_max = 1200.0
        # Cosine law approximation
        effective_angle = abs_latitude - 23.5
        lat_factor = math.cos(math.radians(effective_angle * 0.7))
    else:
        # Polar zone: Very low sun, long days in summer
        base_max = 800.0
        lat_factor = 0.5 + (90 - abs_latitude) / 90.0 * 0.3

    # Seasonal factor: Varies throughout the year
    # Month 6 (June after hemisphere correction) = summer = maximum
    # Month 12 (December after hemisphere correction) = winter = minimum
    # Uses cosine function for smooth transition; winter keeps ~25 % of the
    # summer peak (50°N: ~280 W/m² in December) instead of dropping to zero
    seasonal_factor = 0.25 + 0.75 * (0.5 + 0.5 * math.cos((month - 6) * math.pi / 6))

    # Summer boost for mid-latitudes (longer days compensate for angle)
    if 40 <= abs_latitude <= 60 and seasonal_factor > 0.85:
        seasonal_factor = min(1.0, seasonal_factor * 1.05)

    # Final calculation
    max_radiation = base_max * lat_factor * seasonal_factor

    _LOGGER.debug(
        f"Max solar radiation calculation: lat={latitude:.2f}°, month={month}, "
        f"base={base_max:.0f}, lat_factor={lat_factor:.3f}, "
        f"seasonal={seasonal_factor:.3f}, result={max_radiation:.0f} W/m²"
    )

    return round(max_radiation, 1)


def estimate_solar_radiation_from_time_and_clouds(
    latitude: float,
    hour: int,
    month: Optional[int] = None
) -> float:
    """
    Estimate solar radiation based on time of day and location.

    This is used when no solar sensor is available.

    Args:
        latitude: Location latitude in degrees
        hour: Hour of day (0-23)
        month: Month (1-12), if None uses current season estimate

    Returns:
        Estimated solar radiation in W/m²
    """
    # Solar radiation peaks at solar noon, zero at night
    # Maximum theoretical solar radiation at Earth's surface: ~1000-1200 W/m²

    # Calculate sun position factor (simplified)
    # Solar noon is around 12:00
    hour_angle = abs(hour - 12)

    # Use location-aware maximum radiation instead of fixed 1000 W/m²
    max_radiation = calculate_max_solar_radiation_for_location(latitude, month)

    if hour_angle > 6:
        # Night time (beyond ±6 hours from noon)
        radiation = 0.0
    else:
        # Daytime - use cosine curve
        # Peak at noon (hour_angle=0), zero at ±6h
        sun_factor = math.cos(math.radians(hour_angle * 15))  # 15° per hour
        radiation = max_radiation * max(0.0, sun_factor)


    return round(radiation, 1)


def get_uv_risk_category(uv_index: float) -> str:
    """
    Get UV risk category name based on WHO standard.

    Args:
        uv_index: UV Index value (0-15+)

    Returns:
        Risk category: "Low", "Moderate", "High", "Very High", or "Extreme"
    """
    if uv_index < 3:
        return "Low"
    elif uv_index < 6:
        return "Moderate"
    elif uv_index < 8:
        return "High"
    elif uv_index < 11:
        return "Very High"
    else:
        return "Extreme"


def calculate_sea_level_pressure(
    pressure: float, temperature: float, elevation: float
) -> float:
    """Calculate sea level pressure from station pressure."""
    if elevation == 0:
        return pressure

    temp_kelvin = temperature + KELVIN_OFFSET
    factor = 1 - ((LAPSE_RATE * elevation) / (temp_kelvin + LAPSE_RATE * elevation))
    p0 = pressure * (factor ** (-GRAVITY_CONSTANT))
    return p0


def get_beaufort_number(wind_speed: float) -> int:
    """Beaufort number from wind speed (m/s), WMO table (calm 0-0.2 m/s)."""
    if wind_speed < 0.3:
        return 0  # Calm
    elif wind_speed < 1.6:
        return 1  # Light air
    elif wind_speed < 3.4:
        return 2  # Light breeze
    elif wind_speed < 5.5:
        return 3  # Gentle breeze
    elif wind_speed < 8.0:
        return 4  # Moderate breeze
    elif wind_speed < 10.8:
        return 5  # Fresh breeze
    elif wind_speed < 13.9:
        return 6  # Strong breeze
    elif wind_speed < 17.2:
        return 7  # High wind
    elif wind_speed < 20.8:
        return 8  # Gale
    elif wind_speed < 24.5:
        return 9  # Strong gale
    elif wind_speed < 28.5:
        return 10  # Storm
    elif wind_speed < 32.7:
        return 11  # Violent storm
    else:
        return 12  # Hurricane


def get_atmosphere_stability(wind_speed: float, gust_ratio: float | None) -> str:
    """Determine atmospheric stability based on wind speed and gust ratio."""
    if gust_ratio is None:
        return "unknown"

    if wind_speed < 3.0:
        if wind_speed < 1.0:
            return "stable"
        else:
            return "moderate"

    if gust_ratio < 1.3:
        return "stable"
    elif gust_ratio < 1.6:
        return "moderate"
    elif gust_ratio < 2.0:
        return "unstable"
    else:
        return "very_unstable"



