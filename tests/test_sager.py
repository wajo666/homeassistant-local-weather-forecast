"""Sager Weathercaster: algorithm, table lookup, tracker and integration."""
from __future__ import annotations

from custom_components.local_weather_forecast.sager import (
    sager_direction_index,
    sager_lookup,
    sager_pressure_level,
    sager_pressure_trend,
    sager_sky_level,
    sager_wind_trend,
)
from custom_components.local_weather_forecast.sager_table import SAGER_TABLE


class TestSagerAlgorithm:
    def test_pressure_level_bounds(self):
        assert sager_pressure_level(1030.0) == 1
        assert sager_pressure_level(1013.0) == 3
        assert sager_pressure_level(970.0) == 8

    def test_pressure_trend_bounds(self):
        assert sager_pressure_trend(2.0) == 1
        assert sager_pressure_trend(0.0) == 3
        assert sager_pressure_trend(-2.0) == 5

    def test_wind_trend_across_north_is_steady(self):
        assert sager_wind_trend(350, 20) == 1

    def test_wind_trend_veering_and_backing(self):
        assert sager_wind_trend(180, 270) == 2
        assert sager_wind_trend(270, 180) == 3

    def test_sky_level_sources(self):
        assert sager_sky_level(90, False, "sunny") == (4, "solar")
        assert sager_sky_level(None, True, None) == (5, "rain_sensor")
        assert sager_sky_level(None, False, "clear-night") == (1, "condition")
        assert sager_sky_level(None, False, None) == (None, "none")

    def test_direction_index_temperate_north(self):
        assert sager_direction_index(0, 48.0) == 0  # N
        assert sager_direction_index(225, 48.0) == 5  # SW

    def test_direction_index_tropical_north_starts_south(self):
        assert sager_direction_index(180, 10.0) == 0  # S first in the tropics

    def test_lookup_known_key(self):
        r = sager_lookup(0, 3, 1, 1, 1, calm=False)  # key "A111"
        assert (r.letter, r.velocity, r.wind_from, r.wind_to) == ("C", "U", "8", None)

    def test_lookup_calm_uses_z_row(self):
        r = sager_lookup(None, 1, 3, 3, 2, calm=True)
        assert r is not None
        assert r.letter == SAGER_TABLE["Z332"][0]

    def test_lookup_without_direction_and_not_calm(self):
        assert sager_lookup(None, 1, 3, 3, 2, calm=False) is None

    def test_table_complete(self):
        assert len(SAGER_TABLE) == 4991


class TestSagerMapping:
    def test_every_table_letter_has_code_and_text(self):
        from custom_components.local_weather_forecast.sager import (
            SAGER_LETTER_TO_CODE,
            sager_text,
        )

        letters = {v[0] for v in SAGER_TABLE.values()}
        for letter in letters:
            assert letter in SAGER_LETTER_TO_CODE
            for lang in range(5):
                assert sager_text(letter, lang)

    def test_mapping_monotonic_examples(self):
        from custom_components.local_weather_forecast.sager import SAGER_LETTER_TO_CODE

        assert SAGER_LETTER_TO_CODE["A"] < SAGER_LETTER_TO_CODE["D"] < SAGER_LETTER_TO_CODE["M"]

    def test_mapped_codes_give_expected_conditions(self):
        from custom_components.local_weather_forecast.forecast_mapping import (
            forecast_code_to_condition,
        )
        from custom_components.local_weather_forecast.sager import SAGER_LETTER_TO_CODE

        expected = {"A": "sunny", "X": "partlycloudy", "D": "cloudy", "J": "rainy", "M": "rainy"}
        for letter, condition in expected.items():
            assert forecast_code_to_condition(SAGER_LETTER_TO_CODE[letter], temperature=15.0) == condition

    def test_lookup_fills_code(self):
        r = sager_lookup(0, 3, 1, 1, 1, calm=False)  # "C" fair and cooler
        assert r.code == 1

    def test_unknown_letter_text_falls_back(self):
        from custom_components.local_weather_forecast.sager import sager_text

        assert sager_text("?", 1) == "?"


from datetime import datetime, timedelta, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest.mock import AsyncMock, patch  # noqa: E402

from custom_components.local_weather_forecast.sager import SagerTracker  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
LAT = 48.0


