"""Reference values for the barometric forecasters (3.1.31 review).

Zambretti: original formulas (falling 127-0.12P, steady 144-0.13P, rising
185-0.16P) with each trend on its own scale (1-9, 10-19, 20-32).
Negretti & Zambra: original slide rule, 950-1050 hPa in 22 positions.
"""
from datetime import datetime
from unittest.mock import patch

import pytest

from custom_components.local_weather_forecast.forecast_calculator import PressureModel
from custom_components.local_weather_forecast.forecast_mapping import forecast_code_to_letter
from custom_components.local_weather_forecast.negretti_zambra import (
    calculate_negretti_zambra_forecast,
)
from custom_components.local_weather_forecast.zambretti import (
    calculate_zambretti_forecast,
    zambretti_wind_factors,
)

SUMMER = datetime(2025, 7, 15, 12, 0)
WINTER = datetime(2025, 1, 15, 12, 0)
CALM = [0, 0.0, "N", 0]


def _zambretti(p0, change, month_dt, wind=CALM):
    with patch("custom_components.local_weather_forecast.zambretti.datetime") as dt:
        dt.now.return_value = month_dt
        return calculate_zambretti_forecast(p0, change, wind, 1)


def _negretti(p0, change, month_dt, wind=CALM):
    with patch("custom_components.local_weather_forecast.negretti_zambra.datetime") as dt:
        dt.now.return_value = month_dt
        return calculate_negretti_zambra_forecast(p0, change, wind, 1, 0, "north")


class TestZambrettiReference:
    @pytest.mark.parametrize(
        "p0, change, month_dt, code",
        [
            (1040.0, 0.0, SUMMER, 0),    # steady anticyclone: z 9 -> scale start 10 (A)
            (1013.0, 0.0, SUMMER, 4),    # steady: z 12 "Fine, possible showers" (E)
            (1013.0, 0.0, WINTER, 1),    # steady winter: z 11 "Fine weather" (B)
            (998.8, 0.0, WINTER, 10),    # steady winter: z 13 (K)
            (1000.0, -2.0, WINTER, 20),  # falling: z 7 "Occasional rain, worsening" (U)
            (970.0, -2.0, WINTER, 23),   # falling deep low: z 11 -> scale end 9 (X)
            (1030.0, 2.0, SUMMER, 1),    # rising summer: z 20+1 (B)
            (990.0, 2.0, WINTER, 11),    # rising: z 27 "Rather unsettled, clearing" (L)
            (940.0, 2.0, WINTER, 25),    # rising from very deep low: scale end 32 (Z)
        ],
    )
    def test_reference_codes(self, p0, change, month_dt, code):
        result = _zambretti(p0, change, month_dt)
        assert result[1] == code
        assert result[2] == forecast_code_to_letter(code)

    def test_steady_never_leaves_steady_scale(self):
        """Steady pressure only gives steady-scale forecasts (codes of z 10-19)."""
        steady_codes = {0, 1, 4, 10, 13, 15, 18, 22, 23, 25}
        for p0 in range(950, 1060, 5):
            assert _zambretti(float(p0), 0.0, SUMMER)[1] in steady_codes

    def test_south_wind_worsens(self):
        """Wind from the south raises z by 2 (steady 1013 summer: z 12 -> 14, N)."""
        south = [2, 180.0, "S", 1]
        assert _zambretti(1013.0, 0.0, SUMMER, south)[1] == 13

    def test_wind_cannot_push_out_of_scale(self):
        south = [2, 180.0, "S", 1]
        # steady 950 hPa: z 20 (+2 wind) would be the rising scale; clamp to 19
        assert _zambretti(950.0, 0.0, SUMMER, south)[1] == 25


class TestZambrettiWindFactors:
    @pytest.mark.parametrize(
        "direction, speed, expected",
        [
            (180.0, 5.0, (2, 1)),
            (135.0, 2.0, (2, 1)),
            (0.0, 5.0, (0, 1)),
            (330.0, 5.0, (0, 1)),
            (90.0, 5.0, (1, 1)),
            (270.0, 0.5, (1, 0)),
        ],
    )
    def test_factors(self, direction, speed, expected):
        assert zambretti_wind_factors(direction, speed) == expected


