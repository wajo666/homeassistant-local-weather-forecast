"""Precipitation type (snow / mixed / rain) from wet-bulb temperature.

One rule for the current condition, the pressure fallback and the
hourly/daily forecasts:
- Tw <= 0.5 °C  -> snow
- 0.5 < Tw < 1.5 °C -> mixed (sleet)
- Tw >= 1.5 °C  -> rain
Without humidity the air is assumed saturated (Tw = T), as it is in
most precipitation.
"""
import pytest

from custom_components.local_weather_forecast.calculations import (
    classify_precipitation_type,
    get_precipitation_type_from_wet_bulb,
)
from custom_components.local_weather_forecast.forecast_mapping import (
    forecast_code_to_condition,
)


class TestWetBulbThresholds:
    def test_boundaries(self):
        assert get_precipitation_type_from_wet_bulb(-3.0) == "snow"
        assert get_precipitation_type_from_wet_bulb(0.5) == "snow"
        assert get_precipitation_type_from_wet_bulb(0.6) == "mixed"
        assert get_precipitation_type_from_wet_bulb(1.4) == "mixed"
        assert get_precipitation_type_from_wet_bulb(1.5) == "rain"
        assert get_precipitation_type_from_wet_bulb(5.0) == "rain"


class TestClassifyPrecipitationType:
    def test_humid_rain_at_three_degrees_is_rain(self):
        """2026-12-11: 2.8 °C, RH 96.5 %, rain gauge active -> it rained (Tw ~2.4 °C)."""
        assert classify_precipitation_type(2.8, 96.5) == "rain"

    def test_saturated_near_zero_is_snow(self):
        assert classify_precipitation_type(0.0, 95.0) == "snow"

    def test_saturated_around_one_degree_is_mixed(self):
        assert classify_precipitation_type(1.2, 98.0) == "mixed"

    def test_dry_air_above_zero_is_snow(self):
        """Evaporative cooling keeps flakes frozen: 3 °C at RH 50 % -> Tw ~ -0.9 °C."""
        assert classify_precipitation_type(3.0, 50.0) == "snow"

    def test_no_humidity_assumes_saturated(self):
        assert classify_precipitation_type(-3.0, None) == "snow"
        assert classify_precipitation_type(1.0, None) == "mixed"
        assert classify_precipitation_type(4.0, None) == "rain"

    def test_invalid_humidity_assumes_saturated(self):
        assert classify_precipitation_type(4.0, 0.0) == "rain"
        assert classify_precipitation_type(4.0, 150.0) == "rain"

    def test_no_temperature(self):
        assert classify_precipitation_type(None, 90.0) is None

    def test_warm_is_rain(self):
        assert classify_precipitation_type(10.0, 90.0) == "rain"


class TestForecastSnowConversion:
    def test_humid_three_degrees_stays_rainy(self):
        result = forecast_code_to_condition(
            18, temperature=2.8, humidity=96.5, is_current_state=False
        )
        assert result == "rainy"

    def test_two_degrees_without_humidity_is_rain(self):
        """Was 'snowy' (T <= 2 °C rule)."""
        result = forecast_code_to_condition(18, temperature=2.0, is_current_state=False)
        assert result == "rainy"

    def test_saturated_one_degree_is_mixed(self):
        result = forecast_code_to_condition(
            18, temperature=1.2, humidity=98.0, is_current_state=False
        )
        assert result == "snowy-rainy"

    def test_pouring_near_zero_is_snowy(self):
        result = forecast_code_to_condition(
            24, temperature=0.0, humidity=95.0, is_current_state=False
        )
        assert result == "snowy"

    def test_current_state_not_converted(self):
        """Current state with rain sensor stays cloudy; the sensor decides precipitation."""
        result = forecast_code_to_condition(
            18, temperature=0.0, humidity=95.0, is_current_state=True, has_rain_sensor=True
        )
        assert result == "cloudy"
