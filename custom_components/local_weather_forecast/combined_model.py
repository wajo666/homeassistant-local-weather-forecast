"""Combined (Enhanced) Forecast Model.

Zambretti and Negretti & Zambra are two versions of the same barometric
forecaster (sea-level pressure, 3-hour tendency, season, wind). Both give a
code on the same ordered scale from 0 "Settled fine" to 25 "Stormy, much
rain". There is no verification data showing either one is better, so the
combined forecast is their mean (equal weights). When they disagree, the
mean lands between them, which is the honest answer for the uncertainty.

Up to 3.1.30 one model was chosen by fixed weights (Negretti 90 % above
1030 hPa because of a Zambretti bug, Zambretti 75 % for fast changes) and a
"time decay" that only moved the choice; the Zambretti bug is fixed in
3.1.31, and the weights had no measured basis.
"""
from __future__ import annotations

import logging
import math
from typing import Any
from datetime import datetime, timedelta, timezone

from . import solar

# Time constant (h) of the cooling under rain/showers/storm forecast codes
WEATHER_COOLING_TAU_H = 3.0
# Precipitation cools the air towards the wet-bulb temperature; share of the
# wet-bulb depression reached under showers / rain / storm codes
RAIN_COOLING_SHARE = {16: 0.5, 18: 0.8, 22: 1.0}
from .sager import SAGER_MAX_LEAD_HOURS

_LOGGER = logging.getLogger(__name__)


# The dry-air check is a nowcast: present dryness says nothing about tomorrow
DRY_AIR_CHECK_HOURS = 6

# Lead time of a barometric forecast: a reading covers roughly the next 12 h
BAROMETRIC_LEAD_HOURS = 12


def calculate_combined_forecast_with_time(
    zambretti_result: list,
    negretti_result: list,
    current_pressure: float,
    pressure_change: float,
    hours_ahead: int = 0,
    source: str = "CombinedModel",
    cloud_cover: float | None = None,
    humidity: float | None = None,
    sager_code: int | None = None,
) -> tuple[int, float, float, bool]:
    """Combine Zambretti, Negretti & Zambra (and Sager) into one forecast code.

    The code is the mean of the available codes (rounded half up): Zambretti
    and Negretti always, Sager when it has a forecast (sager_code). In the first
    DRY_AIR_CHECK_HOURS a rain code (>= 13) is capped to "Fairly fine" (5)
    when the measured air cannot produce rain soon: clear sky and RH < 50 %,
    or RH < 35 % without a cloud measurement.

    Args:
        zambretti_result: [text, code] from Zambretti
        negretti_result: [text, code] from Negretti
        current_pressure: Pressure in hPa (for logging)
        pressure_change: 3-hour tendency in hPa (for logging)
        hours_ahead: Forecast horizon in hours
        source: Source identifier for logging
        cloud_cover: Measured cloud cover in % (None = not measured)
        humidity: Relative humidity in % (None = not measured)
        sager_code: Sager Weathercaster code 0-25 (None = no Sager vote)

    Returns:
        (forecast_code, zambretti_weight, negretti_weight, consensus)
        consensus = all codes differ by at most 1.
    """
    zambretti_num = int(zambretti_result[1]) if len(zambretti_result) > 1 else 0
    negretti_num = int(negretti_result[1]) if len(negretti_result) > 1 else 0

    codes = [zambretti_num, negretti_num]
    if sager_code is not None:
        codes.append(int(sager_code))
    zambretti_weight = negretti_weight = 1.0 / len(codes)
    consensus = max(codes) - min(codes) <= 1
    mean = sum(codes) / len(codes)
    forecast_number = max(0, min(25, int(math.floor(mean + 0.5))))

    if forecast_number >= 13 and hours_ahead <= DRY_AIR_CHECK_HOURS:
        dry = False
        if cloud_cover is not None and humidity is not None:
            dry = cloud_cover < 25 and humidity < 50
        elif humidity is not None:
            dry = humidity < 35
        if dry:
            _LOGGER.debug(
                f"{source}: dry air (cloud={cloud_cover}, RH={humidity}) → "
                f"code {forecast_number} capped to 5"
            )
            forecast_number = 5

    return (forecast_number, zambretti_weight, negretti_weight, consensus)


def calculate_combined_forecast(
    zambretti_result: list,
    negretti_result: list,
    current_pressure: float,
    pressure_change: float,
    source: str = "CombinedModel",
    cloud_cover: float | None = None,
    humidity: float | None = None,
    sager_code: int | None = None,
) -> tuple[int, float, float, bool]:
    """Combined forecast for the current reading (hours_ahead = 0)."""
    return calculate_combined_forecast_with_time(
        zambretti_result=zambretti_result,
        negretti_result=negretti_result,
        current_pressure=current_pressure,
        pressure_change=pressure_change,
        hours_ahead=0,
        source=source,
        cloud_cover=cloud_cover,
        humidity=humidity,
        sager_code=sager_code,
    )


