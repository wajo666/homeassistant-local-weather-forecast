"""Negretti & Zambra forecast algorithm.

✅ INTEGRATED WITH UNIFIED SYSTEM:
- Uses forecast_mapping.get_forecast_text() for text retrieval
- Internal codes (0-25) are universal for all models
- No duplicate text storage needed
"""
import math
from datetime import datetime
import logging

from .const import PRESSURE_TREND_FALLING, PRESSURE_TREND_RISING


_LOGGER = logging.getLogger(__name__)


# Wind correction in % of the scale per 16-point direction (N, NNE, ... NNW),
# northern hemisphere (beteljuice Negretti & Zambra slide rule)
_WIND_CORRECTION = [6, 5, 5, 2, -0.5, -2, -5, -8.5, -12, -10, -6, -4.5, -3, -0.5, 1.5, 3]


def _wind_correction_percent(direction: float) -> float:
    """Wind correction (% of the scale) for a direction in degrees (northern table)."""
    # Sectors are (a, b]: N = (348.75, 11.25], NNE = (11.25, 33.75], ...
    sector = math.ceil(((direction % 360) - 11.25) / 22.5) % 16
    return _WIND_CORRECTION[sector]


def calculate_negretti_zambra_forecast(
    p0: float,
    pressure_change: float,
    wind_data: list,
    lang_index: int,
    elevation: float,
    hemisphere: str = "north",
) -> list:
    """
    Calculate Negretti & Zambra 'slide rule' forecast.

    Args:
        p0: Sea level pressure in hPa
        pressure_change: Pressure change over 3 hours in hPa
        wind_data: [wind_fak, direction, dir_text, speed_fak]
        lang_index: Language index (0-3)
        elevation: Elevation in meters
        hemisphere: "north" or "south" (default: "north")

    Returns:
        [forecast_text, forecast_number, letter_code]
    """
    _LOGGER.debug(
        f"Negretti: Input - p0={p0:.1f} hPa, pressure_change={pressure_change:.2f} hPa, "
        f"wind_data={wind_data}, elevation={elevation}m, hemisphere={hemisphere}"
    )

    # Configuration - convert hemisphere string to numeric (1=North, 0=South)
    hemisphere_numeric = 1 if hemisphere == "north" else 0
    # Negretti & Zambra slide rule: 950-1050 hPa in 22 positions (4.55 hPa each).
    # The tables are calibrated to this scale; pressures beyond it are
    # "exceptional weather" at the scale's end.
    bar_top = 1050
    bar_bottom = 950
    bar_range = bar_top - bar_bottom
    constant = round(bar_range / 22, 3)  # 4.545 hPa, as in the original (toFixed(3))

    # Forecast index (0-25) per scale position, low pressure first
    rise_opt = [25, 25, 25, 24, 24, 19, 16, 12, 11, 9, 8, 6, 5, 2, 1, 1, 0, 0, 0, 0, 0, 0]
    steady_opt = [25, 25, 25, 25, 25, 25, 23, 23, 22, 18, 15, 13, 10, 4, 1, 1, 0, 0, 0, 0, 0, 0]
    fall_opt = [25, 25, 25, 25, 25, 25, 25, 25, 23, 23, 21, 20, 17, 14, 7, 3, 1, 1, 1, 0, 0, 0]

    # Determine season and trend (northern summer = March-October; flipped south)
    current_month = datetime.now().month
    is_summer = 2 < current_month < 11
    if hemisphere_numeric == 0:
        is_summer = not is_summer

    if pressure_change <= PRESSURE_TREND_FALLING:
        trend = -1
    elif pressure_change >= PRESSURE_TREND_RISING:
        trend = 1
    else:
        trend = 0

    _LOGGER.debug(
        f"Negretti: month={current_month}, is_summer={is_summer}, "
        f"trend={'RISING' if trend == 1 else 'FALLING' if trend == -1 else 'STEADY'}"
    )

    # Wind direction correction (% of the scale). Northern-hemisphere table;
    # in the southern hemisphere the directions are turned by 180° (S +6 % ...).
    z_hp = p0
    direction = wind_data[1]
    wind_speed_fak = wind_data[3]
    if hemisphere_numeric == 0:
        direction = (direction + 180) % 360

    if wind_speed_fak == 1:
        z_hp += _wind_correction_percent(direction) / 100 * bar_range

    _LOGGER.debug(
        f"Negretti: wind direction={wind_data[1]}° (table {direction}°), "
        f"speed_fak={wind_speed_fak} → z_hp={z_hp:.1f} hPa"
    )

    # Summer: rising pressure is more favourable, falling less (7 % of the scale)
    if is_summer:
        if trend == 1:
            z_hp += 7 / 100 * bar_range
        elif trend == -1:
            z_hp -= 7 / 100 * bar_range

    if z_hp == bar_top:
        z_hp = bar_top - 1

    z_option = math.floor((z_hp - bar_bottom) / constant + 1e-9)
    is_exceptional = False
    if z_option < 0:
        z_option = 0
        is_exceptional = True
    elif z_option > 21:
        z_option = 21
        is_exceptional = True

    _LOGGER.debug(
        f"Negretti: z_hp after adjustments={z_hp:.1f} hPa → z_option={z_option}"
    )

    if trend == 1:  # Rising
        forecast_idx = rise_opt[z_option]
    elif trend == -1:  # Falling
        forecast_idx = fall_opt[z_option]
    else:  # Steady
        forecast_idx = steady_opt[z_option]

    _LOGGER.debug(
        f"Negretti: forecast_idx={forecast_idx}, is_exceptional={is_exceptional}, "
        f"z_option={z_option}"
    )

    # Build forecast text using unified system
    # ✅ USE UNIFIED SYSTEM: Get text from forecast_mapping
    from .forecast_mapping import get_forecast_text

    base_forecast_text = get_forecast_text(
        forecast_num=forecast_idx,
        lang_index=lang_index
    )

    # Add exceptional weather prefix if needed
    if is_exceptional:
        exceptional_text = [
            "außergewöhnliches Wetter, ",
            "Exceptional Weather, ",
            "εξαιρετικός καιρός, ",
            "Tempo eccezionale, ",
            "Výnimočné počasie, "
        ]
        forecast_text = exceptional_text[lang_index] + base_forecast_text
    else:
        forecast_text = base_forecast_text

    # Calculate letter code for display purposes
    # ⚠️ IMPORTANT: Negretti uses DIFFERENT letter codes than Zambretti!
    # The Negretti & Zambra slide rule has its own proprietary letter system.
    # However, for compatibility with unified forecast system, we use sequential letters
    # based on forecast_idx (0-25), NOT Zambretti's letter mapping.
    # 
    # SCIENTIFIC RATIONALE:
    # - Negretti letters are for display/reference only (not used for mapping)
    # - forecast_idx (0-25) is the UNIVERSAL code used by all models
    # - Using Zambretti letters for Negretti would be scientifically incorrect
    # 
    # Solution: Generate letter based on forecast severity (A=best, Z=worst)
    letter_code = _generate_negretti_letter(forecast_idx)

    _LOGGER.debug(
        f"Negretti: RESULT - forecast_code={forecast_idx}, "
        f"letter={letter_code} (Negretti system), text='{forecast_text}'"
    )

    # Return [text, code, letter] - forecast_calculator expects 3 items
    return [forecast_text, forecast_idx, letter_code]


