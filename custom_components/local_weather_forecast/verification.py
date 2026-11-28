"""Forecast verification and self-calibration (learning from own errors).

Every hour the integration stores its raw hourly temperature forecast for the
next 24 hours. When a forecast hour arrives, the measured temperature is
compared with every prediction made for that hour. The mean error is kept per
lead time (how far ahead) and per local hour of day, so systematic errors of
the formulas at this particular station (microclimate, sensor placement,
valley inversions, urban heat...) are learned and subtracted from future
forecasts.

Only the station's own sensor is used - no external forecast service.
Statistics are kept separately per forecast model (Zambretti, Negretti-Zambra,
Enhanced); switching the model starts a fresh calibration.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# Exponential moving average weight of a new error (≈ last 10-20 samples)
EMA_ALPHA = 0.1
# Samples per bucket before a correction is applied
MIN_SAMPLES = 10
# Shrinkage: correction = mean_error * n / (n + SHRINK)
SHRINK = 10
# Largest correction ever applied (°C)
MAX_CORRECTION = 4.0
# Predictions for hours that were not verified within this time are dropped
PENDING_MAX_AGE = timedelta(hours=3)
# Lead-time buckets in hours (inclusive ranges)
LEAD_BUCKETS = ((1, 3), (4, 6), (7, 12), (13, 24))


def lead_bucket(lead_hours: int) -> str | None:
    """Return the bucket key for a lead time, or None if out of range."""
    for low, high in LEAD_BUCKETS:
        if low <= lead_hours <= high:
            return f"{low}-{high}"
    return None


class ForecastVerifier:
    """Learns the station-specific temperature forecast error."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.verification"
        )
        self._data: dict[str, Any] = {"models": {}}

    async def async_load(self) -> None:
        """Load stored statistics."""
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Verification store could not be loaded: %s", err)
            stored = None
        if isinstance(stored, dict) and isinstance(stored.get("models"), dict):
            self._data = stored

    def _model(self, model: str) -> dict[str, Any]:
        models = self._data.setdefault("models", {})
        return models.setdefault(model, {"pending": {}, "bias": {}, "last_record": None})

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._data, 30)

    # ------------------------------------------------------------------ record
    def record(self, model: str, forecasts: list[dict], now: datetime | None = None) -> bool:
        """Store the raw hourly temperatures of a forecast (once per hour).

        Args:
            model: Forecast model name
            forecasts: Hourly forecast dicts with "datetime" (ISO, hour aligned),
                "temperature" (as shown, after correction) and optionally
                "raw_temperature" (before correction)
            now: Current time (UTC); defaults to now

        Returns:
            True if the forecast was recorded
        """
        now = now or dt_util.utcnow()
        hour0 = now.replace(minute=0, second=0, microsecond=0)
        m = self._model(model)
        if m.get("last_record") == hour0.isoformat():
            return False

        pending: dict[str, list] = m["pending"]
        for f in forecasts:
            try:
                target = dt_util.as_utc(datetime.fromisoformat(f["datetime"]))
                shown = float(f["temperature"])
                raw = float(f.get("raw_temperature", shown))
            except (KeyError, TypeError, ValueError):
                continue
            lead = round((target - hour0).total_seconds() / 3600)
            if lead_bucket(lead) is None:
                continue
            pending.setdefault(target.isoformat(), []).append([lead, round(raw, 2), round(shown, 2)])

        m["last_record"] = hour0.isoformat()
        self._save()
        return True

    # ------------------------------------------------------------------ verify
    def verify(self, model: str, measured_temp: float, now: datetime | None = None) -> int:
        """Compare predictions for the current hour with the measured value.

        Returns:
            Number of predictions verified
        """
        now = now or dt_util.utcnow()
        m = self._model(model)
        pending: dict[str, list] = m["pending"]
        bias: dict[str, dict] = m["bias"]
        verified = 0

        for key in list(pending):
            try:
                target = datetime.fromisoformat(key)
            except ValueError:
                pending.pop(key, None)
                continue
            age = now - target
            if age < timedelta(0):
                continue  # still in the future
            if age > PENDING_MAX_AGE:
                pending.pop(key, None)  # missed, too old to verify fairly
                continue
            if age > timedelta(minutes=30):
                pending.pop(key, None)  # measured value no longer representative
                continue

            local_hour = dt_util.as_local(target).hour
            for entry in pending.pop(key):
                lead, raw = entry[0], entry[1]
                shown = entry[2] if len(entry) > 2 else raw
                bucket = lead_bucket(int(lead))
                if bucket is None:
                    continue
                error = float(measured_temp) - float(raw)          # learns the formula error
                shown_error = float(measured_temp) - float(shown)  # what the user saw
                stat = bias.setdefault(
                    f"{bucket}|{local_hour}",
                    {"mean": 0.0, "mae": 0.0, "mae_shown": 0.0, "n": 0},
                )
                n = stat["n"]
                # Plain mean for the first samples, EMA afterwards
                alpha = max(EMA_ALPHA, 1.0 / (n + 1))
                stat["mean"] = round(stat["mean"] + alpha * (error - stat["mean"]), 3)
                stat["mae"] = round(stat["mae"] + alpha * (abs(error) - stat["mae"]), 3)
                stat["mae_shown"] = round(
                    stat.get("mae_shown", stat["mae"]) + alpha * (abs(shown_error) - stat.get("mae_shown", stat["mae"])), 3
                )
                stat["n"] = n + 1
                verified += 1

        if verified:
            self._save()
        return verified

    # -------------------------------------------------------------- correction
    def correction(self, model: str, lead_hours: int, target: datetime) -> float:
        """Learned correction (°C) to ADD to a raw forecast temperature."""
        bucket = lead_bucket(int(lead_hours))
        if bucket is None:
            return 0.0
        stat = self._model(model)["bias"].get(f"{bucket}|{dt_util.as_local(target).hour}")
        if not stat or stat["n"] < MIN_SAMPLES:
            return 0.0
        corr = stat["mean"] * stat["n"] / (stat["n"] + SHRINK)
        return max(-MAX_CORRECTION, min(MAX_CORRECTION, corr))

    def summary(self, model: str) -> dict[str, Any]:
        """Sample-weighted accuracy summary for attributes."""
        bias = self._model(model)["bias"]
        total = sum(s["n"] for s in bias.values())
        if total == 0:
            return {"samples": 0, "mae": None, "mae_raw": None, "mean_error": None}
        mae_raw = sum(s["mae"] * s["n"] for s in bias.values()) / total
        mae = sum(s.get("mae_shown", s["mae"]) * s["n"] for s in bias.values()) / total
        mean = sum(s["mean"] * s["n"] for s in bias.values()) / total
        return {
            "samples": total,
            "mae": round(mae, 2),          # error of the forecast as shown
            "mae_raw": round(mae_raw, 2),  # error of the uncorrected formulas
            "mean_error": round(mean, 2),  # + = formulas too cold, - = too warm
        }
