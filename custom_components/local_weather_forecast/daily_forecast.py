"""Daily forecast: aggregation of the hourly forecast into days.

- DailyForecastGenerator: high/low, condition and rain chance of each local day
- today_extremes: measured high/low of today from the recorder statistics
- DailyTemperatureSmoother: steady high/low for the days after today
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import TYPE_CHECKING

from homeassistant.util import dt as dt_util

from .calculations import classify_precipitation_type

if TYPE_CHECKING:
    from .forecast_calculator import Forecast, HourlyForecastGenerator

_LOGGER = logging.getLogger(__name__)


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
