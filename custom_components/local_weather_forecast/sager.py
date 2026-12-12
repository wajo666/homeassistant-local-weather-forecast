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

import bisect
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.components.recorder import get_instance, history

from .const import (
    CONF_ENABLE_SAGER,
    CONF_LATITUDE,
    CONF_WIND_DIRECTION_SENSOR,
    DEFAULT_ENABLE_SAGER,
    DEFAULT_LATITUDE,
    DOMAIN,
    SENSOR_QC_LIMITS,
)
from .forecast_data import SAGER_FORECAST_TEXTS
from .sager_table import SAGER_TABLE

_LOGGER = logging.getLogger(__name__)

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
    if condition in ("cloudy", "fog", "windy-variant"):
        return 4, "condition"
    if condition == "windy":
        return 2, "condition"
    if condition in _PRECIPITATION_CONDITIONS:
        return 5, "condition"
    return None, "none"


# Conditions with precipitation (sky level 5, "raining")
_PRECIPITATION_CONDITIONS = (
    "rainy", "pouring", "snowy", "snowy-rainy", "lightning-rainy", "lightning", "hail",
)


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


def _zone_mirrored(latitude: float) -> bool:
    """True when the zone's direction order runs anticlockwise (southern zones).

    The table is for the temperate north; in a mirrored zone a clockwise
    (veering) shift corresponds to a backing shift in the table.
    """
    dirs = _zone_directions(latitude)
    i = dirs.index("N")
    return dirs[(i + 1) % 8] == "NW"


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


# ---------------------------------------------------------------------------
# Tracker: keeps the last hours of pressure and wind for the 6-hour changes
# ---------------------------------------------------------------------------

# Changes are measured over this window (Sager's observation period)
WINDOW = timedelta(hours=6)
# The oldest sample must be at least this old, else the change is incomplete
MIN_AGE = timedelta(hours=5)
# Samples older than this are dropped
KEEP = timedelta(hours=7)
# At most one stored sample per this interval
MIN_SPACING = timedelta(minutes=5)
# Wind below this (m/s) is calm (Beaufort 0): the "Z" row, direction not needed
CALM_MS = 0.3
# A wind vane gap up to this long keeps the last measured direction
BEARING_HOLD = timedelta(minutes=30)
# Wind direction = vector mean of the vane readings over this period
BEARING_MEAN = timedelta(minutes=30)
# A new compass point is taken only when the mean direction is this far
# past the edge of the previous point's sector (no flipping at the edge)
DIRECTION_HYSTERESIS_DEG = 10.0

STATUS_OK = "ok"
STATUS_WARMING_UP = "warming_up"
STATUS_NO_WIND_DIRECTION = "no_wind_direction"
STATUS_NO_SKY = "no_sky"
STATUS_NO_FORECAST = "no_forecast"
STATUS_DISABLED = "disabled"

_Sample = tuple[datetime, float, "float | None", "float | None"]


def _valid_bearing(bearing: float | None) -> float | None:
    try:
        value = float(bearing)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(value) or not 0.0 <= value <= 360.0:
        return None
    return value % 360.0