def get_combined_forecast_text(
    zambretti_result: list,
    negretti_result: list,
    forecast_number: int,
    zambretti_weight: float,
    lang_index: int = 1
) -> str:
    """Get forecast text from selected model.

    Args:
        zambretti_result: [text, code] from Zambretti (✅ SIMPLIFIED)
        negretti_result: [text, code] from Negretti (✅ SIMPLIFIED)
        forecast_number: Selected forecast code (0-25)
        zambretti_weight: Weight given to Zambretti
        lang_index: Language index

    Returns:
        Forecast text from selected model
    """
    # Determine which model was selected by comparing codes
    zambretti_num = zambretti_result[1] if len(zambretti_result) > 1 else 0
    negretti_num = negretti_result[1] if len(negretti_result) > 1 else 0

    # Return text from selected model
    if forecast_number == zambretti_num:
        return zambretti_result[0] if len(zambretti_result) > 0 else "Unknown"
    elif forecast_number == negretti_num:
        return negretti_result[0] if len(negretti_result) > 0 else "Unknown"
    else:
        # Fallback: use unified system
        from .forecast_mapping import get_forecast_text
        return get_forecast_text(forecast_num=forecast_number, lang_index=lang_index)


# ========================
# PHASE 2: ORCHESTRATION (v3.1.12 - Persistence Extension)
# ========================

def extrapolate_pressure(
    current_pressure: float,
    pressure_change_3h: float | None,
    hours_ahead: int,
    damping: float = 0.9,
) -> float:
    """Extrapolate sea-level pressure from the 3-hour tendency.

    The current tendency is continued with exponential damping (10 %/h), so
    the forecast follows the trend for the first hours and then levels off
    instead of drifting without limit. The total change is capped at ±15 hPa.
    """
    try:
        p0 = float(current_pressure)
    except (TypeError, ValueError):
        return 1013.25
    try:
        rate = float(pressure_change_3h or 0.0) / 3.0  # hPa per hour
    except (TypeError, ValueError):
        rate = 0.0
    change = sum(rate * (damping ** h) for h in range(max(0, int(hours_ahead))))
    change = max(-15.0, min(15.0, change))
    return round(p0 + change, 1)


def _barometric_results(weather_data: dict, hour: int) -> tuple[list, list]:
    """Zambretti and Negretti results valid at `hour`.

    A barometric forecast covers about the next BAROMETRIC_LEAD_HOURS, so the
    forecast valid at hour h comes from the reading at h - 12 (the current
    reading up to 12 h). `barometric_by_hour` (issue hour → (Z, N)) is filled
    by the hourly generator from the extrapolated pressure; without it the
    current results are used for every hour.
    """
    issue_hour = max(0, hour - BAROMETRIC_LEAD_HOURS)
    by_hour = weather_data.get("barometric_by_hour")
    if by_hour and issue_hour in by_hour:
        return by_hour[issue_hour]
    return (
        weather_data.get("zambretti_result", ["", 13]),
        weather_data.get("negretti_result", ["", 13]),
    )


def _sager_code_at(weather_data: dict, hour: int) -> int | None:
    """Sager vote for `hour` (Sager forecasts the next 24 hours only)."""
    if hour > SAGER_MAX_LEAD_HOURS:
        return None
    return weather_data.get("sager_code")


def _pressure_at(weather_data: dict, hour: int) -> float:
    """Predicted pressure at `hour` (generator's pressure model if given)."""
    by_hour = weather_data.get("pressure_by_hour")
    if by_hour and hour in by_hour:
        return by_hour[hour]
    return extrapolate_pressure(
        weather_data.get("pressure", 1013.25),
        weather_data.get("pressure_change", 0.0),
        hour,
    )


