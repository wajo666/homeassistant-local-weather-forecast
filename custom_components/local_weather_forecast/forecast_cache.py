"""The weather entity's latest hourly forecast, shared with the sensors.

The weather entity makes the hourly forecast (learned corrections, analog,
rain calibration, Sager vote). The sensors that show a single number from
it - rain probability and the short-term temperature - read it here instead
of computing their own, so the sensors and the weather card agree.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .const import DOMAIN

# A snapshot older than this is not used (the weather entity refreshes it
# every 10 minutes and on every forecast request)
MAX_AGE = timedelta(minutes=30)


@dataclass
class HourlySnapshot:
    """Hourly forecast points: (time, temperature °C, precipitation probability %)."""

    made: datetime
    hours: list[tuple[datetime, float | None, int | None]]


def hourly_signal(entry_id: str) -> str:
    """Dispatcher signal sent when a new hourly forecast is stored."""
    return f"{DOMAIN}_hourly_{entry_id}"


def _cache(hass: Any) -> dict:
    return hass.data.setdefault(f"{DOMAIN}_hourly", {})


def store_hourly(hass: Any, entry_id: str, forecasts: list[dict], now: datetime) -> None:
    """Keep the hourly forecast of a config entry (forecast dicts as the weather entity returns them)."""
    hours = []
    for f in forecasts or []:
        try:
            when = datetime.fromisoformat(f["datetime"])
        except (KeyError, TypeError, ValueError):
            continue
        hours.append((when, f.get("temperature"), f.get("precipitation_probability")))
    if hours:
        _cache(hass)[entry_id] = HourlySnapshot(made=now, hours=hours)


def latest_hourly(hass: Any, entry_id: str, now: datetime) -> HourlySnapshot | None:
    """The stored hourly forecast, or None when there is none or it is stale."""
    snap = _cache(hass).get(entry_id)
    if snap is None or not timedelta(0) <= now - snap.made <= MAX_AGE:
        return None
    return snap


def rain_summary(snap: HourlySnapshot, now: datetime) -> dict[str, int] | None:
    """Precipitation probability of the current hour and the maxima of 6 and 24 hours."""
    hour0 = now.replace(minute=0, second=0, microsecond=0)
    ahead = [(t, p) for t, _temp, p in snap.hours if p is not None and t >= hour0]
    if not ahead:
        return None

    def _max(hours: int) -> int:
        return max(int(p) for t, p in ahead if t < hour0 + timedelta(hours=hours))

    return {"now": int(ahead[0][1]), "max_6h": _max(6), "max_24h": _max(24)}


def temperature_at(snap: HourlySnapshot, when: datetime) -> float | None:
    """Forecast temperature at a time, linear between the hourly points."""
    points = [(t, temp) for t, temp, _p in snap.hours if temp is not None]
    for (t1, v1), (t2, v2) in zip(points, points[1:]):
        if t1 <= when <= t2:
            span = (t2 - t1).total_seconds()
            if span <= 0:
                return float(v1)
            return float(v1) + (float(v2) - float(v1)) * (when - t1).total_seconds() / span
    return None
