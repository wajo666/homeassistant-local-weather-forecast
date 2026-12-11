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
        assert clear > 1.45
        assert overcast < 0.6
        assert clear > 3 * overcast

    def test_measured_cloud_cover_wins_over_code(self):
        assert get_diurnal_amplitude_factor(forecast_code=1, cloud_cover=100) == pytest.approx(0.6)
        assert get_diurnal_amplitude_factor(forecast_code=20, cloud_cover=0) == pytest.approx(1.4)

    def test_unknown_inputs_neutral(self):
        assert get_diurnal_amplitude_factor() == 1.0

    def test_bounds(self):
        assert 0.4 <= get_diurnal_amplitude_factor(forecast_code=25, humidity=99, wind_speed=20) <= 1.8
        assert 0.4 <= get_diurnal_amplitude_factor(forecast_code=0, humidity=10, wind_speed=0) <= 1.8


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


# ---------------------------------------------------------------------------
# Solar geometry (works for any country / hemisphere)
# ---------------------------------------------------------------------------

class TestSolarGeometry:
    def test_solar_noon_sign(self):
        """East of Greenwich the sun culminates before 12 UTC, west after."""
        from custom_components.local_weather_forecast import solar
        assert 10.2 < solar.solar_noon_utc(21.25, 333) < 10.8   # Košice, late Nov
        assert 16.5 < solar.solar_noon_utc(-74.0, 172) < 17.2   # New York, June

    def test_day_length_hemispheres(self):
        from custom_components.local_weather_forecast import solar
        assert 8.0 < solar.day_length_hours(48.7, 355) < 8.7      # Košice winter solstice
        assert 15.8 < solar.day_length_hours(48.7, 172) < 16.3    # Košice summer solstice
        assert 14.0 < solar.day_length_hours(-33.9, 355) < 14.8   # Sydney in December = summer
        assert abs(solar.day_length_hours(0.0, 80) - 12.0) < 0.2  # equator
        assert solar.day_length_hours(78.0, 172) == 24.0          # polar day
        assert solar.day_length_hours(78.0, 355) == 0.0           # polar night

    def test_diurnal_position_shape(self):
        """Minimum shortly after sunrise, maximum after solar noon, monotonic night cooling."""
        from custom_components.local_weather_forecast import solar
        lat, lon, doy = 48.7, 21.25, 333
        noon = solar.solar_noon_utc(lon, doy)
        day = solar.day_length_hours(lat, doy)
        sunrise = noon - day / 2
        sunset = noon + day / 2
        lag = solar.peak_lag_hours(day)
        t_min = sunrise + solar.MIN_TEMP_LAG_H

        assert solar.diurnal_position(t_min + 0.01, lat, lon, doy) < 0.02
        assert solar.diurnal_position(noon + lag + solar.MIN_TEMP_LAG_H / 2, lat, lon, doy) > 0.99
        night = [solar.diurnal_position((sunset + h) % 24, lat, lon, doy) for h in range(0, 15)]
        assert all(a >= b for a, b in zip(night, night[1:]))
        # Fast early-night cooling: more than half of the drop in the first 6 h
        assert night[0] - night[6] > 0.5 * (night[0] - night[-1])

    def test_typical_range_by_sun_height(self):
        from custom_components.local_weather_forecast import solar
        winter = solar.typical_diurnal_range(48.7, 355)
        summer = solar.typical_diurnal_range(48.7, 172)
        sydney_dec = solar.typical_diurnal_range(-33.9, 355)
        assert 3.5 < winter < 4.5
        assert 6.5 < summer < 7.5
        assert sydney_dec > winter  # southern summer in December

    def test_winter_evening_curve_like_station(self):
        """Clear late-November evening at 48.7° N: max ~12-13 h local, min near sunrise."""
        from custom_components.local_weather_forecast.combined_model import (
            calculate_weather_aware_temperature,
        )
        temps = [
            calculate_weather_aware_temperature(
                hour=h, current_temp=-4.6, temp_trend=0.0, forecast_code=0,
                current_hour=21, latitude=48.7, longitude=21.25, humidity=77,
                wind_speed=1.4, current_month=11,
            )
            for h in range(24)
        ]
        # index h → UTC hour (21 + h) % 24
        utc = [(21 + h) % 24 for h in range(24)]
        t_max_utc = utc[temps.index(max(temps))]
        t_min_utc = utc[temps.index(min(temps))]
        assert 11 <= t_max_utc <= 12          # 12-13 h local (CET)
        assert 5 <= t_min_utc <= 7            # around sunrise (06:05 UTC)
        assert 4.0 < max(temps) - min(temps) < 8.0


