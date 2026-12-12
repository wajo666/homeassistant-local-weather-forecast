"""Advanced Forecast Calculator for Local Weather Forecast.

This module implements sophisticated meteorological forecasting models:
- Pressure trend forecasting with exponential smoothing
- Temperature modeling with diurnal cycle
- Zambretti algorithm for hourly conditions
- Rain probability based on pressure evolution
- Daily aggregation from hourly predictions
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    RAINING_PROBABILITY,
    RAINING_THRESHOLD,
    FORECAST_MODEL_ZAMBRETTI,
    FORECAST_MODEL_NEGRETTI,
    FORECAST_MODEL_ENHANCED,
    FORECAST_MODEL_SAGER,
    PRESSURE_TREND_FALLING,
    PRESSURE_TREND_RISING,
)
from . import solar
from .zambretti import calculate_zambretti_forecast, zambretti_wind_factors
from .combined_model import BAROMETRIC_LEAD_HOURS
from .sager import SAGER_MAX_LEAD_HOURS
from .forecast_mapping import map_forecast_to_condition, forecast_code_to_letter
from .calculations import classify_precipitation_type


class Forecast(TypedDict, total=False):
    """Typed dictionary for forecast data."""
    datetime: str
    condition: str
    temperature: float
    native_temperature: float
    templow: float | None  # Daily low temperature
    native_templow: float | None
    precipitation: float | None
    native_precipitation: float | None
    precipitation_probability: int | None
    is_daytime: bool | None  # Whether forecast is for daytime or nighttime
    # Extended forecast data (added v3.2.0)
    pressure: float | None  # Sea-level pressure in hPa
    native_pressure: float | None  # Native unit pressure
    humidity: float | None  # Relative humidity in % (using float for consistency with round())
    dew_point: float | None  # Dew point in °C
    native_dew_point: float | None  # Native unit dew point
    apparent_temperature: float | None  # Feels-like temperature in °C
    native_apparent_temp: float | None  # Native unit apparent temperature

_LOGGER = logging.getLogger(__name__)


# HA conditions that can be shown as the observed current condition
OBSERVED_CONDITIONS = frozenset({
    "clear-night", "cloudy", "exceptional", "fog", "hail", "lightning",
    "lightning-rainy", "partlycloudy", "pouring", "rainy", "snowy",
    "snowy-rainy", "sunny", "windy", "windy-variant",
})

# Chance of precipitation in the coming hours given the weather observed now
# (general values for any location). The nowcast hours start from this and
# follow the pressure tendency; the offset fades out by hour 6, where the
# barometric forecast takes over.
OBSERVED_RAIN_PROBABILITY = {
    "sunny": 5, "clear-night": 5, "partlycloudy": 15, "windy": 15,
    "cloudy": 30, "windy-variant": 30, "fog": 20,
    "rainy": 90, "snowy": 90, "snowy-rainy": 90, "pouring": 95,
    "lightning-rainy": 95, "lightning": 80, "hail": 95,
}


class PressureModel:
    """Model atmospheric pressure trends with exponential smoothing.

    Uses:
    - Current pressure
    - 3-hour pressure change rate
    - Exponential smoothing to simulate natural pressure evolution
    - Damping factor to prevent unrealistic extremes
    """

    def __init__(
        self,
        current_pressure: float,
        pressure_change_3h: float,
        smoothing_factor: float = 0.3,
        damping_factor: float = 0.95
    ):
        """Initialize pressure model.

        Args:
            current_pressure: Current pressure in hPa
            pressure_change_3h: Pressure change over last 3 hours in hPa
            smoothing_factor: Exponential smoothing (0-1, higher = more responsive)
            damping_factor: Rate decay factor (0-1, closer to 1 = slower decay)
        """
        self.current_pressure = current_pressure
        self.change_rate_3h = pressure_change_3h
        # Dead zone: sub-threshold pressure change = no extrapolation
        # Prevents false -1.2 hPa artifacts from compounding to -5.54 hPa over 24h
        if abs(pressure_change_3h) < abs(PRESSURE_TREND_FALLING):
            self.change_rate_1h = 0.0
        else:
            self.change_rate_1h = pressure_change_3h / 3.0  # Convert to hourly rate
        self.smoothing_factor = smoothing_factor
        self.damping_factor = damping_factor
        # Learned persistence of the tendency at this station
        # ({lead hours: (factor, weight)}, forecast verification); None = default
        self.persistence: dict[int, tuple[float, float]] | None = None

        # Backwards compatibility aliases for old tests
        self.current = current_pressure
        self.change_3h = pressure_change_3h
        self.change_per_hour = self.change_rate_1h

    def predict(self, hours_ahead: int) -> float:
        """Predict pressure N hours ahead.

        Uses exponential smoothing with damping to simulate natural pressure evolution.
        Formula: P(t+h) = P(t) + Σ(rate * damping^i)

        Args:
            hours_ahead: Hours into the future

        Returns:
            Predicted pressure in hPa
        """
        if hours_ahead == 0:
            return self.current_pressure

        total_change = self.change_rate_1h * hours_ahead * self._persistence_factor(hours_ahead)

        # Apply realistic limits to prevent unrealistic forecasts
        # Maximum change: ±20 hPa over 24 hours (scales proportionally)
        # The measured tendency itself may always continue for the first
        # hours (up to 3.1.30 a -4 hPa/3h fall was cut to -2.5 hPa after 3 h);
        # beyond that 20 hPa per 24 h, at most 25 hPa in total.
        max_change = min(25.0, max(20.0 * hours_ahead / 24.0, abs(self.change_rate_1h) * hours_ahead))
        total_change = max(-max_change, min(max_change, total_change))

        predicted = self.current_pressure + total_change

        # Constrain to realistic absolute pressure range (910-1085 hPa)
        # Matches Negretti-Zambra global range for consistency
        predicted = max(910.0, min(1085.0, predicted))

        # Clamp to realistic atmospheric pressure range (910-1085 hPa)
        result = max(910.0, min(1085.0, predicted))


        return result

    def _default_factor(self, hours: float) -> float:
        """Share of a straight continuation kept by the damped trend (≤ 1)."""
        d = self.damping_factor
        n = max(1, int(round(hours)))
        return (1 - d ** n) / ((1 - d) * n) if d < 1 else 1.0

    def _persistence_factor(self, hours: int) -> float:
        """Default damping, blended with the persistence learned at this station."""
        default = self._default_factor(hours)
        learned = self.persistence
        if not learned:
            return default
        # (lead, factor, weight) points, with "trend fully present now" at 0 h
        points = [(0, 1.0, 1.0)] + sorted(
            (lead, f, w) for lead, (f, w) in learned.items()
        )
        lead, factor, weight = points[-1]
        if hours >= lead:
            # beyond the last learned lead the trend keeps fading like the default
            factor *= default / self._default_factor(lead)
        else:
            for (h0, f0, w0), (h1, f1, w1) in zip(points, points[1:]):
                if h0 <= hours <= h1:
                    t = (hours - h0) / (h1 - h0)
                    factor = f0 + t * (f1 - f0)
                    weight = w0 + t * (w1 - w0)
                    break
        return weight * factor + (1 - weight) * default

    def tendency_3h(self, hours_ahead: int) -> float:
        """Predicted 3-hour pressure tendency at hours_ahead (hPa per 3 h).

        The barometric forecasters (Zambretti, Negretti & Zambra) take the
        3-hour tendency, not the change since now: hour 0 is the measured
        tendency, later hours P(h) - P(h-3), with the measured tendency
        standing in for the hours before now.
        """
        if hours_ahead <= 0:
            return self.change_rate_3h
        if hours_ahead >= 3:
            return self.predict(hours_ahead) - self.predict(hours_ahead - 3)
        past_part = self.change_rate_3h * (3 - hours_ahead) / 3.0
        return (self.predict(hours_ahead) - self.current_pressure) + past_part

    def get_trend(self, hours_ahead: int) -> str:
        """Pressure trend ('rising', 'falling', 'steady') from the 3-hour tendency."""
        change = self.tendency_3h(hours_ahead)
        if change >= PRESSURE_TREND_RISING:
            return "rising"
        if change <= PRESSURE_TREND_FALLING:
            return "falling"
        return "steady"


class TemperatureModel:
    """Current temperature inputs for the hourly/daily forecast.

    Holds the measured values the forecast formulas need. The temperature
    curve itself is calculated by combined_model.calculate_weather_aware_temperature
    (solar geometry + forecast code + nowcast); this class used to contain a
    second, unused prediction model (removed in 3.1.28).
    """

    def __init__(
        self,
        current_temp: float,
        change_rate_1h: float,
        diurnal_amplitude: float | None = None,
        trend_damping: float = 0.75,
        solar_radiation: float | None = None,
        cloud_cover: float | None = None,
        humidity: float | None = None,
        wind_speed: float | None = None,
        hass: HomeAssistant | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        hemisphere: str = "north",
        elevation: float | None = None
    ):
        """Initialize temperature inputs.

        Args:
            current_temp: Current temperature in °C
            change_rate_1h: Measured temperature change per hour
            diurnal_amplitude: Ignored (kept for backward compatibility)
            trend_damping: Ignored (kept for backward compatibility)
            solar_radiation: Current solar radiation in W/m²
            cloud_cover: MEASURED cloud cover in % (None if not measured).
                Up to 3.1.27 a missing value was replaced by an estimate from
                humidity (or 50 %), which the forecast then treated as a
                measurement; humid but clear winter nights became "cloudy".
            humidity: Relative humidity in %
            wind_speed: Current wind speed in m/s
            hass: Home Assistant instance for location fallback
            latitude: Station latitude (None = use HA config)
            longitude: Station longitude (None = use HA config)
            hemisphere: "north" or "south"
            elevation: Station elevation in meters (None = use HA config or 0)
        """
        self.current_temp = current_temp
        self.change_rate_1h = change_rate_1h
        self.solar_radiation = solar_radiation
        self.cloud_cover = cloud_cover
        self.humidity = humidity
        self.wind_speed = wind_speed
        self.hemisphere = hemisphere
        self.hass = hass

        if latitude is not None and longitude is not None:
            self.latitude = latitude
            self.longitude = longitude
        elif hass is not None and getattr(hass, "config", None) is not None:
            self.latitude = hass.config.latitude
            self.longitude = hass.config.longitude
        else:
            self.latitude = solar.FALLBACK_LATITUDE
            self.longitude = solar.FALLBACK_LONGITUDE

        if elevation is not None:
            self.elevation = float(elevation)
        else:
            try:
                self.elevation = float(hass.config.elevation) if hass is not None else 0.0
            except (TypeError, ValueError, AttributeError):
                self.elevation = 0.0


class ZambrettiForecaster:
    """Hourly Zambretti forecast calculator.

    Runs Zambretti algorithm for each hour using predicted pressure
    to determine evolving weather conditions.
    """

    def __init__(
        self,
        hass: HomeAssistant | None = None,
        latitude: float = 50.0,
        solar_radiation: float | None = None
    ):
        """Initialize Zambretti forecaster.

        Args:
            hass: Home Assistant instance for sun entity access
            latitude: Location latitude for seasonal adjustment
            solar_radiation: Current solar radiation in W/m² for cloud cover correction
        """
        self.hass = hass
        self.latitude = latitude
        self.solar_radiation = solar_radiation

    def forecast_hour(
        self,
        pressure: float,
        wind_direction: int,
        pressure_change: float,
        wind_speed: float = 0.0,
        hemisphere: str = "north",
    ) -> tuple[str, int, str]:
        """Calculate Zambretti forecast for specific conditions.

        Args:
            pressure: Atmospheric pressure in hPa
            wind_direction: Wind direction in degrees
            pressure_change: Pressure change over 3 hours in hPa
            wind_speed: Wind speed in m/s

        Returns:
            Tuple of (forecast_text, forecast_number, letter_code)
        """
        # Unknown direction (None): no wind correction (speed_fak 0)
        wind_fak, speed_fak = zambretti_wind_factors(wind_direction, wind_speed, hemisphere)
        direction = wind_direction if wind_direction is not None else 0
        wind_data = [wind_fak, direction, get_wind_dir_text(direction), speed_fak]

        # Run Zambretti algorithm
        from .language import get_language_index
        result = calculate_zambretti_forecast(
            p0=pressure,
            pressure_change=pressure_change,
            wind_data=wind_data,
            lang_index=get_language_index(self.hass),
            hemisphere=hemisphere,
        )

        # Result is [forecast_text, forecast_number, letter_code]
        # Convert to typed tuple
        return (str(result[0]), int(result[1]), str(result[2]))


class RainProbabilityCalculator:
    """Calculate rain probability based on pressure evolution and weather conditions.
    
    UNIVERSAL for all forecast models (Zambretti, Negretti, Enhanced).
    Uses forecast code (0-25) which is model-independent.
    """

    # Forecast code (0-25) to precipitation chance: rises with the code from
    # "Settled fine" to "Stormy, much rain". General values for any location:
    # the chance of precipitation the forecast text describes, not tuned to a station
    # Same mapping applies to Zambretti, Negretti, and Enhanced models
    CODE_RAIN_PROB = {
        0: 5, 1: 10, 2: 15, 3: 20, 4: 25, 5: 30,           # 0-5: Settled fine to fairly fine
        6: 35, 7: 40, 8: 45, 9: 50, 10: 50,                # 6-10: Fair weather, possible showers
        11: 55, 12: 55, 13: 60, 14: 60, 15: 65,            # 11-15: Unsettled, changeable
        16: 70, 17: 75, 18: 80, 19: 85, 20: 85,            # 16-20: Rain at times
        21: 90, 22: 90, 23: 95, 24: 95, 25: 95             # 21-25: Very wet, stormy
    }

    @staticmethod
    def calculate(
        current_pressure: float,
        future_pressure: float,
        pressure_trend: str,
        forecast_code: int,
        forecast_letter: str = 'A'  # Deprecated, kept for compatibility
    ) -> int:
        """Calculate rain probability percentage.

        UNIVERSAL calculation for all forecast models (Zambretti/Negretti/Enhanced).
        
        Based on:
        - Forecast code (0-25) - MODEL INDEPENDENT (it already includes the
          pressure level and tendency)

        Args:
            current_pressure: Not used (kept for compatibility)
            future_pressure: Not used (kept for compatibility)
            pressure_trend: Not used (kept for compatibility)
            forecast_code: Universal forecast code (0-25)
            forecast_letter: Letter code (deprecated, for backward compatibility)

        Returns:
            Rain probability 0-100%
        """
        # Base probability from forecast code (0-25)
        # Works for ALL models: Zambretti, Negretti, Enhanced
        base_prob = RainProbabilityCalculator.CODE_RAIN_PROB.get(
            forecast_code,
            50  # Default middle value if code unknown
        )

        # The forecast code already contains the pressure level and the
        # tendency (Zambretti/Negretti formulas). Up to 3.1.30 both were added
        # again here (up to +45 % / -45 %), which pushed most rain codes to
        # 100 % and anticyclone codes to 0 %.
        # Clamp to 0-100
        result = max(0, min(100, base_prob))


        return result


def get_wind_dir_text(wind_direction: int) -> str:
    """Convert wind direction degrees to text.
    
    Args:
        wind_direction: Wind direction in degrees (0-360)
        
    Returns:
        Wind direction text (N, NE, E, SE, S, SW, W, NW)
    """
    if 315 <= wind_direction or wind_direction < 45:
        return "N"
    elif 45 <= wind_direction < 135:
        return "E"
    elif 135 <= wind_direction < 225:
        return "S"
    else:
        return "W"


def _shift_temperature(forecast: dict, shift: float) -> None:
    """Move a forecast hour's temperature by `shift` °C, keeping it consistent.

    Apparent temperature moves with it. The moisture (dew point) stays: the
    relative humidity is recomputed for the new temperature, and when the air
    is cooled below its dew point the dew point follows (saturated, 100 %).
    """
    raw = forecast.get("temperature")
    if raw is None or not shift:
        return
    temp = round(raw + shift, 1)
    forecast["temperature"] = temp
    if "native_temperature" in forecast:
        forecast["native_temperature"] = temp
    for key in ("apparent_temperature", "native_apparent_temp"):
        if forecast.get(key) is not None:
            forecast[key] = round(forecast[key] + shift, 1)
    dew = forecast.get("dew_point")
    if dew is None or forecast.get("humidity") is None:
        return
    dew = min(float(dew), temp)
    forecast["dew_point"] = round(dew, 1)
    forecast["humidity"] = round(relative_humidity(temp, dew), 1)


def relative_humidity(temperature: float, dew_point: float) -> float:
    """Relative humidity (%) from temperature and dew point (Magnus, WMO constants)."""
    def _vapour(t: float) -> float:
        return math.exp(17.62 * t / (243.12 + t))
    return max(0.0, min(100.0, 100.0 * _vapour(dew_point) / _vapour(temperature)))


class HourlyForecastGenerator:
    """Generate hourly weather forecasts using advanced models."""

    def __init__(
        self,
        hass: HomeAssistant,
        pressure_model: PressureModel,
        temperature_model: TemperatureModel,
        zambretti: ZambrettiForecaster,
        wind_direction: int = 0,
        wind_speed: float = 0.0,
        latitude: float | None = None,
        current_rain_rate: float = 0.0,
        forecast_model: str = FORECAST_MODEL_ENHANCED,
        elevation: float = 0.0,
        current_condition: str | None = None,
        longitude: float | None = None
    ):
        """Initialize hourly forecast generator.

        Args:
            hass: Home Assistant instance
            pressure_model: Pressure forecasting model
            temperature_model: Temperature forecasting model
            zambretti: Zambretti forecaster
            wind_direction: Current wind direction in degrees
            wind_speed: Current wind_speed in m/s
            latitude: Location latitude
            current_rain_rate: Current precipitation rate in mm/h
            forecast_model: Which model to use (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI, FORECAST_MODEL_ENHANCED)
            elevation: Elevation in meters above sea level
            current_condition: Current weather condition from weather entity (e.g., 'snowy', 'rainy', 'cloudy')
            longitude: Location longitude (for diurnal temperature model)
        """
        self.hass = hass
        self.pressure_model = pressure_model
        self.temperature_model = temperature_model
        self.zambretti = zambretti
        self.wind_direction = wind_direction
        self.wind_speed = wind_speed
        config = getattr(hass, "config", None)
        if latitude is None:
            latitude = getattr(config, "latitude", None)
        if longitude is None:
            longitude = getattr(config, "longitude", None)
        self.latitude = latitude if isinstance(latitude, (int, float)) else solar.FALLBACK_LATITUDE
        self.current_rain_rate = current_rain_rate
        self.forecast_model = forecast_model
        self.elevation = elevation
        self.current_condition = current_condition
        self.longitude = longitude if isinstance(longitude, (int, float)) else solar.FALLBACK_LONGITUDE
        # Optional callable(lead_hours, target_datetime) -> °C added to forecasts
        self.temperature_correction = None
        # Sager Weathercaster code 0-25 of the current reading (None = no
        # Sager vote); it votes in the Enhanced ensemble for the next 24 h
        self.sager_code: int | None = None
        # Analog forecast (analog.AnalogForecast) and its weights (rain,
        # temperature) in the next 24 h; 0 until it proved smaller errors
        self.analog = None
        self.analog_weights: tuple[float, float] = (0.0, 0.0)
        # (target, lead, model temp, analog temp, model rain %, analog rain %)
        # of the last generate(), for verification of the analog
        self.analog_pairs: list[tuple] = []

    @property
    def current_dewpoint(self) -> float | None:
        """Dew point from the current temperature and humidity (None if unknown)."""
        humidity = getattr(self.temperature_model, "humidity", None)
        temp = getattr(self.temperature_model, "current_temp", None)
        if humidity is None or temp is None:
            return None
        from .calculations import calculate_dewpoint
        try:
            return calculate_dewpoint(float(temp), float(humidity))
        except (TypeError, ValueError):
            return None

    def generate(
        self,
        hours_count: int = 24,
        interval_hours: int = 1
    ) -> list[Forecast]:
        """Generate hourly forecasts, with the learned temperature correction.

        If ``rain_probability_correction`` is set, the general precipitation
        probability is calibrated by the station's verified forecasts (raw
        value kept in ``raw_precipitation_probability``).

        If ``temperature_correction`` is set (forecast verification), each
        hour's temperature is corrected by the station-specific error learned
        for that lead time and hour of day. The uncorrected value is kept in
        ``raw_temperature`` (used for verification, not shown to the user).
        """
        forecasts = self._generate_raw(hours_count, interval_hours)
        correction = getattr(self, "temperature_correction", None)
        rain_correction = getattr(self, "rain_probability_correction", None)
        if forecasts and (correction or rain_correction):
            self._apply_corrections(forecasts, correction, rain_correction)
        self.analog_pairs = []
        if forecasts and getattr(self, "analog", None) is not None:
            self._apply_analog(forecasts)
        if forecasts and (getattr(self, "current_rain_rate", 0.0) or 0.0) > RAINING_THRESHOLD:
            self._apply_rain_now(forecasts)
        return forecasts

    @staticmethod
    def _apply_rain_now(forecasts: list) -> None:
        """It rains now: the current hour's precipitation probability is at least 95 %."""
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for f in forecasts:
            try:
                target = datetime.fromisoformat(f["datetime"])
            except (KeyError, TypeError, ValueError):
                continue
            if target <= hour0:
                prob = f.get("precipitation_probability")
                f["precipitation_probability"] = max(int(prob or 0), RAINING_PROBABILITY)

    def _apply_analog(self, forecasts: list) -> None:
        """Blend the analog forecast into the next 24 h by its proven weights.

        T = (1-w)·T_model + w·(T_now + analog change); rain chance likewise.
        Every pair is kept in analog_pairs, also with weight 0, so the analog
        is verified before it is ever used.
        """
        from .analog import interpolate_lead

        analog = self.analog
        w_rain, w_temp = getattr(self, "analog_weights", (0.0, 0.0))
        now_temp = getattr(self.temperature_model, "current_temp", None)
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for f in forecasts:
            try:
                target = datetime.fromisoformat(f["datetime"])
                lead = round((target - hour0).total_seconds() / 3600)
            except (KeyError, TypeError, ValueError):
                continue
            if not 1 <= lead <= 24:
                continue
            model_t = f.get("temperature")
            delta = interpolate_lead(analog.temp_delta, lead)
            analog_t = round(now_temp + delta, 2) if (now_temp is not None and delta is not None) else None
            model_p = f.get("precipitation_probability")
            analog_p = (analog.rain_prob or {}).get(lead)
            self.analog_pairs.append((target.isoformat(), lead, model_t, analog_t, model_p, analog_p))

            if w_temp and model_t is not None and analog_t is not None:
                blended = round((1 - w_temp) * model_t + w_temp * analog_t, 1)
                f.setdefault("raw_temperature", model_t)
                _shift_temperature(f, blended - model_t)
            if w_rain and model_p is not None and analog_p is not None:
                f.setdefault("raw_precipitation_probability", model_p)
                f["precipitation_probability"] = int(round((1 - w_rain) * model_p + w_rain * analog_p))

    def _apply_corrections(self, forecasts: list, correction, rain_correction) -> None:
        """Learned temperature correction and calibrated rain chance."""
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for f in forecasts:
            try:
                target = datetime.fromisoformat(f["datetime"])
                lead = round((target - hour0).total_seconds() / 3600)
            except (KeyError, TypeError, ValueError):
                continue
            prob = f.get("precipitation_probability")
            if rain_correction and prob is not None and lead >= 1:
                calibrated = rain_correction(lead, prob)
                if calibrated != prob:
                    f["raw_precipitation_probability"] = prob
                    f["precipitation_probability"] = int(round(calibrated))
            if not correction:
                continue
            try:
                corr = correction(lead, target)
            except (TypeError, ValueError):
                continue
            if not corr:
                continue
            raw = f.get("temperature")
            if raw is None:
                continue
            f["raw_temperature"] = raw
            _shift_temperature(f, corr)

    def _hemisphere(self) -> str:
        """Station hemisphere ("north"/"south"), from the temperature model inputs."""
        return getattr(self.temperature_model, "hemisphere", "north") or "north"

    def _wind_data(self) -> list:
        """Wind data for the barometric forecasters: [wind_fak, direction, text, speed_fak]."""
        wind_fak, speed_fak = zambretti_wind_factors(
            self.wind_direction, self.wind_speed, self._hemisphere()
        )
        direction = self.wind_direction if self.wind_direction is not None else 0
        return [wind_fak, direction, get_wind_dir_text(direction), speed_fak]

    def _generate_raw(
        self,
        hours_count: int = 24,
        interval_hours: int = 1
    ) -> list[Forecast]:
        """Generate hourly forecasts (formulas only, no learned correction).

        Args:
            hours_count: Number of hours to forecast
            interval_hours: Interval between forecasts in hours

        Returns:
            List of Forecast objects
        """
        # ═══════════════════════════════════════════════════════════════
        # v3.1.12: Use ENHANCED ORCHESTRATION if ENHANCED model selected
        # ═══════════════════════════════════════════════════════════════
        if self.forecast_model == FORECAST_MODEL_ENHANCED and interval_hours == 1:
            _LOGGER.debug("🎯 Using ENHANCED orchestration: Persistence → WMO Simple → barometric")
            return self._generate_with_orchestration(hours_count)
        
        # ═══════════════════════════════════════════════════════════════
        # LEGACY PATH: Classic Zambretti/Negretti without orchestration
        # ═══════════════════════════════════════════════════════════════
        forecasts = []
        # Align forecast points to full hours; hour 0 is the current hour.
        real_now = datetime.now(timezone.utc)
        now = real_now.replace(minute=0, second=0, microsecond=0)
        rain_calc = RainProbabilityCalculator()
        previous_temp = None  # unrounded, keeps the curve continuous

        for hour_offset in range(0, hours_count + 1, interval_hours):
            future_time = now + timedelta(hours=hour_offset)

            # Predict atmospheric conditions
            future_pressure = self.pressure_model.predict(hour_offset)
            pressure_trend = self.pressure_model.get_trend(hour_offset)
            
            # ═══════════════════════════════════════════════════════════════
            # v3.1.12: Use weather-aware temperature model for ALL models
            # ═══════════════════════════════════════════════════════════════
            # A barometric forecast covers about the next 12 h: the forecast valid
            # at this hour comes from the (predicted) reading 12 h earlier, with
            # its 3-hour tendency
            issue_hour = max(0, hour_offset - BAROMETRIC_LEAD_HOURS)
            issue_pressure = self.pressure_model.predict(issue_hour)
            pressure_change = self.pressure_model.tendency_3h(issue_hour)

            # Get Zambretti forecast for this hour
            zambretti_result = self.zambretti.forecast_hour(
                pressure=issue_pressure,
                wind_direction=self.wind_direction,
                pressure_change=pressure_change,
                wind_speed=self.wind_speed,
                hemisphere=self._hemisphere(),
            )

            zambretti_text, zambretti_num, zambretti_letter = zambretti_result

            # Get Negretti-Zambra forecast if needed
            negretti_letter = None
            negretti_num = None

            if self.forecast_model in (
                FORECAST_MODEL_NEGRETTI, FORECAST_MODEL_ENHANCED, FORECAST_MODEL_SAGER
            ):
                try:
                    from .negretti_zambra import calculate_negretti_zambra_forecast
                    from .language import get_language_index

                    lang_index = get_language_index(self.hass)

                    hemisphere = self._hemisphere()

                    negretti_result = calculate_negretti_zambra_forecast(
                        issue_pressure,
                        pressure_change,
                        self._wind_data(),
                        lang_index,
                        self.elevation,
                        hemisphere
                    )
                    negretti_text, negretti_num, negretti_letter = negretti_result
                except Exception as e:
                    _LOGGER.debug(f"Negretti-Zambra calculation failed: {e}, using Zambretti")
                    negretti_letter = zambretti_letter
                    negretti_num = zambretti_num

            # Select forecast code based on model preference
            if self.forecast_model == FORECAST_MODEL_ZAMBRETTI:
                forecast_letter = zambretti_letter
                forecast_num = zambretti_num
                _LOGGER.debug(f"Using Zambretti forecast: {zambretti_letter}")
            elif self.forecast_model == FORECAST_MODEL_NEGRETTI and negretti_letter:
                forecast_letter = negretti_letter
                forecast_num = negretti_num
                _LOGGER.debug(f"Using Negretti-Zambra forecast: {negretti_letter}")
            elif self.forecast_model == FORECAST_MODEL_SAGER:
                if self.sager_code is not None and hour_offset <= SAGER_MAX_LEAD_HOURS:
                    forecast_num = self.sager_code
                elif negretti_num is not None:
                    # No Sager forecast (warming up / beyond 24 h): Z+N mean
                    from .combined_model import calculate_combined_forecast_with_time

                    forecast_num = calculate_combined_forecast_with_time(
                        zambretti_result=["", zambretti_num],
                        negretti_result=["", negretti_num],
                        current_pressure=issue_pressure,
                        pressure_change=pressure_change,
                        hours_ahead=hour_offset,
                        source=f"HourlyForecast_sager_fallback_h{hour_offset}",
                    )[0]
                else:
                    forecast_num = zambretti_num
                forecast_letter = forecast_code_to_letter(forecast_num)
            else:  # FORECAST_MODEL_ENHANCED - use combined_model.py
                if hour_offset == 0:
                    # ═══════════════════════════════════════
                    # NEW v3.1.12: Use Persistence for hour 0
                    # ═══════════════════════════════════════
                    from .persistence import calculate_persistence_forecast, get_current_condition_code
                    from .language import get_language_index
                    
                    lang_index = get_language_index(self.hass)
                    
                    # Get current dewpoint (estimate if not available)
                    current_dewpoint = self.temperature_model.current_temp - 5.0  # Rough estimate
                    current_humidity = getattr(self, 'current_humidity', None)
                    if current_humidity is not None:
                        # Better estimate using humidity
                        current_dewpoint = self.temperature_model.current_temp - (
                            (100 - current_humidity) / 5.0
                        )
                    
                    # Get current condition code from sensors
                    current_code = get_current_condition_code(
                        temperature=self.temperature_model.current_temp,
                        pressure=self.pressure_model.current_pressure,
                        humidity=getattr(self, 'current_humidity', 70.0),
                        dewpoint=current_dewpoint,
                        weather_condition=self.current_condition
                    )
                    
                    # Calculate Persistence forecast
                    forecast_result = calculate_persistence_forecast(
                        current_condition_code=current_code,
                        lang_index=lang_index,
                        hours_ahead=0
                    )
                    
                    forecast_num = forecast_result[1]
                    
                    forecast_letter = forecast_code_to_letter(forecast_num)
                    
                    _LOGGER.debug(
                        f"🔒 Hour 0: PERSISTENCE → code={forecast_num}, "
                        f"letter={forecast_letter}"
                    )
                    
                elif negretti_letter:
                    # ✅ USE COMBINED MODEL MODULE (Zambretti + Negretti mean)
                    from .combined_model import calculate_combined_forecast_with_time

                    (
                        forecast_num,
                        zambretti_weight,
                        negretti_weight,
                        consensus
                    ) = calculate_combined_forecast_with_time(
                        zambretti_result=["", zambretti_num],  # ✅ SIMPLIFIED: [text, code]
                        negretti_result=["", negretti_num],    # ✅ SIMPLIFIED: [text, code]
                        current_pressure=issue_pressure,
                        pressure_change=pressure_change,
                        hours_ahead=hour_offset,  # horizon (dry-air check)
                        source=f"HourlyForecast_h{hour_offset}",
                        sager_code=(
                            self.sager_code if hour_offset <= SAGER_MAX_LEAD_HOURS else None
                        ),
                    )

                    forecast_letter = forecast_code_to_letter(forecast_num)

                else:
                    # Fallback to Zambretti if Negretti unavailable
                    forecast_letter = zambretti_letter
                    forecast_num = zambretti_num
                    _LOGGER.debug(f"Combined forecast (Zambretti fallback): {zambretti_letter}")

            # ═══════════════════════════════════════════════════════════════
            # v3.1.12: Calculate temperature using weather-aware model
            # NOW available for ALL forecast models (Zambretti/Negretti/Enhanced)
            # ═══════════════════════════════════════════════════════════════
            from .combined_model import continue_temperature

            previous_temp = continue_temperature(
                previous_temp,
                hour_offset,
                interval_hours,
                precise=True,
                current_temp=self.temperature_model.current_temp,
                temp_trend=self.temperature_model.change_rate_1h,
                forecast_code=forecast_num if forecast_num is not None else 13,  # Use selected forecast code
                # Real time of the measurement: the curve starts there, not at
                # the full hour the forecast hours are counted from
                current_hour=real_now.hour + real_now.minute / 60.0,
                latitude=self.latitude,
                longitude=self.longitude,
                humidity=getattr(self.temperature_model, 'humidity', None),
                cloud_cover=getattr(self.temperature_model, 'cloud_cover', None),
                solar_radiation=self.zambretti.solar_radiation if hasattr(self.zambretti, 'solar_radiation') else None,
                wind_speed=self.wind_speed,
                dewpoint=self.current_dewpoint,
            )
            future_temp = round(previous_temp, 1)
            
            _LOGGER.debug(
                f"🌡️ {self.forecast_model} h{hour_offset}: {future_temp:.1f}°C "
                f"(code={forecast_num}, weather-aware)"
            )

            # Determine if it's daytime using sun entity (if available)
            is_night = self._is_night(future_time)
            is_daytime = not is_night

            # ✅ FIX: Hourly forecasts are PREDICTIONS, not current state
            # Logic:
            # - ALL hourly forecasts (0-24h): Show PREDICTED precipitation
            # - Rain sensor is ONLY for weather entity (current state)
            # - Hour 0 is still a FORECAST (what's expected), not current state
            #
            # NOTE: Hourly forecasts use ONLY forecast model (Zambretti/Negretti/Enhanced)
            #       Rain sensor is used ONLY for current weather (weather entity state)
            # For all forecasts, is_current_state should be False to show predicted precipitation
            is_current_state = False

            # ═══════════════════════════════════════════════════════════════
            # HUMIDITY PREDICTION FOR DERIVED PARAMETERS
            # Calculate future humidity for dewpoint, apparent temperature and
            # the precipitation type (wet-bulb) of the condition below
            # NO condition adjustments - trust the barometric models!
            # ═══════════════════════════════════════════════════════════════
            humidity = None  # Default if no humidity data available
            
            if hasattr(self.temperature_model, 'humidity') and self.temperature_model.humidity is not None:
                current_humidity = self.temperature_model.humidity
                current_temp = self.temperature_model.current_temp
                
                # Only proceed if current data is valid
                if 0 <= current_humidity <= 100 and current_temp is not None:
                    # Calculate future humidity based on temperature change (Clausius-Clapeyron)
                    from .calculations import calculate_future_humidity
                    
                    pressure_change = future_pressure - self.pressure_model.current_pressure
                    predicted_humidity = calculate_future_humidity(
                        current_temperature=current_temp,
                        current_humidity=current_humidity,
                        future_temperature=future_temp,
                        pressure_change=pressure_change
                    )
                    
                    # Use predicted humidity if available, otherwise fall back to current
                    humidity = predicted_humidity if predicted_humidity is not None else current_humidity

            # Normal forecast mapping for ALL hours (including hour 0)
            condition = map_forecast_to_condition(
                forecast_letter=forecast_letter,
                forecast_num=forecast_num,
                is_night_func=lambda: is_night,
                temperature=future_temp,
                source=f"HourlyForecast_{self.forecast_model}",
                is_current_state=is_current_state,
                humidity=humidity,
            )

            _LOGGER.debug(
                f"Final condition for {future_time.strftime('%H:%M')}: "
                f"model={self.forecast_model}, letter={forecast_letter}, "
                f"code={forecast_num}, is_current={is_current_state} → {condition}"
            )

            # Calculate rain probability from selected model (Zambretti/Negretti/Enhanced)
            # NOTE: Rain override is NOT applied to forecasts - only to current weather display
            # Forecasts always use model predictions, regardless of current rain
            rain_prob = rain_calc.calculate(
                current_pressure=self.pressure_model.current_pressure,
                future_pressure=future_pressure,
                pressure_trend=pressure_trend,
                forecast_code=forecast_num if forecast_num is not None else 13,
                forecast_letter=forecast_letter
            )

            # ═══════════════════════════════════════════════════════════════
            # ✅ v3.1.15: Rain probability COMPLEMENTS forecast, does not override
            # Scientific basis: WMO (2018) - probability supplements deterministic forecast
            # 
            # Forecast condition from code mapping is AUTHORITATIVE
            # - Code 13 "cloudy" already implies rain possibility (showers)
            # - Code 19 "rainy" means rain is primary condition
            # Rain probability provides additional QUANTITATIVE info but doesn't change icon
            # The Zambretti/Negretti code already captured the weather condition correctly!
            # ═══════════════════════════════════════════════════════════════

            # Barometric models don't predict exact precipitation amounts
            # Only probability and conditions are predicted
            precipitation_amount = None

            # Calculate dew point from predicted temperature and humidity
            dewpoint_temp = None
            if humidity is not None and 0 < humidity <= 100:
                from .calculations import calculate_dewpoint
                dewpoint_temp = calculate_dewpoint(future_temp, humidity)

            # Calculate apparent temperature (feels-like) from predicted conditions
            apparent_temp = None
            if humidity is not None:
                from .calculations import calculate_apparent_temperature
                # Estimate future wind speed (currently use current, could be improved)
                # self.wind_speed is m/s; calculate_apparent_temperature expects km/h
                future_wind_speed = self.wind_speed * 3.6 if self.wind_speed else None
                apparent_temp = calculate_apparent_temperature(
                    future_temp,
                    humidity,
                    future_wind_speed
                )

            # Create forecast entry
            forecast: Forecast = {
                "datetime": future_time.isoformat(),
                "condition": condition,
                "temperature": round(future_temp, 1),
                "native_temperature": round(future_temp, 1),
                "precipitation_probability": rain_prob,
                "precipitation": precipitation_amount,  # Model doesn't predict exact mm
                "native_precipitation": precipitation_amount,
                "is_daytime": is_daytime,
                # ✅ NEW: Additional forecast data
                "pressure": round(future_pressure, 1) if future_pressure else None,
                "native_pressure": round(future_pressure, 1) if future_pressure else None,
                "humidity": round(humidity, 1) if humidity is not None else None,
                "dew_point": round(dewpoint_temp, 1) if dewpoint_temp is not None else None,
                "native_dew_point": round(dewpoint_temp, 1) if dewpoint_temp is not None else None,
                "apparent_temperature": round(apparent_temp, 1) if apparent_temp is not None else None,
                "native_apparent_temp": round(apparent_temp, 1) if apparent_temp is not None else None,
            }

            forecasts.append(forecast)

        _LOGGER.debug(
            f"Generated {len(forecasts)} hourly forecasts "
            f"(interval: {interval_hours}h)"
        )

        return forecasts

    def _is_night(self, check_time: datetime) -> bool:
        """True when the sun is below the horizon at check_time.

        The current hour follows sun.sun; any other time is computed from the
        sun position at the station (works in every time zone and in polar
        day/night, unlike sunrise/sunset of a UTC calendar date).
        """
        if check_time.tzinfo is None:
            check_time = check_time.replace(tzinfo=timezone.utc)
        hass = self.hass
        if hass is not None:
            sun_entity = hass.states.get("sun.sun")
            if sun_entity is not None and abs(
                (check_time - datetime.now(timezone.utc)).total_seconds()
            ) < 60:
                return sun_entity.state == "below_horizon"
        lat, lon = self._coordinates()
        return not solar.is_sun_up(check_time, lat, lon)

    def _coordinates(self) -> tuple[float, float]:
        """Station latitude and longitude (generator, then HA config, then 0/0)."""
        config = getattr(self.hass, "config", None)
        lat = getattr(self, "latitude", None)
        lon = getattr(self, "longitude", None)
        if lat is None:
            lat = getattr(config, "latitude", None)
        if lon is None:
            lon = getattr(config, "longitude", None)
        try:
            return float(lat), float(lon)
        except (TypeError, ValueError):
            return solar.FALLBACK_LATITUDE, solar.FALLBACK_LONGITUDE

    def _barometric_by_hour(
        self, hours_count: int, hemisphere: str, lang_index: int, current: tuple
    ) -> dict[int, tuple[list, list]]:
        """Zambretti/Negretti results per issue hour from the pressure model."""
        from .negretti_zambra import calculate_negretti_zambra_forecast

        results: dict[int, tuple[list, list]] = {
            0: ([current[0][0], current[0][1]], [current[1][0], current[1][1]])
        }
        for issue_hour in range(1, max(0, hours_count - BAROMETRIC_LEAD_HOURS) + 1):
            pressure = self.pressure_model.predict(issue_hour)
            tendency = self.pressure_model.tendency_3h(issue_hour)
            z = self.zambretti.forecast_hour(
                pressure=pressure,
                wind_direction=self.wind_direction,
                pressure_change=tendency,
                wind_speed=self.wind_speed,
                hemisphere=hemisphere,
            )
            try:
                n = calculate_negretti_zambra_forecast(
                    pressure, tendency, self._wind_data(), lang_index,
                    self.elevation, hemisphere,
                )
            except Exception:  # noqa: BLE001 - keep the forecast going
                n = z
            results[issue_hour] = ([z[0], z[1]], [n[0], n[1]])
        return results

    def _generate_with_orchestration(self, hours_count: int) -> list[Forecast]:
        """Generate forecast using ENHANCED orchestration (v3.1.12).
        
        Orchestration Strategy:
        - Hour 0: Persistence (current observed condition)
        - Hours 1-3: WMO Simple nowcast (current condition + pressure tendency)
        - Hours 4-6: Blended WMO → barometric transition
        - Hours 7+: Zambretti/Negretti ensemble (mean)
        
        Args:
            hours_count: Number of hours to forecast
            
        Returns:
            List of Forecast objects
        """
        from .combined_model import generate_enhanced_hourly_forecast
        from .language import get_language_index
        
        # Get language index
        lang_index = get_language_index(self.hass)
        
        hemisphere = self._hemisphere()

        # Get Zambretti and Negretti forecasts for the orchestration
        zambretti_result = self.zambretti.forecast_hour(
            pressure=self.pressure_model.current_pressure,
            wind_direction=self.wind_direction,
            pressure_change=self.pressure_model.change_rate_3h,
            wind_speed=self.wind_speed,
            hemisphere=hemisphere,
        )
        
        # Get Negretti forecast
        negretti_result = ["", 13]  # Default
        try:
            from .negretti_zambra import calculate_negretti_zambra_forecast
            
            negretti_data = calculate_negretti_zambra_forecast(
                p0=self.pressure_model.current_pressure,
                pressure_change=self.pressure_model.change_rate_3h,
                wind_data=self._wind_data(),
                elevation=self.elevation,
                hemisphere=hemisphere,
                lang_index=lang_index
            )
            negretti_result = [negretti_data[0], negretti_data[1]]
        except Exception as e:
            _LOGGER.debug(f"Could not get Negretti forecast: {e}")
        
        # Prepare weather data dict
        # Forecast points are aligned to full hours (like other HA weather
        # integrations); hour 0 is the current hour.
        real_now = datetime.now(timezone.utc)
        weather_data = {
            "start_time": real_now.replace(minute=0, second=0, microsecond=0),
            # Real time of the measurement (UTC hour with minutes)
            "now_hour": real_now.hour + real_now.minute / 60.0,
            "wind_speed": self.wind_speed,
            "temperature": self.temperature_model.current_temp,
            "pressure": self.pressure_model.current_pressure,
            "pressure_change": self.pressure_model.change_rate_3h,  # Use change_rate_3h
            # Real humidity/dew point (None when no humidity sensor). Up to
            # 3.1.27 a missing humidity became 70 % and the dew point was
            # guessed as temperature - 3 °C.
            "humidity": getattr(self.temperature_model, 'humidity', None),
            "dewpoint": self.current_dewpoint,
            "condition": self.current_condition or "unknown",
            "zambretti_result": [zambretti_result[0], zambretti_result[1]],
            "negretti_result": negretti_result,
            "sager_code": self.sager_code,
            # Barometric forecasts from the extrapolated pressure (issue hour →
            # (Zambretti, Negretti)) and the pressure curve of the same model
            "barometric_by_hour": self._barometric_by_hour(
                hours_count, hemisphere, lang_index,
                (zambretti_result, negretti_result),
            ),
            "pressure_by_hour": {
                h: self.pressure_model.predict(h) for h in range(hours_count + 1)
            },
            "temperature_trend": self.temperature_model.change_rate_1h,  # Use change_rate_1h
            "latitude": self.latitude,  # NEW: For sun-based temperature model
            "longitude": self.longitude,  # NEW
            "solar_radiation": self.zambretti.solar_radiation if hasattr(self.zambretti, 'solar_radiation') else None,  # NEW
            "cloud_cover": getattr(self.temperature_model, 'cloud_cover', None),
        }
        
        # Generate forecasts using enhanced orchestration
        # Note: generate_enhanced_hourly_forecast uses range(hours + 1), so pass hours_count - 1
        _LOGGER.debug(f"🎯 Calling generate_enhanced_hourly_forecast with {hours_count} hours")
        hourly_forecasts = generate_enhanced_hourly_forecast(
            weather_data=weather_data,
            hours=hours_count - 1,  # Function generates hours 0 to hours (inclusive)
            lang_index=lang_index
        )
        
        # Convert to Home Assistant Forecast format
        forecasts = []
        rain_calc = RainProbabilityCalculator()
        observed_offset = 0
        observed_prob = OBSERVED_RAIN_PROBABILITY.get(self.current_condition)
        if observed_prob is not None:
            from .persistence import get_current_condition_code
            observed_code = get_current_condition_code(
                temperature=weather_data["temperature"],
                pressure=weather_data["pressure"],
                humidity=weather_data["humidity"],
                dewpoint=weather_data["dewpoint"],
                weather_condition=self.current_condition,
            )
            observed_offset = observed_prob - RainProbabilityCalculator.CODE_RAIN_PROB[observed_code]
        
        for index, forecast_data in enumerate(hourly_forecasts):
            future_time = forecast_data["datetime"]
            condition_code = forecast_data["condition_code"]
            temperature = forecast_data["temperature"]
            pressure = forecast_data["pressure"]
            confidence = forecast_data.get("confidence", 0.85)
            
            # Determine if it's night
            is_night = self._is_night(future_time)
            
            # For forecasts, is_current_state should always be False
            # (we want to show predicted precipitation, not just cloudiness)
            # is_current_state=True is only for weather.entity current condition
            is_current_state = False
            
            forecast_letter = forecast_code_to_letter(condition_code)

            # ═══════════════════════════════════════════════════════════════
            # HUMIDITY PREDICTION FOR DERIVED PARAMETERS
            # Calculate future humidity for dewpoint, apparent temperature and
            # the precipitation type (wet-bulb) of the condition below
            # NO condition adjustments - trust the orchestrated models!
            # ═══════════════════════════════════════════════════════════════
            humidity = None
            
            if hasattr(self.temperature_model, 'humidity') and self.temperature_model.humidity is not None:
                current_humidity = self.temperature_model.humidity
                current_temp = self.temperature_model.current_temp
                
                if 0 <= current_humidity <= 100 and current_temp is not None:
                    # Calculate future humidity based on temperature change (Clausius-Clapeyron)
                    from .calculations import calculate_future_humidity
                    
                    pressure_change = pressure - self.pressure_model.current_pressure
                    predicted_humidity = calculate_future_humidity(
                        current_temperature=current_temp,
                        current_humidity=current_humidity,
                        future_temperature=temperature,
                        pressure_change=pressure_change
                    )
                    
                    # Use predicted humidity if available, otherwise fall back to current
                    humidity = predicted_humidity if predicted_humidity is not None else current_humidity

            condition = map_forecast_to_condition(
                forecast_letter=forecast_letter,
                forecast_num=condition_code,
                is_night_func=lambda: is_night,
                temperature=temperature,
                source=f"Enhanced_orchestration",
                is_current_state=is_current_state,
                humidity=humidity,
            )

            # Hour 0 is the current hour: show the observed condition itself.
            # The persistence code maps it only roughly (pouring → rainy,
            # lightning → pouring), so the round trip changed the icon.
            if index == 0 and self.current_condition in OBSERVED_CONDITIONS:
                condition = self.current_condition
                if condition in ("sunny", "clear-night"):
                    condition = "clear-night" if is_night else "sunny"

            # Calculate rain probability
            rain_prob = rain_calc.calculate(
                current_pressure=self.pressure_model.current_pressure,
                future_pressure=pressure,
                pressure_trend="steady",  # Already in forecast
                forecast_code=condition_code,
                forecast_letter=forecast_letter
            )
            # Nowcast hours start from the observed weather: the forecast code
            # of an observed state only says which icon it is, so its chance
            # of rain is replaced by the observed one, fading out by hour 6.
            if observed_offset and index < 6:
                fade = min(1.0, (6 - index) / 3.0)
                rain_prob = int(round(max(0, min(95, rain_prob + observed_offset * fade))))
            
            # ═══════════════════════════════════════════════════════════════
            # ✅ v3.1.15: Rain probability COMPLEMENTS forecast, does not override
            # Scientific basis: WMO (2018) - probability supplements deterministic forecast
            # 
            # Forecast condition from code mapping is AUTHORITATIVE
            # - "cloudy" (code 13) already implies rain possibility
            # - "partlycloudy" (code 6) implies scattered showers possible
            # Rain_prob provides additional QUANTITATIVE context (e.g., 75%)
            # but DOES NOT change the icon - the icon is already correct!
            # ═══════════════════════════════════════════════════════════════
            
            # Log for transparency
            
            # Calculate dew point from predicted temperature and humidity
            dewpoint_temp = None
            if humidity is not None and 0 < humidity <= 100:
                from .calculations import calculate_dewpoint
                dewpoint_temp = calculate_dewpoint(temperature, humidity)

            # Calculate apparent temperature (feels-like) from predicted conditions
            apparent_temp = None
            if humidity is not None:
                from .calculations import calculate_apparent_temperature
                # Estimate future wind speed (currently use current, could be improved)
                # self.wind_speed is m/s; calculate_apparent_temperature expects km/h
                future_wind_speed = self.wind_speed * 3.6 if self.wind_speed else None
                apparent_temp = calculate_apparent_temperature(
                    temperature,
                    humidity,
                    future_wind_speed
                )

            forecast: Forecast = {
                "datetime": future_time.isoformat(),
                "condition": condition,
                "temperature": round(temperature, 1),
                "native_temperature": round(temperature, 1),
                "precipitation_probability": rain_prob,
                "precipitation": None,
                "native_precipitation": None,
                "is_daytime": not is_night,
                # ✅ NEW: Additional forecast data (same as legacy path)
                "pressure": round(pressure, 1) if pressure else None,
                "native_pressure": round(pressure, 1) if pressure else None,
                "humidity": round(humidity, 1) if humidity is not None else None,
                "dew_point": round(dewpoint_temp, 1) if dewpoint_temp is not None else None,
                "native_dew_point": round(dewpoint_temp, 1) if dewpoint_temp is not None else None,
                "apparent_temperature": round(apparent_temp, 1) if apparent_temp is not None else None,
                "native_apparent_temp": round(apparent_temp, 1) if apparent_temp is not None else None,
            }
            
            forecasts.append(forecast)
        
        _LOGGER.debug(
            f"🎯 Generated {len(forecasts)} forecasts via enhanced orchestration "
            f"(Persistence → WMO Simple → barometric)"
        )
        
        return forecasts


