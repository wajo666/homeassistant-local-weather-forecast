"""Regression tests for the 3.1.28 review fixes.

Covers:
- history fallback converts units (km/h wind read after restart is not m/s)
- diurnal amplitude scales with sky cover / humidity / wind
- hourly pressure follows the 3 h tendency
- daily forecast groups hours by LOCAL calendar day
- hourly forecast points are aligned to full hours
- own entity ids follow renames (entity registry lookup by unique_id)
- throttled updates schedule one trailing update instead of being dropped
- restored naive history timestamps become timezone-aware
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from homeassistant.util import dt as dt_util

from custom_components.local_weather_forecast.combined_model import (
    extrapolate_pressure,
    get_diurnal_amplitude_factor,
)
from custom_components.local_weather_forecast.entity_ids import resolve_entity_id
from custom_components.local_weather_forecast.sensor import (
    LocalWeatherForecastEntity,
    _parse_history_timestamp,
)


def _entry():
    entry = Mock()
    entry.data = {"pressure_sensor": "sensor.p", "wind_speed_sensor": "sensor.wind"}
    entry.options = {}
    entry.entry_id = "entry1"
    return entry


# ---------------------------------------------------------------------------
# History fallback with unit conversion
# ---------------------------------------------------------------------------

class TestHistoryFallbackUnits:
    def test_convert_and_validate_kmh_to_ms(self):
        value = LocalWeatherForecastEntity._convert_and_validate(4.0, "km/h", "wind_speed", "sensor.wind")
        assert value == pytest.approx(1.111, abs=0.01)

    def test_convert_and_validate_rejects_out_of_range(self):
        assert LocalWeatherForecastEntity._convert_and_validate(5000.0, "hPa", "pressure") is None

    @pytest.mark.asyncio
    async def test_historical_wind_value_is_converted(self):
        """After a restart the wind sensor is unavailable; the recorded 4 km/h
        must come back as ~1.1 m/s, not 4 m/s."""
        hass = MagicMock()
        entity = LocalWeatherForecastEntity(hass, _entry())

        recorded = Mock()
        recorded.state = "4"
        recorded.attributes = {"unit_of_measurement": "km/h"}

        registry = MagicMock()
        registry.async_get.return_value = Mock(unit_of_measurement="km/h")
        recorder = MagicMock()
        recorder.async_add_executor_job = AsyncMock(return_value={"sensor.wind": [recorded]})

        with patch("custom_components.local_weather_forecast.sensor.er.async_get", return_value=registry), \
             patch("custom_components.local_weather_forecast.sensor.get_instance", return_value=recorder):
            value = await entity._get_historical_value("sensor.wind", 0.0, "wind_speed")

        assert value == pytest.approx(1.111, abs=0.01)
        # Recorder must be queried with timezone-aware datetimes
        args = recorder.async_add_executor_job.call_args.args
        assert args[2].tzinfo is not None and args[3].tzinfo is not None

    @pytest.mark.asyncio
    async def test_historical_uses_registry_unit_when_state_has_none(self):
        hass = MagicMock()
        entity = LocalWeatherForecastEntity(hass, _entry())
        recorded = Mock()
        recorded.state = "36"
        recorded.attributes = {}
        registry = MagicMock()
        registry.async_get.return_value = Mock(unit_of_measurement="km/h")
        recorder = MagicMock()
        recorder.async_add_executor_job = AsyncMock(return_value={"sensor.wind": [recorded]})
        with patch("custom_components.local_weather_forecast.sensor.er.async_get", return_value=registry), \
             patch("custom_components.local_weather_forecast.sensor.get_instance", return_value=recorder):
            value = await entity._get_historical_value("sensor.wind", 0.0, "wind_speed")
        assert value == pytest.approx(10.0, abs=0.01)


# ---------------------------------------------------------------------------
# Diurnal amplitude factor
# ---------------------------------------------------------------------------

class TestDiurnalAmplitudeFactor:
    def test_clear_calm_larger_than_overcast_windy(self):
        clear = get_diurnal_amplitude_factor(forecast_code=1, humidity=70, wind_speed=1.0)
        overcast = get_diurnal_amplitude_factor(forecast_code=20, humidity=95, wind_speed=8.0)
        assert clear > 1.8
        assert overcast < 0.6
        assert clear > 3 * overcast

    def test_measured_cloud_cover_wins_over_code(self):
        assert get_diurnal_amplitude_factor(forecast_code=1, cloud_cover=100) == pytest.approx(0.6)
        assert get_diurnal_amplitude_factor(forecast_code=20, cloud_cover=0) == pytest.approx(1.8)

    def test_unknown_inputs_neutral(self):
        assert get_diurnal_amplitude_factor() == 1.0

    def test_bounds(self):
        assert 0.4 <= get_diurnal_amplitude_factor(forecast_code=25, humidity=99, wind_speed=20) <= 2.2
        assert 0.4 <= get_diurnal_amplitude_factor(forecast_code=0, humidity=10, wind_speed=0) <= 2.2


# ---------------------------------------------------------------------------
# Pressure extrapolation
# ---------------------------------------------------------------------------

class TestExtrapolatePressure:
    def test_hour_zero_is_current(self):
        assert extrapolate_pressure(1035.9, 0.6, 0) == 1035.9

    def test_rising_trend_rises_and_levels_off(self):
        p1 = extrapolate_pressure(1035.9, 0.6, 1)
        p6 = extrapolate_pressure(1035.9, 0.6, 6)
        p24 = extrapolate_pressure(1035.9, 0.6, 24)
        assert 1035.9 < p1 < p6 < p24
        # damped: total change stays below 10 × hourly rate
        assert p24 - 1035.9 < 0.6 / 3 * 10 + 0.05

    def test_cap(self):
        assert extrapolate_pressure(1000.0, -30.0, 48) >= 985.0

    def test_bad_input(self):
        assert extrapolate_pressure("x", 1.0, 3) == 1013.25
        assert extrapolate_pressure(1010.0, None, 3) == 1010.0


# ---------------------------------------------------------------------------
# Own entity ids follow renames
# ---------------------------------------------------------------------------

class TestResolveEntityId:
    def test_none_hass_returns_default(self):
        assert resolve_entity_id(None, "sensor.local_forecast_pressure") == "sensor.local_forecast_pressure"

    def test_mock_hass_returns_default(self):
        assert resolve_entity_id(MagicMock(), "sensor.local_forecast") == "sensor.local_forecast"

    def test_renamed_sensor_found_by_unique_id(self):
        registry = MagicMock()
        registry.async_get_entity_id.side_effect = (
            lambda domain, platform, uid: "sensor.my_pressure" if uid == "local_forecast_pressure" else None
        )
        with patch("custom_components.local_weather_forecast.entity_ids.er.async_get", return_value=registry):
            assert resolve_entity_id(MagicMock(), "sensor.local_forecast_pressure") == "sensor.my_pressure"
        registry.async_get_entity_id.assert_called_with("sensor", "local_weather_forecast", "local_forecast_pressure")

    def test_renamed_weather_found_by_entry_unique_id(self):
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [Mock(entry_id="abc")]
        registry = MagicMock()
        registry.async_get_entity_id.side_effect = (
            lambda domain, platform, uid: "weather.home" if uid == "abc_weather" else None
        )
        with patch("custom_components.local_weather_forecast.entity_ids.er.async_get", return_value=registry):
            assert resolve_entity_id(hass, "weather.local_weather_forecast_weather") == "weather.home"


# ---------------------------------------------------------------------------
# Throttle keeps the latest value
# ---------------------------------------------------------------------------

class TestTrailingThrottle:
    @pytest.mark.asyncio
    async def test_second_update_within_window_is_scheduled_not_dropped(self):
        hass = MagicMock()
        entity = LocalWeatherForecastEntity(hass, _entry())
        entity.async_write_ha_state = Mock()
        entity.entity_id = "sensor.test"
        update = AsyncMock()

        with patch("custom_components.local_weather_forecast.sensor.async_call_later") as call_later:
            call_later.return_value = Mock()
            await entity._throttled_update(update)       # runs now
            await entity._throttled_update(update)       # within 30 s → trailing
            await entity._throttled_update(update)       # still pending → no 2nd timer

        assert update.await_count == 1
        assert call_later.call_count == 1
        delay = call_later.call_args.args[1]
        assert 0 < delay <= 30

        # Fire the trailing job: the update runs with the latest source values
        trailing = call_later.call_args.args[2]
        entity._last_update_time = dt_util.now() - timedelta(seconds=31)
        await trailing(None)
        assert update.await_count == 2
        assert entity._pending_update_unsub is None


# ---------------------------------------------------------------------------
# Restored history timestamps
# ---------------------------------------------------------------------------

class TestHistoryTimestamps:
    def test_naive_timestamp_becomes_aware_utc(self):
        ts = _parse_history_timestamp("2026-11-28T21:59:24.902927")
        assert ts.tzinfo is not None
        assert ts.utcoffset() == timedelta(0)

    def test_aware_timestamp_kept(self):
        ts = _parse_history_timestamp("2026-11-28T20:59:24+00:00")
        assert ts == datetime(2026, 11, 28, 20, 59, 24, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Hourly alignment and local-day grouping
# ---------------------------------------------------------------------------

class TestForecastTimeHandling:
    def _hourly_generator(self, start_utc):
        from custom_components.local_weather_forecast.forecast_calculator import (
            DailyForecastGenerator,
        )
        hourly = MagicMock()
        hourly.temperature_model = Mock(current_temp=0.0, cloud_cover=None, humidity=80.0)
        hourly.longitude = 21.25
        hourly.wind_speed = 1.0
        # 48 hourly points with UTC timestamps
        hourly.generate.return_value = [
            {
                "datetime": (start_utc + timedelta(hours=h)).isoformat(),
                "temperature": float(h),
                "condition": "sunny",
                "precipitation_probability": 0,
            }
            for h in range(48)
        ]
        return DailyForecastGenerator(hourly)

    def test_daily_groups_by_local_day(self):
        """23:30 UTC is already the next calendar day in UTC+1."""
        tz = dt_util.get_time_zone("Europe/Prague")
        old_tz = dt_util.get_default_time_zone()
        dt_util.set_default_time_zone(tz)
        try:
            # Local 2026-11-28 22:00 = 21:00 UTC
            fake_now = datetime(2026, 11, 28, 21, 0, tzinfo=timezone.utc)
            gen = self._hourly_generator(fake_now)
            with patch("custom_components.local_weather_forecast.forecast_calculator.datetime") as mdt:
                mdt.now.return_value = fake_now
                mdt.fromisoformat = datetime.fromisoformat
                mdt.side_effect = lambda *a, **k: datetime(*a, **k)
                days = gen.generate(days=2)
        finally:
            dt_util.set_default_time_zone(old_tz)

        first = datetime.fromisoformat(days[0]["datetime"])
        second = datetime.fromisoformat(days[1]["datetime"])
        assert first.date().isoformat() == "2026-11-28"
        assert second.date().isoformat() == "2026-11-29"
        assert first.hour == 12 and first.utcoffset() == timedelta(hours=1)
        # Local day 2026-11-28 contains only 21:00 and 22:00 UTC (22:00, 23:00 local):
        # temperatures 0 and 1 → today's raw max 1 (before diurnal adjustment)
        # Local day 2026-11-29 = UTC 23:00 (h=2) … 22:00 (h=25)
        assert days[1]["temperature"] == 25.0
        assert days[1]["templow"] == 2.0