# ---------------------------------------------------------------------------
# 3.1.28 round 2: fixes 1-8 and improvements A-E
# ---------------------------------------------------------------------------

class TestApparentTemperatureSteadman:
    def test_cold_light_wind_humid(self):
        """BoM AT at -4.7 °C, 76 %, 5 km/h ≈ -8.6 °C."""
        from custom_components.local_weather_forecast.calculations import calculate_apparent_temperature
        at = calculate_apparent_temperature(-4.7, humidity=76.0, wind_speed=5.0)
        assert at == pytest.approx(-8.6, abs=0.2)

    def test_wind_effect_full_strength(self):
        from custom_components.local_weather_forecast.calculations import calculate_apparent_temperature
        calm = calculate_apparent_temperature(10.0, humidity=60.0, wind_speed=0.0)
        windy = calculate_apparent_temperature(10.0, humidity=60.0, wind_speed=36.0)  # 10 m/s
        assert calm - windy == pytest.approx(7.0, abs=0.1)  # 0.70 °C per m/s


class TestPressureTendencyAndSteps:
    def _sensor(self):
        from custom_components.local_weather_forecast.sensor import LocalForecastPressureChangeSensor
        hass = Mock()
        hass.states = Mock()
        hass.states.get = Mock(return_value=None)
        entry = Mock()
        entry.data = {"pressure_sensor": "sensor.p", "pressure_type": "absolute", "elevation": 300}
        entry.options = {}
        entry.entry_id = "e"
        s = LocalForecastPressureChangeSensor(hass, entry)
        s.async_write_ha_state = Mock()
        return s

    @staticmethod
    def _event(value):
        st = Mock()
        st.state = str(value)
        st.attributes = {"unit_of_measurement": "hPa"}
        ev = Mock()
        ev.data = {"new_state": st}
        return ev

    def test_short_span_scaled_to_3h(self):
        """+1 hPa within 90 minutes = +2 hPa / 3 h."""
        s = self._sensor()
        now = dt_util.utcnow()
        s._history = [(now - timedelta(minutes=90), 980.0)]
        s._handle_pressure_update(self._event(981.0))
        assert s._state == pytest.approx(2.0, abs=0.05)

    def test_confirmed_level_step_is_accepted(self):
        s = self._sensor()
        now = dt_util.utcnow()
        s._history = [(now - timedelta(minutes=30), 1013.0)]
        with patch("custom_components.local_weather_forecast.sensor.dt_util.utcnow") as mock_now:
            for i, v in enumerate((900.0, 900.2, 900.1)):
                mock_now.return_value = now + timedelta(minutes=6 * i)
                s._handle_pressure_update(self._event(v))
        assert s._history[-1][1] == pytest.approx(900.1)
        assert s._state == 0.0

    def test_single_spike_rejected(self):
        s = self._sensor()
        now = dt_util.utcnow()
        s._history = [(now - timedelta(minutes=30), 1013.0)]
        s._handle_pressure_update(self._event(900.0))
        s._handle_pressure_update(self._event(1013.2))
        assert all(abs(p - 1013) < 1 for _, p in s._history)


class TestTemperatureImprovements:
    def _f(self, **kw):
        from custom_components.local_weather_forecast.combined_model import calculate_weather_aware_temperature
        base = dict(current_temp=-4.7, forecast_code=0, current_hour=22, latitude=48.7,
                    longitude=21.25, humidity=76.0, wind_speed=1.4, current_month=11)
        base.update(kw)
        return calculate_weather_aware_temperature(**base)

    def test_falling_trend_cools_first_hours(self):
        assert self._f(hour=2, temp_trend=-1.5) < self._f(hour=2, temp_trend=None) - 1.0

    def test_nowcast_fades(self):
        """The nowcast term saturates (2 h time constant), it does not grow linearly."""
        d6 = self._f(hour=6, temp_trend=-1.5) - self._f(hour=6, temp_trend=None)
        d12 = self._f(hour=12, temp_trend=-1.5) - self._f(hour=12, temp_trend=None)
        assert abs(d12 - d6) < 0.5

    def test_dewpoint_limits_night_cooling(self):
        free = self._f(hour=6, temp_trend=-2.0, dewpoint=None)  # 04 UTC, before sunrise
        limited = self._f(hour=6, temp_trend=-2.0, dewpoint=-5.5)
        assert limited > free
        assert limited > -5.5 - 1.5 - 1.0

    def test_measured_cloud_only_steers_near_hours(self):
        overcast_now = self._f(hour=1, temp_trend=None, cloud_cover=100.0)
        clear_now = self._f(hour=1, temp_trend=None, cloud_cover=0.0)
        far_overcast = self._f(hour=20, temp_trend=None, cloud_cover=100.0)
        far_clear = self._f(hour=20, temp_trend=None, cloud_cover=0.0)
        assert abs(far_overcast - far_clear) < abs(overcast_now - clear_now) + 0.5

    def test_temperature_model_keeps_unknown_cloud_cover(self):
        from custom_components.local_weather_forecast.forecast_calculator import TemperatureModel
        m = TemperatureModel(current_temp=-4.0, change_rate_1h=0.0, humidity=85.0)
        assert m.cloud_cover is None