def _local_dt(value: str) -> datetime:
    """Parse an ISO timestamp and convert it to Home Assistant local time.

    Daily aggregation must group hours by the user's local calendar day and
    use local clock hours for "daytime", not UTC.
    """
    return dt_util.as_local(datetime.fromisoformat(value))


def today_extremes(
    rows: list[dict], current: float | None
) -> tuple[float, float] | None:
    """Measured (min, max) of today from recorder statistics rows.

    `rows` are statistics periods since local midnight (keys "min"/"max");
    the current reading covers the period not yet compiled. None when there
    is nothing measured.
    """
    lows = [r["min"] for r in rows if r.get("min") is not None]
    highs = [r["max"] for r in rows if r.get("max") is not None]
    if current is not None:
        lows.append(current)
        highs.append(current)
    if not lows or not highs:
        return None
    return min(lows), max(highs)


class DailyTemperatureSmoother:
    """Smooth the daily high/low of the coming days between recalculations.

    The day+1/day+2 temperatures follow the current temperature, so they
    shift with the hour they are computed at (morning runs come out colder,
    evening runs warmer). Averaging successive forecasts (lagged average
    forecasting, Hoffman & Kalnay 1983) removes that noise: each update moves
    the shown value towards the new forecast by ALPHA per hour, whatever the
    request rate. Today is never smoothed - it is anchored on measurements.
    """

    ALPHA = 0.2          # share of the new forecast taken per hour
    MAX_GAP = timedelta(hours=3)  # longer gap: take the new forecast as is

    def __init__(self) -> None:
        self._state: dict = {}  # local date -> (high, low, time)

    def apply(self, forecasts: list, now: datetime) -> list:
        today = dt_util.as_local(now).date()
        out = []
        for f in forecasts:
            when = f.get("datetime")
            day = _local_dt(when).date() if when else None
            high, low = f.get("temperature"), f.get("templow")
            if day is None or day <= today or high is None or low is None:
                out.append(f)
                continue
            prev = self._state.get(day)
            if prev is not None and timedelta(0) <= now - prev[2] <= self.MAX_GAP:
                hours = (now - prev[2]).total_seconds() / 3600.0
                k = 1.0 - (1.0 - self.ALPHA) ** hours
                high = prev[0] + k * (high - prev[0])
                low = prev[1] + k * (low - prev[1])
            low = min(low, high)
            self._state[day] = (high, low, now)
            out.append({**f, "temperature": round(high, 1), "templow": round(low, 1)})
        self._state = {d: v for d, v in self._state.items() if d > today}
        return out