def generate_enhanced_hourly_forecast(
    weather_data: dict,
    hours: int = 24,
    lang_index: int = 1
) -> list[dict]:
    """Generate enhanced hourly forecast with optimal model selection.

    Orchestration Strategy (v3.1.12):
    - Hour 0: Persistence (current observed condition)
    - Hours 1-3: WMO Simple nowcast (current condition + pressure tendency)
    - Hours 4-6: Blended WMO → barometric transition
    - Hours 7+: Zambretti/Negretti ensemble

    Args:
        weather_data: Dict with weather sensor data
        hours: Number of hours to forecast (default 24)
        lang_index: Language index for forecast text

    Returns:
        List of hourly forecast dicts
    """

    forecasts = []
    start_time = weather_data.get("start_time")
    previous_temp = None  # unrounded, keeps the curve continuous

    for hour in range(hours + 1):
        if hour == 0:
            # ═══════════════════════════════════════
            # HOUR 0: PERSISTENCE MODEL (v3.1.12)
            # ═══════════════════════════════════════
            from .persistence import (
                calculate_persistence_forecast,
                get_current_condition_code
            )

            # Get current condition code from sensors
            current_code = get_current_condition_code(
                temperature=weather_data.get("temperature", 15.0),
                pressure=weather_data.get("pressure", 1013.25),
                humidity=weather_data.get("humidity"),
                dewpoint=weather_data.get("dewpoint"),
                weather_condition=weather_data.get("condition", "unknown")
            )

            # Calculate Persistence forecast
            forecast_result = calculate_persistence_forecast(
                current_condition_code=current_code,
                lang_index=lang_index,
                hours_ahead=0
            )

            forecast_text = forecast_result[0]
            forecast_code = forecast_result[1]
            confidence = forecast_result[3]


        elif hour <= 3:
            # ═══════════════════════════════════════
            # HOURS 1-3: WMO SIMPLE (v3.1.12)
            # ═══════════════════════════════════════
            from .wmo_simple import calculate_wmo_simple_forecast
            from .persistence import get_current_condition_code

            # Get current condition code
            current_code = get_current_condition_code(
                temperature=weather_data.get("temperature", 15.0),
                pressure=weather_data.get("pressure", 1013.25),
                humidity=weather_data.get("humidity"),
                dewpoint=weather_data.get("dewpoint"),
                weather_condition=weather_data.get("condition", "unknown")
            )

            # Calculate WMO Simple forecast
            forecast_result = calculate_wmo_simple_forecast(
                current_condition_code=current_code,
                pressure_change_3h=weather_data.get("pressure_change", 0.0),
                lang_index=lang_index,
                hours_ahead=hour
            )

            forecast_text = forecast_result[0]
            forecast_code = forecast_result[1]
            confidence = forecast_result[3]


        elif hour <= 6:
            # ═══════════════════════════════════════
            # HOURS 4-6: BLENDED TRANSITION (v3.1.12)
            # ═══════════════════════════════════════
            from .wmo_simple import calculate_wmo_simple_forecast
            from .persistence import get_current_condition_code

            # Get WMO Simple forecast
            current_code = get_current_condition_code(
                temperature=weather_data.get("temperature", 15.0),
                pressure=weather_data.get("pressure", 1013.25),
                humidity=weather_data.get("humidity"),
                dewpoint=weather_data.get("dewpoint"),
                weather_condition=weather_data.get("condition", "unknown")
            )

            wmo_result = calculate_wmo_simple_forecast(
                current_condition_code=current_code,
                pressure_change_3h=weather_data.get("pressure_change", 0.0),
                lang_index=lang_index,
                hours_ahead=hour
            )

            # Get barometric ensemble forecast
            zambretti_result, negretti_result = _barometric_results(weather_data, hour)

            (
                td_forecast_code,
                zambretti_weight,
                negretti_weight,
                consensus
            ) = calculate_combined_forecast_with_time(
                zambretti_result=zambretti_result,
                negretti_result=negretti_result,
                current_pressure=weather_data.get("pressure", 1013.25),
                pressure_change=weather_data.get("pressure_change", 0.0),
                hours_ahead=hour,
                source=f"Enhanced_h{hour}",
                cloud_cover=weather_data.get("cloud_cover"),
                humidity=weather_data.get("humidity"),
                sager_code=_sager_code_at(weather_data, hour),
            )

            # Blend: linear transition from WMO (h4) to barometric (h6)
            # h4: 67% WMO, 33% TD
            # h5: 33% WMO, 67% TD
            # h6: 0% WMO, 100% TD
            wmo_weight = max(0.0, (6 - hour) / 3.0)
            td_weight = 1.0 - wmo_weight

            # Weighted average of codes
            wmo_code = wmo_result[1]
            blended_code = int(math.floor(wmo_code * wmo_weight + td_forecast_code * td_weight + 0.5))

            # Get forecast text
            from .forecast_mapping import get_forecast_text
            forecast_text = get_forecast_text(forecast_num=blended_code, lang_index=lang_index)
            forecast_code = blended_code

            # Blended confidence
            confidence = wmo_result[3] * wmo_weight + (0.85 if consensus else 0.78) * td_weight


        else:
            # ═══════════════════════════════════════
            # HOURS 7+: BAROMETRIC ENSEMBLE
            # ═══════════════════════════════════════
            zambretti_result, negretti_result = _barometric_results(weather_data, hour)

            (
                forecast_code,
                zambretti_weight,
                negretti_weight,
                consensus
            ) = calculate_combined_forecast_with_time(
                zambretti_result=zambretti_result,
                negretti_result=negretti_result,
                current_pressure=weather_data.get("pressure", 1013.25),
                pressure_change=weather_data.get("pressure_change", 0.0),
                hours_ahead=hour,
                source=f"Enhanced_h{hour}",
                cloud_cover=weather_data.get("cloud_cover"),
                humidity=weather_data.get("humidity"),
                sager_code=_sager_code_at(weather_data, hour),
            )

            # Get forecast text
            from .forecast_mapping import get_forecast_text
            forecast_text = get_forecast_text(forecast_num=forecast_code, lang_index=lang_index)

            # Confidence based on model agreement
            confidence = 0.85 if consensus else 0.78


        # ═══════════════════════════════════════
        # BUILD HOURLY FORECAST DICT
        # ═══════════════════════════════════════
        forecast_dict = {
            "datetime": start_time + timedelta(hours=hour) if start_time else None,
            "condition": forecast_text,
            "condition_code": forecast_code,
            "confidence": confidence,
            "temperature": None,
        }
        previous_temp = continue_temperature(
            previous_temp,
            hour,
            1,
            precise=True,
            current_temp=weather_data.get("temperature", 15.0),
            temp_trend=weather_data.get("temperature_trend", 0.0),
            forecast_code=forecast_code,
            current_hour=weather_data.get(
                "now_hour", start_time.hour if start_time else datetime.now(timezone.utc).hour
            ),
            latitude=weather_data.get("latitude", solar.FALLBACK_LATITUDE),
            longitude=weather_data.get("longitude", solar.FALLBACK_LONGITUDE),
            humidity=weather_data.get("humidity"),
            cloud_cover=weather_data.get("cloud_cover"),
            solar_radiation=weather_data.get("solar_radiation"),
            current_month=start_time.month if start_time else None,
            wind_speed=weather_data.get("wind_speed"),
            dewpoint=weather_data.get("dewpoint"),
        )
        forecast_dict["temperature"] = round(previous_temp, 1)
        forecast_dict["pressure"] = _pressure_at(weather_data, hour)

        forecasts.append(forecast_dict)

    return forecasts


