"""Hourly log of this station's own measurements (input of the analog forecast).

Once an hour the weather entity stores one record: sea-level pressure, its
3-hour tendency, temperature, humidity, wind and whether it rained in the hour
that just ended. Up to two years are kept. On first start the log can be
filled from the recorder's long-term statistics (hourly means), so the analog
forecast does not have to wait months for its history.

Only the station's own sensors are used. A value the station does not measure
stays None - in particular rain is None without a rain sensor, never "dry".
"""
from __future__ import annotations

from collections import Counter
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.helpers.storage import Store

from .calculations import calculate_sea_level_pressure
from .const import DOMAIN, PRESSURE_TYPE_RELATIVE, SENSOR_QC_LIMITS

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# Two years of hourly records
MAX_RECORDS = 17520
# Store writes are delayed and merged (seconds)
SAVE_DELAY = 300
# Units the recorder converts the statistics to (its unit classes)
IMPORT_UNITS = {"pressure": "hPa", "temperature": "°C", "speed": "m/s"}
# Unheated rain gauges miss snow: colder hours are not judged (°C) unless
# the gauge is heated
RAIN_JUDGE_MIN_TEMP = 2.0


@dataclass
class HourRecord:
    """One hour of station measurements (None = not measured)."""

    t: str  # ISO hour, UTC
    p: float  # sea-level pressure, hPa
    dp3: float | None = None  # 3-hour pressure change, hPa
    temp: float | None = None  # °C
    rh: float | None = None  # %
    wd: float | None = None  # wind direction, degrees
    ws: float | None = None  # wind speed, m/s
    # Precipitation in the hour ending at t: 1.0 wet, 0.0 dry, None unknown
    # (no rain sensor, sensor unavailable, or too cold for an unheated gauge)
    rain_mm: float | None = None
    cloud: float | None = None  # cloud cover, %


def _record_from_list(row: Any) -> HourRecord | None:
    if not isinstance(row, list) or len(row) != 9:
        return None
    try:
        t = str(row[0])
        if datetime.fromisoformat(t).tzinfo is None:
            return None  # all records are UTC; a naive time cannot be compared
        values = [None if v is None else float(v) for v in row[1:]]
    except (TypeError, ValueError):
        return None
    if values[0] is None:
        return None
    return HourRecord(t, *values)  # type: ignore[arg-type]