class DailyForecastGenerator:
    """Generate daily forecasts by aggregating hourly data."""

    # Weight of the station climatology per forecast day (day 0 = today).
    # Pressure-based forecasts lose skill quickly beyond ~24 h; regressing
    # towards the climatological mean keeps days 2-3 realistic.
    CLIMATE_WEIGHTS = {0: 0.0, 1: 0.15, 2: 0.3}
    # Share of the forecast precipitation probability kept per day (the rest
    # comes from climatology)
    RAIN_SKILL = {0: 1.0, 1: 0.85, 2: 0.7}

    def __init__(
        self,
        hourly_generator: HourlyForecastGenerator,
        climatology: tuple[float, float] | None = None,
        wet_day_frequency: float | None = None,
        measured_today: tuple[float, float] | None = None,
    ):
        """Initialize daily forecast generator.

        Args:
            hourly_generator: Hourly forecast generator instance
            climatology: Optional (mean daily max, mean daily min) of the
                station's recent days, used for days 2-3
            measured_today: Optional (min, max) measured since local midnight
                (see today_extremes); replaces the diurnal estimate for the
                hours of today that are already past
        """
        self.hourly_generator = hourly_generator
        self.climatology = climatology
        self.wet_day_frequency = wet_day_frequency
        self.measured_today = measured_today

    def _estimate_daily_extremes(
        self, current_temp: float, current_hour: float, longitude: float,
        month: int, cloud_cover: float | None = None,
        humidity: float | None = None, wind_speed: float | None = None,
        forecast_code: int | None = None,
        latitude: float | None = None, day_of_year: int | None = None,
    ) -> tuple[float, float]:
        """Estimate today's daily min and max using the diurnal cycle model.

        When we only have forward-looking hourly forecasts (from now to midnight),
        past extremes (pre-dawn low, afternoon high) are missed. This method
        'unwinds' the current temperature to estimate what the full-day
        extremes would be based on the diurnal cycle position.

        Args:
            current_temp: Current temperature in °C
            current_hour: Current hour of day in UTC (0-23, fractional)
            longitude: Location longitude (for solar noon calculation)
            month: Current month (1-12) for seasonal amplitude
            cloud_cover: Cloud cover in % (optional, reduces amplitude)

        Returns:
            Tuple of (estimated_min, estimated_max) temperatures
        """
        # Solar-geometry timing (sunrise minimum, afternoon maximum) and the
        # typical range for the sun height, scaled by sky/humidity/wind —
        # the same model as the hourly temperature forecast.
        from . import solar
        from .combined_model import get_diurnal_amplitude_factor

        try:
            lon = float(longitude)
        except (TypeError, ValueError):
            lon = 0.0
        try:
            lat = float(latitude)
        except (TypeError, ValueError):
            lat = solar.FALLBACK_LATITUDE
        doy = solar.day_of_year_for_month(month) if day_of_year is None else day_of_year

        amplitude = solar.typical_diurnal_range(lat, doy) * get_diurnal_amplitude_factor(
            forecast_code=forecast_code,
            cloud_cover=cloud_cover,
            humidity=humidity,
            wind_speed=wind_speed,
        )

        # Current position in diurnal cycle (0 = min, 1 = max)
        current_pos = solar.diurnal_position(current_hour % 24, lat, lon, doy)

        # Diurnal offset at current position: amplitude * (pos - 0.5)
        # At minimum (pos=0): offset = -amplitude/2
        # At maximum (pos=1): offset = +amplitude/2
        # The current temp = base_mean + amplitude * (current_pos - 0.5) + other_factors
        # We can estimate base_mean = current_temp - amplitude * (current_pos - 0.5)
        # Then: estimated_min = base_mean + amplitude * (0 - 0.5) = base_mean - amplitude/2
        #        estimated_max = base_mean + amplitude * (1 - 0.5) = base_mean + amplitude/2
        current_diurnal_offset = amplitude * (current_pos - 0.5)
        base_mean = current_temp - current_diurnal_offset

        estimated_min = round(base_mean - amplitude / 2, 1)
        estimated_max = round(base_mean + amplitude / 2, 1)

        _LOGGER.debug(
            f"📊 Daily extremes estimate: min={estimated_min:.1f}°C, max={estimated_max:.1f}°C "
            f"(current={current_temp:.1f}°C at hour={current_hour:.1f}, "
            f"diurnal_pos={current_pos:.2f}, amplitude={amplitude:.1f}°C)"
        )

        return estimated_min, estimated_max

    def generate(self, days: int = 3) -> list[Forecast]:
        """Generate daily forecasts.

        Args:
            days: Number of days to forecast

        Returns:
            List of daily Forecast objects
        """
        # Generate detailed hourly forecasts
        # ✅ IMPROVED: Use 1-hour intervals for better daily aggregation accuracy
        # Previous 3-hour intervals could miss important weather changes
        total_hours = days * 24
        hourly_forecasts = self.hourly_generator.generate(
            hours_count=total_hours,
            interval_hours=1  # 1-hour intervals for accurate daily aggregation
        )

        if not hourly_forecasts:
            return []

        # Group by day and aggregate
        daily_forecasts = []
        now = datetime.now(timezone.utc)
        local_now = dt_util.as_local(now)

        for day_offset in range(days):
            # Days are local calendar days (not UTC days)
            day_date = (local_now + timedelta(days=day_offset)).date()
            # Daily forecast time = local noon of that day
            day_time = datetime(
                day_date.year, day_date.month, day_date.day, 12, 0, 0,
                tzinfo=local_now.tzinfo,
            )

            # Get hourly forecasts for this day
            day_hours = [
                f for f in hourly_forecasts
                if f.get("datetime") and _local_dt(f["datetime"]).date() == day_date
            ]

            if not day_hours:
                continue

            # Aggregate temperature: use maximum as daily high, minimum as daily low
            temps = [f.get("temperature", 0.0) for f in day_hours]
            daily_temp_max = round(max(temps), 1)
            daily_temp_min = round(min(temps), 1)

            # For today (day_offset=0), forward-only forecasts miss past extremes
            # (pre-dawn low, afternoon high). Use diurnal model to estimate full-day range.
            if day_offset == 0 and self.measured_today is not None:
                # The hours already past were measured: no estimate needed
                daily_temp_min = round(min(daily_temp_min, self.measured_today[0]), 1)
                daily_temp_max = round(max(daily_temp_max, self.measured_today[1]), 1)
            elif day_offset == 0:
                current_temp = self.hourly_generator.temperature_model.current_temp
                longitude = self.hourly_generator.longitude
                cloud_cover = getattr(self.hourly_generator.temperature_model, 'cloud_cover', None)

                estimated_min, estimated_max = self._estimate_daily_extremes(
                    current_temp=current_temp,
                    current_hour=now.hour + now.minute / 60.0,
                    longitude=longitude,
                    month=now.month,
                    cloud_cover=cloud_cover,
                    humidity=getattr(self.hourly_generator.temperature_model, 'humidity', None),
                    wind_speed=self.hourly_generator.wind_speed,
                    latitude=getattr(self.hourly_generator, 'latitude', None),
                    day_of_year=now.timetuple().tm_yday,
                )

                if estimated_min < daily_temp_min:
                    _LOGGER.debug(
                        f"📊 Today temp_low adjusted: {daily_temp_min}°C → {estimated_min}°C "
                        f"(diurnal model estimate)"
                    )
                    daily_temp_min = estimated_min

                if estimated_max > daily_temp_max:
                    _LOGGER.debug(
                        f"📊 Today temp_high adjusted: {daily_temp_max}°C → {estimated_max}°C "
                        f"(diurnal model estimate)"
                    )
                    daily_temp_max = estimated_max

            # ═══════════════════════════════════════════════════════════════
            # ✅ IMPROVED: Weighted condition selection for daily forecast
            # Strategy:
            # 1. Priority-based: Precipitation always wins (rainy > cloudy > clear)
            # 2. Time-weighted: Afternoon (12-16) has 2× weight vs morning/evening
            # 3. Trend-aware: If conditions worsen, use worse condition
            # ═══════════════════════════════════════════════════════════════
            daytime_hours = [
                f for f in day_hours
                if f.get("datetime") and 7 <= _local_dt(f["datetime"]).hour <= 19
            ]
            if daytime_hours:
                # Priority system: precipitation > cloudiness > clear
                # Higher number = worse weather = higher priority
                CONDITION_PRIORITY = {
                    "lightning-rainy": 8,  # Worst: Thunderstorms
                    "pouring": 7,          # Very bad: Heavy rain
                    "rainy": 6,            # Bad: Rain
                    "snowy-rainy": 6,      # Bad: Mixed precipitation
                    "snowy": 6,            # Bad: Snow
                    "hail": 6,             # Bad: Hail
                    "cloudy": 4,           # Moderate: Overcast
                    "fog": 3,              # Moderate: Fog
                    "partlycloudy": 2,     # Good: Partly cloudy
                    "sunny": 1,            # Best: Sunny
                    "clear-night": 1,      # Best: Clear night
                    "windy": 3,            # Moderate: Windy
                    "windy-variant": 4,    # Moderate: Windy with clouds
                    "exceptional": 9,      # Exceptional conditions
                }

                # ✅ STEP 1: Check for ANY precipitation - it takes absolute priority
                precipitation_conditions = ["lightning-rainy", "pouring", "rainy", "snowy-rainy", "snowy", "hail"]
                has_precipitation = [
                    f.get("condition") for f in daytime_hours
                    if f.get("condition") in precipitation_conditions
                ]
                
                if has_precipitation:
                    # Most severe precipitation that lasts at least 2 daytime
                    # hours; a single hour of downpour makes a rainy day, not
                    # a "pouring" day.
                    from collections import Counter
                    counts = Counter(has_precipitation)
                    lasting = [c for c, n in counts.items() if n >= 2]
                    if lasting:
                        daily_condition = max(lasting, key=lambda c: CONDITION_PRIORITY.get(c, 0))
                    elif "lightning-rainy" in counts:
                        daily_condition = "lightning-rainy"
                    else:
                        worst = max(has_precipitation, key=lambda c: CONDITION_PRIORITY.get(c, 0))
                        daily_condition = "rainy" if worst == "pouring" else worst
                    _LOGGER.debug(
                        f"Daily condition (precipitation priority): {daily_condition} "
                        f"(found {len(has_precipitation)} precip hours out of {len(daytime_hours)} daytime)"
                    )
                else:
                    # ✅ STEP 2: Check for WORSENING TREND
                    # If conditions worsen significantly during the day, use worse condition
                    # Compare morning (7-12) vs afternoon (12-19)
                    morning_hours = [
                        f for f in daytime_hours
                        if 7 <= _local_dt(f["datetime"]).hour < 12
                    ]
                    afternoon_hours = [
                        f for f in daytime_hours
                        if 12 <= _local_dt(f["datetime"]).hour <= 19
                    ]
                    
                    trend_adjusted = False
                    if morning_hours and afternoon_hours:
                        # Get worst condition in each period
                        morning_worst = max(
                            [f.get("condition", "sunny") for f in morning_hours],
                            key=lambda c: CONDITION_PRIORITY.get(c, 0)
                        )
                        afternoon_worst = max(
                            [f.get("condition", "sunny") for f in afternoon_hours],
                            key=lambda c: CONDITION_PRIORITY.get(c, 0)
                        )
                        
                        # If afternoon is significantly worse (≥2 priority levels)
                        morning_priority = CONDITION_PRIORITY.get(morning_worst, 0)
                        afternoon_priority = CONDITION_PRIORITY.get(afternoon_worst, 0)
                        
                        if afternoon_priority - morning_priority >= 2:
                            # Worsening trend detected - use afternoon condition
                            daily_condition = afternoon_worst
                            trend_adjusted = True
                            _LOGGER.debug(
                                f"Daily condition (worsening trend): {daily_condition} "
                                f"(morning={morning_worst}[{morning_priority}] → "
                                f"afternoon={afternoon_worst}[{afternoon_priority}])"
                            )
                    
                    if not trend_adjusted:
                        # ✅ STEP 3: No precipitation, no trend - use WEIGHTED voting
                        # Afternoon (12-16) gets 2× weight
                        weighted_conditions = []
                        for f in daytime_hours:
                            hour = _local_dt(f["datetime"]).hour
                            condition = f.get("condition", "cloudy")
                            
                            # Afternoon hours (12-16) have 2× weight
                            weight = 2.0 if 12 <= hour <= 16 else 1.0
                            
                            # Add condition multiple times based on weight
                            weighted_conditions.extend([condition] * int(weight))
                        
                        # Count weighted frequencies
                        from collections import Counter
                        condition_counts = Counter(weighted_conditions)
                        
                        # Find maximum frequency
                        max_count = max(condition_counts.values())
                        
                        # Get all conditions with maximum frequency (potential tie)
                        tied_conditions = [
                            cond for cond, count in condition_counts.items()
                            if count == max_count
                        ]
                        
                        if len(tied_conditions) == 1:
                            # No tie - use the most frequent (weighted)
                            daily_condition = tied_conditions[0]
                            _LOGGER.debug(
                                f"Daily condition (weighted vote): {daily_condition} "
                                f"(weight={max_count} out of {len(weighted_conditions)} weighted)"
                            )
                        else:
                            # Tie detected - select the worst (highest priority)
                            daily_condition = max(
                                tied_conditions,
                                key=lambda c: CONDITION_PRIORITY.get(c, 0)
                            )
                            _LOGGER.debug(
                                f"Daily condition (tie-break): {daily_condition} "
                                f"(tied with {tied_conditions} at weight={max_count}, "
                                f"selected worst with priority={CONDITION_PRIORITY.get(daily_condition, 0)})"
                            )
            else:
                daily_condition = day_hours[len(day_hours) // 2].get("condition", "cloudy")

            # Convert clear-night to sunny for daily forecasts (daily forecasts are always daytime)
            if daily_condition == "clear-night":
                daily_condition = "sunny"

            # ✅ IMPROVED: Weighted rain probability for daily forecast
            # Strategy:
            # 1. Use MAXIMUM probability during daytime hours (most relevant for planning)
            # 2. Alternative: Weighted average with afternoon (12-16) having 2× weight
            # Using maximum is more conservative and useful for planning
            daytime_rain_probs = [
                f.get("precipitation_probability", 0)
                for f in daytime_hours
                if f.get("precipitation_probability") is not None
            ]
            
            if daytime_rain_probs:
                # Use maximum daytime probability (most conservative, best for planning)
                daily_rain_prob = max(daytime_rain_probs)
                _LOGGER.debug(
                    f"Daily rain probability: max={daily_rain_prob}% "
                    f"(from {len(daytime_rain_probs)} daytime hours, "
                    f"avg={sum(daytime_rain_probs)/len(daytime_rain_probs):.0f}%)"
                )
            else:
                # Fallback: use all day hours
                all_rain_probs = [
                    f.get("precipitation_probability", 0)
                    for f in day_hours
                    if f.get("precipitation_probability") is not None
                ]
                daily_rain_prob = max(all_rain_probs) if all_rain_probs else 0

            # Regress days 2-3 towards the station's recent climate
            # Beyond ~24 h a barometric forecast has little skill: the
            # probability is pulled towards the station's share of wet days
            # (learned from the rain sensor), or towards 50 % ("unknown").
            keep = self.RAIN_SKILL.get(day_offset, 0.6)
            if keep < 1.0:
                clim = 50.0 if self.wet_day_frequency is None else 100.0 * self.wet_day_frequency
                daily_rain_prob = int(round(clim + (daily_rain_prob - clim) * keep))

            w_clim = self.CLIMATE_WEIGHTS.get(day_offset, 0.5)
            if self.climatology and w_clim > 0:
                clim_max, clim_min = self.climatology
                daily_temp_max = round((1 - w_clim) * daily_temp_max + w_clim * clim_max, 1)
                daily_temp_min = round((1 - w_clim) * daily_temp_min + w_clim * clim_min, 1)
                if daily_temp_min > daily_temp_max:
                    daily_temp_min, daily_temp_max = daily_temp_max, daily_temp_min

            # SNOW CONVERSION for daily forecasts
            # Precipitation type by wet-bulb (classify_precipitation_type) from the
            # average of high and low and the day's mean predicted humidity
            daily_avg_temp = (daily_temp_max + daily_temp_min) / 2.0
            day_humidities = [
                f["humidity"] for f in day_hours if f.get("humidity") is not None
            ]
            daily_humidity = (
                sum(day_humidities) / len(day_humidities) if day_humidities else None
            )
            if daily_condition in ("rainy", "pouring"):
                precip_type = classify_precipitation_type(daily_avg_temp, daily_humidity)
                new_condition = {"snow": "snowy", "mixed": "snowy-rainy"}.get(precip_type)
                if new_condition:
                    _LOGGER.debug(
                        f"Daily forecast snow conversion: {daily_condition} → {new_condition} "
                        f"(avg_temp={daily_avg_temp:.1f}°C, RH={daily_humidity}, high={daily_temp_max:.1f}, "
                        f"low={daily_temp_min:.1f}, day={day_time.strftime('%Y-%m-%d')})"
                    )
                    daily_condition = new_condition

            # Create daily forecast
            forecast: Forecast = {
                "datetime": day_time.isoformat(),
                "condition": daily_condition,
                "temperature": daily_temp_max,
                "native_temperature": daily_temp_max,
                "templow": daily_temp_min,
                "native_templow": daily_temp_min,
                "precipitation_probability": daily_rain_prob,
                "precipitation": None,  # Not predicted by Zambretti
                "native_precipitation": None,
                "is_daytime": True,  # Daily forecasts always represent daytime
            }

            daily_forecasts.append(forecast)

        _LOGGER.debug(
            f"Aggregated {len(daily_forecasts)} daily forecasts "
            f"from {len(hourly_forecasts)} hourly points"
        )

        return daily_forecasts


class ForecastCalculator:
    """Main facade for forecast calculation.

    This class provides a simple interface to generate forecasts
    using all the advanced models.
    """

    @staticmethod
    def generate_daily_forecast(
        hass: HomeAssistant,
        current_pressure: float,
        current_temp: float,
        pressure_change_3h: float,
        temp_change_1h: float,
        wind_direction: int,
        wind_speed: float,
        latitude: float,
        days: int = 3,
        solar_radiation: float | None = None,
        cloud_cover: float | None = None,
        humidity: float | None = None,
        current_rain_rate: float = 0.0,
        forecast_model: str = FORECAST_MODEL_ENHANCED,
        elevation: float | None = None
    ) -> list[Forecast]:
        """Generate daily forecast.

        Args:
            hass: Home Assistant instance
            current_pressure: Current pressure in hPa
            current_temp: Current temperature in °C
            pressure_change_3h: 3-hour pressure change
            temp_change_1h: 1-hour temperature change
            wind_direction: Wind direction in degrees
            wind_speed: Wind speed in m/s (used for temperature and weather prediction)
            latitude: Location latitude
            days: Number of days to forecast
            solar_radiation: Current solar radiation in W/m² (optional, only works during daylight)
            cloud_cover: Current cloud cover in % (optional)
            humidity: Relative humidity in % (optional, used to estimate cloud cover)
            current_rain_rate: Current rain rate in mm/h (optional)
            forecast_model: Which model to use (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI, FORECAST_MODEL_ENHANCED)

        Returns:
            List of daily Forecast objects
        """
        # Create models
        pressure_model = PressureModel(current_pressure, pressure_change_3h)
        temp_model = TemperatureModel(
            current_temp,
            temp_change_1h,
            hass=hass,
            solar_radiation=solar_radiation,
            cloud_cover=cloud_cover,
            humidity=humidity,
            wind_speed=wind_speed,
            elevation=elevation
        )
        zambretti = ZambrettiForecaster(hass=hass, latitude=latitude)

        # Create generators
        hourly_gen = HourlyForecastGenerator(
            hass,
            pressure_model,
            temp_model,
            zambretti,
            wind_direction,
            wind_speed,
            latitude,
            current_rain_rate,
            forecast_model
        )

        daily_gen = DailyForecastGenerator(hourly_gen)

        return daily_gen.generate(days)

    @staticmethod
    def generate_hourly_forecast(
        hass: HomeAssistant,
        current_pressure: float,
        current_temp: float,
        pressure_change_3h: float,
        temp_change_1h: float,
        wind_direction: int,
        wind_speed: float,
        latitude: float,
        hours: int = 24,
        solar_radiation: float | None = None,
        cloud_cover: float | None = None,
        humidity: float | None = None,
        current_rain_rate: float = 0.0,
        forecast_model: str = FORECAST_MODEL_ENHANCED,
        elevation: float | None = None
    ) -> list[Forecast]:
        """Generate hourly forecast.

        Args:
            hass: Home Assistant instance
            current_pressure: Current pressure in hPa
            current_temp: Current temperature in °C
            pressure_change_3h: 3-hour pressure change
            temp_change_1h: 1-hour temperature change
            wind_direction: Wind direction in degrees
            wind_speed: Wind speed in m/s (used for temperature and weather prediction)
            latitude: Location latitude
            hours: Number of hours to forecast
            solar_radiation: Current solar radiation in W/m² (optional, only works during daylight)
            cloud_cover: Current cloud cover in % (optional)
            humidity: Relative humidity in % (optional, used to estimate cloud cover)
            current_rain_rate: Current rain rate in mm/h (optional)
            forecast_model: Which model to use (FORECAST_MODEL_ZAMBRETTI, FORECAST_MODEL_NEGRETTI, FORECAST_MODEL_ENHANCED)

        Returns:
            List of hourly Forecast objects
        """
        # Create models
        pressure_model = PressureModel(current_pressure, pressure_change_3h)
        temp_model = TemperatureModel(
            current_temp,
            temp_change_1h,
            hass=hass,
            solar_radiation=solar_radiation,
            cloud_cover=cloud_cover,
            humidity=humidity,
            wind_speed=wind_speed,
            elevation=elevation
        )
        zambretti = ZambrettiForecaster(hass=hass, latitude=latitude)

        # Create generator
        hourly_gen = HourlyForecastGenerator(
            hass,
            pressure_model,
            temp_model,
            zambretti,
            wind_direction,
            wind_speed,
            latitude,
            current_rain_rate,
            forecast_model
        )

        return hourly_gen.generate(hours_count=hours, interval_hours=1)