def _generate_negretti_letter(forecast_idx: int) -> str:
    """Generate Negretti letter code based on forecast severity.
    
    Negretti & Zambra slide rule uses proprietary letter system.
    For compatibility, we generate sequential letters based on forecast severity.
    
    SCIENTIFIC BASIS:
    - Original Negretti slide rule: A-Z represent weather progression
    - A = Settled Fine (best)
    - Z = Stormy (worst)
    - Letters progress roughly with forecast severity
    
    Args:
        forecast_idx: Forecast index (0-25)
        
    Returns:
        Letter code (A-Z) representing forecast severity
    """
    # Map forecast_idx (0-25) to letter severity (A-Z, 26 letters)
    # Group similar severities together for better representation
    mapping = {
        0: "A",   # Settled fine
        1: "B",   # Fine weather
        2: "C",   # Becoming fine
        3: "D",   # Fine, becoming less settled
        4: "E",   # Fine, possible showers
        5: "F",   # Fairly fine, improving
        6: "G",   # Fairly fine, possible showers early
        7: "H",   # Fairly fine, showery later
        8: "I",   # Showery early, improving
        9: "J",   # Changeable, mending
        10: "K",  # Fairly fine, showers likely
        11: "L",  # Rather unsettled clearing later
        12: "M",  # Unsettled, probably improving
        13: "N",  # Showery, bright intervals
        14: "O",  # Showery, becoming more unsettled
        15: "P",  # Changeable, some rain
        16: "Q",  # Unsettled, short fine intervals
        17: "R",  # Unsettled, rain later (not X!)
        18: "S",  # Unsettled, some rain
        19: "T",  # Mostly very unsettled
        20: "U",  # Occasional rain, worsening
        21: "V",  # Rain at times, very unsettled
        22: "W",  # Rain at frequent intervals
        23: "X",  # Very unsettled, rain
        24: "Y",  # Stormy, may improve
        25: "Z",  # Stormy, much rain
    }
    
    # Clamp to valid range
    forecast_idx = max(0, min(25, forecast_idx))
    result = mapping.get(forecast_idx, "A")
    
    _LOGGER.debug(f"Negretti letter: forecast_idx={forecast_idx} → '{result}'")
    return result


