"""Fixes from the final review of the analog forecast and rain MOS (3.3.0)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

from custom_components.local_weather_forecast.station_log import HourRecord, StationLog
from custom_components.local_weather_forecast.verification import rain_mos_features

NOW = datetime(2026, 12, 11, 12, 30, tzinfo=timezone.utc)


def _log(stored=None):
    with patch("custom_components.local_weather_forecast.station_log.Store") as store:
        store.return_value.async_delay_save = Mock()
        store.return_value.async_load = AsyncMock(return_value=stored)
        return StationLog(MagicMock(), "e")


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


def _rows(hours, value_fn, key="mean"):
    end = NOW.replace(minute=0)
    return [{"start": (end - timedelta(hours=hours - i)).timestamp(), key: value_fn(i)} for i in range(hours)]


def _patch_stats(result):
    recorder = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda f, *a: f(*a)))
    return (
        patch("custom_components.local_weather_forecast.station_log.get_instance", return_value=recorder),
        patch("custom_components.local_weather_forecast.station_log.statistics_during_period",
              return_value=result),
    )


_HASS = SimpleNamespace(states=SimpleNamespace(get=lambda eid: None))


class TestImportUnits:
    async def test_recorder_converts_units(self):
        """The recorder converts from its own metadata unit; the state may not exist yet."""
        log = _log()
        p1, p2 = _patch_stats({"sensor.p": _rows(3, lambda i: 1013.0)})
        with p1, p2 as stats:
            await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p"}, now=NOW, pressure_type="relative", elevation=0.0,
            )
        units = stats.call_args[0][5]
        assert units == {"pressure": "hPa", "temperature": "°C", "speed": "m/s"}

    async def test_out_of_range_rows_dropped(self):
        """Unconvertible statistics (e.g. inHg stored without unit class) are not stored."""
        log = _log()
        p1, p2 = _patch_stats({
            "sensor.p": _rows(3, lambda i: [29.9, 1013.0, 1013.5][i]),
            "sensor.t": _rows(3, lambda i: [10.0, 500.0, 11.0][i]),
        })
        with p1, p2:
            n = await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p", "temperature": "sensor.t"},
                now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert n == 2
        assert [r.temp for r in log.records()] == [None, 11.0]

    async def test_import_next_to_newer_live_record_is_fast(self):
        """Older imported rows next to a newer live record: one sort, not one per row."""
        log = _log()
        log.record(HourRecord(t=(NOW + timedelta(hours=1)).replace(minute=0).isoformat(), p=1010.0))
        p1, p2 = _patch_stats({"sensor.p": _rows(6000, lambda i: 1000.0 + (i % 30))})
        start = time.perf_counter()
        with p1, p2:
            n = await log.async_import_statistics(
                _HASS, {"pressure": "sensor.p"}, now=NOW, pressure_type="relative", elevation=0.0,
            )
        assert time.perf_counter() - start < 1.0
        assert n == 6000
        records = log.records()
        assert records == sorted(records, key=lambda r: r.t)
        assert log.get(records[100].t) is records[100]


class TestNaiveTimestamps:
    async def test_naive_stored_records_rejected(self):
        log = _log({"records": [
            ["2026-06-01T00:00:00", 1013.0, None, None, None, None, None, None, None],
            ["2026-06-01T01:00:00+00:00", 1013.0, None, None, None, None, None, None, None],
        ]})
        await log.async_load()
        assert [r.t for r in log.records()] == ["2026-06-01T01:00:00+00:00"]


class TestHourlyCountsHours:
    def test_analog_counts_verified_hours_not_pairs(self):
        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
        pending = [(target.isoformat(), 6, 12.0, 10.0, 80.0, 20.0)]
        for i in range(6):
            v.record_analog(pending, now=issue - timedelta(hours=i))
        assert v.verify_analog(10.0, now=target) == 6
        assert v.verify_analog_rain(target, False) == 6
        summary = v.analog_summary()
        assert summary["temperature_samples"] == 1
        assert summary["rain_samples"] == 1

    def test_mos_counts_verified_hours_not_entries(self):
        v = _verifier()
        target = datetime(2026, 6, 2, 12, tzinfo=timezone.utc)
        for lead in range(13, 25):
            v.record("enhanced", [{"datetime": target.isoformat(), "temperature": 15.0,
                                   "precipitation_probability": 40}],
                     now=target - timedelta(hours=lead), mos_inputs={"dp3": -2.0})
        v.learn_rain("enhanced", target, True)
        assert v.rain_mos_summary("enhanced")["samples"] == 1


class TestMosPrecision:
    def test_tiny_updates_are_not_rounded_away(self):
        v = _verifier()
        features = rain_mos_features(50.0, 0.0003, None, None, None, None, None)  # dp3/3 = 1e-4
        v.learn_rain_mos(3, features, True, baseline_prob=50.0)
        stat = v._model("enhanced")["mos"]["1-3"]
        assert stat["w"][2] != 0.0


class TestAnalogGuard:
    def _weather(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
        w.hass = SimpleNamespace(data={}, config=SimpleNamespace(latitude=48.0, language="en"),
                                 config_entries=SimpleNamespace(async_entries=lambda domain: []))
        w._entry = SimpleNamespace(entry_id="e", data={}, options={})
        w._verifier = Mock()
        w._verifier.verify.return_value = 0
        w._analog = "stale"
        return w

    async def test_analog_error_does_not_stop_learning(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = self._weather()
        gen = SimpleNamespace(analog_pairs=[])
        with patch.object(LocalWeatherForecastWeather, "native_temperature", new_callable=PropertyMock, return_value=10.0), \
             patch.object(LocalWeatherForecastWeather, "_async_refresh_station_climate", AsyncMock()), \
             patch.object(LocalWeatherForecastWeather, "_learn_from_station", Mock()), \
             patch.object(LocalWeatherForecastWeather, "_async_update_analog", AsyncMock(side_effect=TypeError("boom"))), \
             patch.object(LocalWeatherForecastWeather, "_generate_hourly_with_generator", return_value=([{"x": 1}], gen)), \
             patch.object(LocalWeatherForecastWeather, "_mos_inputs", return_value=None):
            await w._async_hourly_verification()
        w._verifier.record.assert_called_once()
        assert w._analog is None


class TestAnalogAfterStart:
    async def test_analog_ready_right_after_start(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = TestAnalogGuard._weather(None)
        w._analog = None
        rec = HourRecord(t=NOW.replace(minute=0).isoformat(), p=1013.0)
        w._station_log = SimpleNamespace(records=lambda: ["r"])
        w.hass.async_add_executor_job = AsyncMock(return_value="analog")
        with patch.object(LocalWeatherForecastWeather, "_station_hour_record", return_value=rec):
            await w._async_initial_analog(NOW)
        assert w._analog == "analog"
        w.hass.async_add_executor_job.assert_awaited_once()


# ---------------------------------------------------------------------------
# Deferred minors of the 3.3.0 review
# ---------------------------------------------------------------------------


class TestStoreOffLoop:
    def test_store_serializes_outside_event_loop(self):
        with patch("custom_components.local_weather_forecast.station_log.Store") as store:
            StationLog(MagicMock(), "e")
        assert store.call_args.kwargs.get("serialize_in_event_loop") is False

    def test_saved_data_is_a_snapshot(self):
        """The data function runs in a worker thread: later records must not leak in."""
        log = _log()
        log.record(HourRecord(t=NOW.replace(minute=0).isoformat(), p=1013.0))
        data_func = log._store.async_delay_save.call_args[0][0]
        log.record(HourRecord(t=(NOW + timedelta(hours=1)).replace(minute=0).isoformat(), p=1014.0))
        assert len(data_func()["records"]) == 1


class TestDaysCached:
    def test_days_is_cheap_and_correct(self):
        from custom_components.local_weather_forecast.station_log import MAX_RECORDS

        log = _log()
        base = datetime(2025, 1, 1, tzinfo=timezone.utc)
        log._add_many([HourRecord(t=(base + timedelta(hours=h)).isoformat(), p=1013.0) for h in range(MAX_RECORDS)])
        assert log.days() == MAX_RECORDS // 24
        start = time.perf_counter()
        for _ in range(2000):
            log.days()
        assert time.perf_counter() - start < 0.2
        # trimming the oldest day keeps the count right
        for h in range(24):
            log.record(HourRecord(t=(base + timedelta(hours=MAX_RECORDS + h)).isoformat(), p=1013.0))
        assert log.days() == MAX_RECORDS // 24


class TestAnalogStatsPerModel:
    def test_weights_learned_for_one_model_do_not_carry_over(self):
        v = _verifier()
        for _ in range(150):
            v.learn_analog_temp(analog_temp=10.0, model_temp=12.0, actual=10.0, model="zambretti")
        assert v.analog_weights("zambretti") == (0.0, 0.5)
        assert v.analog_weights("enhanced") == (0.0, 0.0)
        assert v.analog_summary("enhanced")["temperature_samples"] == 0

    def test_pending_pairs_per_model(self):
        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = datetime(2026, 6, 1, 9, tzinfo=timezone.utc)
        v.record_analog([(target.isoformat(), 3, 12.0, 10.0, 80.0, 20.0)], now=issue, model="zambretti")
        assert v.verify_analog(10.0, now=target, model="enhanced") == 0
        assert v.verify_analog(10.0, now=target, model="zambretti") == 1


class TestHourlyOrderEndToEnd:
    """The real hourly sequence: forecasts made at hour H are verified at H+L."""

    async def test_analog_pairs_verified_at_their_hour(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather
        from custom_components.local_weather_forecast import weather as weather_mod

        w = TestAnalogGuard._weather(None)
        w._verifier = _verifier()
        w._entry = SimpleNamespace(entry_id="e", data={"rain_rate_sensor": "sensor.r"}, options={})
        w._station_log = _log()
        w._wet_hours = set()
        w._analog = None
        w.hass.async_add_executor_job = AsyncMock(return_value=None)
        clock = {"now": datetime(2026, 6, 1, 6, 2, tzinfo=timezone.utc)}

        def _generate(_self, hours):
            hour0 = clock["now"].replace(minute=0)
            pairs = [((hour0 + timedelta(hours=lead)).isoformat(), lead, 12.0, 10.0, 80.0, 20.0)
                     for lead in range(1, 25)]
            forecasts = [{"datetime": (hour0 + timedelta(hours=lead)).isoformat(), "temperature": 12.0,
                          "precipitation_probability": 80} for lead in range(1, 25)]
            return forecasts, SimpleNamespace(analog_pairs=pairs)

        with patch.object(weather_mod.dt_util, "utcnow", side_effect=lambda: clock["now"]), \
             patch.object(LocalWeatherForecastWeather, "native_temperature", new_callable=PropertyMock, return_value=10.0), \
             patch.object(LocalWeatherForecastWeather, "native_pressure", new_callable=PropertyMock, return_value=1013.0), \
             patch.object(LocalWeatherForecastWeather, "humidity", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "wind_bearing", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "cloud_coverage", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "_rain_sensor_ok", return_value=True), \
             patch.object(LocalWeatherForecastWeather, "_current_rain_rate", return_value=0.0), \
             patch.object(LocalWeatherForecastWeather, "_read_float_state", return_value=None), \
             patch.object(LocalWeatherForecastWeather, "_async_refresh_station_climate", AsyncMock()), \
             patch.object(LocalWeatherForecastWeather, "_mos_inputs", return_value=None), \
             patch.object(LocalWeatherForecastWeather, "_generate_hourly_with_generator", _generate):
            for _ in range(4):
                await w._async_hourly_verification()
                clock["now"] += timedelta(hours=1)

        summary = w._verifier.analog_summary("enhanced")
        # hours 07, 08, 09 checked (06 had no earlier forecast)
        assert summary["temperature_samples"] == 3
        assert summary["temperature_mae_analog"] == 0.0
        assert summary["temperature_mae_model"] == 2.0
        # rain of hours 06-07 and 07-08 judged at 08:02 and 09:02 (06-07 had no forecast)
        assert summary["rain_samples"] == 2
        assert len(w._station_log.records()) == 4
