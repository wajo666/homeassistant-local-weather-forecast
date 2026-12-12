"""Diurnal persistence: yesterday's curve at the station plus today's anomaly.

A simple, strong reference forecast for the temperature: the hour of the
next day repeats the same hour of the last measured day, shifted by how much
warmer or colder it is now than 24 hours ago. That shift fades with the lead
time (weather changes), the daily shape stays the one of this very station:
coast, valley, desert or tropics, sea breeze or fog, with no formula behind
it. It is blended into the forecast only after its verified error proved
smaller than the forecast's own (see ForecastVerifier.persistence_weight).
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import math

from homeassistant.util import dt as dt_util

# Share of the current anomaly left after each hour (0.9 ** 12 ≈ 0.28)
PERSISTENCE_DECAY = 0.9


def diurnal_persistence(
    get_record: Callable[[str], object | None],
    now_temp: float | None,
    now: datetime,
    hours: int,
) -> dict[int, float]:
    """Reference temperature per lead hour (1..hours) from the station log.

    get_record: returns the logged hour record for a UTC ISO hour (or None).
    Leads without a logged reference hour are left out.
    """
    if now_temp is None:
        return {}
    hour0 = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0)

    def _temp(when: datetime) -> float | None:
        rec = get_record(when.isoformat())
        value = getattr(rec, "temp", None) if rec is not None else None
        return float(value) if isinstance(value, (int, float)) else None

    ref_now = _temp(hour0 - timedelta(hours=24))
    if ref_now is None:
        return {}
    anomaly = float(now_temp) - ref_now
    out: dict[int, float] = {}
    for lead in range(1, hours + 1):
        days_back = math.ceil(lead / 24)
        ref = _temp(hour0 + timedelta(hours=lead - 24 * days_back))
        if ref is not None:
            out[lead] = ref + anomaly * PERSISTENCE_DECAY ** lead
    return out
