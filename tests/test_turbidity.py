"""Monthly Linke turbidity for the station location (NASA POWER clear-sky climatology)."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast.turbidity import (
    DEFAULT_LINKE_TURBIDITY,
    TurbidityClimatology,
    clear_sky_daily_kwh,
    fit_linke_turbidity,
    grid_cell,
    parse_power_response,
    turbidity_for_day,
)

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# NASA POWER climatology (2001-2025), CLRSKY_SFC_SW_DWN in kWh/m²/day, 48.5 N 21.0 E
CENTRAL_EUROPE = [1.6694, 2.7737, 4.373, 6.0048, 7.2557, 7.6834,
                  7.3274, 6.2671, 4.8209, 3.1754, 1.8754, 1.3625]


def _power_json(values):
    return {"properties": {"parameter": {"CLRSKY_SFC_SW_DWN": {
        **{m: v for m, v in zip(MONTHS, values)}, "ANN": 4.5}}}}


class TestFit:
    def test_round_trip(self):
        daily = clear_sky_daily_kwh(4.2, 48.2, 300, 196)
        assert fit_linke_turbidity(daily, 48.2, 300, 196) == pytest.approx(4.2, abs=0.02)

    def test_central_europe_summer_is_hazier_than_winter(self):
        july = fit_linke_turbidity(CENTRAL_EUROPE[6], 48.5, 300, 196)
        december = fit_linke_turbidity(CENTRAL_EUROPE[11], 48.5, 300, 349)
        assert july == pytest.approx(4.7, abs=0.15)
        assert december == pytest.approx(3.05, abs=0.15)

    def test_polar_night_has_no_value(self):
        assert fit_linke_turbidity(0.0, 80.0, 0, 355) is None

    @pytest.mark.parametrize("daily", [None, -999.0, float("nan")])
    def test_missing_value(self, daily):
        assert fit_linke_turbidity(daily, 48.5, 300, 196) is None

    def test_result_kept_in_physical_range(self):
        # Far more than any clear sky can give: clamp, do not run off
        assert fit_linke_turbidity(30.0, 48.5, 300, 196) >= 1.5
        assert fit_linke_turbidity(0.5, 48.5, 300, 196) <= 8.0


class TestGridCell:
    @pytest.mark.parametrize("lat,lon,cell", [
        (48.2, 21.8, (48.5, 21.5)),
        (48.9, 21.1, (48.5, 21.5)),
        (-33.9, 151.2, (-33.5, 151.5)),
        (0.0, -0.3, (0.5, -0.5)),
        (89.99, 179.99, (89.5, 179.5)),
    ])
    def test_centre_of_one_degree_cell(self, lat, lon, cell):
        # Only the 1° cell the data has anyway is sent, never the exact location
        assert grid_cell(lat, lon) == cell


class TestParse:
    def test_twelve_months(self):
        assert parse_power_response(_power_json(CENTRAL_EUROPE)) == CENTRAL_EUROPE

    def test_fill_value_is_missing(self):
        values = list(CENTRAL_EUROPE)
        values[0] = -999.0
        assert parse_power_response(_power_json(values))[0] is None

    @pytest.mark.parametrize("data", [None, {}, {"properties": {}}, "x", {"properties": {"parameter": {}}}])
    def test_garbage(self, data):
        assert parse_power_response(data) is None


class TestInterpolation:
    def test_mid_month_is_the_month_value(self):
        monthly = [3.0] * 12
        monthly[6] = 5.0
        assert turbidity_for_day(monthly, datetime(2026, 7, 15).timetuple().tm_yday) == pytest.approx(5.0)

    def test_between_months(self):
        monthly = [3.0] * 12
        monthly[6] = 5.0
        value = turbidity_for_day(monthly, datetime(2026, 7, 30).timetuple().tm_yday)
        assert 3.0 < value < 5.0

    def test_wraps_over_new_year(self):
        monthly = [3.0] * 12
        monthly[0], monthly[11] = 2.0, 4.0
        value = turbidity_for_day(monthly, 365)
        assert 2.0 < value < 4.0


class _Response:
    def __init__(self, data, status=200):
        self._data, self.status = data, status

    async def json(self, content_type=None):
        return self._data

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(self.status)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, data=None, error=None):
        self.data, self.error, self.urls = data, error, []

    def get(self, url, **kwargs):
        self.urls.append((url, kwargs.get("params")))
        if self.error:
            raise self.error
        return _Response(self.data)


def _climatology(stored=None):
    clim = TurbidityClimatology.__new__(TurbidityClimatology)
    clim._store = MagicMock()

    async def _load():
        return stored

    async def _save(data):
        clim.saved = data

    clim._store.async_load = _load
    clim._store.async_save = _save
    clim._data = None
    clim._hass = None
    clim._cell = None
    clim.saved = None
    return clim


class TestClimatology:
    async def test_without_data_uses_default(self):
        clim = _climatology()
        await clim.async_load()
        assert clim.value(datetime(2026, 7, 15)) == DEFAULT_LINKE_TURBIDITY
        assert clim.needs_fetch(48.2, 21.8)

    async def test_fetch_stores_monthly_values(self):
        clim = _climatology()
        await clim.async_load()
        session = _Session(_power_json(CENTRAL_EUROPE))
        assert await clim.async_fetch(session, 48.2, 21.8, 300)
        url, params = session.urls[0]
        assert "power.larc.nasa.gov" in url
        assert (params["latitude"], params["longitude"]) == (48.5, 21.5)
        assert clim.saved["cell"] == [48.5, 21.5]
        assert clim.value(datetime(2026, 7, 15)) == pytest.approx(4.7, abs=0.2)
        assert clim.value(datetime(2026, 1, 15)) == pytest.approx(2.9, abs=0.2)
        assert not clim.needs_fetch(48.2, 21.8)

    async def test_failed_fetch_keeps_default(self):
        clim = _climatology()
        await clim.async_load()
        assert not await clim.async_fetch(_Session(error=OSError("offline")), 48.2, 21.8, 300)
        assert clim.saved is None
        assert clim.value(datetime(2026, 7, 15)) == DEFAULT_LINKE_TURBIDITY

    async def test_garbage_response_keeps_default(self):
        clim = _climatology()
        await clim.async_load()
        assert not await clim.async_fetch(_Session({"messages": ["error"]}), 48.2, 21.8, 300)
        assert clim.value(datetime(2026, 7, 15)) == DEFAULT_LINKE_TURBIDITY

    async def test_stored_values_used_without_network(self):
        clim = _climatology({"cell": [48.5, 21.5], "tl": [2.9] * 6 + [4.7] + [3.0] * 5})
        await clim.async_load()
        assert not clim.needs_fetch(48.2, 21.8)
        assert clim.value(datetime(2026, 7, 15)) == pytest.approx(4.7)

    async def test_moved_station_fetches_again(self):
        clim = _climatology({"cell": [48.5, 21.5], "tl": [3.0] * 12})
        await clim.async_load()
        assert clim.needs_fetch(-33.9, 151.2)
        # Values of another place are not used meanwhile
        clim.set_location(-33.9, 151.2)
        assert clim.value(datetime(2026, 7, 15)) == DEFAULT_LINKE_TURBIDITY

    @pytest.mark.parametrize("stored", [{"cell": [48.5, 21.5], "tl": [3.0] * 5}, {"tl": "x"}, "junk"])
    async def test_corrupt_store_ignored(self, stored):
        clim = _climatology(stored)
        await clim.async_load()
        assert clim.value(datetime(2026, 7, 15)) == DEFAULT_LINKE_TURBIDITY


def _max(ent):
    return ent._solar_transparency(*ent._states)


class TestWeatherUsesClimatology:
    def _entity(self, turbidity):
        from custom_components.local_weather_forecast.weather import LocalWeatherForecastWeather

        ent = LocalWeatherForecastWeather.__new__(LocalWeatherForecastWeather)
        hass = MagicMock()
        hass.config.elevation = 300
        sun = SimpleNamespace(state="above_horizon", attributes={"elevation": 30.0})
        solar = SimpleNamespace(state="400", attributes={"unit_of_measurement": "W/m²"})
        hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else solar
        ent.hass = hass
        ent._get_config = lambda key: "sensor.solar"
        ent._validate_sensor_value = lambda value, kind, eid: value
        ent._states = (solar, sun)
        if turbidity is not None:
            ent._turbidity = SimpleNamespace(value=lambda when: turbidity)
        return ent

    def test_hazier_month_lowers_the_clear_sky(self):
        _, default_max = _max(self._entity(None))
        _, hazy_max = _max(self._entity(4.7))
        assert hazy_max < default_max * 0.95

    def test_default_without_climatology(self):
        _, default_max = _max(self._entity(None))
        _, same_max = _max(self._entity(DEFAULT_LINKE_TURBIDITY))
        assert same_max == pytest.approx(default_max)
