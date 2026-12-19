"""Forecast verification and self-calibration (learning from own errors).

Every hour the integration stores its raw hourly temperature forecast for the
next 24 hours. When a forecast hour arrives, the measured temperature is
compared with every prediction made for that hour. The mean error is kept per
lead time (how far ahead) and per local hour of day, so systematic errors of
the formulas at this particular station (microclimate, sensor placement,
valley inversions, urban heat...) are learned and subtracted from future
forecasts.

The same is done for the precipitation probability when a rain sensor is
configured (learn_rain / rain_probability): how often it actually rained when
a given probability was forecast, so the general probabilities adapt to the
station's climate. And for the pressure trend (learn_pressure /
pressure_persistence): how much of a measured 3-hour tendency really
continues over the next 3-24 hours.

Only the station's own sensors are used - no external forecast service.
Statistics are kept separately per forecast model (Zambretti, Negretti-Zambra,
Enhanced); switching the model starts a fresh calibration.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# Exponential moving average weight of a new error (≈ last 10-20 samples).
# One sample = one verified hour of one lead bucket: all forecasts of a
# bucket made for the same hour verify the same weather and count once,
# so the statistics remember about the last 10-20 days.
EMA_ALPHA = 0.1
# Version of the temperature statistics: older ones (each lead a sample,
# learned on the formulas before 3.3.1) are dropped and learned anew
BIAS_VERSION = 2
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


# Daily high/low learning (error of the daily forecast itself: the high of a
# smoothed hourly curve misses hot afternoons, the low misses cold mornings)
DAILY_BUCKET_H = 3        # issue hours are grouped by 3 h of local time
DAILY_EMA = 0.05          # ~20 days of memory, follows the seasons
DAILY_MIN_SAMPLES = 10    # verified days per lead and issue hour before use
DAILY_SHRINK = 10
DAILY_MAX_CORRECTION = 4.0
DAILY_PENDING_DAYS = 5    # forecasts of days not verified by then are dropped
DAILY_TODAY_LAST_HOUR = 12  # today is corrected until noon; later the measured values rule


# Precipitation probability learning
# The forecasts of one hour for the leads of one bucket share the outcome, so a
# verified hour counts once per lead bucket (each lead 1/k of it), not k times
RAIN_MIN_SAMPLES = 30   # verified hours per bin before calibrating
RAIN_SHRINK = 50        # weight of the general probability (pseudo-hours)
RAIN_MAX_N = 500        # hours; older hours fade out (counts halved) - seasons change
RAIN_BRIER_WINDOW = 500  # the Brier score is a moving average over ~this many hours
RAIN_VERSION = 2        # 2 = bins counted in hours (1 = every lead counted)

# Pressure persistence learning
PRESSURE_LEADS = (3, 6, 12, 24)
PRESSURE_MIN_TENDENCY = 1.6  # hPa/3h - below that the trend is "steady"
PRESSURE_MIN_SAMPLES = 20
PRESSURE_SHRINK = 20
PRESSURE_MAX_N = 500

# Analog forecast: verified pairs (analog vs. current calculation, same hours)
ANALOG_MIN_SAMPLES = 100  # checked hours before the analog may change the forecast
ANALOG_WEIGHT = 0.5       # share of the analog when it has the smaller error
ANALOG_MAX_N = 2000       # hours; older hours fade out (sums halved)
ANALOG_MAX_LEAD = 24

# Diurnal persistence (yesterday's curve + anomaly): verified like the analog,
# then weighted by the errors, w = err_forecast / (err_forecast + err_persistence)
PERSISTENCE_MAX_WEIGHT = 0.8

# MOS for the precipitation probability (online logistic regression)
MOS_MIN_SAMPLES = 200     # checked hours per lead bucket before MOS may be used
MOS_STEP = 0.02           # SGD learning rate
MOS_L2 = 1e-3             # pull towards the starting weights (= raw probability)
MOS_BRIER_WINDOW = 500    # Brier scores are moving averages over ~this many hours
MOS_DEFAULT_MODEL = "enhanced"


def _logit(p: float) -> float:
    p = min(0.98, max(0.02, p))
    return math.log(p / (1 - p))


def rain_mos_features(
    raw_prob: float,
    dp3: float | None,
    rh: float | None,
    temp: float | None,
    dewpoint: float | None,
    wd: float | None,
    cloud: float | None,
) -> list[float]:
    """MOS predictors for one forecast hour (13 numbers).

    [1, logit(raw), dp3/3, (rh-75)/15, (temp-dewpoint)/5, sin wd, cos wd,
    cloud/100] plus 1/0 indicators of whether the pressure tendency, humidity,
    dew point spread, wind direction and cloud cover were measured; a missing
    input is 0 and its indicator 0. raw_prob is in %.
    """
    has_dp3 = dp3 is not None
    has_rh = rh is not None
    has_spread = temp is not None and dewpoint is not None
    has_wd = wd is not None
    has_cloud = cloud is not None
    return [
        1.0,
        _logit(float(raw_prob) / 100.0),
        float(dp3) / 3.0 if has_dp3 else 0.0,
        (float(rh) - 75.0) / 15.0 if has_rh else 0.0,
        (float(temp) - float(dewpoint)) / 5.0 if has_spread else 0.0,
        math.sin(math.radians(float(wd))) if has_wd else 0.0,
        math.cos(math.radians(float(wd))) if has_wd else 0.0,
        float(cloud) / 100.0 if has_cloud else 0.0,
        1.0 if has_dp3 else 0.0,
        1.0 if has_rh else 0.0,
        1.0 if has_spread else 0.0,
        1.0 if has_wd else 0.0,
        1.0 if has_cloud else 0.0,
    ]


# Starting weights: MOS begins as the raw probability itself
MOS_START = [0.0, 1.0] + [0.0] * 11


def _rain_counts_to_hours(stats: dict[str, dict]) -> None:
    """Rescale rain bins counted per forecast lead (RAIN_VERSION 1) to hours."""
    widths = {f"{low}-{high}": high - low + 1 for low, high in LEAD_BUCKETS}
    for key, stat in stats.items():
        if key == "_all":
            # ~one forecast per lead and hour: n / 24 hours of moving average
            stat.setdefault("hours", round(stat.get("n", 0) / LEAD_BUCKETS[-1][1]))
            continue
        width = widths.get(key.split("|")[0])
        if width and isinstance(stat, dict):
            stat["n"] = round(stat.get("n", 0.0) / width, 4)
            stat["wet"] = round(stat.get("wet", 0.0) / width, 4)


def lead_bucket(lead_hours: int) -> str | None:
    """Return the bucket key for a lead time, or None if out of range."""
    for low, high in LEAD_BUCKETS:
        if low <= lead_hours <= high:
            return f"{low}-{high}"
    return None


def _forecast_day(forecast: dict):
    """Local calendar date of a daily forecast entry (None if unreadable)."""
    try:
        return dt_util.as_local(datetime.fromisoformat(forecast["datetime"])).date()
    except (KeyError, TypeError, ValueError):
        return None


class DailyExtremesLearner:
    """Learns the error of the daily high/low per lead day and issue hour.

    Every hour the daily forecast (before this correction) is stored; when a
    day is over its measured high/low are compared with all forecasts made
    for it. Forecasts of one lead day from the same 3-hour issue window count
    as one sample per day. The correction is a shrunk moving mean, so it
    follows the seasons.
    """

    def __init__(self, state: dict) -> None:
        self.state = state
        state.setdefault("pending", {})
        state.setdefault("stats", {})

    @staticmethod
    def _key(lead: int, local_hour: int) -> str:
        return f"{int(lead)}|{int(local_hour) // DAILY_BUCKET_H}"

    def record(self, daily: list, now: datetime, lead_of=None) -> None:
        """Store the raw high/low of every forecast day (leads 0-2)."""
        local = dt_util.as_local(now)
        pending = self.state["pending"]
        for f in daily:
            day = _forecast_day(f)
            try:
                high, low = float(f["temperature"]), float(f["templow"])
            except (KeyError, TypeError, ValueError):
                continue
            if day is None:
                continue
            lead = lead_of(f) if lead_of is not None else (day - local.date()).days
            if not 0 <= lead <= 2:
                continue
            cell = pending.setdefault(day.isoformat(), {}).setdefault(
                self._key(lead, local.hour), [0.0, 0.0, 0]
            )
            cell[0] += high
            cell[1] += low
            cell[2] += 1
        oldest = (local.date() - timedelta(days=DAILY_PENDING_DAYS)).isoformat()
        for day in [d for d in pending if d < oldest]:
            pending.pop(day, None)

    def pending_days(self, before: str) -> list[str]:
        """Recorded days earlier than `before` (ISO date) that wait for verification."""
        return sorted(d for d in self.state["pending"] if d < before)

    def verify(self, day: str, measured_high: float, measured_low: float) -> int:
        """Learn from a finished day; returns the number of cells updated."""
        cells = self.state["pending"].pop(day, {})
        stats = self.state["stats"]
        for key, (sum_high, sum_low, count) in cells.items():
            if not count:
                continue
            stat = stats.setdefault(key, {"max": 0.0, "min": 0.0, "n": 0})
            alpha = max(DAILY_EMA, 1.0 / (stat["n"] + 1))
            stat["max"] = round(stat["max"] + alpha * (measured_high - sum_high / count - stat["max"]), 3)
            stat["min"] = round(stat["min"] + alpha * (measured_low - sum_low / count - stat["min"]), 3)
            stat["n"] += 1
        return len(cells)

    def correction(self, lead: int, local_hour: int) -> tuple[float, float]:
        """(high, low) correction in °C to add; (0, 0) until learned."""
        stat = self.state["stats"].get(self._key(lead, local_hour))
        if not stat or stat["n"] < DAILY_MIN_SAMPLES:
            return 0.0, 0.0
        k = stat["n"] / (stat["n"] + DAILY_SHRINK)

        def _cap(v: float) -> float:
            return round(max(-DAILY_MAX_CORRECTION, min(DAILY_MAX_CORRECTION, v * k)), 2)

        return _cap(stat["max"]), _cap(stat["min"])

    def apply(self, daily: list, now: datetime, measured_today=None) -> list:
        """Corrected copies of the daily forecast entries."""
        local = dt_util.as_local(now)
        out = []
        for f in daily:
            day = _forecast_day(f)
            high, low = f.get("temperature"), f.get("templow")
            if day is None or high is None or low is None:
                out.append(f)
                continue
            lead = (day - local.date()).days
            use = 0 <= lead <= 2 and (lead > 0 or local.hour < DAILY_TODAY_LAST_HOUR)
            d_high, d_low = self.correction(lead, local.hour) if use else (0.0, 0.0)
            high, low = high + d_high, low + d_low
            if lead == 0 and measured_today is not None:
                low = min(low, measured_today[0])    # already measured today
                high = max(high, measured_today[1])
            low = min(low, high)
            out.append({**f, "temperature": round(high, 1), "templow": round(low, 1)})
        return out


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
            for m in self._data["models"].values():
                if isinstance(m, dict) and m.get("bias_version") != BIAS_VERSION:
                    m["bias"] = {}
                    m["bias_version"] = BIAS_VERSION

    def _model(self, model: str) -> dict[str, Any]:
        models = self._data.setdefault("models", {})
        m = models.setdefault(
            model, {"pending": {}, "bias": {}, "last_record": None, "bias_version": BIAS_VERSION,
                    "rain_version": RAIN_VERSION}
        )
        m.setdefault("pending_rain", {})
        m.setdefault("rain", {})
        m.setdefault("mos", {})
        if m.get("rain_version") != RAIN_VERSION:
            _rain_counts_to_hours(m["rain"])
            m["rain_version"] = RAIN_VERSION
        return m

    def _station(self) -> dict[str, Any]:
        """Model-independent station statistics (pressure, rain climate)."""
        st = self._data.setdefault("station", {})
        st.setdefault("pressure_history", [])
        st.setdefault("persistence", {})
        st.setdefault("wet_days", {"n": 0, "wet": 0, "last_day": None})
        return st

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._data, 30)

    def save(self) -> None:
        """Schedule saving the statistics (after changes made through a learner)."""
        self._save()

    def daily_learner(self, model: str) -> DailyExtremesLearner:
        """Learner of the daily high/low error of a model (state kept in the store)."""
        return DailyExtremesLearner(self._model(model).setdefault("daily", {}))

    # ------------------------------------------------------------------ record
    def record(
        self,
        model: str,
        forecasts: list[dict],
        now: datetime | None = None,
        mos_inputs: dict[str, float | None] | None = None,
    ) -> bool:
        """Store the raw hourly temperatures of a forecast (once per hour).

        Args:
            model: Forecast model name
            forecasts: Hourly forecast dicts with "datetime" (ISO, hour aligned),
                "temperature" (as shown, after correction) and optionally
                "raw_temperature" (before correction)
            now: Current time (UTC); defaults to now
            mos_inputs: Current dp3, rh, temp, dewpoint, wd, cloud for the
                rain MOS (None = MOS not learned)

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
            prob = f.get("precipitation_probability")
            if prob is not None:
                try:
                    raw_prob = float(f.get("raw_precipitation_probability", prob))
                    entry = [lead, round(raw_prob, 1), round(float(prob), 1)]
                    if mos_inputs is not None:
                        entry.append([round(x, 4) for x in rain_mos_features(
                            raw_prob,
                            mos_inputs.get("dp3"), mos_inputs.get("rh"), mos_inputs.get("temp"),
                            mos_inputs.get("dewpoint"), mos_inputs.get("wd"), mos_inputs.get("cloud"),
                        )])
                    m["pending_rain"].setdefault(target.isoformat(), []).append(entry)
                except (TypeError, ValueError):
                    pass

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
            # All forecasts of one lead bucket for this hour verify the same
            # weather: one statistics update per bucket, with their mean error
            groups: dict[str, list[tuple[float, float]]] = {}
            for entry in pending.pop(key):
                lead, raw = entry[0], entry[1]
                shown = entry[2] if len(entry) > 2 else raw
                bucket = lead_bucket(int(lead))
                if bucket is None:
                    continue
                groups.setdefault(bucket, []).append((
                    float(measured_temp) - float(raw),    # learns the formula error
                    float(measured_temp) - float(shown),  # what the user saw
                ))
                verified += 1
            for bucket, errors in groups.items():
                count = len(errors)
                error = sum(e for e, _ in errors) / count
                abs_error = sum(abs(e) for e, _ in errors) / count
                abs_shown = sum(abs(e) for _, e in errors) / count
                stat = bias.setdefault(
                    f"{bucket}|{local_hour}",
                    {"mean": 0.0, "mae": 0.0, "mae_shown": 0.0, "n": 0},
                )
                n = stat["n"]
                # Plain mean for the first samples, EMA afterwards
                alpha = max(EMA_ALPHA, 1.0 / (n + 1))
                stat["mean"] = round(stat["mean"] + alpha * (error - stat["mean"]), 3)
                stat["mae"] = round(stat["mae"] + alpha * (abs_error - stat["mae"]), 3)
                prev_shown = stat.get("mae_shown", stat["mae"])
                stat["mae_shown"] = round(prev_shown + alpha * (abs_shown - prev_shown), 3)
                stat["n"] = n + 1

        if verified:
            self._save()
        return verified

    # -------------------------------------------------------------- correction
    def correction(self, model: str, lead_hours: int, target: datetime) -> float:
        """Learned correction (°C) to ADD to a raw forecast temperature.

        Each lead bucket stands for its middle lead time; between two bucket
        middles the correction is interpolated, so it does not step at the
        bucket edges (3/4, 6/7, 12/13 h).
        """
        lead = int(lead_hours)
        if lead < 1:
            return 0.0
        # Beyond 24 h (daily forecast) the last bucket goes on: the learned
        # error is mostly a time-of-day bias of the model, and stopping at
        # 24 h stepped the curve by the whole correction
        lead = min(lead, LEAD_BUCKETS[-1][1])
        hour = dt_util.as_local(target).hour
        # Each hour of the day is learned on its own; the true error changes
        # smoothly through the day, so neighbouring hours are averaged (1-2-1)
        # and the noise of single hours does not step the curve
        total = weight = 0.0
        for offset, w in ((-1, 1.0), (0, 2.0), (1, 1.0)):
            value = self._hour_correction(model, lead, (hour + offset) % 24)
            if value is not None:
                total += w * value
                weight += w
        return total / weight if weight else 0.0

    def _hour_correction(self, model: str, lead: int, hour: int) -> float | None:
        """Correction of one local hour, interpolated between the lead buckets."""
        mids = [(low + high) / 2.0 for low, high in LEAD_BUCKETS]
        values = [self._bucket_correction(model, f"{low}-{high}", hour) for low, high in LEAD_BUCKETS]
        if lead <= mids[0]:
            return values[0]
        for i in range(1, len(mids)):
            if lead <= mids[i]:
                low, high = values[i - 1], values[i]
                if low is None or high is None:
                    # A bucket not learned yet does not pull the other to 0
                    return high if low is None else low
                w = (lead - mids[i - 1]) / (mids[i] - mids[i - 1])
                return (1.0 - w) * low + w * high
        return values[-1]

    def _bucket_correction(self, model: str, bucket: str, local_hour: int) -> float | None:
        """Shrunk mean error of one lead bucket and local hour (None = not learned yet)."""
        stat = self._model(model)["bias"].get(f"{bucket}|{local_hour}")
        if not stat or stat["n"] < MIN_SAMPLES:
            return None
        corr = stat["mean"] * stat["n"] / (stat["n"] + SHRINK)
        return max(-MAX_CORRECTION, min(MAX_CORRECTION, corr))

    # ------------------------------------------------------ precipitation
    def learn_rain(self, model: str, hour_start: datetime, rained: bool | None) -> int:
        """Verify the precipitation forecasts made for the hour starting at hour_start.

        Args:
            rained: True if precipitation was measured in that hour, False if
                the rain sensor showed none, None if it cannot be judged
                (sensor unavailable, or snow an unheated gauge misses) - the
                predictions are then dropped without learning.
        """
        m = self._model(model)
        pending: dict[str, list] = m["pending_rain"]
        key = dt_util.as_utc(hour_start).replace(minute=0, second=0, microsecond=0).isoformat()
        entries = pending.pop(key, [])
        cutoff = dt_util.as_utc(hour_start) - PENDING_MAX_AGE
        for k in list(pending):
            try:
                if datetime.fromisoformat(k) < cutoff:
                    pending.pop(k, None)
            except ValueError:
                pending.pop(k, None)
        if rained is None or not entries:
            if entries:
                self._save()
            return 0
        outcome = 1.0 if rained else 0.0
        # MOS first: its baseline is the band calibration before this hour
        mos_hour: dict[str, tuple[int, list]] = {}
        for entry in entries:
            if len(entry) > 3 and isinstance(entry[3], list) and len(entry[3]) == len(MOS_START):
                lead, raw = int(entry[0]), float(entry[1])
                bucket = lead_bucket(lead)
                if bucket is None:
                    continue
                mos_hour.setdefault(bucket, (lead, []))[1].append(
                    (entry[3], self.rain_probability(model, lead, raw))
                )
        for lead, samples in mos_hour.values():
            self._learn_rain_mos_hour(lead, samples, bool(rained), model)
        stats: dict[str, dict] = m["rain"]
        total = stats.setdefault("_all", {"n": 0, "brier": 0.0, "brier_raw": 0.0})
        judged = []
        for entry in entries:
            bucket = lead_bucket(int(entry[0]))
            if bucket is not None:
                judged.append((bucket, float(entry[1]), float(entry[2])))
        per_bucket = Counter(bucket for bucket, _raw, _shown in judged)
        for bucket, raw, shown in judged:
            share = 1.0 / per_bucket[bucket]
            stat = stats.setdefault(f"{bucket}|{min(9, int(raw // 10))}", {"n": 0.0, "wet": 0.0})
            stat["n"] = round(stat["n"] + share, 4)
            stat["wet"] = round(stat["wet"] + outcome * share, 4)
            if stat["n"] > RAIN_MAX_N:
                stat["n"] /= 2
                stat["wet"] /= 2
        if judged:
            # one hour = one step of the moving average (its leads averaged)
            hour_brier = sum((shown / 100 - outcome) ** 2 for _b, _r, shown in judged) / len(judged)
            hour_brier_raw = sum((raw / 100 - outcome) ** 2 for _b, raw, _s in judged) / len(judged)
            hours = total.get("hours", 0)
            alpha = max(1.0 / RAIN_BRIER_WINDOW, 1.0 / (hours + 1))
            total["brier"] = round(total["brier"] + alpha * (hour_brier - total["brier"]), 4)
            total["brier_raw"] = round(total["brier_raw"] + alpha * (hour_brier_raw - total["brier_raw"]), 4)
            total["hours"] = hours + 1
            total["n"] += len(judged)
        self._save()
        return len(entries)

    def rain_probability(self, model: str, lead_hours: int, probability: float) -> float:
        """General probability calibrated by this station's verified forecasts."""
        bucket = lead_bucket(int(lead_hours))
        if bucket is None:
            return probability
        stat = self._model(model)["rain"].get(f"{bucket}|{min(9, int(probability // 10))}")
        if not stat or stat["n"] < RAIN_MIN_SAMPLES:
            return probability
        calibrated = (stat["wet"] + RAIN_SHRINK * probability / 100) / (stat["n"] + RAIN_SHRINK)
        return round(max(0.0, min(100.0, calibrated * 100)))

    def rain_summary(self, model: str) -> dict[str, Any]:
        total = self._model(model)["rain"].get("_all")
        if not total or not total["n"]:
            return {"samples": 0, "brier": None, "brier_raw": None}
        return {"samples": total["n"], "brier": total["brier"], "brier_raw": total["brier_raw"]}

    def learn_wet_day(self, day: str, wet: bool | None) -> None:
        """Count wet days (precipitation measured) for the station climatology."""
        stat = self._station()["wet_days"]
        if wet is None or stat.get("last_day") == day:
            return
        stat["last_day"] = day
        stat["n"] += 1
        stat["wet"] += 1 if wet else 0
        if stat["n"] > 365:
            stat["n"] /= 2
            stat["wet"] /= 2
        self._save()

    def wet_day_frequency(self) -> float | None:
        """Share of days with precipitation at this station (None until 14 days)."""
        stat = self._station()["wet_days"]
        if stat["n"] < 14:
            return None
        return stat["wet"] / stat["n"]

    # ----------------------------------------------------------- pressure
    def learn_pressure(self, pressure: float, tendency_3h: float, now: datetime | None = None) -> None:
        """Record the hourly pressure and learn how the 3-hour tendency persists.

        For each earlier reading whose tendency was a real trend (|ΔP| ≥ 1.6 hPa/3h),
        the change that actually followed over 3/6/12/24 h is compared with
        a straight continuation of that tendency (least-squares factor).
        """
        now = dt_util.as_utc(now or dt_util.utcnow()).replace(minute=0, second=0, microsecond=0)
        st = self._station()
        history: list = st["pressure_history"]
        if history and history[-1][0] == now.isoformat():
            return
        persistence: dict[str, dict] = st["persistence"]
        for ts, p_then, tendency in history:
            try:
                age = round((now - datetime.fromisoformat(ts)).total_seconds() / 3600)
            except ValueError:
                continue
            if age not in PRESSURE_LEADS or abs(tendency) < PRESSURE_MIN_TENDENCY:
                continue
            naive = tendency * age / 3.0
            actual = pressure - p_then
            stat = persistence.setdefault(str(age), {"n": 0.0, "xy": 0.0, "xx": 0.0})
            stat["n"] += 1
            stat["xy"] += naive * actual
            stat["xx"] += naive * naive
            if stat["n"] > PRESSURE_MAX_N:
                for k in ("n", "xy", "xx"):
                    stat[k] /= 2
        history.append([now.isoformat(), round(pressure, 2), round(tendency_3h, 2)])
        cutoff = now - timedelta(hours=max(PRESSURE_LEADS) + 1)
        st["pressure_history"] = [h for h in history if datetime.fromisoformat(h[0]) >= cutoff]
        self._save()

    def pressure_persistence(self) -> dict[int, tuple[float, float]]:
        """Learned persistence per lead: {hours: (factor, weight 0-1)}.

        factor = how much of a straight continuation of the 3-hour tendency
        actually happened (1 = trend continued unchanged, 0 = it stopped).
        """
        result = {}
        for lead in PRESSURE_LEADS:
            stat = self._station()["persistence"].get(str(lead))
            if not stat or stat["n"] < PRESSURE_MIN_SAMPLES or stat["xx"] <= 0:
                continue
            factor = max(0.0, min(1.2, stat["xy"] / stat["xx"]))
            result[lead] = (factor, stat["n"] / (stat["n"] + PRESSURE_SHRINK))
        return result

    # ---------------------------------------------------------------- MOS
    def _mos_bucket(self, model: str, lead: int, create: bool) -> dict[str, Any] | None:
        bucket = lead_bucket(int(lead))
        if bucket is None:
            return None
        mos = self._model(model)["mos"]
        if bucket not in mos:
            if not create:
                return None
            mos[bucket] = {"w": list(MOS_START), "n": 0, "brier_mos": 0.0, "brier_base": 0.0}
        return mos[bucket]

    @staticmethod
    def _mos_predict(weights: list[float], features: list[float]) -> float:
        z = sum(w * x for w, x in zip(weights, features))
        z = max(-30.0, min(30.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def learn_rain_mos(
        self,
        lead: int,
        features: list[float],
        rained: bool,
        baseline_prob: float | None = None,
        model: str = MOS_DEFAULT_MODEL,
    ) -> None:
        """Learn one checked hour with a single forecast (see _learn_rain_mos_hour)."""
        self._learn_rain_mos_hour(lead, [(features, baseline_prob)], rained, model)

    def _learn_rain_mos_hour(
        self,
        lead: int,
        samples: list[tuple[list[float], float | None]],
        rained: bool,
        model: str = MOS_DEFAULT_MODEL,
    ) -> None:
        """One checked hour of the rain MOS for one lead bucket.

        Every forecast made for the hour is one SGD step; the Brier scores of
        MOS and of the baseline (band-calibrated probability of the same
        forecast, %) are averaged over the hour and enter the moving averages
        once, so the counts and the averaging window are in hours.
        """
        stat = self._mos_bucket(model, lead, create=True)
        samples = [(f, b) for f, b in samples if len(f) == len(MOS_START)]
        if stat is None or not samples:
            return
        outcome = 1.0 if rained else 0.0
        brier_mos = brier_base = 0.0
        for features, baseline_prob in samples:
            p = self._mos_predict(stat["w"], features)
            base = (
                baseline_prob if baseline_prob is not None
                else 100.0 / (1.0 + math.exp(-features[1]))
            ) / 100.0
            brier_mos += (p - outcome) ** 2
            brier_base += (base - outcome) ** 2
            error = p - outcome
            stat["w"] = [
                w - MOS_STEP * (error * x + MOS_L2 * (w - w0))
                for w, x, w0 in zip(stat["w"], features, MOS_START)
            ]
        n = stat["n"]
        alpha = max(1.0 / (n + 1), 1.0 / MOS_BRIER_WINDOW)
        stat["brier_mos"] += alpha * (brier_mos / len(samples) - stat["brier_mos"])
        stat["brier_base"] += alpha * (brier_base / len(samples) - stat["brier_base"])
        stat["n"] = n + 1
        self._save()

    def rain_mos_probability(
        self, lead: int, features: list[float], model: str = MOS_DEFAULT_MODEL
    ) -> float | None:
        """MOS probability (%) once it beats the band calibration, else None."""
        stat = self._mos_bucket(model, lead, create=False)
        if (
            stat is None
            or stat["n"] < MOS_MIN_SAMPLES
            or stat["brier_mos"] >= stat["brier_base"]
            or len(features) != len(MOS_START)
        ):
            return None
        return round(100.0 * self._mos_predict(stat["w"], features), 1)

    def rain_mos_summary(self, model: str) -> dict[str, Any]:
        """Hours learned, sample-weighted Brier score, and whether MOS is used."""
        buckets = self._model(model)["mos"].values()
        total = sum(b["n"] for b in buckets)
        if not total:
            return {"samples": 0, "brier": None, "active": False}
        brier = sum(b["brier_mos"] * b["n"] for b in buckets) / total
        n = max(b["n"] for b in buckets)  # checked hours (each hour feeds every lead bucket)
        active = any(
            b["n"] >= MOS_MIN_SAMPLES and b["brier_mos"] < b["brier_base"] for b in buckets
        )
        return {"samples": n, "brier": round(brier, 4), "active": active}

    # ------------------------------------------------------------- analog
    def _analog(self, model: str = MOS_DEFAULT_MODEL) -> dict[str, Any]:
        """Analog statistics against one forecast model (switching models starts anew)."""
        a = self._model(model).setdefault("analog", {})
        a.setdefault("pending", {})
        a.setdefault("last_record", None)
        a.setdefault("temp", {"n": 0.0, "err_analog": 0.0, "err_model": 0.0})
        a.setdefault("rain", {"n": 0.0, "brier_analog": 0.0, "brier_model": 0.0})
        return a

    def record_analog(
        self, pairs: list, now: datetime | None = None, model: str = MOS_DEFAULT_MODEL
    ) -> bool:
        """Store analog and model predictions for later hours (once per hour).

        pairs: (target ISO hour, lead, model temp, analog temp,
        model rain %, analog rain %); None where a value is missing.
        """
        now = now or dt_util.utcnow()
        hour0 = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0).isoformat()
        a = self._analog(model)
        if a["last_record"] == hour0:
            return False
        for target, lead, model_t, analog_t, model_p, analog_p in pairs:
            if not 1 <= int(lead) <= ANALOG_MAX_LEAD:
                continue
            a["pending"].setdefault(target, []).append([int(lead), model_t, analog_t, model_p, analog_p])
        a["last_record"] = hour0
        self._save()
        return True

    def learn_analog_temp(
        self, analog_temp: float, model_temp: float, actual: float, model: str = MOS_DEFAULT_MODEL
    ) -> None:
        """One checked hour with a single analog/model temperature pair."""
        self._learn_analog_temp_hour(abs(actual - analog_temp), abs(actual - model_temp), model)

    def _learn_analog_temp_hour(
        self, err_analog: float, err_model: float, model: str = MOS_DEFAULT_MODEL
    ) -> None:
        """Mean absolute errors of one checked hour (counts are hours)."""
        stat = self._analog(model)["temp"]
        stat["n"] += 1
        stat["err_analog"] += err_analog
        stat["err_model"] += err_model
        if stat["n"] > ANALOG_MAX_N:
            for k in ("n", "err_analog", "err_model"):
                stat[k] /= 2

    def learn_analog_rain(
        self, analog_prob: float, model_prob: float, rained: bool, model: str = MOS_DEFAULT_MODEL
    ) -> None:
        """One checked hour with a single analog/model rain chance pair."""
        outcome = 1.0 if rained else 0.0
        self._learn_analog_rain_hour(
            (analog_prob / 100 - outcome) ** 2, (model_prob / 100 - outcome) ** 2, model
        )

    def _learn_analog_rain_hour(
        self, brier_analog: float, brier_model: float, model: str = MOS_DEFAULT_MODEL
    ) -> None:
        stat = self._analog(model)["rain"]
        stat["n"] += 1
        stat["brier_analog"] += brier_analog
        stat["brier_model"] += brier_model
        if stat["n"] > ANALOG_MAX_N:
            for k in ("n", "brier_analog", "brier_model"):
                stat[k] /= 2

    def verify_analog(
        self, measured_temp: float, now: datetime | None = None, model: str = MOS_DEFAULT_MODEL
    ) -> int:
        """Compare analog and model temperatures for this hour with the measurement.

        All pairs made for the hour count as one checked hour (their mean
        errors). Returns the number of pairs checked.
        """
        now = dt_util.as_utc(now or dt_util.utcnow())
        pending = self._analog(model)["pending"]
        err_analog = err_model = 0.0
        verified = 0
        for key in list(pending):
            try:
                age = now - datetime.fromisoformat(key)
            except ValueError:
                pending.pop(key, None)
                continue
            if age < timedelta(0):
                continue
            if age > PENDING_MAX_AGE:
                pending.pop(key, None)
                continue
            if age > timedelta(minutes=30):
                continue  # temperature no longer representative; rain still open
            for entry in pending[key]:
                model_t, analog_t = entry[1], entry[2]
                if model_t is None or analog_t is None or len(entry) > 5:
                    continue
                err_analog += abs(float(measured_temp) - float(analog_t))
                err_model += abs(float(measured_temp) - float(model_t))
                entry.append("t")  # temperature verified
                verified += 1
        if verified:
            self._learn_analog_temp_hour(err_analog / verified, err_model / verified, model)
            self._save()
        return verified

    def verify_analog_rain(
        self, hour_start: datetime, rained: bool | None, model: str = MOS_DEFAULT_MODEL
    ) -> int:
        """Verify the analog and model rain chances made for the hour starting at hour_start."""
        key = dt_util.as_utc(hour_start).replace(minute=0, second=0, microsecond=0).isoformat()
        entries = self._analog(model)["pending"].pop(key, [])
        if rained is None:
            if entries:
                self._save()
            return 0
        outcome = 1.0 if rained else 0.0
        brier_analog = brier_model = 0.0
        verified = 0
        for entry in entries:
            model_p, analog_p = entry[3], entry[4]
            if model_p is None or analog_p is None:
                continue
            brier_analog += (float(analog_p) / 100 - outcome) ** 2
            brier_model += (float(model_p) / 100 - outcome) ** 2
            verified += 1
        if verified:
            self._learn_analog_rain_hour(brier_analog / verified, brier_model / verified, model)
        if entries:
            self._save()
        return verified

    def analog_weights(self, model: str = MOS_DEFAULT_MODEL) -> tuple[float, float]:
        """(rain weight, temperature weight) of the analog in the forecast."""
        a = self._analog(model)
        rain, temp = a["rain"], a["temp"]
        w_rain = ANALOG_WEIGHT if (
            rain["n"] >= ANALOG_MIN_SAMPLES and rain["brier_analog"] < rain["brier_model"]
        ) else 0.0
        w_temp = ANALOG_WEIGHT if (
            temp["n"] >= ANALOG_MIN_SAMPLES and temp["err_analog"] < temp["err_model"]
        ) else 0.0
        return w_rain, w_temp

    # ------------------------------------------------- diurnal persistence
    def _persistence(self, model: str) -> dict[str, Any]:
        p = self._model(model).setdefault("persistence", {})
        p.setdefault("pending", {})
        p.setdefault("last_record", None)
        p.setdefault("n", 0.0)
        p.setdefault("err_ref", 0.0)
        p.setdefault("err_model", 0.0)
        return p

    def record_persistence(self, pairs: list, now: datetime | None = None, model: str = MOS_DEFAULT_MODEL) -> bool:
        """Store forecast and persistence temperatures for later hours (once per hour).

        pairs: (target ISO hour, lead, forecast temp, persistence temp).
        """
        now = now or dt_util.utcnow()
        hour0 = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0).isoformat()
        p = self._persistence(model)
        if p["last_record"] == hour0:
            return False
        for target, lead, model_t, ref_t in pairs:
            if 1 <= int(lead) <= ANALOG_MAX_LEAD and model_t is not None and ref_t is not None:
                p["pending"].setdefault(target, []).append([float(model_t), float(ref_t)])
        p["last_record"] = hour0
        self._save()
        return True

    def verify_persistence(self, measured_temp: float, now: datetime | None = None, model: str = MOS_DEFAULT_MODEL) -> int:
        """Compare forecast and persistence for this hour with the measurement (one checked hour)."""
        now = dt_util.as_utc(now or dt_util.utcnow())
        p = self._persistence(model)
        err_ref = err_model = 0.0
        verified = 0
        for key in list(p["pending"]):
            try:
                age = now - datetime.fromisoformat(key)
            except ValueError:
                p["pending"].pop(key, None)
                continue
            if age < timedelta(0):
                continue
            entries = p["pending"].pop(key)
            if age > timedelta(minutes=30):
                continue  # not verified within the hour: dropped
            for model_t, ref_t in entries:
                err_model += abs(float(measured_temp) - model_t)
                err_ref += abs(float(measured_temp) - ref_t)
                verified += 1
        if verified:
            p["n"] += 1
            p["err_ref"] += err_ref / verified
            p["err_model"] += err_model / verified
            if p["n"] > ANALOG_MAX_N:
                for k in ("n", "err_ref", "err_model"):
                    p[k] /= 2
            self._save()
        return verified

    def persistence_weight(self, model: str = MOS_DEFAULT_MODEL) -> float:
        """Weight of the diurnal persistence in the temperature (0 until proven)."""
        p = self._persistence(model)
        if p["n"] < ANALOG_MIN_SAMPLES or p["err_ref"] >= p["err_model"]:
            return 0.0
        return round(min(PERSISTENCE_MAX_WEIGHT, p["err_model"] / (p["err_model"] + p["err_ref"])), 3)

    def persistence_summary(self, model: str = MOS_DEFAULT_MODEL) -> dict[str, Any]:
        p = self._persistence(model)
        n = p["n"]
        return {
            "samples": round(n),
            "mae_persistence": round(p["err_ref"] / n, 3) if n else None,
            "mae_forecast": round(p["err_model"] / n, 3) if n else None,
        }

    def analog_summary(self, model: str = MOS_DEFAULT_MODEL) -> dict[str, Any]:
        a = self._analog(model)
        temp, rain = a["temp"], a["rain"]

        def _mean(total: float, n: float) -> float | None:
            return round(total / n, 3) if n else None

        return {
            "temperature_samples": round(temp["n"]),
            "temperature_mae_analog": _mean(temp["err_analog"], temp["n"]),
            "temperature_mae_model": _mean(temp["err_model"], temp["n"]),
            "rain_samples": round(rain["n"]),
            "rain_brier_analog": _mean(rain["brier_analog"], rain["n"]),
            "rain_brier_model": _mean(rain["brier_model"], rain["n"]),
        }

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