class TestNegrettiReference:
    @pytest.mark.parametrize(
        "p0, change, month_dt, code",
        [
            (980.0, 0.0, WINTER, 23),   # position 6
            (1013.0, 0.0, WINTER, 4),   # position 13
            (1030.0, 0.0, WINTER, 0),   # position 17
            (1000.0, 2.0, SUMMER, 5),   # 1000 + 7 summer -> position 12
            (1001.0, -2.0, WINTER, 20), # position 11
        ],
    )
    def test_reference_codes(self, p0, change, month_dt, code):
        result = _negretti(p0, change, month_dt)
        assert result[1] == code
        assert "Exceptional" not in result[0]

    def test_north_wind_adds_six_hpa(self):
        north = [0, 0.0, "N", 1]
        # 1013 + 6 = 1019 -> position 15 (steady: 1 "Fine weather")
        assert _negretti(1013.0, 0.0, WINTER, north)[1] == 1

    def test_wind_ignored_when_calm(self):
        calm_north = [0, 0.0, "N", 0]
        assert _negretti(1013.0, 0.0, WINTER, calm_north)[1] == 4

    @pytest.mark.parametrize("p0, code", [(1060.0, 0), (940.0, 25)])
    def test_beyond_scale_is_exceptional(self, p0, code):
        result = _negretti(p0, 0.0, WINTER)
        assert result[1] == code
        assert result[0].startswith("Exceptional Weather, ")


class TestPressureTendency:
    def test_hour_zero_is_measured_tendency(self):
        assert PressureModel(1010.0, 3.0).tendency_3h(0) == 3.0

    def test_tendency_decays(self):
        model = PressureModel(1010.0, 3.0)
        t6 = model.tendency_3h(6)
        assert 0 < t6 < 3.0
        assert model.tendency_3h(24) < t6

    def test_steady_stays_steady(self):
        model = PressureModel(1013.0, 0.0)
        assert all(model.tendency_3h(h) == 0 for h in range(25))
        assert model.get_trend(12) == "steady"

    def test_trend_follows_tendency(self):
        model = PressureModel(1010.0, 3.0)
        assert model.get_trend(0) == "rising"
        assert model.get_trend(24) == "steady"
        assert PressureModel(1010.0, -3.0).get_trend(1) == "falling"


class TestLetters:
    @pytest.mark.parametrize("code, letter", [(0, "A"), (13, "N"), (25, "Z"), (30, "Z"), (-1, "A")])
    def test_code_to_letter(self, code, letter):
        assert forecast_code_to_letter(code) == letter


def _negretti_h(p0, change, month_dt, wind, hemisphere):
    with patch("custom_components.local_weather_forecast.negretti_zambra.datetime") as dt:
        dt.now.return_value = month_dt
        return calculate_negretti_zambra_forecast(p0, change, wind, 1, 0, hemisphere)


