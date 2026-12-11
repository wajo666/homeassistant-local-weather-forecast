"""Fixes from the one-year backtest and the world-wide edge-case sweep."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.local_weather_forecast import solar


# ---------------------------------------------------------------- day / night
@pytest.mark.parametrize(
    ("when", "lat", "lon", "up"),
    [
        # Sydney: 07:00 local on 16 Jan is 20:00 UTC on 15 Jan (day)
        (datetime(2026, 1, 15, 20, 0, tzinfo=timezone.utc), -33.87, 151.21, True),
        # Sydney: 23:00 local (12:00 UTC) is night
        (datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc), -33.87, 151.21, False),
        # Los Angeles: 16:00 local on 15 Jan is 00:00 UTC on 16 Jan (day)
        (datetime(2026, 1, 16, 0, 0, tzinfo=timezone.utc), 34.05, -118.24, True),
        # Tromso polar night at local noon
        (datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc), 69.65, 18.96, False),
        # Tromso midnight sun at local midnight
        (datetime(2026, 6, 15, 23, 0, tzinfo=timezone.utc), 69.65, 18.96, True),
        # Kosice winter: 08:30 local day, 17:00 local night
        (datetime(2026, 12, 11, 7, 30, tzinfo=timezone.utc), 48.72, 21.21, True),
        (datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc), 48.72, 21.21, False),
    ],
)
def test_is_sun_up_any_place(when, lat, lon, up):
    assert solar.is_sun_up(when, lat, lon) is up


def _generator(lat, lon, now_state="below_horizon"):
    from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator
    hass = MagicMock()
    hass.config = SimpleNamespace(latitude=lat, longitude=lon, elevation=0)
    hass.states.get.return_value = SimpleNamespace(state=now_state, attributes={})
    gen = HourlyForecastGenerator.__new__(HourlyForecastGenerator)
    gen.hass = hass
    gen.latitude = lat
    gen.longitude = lon
    return gen


def test_hourly_night_uses_sun_position_not_utc_date():
    gen = _generator(-33.87, 151.21)
    # Sydney morning (UTC evening of the previous date) must be day
    assert gen._is_night(datetime(2030, 1, 15, 21, 0, tzinfo=timezone.utc)) is False
    assert gen._is_night(datetime(2030, 1, 15, 13, 0, tzinfo=timezone.utc)) is True


def test_hourly_night_polar():
    gen = _generator(69.65, 18.96)
    assert gen._is_night(datetime(2030, 1, 15, 11, 0, tzinfo=timezone.utc)) is True
    assert gen._is_night(datetime(2030, 6, 15, 23, 0, tzinfo=timezone.utc)) is False
