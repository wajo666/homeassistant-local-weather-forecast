"""Analog forecast: k nearest past situations of this station."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.local_weather_forecast.analog import find_analogs
from custom_components.local_weather_forecast.station_log import HourRecord

BASE = datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc)


def _log(days: int, start: datetime = BASE, p_fn=None, rain_fn=None, temp_fn=None) -> list[HourRecord]:
    p_fn = p_fn or (lambda h: 1010.0 + 0.5 * (h % 24))
    out = []
    for h in range(days * 24):
        p = p_fn(h)
        out.append(HourRecord(
            t=(start + timedelta(hours=h)).isoformat(),
            p=p,
            dp3=None if h < 3 else round(p - p_fn(h - 3), 2),
            temp=temp_fn(h) if temp_fn else None,
            rain_mm=rain_fn(h) if rain_fn else None,
        ))
    return out


def _now(records: list[HourRecord], hours_after_start: int) -> HourRecord:
    return next(r for r in records if r.t == (BASE + timedelta(hours=hours_after_start)).isoformat())


class TestFindAnalogs:
    def test_none_when_short_history(self):
        records = _log(20)
        assert find_analogs(records, records[-1]) is None

    def test_identical_situation_predicts_its_future(self):
        # pressure rises 0.5 hPa/h from midnight: at 06:00 the next 6 h bring +3 hPa
        records = _log(60)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        result = find_analogs(records, now)
        assert result is not None
        assert result.n == 30
        assert result.pressure_delta[6] == pytest.approx(3.0, abs=0.01)
        assert result.pressure_delta[3] == pytest.approx(1.5, abs=0.01)

    def test_temperature_delta_from_analogs(self):
        records = _log(60, temp_fn=lambda h: 5.0 + (h % 24) * 0.5)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5, temp=8.0)
        result = find_analogs(records, now)
        assert result.temp_delta[3] == pytest.approx(1.5, abs=0.01)

    def test_rain_none_without_rain_data(self):
        records = _log(60)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now).rain_prob is None

    def test_rain_probability_is_share_of_wet_analogs(self):
        # every second day it rains 10:00-11:00 (the log flags it at 11:00):
        # for the 06:00 analogs that is the forecast hour at lead 4
        records = _log(60, rain_fn=lambda h: 1.0 if (h // 24) % 2 == 0 and h % 24 == 11 else 0.0)
        now = HourRecord(t=(BASE + timedelta(days=60, hours=6)).isoformat(), p=1013.0, dp3=1.5)
        result = find_analogs(records, now)
        assert set(result.rain_prob) == set(range(1, 25))
        assert result.rain_prob[3] == pytest.approx(0.0, abs=0.01)
        assert result.rain_prob[5] == pytest.approx(0.0, abs=0.01)
        assert 30.0 <= result.rain_prob[4] <= 70.0

    def test_season_window_wraps_new_year(self):
        december = datetime(2025, 12, 1, tzinfo=timezone.utc)
        records = _log(31, start=december)
        now = HourRecord(t=datetime(2026, 1, 5, 6, tzinfo=timezone.utc).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now) is not None

    def test_out_of_season_history_gives_none(self):
        july = datetime(2026, 7, 1, tzinfo=timezone.utc)
        records = _log(40, start=july)
        now = HourRecord(t=datetime(2027, 1, 5, 6, tzinfo=timezone.utc).isoformat(), p=1013.0, dp3=1.5)
        assert find_analogs(records, now) is None


class TestInterpolateLead:
    def test_linear_between_leads_from_zero(self):
        from custom_components.local_weather_forecast.analog import interpolate_lead

        values = {3: 1.5, 6: 3.0, 12: 3.0, 24: 0.0}
        assert interpolate_lead(values, 1.5) == pytest.approx(0.75)
        assert interpolate_lead(values, 4.5) == pytest.approx(2.25)
        assert interpolate_lead(values, 18) == pytest.approx(1.5)
        assert interpolate_lead(values, 0) is None
        assert interpolate_lead(values, 25) is None
        assert interpolate_lead({}, 3) is None
        assert interpolate_lead({3: 1.0}, 6) is None


# ---------------------------------------------------------------------------
# B4: verification of the analog and blending into the forecast
# ---------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402
from unittest.mock import MagicMock, Mock, PropertyMock, patch  # noqa: E402

from custom_components.local_weather_forecast.analog import AnalogForecast  # noqa: E402


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


class TestAnalogWeights:
    def test_weight_zero_until_100_samples(self):
        v = _verifier()
        for _ in range(99):
            v.learn_analog_temp(analog_temp=10.0, model_temp=12.0, actual=10.0)
            v.learn_analog_rain(analog_prob=10.0, model_prob=90.0, rained=False)
        assert v.analog_weights() == (0.0, 0.0)

    def test_weight_half_when_better(self):
        v = _verifier()
        for _ in range(100):
            v.learn_analog_temp(analog_temp=10.0, model_temp=12.0, actual=10.0)
            v.learn_analog_rain(analog_prob=10.0, model_prob=90.0, rained=False)
        assert v.analog_weights() == (0.5, 0.5)

    def test_weight_zero_when_worse(self):
        v = _verifier()
        for _ in range(200):
            v.learn_analog_temp(analog_temp=14.0, model_temp=10.5, actual=10.0)
            v.learn_analog_rain(analog_prob=90.0, model_prob=10.0, rained=False)
        assert v.analog_weights() == (0.0, 0.0)

    def test_rain_and_temperature_judged_separately(self):
        v = _verifier()
        for _ in range(150):
            v.learn_analog_temp(analog_temp=10.0, model_temp=12.0, actual=10.0)
            v.learn_analog_rain(analog_prob=90.0, model_prob=10.0, rained=False)
        assert v.analog_weights() == (0.0, 0.5)

    def test_record_and_verify_pairs(self):
        from datetime import datetime, timezone

        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = datetime(2026, 6, 1, 9, tzinfo=timezone.utc)
        v.record_analog([(target.isoformat(), 3, 12.0, 10.0, 80.0, 20.0)], now=issue)
        assert v.verify_analog(10.0, now=target) == 1
        assert v.verify_analog_rain(target, False) == 1
        summary = v.analog_summary()
        assert summary["temperature_samples"] == 1
        assert summary["rain_samples"] == 1
        assert summary["temperature_mae_analog"] == 0.0
        assert summary["temperature_mae_model"] == 2.0

    def test_rain_not_verified_when_unknown(self):
        from datetime import datetime, timezone

        v = _verifier()
        issue = datetime(2026, 6, 1, 6, tzinfo=timezone.utc)
        target = datetime(2026, 6, 1, 9, tzinfo=timezone.utc)
        v.record_analog([(target.isoformat(), 3, 12.0, 10.0, 80.0, 20.0)], now=issue)
        assert v.verify_analog_rain(target, None) == 0
        assert v.analog_summary()["rain_samples"] == 0


class TestGeneratorBlendsAnalog:
    def _gen(self, forecasts, analog, weights):
        from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator

        g = HourlyForecastGenerator.__new__(HourlyForecastGenerator)
        g.temperature_model = SimpleNamespace(current_temp=10.0)
        g.temperature_correction = None
        g.rain_probability_correction = None
        g.analog = analog
        g.analog_weights = weights
        g.analog_pairs = []
        g._generate_raw = lambda hours, interval: forecasts
        return g

    def _forecasts(self):
        from datetime import datetime, timedelta, timezone

        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        return [
            {"datetime": (hour0 + timedelta(hours=h)).isoformat(), "temperature": 12.0,
             "native_temperature": 12.0, "precipitation_probability": 20}
            for h in range(0, 30)
        ]

    def test_blend_half_weight(self):
        analog = AnalogForecast(n=30, temp_delta={3: 3.0, 6: 3.0, 12: 3.0, 24: 3.0},
                                pressure_delta={}, rain_prob={h: 60.0 for h in range(1, 25)})
        out = self._gen(self._forecasts(), analog, (0.5, 0.5)).generate(30)
        lead3 = out[3]
        assert lead3["temperature"] == 12.5  # (12 + 13) / 2
        assert lead3["native_temperature"] == 12.5
        assert lead3["raw_temperature"] == 12.0
        assert lead3["precipitation_probability"] == 40
        assert lead3["raw_precipitation_probability"] == 20
        # hour 0 and beyond 24 h stay the model's
        assert out[0]["temperature"] == 12.0
        assert out[26]["temperature"] == 12.0

    def test_zero_weight_changes_nothing_but_records_pairs(self):
        analog = AnalogForecast(n=30, temp_delta={3: 3.0, 6: 3.0, 12: 3.0, 24: 3.0},
                                pressure_delta={}, rain_prob=None)
        g = self._gen(self._forecasts(), analog, (0.0, 0.0))
        out = g.generate(30)
        assert all(f["temperature"] == 12.0 for f in out)
        assert all("raw_temperature" not in f for f in out)
        pair = next(p for p in g.analog_pairs if p[1] == 3)
        assert pair[2:] == (12.0, 13.0, 20, None)

    def test_no_analog_no_change(self):
        g = self._gen(self._forecasts(), None, (0.5, 0.5))
        out = g.generate(30)
        assert all(f["temperature"] == 12.0 for f in out)
        assert g.analog_pairs == []


class TestWeatherAnalog:
    def _weather(self, data):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
        w.hass = SimpleNamespace(data={}, config=SimpleNamespace(latitude=48.0, language="en"),
                                 config_entries=SimpleNamespace(async_entries=lambda domain: []))
        w._entry = SimpleNamespace(entry_id="e", data=data, options={})
        w._station_log = None
        w._analog = None
        w._wet_hours = set()
        return w

    async def test_disabled_analog_no_log_writes(self):
        w = self._weather({"enable_analog": False})
        assert w._analog_enabled() is False
        # no station log is created when disabled, so the hourly update writes nothing
        await w._async_update_analog(datetime(2026, 6, 1, 6, tzinfo=timezone.utc), 10.0)
        assert w._station_log is None and w._analog is None
        assert w._analog_attributes() == {"analog_status": "disabled"}

    def test_enabled_by_default(self):
        assert self._weather({})._analog_enabled() is True

    def test_hour_record_from_entity_values(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = self._weather({"rain_rate_sensor": "sensor.r", "wind_speed_sensor": "sensor.ws"})
        with patch.object(LocalWeatherForecastWeather, "native_pressure", new_callable=PropertyMock, return_value=1012.3), \
             patch.object(LocalWeatherForecastWeather, "native_temperature", new_callable=PropertyMock, return_value=11.0), \
             patch.object(LocalWeatherForecastWeather, "humidity", new_callable=PropertyMock, return_value=80.0), \
             patch.object(LocalWeatherForecastWeather, "wind_bearing", new_callable=PropertyMock, return_value=200.0), \
             patch.object(LocalWeatherForecastWeather, "native_wind_speed", new_callable=PropertyMock, return_value=3.0), \
             patch.object(LocalWeatherForecastWeather, "cloud_coverage", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "_rain_sensor_ok", return_value=True), \
             patch.object(LocalWeatherForecastWeather, "_read_float_state", return_value=-1.2):
            w._wet_hours = {datetime(2026, 6, 1, 5, tzinfo=timezone.utc).isoformat()}
            rec = w._station_hour_record(datetime(2026, 6, 1, 6, 2, tzinfo=timezone.utc))
        assert rec.t == datetime(2026, 6, 1, 6, tzinfo=timezone.utc).isoformat()
        assert (rec.p, rec.dp3, rec.temp, rec.rh, rec.wd, rec.ws) == (1012.3, -1.2, 11.0, 80.0, 200.0, 3.0)
        assert rec.rain_mm == 1.0  # it rained in the hour ending now

    def test_hour_record_rain_none_without_sensor(self):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = self._weather({})
        with patch.object(LocalWeatherForecastWeather, "native_pressure", new_callable=PropertyMock, return_value=1012.3), \
             patch.object(LocalWeatherForecastWeather, "native_temperature", new_callable=PropertyMock, return_value=11.0), \
             patch.object(LocalWeatherForecastWeather, "humidity", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "wind_bearing", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "native_wind_speed", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "cloud_coverage", new_callable=PropertyMock, return_value=None), \
             patch.object(LocalWeatherForecastWeather, "_read_float_state", return_value=None):
            rec = w._station_hour_record(datetime(2026, 6, 1, 6, 2, tzinfo=timezone.utc))
        assert rec.rain_mm is None

    def test_attributes_collecting_and_ok(self):
        w = self._weather({})
        w._station_log = SimpleNamespace(days=lambda: 12)
        w._verifier = None
        assert w._analog_attributes()["analog_status"] == "collecting"
        assert w._analog_attributes()["analog_days"] == 12
        w._analog = AnalogForecast(n=30, temp_delta={}, pressure_delta={}, rain_prob=None)
        attrs = w._analog_attributes()
        assert attrs["analog_status"] == "ok"
        assert attrs["analog_rain_weight"] == 0.0
        assert attrs["analog_temperature_weight"] == 0.0


class TestAnalogOptions:
    def test_option_keys_and_defaults(self):
        from custom_components.local_weather_forecast import const

        assert const.CONF_ENABLE_ANALOG == "enable_analog"
        assert const.CONF_ANALOG_HISTORY_IMPORT == "analog_history_import"
        assert const.DEFAULT_ENABLE_ANALOG is True
        assert const.DEFAULT_ANALOG_HISTORY_IMPORT is True

    def test_reload_on_analog_toggle(self):
        from custom_components.local_weather_forecast import RELOAD_KEYS

        assert "enable_analog" in RELOAD_KEYS

    def test_translations_have_labels(self):
        import json
        from pathlib import Path

        root = Path(__file__).parent.parent / "custom_components" / "local_weather_forecast"
        for path in [root / "strings.json", *sorted((root / "translations").glob("*.json"))]:
            data = json.loads(path.read_text(encoding="utf-8"))
            labels = data["options"]["step"]["init"]["data"]
            assert "enable_analog" in labels, path.name
            assert "analog_history_import" in labels, path.name
