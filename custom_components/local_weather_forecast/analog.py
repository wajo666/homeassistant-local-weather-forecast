"""Analog forecast: what followed the most similar past hours at this station.

The station log (station_log.py) holds this station's own hourly
measurements. For the current hour the k most similar past hours of the same
season are looked up (pressure, its 3-hour tendency, temperature, humidity,
wind direction and time of day). What happened after them - the change of
temperature and pressure 3, 6, 12 and 24 hours later, and how often it rained
- is the analog forecast. It learns this station's local weather (valley,
coast, lee of mountains) that the general barometer rules do not know.

Every feature is scaled by its spread in the log, so hPa, °C and % weigh the
same. Only features measured both now and in the past hour are compared.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import math

from .station_log import HourRecord

ANALOG_LEADS = (3, 6, 12, 24)


@dataclass
class AnalogForecast:
    """Weighted mean of what followed the k nearest analogs."""

    n: int
    temp_delta: dict[int, float]  # °C change after lead hours
    pressure_delta: dict[int, float]  # hPa change after lead hours
    rain_prob: dict[int, float] | None  # % of analogs with rain in the forecast hour at lead 1-24


def _features(rec: HourRecord, when: datetime) -> dict[str, float]:
    hour = 2 * math.pi * (when.hour + when.minute / 60) / 24
    out = {"p": rec.p, "hs": math.sin(hour), "hc": math.cos(hour)}
    for key in ("dp3", "temp", "rh"):
        value = getattr(rec, key)
        if value is not None:
            out[key] = value
    if rec.wd is not None:
        out["ws_"] = math.sin(math.radians(rec.wd))
        out["wc_"] = math.cos(math.radians(rec.wd))
    return out


def _season_distance(a: datetime, b: datetime) -> float:
    diff = abs(a.timetuple().tm_yday - b.timetuple().tm_yday)
    return min(diff, 365.25 - diff)


def find_analogs(
    records: list[HourRecord],
    now_rec: HourRecord,
    k: int = 30,
    season_days: int = 45,
    min_days: int = 30,
) -> AnalogForecast | None:
    """Analog forecast for now_rec, or None while the log is too short."""
    if len({r.t[:10] for r in records}) < min_days:
        return None
    by_time = {r.t: r for r in records}
    now = datetime.fromisoformat(now_rec.t)
    now_features = _features(now_rec, now)

    candidates: list[tuple[HourRecord, datetime, dict[str, float]]] = []
    for rec in records:
        when = datetime.fromisoformat(rec.t)
        if when >= now or _season_distance(when, now) > season_days:
            continue
        if (when + timedelta(hours=max(ANALOG_LEADS))).isoformat() not in by_time:
            continue
        candidates.append((rec, when, _features(rec, when)))
    if len(candidates) < k:
        return None

    # Spread of each feature among the candidates (scale for the distance)
    spread: dict[str, float] = {}
    for key in now_features:
        values = [f[key] for _r, _w, f in candidates if key in f]
        if len(values) < 2:
            continue
        mean = sum(values) / len(values)
        sd = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
        if sd > 0:
            spread[key] = sd

    scored = []
    for rec, when, feats in candidates:
        common = [key for key in spread if key in feats]
        if not common:
            continue
        d = math.sqrt(sum(((feats[key] - now_features[key]) / spread[key]) ** 2 for key in common) / len(common))
        scored.append((d, rec, when))
    if len(scored) < k:
        return None
    scored.sort(key=lambda item: item[0])
    nearest = scored[:k]

    temp_delta: dict[int, float] = {}
    pressure_delta: dict[int, float] = {}
    rain_prob: dict[int, float] = {}
    for lead in ANALOG_LEADS:
        t_sum = t_w = p_sum = p_w = 0.0
        for d, rec, when in nearest:
            weight = 1.0 / (d + 0.1)
            later = by_time.get((when + timedelta(hours=lead)).isoformat())
            if later is not None:
                p_sum += weight * (later.p - rec.p)
                p_w += weight
                if later.temp is not None and rec.temp is not None:
                    t_sum += weight * (later.temp - rec.temp)
                    t_w += weight
        if p_w:
            pressure_delta[lead] = round(p_sum / p_w, 2)
        if t_w:
            temp_delta[lead] = round(t_sum / t_w, 2)

    # Hourly rain chance, like the forecast's precipitation probability: the
    # forecast hour at lead L is [t+L, t+L+1), logged as rain at t+L+1
    for lead in range(1, max(ANALOG_LEADS) + 1):
        r_sum = r_w = 0.0
        rain_valid = 0
        for d, _rec, when in nearest:
            later = by_time.get((when + timedelta(hours=lead + 1)).isoformat())
            if later is None or later.rain_mm is None:
                continue
            weight = 1.0 / (d + 0.1)
            rain_valid += 1
            r_sum += weight * (1.0 if later.rain_mm > 0 else 0.0)
            r_w += weight
        if rain_valid >= k / 2 and r_w:
            rain_prob[lead] = round(100.0 * r_sum / r_w, 1)

    return AnalogForecast(
        n=len(nearest),
        temp_delta=temp_delta,
        pressure_delta=pressure_delta,
        rain_prob=rain_prob or None,
    )


def interpolate_lead(values: dict[int, float], lead: float) -> float | None:
    """Value at any lead 0-24 h: linear between the analog leads (0 at lead 0)."""
    if not values or lead <= 0 or lead > max(ANALOG_LEADS):
        return None
    points = [(0, 0.0)] + sorted(values.items())
    for (l0, v0), (l1, v1) in zip(points, points[1:]):
        if l0 <= lead <= l1:
            return v0 + (v1 - v0) * (lead - l0) / (l1 - l0)
    return None
