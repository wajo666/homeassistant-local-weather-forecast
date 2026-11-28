"""Test advanced temperature features: humidity, wind chill, elevation, dynamic cloud cover."""
import pytest
from custom_components.local_weather_forecast.combined_model import (
    calculate_weather_aware_temperature,
)


class TestHumidityEffect:
    """Test humidity effects on temperature perception."""
    
    def test_high_humidity_warming(self):
        """High humidity (>70%) reduces cooling, feels warmer."""
        # 90% humidity should add warming effect
        temp_humid = calculate_weather_aware_temperature(
            hour=6,
            current_temp=20.0,
            temp_trend=0.0,
            forecast_code=10,
            current_hour=12,
            humidity=90.0
        )
        
        # Same conditions, low humidity
        temp_dry = calculate_weather_aware_temperature(
            hour=6,
            current_temp=20.0,
            temp_trend=0.0,
            forecast_code=10,
            current_hour=12,
            humidity=30.0
        )
        
        # High humidity should feel warmer (less cooling)
        assert temp_humid > temp_dry
        print(f"High humidity (90%): {temp_humid:.1f}°C")
        print(f"Low humidity (30%): {temp_dry:.1f}°C")
        print(f"Difference: {temp_humid - temp_dry:+.1f}°C")
    
    def test_low_humidity_cooling(self):
        """Low humidity (<40%) enhances cooling."""
        # Very dry air (20% humidity)
        temp_very_dry = calculate_weather_aware_temperature(
            hour=8,
            current_temp=15.0,
            temp_trend=0.0,
            forecast_code=5,
            current_hour=22,  # Night
            humidity=20.0
        )
        
        # Moderate humidity (50%)
        temp_moderate = calculate_weather_aware_temperature(
            hour=8,
            current_temp=15.0,
            temp_trend=0.0,
            forecast_code=5,
            current_hour=22,  # Night
            humidity=50.0
        )
        
        # Very dry should enhance cooling
        assert temp_very_dry < temp_moderate
        print(f"Very dry (20%): {temp_very_dry:.1f}°C")
        print(f"Moderate (50%): {temp_moderate:.1f}°C")


class TestNoApparentEffectsOnAirTemperature:
    """Wind chill / heat index describe FELT temperature, not air temperature.

    Up to 3.1.27 they were added to the forecast air temperature, which made
    e.g. a -4.4 °C evening forecast -11 °C three hours later. Apparent
    temperature is computed separately (calculate_apparent_temperature).
    """

    def test_wind_does_not_apply_wind_chill(self):
        """Strong wind must not lower the forecast air temperature by wind chill."""
        common = dict(hour=3, current_temp=5.0, temp_trend=0.0,
                      forecast_code=10, current_hour=12)
        temp_windy = calculate_weather_aware_temperature(wind_speed=10.0, **common)
        temp_calm = calculate_weather_aware_temperature(wind_speed=1.0, **common)
        # Only the diurnal-amplitude scaling may differ (small), never wind chill (~-4 °C)
        assert abs(temp_windy - temp_calm) < 1.0

    def test_humidity_does_not_apply_heat_index(self):
        """Hot humid air must not be forecast hotter by the heat index."""
        common = dict(hour=2, current_temp=30.0, temp_trend=0.0,
                      forecast_code=2, current_hour=12, wind_speed=2.0)
        temp_humid = calculate_weather_aware_temperature(humidity=80.0, **common)
        temp_dry = calculate_weather_aware_temperature(humidity=30.0, **common)
        # Heat index at 30 °C / 80 % would add ~+8 °C; only the small
        # humidity term (max ±0.6 °C) may remain
        assert abs(temp_humid - temp_dry) < 1.5