def _fill(tracker, hours=6.0, p_start=1012.0, p_end=1012.0, b_start=180.0, b_end=180.0, ws=5.0):
    steps = int(hours * 4)
    for i in range(steps + 1):
        f = i / steps
        tracker.add(
            NOW - timedelta(hours=hours) + timedelta(hours=hours * f),
            p_start + (p_end - p_start) * f,
            None if b_start is None else b_start + (b_end - b_start) * f,
            ws,
        )


class TestSagerTracker:
    def test_warming_up_without_old_samples(self):
        t = SagerTracker()
        t.add(NOW, 1012.0, 180.0, 5.0)
        assert t.predict(NOW, LAT, 2) == (None, "warming_up")

    def test_predict_after_six_hours(self):
        t = SagerTracker()
        _fill(t, p_start=1012.0, p_end=1010.0)
        result, status = t.predict(NOW, LAT, 2)
        assert status == "ok"
        # S (index 4 -> N/O/P), steady -> "O", level 4 (1010 > 1005.76), trend 5 (-2 hPa), sky 2
        assert result.letter == SAGER_TABLE["O452"][0]

    def test_invalid_bearing_dropped(self):
        t = SagerTracker()
        _fill(t, b_start=None)
        t.add(NOW, 1012.0, 400.0, 5.0)
        assert t.predict(NOW, LAT, 2) == (None, "no_wind_direction")

    def test_calm_uses_z_row(self):
        t = SagerTracker()
        _fill(t, b_start=None, ws=0.1)
        result, status = t.predict(NOW, LAT, 2)
        assert status == "ok"
        assert result.letter == SAGER_TABLE["Z332"][0]

    def test_no_sky(self):
        t = SagerTracker()
        _fill(t)
        assert t.predict(NOW, LAT, None) == (None, "no_sky")

    def test_old_samples_pruned(self):
        t = SagerTracker()
        _fill(t, hours=10.0)
        assert t.predict(NOW, LAT, 2)[1] == "ok"
        assert min(s[0] for s in t._samples) >= NOW - timedelta(hours=7)

    async def test_bootstrap_from_history(self):
        def st(value, hours_ago):
            return SimpleNamespace(state=str(value), last_updated=NOW - timedelta(hours=hours_ago))

        def fake_history(hass, start, end, entity_id):
            if entity_id == "sensor.p":
                return {"sensor.p": [st(1012.0, 6), st("unavailable", 3), st(1011.0, 0.1)]}
            return {"sensor.wd": [st(180, 6), st(200, 1)]}

        recorder = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda f, *a: f(*a)))
        t = SagerTracker()
        with patch("custom_components.local_weather_forecast.sager.get_instance", return_value=recorder), \
             patch("custom_components.local_weather_forecast.sager.history.state_changes_during_period", side_effect=fake_history):
            await t.async_bootstrap(object(), "sensor.p", "sensor.wd", NOW)
        assert t.predict(NOW, LAT, 2)[1] == "ok"


class TestSagerFeed:
    def _sensor(self, data):
        from custom_components.local_weather_forecast.sensor import LocalForecastMainSensor

        s = LocalForecastMainSensor.__new__(LocalForecastMainSensor)
        live = {"sensor.p": SimpleNamespace(state="1011.0", attributes={})}
        s.hass = SimpleNamespace(data={}, states=SimpleNamespace(get=live.get))
        s.config_entry = SimpleNamespace(entry_id="e1", data={"pressure_sensor": "sensor.p", **data})
        values = {"sensor.wd": 200.0, "sensor.ws": 4.0}
        s._get_sensor_value = AsyncMock(side_effect=lambda sid, default=None, **kw: values.get(sid, default))
        return s

    async def test_feeds_tracker_with_wind_direction(self):
        from custom_components.local_weather_forecast.sager import get_sager_tracker

        s = self._sensor({"wind_direction_sensor": "sensor.wd", "wind_speed_sensor": "sensor.ws"})
        await s._feed_sager(1011.0)
        sample = get_sager_tracker(s.hass, "e1")._samples[-1]
        assert sample[1:] == (1011.0, 200.0, 4.0)

    async def test_no_feed_without_wind_direction(self):
        s = self._sensor({})
        await s._feed_sager(1011.0)
        assert "local_weather_forecast_sager" not in s.hass.data


from custom_components.local_weather_forecast.combined_model import (  # noqa: E402
    calculate_combined_forecast_with_time,
    generate_enhanced_hourly_forecast,
)


