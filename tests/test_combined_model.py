"""Tests for the combined (Enhanced) model: mean of Zambretti and Negretti."""
import pytest

from custom_components.local_weather_forecast.combined_model import (
    BAROMETRIC_LEAD_HOURS,
    DRY_AIR_CHECK_HOURS,
    _barometric_results,
    calculate_combined_forecast,
    calculate_combined_forecast_with_time,
)


def _combine(z, n, hours=0, cloud=None, humidity=None, pressure=1013.0, change=0.0):
    return calculate_combined_forecast_with_time(
        zambretti_result=["", z],
        negretti_result=["", n],
        current_pressure=pressure,
        pressure_change=change,
        hours_ahead=hours,
        cloud_cover=cloud,
        humidity=humidity,
    )


class TestEnsembleMean:
    @pytest.mark.parametrize(
        "z, n, code",
        [
            (0, 0, 0),
            (10, 15, 13),   # 12.5 rounds half up
            (4, 13, 9),     # 8.5 -> 9
            (2, 20, 11),
            (25, 25, 25),
        ],
    )
    def test_mean_of_both_codes(self, z, n, code):
        assert _combine(z, n)[0] == code

    def test_equal_weights_regardless_of_pressure(self):
        for pressure, change in [(1040.0, 0.0), (1000.0, -4.0), (1013.0, 3.5)]:
            _, zw, nw, _ = _combine(4, 13, pressure=pressure, change=change)
            assert (zw, nw) == (0.5, 0.5)

    def test_order_does_not_matter(self):
        assert _combine(4, 13)[0] == _combine(13, 4)[0]

    @pytest.mark.parametrize("z, n, consensus", [(2, 1, True), (5, 5, True), (2, 15, False)])
    def test_consensus(self, z, n, consensus):
        assert _combine(z, n)[3] is consensus

    def test_wrapper_equals_hour_zero(self):
        assert calculate_combined_forecast(["", 10], ["", 15], 1013.0, 0.0) == _combine(10, 15)


class TestDryAirCheck:
    def test_clear_dry_caps_rain_now(self):
        assert _combine(18, 20, hours=0, cloud=10, humidity=40)[0] == 5

    def test_humidity_only(self):
        assert _combine(18, 20, humidity=30)[0] == 5
        assert _combine(18, 20, humidity=40)[0] == 19

    def test_not_applied_beyond_nowcast(self):
        """Dry air now says nothing about tomorrow."""
        assert _combine(18, 20, hours=DRY_AIR_CHECK_HOURS + 1, cloud=10, humidity=40)[0] == 19

    def test_fair_codes_untouched(self):
        assert _combine(8, 10, cloud=10, humidity=20)[0] == 9


class TestBarometricIssueHour:
    def test_uses_reading_twelve_hours_earlier(self):
        data = {
            "zambretti_result": ["", 1],
            "negretti_result": ["", 1],
            "barometric_by_hour": {0: (["", 1], ["", 1]), 6: (["", 20], ["", 22])},
        }
        assert _barometric_results(data, BAROMETRIC_LEAD_HOURS)[0][1] == 1
        assert _barometric_results(data, BAROMETRIC_LEAD_HOURS + 6)[0][1] == 20

    def test_fallback_to_current(self):
        data = {"zambretti_result": ["", 4], "negretti_result": ["", 6]}
        assert _barometric_results(data, 40) == (["", 4], ["", 6])