def _get_forecast_temperature_bias(forecast_code: int) -> float:
    """Get temperature trend bias based on forecast direction.

    Fine weather (codes 0-10) warms with a strong sun (scaled by the noon sun
    height in calculate_weather_aware_temperature); unsettled and wet codes
    have no trend of their own.

    Args:
        forecast_code: Forecast code (0-25)

    Returns:
        Temperature bias in °C/hour
    """
    # Group codes by weather severity:
    # 0-5: Settled fine to fairly fine (IMPROVING/GOOD)
    # 6-10: Fair weather, possible showers (STABLE/NEUTRAL)
    # 11-15: Unsettled, changeable (DETERIORATING)
    # 16-20: Rain at times (POOR)
    # 21-25: Very wet, stormy (VERY POOR)

    if forecast_code <= 5:
        # Settled fine weather - WARMING bias
        # High pressure, clear skies → solar heating
        return +0.08  # +2.0°C/day warming tendency
    elif forecast_code <= 10:
        # Fair weather - SLIGHT WARMING bias
        # Mixed conditions, but generally pleasant
        return +0.04  # +1.0°C/day slight warming
    # Unsettled and wet codes (11-25): no extra trend. Their smaller day/night
    # range is in the diurnal amplitude and the cooling by precipitation is
    # the wet-bulb cooling; a separate cooling trend (up to -2 °C) counted it
    # twice and made these forecasts about 1-3 °C too cold (one-year backtest)
    return 0.0

    # Note: These biases are ADDED to historical temp_trend
    # Historical trend: short-term inertia (hours)
    # Forecast bias: medium-term tendency (days)


