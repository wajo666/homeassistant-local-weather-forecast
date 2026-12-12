"""Regression tests for the bugs found in the 3.3.x audit."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
import homeassistant.util.dt as dt_util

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


# ------------------------------------------- one hourly forecast for all entities
def _snapshot_hours(start, probs, temps):
    return [
        {"datetime": (start + timedelta(hours=i)).isoformat(), "precipitation_probability": p, "temperature": t}
        for i, (p, t) in enumerate(zip(probs, temps))
    ]


class TestForecastCache:
    def _store(self, hass, now, probs, temps):
        from custom_components.local_weather_forecast.forecast_cache import store_hourly
        hour0 = now.replace(minute=0, second=0, microsecond=0)
        store_hourly(hass, "e", _snapshot_hours(hour0, probs, temps), now)

    def test_rain_summary_of_the_hourly_forecast(self):
        from types import SimpleNamespace
        from custom_components.local_weather_forecast.forecast_cache import latest_hourly, rain_summary
        hass = SimpleNamespace(data={})
        now = NOW.replace(minute=20)
        self._store(hass, now, [10, 20, 30, 40, 50, 60, 70] + [5] * 20, [0.0] * 27)
        snap = latest_hourly(hass, "e", now)
        assert rain_summary(snap, now) == {"now": 10, "max_6h": 60, "max_24h": 70}

    def test_stale_or_missing_snapshot_is_not_used(self):
        from types import SimpleNamespace
        from custom_components.local_weather_forecast.forecast_cache import latest_hourly
        hass = SimpleNamespace(data={})
        assert latest_hourly(hass, "e", NOW) is None
        self._store(hass, NOW, [10] * 5, [0.0] * 5)
        assert latest_hourly(hass, "e", NOW + timedelta(minutes=45)) is None

    def test_temperature_between_hours_is_interpolated(self):
        from types import SimpleNamespace
        from custom_components.local_weather_forecast.forecast_cache import latest_hourly, temperature_at
        hass = SimpleNamespace(data={})
        now = NOW.replace(minute=0)
        self._store(hass, now, [0] * 5, [0.0, 1.0, 2.0, 4.0, 4.0])
        snap = latest_hourly(hass, "e", now)
        assert temperature_at(snap, now + timedelta(hours=2, minutes=30)) == pytest.approx(3.0)
        assert temperature_at(snap, now + timedelta(hours=30)) is None


def test_hourly_forecast_rains_now_when_the_rain_sensor_does(hass):
    from custom_components.local_weather_forecast.forecast_calculator import (
        HourlyForecastGenerator, PressureModel, TemperatureModel, ZambrettiForecaster,
    )
    from custom_components.local_weather_forecast.const import FORECAST_MODEL_ZAMBRETTI

    def gen(rain):
        return HourlyForecastGenerator(
            hass=hass, pressure_model=PressureModel(1035.0, 0.3),
            temperature_model=TemperatureModel(5.0, 0.0),
            zambretti=ZambrettiForecaster(hass=hass, latitude=48.7),
            wind_direction=None, wind_speed=0.0, latitude=48.7, elevation=314.0,
            current_rain_rate=rain, forecast_model=FORECAST_MODEL_ZAMBRETTI,
        ).generate(hours_count=3, interval_hours=1)

    dry, wet = gen(0.0), gen(1.2)
    assert dry[0]["precipitation_probability"] < 95
    assert wet[0]["precipitation_probability"] >= 95
    assert [f["precipitation_probability"] for f in wet[1:]] == [f["precipitation_probability"] for f in dry[1:]]


def test_kilolux_solar_sensor_is_converted():
    from custom_components.local_weather_forecast.unit_conversion import UnitConverter
    assert UnitConverter.convert_solar_radiation(50.0, "klx") == pytest.approx(50_000 * 0.0079)
    assert UnitConverter.convert_solar_radiation(50_000.0, "lx") == pytest.approx(50_000 * 0.0079)


class TestRainProbabilitySensor:
    def _sensor(self, model="enhanced", snapshot=True, rain="0.0"):
        from types import SimpleNamespace
        from homeassistant.core import State
        from custom_components.local_weather_forecast.sensor import LocalForecastRainProbabilitySensor
        from custom_components.local_weather_forecast.forecast_cache import store_hourly

        now = dt_util.utcnow()
        states = {
            "sensor.local_forecast_zambretti_detail": State("sensor.local_forecast_zambretti_detail", "x", {"rain_prob": [15, 50]}),
            "sensor.local_forecast_neg_zam_detail": State("sensor.local_forecast_neg_zam_detail", "x", {"rain_prob": [10, 20]}),
            "sensor.rain": State("sensor.rain", rain, {"unit_of_measurement": "mm/h"}),
        }
        s = LocalForecastRainProbabilitySensor.__new__(LocalForecastRainProbabilitySensor)
        s.hass = SimpleNamespace(data={}, states=SimpleNamespace(get=states.get),
                                 config=SimpleNamespace(latitude=48.7, language="en"),
                                 config_entries=SimpleNamespace(async_entries=lambda domain: []))
        s.config_entry = SimpleNamespace(entry_id="e", data={"rain_rate_sensor": "sensor.rain"},
                                         options={"forecast_model": model})
        s._state, s._attributes = None, {}
        if snapshot:
            hour0 = now.replace(minute=0, second=0, microsecond=0)
            store_hourly(s.hass, "e", _snapshot_hours(hour0, [12, 30, 44] + [8] * 21, [0.0] * 24), now)
        return s

    async def test_state_is_the_weather_entity_hourly_probability(self):
        s = self._sensor()
        await s.async_update()
        assert s.native_value == 12
        a = s.extra_state_attributes
        assert (a["max_6h"], a["max_24h"], a["source"]) == (44, 44, "hourly_forecast")
        assert (a["zambretti_probability"], a["negretti_probability"]) == (32, 15)

    async def test_without_hourly_forecast_the_barometric_models_are_used(self):
        s = self._sensor(snapshot=False)
        await s.async_update()
        assert s.native_value == round((32.5 + 15) / 2)
        assert s.extra_state_attributes["source"] == "barometric"

    async def test_sager_model_shows_its_weights(self):
        s = self._sensor(model="sager", snapshot=False)
        await s.async_update()
        assert s.extra_state_attributes["zambretti_weight"] == 0.5

    async def test_rain_now_gives_95(self):
        s = self._sensor(rain="0.8")
        await s.async_update()
        assert s.native_value == 95


async def test_short_term_temperature_is_the_hourly_forecast(hass):
    """forecast_temp_short = the weather entity's hourly temperature at the
    Zambretti first time (same correction and continuity as the forecast)."""
    from homeassistant.core import State
    from custom_components.local_weather_forecast.sensor import LocalForecastMainSensor
    from custom_components.local_weather_forecast.forecast_cache import store_hourly

    entry = Mock()
    entry.data = {"pressure_sensor": "sensor.p", "temperature_sensor": "sensor.t", "elevation": 314.0}
    entry.options = {}
    entry.entry_id = "e1"
    states = {
        "sensor.local_forecast_temperaturechange": State("sensor.local_forecast_temperaturechange", "0.5", {}),
        "sensor.local_forecast_zambretti_detail": State(
            "sensor.local_forecast_zambretti_detail", "x",
            {"forecast_number": 4, "first_time": ["11:00", 150.0], "second_time": ["17:00", 510.0]},
        ),
    }
    hass.states.get = states.get
    hass.data = {}
    now = dt_util.utcnow()
    hour0 = now.replace(minute=0, second=0, microsecond=0)
    temps = [float(i) for i in range(24)]
    store_hourly(hass, "e1", _snapshot_hours(hour0, [0] * 24, temps), now)
    sensor = LocalForecastMainSensor(hass, entry)
    result = await sensor._calculate_temp_short_forecast(-2.0)
    expected = ((now + timedelta(minutes=150)) - hour0).total_seconds() / 3600
    assert result[1] == 0
    assert result[0] == pytest.approx(round(expected, 1), abs=0.1)


def test_weather_entity_shares_its_hourly_forecast():
    from types import SimpleNamespace
    from unittest.mock import patch
    from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather
    from custom_components.local_weather_forecast.forecast_cache import latest_hourly

    now = dt_util.utcnow()
    hour0 = now.replace(minute=0, second=0, microsecond=0)
    forecasts = _snapshot_hours(hour0, [20] * 25, [1.0] * 25)
    gen = SimpleNamespace(generate=lambda hours_count, interval_hours: [dict(f) for f in forecasts])
    w = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
    w.hass = SimpleNamespace(data={})
    w._entry = SimpleNamespace(entry_id="e", data={}, options={})
    with patch.object(LocalWeatherForecastWeather, "_create_hourly_generator", return_value=gen), \
         patch("custom_components.local_weather_forecast.weather.async_dispatcher_send") as send:
        w._generate_hourly_with_generator(24)
    snap = latest_hourly(w.hass, "e", dt_util.utcnow())
    assert snap is not None and len(snap.hours) == 24
    send.assert_called_once()


# ------------------------------------------- daily temperatures
def _daily_gen(hass, measured=None):
    from custom_components.local_weather_forecast.forecast_calculator import (
        DailyForecastGenerator, HourlyForecastGenerator, PressureModel, TemperatureModel, ZambrettiForecaster,
    )
    from custom_components.local_weather_forecast.const import FORECAST_MODEL_ZAMBRETTI
    gen = HourlyForecastGenerator(
        hass=hass, pressure_model=PressureModel(1015.0, 0.0),
        temperature_model=TemperatureModel(2.0, 0.0),
        zambretti=ZambrettiForecaster(hass=hass, latitude=48.7),
        wind_direction=None, wind_speed=1.0, latitude=48.7, elevation=314.0,
        current_rain_rate=0.0, forecast_model=FORECAST_MODEL_ZAMBRETTI,
    )
    return DailyForecastGenerator(gen, measured_today=measured).generate(3)


def test_today_uses_the_measured_extremes(hass):
    """Hours already past are measured: today's low/high include them."""
    daily = _daily_gen(hass, measured=(-9.0, 14.0))
    assert daily[0]["templow"] == -9.0
    assert daily[0]["temperature"] == 14.0


