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
