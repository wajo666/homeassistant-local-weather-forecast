"""WMO Simple Model - Physics-based nowcasting.

Based on WMO (World Meteorological Organization) pressure trend analysis.
Best for: Hours 1-3 (short-term nowcasting)
Confidence values are relative weights, not measured accuracy

Theory:
- Rising pressure → improvement
- Falling pressure → deterioration
- Rate of change matters
- Simple but effective for nowcasting

WMO Pressure Trend Classifications:
- Rapid rise (>3 hPa/3h): Improving quickly
- Steady rise (1-3 hPa/3h): Gradual improvement
- Steady (±1 hPa/3h): Persisting conditions
- Steady fall (-1 to -3 hPa/3h): Gradual deterioration
- Rapid fall (<-3 hPa/3h): Storm approaching

Version: 3.1.31
"""

import logging
import math

from .const import PRESSURE_TREND_FALLING, PRESSURE_TREND_RISING

_LOGGER = logging.getLogger(__name__)


def calculate_wmo_simple_forecast(
    current_condition_code: int,
    pressure_change_3h: float,
    lang_index: int = 1,
    hours_ahead: int = 1
) -> list:
    """Calculate WMO Simple forecast based on pressure trends.
    
    Args:
        current_condition_code: Current unified condition code (0-25)
        pressure_change_3h: Pressure change over 3 hours (hPa)
        lang_index: Language index for forecast text
        hours_ahead: Hours into future (1-3 recommended)
        
    Returns:
        [forecast_text, forecast_code, letter_code, confidence]
    """
    # Start with current condition
    base_code = current_condition_code
    trend_class = _calculate_wmo_trend_adjustment(pressure_change_3h)
    forecast_code = _apply_trend_adjustment(base_code, trend_class, hours_ahead)

    from .forecast_mapping import get_forecast_text
    forecast_text = get_forecast_text(forecast_num=forecast_code, lang_index=lang_index)
    
    # Generate letter code (A-Z mapping)
    from .forecast_mapping import forecast_code_to_letter
    letter_code = forecast_code_to_letter(forecast_code)
    
    # Confidence based on hours ahead and pressure change magnitude
    confidence = get_wmo_confidence(hours_ahead, abs(pressure_change_3h))
    
    _LOGGER.debug(
        f"🌡️ WMO Simple: h{hours_ahead}, ΔP={pressure_change_3h:+.1f} hPa/3h → "
        f"trend_class={trend_class:+d} → code={forecast_code} ({forecast_text}), "
        f"confidence={confidence:.0%}"
    )
    
    return [forecast_text, forecast_code, letter_code, confidence]


def _calculate_wmo_trend_adjustment(pressure_change_3h: float) -> int:
    """Pressure tendency class (Met Office / WMO barometric tendency terms).

    |Δp| over 3 h: < 1.6 hPa steady or slowly (0), 1.6-3.5 rising/falling (1),
    3.6-6.0 quickly (2), > 6.0 very rapidly (3).

    Args:
        pressure_change_3h: Pressure change over 3 hours (hPa)

    Returns:
        Signed class: negative = rising (improvement), positive = falling
        (deterioration)
    """
    magnitude = abs(pressure_change_3h)
    if pressure_change_3h >= PRESSURE_TREND_RISING or pressure_change_3h <= PRESSURE_TREND_FALLING:
        if magnitude > 6.0:
            steps = 3
        elif magnitude >= 3.6:
            steps = 2
        else:
            steps = 1
    else:
        steps = 0
    return -steps if pressure_change_3h > 0 else steps


def _apply_trend_adjustment(base_code: int, adjustment: int, hours_ahead: int = 3) -> int:
    """Move the current condition code with the pressure tendency.

    Weather changes gradually: the shift grows over the nowcast window and
    reaches 2 codes per tendency class at 3 h (rising: -2/-4/-6, falling:
    +2/+4/+6). Up to 3.1.30 any falling tendency moved the code 6-9 steps at
    once (sunny turned into showers one hour ahead).

    Args:
        base_code: Current condition code (0-25)
        adjustment: Signed tendency class (-3 to +3)
        hours_ahead: Hours ahead (1-3; longer horizons use the full shift)

    Returns:
        Adjusted condition code (0-25, clamped)
    """
    hours = max(0, min(3, hours_ahead))
    shift = int(math.floor(adjustment * 2 * hours / 3 + 0.5))
    return max(0, min(25, base_code + shift))


def get_wmo_confidence(hours_ahead: int, pressure_change_magnitude: float) -> float:
    """Calculate WMO forecast confidence.
    
    Confidence factors:
    - Time horizon: decreases with distance
    - Pressure change: stronger trends = higher confidence
    
    Args:
        hours_ahead: Hours into future (1-3 optimal)
        pressure_change_magnitude: Absolute pressure change magnitude (hPa)
        
    Returns:
        Confidence level (0.0-1.0)
    """
    # Base confidence by hour
    if hours_ahead <= 1:
        base = 0.95
    elif hours_ahead <= 2:
        base = 0.92
    elif hours_ahead <= 3:
        base = 0.90
    else:
        # Beyond 3h, confidence drops rapidly
        base = max(0.70, 0.90 - (hours_ahead - 3) * 0.05)
    
    # Boost for strong pressure trends
    if pressure_change_magnitude >= 3.0:
        trend_boost = 0.03
    elif pressure_change_magnitude >= 1.5:
        trend_boost = 0.02
    else:
        trend_boost = 0.0
    
    return min(1.0, base + trend_boost)