def test_today_measured_inside_the_forecast_keeps_the_forecast(hass):
    raw = _daily_gen(hass, measured=(2.0, 2.0))
    assert raw[0]["templow"] <= 2.0 <= raw[0]["temperature"]


def test_today_extremes_from_statistics_rows():
    from custom_components.local_weather_forecast.forecast_calculator import today_extremes
    rows = [{"min": -2.9, "max": -2.5}, {"min": -2.6, "max": -1.1}, {"min": None, "max": None}]
    assert today_extremes(rows, current=-0.5) == (-2.9, -0.5)
    assert today_extremes([], current=None) is None
    assert today_extremes([], current=1.0) == (1.0, 1.0)


class TestDailySmoother:
    def _fc(self, now, highs, lows):
        base = dt_util.as_local(now).replace(hour=12, minute=0, second=0, microsecond=0)
        return [{"datetime": (base + timedelta(days=i)).isoformat(), "temperature": h, "templow": l}
                for i, (h, l) in enumerate(zip(highs, lows))]

    def test_new_forecast_enters_by_a_fifth_per_hour(self):
        from custom_components.local_weather_forecast.forecast_calculator import DailyTemperatureSmoother
        sm = DailyTemperatureSmoother()
        now = dt_util.utcnow()
        sm.apply(self._fc(now, [5, 4, 3], [0, -1, -2]), now)
        out = sm.apply(self._fc(now, [9, 9, 8], [0, 4, 3]), now + timedelta(hours=1))
        assert out[0]["temperature"] == 9          # today: not smoothed
        assert out[1]["temperature"] == pytest.approx(5.0)   # 4 + 0.2 * (9 - 4)
        assert out[1]["templow"] == pytest.approx(0.0)       # -1 + 0.2 * 5
        assert out[2]["temperature"] == pytest.approx(4.0)

    def test_frequent_requests_equal_one_hourly_update(self):
        from custom_components.local_weather_forecast.forecast_calculator import DailyTemperatureSmoother
        sm = DailyTemperatureSmoother()
        now = dt_util.utcnow()
        sm.apply(self._fc(now, [5, 4, 3], [0, -1, -2]), now)
        for m in (10, 20, 30, 40, 50, 60):
            out = sm.apply(self._fc(now, [5, 9, 3], [0, -1, -2]), now + timedelta(minutes=m))
        assert out[1]["temperature"] == pytest.approx(5.0, abs=0.05)

    def test_after_a_long_gap_the_forecast_is_taken_as_is(self):
        from custom_components.local_weather_forecast.forecast_calculator import DailyTemperatureSmoother
        sm = DailyTemperatureSmoother()
        now = dt_util.utcnow()
        sm.apply(self._fc(now, [5, 4, 3], [0, -1, -2]), now)
        out = sm.apply(self._fc(now, [5, 9, 3], [0, -1, -2]), now + timedelta(hours=4))
        assert out[1]["temperature"] == 9

    def test_low_never_above_high(self):
        from custom_components.local_weather_forecast.forecast_calculator import DailyTemperatureSmoother
        sm = DailyTemperatureSmoother()
        now = dt_util.utcnow()
        sm.apply(self._fc(now, [5, 0, 3], [0, -1, -2]), now)
        out = sm.apply(self._fc(now, [5, 10, 3], [0, 9, -2]), now + timedelta(hours=1))
        assert out[1]["templow"] <= out[1]["temperature"]