class TestElevationNotSubtracted:
    """The measured temperature already includes the station elevation."""

    def test_elevation_has_no_effect(self):
        common = dict(hour=4, current_temp=20.0, temp_trend=0.0,
                      forecast_code=5, current_hour=12)
        temp_sea = calculate_weather_aware_temperature(elevation=0, **common)
        temp_mountain = calculate_weather_aware_temperature(elevation=1000.0, **common)
        assert temp_mountain == temp_sea

    def test_short_term_evening_forecast_stays_realistic(self):
        """Regression: -4.4 °C, light wind, 314 m, clear evening (code 3).

        3.1.27 returned about -11 °C for +3 h; realistic is a slow decline.
        """
        temp = calculate_weather_aware_temperature(
            hour=3, current_temp=-4.4, temp_trend=-0.32, forecast_code=3,
            current_hour=21, latitude=48.7, longitude=21.25, humidity=77.3,
            solar_radiation=0.0, wind_speed=1.67, elevation=314, current_month=11,
        )
        assert -7.0 < temp < -3.5


class TestDynamicCloudCover:
    """Test dynamic cloud cover feedback."""
    
    def test_cloud_cover_50_percent(self):
        """50% cloud cover should give moderate cooling."""
        from custom_components.local_weather_forecast.combined_model import (
            _get_weather_temperature_adjustment
        )
        
        adj_50 = _get_weather_temperature_adjustment(
            forecast_code=14,  # Unsettled
            future_hour=14,
            solar_radiation=None,
            cloud_cover=50.0
        )
        
        # 50% clouds: -0.015 * 50 = -0.75°C
        assert -0.8 <= adj_50 <= -0.7
        print(f"50% cloud cover: {adj_50:.2f}°C")
    
    def test_cloud_cover_100_percent(self):
        """100% cloud cover should give maximum cooling."""
        from custom_components.local_weather_forecast.combined_model import (
            _get_weather_temperature_adjustment
        )
        
        adj_100 = _get_weather_temperature_adjustment(
            forecast_code=13,  # Cloudy
            future_hour=13,
            solar_radiation=None,
            cloud_cover=100.0
        )
        
        # 100% clouds: -0.015 * 100 = -1.5°C
        assert -1.6 <= adj_100 <= -1.4
        print(f"100% cloud cover: {adj_100:.2f}°C")
    
    def test_cloud_cover_fallback(self):
        """No cloud cover sensor should use default value."""
        from custom_components.local_weather_forecast.combined_model import (
            _get_weather_temperature_adjustment
        )
        
        adj_default = _get_weather_temperature_adjustment(
            forecast_code=14,
            future_hour=12,
            solar_radiation=None,
            cloud_cover=None  # No sensor
        )
        
        # Should use fallback: -0.8°C
        assert adj_default == -0.8
        print(f"No cloud sensor (fallback): {adj_default:.2f}°C")


class TestCombinedEffects:
    """Test multiple effects working together."""
    
    def test_cold_windy_dry_winter(self):
        """Cold, windy, dry winter night: cools, but no wind-chill/elevation offset."""
        temp = calculate_weather_aware_temperature(
            hour=6,
            current_temp=0.0,
            temp_trend=0.0,
            forecast_code=5,  # Clear
            current_hour=22,  # Night
            humidity=30.0,  # Dry → cooling
            wind_speed=8.0,  # windy → mixed boundary layer, smaller amplitude
            elevation=200.0,  # ignored
            current_month=1,
        )

        print(f"Cold windy dry winter: {temp:.1f}°C")
        # Night cooling only: below 0 °C but nowhere near wind-chill values
        assert -4.0 < temp < 0.0

    def test_hot_humid_summer_afternoon(self):
        """Hot humid afternoon: stays near current temperature (no heat index)."""
        temp = calculate_weather_aware_temperature(
            hour=3,
            current_temp=32.0,
            temp_trend=0.0,
            forecast_code=2,  # Sunny
            current_hour=13,  # Afternoon
            humidity=75.0,
            wind_speed=2.0,
            elevation=0.0,
            current_month=7  # July
        )

        print(f"Hot humid summer: {temp:.1f}°C")
        # Air temperature, not "feels like": no +5..10 °C heat index jump
        assert 29.0 < temp < 37.0