class SagerTracker:
    """Pressure and wind samples of one config entry, and the Sager forecast."""

    def __init__(self) -> None:
        self._samples: list[_Sample] = []
        self._compass_point: int | None = None  # 0 = N, 1 = NE, ... 7 = NW

    def add(
        self,
        now: datetime,
        qnh: float,
        bearing: float | None,
        wind_speed_ms: float | None,
    ) -> None:
        """Store a reading (sea-level pressure, wind direction and speed)."""
        sample = (now, float(qnh), _valid_bearing(bearing), wind_speed_ms)
        if self._samples and now < self._samples[-1][0]:
            return  # older than what we have (out of order)
        # Keep stored samples at least MIN_SPACING apart, but the newest
        # sample always current: replace the last one only while it is
        # within MIN_SPACING of the one before it
        if len(self._samples) >= 2 and now - self._samples[-2][0] < MIN_SPACING:
            self._samples[-1] = sample
        else:
            self._samples.append(sample)
        self._samples = [s for s in self._samples if now - s[0] <= KEEP]

    async def async_bootstrap(
        self,
        hass: Any,
        pressure_entity: str,
        wind_dir_entity: str,
        now: datetime,
    ) -> None:
        """Fill the last hours from the recorder, so a restart needs no warm-up.

        Recorder states are steps (a value holds until the next change), so
        both series are sampled every MIN_SPACING with the value in force at
        that time; an unavailable wind vane gives no bearing for that time.
        """
        start = now - KEEP

        def _read(entity_id: str) -> list[tuple[datetime, float | None]]:
            result = history.state_changes_during_period(hass, start, now, entity_id)
            steps = []
            for state in (result or {}).get(entity_id, []):
                try:
                    value = float(state.state)
                except (TypeError, ValueError):
                    value = None
                steps.append((state.last_updated, value))
            steps.sort(key=lambda step: step[0])
            return steps

        try:
            recorder = get_instance(hass)
            pressures = await recorder.async_add_executor_job(_read, pressure_entity)
            bearings = await recorder.async_add_executor_job(_read, wind_dir_entity)
        except Exception as err:  # recorder not ready or not installed
            _LOGGER.debug("Sager bootstrap skipped: %s", err)
            return

        def _value_at(steps, times, when):
            i = bisect.bisect_right(times, when) - 1
            return steps[i][1] if i >= 0 else None

        p_times = [t for t, _v in pressures]
        b_times = [t for t, _v in bearings]
        samples: list[_Sample] = []
        when = start
        while when <= now:
            qnh = _value_at(pressures, p_times, when)
            if qnh is not None:
                samples.append((when, qnh, _valid_bearing(_value_at(bearings, b_times, when)), None))
            when += MIN_SPACING
        # Readings fed since start-up are newer than the recorder grid
        last = samples[-1][0] if samples else None
        newer = [x for x in self._samples if last is None or x[0] > last]
        self._samples = []
        for sample in samples + newer:
            self.add(*sample)
        _LOGGER.debug("Sager bootstrap: %d samples from the recorder", len(samples))

    @property
    def latest_pressure(self) -> float | None:
        """Last sea-level pressure (hPa) fed to the tracker."""
        return self._samples[-1][1] if self._samples else None

    @property
    def latest_wind_speed(self) -> float | None:
        """Last measured wind speed (m/s), if a wind speed sensor feeds it."""
        return self._samples[-1][3] if self._samples else None

    def _oldest_in_window(self, now: datetime, need_bearing: bool) -> _Sample | None:
        for sample in self._samples:
            age = now - sample[0]
            if MIN_AGE <= age <= WINDOW + MIN_SPACING and (
                not need_bearing or sample[2] is not None
            ):
                return sample
        return None

    def _mean_bearing(self, start: datetime, end: datetime) -> float | None:
        """Vector mean of the wind directions measured from start to end."""
        x = y = 0.0
        count = 0
        for when, _qnh, bearing, _speed in self._samples:
            if bearing is None or not start <= when <= end:
                continue
            x += math.sin(math.radians(bearing))
            y += math.cos(math.radians(bearing))
            count += 1
        if not count or math.hypot(x, y) < 1e-6 * count:
            return None
        return math.degrees(math.atan2(x, y)) % 360.0

    def mean_wind(self, now: datetime) -> tuple[float | None, float | None]:
        """Wind of the last BEARING_MEAN: (vector-mean direction, mean speed m/s).

        A light wind wavers by tens of degrees from minute to minute; the
        barometric forecasters' wind corrections use this mean so their text
        does not flip with each gust. None = nothing measured in that time.
        """
        start = now - BEARING_MEAN
        bearing = self._mean_bearing(start, now)
        speeds = [s[3] for s in self._samples if s[3] is not None and start <= s[0] <= now]
        speed = sum(speeds) / len(speeds) if speeds else None
        return bearing, speed

    def _direction_index(self, bearing: float, latitude: float) -> int:
        """Table direction for a bearing, holding the previous compass point near an edge."""
        point = int(math.floor(bearing / 45.0 + 0.5)) % 8
        previous = self._compass_point
        if previous is not None and previous != point:
            off = abs(((bearing - previous * 45.0 + 540.0) % 360.0) - 180.0)
            if off <= 22.5 + DIRECTION_HYSTERESIS_DEG:
                point = previous
        self._compass_point = point
        return sager_direction_index(point * 45.0, latitude)

    def predict(
        self, now: datetime, latitude: float, sky_level: int | None
    ) -> tuple[SagerResult | None, str]:
        """Sager forecast from the stored samples, and a status for the UI."""
        if not self._samples:
            return None, STATUS_WARMING_UP
        latest = self._samples[-1]
        calm = latest[3] is not None and latest[3] < CALM_MS
        if latest[2] is None and not calm:
            # Short vane gap: keep the last direction measured within BEARING_HOLD
            held = next(
                (s for s in reversed(self._samples)
                 if s[2] is not None and latest[0] - s[0] <= BEARING_HOLD),
                None,
            )
            if held is None:
                return None, STATUS_NO_WIND_DIRECTION
            latest = (latest[0], latest[1], held[2], latest[3])
        old = self._oldest_in_window(now, need_bearing=not calm)
        if old is None:
            return None, STATUS_WARMING_UP
        if sky_level is None:
            return None, STATUS_NO_SKY

        if calm:
            direction, wind_trend = None, WIND_STEADY
        else:
            new_bearing = self._mean_bearing(latest[0] - BEARING_MEAN, latest[0]) or latest[2]
            old_bearing = self._mean_bearing(old[0], old[0] + BEARING_MEAN) or old[2]
            direction = self._direction_index(new_bearing, latitude)
            wind_trend = sager_wind_trend(old_bearing, new_bearing)
            if _zone_mirrored(latitude) and wind_trend != WIND_STEADY:
                wind_trend = WIND_BACKING if wind_trend == WIND_VEERING else WIND_VEERING
        result = sager_lookup(
            direction,
            wind_trend,
            sager_pressure_level(latest[1]),
            sager_pressure_trend(latest[1] - old[1]),
            sky_level,
            calm,
        )
        if result is None:
            return None, STATUS_NO_FORECAST
        return result, STATUS_OK