class TestSagerInEnhanced:
    def test_combined_mean_with_sager(self):
        num, _zw, _nw, consensus = calculate_combined_forecast_with_time(
            ["", 10], ["", 12], 1010, -1, sager_code=17
        )
        assert num == 13 and consensus is False

    def test_combined_without_sager_unchanged(self):
        assert calculate_combined_forecast_with_time(["", 10], ["", 12], 1010, -1)[0] == 11

    def test_combined_consensus_needs_all_three_close(self):
        assert calculate_combined_forecast_with_time(["", 10], ["", 11], 1010, -1, sager_code=11)[3]
        assert not calculate_combined_forecast_with_time(["", 10], ["", 11], 1010, -1, sager_code=18)[3]

    def _orchestration(self, sager_code):
        weather_data = {
            "start_time": datetime.now(timezone.utc),
            "temperature": 12.0,
            "pressure": 1010.0,
            "pressure_change": 0.0,
            "humidity": 75.0,
            "dewpoint": 7.0,
            "condition": "cloudy",
            "zambretti_result": ["", 10],
            "negretti_result": ["", 12],
            "temperature_trend": 0.0,
            "sager_code": sager_code,
        }
        return generate_enhanced_hourly_forecast(weather_data=weather_data, hours=30, lang_index=1)

    def test_orchestration_uses_sager_within_24h(self):
        with_sager = self._orchestration(22)
        without = self._orchestration(None)
        assert with_sager[12]["condition_code"] == 15  # mean(10, 12, 22) = 14.67
        assert without[12]["condition_code"] == 11

    def test_sager_ignored_after_24h(self):
        assert self._orchestration(22)[30]["condition_code"] == self._orchestration(None)[30]["condition_code"]


class TestEntrySager:
    def _hass(self):
        return SimpleNamespace(data={})

    def test_disabled(self):
        from custom_components.local_weather_forecast.sager import entry_sager_forecast

        result = entry_sager_forecast(
            self._hass(), "e", {"enable_sager": False, "wind_direction_sensor": "sensor.wd"},
            NOW, LAT, cloud_cover=None, raining=False, condition="sunny",
        )
        assert result == (None, "disabled", "none")

    def test_no_wind_sensor(self):
        from custom_components.local_weather_forecast.sager import entry_sager_forecast

        result = entry_sager_forecast(
            self._hass(), "e", {}, NOW, LAT, cloud_cover=None, raining=False, condition="sunny",
        )
        assert result == (None, "no_wind_direction", "none")

    def test_ok_and_attributes(self):
        from custom_components.local_weather_forecast.sager import (
            entry_sager_forecast,
            get_sager_tracker,
            sager_attributes,
        )

        hass = self._hass()
        _fill(get_sager_tracker(hass, "e"))
        result, status, source = entry_sager_forecast(
            hass, "e", {"wind_direction_sensor": "sensor.wd"},
            NOW, LAT, cloud_cover=None, raining=False, condition="partlycloudy",
        )
        assert status == "ok" and source == "condition"
        attrs = sager_attributes(result, status, source, LAT, lang_index=1)
        assert attrs["forecast_sager"][1] == result.code
        assert attrs["forecast_sager"][2] == result.letter
        assert attrs["sager_status"] == "ok"
        assert attrs["sager_sky_source"] == "condition"
        assert attrs["sager_wind_forecast"]

    def test_attributes_when_not_running(self):
        from custom_components.local_weather_forecast.sager import sager_attributes

        attrs = sager_attributes(None, "warming_up", "none", LAT, lang_index=1)
        assert attrs["forecast_sager"] is None
        assert attrs["sager_wind_forecast"] is None
        assert attrs["sager_status"] == "warming_up"


class TestSagerWindText:
    def test_pair_and_beaufort(self):
        from custom_components.local_weather_forecast.sager import SagerResult, sager_wind_text

        # direction 6 in the temperate north = SW or W, "S" velocity = strong (6 Bft)
        assert sager_wind_text(SagerResult("A", "S", "6", None), LAT, None) == "SW-W 6 Bft"

    def test_variable_and_relative_velocity(self):
        from custom_components.local_weather_forecast.sager import SagerResult, sager_wind_text

        # 9 = variable; "N" = one Beaufort more than now (5 m/s = 3 Bft)
        assert sager_wind_text(SagerResult("A", "N", "9", None), LAT, 5.0) == "variable 4 Bft"
        assert sager_wind_text(SagerResult("A", "N", "9", None), LAT, None) == "variable"

    def test_shift_to_second_direction(self):
        from custom_components.local_weather_forecast.sager import SagerResult, sager_wind_text

        assert sager_wind_text(SagerResult("A", "F", "1", "3"), LAT, None) == "N-NE > E-SE 4 Bft"


