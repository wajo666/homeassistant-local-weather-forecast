"""Zambretti forecast algorithm.

✅ INTEGRATED WITH UNIFIED SYSTEM:
- Uses forecast_mapping.get_forecast_text() for text retrieval
- Internal codes (0-25) are universal for all models
- No duplicate text storage needed
"""
from datetime import datetime
import logging

from .const import PRESSURE_TREND_FALLING, PRESSURE_TREND_RISING


_LOGGER = logging.getLogger(__name__)

# Zambretti number scale per pressure trend (-1 falling, 0 steady, 1 rising)
Z_RANGES = {-1: (1, 9), 0: (10, 19), 1: (20, 32)}

# Zambretti number → forecast index 0-25 (letters A-Z)
Z_TO_FORECAST = {
    # Falling
    1: 0, 2: 1, 3: 3, 4: 7, 5: 14, 6: 17, 7: 20, 8: 21, 9: 23,
    # Steady
    10: 0, 11: 1, 12: 4, 13: 10, 14: 13, 15: 15, 16: 18, 17: 22, 18: 23, 19: 25,
    # Rising
    20: 0, 21: 1, 22: 2, 23: 5, 24: 6, 25: 8, 26: 9, 27: 11, 28: 12,
    29: 16, 30: 19, 31: 24, 32: 25,
}


def calculate_zambretti_forecast(
    p0: float,
    pressure_change: float,
    wind_data: list,
    lang_index: int,
    hemisphere: str = "north",
) -> list:
    """
    Calculate Zambretti forecast.

    Args:
        p0: Sea level pressure in hPa
        pressure_change: Pressure change over 3 hours in hPa
        wind_data: [wind_fak, direction, dir_text, speed_fak]
        lang_index: Language index (0-3)
        hemisphere: "north" or "south" (south: seasons flipped)

    Returns:
        [forecast_text, forecast_number, letter_code]
    """
    _LOGGER.debug(
        f"Zambretti: Input - p0={p0:.1f} hPa, pressure_change={pressure_change:.2f} hPa, "
        f"wind_data={wind_data}, lang_index={lang_index}"
    )

    # Determine pressure trend
    if pressure_change <= PRESSURE_TREND_FALLING:
        trend = -1  # Falling
    elif pressure_change >= PRESSURE_TREND_RISING:
        trend = 1  # Rising
    else:
        trend = 0  # Steady

    _LOGGER.debug(
        f"Zambretti: Pressure trend={'FALLING' if trend == -1 else 'RISING' if trend == 1 else 'STEADY'} "
        f"(change={pressure_change:.2f} hPa)"
    )

    # Get current month for season adjustment
    current_month = datetime.now().month
    is_summer = 2 < current_month < 11  # northern summer (March-October)
    if hemisphere == "south":
        is_summer = not is_summer

    _LOGGER.debug(f"Zambretti: Month={current_month}, is_summer={is_summer}")

    # Zambretti number from sea-level pressure; each trend has its own scale
    # (falling 1-9, steady 10-19, rising 20-32)
    if trend == -1:  # Falling pressure
        z_before_wind = round(127 - 0.12 * p0)
    elif trend == 0:  # Steady pressure
        z_before_wind = round(144 - 0.13 * p0)
        if not is_summer:
            z_before_wind -= 1  # Winter
    else:  # Rising pressure
        z_before_wind = round(185 - 0.16 * p0)
        if is_summer:
            z_before_wind += 1  # Summer

    _LOGGER.debug(
        f"Zambretti: trend={trend}, p0={p0:.1f} hPa → z={z_before_wind} (before wind)"
    )

    # Apply wind correction (south wind worse, see zambretti_wind_factors)
    wind_fak = wind_data[0]
    wind_speed_fak = wind_data[3]
    wind_correction = wind_fak * wind_speed_fak
    z = z_before_wind + wind_correction

    # Outside its trend's scale the pressure is beyond the forecaster's range
    # (e.g. steady > 1033 hPa or falling < 985 hPa): use the scale's end.
    z_original = z
    z_min, z_max = Z_RANGES[trend]
    z = max(z_min, min(z_max, z))
    extreme_condition = None
    if z != z_original:
        extreme_condition = "beyond_scale"
        _LOGGER.debug(
            f"Zambretti: z={z_original} outside {z_min}-{z_max} for trend {trend} "
            f"(p0={p0:.1f} hPa), using z={z}"
        )

    z = int(round(z))
    forecast_type = _map_zambretti_to_forecast(z)
    letter_code = _map_zambretti_to_letter(z)

    from .forecast_mapping import get_forecast_text
    forecast_text = get_forecast_text(forecast_num=forecast_type, lang_index=lang_index)

    _LOGGER.debug(
        f"Zambretti: RESULT - z={z} (raw={z_original}, {extreme_condition or 'in scale'}), "
        f"forecast_code={forecast_type}, letter={letter_code}, text='{forecast_text}'"
    )

    # Return [text, code, letter] - forecast_calculator expects 3 items
    return [forecast_text, forecast_type, letter_code]


def _map_zambretti_to_forecast(z: int) -> int | None:
    """Map Zambretti number (1-32) to the forecast index (0-25).

    Args:
        z: Zambretti number (clamped to 1-32)

    Returns:
        Forecast index
    """
    z = max(1, min(32, z))
    return Z_TO_FORECAST[z]


def _map_zambretti_to_letter(z: int) -> str:
    """Map Zambretti number to its letter code (A = forecast 0 ... Z = forecast 25)."""
    return chr(ord("A") + _map_zambretti_to_forecast(z))


def zambretti_wind_factors(
    wind_direction: float, wind_speed: float, hemisphere: str = "north"
) -> tuple[int, int]:
    """Zambretti wind correction factors.

    Args:
        wind_direction: Wind direction in degrees (where the wind comes from)
        wind_speed: Wind speed in m/s
        hemisphere: "north" or "south" (south: directions turned by 180°,
            the equatorward wind is the unsettled one)

    Returns:
        (wind_fak, speed_fak): wind_fak 2 = south (135-225°), 0 = north
        (315-45°), 1 = east/west; speed_fak 0 when calm (< 1 m/s), else 1.
        The Zambretti number is raised by wind_fak * speed_fak.
    """
    speed_fak = 1 if wind_speed >= 1 else 0
    if hemisphere == "south":
        wind_direction = (wind_direction + 180) % 360
    if 135 <= wind_direction <= 225:
        wind_fak = 2
    elif wind_direction >= 315 or wind_direction <= 45:
        wind_fak = 0
    else:
        wind_fak = 1
    return wind_fak, speed_fak