class TestNegrettiBoundaries:
    @pytest.mark.parametrize(
        "p0, code",
        [
            (950.0, 25),    # bottom of the scale: position 0, not exceptional
            (1000.0, 13),   # exactly position 11 (100/22 in floats gave position 10)
            (1049.9, 0),    # top position 21
            (1050.0, 0),    # bar_top is moved to bar_top - 1 (original rule)
        ],
    )
    def test_scale_edges_not_exceptional(self, p0, code):
        result = _negretti(p0, 0.0, WINTER)
        assert result[1] == code
        assert "Exceptional" not in result[0]

    @pytest.mark.parametrize("p0", [949.9, 1050.1])
    def test_just_outside_is_exceptional(self, p0):
        assert _negretti(p0, 0.0, WINTER)[0].startswith("Exceptional Weather, ")

    @pytest.mark.parametrize(
        "direction, percent",
        [
            (0.0, 6), (11.25, 6), (11.3, 5), (45.0, 5), (67.5, 2), (90.0, -0.5),
            (112.5, -2), (135.0, -5), (157.5, -8.5), (180.0, -12), (202.5, -10),
            (225.0, -6), (247.5, -4.5), (270.0, -3), (292.5, -0.5), (315.0, 1.5),
            (337.5, 3), (348.75, 3), (348.8, 6), (360.0, 6),
        ],
    )
    def test_wind_table(self, direction, percent):
        from custom_components.local_weather_forecast.negretti_zambra import (
            _wind_correction_percent,
        )
        assert _wind_correction_percent(direction) == percent

    def test_south_hemisphere_mirrors_wind(self):
        """South: wind from the south gives the northern 'N' correction (+6 %)."""
        south_wind = [0, 180.0, "S", 1]
        north_wind = [0, 0.0, "N", 1]
        assert (
            _negretti_h(1013.0, 0.0, WINTER, south_wind, "south")[1]
            == _negretti_h(1013.0, 0.0, WINTER, north_wind, "north")[1]
        )

    def test_south_hemisphere_flips_season(self):
        """January is summer in the south: rising pressure gets +7 hPa."""
        assert (
            _negretti_h(1000.0, 2.0, WINTER, CALM, "south")[1]
            == _negretti_h(1000.0, 2.0, SUMMER, CALM, "north")[1]
        )


class TestZambrettiBoundaries:
    @pytest.mark.parametrize(
        "change, code",
        [
            (-1.6, 14),   # falling (<= -1.6): z 5 "Showery, becoming more unsettled"
            (-1.59, 4),   # steady: z 12 "Fine, possible showers"
            (1.59, 4),    # steady
            (1.6, 6),     # rising (>= 1.6), summer +1: z 24 "Fairly fine, showers early"
        ],
    )
    def test_trend_threshold_inclusive(self, change, code):
        assert _zambretti(1013.0, change, SUMMER)[1] == code

    def test_south_wind_factor_mirrored(self):
        assert zambretti_wind_factors(0.0, 5.0, "south") == (2, 1)
        assert zambretti_wind_factors(180.0, 5.0, "south") == (0, 1)

    def test_south_hemisphere_flips_season(self):
        with patch("custom_components.local_weather_forecast.zambretti.datetime") as dt:
            dt.now.return_value = WINTER
            south_jan = calculate_zambretti_forecast(1013.0, 0.0, CALM, 1, "south")
        assert south_jan[1] == _zambretti(1013.0, 0.0, SUMMER)[1]


class TestWmoBasics:
    def test_beaufort_calm_is_below_0_3(self):
        from custom_components.local_weather_forecast.calculations import get_beaufort_number
        assert get_beaufort_number(0.2) == 0
        assert get_beaufort_number(0.3) == 1

    def test_dewpoint_wmo_magnus(self):
        from custom_components.local_weather_forecast.calculations import calculate_dewpoint
        assert calculate_dewpoint(20.0, 50.0) == 9.3
        assert calculate_dewpoint(2.8, 96.5) == 2.3


class TestSensorStates:
    def test_no_thunderstorm_from_barometer(self):
        from custom_components.local_weather_forecast.sensor import FORECAST_CODE_STATES
        assert all(6 not in states for states in FORECAST_CODE_STATES.values())
        assert set(FORECAST_CODE_STATES) == set(range(26))

    def test_states_and_probability(self):
        from custom_components.local_weather_forecast.sensor import (
            estimate_rain_probability,
            forecast_code_to_states,
        )
        assert forecast_code_to_states(0) == [0, 0]
        assert forecast_code_to_states(25) == [5, 5]
        assert estimate_rain_probability([0, 0]) == [2, 2]
        assert estimate_rain_probability([4, 5]) == [70, 95]   # worsening +10, capped
        assert estimate_rain_probability([4, 1]) == [70, 5]    # improving fast -15