class StationLog:
    """Hourly station records, persisted in a Store."""

    def __init__(self, hass: Any, entry_id: str) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.station_log",
            serialize_in_event_loop=False,
        )
        self._records: list[HourRecord] = []
        self._index: dict[str, int] = {}
        self._day_counts: Counter[str] = Counter()

    async def async_load(self) -> None:
        """Load the stored records (garbage rows are skipped)."""
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Station log could not be loaded: %s", err)
            stored = None
        rows = stored.get("records") if isinstance(stored, dict) else None
        records = [r for r in map(_record_from_list, rows or []) if r is not None]
        records.sort(key=lambda r: r.t)
        self._records = []
        self._index = {}
        for rec in records:
            if rec.t not in self._index:
                self._index[rec.t] = len(self._records)
                self._records.append(rec)
        self._day_counts = Counter(r.t[:10] for r in self._records)

    def _save(self) -> None:
        # The data function runs in a worker thread: hand it a snapshot
        snapshot = tuple(self._records)
        self._store.async_delay_save(
            lambda: {"records": [list(astuple(r)) for r in snapshot]}, SAVE_DELAY
        )

    def _trim(self) -> bool:
        excess = len(self._records) - MAX_RECORDS
        if excess <= 0:
            return False
        for r in self._records[:excess]:
            day = r.t[:10]
            self._day_counts[day] -= 1
            if self._day_counts[day] <= 0:
                del self._day_counts[day]
        del self._records[:excess]
        return True

    def _add(self, rec: HourRecord) -> bool:
        if rec.t in self._index:
            return False
        in_order = not self._records or rec.t > self._records[-1].t
        self._records.append(rec)
        self._day_counts[rec.t[:10]] += 1
        if not in_order:
            self._records.sort(key=lambda r: r.t)
        trimmed = self._trim()
        if in_order and not trimmed:
            self._index[rec.t] = len(self._records) - 1
        else:
            self._index = {r.t: i for i, r in enumerate(self._records)}
        return True

    def _add_many(self, records: list[HourRecord]) -> int:
        """Add many records with one sort and one index rebuild."""
        new = []
        seen = set(self._index)
        for rec in records:
            if rec.t not in seen:
                seen.add(rec.t)
                new.append(rec)
        if not new:
            return 0
        self._records.extend(new)
        self._day_counts.update(r.t[:10] for r in new)
        self._records.sort(key=lambda r: r.t)
        self._trim()
        self._index = {r.t: i for i, r in enumerate(self._records)}
        return len(new)

    def record(self, rec: HourRecord) -> bool:
        """Store one hour (each hour only once). Returns True if stored."""
        if not self._add(rec):
            return False
        self._save()
        return True

    def records(self) -> list[HourRecord]:
        return list(self._records)

    def get(self, t: str) -> HourRecord | None:
        i = self._index.get(t)
        return self._records[i] if i is not None else None

    def days(self) -> int:
        """Number of calendar days (UTC) with at least one record."""
        return len(self._day_counts)

    # ------------------------------------------------------------- import
    async def async_import_statistics(
        self,
        hass: Any,
        sensors: dict[str, str | None],
        days: int = 365,
        *,
        now: datetime | None = None,
        pressure_type: str = PRESSURE_TYPE_RELATIVE,
        elevation: float = 0.0,
        heated_gauge: bool = False,
    ) -> int:
        """Fill the log from the recorder's hourly statistics.

        sensors: "pressure", "temperature", "humidity", "wind_speed",
        "rain_rate" (and "wind_direction", which is not imported: hourly
        means of an angle are meaningless). Sensors without statistics are
        skipped. Returns the number of hours imported. heated_gauge: the
        rain gauge measures snow too, so cold hours are judged.
        """
        now = (now or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
        pressure_id = sensors.get("pressure")
        if not pressure_id:
            return 0
        ids = {
            key: sid for key, sid in sensors.items()
            if sid and key in ("pressure", "temperature", "humidity", "wind_speed", "rain_rate")
        }
        try:
            # The recorder converts from the unit in its own metadata, so the
            # source sensors need not have a state yet (start-up) and a
            # display unit changed later does not matter
            stats = await get_instance(hass).async_add_executor_job(
                statistics_during_period,
                hass, now - timedelta(days=days), now, set(ids.values()), "hour",
                IMPORT_UNITS, {"mean", "max"},
            )
        except Exception as err:  # noqa: BLE001 - recorder missing or not ready
            _LOGGER.debug("Station log import skipped: %s", err)
            return 0
        stats = stats or {}

        def _series(key: str, kind: str | None, field: str = "mean") -> dict[str, float]:
            sid = ids.get(key)
            rows = stats.get(sid, []) if sid else []
            if sid and not rows:
                _LOGGER.debug("Station log import: no statistics for %s", sid)
            limits = SENSOR_QC_LIMITS.get(kind) if kind and kind != "pressure" else None
            out: dict[str, float] = {}
            for row in rows:
                value = row.get(field)
                start = row.get("start")
                if value is None or start is None:
                    continue
                if isinstance(start, datetime):
                    start_dt = start.astimezone(timezone.utc)
                else:
                    start_dt = datetime.fromtimestamp(float(start), timezone.utc)
                end = (start_dt + timedelta(hours=1)).isoformat()
                value = float(value)
                if limits is not None and not limits[0] <= value <= limits[1]:
                    continue  # not convertible to the expected unit, or a bad reading
                out[end] = value
            return out

        pressure = _series("pressure", "pressure")
        temperature = _series("temperature", "temperature")
        humidity = _series("humidity", "humidity")
        wind_speed = _series("wind_speed", "wind_speed")
        rain_max = _series("rain_rate", None, field="max")
        has_rain = bool(ids.get("rain_rate")) and bool(rain_max)

        sea_level: dict[str, float] = {}
        p_min, p_max = SENSOR_QC_LIMITS["pressure"]
        for t, p in pressure.items():
            if pressure_type != PRESSURE_TYPE_RELATIVE and elevation:
                p = calculate_sea_level_pressure(p, temperature.get(t, 15.0), elevation)
            if p_min <= p <= p_max:
                sea_level[t] = round(p, 2)

        rows: list[HourRecord] = []
        for t in sorted(sea_level):
            p = sea_level[t]
            before = (datetime.fromisoformat(t) - timedelta(hours=3)).isoformat()
            dp3 = round(p - sea_level[before], 2) if before in sea_level else None
            temp = temperature.get(t)
            rain = None
            if has_rain and t in rain_max and (heated_gauge or temp is None or temp > RAIN_JUDGE_MIN_TEMP):
                rain = 1.0 if rain_max[t] > 0 else 0.0
            rows.append(HourRecord(
                t=t, p=p, dp3=dp3,
                temp=None if temp is None else round(temp, 2),
                rh=None if humidity.get(t) is None else round(humidity[t], 1),
                ws=None if wind_speed.get(t) is None else round(wind_speed[t], 2),
                rain_mm=rain,
            ))
        imported = self._add_many(rows)
        if imported:
            self._save()
        _LOGGER.debug("Station log: %d hours imported from recorder statistics", imported)
        return imported