class TestOptionsFlowSager:
    async def test_options_flow_has_sager_toggle(self):
        from unittest.mock import Mock
        from custom_components.local_weather_forecast.config_flow import (
            LocalWeatherForecastOptionsFlow,
        )

        entry = SimpleNamespace(data={"pressure_sensor": "sensor.p"}, entry_id="e")
        flow = LocalWeatherForecastOptionsFlow()
        flow.hass = Mock()
        with patch.object(LocalWeatherForecastOptionsFlow, "config_entry", entry):
            result = await flow.async_step_init()
        keys = {str(k): k for k in result["data_schema"].schema}
        assert "enable_sager" in keys
        assert keys["enable_sager"].default() is True


class TestGeneratorPassesSager:
    def _generator(self, sager_code):
        from unittest.mock import MagicMock
        from custom_components.local_weather_forecast.forecast_calculator import (
            HourlyForecastGenerator,
            PressureModel,
            TemperatureModel,
            ZambrettiForecaster,
        )

        hass = MagicMock()
        hass.states.get = MagicMock(return_value=None)
        hass.config.latitude = 48.0
        hass.config.longitude = 17.0
        gen = HourlyForecastGenerator(
            hass, PressureModel(1010.0, -1.0), TemperatureModel(10.0, 0.0),
            ZambrettiForecaster(hass=hass, latitude=48.0),
            wind_direction=180, wind_speed=5.0, forecast_model="enhanced",
        )
        gen.sager_code = sager_code
        return gen

    def test_orchestration_gets_sager_code(self):
        captured = {}

        def fake(weather_data, hours, lang_index):
            captured.update(weather_data)
            return []

        with patch("custom_components.local_weather_forecast.combined_model.generate_enhanced_hourly_forecast", side_effect=fake):
            self._generator(18).generate(hours_count=12, interval_hours=1)
        assert captured["sager_code"] == 18

    def test_legacy_enhanced_path_votes_within_24h(self):
        from custom_components.local_weather_forecast import combined_model

        calls = []
        real = combined_model.calculate_combined_forecast_with_time

        def spy(*args, **kwargs):
            calls.append((kwargs.get("hours_ahead"), kwargs.get("sager_code")))
            return real(*args, **kwargs)

        with patch.object(combined_model, "calculate_combined_forecast_with_time", side_effect=spy):
            self._generator(18).generate(hours_count=30, interval_hours=3)
        assert calls
        assert all(code == 18 for h, code in calls if h <= 24)
        assert all(code is None for h, code in calls if h > 24)


class TestEntitiesSager:
    def test_combined_forecast_wrapper_accepts_sager(self):
        from custom_components.local_weather_forecast.combined_model import calculate_combined_forecast

        assert calculate_combined_forecast(["", 10], ["", 12], 1010, -1, sager_code=17)[0] == 13

    def test_condition_from_pressure(self):
        from custom_components.local_weather_forecast.sager import sager_condition_from_pressure

        assert sager_condition_from_pressure(1025.0) == "sunny"
        assert sager_condition_from_pressure(1018.0) == "partlycloudy"
        assert sager_condition_from_pressure(1005.0) == "cloudy"
        assert sager_condition_from_pressure(None) is None

    def _enhanced(self, states, data):
        from custom_components.local_weather_forecast.sensor import LocalForecastEnhancedSensor

        s = LocalForecastEnhancedSensor.__new__(LocalForecastEnhancedSensor)
        s.hass = SimpleNamespace(data={}, states=SimpleNamespace(get=states.get))
        s.config_entry = SimpleNamespace(entry_id="e", data=data, options={})
        _fill(get_sager_tracker_for(s.hass))
        return s

    def test_enhanced_sky_from_weather_entity(self):
        weather = SimpleNamespace(state="sunny", attributes={"cloud_coverage": 70})
        s = self._enhanced({}, {"wind_direction_sensor": "sensor.wd"})
        result, status, source = s._sager_forecast(weather, 1012.0, now=NOW)
        assert status == "ok" and source == "solar"

    def test_enhanced_sky_from_pressure_without_weather_entity(self):
        s = self._enhanced({}, {"wind_direction_sensor": "sensor.wd"})
        result, status, source = s._sager_forecast(None, 1025.0, now=NOW)
        assert status == "ok" and source == "pressure"

    def test_enhanced_rain_sensor_wins(self):
        rain = SimpleNamespace(state="1.2", attributes={})
        s = self._enhanced({"sensor.rain": rain}, {"wind_direction_sensor": "sensor.wd", "rain_rate_sensor": "sensor.rain"})
        assert s._sager_forecast(None, 1025.0, now=NOW)[2] == "rain_sensor"

    def test_models_used(self):
        from custom_components.local_weather_forecast.sager import models_used

        assert models_used("enhanced", True) == ["zambretti", "negretti", "sager"]
        assert models_used("enhanced", False) == ["zambretti", "negretti"]
        assert models_used("zambretti", True) == ["zambretti"]
        assert models_used("negretti", True) == ["negretti"]


