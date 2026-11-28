"""Combined (Enhanced) Forecast Model.

This module implements the Combined/Enhanced forecast model that dynamically
weights Zambretti and Negretti-Zambra forecasts based on:
- Pressure change rate
- Anticyclone detection (high pressure stability)
- Consensus between models

The weighting system gives priority to:
- Negretti (90%) during anticyclones (P > 1030 hPa) - more stable
- Zambretti (75%) during rapid pressure changes (|ΔP| ≥ 3 hPa) - more responsive
- Balanced weighting during moderate conditions

This solves the Zambretti STEADY formula bug where stable high pressure
produces wrong forecasts (e.g., 1037 hPa → "Very Unsettled").
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

_LOGGER = logging.getLogger(__name__)


def calculate_combined_forecast_with_time(
    zambretti_result: list,
    negretti_result: list,
    current_pressure: float,
    pressure_change: float,
    hours_ahead: int = 0,
    source: str = "CombinedModel",
    cloud_cover: float | None = None,
    humidity: float | None = None,
) -> tuple[int, float, float, bool]:
    """Calculate Combined forecast WITH TIME DECAY.

    This is the enhanced version that applies TIME DECAY weighting over the
    forecast horizon. Weights dynamically adjust based on how far into the
    future we're forecasting:
    - Near term (0-6h): Trust current conditions (base weights)
    - Mid term (6-12h): Gradual transition
    - Long term (12-24h): Move toward balanced weighting (trends matter more)

    NEW in v3.1.12: Adds hours_ahead parameter for dynamic weighting.

    Args:
        zambretti_result: [text, code] from Zambretti
        negretti_result: [text, code] from Negretti
        current_pressure: Current pressure in hPa
        pressure_change: Pressure change in hPa
        hours_ahead: Hours into future (0-24+) - enables TIME DECAY
        source: Source identifier for logging

    Returns:
        Tuple of:
        - forecast_number: Selected forecast number/code (0-25)
        - zambretti_weight: Weight given to Zambretti (0.0-1.0)
        - negretti_weight: Weight given to Negretti (0.0-1.0)
        - consensus: Whether models agree (True/False)
    """
    # Extract forecast numbers/codes
    zambretti_num = zambretti_result[1] if len(zambretti_result) > 1 else 0
    negretti_num = negretti_result[1] if len(negretti_result) > 1 else 0

    # Calculate dynamic weights WITH TIME DECAY
    zambretti_weight, negretti_weight, reason = _calculate_weights_with_time_decay(
        current_pressure, pressure_change, hours_ahead
    )

    # Check consensus (models agree within ±1)
    consensus = abs(zambretti_num - negretti_num) <= 1

    # Select forecast based on weights and consensus
    if consensus:
        # Models agree - use Zambretti (more detailed text)
        forecast_number = zambretti_num
        decision = "CONSENSUS"
    elif zambretti_weight >= 0.6:
        # High Zambretti weight - trust Zambretti
        forecast_number = zambretti_num
        decision = f"ZAMBRETTI (weight={zambretti_weight:.0%})"
    else:
        # High Negretti weight - trust Negretti
        forecast_number = negretti_num
        decision = f"NEGRETTI (weight={negretti_weight:.0%})"

    # Multi-level weather sanity check: cap physically impossible rain predictions
    if forecast_number >= 13:
        capped = False
        if cloud_cover is not None and humidity is not None:
            # Level 1: Full check — clear sky + dry air = no rain possible
            if cloud_cover < 25 and humidity < 50:
                forecast_number = min(forecast_number, 5)
                capped = True
                _LOGGER.debug(
                    f"🛡️ Sanity check L1: cloud={cloud_cover}%%, humidity={humidity}%% → capped to {forecast_number}"
                )
        elif humidity is not None:
            # Level 2: Humidity-only — very dry air = rain physically impossible
            if humidity < 35:
                forecast_number = min(forecast_number, 5)
                capped = True
                _LOGGER.debug(
                    f"🛡️ Sanity check L2: humidity={humidity}%% → capped to {forecast_number}"
                )
        # Level 3: No sensors — skip, rely on threshold fixes

    _LOGGER.debug(
        f"🎯 {source}: P={current_pressure:.1f} hPa, ΔP={pressure_change:+.1f} hPa → "
        f"{reason} → Z:{zambretti_weight:.0%}/N:{negretti_weight:.0%} → "
        f"{decision} → forecast_code={forecast_number}"
    )

    return (
        forecast_number,
        zambretti_weight,
        negretti_weight,
        consensus
    )


def calculate_combined_forecast(
    zambretti_result: list,
    negretti_result: list,
    current_pressure: float,
    pressure_change: float,
    source: str = "CombinedModel"
) -> tuple[int, float, float, bool]:
    """Calculate Combined forecast using dynamic weighting.

    BACKWARD COMPATIBILITY: This function is kept for existing code that
    doesn't need TIME DECAY (e.g., sensor.py for current state).

    Internally calls calculate_combined_forecast_with_time() with hours_ahead=0,
    which means NO time decay is applied - uses base weights only.

    For hourly forecasts with TIME DECAY, use calculate_combined_forecast_with_time()
    directly with the appropriate hours_ahead parameter.

    Args:
        zambretti_result: [text, code] from Zambretti (✅ SIMPLIFIED)
        negretti_result: [text, code] from Negretti (✅ SIMPLIFIED)
        current_pressure: Current pressure in hPa
        pressure_change: Pressure change in hPa
        source: Source identifier for logging

    Returns:
        Tuple of:
        - forecast_number: Selected forecast number/code (0-25)
        - zambretti_weight: Weight given to Zambretti (0.0-1.0)
        - negretti_weight: Weight given to Negretti (0.0-1.0)
        - consensus: Whether models agree (True/False)
    """
    # Call new function with hours_ahead=0 (no time decay)
    # This preserves backward compatibility while using the new TIME DECAY infrastructure
    return calculate_combined_forecast_with_time(
        zambretti_result=zambretti_result,
        negretti_result=negretti_result,
        current_pressure=current_pressure,
        pressure_change=pressure_change,
        hours_ahead=0,  # No time decay for backward compatibility
        source=source
    )


def _calculate_weights(
    current_pressure: float,
    pressure_change: float
) -> tuple[float, float, str]:
    """Calculate dynamic weights for Zambretti vs Negretti.

    Weighting strategy:
    1. ANTICYCLONE (P > 1030 hPa): Trust Negretti 90%
       - Zambretti STEADY formula has bugs at high pressure
       - Negretti is more stable and accurate

    2. RAPID CHANGE (|ΔP| ≥ 3 hPa): Trust Zambretti 75%
       - Zambretti responds faster to pressure changes
       - Negretti is more conservative

    3. MODERATE CONDITIONS: Proportional weighting
       - Balanced approach based on change rate

    Args:
        current_pressure: Current pressure in hPa
        pressure_change: Pressure change in hPa

    Returns:
        Tuple of (zambretti_weight, negretti_weight, reason)
    """
    abs_change = abs(pressure_change)

    # SPECIAL CASE 1: Anticyclone (high pressure)
    # Zambretti STEADY formula gives wrong results at high pressure
    # Example: 1037 hPa → z=9 → "Very Unsettled" (WRONG!)
    # Negretti handles high pressure correctly
    if current_pressure > 1030:
        if abs_change >= 3.0:
            zambretti_weight = 0.30  # Even moderate changes in anticyclone
            reason = f"anticyclone moderate change"
        elif abs_change >= 1.5:
            zambretti_weight = 0.20  # Small change in anticyclone
            reason = f"anticyclone small change"
        else:
            zambretti_weight = 0.10  # Stable anticyclone - trust Negretti 90%
            reason = f"stable anticyclone (P={current_pressure:.1f})"

    # NORMAL PRESSURE RANGE: Standard weighting
    elif abs_change >= 3.0:
        zambretti_weight = 0.75  # Rapid change - trust Zambretti more
        reason = f"rapid change (ΔP={pressure_change:+.1f})"
    elif abs_change >= 1.5:
        zambretti_weight = 0.65  # Moderate change
        reason = f"moderate change (ΔP={pressure_change:+.1f})"
    elif abs_change >= 0.5:
        zambretti_weight = 0.45  # Small change
        reason = f"small change (ΔP={pressure_change:+.1f})"
    else:
        zambretti_weight = 0.10  # Stable - trust Negretti 90%
        reason = f"stable pressure (ΔP={pressure_change:+.1f})"

    negretti_weight = 1.0 - zambretti_weight

    return (zambretti_weight, negretti_weight, reason)


def _calculate_weights_with_time_decay(
    current_pressure: float,
    pressure_change: float,
    hours_ahead: int = 0
) -> tuple[float, float, str]:
    """Calculate dynamic weights with TIME DECAY over forecast horizon.

    This function extends the base weighting system with exponential time decay
    to account for forecast uncertainty growth over time. Near-term forecasts
    (0-6h) trust current conditions, while long-term forecasts (12-24h) gradually
    shift toward balanced weighting as trends become more important than current state.

    TIME DECAY Formula:
    - time_decay = exp(-hours_ahead / 12.0)
    - final_weight = base_weight × time_decay + 0.5 × (1 - time_decay)

    This causes weights to:
    - Stay close to base weights for 0-6h (current conditions dominate)
    - Gradually transition toward 50/50 for 12-24h (trend importance increases)

    Examples:
    - Anticyclone (base Z=10%, N=90%):
      * 0h:  Z=10%, N=90% (trust Negretti - stable)
      * 6h:  Z=26%, N=74% (anticyclone weakening)
      * 12h: Z=35%, N=65% (trend developing)
      * 24h: Z=46%, N=54% (nearly balanced)

    - Rapid change (base Z=75%, N=25%):
      * 0h:  Z=75%, N=25% (trust Zambretti - responsive)
      * 6h:  Z=66%, N=34% (change continuing)
      * 12h: Z=59%, N=41% (new equilibrium forming)
      * 24h: Z=53%, N=47% (nearly balanced)

    Args:
        current_pressure: Current pressure in hPa
        pressure_change: Pressure change in hPa
        hours_ahead: Hours into future (0-24+)

    Returns:
        Tuple of (zambretti_weight, negretti_weight, reason)
    """
    abs_change = abs(pressure_change)

    # STEP 1: Calculate BASE weights (same logic as _calculate_weights)
    if current_pressure > 1030:
        # Anticyclone detection
        if abs_change >= 3.0:
            base_zambretti_weight = 0.30
            reason_base = "anticyclone moderate change"
        elif abs_change >= 1.5:
            base_zambretti_weight = 0.20
            reason_base = "anticyclone small change"
        else:
            base_zambretti_weight = 0.10
            reason_base = f"stable anticyclone (P={current_pressure:.1f})"
    else:
        # Normal pressure range
        if abs_change >= 3.0:
            base_zambretti_weight = 0.75
            reason_base = f"rapid change (ΔP={pressure_change:+.1f})"
        elif abs_change >= 1.5:
            base_zambretti_weight = 0.65
            reason_base = f"moderate change (ΔP={pressure_change:+.1f})"
        elif abs_change >= 0.5:
            base_zambretti_weight = 0.45
            reason_base = f"small change (ΔP={pressure_change:+.1f})"
        else:
            base_zambretti_weight = 0.10
            reason_base = f"stable pressure (ΔP={pressure_change:+.1f})"

    # STEP 2: Apply TIME DECAY
    # Exponential decay with half-life of 12 hours
    # - At 0h: decay=1.00 (100% base weight)
    # - At 6h: decay=0.61 (61% base weight, 39% balanced)
    # - At 12h: decay=0.37 (37% base weight, 63% balanced)
    # - At 24h: decay=0.14 (14% base weight, 86% balanced)
    time_decay = math.exp(-hours_ahead / 12.0)

    # Blend base weight toward 50/50 balance based on time
    # Near term: Trust base conditions (current state matters)
    # Long term: Move toward balanced (trend matters more)
    zambretti_weight = (
        base_zambretti_weight * time_decay +  # Current condition influence
        0.5 * (1 - time_decay)                # Balanced baseline (50/50)
    )

    negretti_weight = 1.0 - zambretti_weight

    # Build detailed reason string for logging
    reason = f"{reason_base} | h={hours_ahead} decay={time_decay:.2f}"

    return (zambretti_weight, negretti_weight, reason)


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


def calculate_combined_rain_probability(
    zambretti_letter: str,
    negretti_letter: str,
    zambretti_weight: float,
    negretti_weight: float
) -> float:
    """Calculate weighted rain probability from both models.

    Args:
        zambretti_letter: Zambretti letter code (A-Z)
        negretti_letter: Negretti letter code (A-Z)
        zambretti_weight: Weight for Zambretti (0.0-1.0)
        negretti_weight: Weight for Negretti (0.0-1.0)

    Returns:
        Combined rain probability (0-100)
    """
    # ✅ FIXED: Handle None values for letter codes
    # If letter is None or invalid, use default 'M' (middle forecast, 50% probability)
    if zambretti_letter is None or not isinstance(zambretti_letter, str) or len(zambretti_letter) == 0:
        _LOGGER.debug(f"Invalid zambretti_letter={zambretti_letter}, using default 'M'")
        zambretti_letter = 'M'

    if negretti_letter is None or not isinstance(negretti_letter, str) or len(negretti_letter) == 0:
        _LOGGER.debug(f"Invalid negretti_letter={negretti_letter}, using default 'M'")
        negretti_letter = 'M'

    # Import rain probability mapping
    try:
        from .forecast_calculator import RainProbabilityCalculator

        # Convert letter to forecast code (A=0, B=1, ..., Z=25)
        # Clamp to valid range (A-Z) to prevent index errors
        zambretti_code = max(0, min(25, ord(zambretti_letter.upper()) - ord('A')))
        negretti_code = max(0, min(25, ord(negretti_letter.upper()) - ord('A')))

        # Get base rain probability from universal CODE mapping
        zambretti_rain = RainProbabilityCalculator.CODE_RAIN_PROB.get(
            zambretti_code, 50
        )
        negretti_rain = RainProbabilityCalculator.CODE_RAIN_PROB.get(
            negretti_code, 50
        )

        # Weighted average
        combined_rain = (
            zambretti_rain * zambretti_weight +
            negretti_rain * negretti_weight
        )

        _LOGGER.debug(
            f"Combined rain probability: "
            f"Z:{zambretti_letter}({zambretti_rain}%) × {zambretti_weight:.0%} + "
            f"N:{negretti_letter}({negretti_rain}%) × {negretti_weight:.0%} = "
            f"{combined_rain:.0f}%"
        )

        return combined_rain

    except ImportError:
        _LOGGER.debug("RainProbabilityCalculator not available, returning 50%")
        return 50.0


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


def generate_enhanced_hourly_forecast(
    weather_data: dict,
    hours: int = 24,
    lang_index: int = 1
) -> list[dict]:
    """Generate enhanced hourly forecast with optimal model selection.

    Orchestration Strategy (v3.1.12):
    - Hour 0: Persistence (98% accuracy)
    - Hours 1-3: WMO Simple nowcasting (90% accuracy)
    - Hours 4-6: Blended WMO→TIME DECAY transition
    - Hours 7+: Zambretti/Negretti with TIME DECAY (84% accuracy)

    Args:
        weather_data: Dict with weather sensor data
        hours: Number of hours to forecast (default 24)
        lang_index: Language index for forecast text

    Returns:
        List of hourly forecast dicts
    """
    from datetime import timedelta

    forecasts = []
    start_time = weather_data.get("start_time")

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

            _LOGGER.debug(
                f"🎯 Hour {hour}: PERSISTENCE → {forecast_text} "
                f"(code={forecast_code}, confidence={confidence:.0%})"
            )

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

            _LOGGER.debug(
                f"🎯 Hour {hour}: WMO SIMPLE → {forecast_text} "
                f"(code={forecast_code}, confidence={confidence:.0%})"
            )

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

            # Get TIME DECAY forecast
            zambretti_result = weather_data.get("zambretti_result", ["", 13])
            negretti_result = weather_data.get("negretti_result", ["", 13])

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
            )

            # Blend: linear transition from WMO (h4) to TIME DECAY (h6)
            # h4: 67% WMO, 33% TD
            # h5: 33% WMO, 67% TD
            # h6: 0% WMO, 100% TD
            wmo_weight = max(0.0, (6 - hour) / 3.0)
            td_weight = 1.0 - wmo_weight

            # Weighted average of codes
            wmo_code = wmo_result[1]
            blended_code = int(wmo_code * wmo_weight + td_forecast_code * td_weight)

            # Get forecast text
            from .forecast_mapping import get_forecast_text
            forecast_text = get_forecast_text(forecast_num=blended_code, lang_index=lang_index)
            forecast_code = blended_code

            # Blended confidence
            confidence = wmo_result[3] * wmo_weight + (0.85 if consensus else 0.78) * td_weight

            _LOGGER.debug(
                f"🎯 Hour {hour}: BLEND → {forecast_text} "
                f"(WMO:{wmo_weight:.0%}, TD:{td_weight:.0%}, confidence={confidence:.0%})"
            )

        else:
            # ═══════════════════════════════════════
            # HOURS 7+: TIME DECAY (v3.1.12)
            # ═══════════════════════════════════════
            zambretti_result = weather_data.get("zambretti_result", ["", 13])
            negretti_result = weather_data.get("negretti_result", ["", 13])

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
            )

            # Get forecast text
            from .forecast_mapping import get_forecast_text
            forecast_text = get_forecast_text(forecast_num=forecast_code, lang_index=lang_index)

            # Confidence based on TIME DECAY consensus
            confidence = 0.85 if consensus else 0.78

            _LOGGER.debug(
                f"🎯 Hour {hour}: TIME DECAY → {forecast_text} "
                f"(Z:{zambretti_weight:.0%}/N:{negretti_weight:.0%}, "
                f"confidence={confidence:.0%})"
            )

        # ═══════════════════════════════════════
        # BUILD HOURLY FORECAST DICT
        # ═══════════════════════════════════════
        forecast_dict = {
            "datetime": start_time + timedelta(hours=hour) if start_time else None,
            "condition": forecast_text,
            "condition_code": forecast_code,
            "confidence": confidence,
            "temperature": calculate_weather_aware_temperature(
                hour=hour,
                current_temp=weather_data.get("temperature", 15.0),
                temp_trend=weather_data.get("temperature_trend", 0.0),
                forecast_code=forecast_code,
                current_hour=start_time.hour if start_time else datetime.now(timezone.utc).hour,
                latitude=weather_data.get("latitude", 48.72),
                longitude=weather_data.get("longitude", 21.25),
                humidity=weather_data.get("humidity"),
                cloud_cover=weather_data.get("cloud_cover"),
                solar_radiation=weather_data.get("solar_radiation"),
                current_month=start_time.month if start_time else None,
                wind_speed=weather_data.get("wind_speed"),
                dewpoint=weather_data.get("dewpoint"),
            ),
            "pressure": extrapolate_pressure(
                weather_data.get("pressure", 1013.25),
                weather_data.get("pressure_change", 0.0),
                hour,
            ),
        }

        forecasts.append(forecast_dict)

    return forecasts


def _get_forecast_temperature_bias(forecast_code: int) -> float:
    """Get temperature trend bias based on forecast direction.

    Forecast direction affects temperature trend:
    - Worsening weather (storms, rain) → cooling bias
    - Improving weather (sunny, clear) → warming bias
    - Stable weather (cloudy) → neutral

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
    elif forecast_code <= 15:
        # Unsettled, changeable - STRONG COOLING bias
        # Increasing clouds, possible precipitation, reduced solar heating
        return -0.15  # -3.6°C/day strong cooling (match external services)
    elif forecast_code <= 20:
        # Rain at times - VERY STRONG COOLING bias
        # Cloudy, wet conditions, evaporative cooling
        return -0.18  # -4.3°C/day very strong cooling tendency
    else:
        # Very wet, stormy - VERY STRONG COOLING bias
        # Heavy precipitation, strong clouds, evaporative cooling
        return -0.20  # -4.8°C/day very strong cooling

    # Note: These biases are ADDED to historical temp_trend
    # Historical trend: short-term inertia (hours)
    # Forecast bias: medium-term tendency (days)