class TestForecastVerifier:
    def _verifier(self):
        from custom_components.local_weather_forecast.verification import ForecastVerifier
        hass = MagicMock()
        with patch("custom_components.local_weather_forecast.verification.Store") as store:
            store.return_value.async_delay_save = Mock()
            v = ForecastVerifier(hass, "e")
        return v

    def test_learns_and_corrects_bias(self):
        v = self._verifier()
        base = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
        # 14 days: the formulas are always 2 °C too warm 3 h ahead
        for day in range(14):
            issue = base + timedelta(days=day)
            target = issue + timedelta(hours=3)
            v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 5.0}], now=issue)
            v.verify("enhanced", 3.0, now=target + timedelta(minutes=2))
        corr = v.correction("enhanced", 3, base + timedelta(days=20, hours=3))
        assert -2.0 < corr < -1.0          # shrunk towards 0 but clearly negative
        assert v.correction("zambretti", 3, base + timedelta(hours=3)) == 0.0  # per model
        summary = v.summary("enhanced")
        assert summary["samples"] == 14
        assert summary["mean_error"] == pytest.approx(-2.0, abs=0.01)

    def test_records_once_per_hour_and_needs_min_samples(self):
        v = self._verifier()
        now = datetime(2026, 11, 20, 10, 5, tzinfo=timezone.utc)
        fc = [{"datetime": (now.replace(minute=0) + timedelta(hours=1)).isoformat(), "temperature": 1.0}]
        assert v.record("enhanced", fc, now=now) is True
        assert v.record("enhanced", fc, now=now + timedelta(minutes=20)) is False
        assert v.correction("enhanced", 1, now + timedelta(hours=1)) == 0.0

    def test_generator_applies_correction_and_keeps_raw(self):
        from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator
        gen = HourlyForecastGenerator.__new__(HourlyForecastGenerator)
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        raw = [{"datetime": (hour0 + timedelta(hours=h)).isoformat(), "temperature": 1.0,
                "native_temperature": 1.0} for h in range(3)]
        gen._generate_raw = lambda hours_count, interval_hours: [dict(r) for r in raw]
        gen.temperature_correction = lambda lead, target: -0.5 if lead >= 1 else 0.0
        out = gen.generate(2, 1)
        assert out[0]["temperature"] == 1.0 and "raw_temperature" not in out[0]
        assert out[1]["temperature"] == 0.5 and out[1]["raw_temperature"] == 1.0


class TestDailyClimatology:
    def test_days_two_three_pulled_to_station_climate(self):
        from custom_components.local_weather_forecast.forecast_calculator import DailyForecastGenerator
        hourly = MagicMock()
        hourly.temperature_model = Mock(current_temp=0.0, cloud_cover=None, humidity=80.0)
        hourly.longitude = 21.25
        hourly.latitude = 48.7
        hourly.wind_speed = 1.0
        start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        hourly.generate.return_value = [
            {"datetime": (start + timedelta(hours=h)).isoformat(),
             "temperature": -5.0 if (h % 24) < 12 else -1.0,
             "condition": "sunny", "precipitation_probability": 0}
            for h in range(80)
        ]
        plain = DailyForecastGenerator(hourly).generate(3)
        clim = DailyForecastGenerator(hourly, climatology=(4.0, -2.0)).generate(3)
        assert clim[0]["temperature"] == plain[0]["temperature"]          # today unchanged
        assert clim[2]["temperature"] > plain[2]["temperature"]           # pulled up to 4.0
        assert (clim[2]["temperature"] - plain[2]["temperature"]
                > clim[1]["temperature"] - plain[1]["temperature"])
