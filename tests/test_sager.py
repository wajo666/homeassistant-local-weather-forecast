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
        s.hass = SimpleNamespace(data={})
        s.config_entry = SimpleNamespace(entry_id="e1", data=data)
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