def calculate_weather_aware_temperature(
    hour: int,
    current_temp: float,
    temp_trend: float,
    forecast_code: int,
    current_hour: float,
    latitude: float = solar.FALLBACK_LATITUDE,
    longitude: float = solar.FALLBACK_LONGITUDE,
    humidity: float | None = None,
    cloud_cover: float | None = None,
    solar_radiation: float | None = None,
    current_month: int | None = None,
    wind_speed: float | None = None,
    elevation: float | None = None,
    dewpoint: float | None = None,
    precise: bool = False,
) -> float:
    """Calculate temperature with weather-aware adjustments.

    Combines:
    - Forecast-based trend (from synoptic situation, not local sensor)
    - Diurnal cycle based on actual sun position (not fixed hours!)
    - Weather condition adjustments (rain cooling, solar warming)
    - Humidity effect on night-time cooling
    - Diurnal amplitude scaled by expected sky cover, humidity and wind
      (clear calm nights cool much more than cloudy windy ones)

    - Nowcast: the part of the measured trend that the diurnal curve does not
      explain (front, clouds arriving/clearing) is continued with a 2-hour
      decay, so it steers the first hours and fades out afterwards
    - Night minimum limited by the dew point (latent heat from dew/frost
      formation stops the air cooling much below it)
    - Measured cloud cover (solar sensor) steers the first hours, the
      forecast code the later ones

    Args:
        hour: Hours ahead (0-24)
        current_temp: Current temperature in °C
        temp_trend: Measured temperature trend in °C/h (last hour)
        forecast_code: Forecast code (0-25) from unified mapping
        current_hour: Current UTC hour of day (0-23), may carry the minutes
            (e.g. 7.75): the curve then starts at that time, while `hour`
            still counts from the full hour
        latitude: Location latitude (for sun calculations)
        longitude: Location longitude (for sun calculations)
        humidity: Relative humidity % (optional)
        cloud_cover: Currently measured cloud cover % (optional)
        solar_radiation: Solar radiation W/m² (optional)
        current_month: Current month (1-12) for seasonal amplitude (optional, defaults to current)
        wind_speed: Wind speed in m/s (optional, scales the diurnal amplitude)
        elevation: Ignored (kept for backward compatibility). The measured
            temperature already includes the station elevation.
        dewpoint: Current dew point in °C (optional, limits night cooling)
        precise: Return the unrounded value (for continue_temperature)

    Returns:
        Predicted temperature in °C
    """
    if hour == 0:
        return current_temp

    # ═══════════════════════════════════════
    # 1. FORECAST-ADJUSTED TREND COMPONENT
    # ═══════════════════════════════════════
    # IGNORE historical trend from point sensor (unreliable, microclimate, sensor errors)
    # Use ONLY forecast-based bias derived from synoptic situation
    # This is how numerical weather models (GFS, ECMWF) work

    # Forecast direction (improving/worsening) affects temperature trend
    forecast_bias = _get_forecast_temperature_bias(forecast_code)
    if forecast_bias > 0:
        # Fine weather warms only when the sun is strong enough to beat the
        # night-time radiative loss. With a low winter sun a clear anticyclone
        # COOLS day after day, so the fine-weather warming bias is scaled by
        # the noon sun height (positive in summer, slightly negative in winter).
        from . import solar as _solar
        try:
            _lat = float(latitude)
        except (TypeError, ValueError):
            _lat = _solar.FALLBACK_LATITUDE
        _doy = (_solar.day_of_year_for_month(current_month) if current_month is not None
                else _solar.day_of_year(datetime.now(timezone.utc)))
        _sin_noon = math.sin(math.radians(max(0.0, _solar.noon_elevation_deg(_lat, _doy))))
        forecast_bias *= max(-0.5, min(1.0, (_sin_noon - 0.45) / 0.45))

    # ═══════════════════════════════════════
    # 2. FORECAST TREND ACCUMULATION
    # ═══════════════════════════════════════
    # Simple damped accumulation: trend weakens with time
    # Reflects uncertainty increase and synoptic changes
    # Hours from the real time of the measurement (current_hour may carry
    # minutes) to the forecast hour, which starts at the full hour
    try:
        _now_h = float(current_hour)
    except (TypeError, ValueError):
        _now_h = float(datetime.now(timezone.utc).hour)
    lead = max(0.0, math.floor(_now_h) + hour - _now_h)

    damping = 0.90  # 10% decay per hour
    # Sum of forecast_bias * damping**h over the lead (continuous form)
    trend_change = forecast_bias * (1.0 - damping ** lead) / (1.0 - damping)

    # Cap to prevent extreme values (±6°C over 48h is realistic)
    trend_change = max(-6.0, min(6.0, trend_change))

    # ═══════════════════════════════════════
    # 3. DIURNAL CYCLE COMPONENT (SOLAR GEOMETRY)
    # ═══════════════════════════════════════
    # Sunrise, sunset and solar noon come from the date, latitude and
    # longitude (works in every country and both hemispheres). The curve
    # follows Parton & Logan: sine from the minimum at sunrise to the
    # maximum 1.5-3 h after solar noon, exponential cooling through the
    # night. current_hour is a UTC hour.
    from . import solar

    current_time = datetime.now(timezone.utc)
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        # Fallback for Mock or invalid coordinates
        lat, lon = solar.FALLBACK_LATITUDE, solar.FALLBACK_LONGITUDE

    if current_month is not None:
        doy = solar.day_of_year_for_month(current_month)
    else:
        doy = solar.day_of_year(current_time)

    try:
        now_hour = float(current_hour)
    except (TypeError, ValueError):
        now_hour = float(current_time.hour)
    future_abs_hour = math.floor(now_hour) + hour
    future_doy = doy + int(future_abs_hour // 24)
    future_doy = (future_doy - 1) % 365 + 1
    future_hour_of_day = future_abs_hour % 24

    current_diurnal_pos = solar.diurnal_position(now_hour % 24, lat, lon, doy)
    future_diurnal_pos = solar.diurnal_position(future_hour_of_day, lat, lon, future_doy)

    # Amplitude: typical range for the sun height, scaled by sky/humidity/wind.
    # Measured cloud cover describes the sky NOW; its weight fades with a
    # 6-hour time constant in favour of the forecast code.
    code_factor = get_diurnal_amplitude_factor(
        forecast_code=forecast_code, humidity=humidity, wind_speed=wind_speed,
    )
    if isinstance(cloud_cover, (int, float)):
        measured_factor = get_diurnal_amplitude_factor(
            cloud_cover=cloud_cover, humidity=humidity, wind_speed=wind_speed,
        )
        w_measured = math.exp(-lead / 6.0)
        sky_factor = w_measured * measured_factor + (1.0 - w_measured) * code_factor
    else:
        sky_factor = code_factor
    amplitude = solar.typical_diurnal_range(lat, doy) * sky_factor

    diurnal_change = amplitude * (future_diurnal_pos - current_diurnal_pos)

    # ═══════════════════════════════════════
    # 3b. NOWCAST: residual of the measured trend
    # ═══════════════════════════════════════
    # The measured trend includes the normal diurnal change. Only the part
    # the curve does not explain (approaching front, clouds arriving or
    # clearing) is extrapolated, decaying with a 2-hour time constant.
    nowcast_change = 0.0
    if isinstance(temp_trend, (int, float)):
        prev_pos = solar.diurnal_position((now_hour - 1.0) % 24, lat, lon, doy)
        expected_rate = amplitude * (current_diurnal_pos - prev_pos)  # °C/h
        residual_rate = max(-2.0, min(2.0, float(temp_trend) - expected_rate))
        tau = 2.0
        nowcast_change = residual_rate * tau * (1.0 - math.exp(-lead / tau))

    future_solar_time = solar.solar_hour(future_hour_of_day, lon, future_doy)

    # ═══════════════════════════════════════
    # 4. WEATHER CONDITION ADJUSTMENTS
    # ═══════════════════════════════════════
    # Only the cooling part (cloud/rain/storm). Solar warming on fine days is
    # already in the diurnal amplitude (clear-sky factor); adding it again
    # would count the sun twice.
    weather_adjustment = min(0.0, _get_weather_temperature_adjustment(
        forecast_code=forecast_code,
        future_hour=int(future_solar_time),
        solar_radiation=solar_radiation,
        cloud_cover=cloud_cover
    ))
    if forecast_code >= 16 and isinstance(humidity, (int, float)):
        weather_adjustment = _rain_cooling(forecast_code, current_temp, humidity)
    # Rain cooling sets in over a few hours (evaporation, cold outflow), not
    # as a step in the first forecast hour
    weather_adjustment *= 1.0 - math.exp(-lead / WEATHER_COOLING_TAU_H)

    # NOTE: No lapse-rate (elevation) correction here. current_temp is
    # measured at the station, so it already reflects the station elevation;
    # subtracting 0.65 °C/100 m from it would bias every forecast cold.

    # ═══════════════════════════════════════
    # 5. HUMIDITY EFFECT ON NIGHT COOLING
    # ═══════════════════════════════════════
    # Moist air radiates less heat away at night (slower cooling), very dry
    # air radiates more. The offset builds up as the curve falls from the
    # afternoon maximum to the morning minimum and goes away as it rises
    # again (diurnal position), so it never steps at sunrise or sunset; a
    # night measurement already contains the part built up until now.
    humidity_effect = 0.0
    if humidity is not None and 0 <= humidity <= 100:
        if humidity > 70:
            night_offset = (humidity - 70) * 0.02  # Up to +0.6°C at 100%
        elif humidity < 40:
            night_offset = (humidity - 40) * 0.015  # Up to -0.6°C at 0%
        else:
            night_offset = 0.0
        humidity_effect = night_offset * (current_diurnal_pos - future_diurnal_pos)

    # NOTE: Wind chill and heat index are NOT applied. They describe how the
    # air FEELS (apparent temperature), not the air temperature itself. The
    # forecast's apparent temperature is computed separately from this value.

    # ═══════════════════════════════════════
    # 7. COMBINE ALL COMPONENTS
    # ═══════════════════════════════════════
    predicted = (current_temp + trend_change + diurnal_change + nowcast_change
                 + weather_adjustment + humidity_effect)

    # ═══════════════════════════════════════
    # 6. DEW POINT LIMIT FOR NIGHT COOLING
    # ═══════════════════════════════════════
    # When the air cools to the dew point, dew/frost/fog form and release
    # latent heat; screen temperature rarely falls more than ~1.5 °C below
    # the evening dew point. Cooling beyond that is strongly damped. Applied
    # at every hour: the morning minimum comes after sunrise, and releasing
    # the limit at sunrise dropped the curve by several degrees.
    if isinstance(dewpoint, (int, float)):
        floor = float(dewpoint) - 1.5
        if predicted < floor:
            predicted = floor + (predicted - floor) * 0.3

    # Apply absolute limits
    predicted = max(-40.0, min(50.0, predicted))

    return predicted if precise else round(predicted, 1)


def _rain_cooling(forecast_code: int, temperature: float, humidity: float) -> float:
    """Cooling (°C, <= 0) of the air by precipitation: towards the wet bulb.

    Falling rain or snow evaporates until the air reaches its wet-bulb
    temperature, so the cooling is the wet-bulb depression (large in dry air,
    almost none in saturated air) times the share for the forecast severity.
    """
    from .calculations import calculate_wet_bulb_temperature

    try:
        wet_bulb = calculate_wet_bulb_temperature(float(temperature), float(humidity))
    except (TypeError, ValueError):
        wet_bulb = None
    if wet_bulb is None:
        return 0.0
    share = 0.0
    for code, value in sorted(RAIN_COOLING_SHARE.items()):
        if forecast_code >= code:
            share = value
    return -max(0.0, float(temperature) - wet_bulb) * share


def continue_temperature(
    previous_temp: float, hour: int, step: int = 1, **kwargs: Any
) -> float:
    """Temperature at `hour` continued from the forecast `step` hours earlier.

    calculate_weather_aware_temperature() gives the whole change since now for
    ONE forecast code. When the code differs from hour to hour (ensemble,
    barometric periods, Sager), taking each hour from its own code made the
    curve jump by several degrees. Here only the change over the last step is
    taken from this hour's code and added to the previous hour, so the curve
    stays continuous; with an unchanged code the result is the same.
    """
    keep_precise = kwargs.pop("precise", False)
    kwargs["precise"] = True
    if previous_temp is None or hour <= 0:
        value = calculate_weather_aware_temperature(hour=hour, **kwargs)
    else:
        later = calculate_weather_aware_temperature(hour=hour, **kwargs)
        earlier = calculate_weather_aware_temperature(hour=max(0, hour - step), **kwargs)
        value = max(-40.0, min(50.0, previous_temp + later - earlier))
    return value if keep_precise else round(value, 1)


def get_diurnal_amplitude_factor(
    forecast_code: int | None = None,
    cloud_cover: float | None = None,
    humidity: float | None = None,
    wind_speed: float | None = None,
) -> float:
    """Scale the seasonal diurnal amplitude by sky cover, humidity and wind.

    The day/night temperature range depends mostly on long-wave radiation
    loss at night and solar gain by day:
    - Clear sky, dry air, calm wind -> large range (strong radiative cooling)
    - Overcast, humid, windy -> small range (clouds trap heat, wind mixes air)

    The typical range (solar.typical_diurnal_range) describes an average
    (partly cloudy) day, so this factor is about 1.0 for average conditions,
    ~1.5 for clear calm conditions and ~0.5 for overcast windy ones
    (calibrated on station data: clear Nov days 5.5-6 °C, overcast ~2.5 °C).

    Args:
        forecast_code: Unified forecast code 0-25 (used when cloud_cover is unknown)
        cloud_cover: Measured/estimated cloud cover in % (preferred)
        humidity: Relative humidity in %
        wind_speed: Wind speed in m/s

    Returns:
        Multiplicative factor for the diurnal amplitude (0.4 - 1.8)
    """
    sky = 1.0
    if cloud_cover is not None:
        try:
            cc = max(0.0, min(100.0, float(cloud_cover)))
            sky = 1.4 - 0.8 * (cc / 100.0)  # 0% -> 1.4, 50% -> 1.0, 100% -> 0.6
        except (TypeError, ValueError):
            sky = 1.0
    elif isinstance(forecast_code, (int, float)):
        if forecast_code <= 2:      # settled fine / fine
            sky = 1.4
        elif forecast_code <= 10:   # fair, becoming less settled
            sky = 1.15
        elif forecast_code <= 15:   # changeable, unsettled
            sky = 0.85
        else:                       # showers, rain, storm
            sky = 0.6

    factor = sky
    if isinstance(humidity, (int, float)) and humidity >= 92:
        factor *= 0.8  # near saturation: fog/low cloud limits the range
    if isinstance(wind_speed, (int, float)):
        if wind_speed < 2.0:
            factor *= 1.1   # calm: surface inversion forms at night
        elif wind_speed > 6.0:
            factor *= 0.8   # windy: boundary layer stays mixed

    return max(0.4, min(1.8, factor))


def _get_weather_temperature_adjustment(
    forecast_code: int,
    future_hour: int,
    solar_radiation: float | None,
    cloud_cover: float | None
) -> float:
    """Calculate temperature adjustment based on weather condition.

    Args:
        forecast_code: Unified forecast code (0-25)
        future_hour: Hour of day (0-23)
        solar_radiation: Solar radiation W/m² (optional)
        cloud_cover: Cloud cover % (optional)

    Returns:
        Temperature adjustment in °C
    """
    adjustment = 0.0

    # Check if it's daytime (06:00-18:00)
    is_daytime = 6 <= future_hour <= 18

    # ═══════════════════════════════════════
    # RAINY CONDITIONS: Evaporative cooling
    # ═══════════════════════════════════════
    if forecast_code >= 22:  # Storm, very unsettled (codes 22-25)
        adjustment = -3.0  # Heavy rain: strong cooling
    elif forecast_code >= 18:  # Rain soon, rain (codes 18-21)
        adjustment = -1.5  # Moderate rain: moderate cooling

    # ═══════════════════════════════════════
    # SHOWERY/UNSETTLED: Light rain cooling
    # ═══════════════════════════════════════
    elif forecast_code >= 16:  # Showery, turning unsettled (codes 16-17)
        adjustment = -1.0  # Showers: light to moderate cooling

    # ═══════════════════════════════════════
    # SUNNY CONDITIONS: Solar warming (daytime only)
    # ═══════════════════════════════════════
    elif forecast_code <= 2 and is_daytime:  # Settled fine, Fine (codes 0-2)
        # Handle Mock objects in tests
        try:
            solar_rad_value = float(solar_radiation) if solar_radiation is not None else None
        except (TypeError, ValueError):
            solar_rad_value = None

        if solar_rad_value is not None and solar_rad_value > 0:
            # Use actual solar radiation
            # +2°C per 400 W/m² at solar noon
            max_warming = (solar_rad_value / 400.0) * 2.0

            # Sun angle factor (stronger at midday)
            sun_factor = _get_sun_angle_factor(future_hour)
            adjustment = max_warming * sun_factor
        else:
            # Fallback: typical sunny day warming
            # Peak at 13:00-14:00
            if 11 <= future_hour <= 15:
                adjustment = 2.0
            elif 9 <= future_hour <= 17:
                adjustment = 1.0
            else:
                adjustment = 0.5

    # ═══════════════════════════════════════
    # PARTLY CLOUDY: Reduced solar warming
    # ═══════════════════════════════════════
    elif 3 <= forecast_code <= 10 and is_daytime:  # Variable, becoming less settled
        if cloud_cover is not None:
            # Reduce warming based on cloud cover
            clear_sky_warming = 1.5
            adjustment = clear_sky_warming * (1.0 - cloud_cover / 100.0)
        else:
            adjustment = 0.7  # Moderate warming

    # ═══════════════════════════════════════
    # CLOUDY/UNSETTLED: Cooling effect (DYNAMIC)
    # ═══════════════════════════════════════
    elif 11 <= forecast_code <= 15:  # Unsettled, changeable (codes 11-15)
        # Heavy clouds block solar radiation → cooling
        # Dynamic adjustment based on actual cloud cover if available
        if cloud_cover is not None:
            # Linear relationship: 0% clouds = 0°C, 100% clouds = -1.5°C
            adjustment = -0.015 * cloud_cover
        else:
            # Fallback: typical value for unsettled conditions
            adjustment = -0.8  # Assume ~53% cloud cover

    return adjustment


def _get_sun_angle_factor(hour: int) -> float:
    """Get sun angle factor for solar warming calculation.

    Args:
        hour: Hour of day (0-23)

    Returns:
        Factor 0.0-1.0 (0=night, 1=solar noon)
    """
    # Solar noon ~13:00
    # Sun angle peaks at noon, zero at night
    if hour < 6 or hour > 18:
        return 0.0  # Night
    elif 12 <= hour <= 14:
        return 1.0  # Solar noon
    elif 10 <= hour <= 16:
        return 0.8  # Near noon
    elif 8 <= hour <= 18:
        return 0.5  # Morning/afternoon
    else:
        return 0.2  # Dawn/dusk