def test_weather_daily_uses_measured_today_and_smoothing():
    from unittest.mock import patch
    from custom_components.local_weather_forecast import weather as wmod
    from custom_components.local_weather_forecast.forecast_calculator import DailyTemperatureSmoother

    seen = {}

    class FakeDaily:
        def __init__(self, gen, climatology=None, wet_day_frequency=None, measured_today=None):
            seen["measured"] = measured_today

        def generate(self, days):
            return [{"datetime": "x", "temperature": 1.0, "templow": 0.0}]

    w = wmod.LocalWeatherForecastWeather.__new__(wmod.LocalWeatherForecastWeather)
    w._station_climate = None
    w._verifier = None
    w._daily_smoother = DailyTemperatureSmoother()
    today = dt_util.as_local(dt_util.utcnow()).date()
    w._measured_today = (today, (-3.0, 4.0))
    with patch.object(wmod.LocalWeatherForecastWeather, "_create_hourly_generator", return_value=object()), \
         patch.object(wmod, "DailyForecastGenerator", FakeDaily), \
         patch.object(DailyTemperatureSmoother, "apply", side_effect=lambda f, now: f) as smooth:
        w._generate_advanced_daily_forecast(3)
    assert seen["measured"] == (-3.0, 4.0)
    smooth.assert_called_once()

    w._measured_today = (today - timedelta(days=1), (-3.0, 4.0))   # yesterday's: not used
    with patch.object(wmod.LocalWeatherForecastWeather, "_create_hourly_generator", return_value=object()), \
         patch.object(wmod, "DailyForecastGenerator", FakeDaily):
        w._generate_advanced_daily_forecast(3)
    assert seen["measured"] is None