def _generator(change_3h, condition=None, model=None):
    from unittest.mock import Mock
    from custom_components.local_weather_forecast.const import FORECAST_MODEL_ENHANCED
    from custom_components.local_weather_forecast.forecast_calculator import (
        HourlyForecastGenerator,
        TemperatureModel,
        ZambrettiForecaster,
    )
    hass = Mock()
    hass.data = {}
    hass.config.latitude = 48.0
    hass.config.longitude = 21.0
    hass.config.elevation = 314
    hass.states.get.return_value = None
    return HourlyForecastGenerator(
        hass,
        PressureModel(1010.0, change_3h),
        TemperatureModel(10.0, 0.0),
        ZambrettiForecaster(),
        wind_direction=270,
        wind_speed=0.0,
        forecast_model=model or FORECAST_MODEL_ENHANCED,
        current_condition=condition,
    )


class TestOrchestration:
    def test_hour_zero_shows_observed_condition(self):
        forecasts = _generator(0.0, condition="pouring").generate(hours_count=6)
        assert forecasts[0]["condition"] == "pouring"

    def test_barometric_issue_hours_follow_pressure_model(self):
        gen = _generator(-4.0)
        current = (["", 20, "U"], ["", 20, "U"])
        by_hour = gen._barometric_by_hour(48, "north", 1, current)
        assert set(by_hour) == set(range(0, 37))
        assert by_hour[0] == (["", 20], ["", 20])
        # Falling 1010 hPa now; 36 h later the damped trend is steady at a
        # lower pressure, so the forecast issued then differs from the falling one
        assert by_hour[36][0][1] != _zambretti(1010.0, -4.0, datetime.now())[1]

    def test_pressure_curve_matches_pressure_model(self):
        """Enhanced forecasts show the same pressure curve the forecasts use."""
        gen = _generator(-5.0)
        forecasts = gen.generate(hours_count=24)
        for hour in (0, 6, 23):
            assert forecasts[hour]["native_pressure"] == round(gen.pressure_model.predict(hour), 1)


class TestClearSkyAndCloudCover:
    def test_ineichen_perez_reference(self):
        from custom_components.local_weather_forecast.calculations import (
            calculate_theoretical_max_solar_radiation as ghi,
        )
        assert ghi(0.0) == 0.0
        assert 850 <= ghi(60.0, 0, 3.0, day_of_year=172) <= 900
        # Low winter sun: diffuse light included (old beam formula gave ~174)
        assert 255 <= ghi(18.0, 314, 3.0, day_of_year=345) <= 290
        assert ghi(30.0, 1000) > ghi(30.0, 0)
        assert ghi(30.0, 0, 2.0) > ghi(30.0, 0, 5.0)

    @pytest.mark.parametrize(
        "k, low, high",
        [(1.1, 0, 0), (0.85, 0, 0), (0.75, 50, 65), (0.5, 80, 90), (0.2, 100, 100)],
    )
    def test_kasten_czeplak(self, k, low, high):
        from custom_components.local_weather_forecast.calculations import (
            cloud_cover_from_clear_sky_index,
        )
        assert low <= cloud_cover_from_clear_sky_index(k) <= high

    @pytest.mark.parametrize(
        "cover, condition",
        [(0, "sunny"), (31, "sunny"), (32, "partlycloudy"), (68, "partlycloudy"),
         (75, "partlycloudy"), (81, "partlycloudy"), (82, "cloudy"), (100, "cloudy")],
    )
    def test_oktas_to_condition(self, cover, condition):
        from custom_components.local_weather_forecast.calculations import cloud_cover_to_condition
        assert cloud_cover_to_condition(cover) == condition