def get_sager_tracker_for(hass):
    from custom_components.local_weather_forecast.sager import get_sager_tracker

    return get_sager_tracker(hass, "e")


class TestWeatherEntitySager:
    def _weather(self, data, condition="partlycloudy", cloud=None, rain=0.0):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
        w.hass = SimpleNamespace(data={}, config=SimpleNamespace(latitude=LAT, language="en"), config_entries=SimpleNamespace(async_entries=lambda domain: []))
        w._entry = SimpleNamespace(entry_id="e", data=data, options={})
        _fill(get_sager_tracker_for(w.hass))
        return w, condition, cloud, rain

    def _patch(self, condition, cloud, rain):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather
        from unittest.mock import PropertyMock

        return (
            patch.object(LocalWeatherForecastWeather, "condition", new_callable=PropertyMock, return_value=condition),
            patch.object(LocalWeatherForecastWeather, "cloud_coverage", new_callable=PropertyMock, return_value=cloud),
            patch.object(LocalWeatherForecastWeather, "_rain_sensor_ok", return_value=rain > 0),
            patch.object(LocalWeatherForecastWeather, "_current_rain_rate", return_value=rain),
        )

    def test_vote_only_in_enhanced(self):
        w, c, cl, r = self._weather({"wind_direction_sensor": "sensor.wd"})
        p1, p2, p3, p4 = self._patch(c, cl, r)
        with p1, p2, p3, p4:
            assert w._sager_vote("enhanced", now=NOW) is not None
            assert w._sager_vote("zambretti", now=NOW) is None
            assert w._sager_vote("negretti", now=NOW) is None

    def test_no_vote_when_disabled(self):
        w, c, cl, r = self._weather({"wind_direction_sensor": "sensor.wd", "enable_sager": False})
        p1, p2, p3, p4 = self._patch(c, cl, r)
        with p1, p2, p3, p4:
            assert w._sager_vote("enhanced", now=NOW) is None

    def test_weather_attributes(self):
        w, c, cl, r = self._weather({"wind_direction_sensor": "sensor.wd"}, cloud=90)
        p1, p2, p3, p4 = self._patch(c, cl, r)
        with p1, p2, p3, p4:
            attrs = w._sager_state_attributes("enhanced", now=NOW)
        assert attrs["sager_status"] == "ok"
        assert attrs["sager_sky_source"] == "solar"
        assert attrs["models_used"] == ["zambretti", "negretti", "sager"]