def sager_latitude(data: dict, hass: Any) -> float:
    """Latitude for the Sager zone: config, else HA's location, else default.

    0.0 (the equator) is a valid latitude, so only None counts as unset.
    """
    latitude = data.get(CONF_LATITUDE)
    if latitude is None:
        latitude = getattr(getattr(hass, "config", None), "latitude", None)
    return DEFAULT_LATITUDE if latitude is None else float(latitude)


def rain_rate_is_raining(state_value: Any) -> bool:
    """True when a rain rate reading is valid (QC range) and above zero."""
    try:
        value = float(state_value)
    except (TypeError, ValueError):
        return False
    if math.isnan(value) or math.isinf(value):
        return False
    qc_min, qc_max = SENSOR_QC_LIMITS["precipitation"]
    return qc_min <= value <= qc_max and value > 0


def get_sager_tracker(hass: Any, entry_id: str) -> SagerTracker:
    """The tracker of a config entry (shared by all its entities)."""
    trackers = hass.data.setdefault(f"{DOMAIN}_sager", {})
    if entry_id not in trackers:
        trackers[entry_id] = SagerTracker()
    return trackers[entry_id]


# ---------------------------------------------------------------------------
# Entry level helpers: one call for the entities, and the UI attributes
# ---------------------------------------------------------------------------

# Sager forecasts the next 12-24 hours; later hours get no Sager vote
SAGER_MAX_LEAD_HOURS = 24

# Beaufort scale upper bounds (m/s) of forces 0..11
_BEAUFORT_MS = (0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7)
# Sager velocity letters with a fixed force; N/D/U are relative to now
_VELOCITY_BEAUFORT = {"F": 4, "S": 6, "G": 8, "W": 10, "H": 12}
_VELOCITY_CHANGE = {"N": 1, "D": -1, "U": 0}


def _beaufort(speed_ms: float) -> int:
    for force, bound in enumerate(_BEAUFORT_MS):
        if speed_ms < bound:
            return force
    return 12


def _direction_pair(digit: str, directions: tuple[str, ...]) -> str:
    if digit == "9" or not digit.isdigit() or not 1 <= int(digit) <= 8:
        return "variable"
    i = int(digit) - 1
    return f"{directions[i]}-{directions[(i + 1) % 8]}"


