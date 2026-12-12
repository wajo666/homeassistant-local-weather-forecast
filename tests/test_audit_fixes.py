"""Regression tests for the bugs found in the 3.3.x audit."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.local_weather_forecast.sensor import (
    LocalForecastPressureChangeSensor,
    LocalForecastTemperatureChangeSensor,
    held_series,
)

NOW = datetime(2026, 12, 12, 7, 0, tzinfo=timezone.utc)


def _minutes(m: float) -> datetime:
    return NOW + timedelta(minutes=m)


@pytest.fixture
def entry():
    e = Mock()
    e.data = {"pressure_sensor": "sensor.p", "temperature_sensor": "sensor.t",
              "pressure_type": "relative", "elevation": 0.0}
    e.options = {}
    e.entry_id = "e1"
    return e


@pytest.fixture
def hass():
    h = Mock()
    h.states.get = Mock(return_value=None)
    return h


class TestHeldSeries:
    """Home Assistant sends a state only when the value changes: a sensor
    that holds its value has no readings, the last value still applies."""

    def test_value_before_window_is_held_to_window_start(self):
        series = held_series([(_minutes(-90), 1.0), (_minutes(-10), 2.0)], NOW, 60)
        assert series[0] == (_minutes(-60), 1.0)
        assert series[-1] == (NOW, 2.0)

    def test_short_history_starts_at_first_reading(self):
        series = held_series([(_minutes(-20), 1.0)], NOW, 60)
        assert series == [(_minutes(-20), 1.0), (NOW, 1.0)]

    def test_empty(self):
        assert held_series([], NOW, 60) == []


class TestTemperatureTrend:
    def test_two_close_readings_after_a_steady_hour_give_a_small_trend(self, hass, entry):
        # Live case: -2.9 held for 80 min, then -2.8 and -2.6 ten minutes apart
        # (old code: +1.2 °C/h from the last two readings only)
        s = LocalForecastTemperatureChangeSensor(hass, entry)
        s._history = [(_minutes(-91), -2.9), (_minutes(-10), -2.8), (NOW, -2.6)]
        s._recalculate(NOW)
        assert 0.0 < s._state < 0.5

    def test_trend_decays_when_the_value_stays_constant(self, hass, entry):
        s = LocalForecastTemperatureChangeSensor(hass, entry)
        s._history = [(_minutes(-120), 0.0), (_minutes(-100), 1.0)]
        s._state = 3.0
        s._recalculate(NOW)
        assert s._state == 0.0

    def test_steady_warming_is_measured(self, hass, entry):
        s = LocalForecastTemperatureChangeSensor(hass, entry)
        s._history = [(_minutes(-m), 10.0 - m / 60.0) for m in range(90, -1, -10)]
        s._recalculate(NOW)
        assert s._state == pytest.approx(1.0, abs=0.1)


class TestPressureTendency:
    def test_held_value_at_window_start(self, hass, entry):
        # 1008 held for hours, 1009 since 30 min: tendency +1.0 hPa / 3 h
        # (old code: 0.67 - scaled over the whole 270 min history)
        s = LocalForecastPressureChangeSensor(hass, entry)
        s._history = [(_minutes(-300), 1008.0), (_minutes(-30), 1009.0)]
        s._recalculate(NOW)
        assert s._state == pytest.approx(1.0)

    def test_constant_pressure_gives_zero(self, hass, entry):
        s = LocalForecastPressureChangeSensor(hass, entry)
        s._history = [(_minutes(-400), 1010.0), (_minutes(-350), 1012.0)]
        s._state = 2.0
        s._recalculate(NOW)
        assert s._state == 0.0


async def test_zero_degrees_is_not_replaced_by_15(hass):
    """0.0 °C is a valid temperature: QNH must use it, not the 15 °C default."""
    from custom_components.local_weather_forecast.sensor import LocalForecastMainSensor

    entry = Mock()
    entry.data = {"pressure_sensor": "sensor.p", "temperature_sensor": "sensor.t",
                  "pressure_type": "absolute", "elevation": 314.0}
    entry.options = {}
    entry.entry_id = "e1"
    from homeassistant.core import State

    states = {
        "sensor.p": State("sensor.p", "970.0", {"unit_of_measurement": "hPa"}),
        "sensor.t": State("sensor.t", "0.0", {"unit_of_measurement": "°C"}),
    }
    hass.states.get = states.get
    hass.data = {}
    sensor = LocalForecastMainSensor(hass, entry)
    sensor._feed_sager = AsyncMock()
    sensor._calculate_temp_short_forecast = AsyncMock(return_value=["unavailable", -1])
    await sensor.async_update()
    assert sensor._temp_history[-1][1] == 0.0


def test_enhanced_text_has_one_full_stop():
    from custom_components.local_weather_forecast.sensor import join_forecast_text

    assert join_forecast_text("Partly cloudy, improving.", ["High humidity"]) == (
        "Partly cloudy, improving. High humidity"
    )
    assert join_forecast_text("Fine", ["High humidity", "Fog"]) == "Fine. High humidity, Fog"
    assert join_forecast_text("Fine!", ["Fog"]) == "Fine! Fog"
    assert join_forecast_text("Fine.", []) == "Fine."


# ----------------------------------------------------- learned correction
def _ver():
    from unittest.mock import MagicMock, patch
    from custom_components.local_weather_forecast.verification import ForecastVerifier
    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        store.return_value.async_load = AsyncMock(return_value=None)
        return ForecastVerifier(MagicMock(), "e")


def test_all_leads_of_one_target_are_one_sample():
    """12 forecasts made for the same hour (leads 13-24) verify one hour of
    weather: they are one sample, so one day cannot fill the statistics."""
    import homeassistant.util.dt as dt_util

    ver = _ver()
    target = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    for lead in range(24, 12, -1):
        ver.record("enhanced", [{"datetime": target.isoformat(), "temperature": 0.0}],
                   now=target - timedelta(hours=lead))
    ver.verify("enhanced", 3.0, now=target + timedelta(minutes=5))
    stat = ver._model("enhanced")["bias"][f"13-24|{dt_util.as_local(target).hour}"]
    assert stat["n"] == 1
    assert stat["mean"] == pytest.approx(3.0)
    assert ver.correction("enhanced", 18, target) == 0.0


async def test_statistics_of_the_old_learning_are_reset():
    ver = _ver()
    ver._store.async_load = AsyncMock(return_value={"models": {"enhanced": {
        "pending": {}, "bias": {"13-24|9": {"mean": 2.7, "mae": 3.0, "mae_shown": 2.6, "n": 132}},
        "last_record": None}}})
    await ver.async_load()
    assert ver._model("enhanced")["bias"] == {}


# ------------------------------------------------- unknown wind direction
@pytest.mark.parametrize("hemisphere", ["north", "south"])
def test_unknown_wind_direction_gives_no_wind_correction(hemisphere):
    from custom_components.local_weather_forecast.zambretti import zambretti_wind_factors
    assert zambretti_wind_factors(None, 8.0, hemisphere) == (0, 0)


@pytest.mark.parametrize("hemisphere", ["north", "south"])
def test_forecast_without_wind_direction_equals_calm(hemisphere):
    from custom_components.local_weather_forecast.forecast_calculator import ZambrettiForecaster
    z = ZambrettiForecaster(hass=None, latitude=-33.9 if hemisphere == "south" else 48.7)
    unknown = z.forecast_hour(pressure=1008.0, wind_direction=None, pressure_change=-1.0,
                              wind_speed=8.0, hemisphere=hemisphere)
    calm = z.forecast_hour(pressure=1008.0, wind_direction=0, pressure_change=-1.0,
                           wind_speed=0.0, hemisphere=hemisphere)
    assert unknown == calm


# ------------------------------------------- text forecasts in one place
class TestTextForecasts:
    Z = ["Fine, possible showers", 10, "K"]
    N = ["Fine weather", 1, "B"]
    SAGER = ["Unsettled, cooler", 5, "Y"]

    def _attrs(self, model, sager=SAGER):
        from custom_components.local_weather_forecast.weather import text_forecast_attributes
        return text_forecast_attributes(
            model, self.Z, self.N, "Partly cloudy, improving. High humidity",
            "Partly cloudy, improving.", sager,
        )

    @pytest.mark.parametrize("model,text", [
        ("zambretti", "Fine, possible showers"),
        ("negretti", "Fine weather"),
        ("enhanced", "Partly cloudy, improving."),
        ("sager", "Unsettled, cooler"),
    ])
    def test_text_of_the_selected_model(self, model, text):
        attrs = self._attrs(model)
        assert attrs["forecast_model"] == model
        assert attrs["forecast_text"] == text
        assert attrs["forecast_enhanced"] == "Partly cloudy, improving. High humidity"

    def test_sager_model_without_sager_falls_back_to_the_ensemble(self):
        assert self._attrs("sager", sager=None)["forecast_text"] == "Partly cloudy, improving."


class TestSagerDetailMirrorsWeather:
    """The Sager detail sensor shows the weather entity's Sager forecast, so
    the two never disagree (they were computed minutes apart before)."""

    async def test_detail_sensor_copies_the_weather_entity(self):
        from types import SimpleNamespace
        from homeassistant.core import State
        from custom_components.local_weather_forecast.sensor import LocalForecastSagerDetailSensor

        weather = State("weather.local_weather_forecast_weather", "cloudy", {
            "forecast_sager": ["Unsettled, cooler", 5, "Y"], "sager_status": "ok",
            "sager_sky_source": "solar", "sager_wind_forecast": "N-NE 4 Bft",
        })
        s = LocalForecastSagerDetailSensor.__new__(LocalForecastSagerDetailSensor)
        s.hass = SimpleNamespace(
            data={}, states=SimpleNamespace(get=lambda eid: weather if eid.startswith("weather.") else None),
            config=SimpleNamespace(latitude=48.7, language="en"),
            config_entries=SimpleNamespace(async_entries=lambda domain: []),
        )
        s.config_entry = SimpleNamespace(entry_id="e", data={"wind_direction_sensor": "sensor.wd"}, options={})
        s._state, s._attributes = None, {}
        await s.async_update()
        assert s.native_value == "Unsettled, cooler"
        assert s.extra_state_attributes == {
            "letter": "Y", "code": 5, "wind_forecast": "N-NE 4 Bft",
            "status": "ok", "sky_source": "solar",
        }


# ------------------------------------------- steady wind for Zambretti/Negretti
def _tracker_with(bearings, speeds, minutes_apart=5):
    from custom_components.local_weather_forecast.sager import SagerTracker
    tr = SagerTracker()
    start = NOW - timedelta(minutes=minutes_apart * (len(bearings) - 1))
    for i, (b, s) in enumerate(zip(bearings, speeds)):
        tr.add(start + timedelta(minutes=minutes_apart * i), 1010.0, b, s)
    return tr


def test_mean_wind_smooths_a_wavering_vane():
    tr = _tracker_with([55, 105] * 4, [1.1, 0.9] * 4)
    bearing, speed = tr.mean_wind(NOW)
    assert 70 <= bearing <= 90
    assert speed == pytest.approx(1.0, abs=0.05)


def test_mean_wind_without_samples_is_unknown():
    from custom_components.local_weather_forecast.sager import SagerTracker
    assert SagerTracker().mean_wind(NOW) == (None, None)


def test_mean_wind_ignores_readings_older_than_30_minutes():
    tr = _tracker_with([270] * 6 + [90] * 7, [5.0] * 6 + [2.0] * 7)
    bearing, speed = tr.mean_wind(NOW)
    assert bearing == pytest.approx(90.0)
    assert speed == pytest.approx(2.0)