class TestSagerModel:
    async def _options(self, user_input):
        from unittest.mock import MagicMock
        from custom_components.local_weather_forecast.config_flow import (
            LocalWeatherForecastOptionsFlow,
        )

        entry = SimpleNamespace(data={"pressure_sensor": "sensor.p"}, entry_id="e")
        flow = LocalWeatherForecastOptionsFlow()
        flow.hass = MagicMock()
        with patch.object(LocalWeatherForecastOptionsFlow, "config_entry", entry):
            return await flow.async_step_init(user_input)

    async def test_sager_model_requires_wind_direction(self):
        result = await self._options(
            {"pressure_sensor": "sensor.p", "elevation": 100, "forecast_model": "sager"}
        )
        assert result["errors"]["forecast_model"] == "sager_needs_wind_direction"

    async def test_sager_model_requires_sager_enabled(self):
        result = await self._options(
            {"pressure_sensor": "sensor.p", "elevation": 100, "forecast_model": "sager",
             "wind_direction_sensor": "sensor.wd", "enable_sager": False}
        )
        assert result["errors"]["forecast_model"] == "sager_needs_wind_direction"

    async def test_sager_model_in_dropdown(self):
        result = await self._options(None)
        key = next(k for k in result["data_schema"].schema if str(k) == "forecast_model")
        options = result["data_schema"].schema[key].config["options"]
        assert "sager" in [o["value"] for o in options]

    def _codes(self, sager_code, hours=30):
        gen = TestGeneratorPassesSager()._generator(sager_code)
        gen.forecast_model = "sager"
        captured = {}
        from custom_components.local_weather_forecast import combined_model

        real = combined_model.calculate_combined_forecast_with_time

        def spy(*args, **kwargs):
            out = real(*args, **kwargs)
            captured[kwargs["hours_ahead"]] = (out[0], kwargs.get("sager_code"))
            return out

        from custom_components.local_weather_forecast import forecast_calculator

        real_map = forecast_calculator.map_forecast_to_condition
        nums = []

        def map_spy(**kw):
            nums.append(kw.get("forecast_num"))
            return real_map(**kw)

        with patch.object(combined_model, "calculate_combined_forecast_with_time", side_effect=spy), \
             patch.object(forecast_calculator, "map_forecast_to_condition", side_effect=map_spy):
            gen.generate(hours_count=hours, interval_hours=1)
        assert len(nums) == hours + 1
        return dict(enumerate(nums)), captured

    def test_sager_model_uses_sager_code(self):
        codes, captured = self._codes(18)
        assert codes[2] == 18
        assert codes[0] == 18

    def test_sager_model_falls_back_when_warming_up(self):
        codes, captured = self._codes(None)
        assert codes[2] == captured[2][0]
        assert captured[2][1] is None  # Z+N mean, no Sager vote

    def test_sager_model_falls_back_after_24h(self):
        codes, captured = self._codes(18)
        assert codes[30] == captured[30][0]
        assert captured[30][1] is None

    def test_models_used_sager(self):
        from custom_components.local_weather_forecast.sager import models_used

        assert models_used("sager", True) == ["sager"]
        assert models_used("sager", False) == ["zambretti", "negretti"]

    def test_weather_votes_for_sager_model(self):
        t = TestWeatherEntitySager()
        w, c, cl, r = t._weather({"wind_direction_sensor": "sensor.wd"})
        p1, p2, p3, p4 = t._patch(c, cl, r)
        with p1, p2, p3, p4:
            assert w._sager_vote("sager", now=NOW) is not None


class TestSagerDetailSensor:
    def _sensor(self, data):
        from custom_components.local_weather_forecast.sensor import LocalForecastSagerDetailSensor

        s = LocalForecastSagerDetailSensor.__new__(LocalForecastSagerDetailSensor)
        s.hass = SimpleNamespace(
            data={},
            states=SimpleNamespace(get=lambda eid: None),
            config=SimpleNamespace(latitude=LAT, language="en"),
            config_entries=SimpleNamespace(async_entries=lambda domain: []),
        )
        s.config_entry = SimpleNamespace(entry_id="e", data=data, options={})
        s._state = None
        s._attributes = {}
        return s

    async def test_sager_detail_sensor_attributes(self):
        s = self._sensor({"wind_direction_sensor": "sensor.wd"})
        _fill(get_sager_tracker_for(s.hass))
        await s.async_update(now=NOW)
        attrs = s.extra_state_attributes
        assert attrs["status"] == "ok"
        assert attrs["letter"] and attrs["code"] is not None
        assert attrs["wind_forecast"]
        assert attrs["sky_source"] == "pressure"
        assert s.native_value

    async def test_sager_detail_sensor_warming_up(self):
        s = self._sensor({"wind_direction_sensor": "sensor.wd"})
        await s.async_update(now=NOW)
        assert s.native_value is None
        assert s.extra_state_attributes["status"] == "warming_up"

    def test_detail_sensor_created_only_when_enabled(self):
        from custom_components.local_weather_forecast.sensor import sager_detail_enabled

        assert sager_detail_enabled({})
        assert not sager_detail_enabled({"enable_sager": False})


class TestSagerModelCurrentState:
    def test_override_when_sager_model_runs(self):
        from custom_components.local_weather_forecast.sager import SagerResult, sager_model_current

        result = SagerResult("R", "F", "6", None, code=16)
        text, code = sager_model_current("sager", result, lang_index=1)
        assert code == 16 and text

    def test_no_override_for_other_models_or_no_result(self):
        from custom_components.local_weather_forecast.sager import SagerResult, sager_model_current

        result = SagerResult("R", "F", "6", None, code=16)
        assert sager_model_current("enhanced", result, 1) is None
        assert sager_model_current("sager", None, 1) is None

    def test_ensemble_vote_only_in_enhanced(self):
        from custom_components.local_weather_forecast.sager import ensemble_sager_vote

        assert ensemble_sager_vote("enhanced", 16) == 16
        assert ensemble_sager_vote("sager", 16) is None
        assert ensemble_sager_vote("zambretti", 16) is None


