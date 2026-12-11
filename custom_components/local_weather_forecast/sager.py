"""Sager Weathercaster.

The Sager Weathercaster (R. M. Sager, 1942) forecasts the weather for the next
12-24 hours from five observations at one place:

* wind direction (8 compass points) and how it changed over ~6 hours
  (steady, veering = clockwise, backing = counter-clockwise),
* sea-level pressure (8 levels) and its change over ~6 hours (5 classes),
* the state of the sky (clear ... overcast, or raining).

Each combination is looked up in a fixed table (sager_table.py, EPL-2.0 data
from the openHAB project). The answer is a forecast letter (fair, unsettled,
showers, precipitation, ...) plus the expected wind velocity and direction.

The thresholds follow the openHAB implementation of the same table; the code
here is an independent implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from .forecast_data import SAGER_FORECAST_TEXTS
from .sager_table import SAGER_TABLE

# Pressure levels 1..8 (sea-level hPa, lower bound of each level)
_PRESSURE_LEVELS = (1029.46, 1019.3, 1012.53, 1005.76, 999.0, 988.8, 975.28)

# 6-hour pressure change classes 1..5 (hPa): rising fast ... falling fast
_PRESSURE_TRENDS = (1.4, 0.68, -0.68, -1.4)

# Wind changes of more than this many degrees count as veering/backing
WIND_SHIFT_DEG = 45.0

WIND_STEADY = 1
WIND_VEERING = 2
WIND_BACKING = 3

# Compass order per climate zone; index 0 is the first letter group (A/B/C)
_DIRS_POLAR_TROPICAL_NORTH = ("S", "SW", "W", "NW", "N", "NE", "E", "SE")
_DIRS_TEMPERATE_NORTH = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
_DIRS_POLAR_TROPICAL_SOUTH = ("N", "NW", "W", "SW", "S", "SE", "E", "NE")
_DIRS_TEMPERATE_SOUTH = ("S", "SE", "E", "NE", "N", "NW", "W", "SW")
_COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")

# Table letter for direction index 0..7, one letter per wind trend:
# position 0 = backing, 1 = steady, 2 = veering
_DIRECTION_LETTERS = ("ABC", "DEF", "GHJ", "KLM", "NOP", "QRS", "TUV", "WXY")
_TREND_POSITION = {WIND_BACKING: 0, WIND_STEADY: 1, WIND_VEERING: 2}
CALM_LETTER = "Z"

# Sager forecast letter -> LWF forecast code (0-25). Each Sager category gets
# the centre of the LWF band with the same meaning (see forecast_mapping.py):
# fair -> 1 (sunny), fair later -> 5/8 (partly cloudy), unsettled -> 13 and
# improving precipitation -> 12 (cloudy), precipitation with or before
# improvement -> 16-19, steady precipitation -> 22 (rain).
SAGER_LETTER_TO_CODE: dict[str, int] = {
    "A": 1, "B": 1, "C": 1,
    "X": 8, "Y": 5, "W": 8,
    "D": 13, "E": 13, "F": 13,
    "T": 12, "U": 12,
    "R": 16, "S": 16,
    "G": 17, "H": 17,
    "J": 18, "K": 18, "L": 18,
    "P": 19,
    "M": 22, "N": 22,
}


@dataclass(frozen=True)
class SagerResult:
    """One Sager forecast.

    letter:    forecast letter (A = fair ... M = precipitation, see sager_text)
    velocity:  expected wind velocity letter (N, F, S, G, W, H, D, U)
    wind_from: expected wind direction 1-8 (compass pair) or 9 (variable)
    wind_to:   second direction when the wind is expected to shift, else None
    code:      the forecast on the LWF 0-25 scale (None if not mapped)
    """

    letter: str
    velocity: str
    wind_from: str
    wind_to: str | None
    code: int | None = None


def sager_pressure_level(qnh_hpa: float) -> int:
    """Pressure level 1 (high) .. 8 (very low) from sea-level pressure."""
    for level, bound in enumerate(_PRESSURE_LEVELS, start=1):
        if qnh_hpa > bound:
            return level
    return 8


def sager_pressure_trend(delta_6h_hpa: float) -> int:
    """1 rising fast, 2 rising, 3 steady, 4 falling, 5 falling fast."""
    for trend, bound in enumerate(_PRESSURE_TRENDS, start=1):
        if delta_6h_hpa > bound:
            return trend
    return 5


def sager_wind_trend(old_deg: float, new_deg: float) -> int:
    """Steady, veering (clockwise) or backing, from two wind directions."""
    delta = ((new_deg - old_deg + 540.0) % 360.0) - 180.0
    if abs(delta) <= WIND_SHIFT_DEG:
        return WIND_STEADY
    return WIND_VEERING if delta > 0 else WIND_BACKING


def sager_sky_level(
    cloud_cover_pct: float | None, raining: bool, condition: str | None
) -> tuple[int | None, str]:
    """Sky level 1 clear .. 4 overcast, 5 raining, and where it came from.

    Measured cloud cover wins over the condition LWF shows; rain measured by
    a rain sensor wins over both.
    """
    if raining:
        return 5, "rain_sensor"
    if cloud_cover_pct is not None:
        if cloud_cover_pct > 80:
            return 4, "solar"
        if cloud_cover_pct > 50:
            return 3, "solar"
        if cloud_cover_pct > 20:
            return 2, "solar"
        return 1, "solar"
    if condition in ("sunny", "clear-night"):
        return 1, "condition"
    if condition == "partlycloudy":
        return 2, "condition"
    if condition in ("cloudy", "fog"):
        return 4, "condition"
    return None, "none"


def _zone_directions(latitude: float) -> tuple[str, ...]:
    if latitude >= 66.6:
        return _DIRS_POLAR_TROPICAL_NORTH
    if latitude >= 23.5:
        return _DIRS_TEMPERATE_NORTH
    if latitude >= 0:
        return _DIRS_POLAR_TROPICAL_NORTH
    if latitude > -23.5:
        return _DIRS_POLAR_TROPICAL_SOUTH
    if latitude > -66.6:
        return _DIRS_TEMPERATE_SOUTH
    return _DIRS_POLAR_TROPICAL_SOUTH


def sager_direction_index(bearing_deg: float, latitude: float) -> int:
    """Index 0..7 of the wind direction in the table order of the climate zone."""
    point = _COMPASS[int(math.floor((bearing_deg % 360.0) / 45.0 + 0.5)) % 8]
    return _zone_directions(latitude).index(point)


def sager_lookup(
    direction_index: int | None,
    wind_trend: int,
    pressure_level: int,
    pressure_trend: int,
    sky_level: int,
    calm: bool,
) -> SagerResult | None:
    """Look the observation up in the Sager table.

    Calm wind uses the "Z" row, which needs no direction. Without a direction
    and with wind blowing there is no forecast.
    """
    if calm:
        letter = CALM_LETTER
    elif direction_index is None or wind_trend not in _TREND_POSITION:
        return None
    else:
        letter = _DIRECTION_LETTERS[direction_index][_TREND_POSITION[wind_trend]]
    value = SAGER_TABLE.get(f"{letter}{pressure_level}{pressure_trend}{sky_level}")
    if not value:
        return None
    return SagerResult(
        letter=value[0],
        velocity=value[1],
        wind_from=value[2],
        wind_to=value[3] if len(value) > 3 else None,
        code=SAGER_LETTER_TO_CODE.get(value[0]),
    )


def sager_text(letter: str, lang_index: int) -> str:
    """Forecast text of a Sager letter (language index as in forecast_data)."""
    texts = SAGER_FORECAST_TEXTS.get(letter)
    if not texts:
        return letter
    return texts[lang_index] if 0 <= lang_index < len(texts) else texts[1]