def sager_wind_text(result: SagerResult, latitude: float, current_ms: float | None) -> str:
    """Expected wind, e.g. "SW-W 6 Bft" or "N-NE > E-SE 4 Bft"."""
    directions = _zone_directions(latitude)
    text = _direction_pair(result.wind_from, directions)
    if result.wind_to:
        text += f" > {_direction_pair(result.wind_to, directions)}"
    force = _VELOCITY_BEAUFORT.get(result.velocity)
    if force is None and result.velocity in _VELOCITY_CHANGE and current_ms is not None:
        force = max(0, min(12, _beaufort(current_ms) + _VELOCITY_CHANGE[result.velocity]))
    return f"{text} {force} Bft" if force is not None else text


def entry_sager_forecast(
    hass: Any,
    entry_id: str,
    data: Any,
    now: datetime,
    latitude: float,
    *,
    cloud_cover: float | None,
    raining: bool,
    condition: str | None,
    condition_source: str = "condition",
    fallback_condition: str | None = None,
) -> tuple[SagerResult | None, str, str]:
    """Sager forecast of a config entry: (result, status, sky source).

    condition_source names where `condition` came from ("condition" = the
    weather entity, "pressure" = sager_condition_from_pressure).
    """
    if not data.get(CONF_ENABLE_SAGER, DEFAULT_ENABLE_SAGER):
        return None, STATUS_DISABLED, "none"
    if not data.get(CONF_WIND_DIRECTION_SENSOR):
        return None, STATUS_NO_WIND_DIRECTION, "none"
    sky, source = sager_sky_level(cloud_cover, raining, condition)
    if source == "condition":
        source = condition_source
    elif sky is None and fallback_condition is not None:
        # Condition without a sky level (e.g. "exceptional"): rough sky from pressure
        sky, source = sager_sky_level(None, False, fallback_condition)
        if sky is not None:
            source = "pressure"
    result, status = get_sager_tracker(hass, entry_id).predict(now, latitude, sky)
    return result, status, source


def sager_attributes(
    result: SagerResult | None,
    status: str,
    sky_source: str,
    latitude: float,
    lang_index: int,
    current_ms: float | None = None,
) -> dict[str, Any]:
    """State attributes describing the Sager forecast (also when it is not running)."""
    return {
        "forecast_sager": (
            [sager_text(result.letter, lang_index), result.code, result.letter]
            if result is not None
            else None
        ),
        "sager_status": status,
        "sager_sky_source": sky_source,
        "sager_wind_forecast": (
            sager_wind_text(result, latitude, current_ms) if result is not None else None
        ),
    }


def sager_condition_from_pressure(p0: float | None) -> str | None:
    """Rough sky from sea-level pressure, used only when nothing better exists.

    Same thresholds as the main sensor's current condition: >= 1023 hPa
    clear, 1015-1023 partly cloudy, below that overcast.
    """
    if p0 is None:
        return None
    if p0 >= 1023:
        return "sunny"
    if p0 >= 1015:
        return "partlycloudy"
    return "cloudy"


def models_used(forecast_model: str, sager_running: bool) -> list[str]:
    """Forecast models that voted for the shown forecast."""
    if forecast_model == "zambretti":
        return ["zambretti"]
    if forecast_model == "negretti":
        return ["negretti"]
    if forecast_model == "sager":
        # The Sager model falls back to the Zambretti + Negretti mean
        return ["sager"] if sager_running else ["zambretti", "negretti"]
    return ["zambretti", "negretti"] + (["sager"] if sager_running else [])


def ensemble_sager_vote(forecast_model: str, sager_code: int | None) -> int | None:
    """Sager code for the Zambretti + Negretti ensemble (Enhanced model only)."""
    return sager_code if forecast_model == "enhanced" else None


def sager_model_current(
    forecast_model: str, result: SagerResult | None, lang_index: int
) -> tuple[str, int] | None:
    """(text, code) shown by the Sager model; None = use the Z+N mean instead."""
    if forecast_model != "sager" or result is None or result.code is None:
        return None
    return sager_text(result.letter, lang_index), result.code