# ---------------------------------------------------------------------------
# Final review fixes
# ---------------------------------------------------------------------------


def _hist(recorder_states):
    """Patch the recorder so bootstrap reads `recorder_states` {entity: [(value, hours_ago)]}."""
    def fake_history(hass, start, end, entity_id):
        return {
            entity_id: [
                SimpleNamespace(state=str(v), last_updated=NOW - timedelta(hours=h))
                for v, h in recorder_states.get(entity_id, [])
            ]
        }

    recorder = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=lambda f, *a: f(*a)))
    return (
        patch("custom_components.local_weather_forecast.sager.get_instance", return_value=recorder),
        patch("custom_components.local_weather_forecast.sager.history.state_changes_during_period",
              side_effect=fake_history),
    )


class TestReviewFixes:
    def test_dense_feed_reaches_ok(self):
        """C1: a station updating every 30 s must not collapse to one sample."""
        t = SagerTracker()
        steps = 6 * 120
        for i in range(steps + 1):
            t.add(NOW - timedelta(hours=6) + timedelta(seconds=30 * i), 1012.0 - i / steps, 180.0, 5.0)
        assert t.predict(NOW, LAT, 2)[1] == "ok"
        assert len(t._samples) >= 60

    async def test_bootstrap_dense_history(self):
        """C1 via bootstrap: pressure entity changing every minute."""
        states = {
            "sensor.p": [(round(1015 - i * 0.01, 2), i / 60) for i in range(400, -1, -1)],
            "sensor.wd": [(200, 6.5)],
        }
        p1, p2 = _hist(states)
        t = SagerTracker()
        with p1, p2:
            await t.async_bootstrap(object(), "sensor.p", "sensor.wd", NOW)
        assert t.predict(NOW, LAT, 2)[1] == "ok"

    async def test_bootstrap_flat_pressure(self):
        """I1: pressure unchanged for hours (only the start-time state is old)."""
        states = {
            "sensor.p": [(1021.3, 7.0), (1021.2, 0.5)],
            "sensor.wd": [(200, 7.0)],
        }
        p1, p2 = _hist(states)
        t = SagerTracker()
        with p1, p2:
            await t.async_bootstrap(object(), "sensor.p", "sensor.wd", NOW)
        result, status = t.predict(NOW, LAT, 2)
        assert status == "ok"

    async def test_bootstrap_drops_unavailable_bearing(self):
        """M3: a vane that went unavailable gives no bearing for that time."""
        states = {
            "sensor.p": [(1012.0, 7.0)],
            "sensor.wd": [(200, 7.0), ("unavailable", 6.5)],
        }
        p1, p2 = _hist(states)
        t = SagerTracker()
        with p1, p2:
            await t.async_bootstrap(object(), "sensor.p", "sensor.wd", NOW)
        recent = [s for s in t._samples if NOW - s[0] < timedelta(hours=6.4)]
        assert recent and all(s[2] is None for s in recent)

    async def test_bootstrap_without_recorder(self):
        """I6: no recorder must not raise."""
        t = SagerTracker()
        with patch("custom_components.local_weather_forecast.sager.get_instance", side_effect=KeyError("recorder")):
            await t.async_bootstrap(object(), "sensor.p", "sensor.wd", NOW)
        assert t._samples == []

    def test_sky_windy_and_precipitation(self):
        """I2: every LWF condition gives a sky level."""
        from custom_components.local_weather_forecast.sager import sager_sky_level

        assert sager_sky_level(None, False, "windy") == (2, "condition")
        assert sager_sky_level(None, False, "windy-variant") == (4, "condition")
        for cond in ("rainy", "pouring", "snowy", "snowy-rainy", "lightning-rainy", "lightning", "hail"):
            assert sager_sky_level(None, False, cond) == (5, "condition"), cond

    def test_unmapped_condition_falls_back_to_pressure(self):
        """I2: 'exceptional' (or unknown) uses the rough sky from pressure."""
        from custom_components.local_weather_forecast.sager import entry_sager_forecast, get_sager_tracker

        hass = SimpleNamespace(data={})
        _fill(get_sager_tracker(hass, "e"))
        result, status, source = entry_sager_forecast(
            hass, "e", {"wind_direction_sensor": "sensor.wd"}, NOW, LAT,
            cloud_cover=None, raining=False, condition="exceptional", fallback_condition="cloudy",
        )
        assert status == "ok" and source == "pressure"

    def test_southern_hemisphere_mirrors_wind_trend(self):
        """I3: S -> W in the south is the mirror of N -> W in the north (backing)."""
        south, north = SagerTracker(), SagerTracker()
        _fill(south, b_start=180.0, b_end=270.0)
        _fill(north, b_start=360.0, b_end=270.0)
        r_south, s_status = south.predict(NOW, -34.0, 2)
        r_north, n_status = north.predict(NOW, 48.0, 2)
        assert s_status == n_status == "ok"
        assert r_south.letter == r_north.letter

    async def test_feed_skips_unavailable_pressure(self):
        """I5: a stale or default p0 is not stored when the pressure sensor is down."""
        from custom_components.local_weather_forecast.sager import get_sager_tracker
        from custom_components.local_weather_forecast.sensor import LocalForecastMainSensor

        s = LocalForecastMainSensor.__new__(LocalForecastMainSensor)
        states = {"sensor.p": SimpleNamespace(state="unavailable", attributes={})}
        s.hass = SimpleNamespace(data={}, states=SimpleNamespace(get=states.get))
        s.config_entry = SimpleNamespace(
            entry_id="e2", data={"pressure_sensor": "sensor.p", "wind_direction_sensor": "sensor.wd"}
        )
        s._get_sensor_value = AsyncMock(return_value=200.0)
        await s._feed_sager(1013.25)
        assert get_sager_tracker(s.hass, "e2")._samples == []
        states["sensor.p"] = SimpleNamespace(state="1001.2", attributes={})
        await s._feed_sager(1013.25)
        assert len(get_sager_tracker(s.hass, "e2")._samples) == 1

    def test_enable_sager_reloads(self):
        """I4: toggling enable_sager reloads the integration (adds/removes the detail sensor)."""
        from custom_components.local_weather_forecast import RELOAD_KEYS

        assert "enable_sager" in RELOAD_KEYS