def _map_zambretti_to_letter(z: int) -> str:
    """DEPRECATED: This function should NOT be used for Negretti!
    
    This function maps Zambretti z-numbers to Zambretti letter codes.
    Negretti has a DIFFERENT letter system and should use _generate_negretti_letter() instead.
    
    Kept for backward compatibility only.
    
    Args:
        z: Zambretti number (1-33, should be clamped by caller)

    Returns:
        Letter code (A-Z) representing weather forecast
    """
    # Defensive clamping - should already be done by caller, but extra safety
    if z < 1:
        _LOGGER.debug(f"Negretti: z={z} < 1, clamping to 1 for letter mapping")
        z = 1
    elif z > 33:
        _LOGGER.debug(f"Negretti: z={z} > 33, clamping to 33 for letter mapping")
        z = 33

    mapping = {
        1: "A", 10: "A", 20: "A",  # Settled fine
        2: "B", 11: "B", 21: "B",  # Fine weather
        3: "D",  # Fine, becoming less settled
        4: "H",  # Fairly fine, showery later
        5: "O",  # Showery, becoming more unsettled
        6: "R",  # Unsettled, rain later
        7: "U",  # Rain at times, worse later
        8: "V",  # Rain at times, becoming very unsettled
        9: "F",   # Fairly fine, improving (high pressure steady)
        12: "E",  # Fine, possible showers
        13: "K",  # Fairly fine, showers likely
        14: "N",  # Showery, bright intervals
        15: "P",  # Changeable, some rain
        16: "S",  # Unsettled, rain at times
        17: "W",  # Rain at frequent intervals
        18: "X",  # Very unsettled, rain
        19: "B",  # Fine weather (high pressure rising)
        22: "F",  # Settling fair
        23: "F",  # Fairly fine
        24: "G",  # Fairly fine, possible showers early
        25: "I",  # Showery early, improving
        26: "J",  # Changeable, mending
        27: "L",  # Rather unsettled, clearing later
        28: "M",  # Unsettled, probably improving
        29: "Q",  # Unsettled, short fine intervals
        30: "T",  # Very unsettled, finer at times
        31: "Y",  # Stormy, possibly improving
        32: "Z", 33: "Z",  # Stormy, much rain (extreme recovery)
    }
    result = mapping.get(z, "A")
    if z not in mapping:
        _LOGGER.debug(f"Negretti: Using default letter 'A' for z={z}")
    else:
        _LOGGER.debug(f"Negretti: Mapped z={z} → letter '{result}'")
    return result