class TestDailyPrecipitationCondition:
    """One hour of downpour makes a rainy day, not a pouring day."""

    @staticmethod
    def _daily(conditions_by_hour):
        from datetime import datetime, timedelta
        from unittest.mock import MagicMock
        from homeassistant.util import dt as dt_util
        from custom_components.local_weather_forecast.forecast_calculator import (
            DailyForecastGenerator,
        )
        today = dt_util.as_local(dt_util.utcnow()).date()
        start = datetime(today.year, today.month, today.day, tzinfo=dt_util.DEFAULT_TIME_ZONE)
        start += timedelta(days=1)
        hourly = []
        for h in range(24):
            hourly.append({
                "datetime": (start + timedelta(hours=h)).isoformat(),
                "condition": conditions_by_hour.get(h, "cloudy"),
                "temperature": 15.0,
                "humidity": 70.0,
                "precipitation_probability": 30,
            })
        gen = MagicMock()
        gen.generate.return_value = hourly
        daily = DailyForecastGenerator(gen).generate(days=2)
        return [d for d in daily if d["datetime"].startswith(start.date().isoformat())][0]["condition"]

    def test_single_pouring_hour_is_rainy(self):
        assert self._daily({14: "pouring"}) == "rainy"

    def test_lasting_pouring_is_pouring(self):
        assert self._daily({13: "pouring", 14: "pouring", 15: "rainy"}) == "pouring"

    def test_single_thunderstorm_hour_counts(self):
        assert self._daily({16: "lightning-rainy"}) == "lightning-rainy"


class TestNowcastRainProbability:
    """Nowcast hours start from the chance of rain of the observed weather."""

    @staticmethod
    def _hourly(condition, change=0.0):
        from unittest.mock import Mock
        from custom_components.local_weather_forecast.forecast_calculator import (
            HourlyForecastGenerator, PressureModel, TemperatureModel, ZambrettiForecaster,
        )
        hass = Mock(); hass.data = {}
        hass.config.latitude = 48.0; hass.config.longitude = 17.0; hass.config.elevation = 300
        hass.states.get.return_value = None
        gen = HourlyForecastGenerator(
            hass, PressureModel(1018.0, change), TemperatureModel(10.0, 0.0, hass=hass, humidity=70),
            ZambrettiForecaster(hass=hass, latitude=48.0), 90, 2.0, 48.0, 0.0, "enhanced",
            current_condition=condition,
        )
        return [f["precipitation_probability"] for f in gen.generate(hours_count=8, interval_hours=1)]

    def test_partly_cloudy_steady_is_low(self):
        probs = self._hourly("partlycloudy")
        assert probs[0] == 15
        assert max(probs[:4]) <= 25

    def test_cloudy_steady(self):
        assert self._hourly("cloudy")[0] == 30

    def test_raining_now(self):
        assert self._hourly("rainy")[0] >= 85

    def test_falling_pressure_raises_chance(self):
        assert self._hourly("cloudy", -5.0)[3] > self._hourly("cloudy", 0.0)[3]


class TestHumidityFineTuning:
    """Pressure-only current condition, refined by humidity (no solar, no rain sensor)."""

    @staticmethod
    def _condition(pressure, humidity, night=False, temp=10.0):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        class Ent(LocalWeatherForecastWeather):
            humidity = None
            native_wind_speed = None
            native_wind_gust_speed = None

        ent = Ent.__new__(Ent)
        Ent.humidity = humidity
        ent.hass = MagicMock()
        ent.hass.states.is_state.return_value = not night
        ent._get_config = lambda key: None
        ent._is_night = lambda: night
        cache = {"humidity": humidity, "pressure": pressure, "rain_rate": None,
                 "solar": None, "sun": SimpleNamespace(state="above_horizon", attributes={}),
                 "temp": temp}
        return ent._condition_from_sky_and_models(cache)

    def test_humid_night_does_not_add_rain(self):
        assert self._condition(1008, 96, night=True) == "cloudy"

    def test_humid_day_does_not_add_rain(self):
        assert self._condition(1008, 95) == "cloudy"

    def test_humidity_does_not_intensify_rain(self):
        assert self._condition(995, 97) == "rainy"

    def test_dry_air_removes_pressure_rain(self):
        assert self._condition(995, 60) == "cloudy"

    def test_humid_day_adds_cloud(self):
        assert self._condition(1016, 88) == "cloudy"

    def test_humid_clear_night_stays_clear(self):
        assert self._condition(1025, 95, night=True) == "clear-night"

    def test_dry_air_clears_cloud(self):
        assert self._condition(1008, 40) == "partlycloudy"