# ---------------------------------------------------------------------------
# Deferred minors from the 3.2.0 review
# ---------------------------------------------------------------------------


class TestDeferredMinors:
    def test_one_missing_bearing_keeps_last_direction(self):
        """M4: a single unavailable wind vane reading does not stop Sager."""
        t = SagerTracker()
        _fill(t, b_start=180.0, b_end=200.0)
        t.add(NOW + timedelta(minutes=10), 1012.0, None, 5.0)
        result, status = t.predict(NOW + timedelta(minutes=10), LAT, 2)
        assert status == "ok"
        assert result is not None

    def test_long_missing_bearing_reports_no_wind_direction(self):
        """M4: a vane silent for over 30 minutes still reports the problem."""
        t = SagerTracker()
        _fill(t, b_start=180.0, b_end=200.0)
        t.add(NOW + timedelta(minutes=40), 1012.0, None, 5.0)
        _result, status = t.predict(NOW + timedelta(minutes=40), LAT, 2)
        assert status == "no_wind_direction"

    def test_equator_latitude_zero_is_kept(self):
        """M5: latitude 0.0 (equator) is a value, not 'unset'."""
        from custom_components.local_weather_forecast.sager import sager_latitude

        hass = SimpleNamespace(config=SimpleNamespace(latitude=0.0))
        assert sager_latitude({}, hass) == 0.0
        assert sager_latitude({"latitude": 0.0}, SimpleNamespace(config=SimpleNamespace(latitude=48.0))) == 0.0
        assert sager_latitude({}, SimpleNamespace(config=SimpleNamespace(latitude=None))) == 50.0

    def test_rain_rate_check_rejects_out_of_range(self):
        """M7: the sensor path rejects impossible rain rates like the weather entity."""
        from custom_components.local_weather_forecast.sager import rain_rate_is_raining

        assert rain_rate_is_raining("1.2") is True
        assert rain_rate_is_raining("0") is False
        assert rain_rate_is_raining("unavailable") is False
        assert rain_rate_is_raining("nan") is False
        assert rain_rate_is_raining("100000") is False
        assert rain_rate_is_raining("-1") is False