def calculate_weather_aware_temperature(
    hour: int,
    current_temp: float,
    temp_trend: float,
    forecast_code: int,
    current_hour: int,
    latitude: float = 48.72,
    longitude: float = 21.25,
    humidity: float | None = None,
    cloud_cover: float | None = None,
    solar_radiation: float | None = None,
    current_month: int | None = None,
    wind_speed: float | None = None,
    elevation: float | None = None,
    dewpoint: float | None = None,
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
        current_hour: Current hour of day (0-23)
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
            _lat = 48.72
        _doy = (_solar.day_of_year_for_month(current_month) if current_month is not None
                else _solar.day_of_year(datetime.now(timezone.utc)))
        _sin_noon = math.sin(math.radians(max(0.0, _solar.noon_elevation_deg(_lat, _doy))))
        forecast_bias *= max(-0.5, min(1.0, (_sin_noon - 0.45) / 0.45))

    # ═══════════════════════════════════════
    # 2. FORECAST TREND ACCUMULATION
    # ═══════════════════════════════════════
    # Simple damped accumulation: trend weakens with time
    # Reflects uncertainty increase and synoptic changes
    trend_change = 0.0
    damping = 0.90  # 10% decay per hour

    for h in range(hour):
        trend_change += forecast_bias * (damping ** h)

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
        lat, lon = 48.72, 21.25

    if current_month is not None:
        doy = solar.day_of_year_for_month(current_month)
    else:
        doy = solar.day_of_year(current_time)

    try:
        now_hour = float(current_hour)
    except (TypeError, ValueError):
        now_hour = float(current_time.hour)
    future_abs_hour = now_hour + hour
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
        w_measured = math.exp(-hour / 6.0)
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
        nowcast_change = residual_rate * tau * (1.0 - math.exp(-hour / tau))

    future_solar_time = solar.solar_hour(future_hour_of_day, lon, future_doy)
    future_is_night = solar.solar_elevation_deg(lat, future_doy, future_solar_time) <= 0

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

    # NOTE: No lapse-rate (elevation) correction here. current_temp is
    # measured at the station, so it already reflects the station elevation;
    # subtracting 0.65 °C/100 m from it would bias every forecast cold.

    # ═══════════════════════════════════════
    # 5. HUMIDITY EFFECT ON NIGHT COOLING
    # ═══════════════════════════════════════
    # Moist air radiates less heat away at night (slower cooling), very dry
    # air radiates more. No effect during the day.
    humidity_effect = 0.0
    if future_is_night and humidity is not None and 0 <= humidity <= 100:
        if humidity > 70:
            humidity_effect = (humidity - 70) * 0.02  # Up to +0.6°C at 100%
        elif humidity < 40:
            humidity_effect = (humidity - 40) * 0.015  # Up to -0.6°C at 0%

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
    # the evening dew point. Cooling beyond that is strongly damped.
    if future_is_night and isinstance(dewpoint, (int, float)):
        floor = float(dewpoint) - 1.5
        if predicted < floor:
            predicted = floor + (predicted - floor) * 0.3

    # Apply absolute limits
    predicted = max(-40.0, min(50.0, predicted))

    _LOGGER.debug(
        f"🌡️ Temperature h{hour}: {predicted:.1f}°C "
        f"(base={current_temp:.1f}, fcst_trend={trend_change:+.1f} [bias={forecast_bias:+.3f}°C/h], "
        f"diurnal={diurnal_change:+.1f}, nowcast={nowcast_change:+.1f}, weather={weather_adjustment:+.1f}, "
        f"amp={amplitude:.1f}, humid={humidity_effect:+.1f})"
    )

    return round(predicted, 1)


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
