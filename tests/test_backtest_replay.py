r"""Replay your own station history through the forecast (backtest).

Skipped unless LWF_BACKTEST_DATA points to a file written by
tools/backtest/export_history.py. Every ``LWF_BACKTEST_STEP`` hours (default 3)
the forecast is made from what the station measured up to then only, and
compared with what it measured later::

    LWF_BACKTEST_DATA=lwf_history.json.gz LWF_BACKTEST_MODEL=enhanced \\
        pytest tests/test_backtest_replay.py -s

The report (also written as JSON to LWF_BACKTEST_OUT if set) lists the mean
absolute error of the hourly temperature by lead time and season (next to the
error of simply repeating the same hour of yesterday), of the daily high/low by
lead day, and how often the hourly curve jumps. As in Home Assistant, the
forecast learns while it runs (hourly correction, analog forecast, diurnal
persistence, daily high/low); LWF_BACKTEST_LEARN=0 replays the formulas alone. Run it before and
after a change: a change is an improvement only if no season gets worse.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
import statistics

import pytest

DATA = os.environ.get("LWF_BACKTEST_DATA")

pytestmark = pytest.mark.skipif(not DATA, reason="LWF_BACKTEST_DATA not set")

SEASONS_NORTH = {"winter": {12, 1, 2}, "spring": {3, 4, 5}, "summer": {6, 7, 8}, "autumn": {9, 10, 11}}


def _mean(xs):
    return round(statistics.mean(xs), 2) if xs else None


def test_backtest_replay(hass):
    from zoneinfo import ZoneInfo

    from freezegun import freeze_time

    import homeassistant.util.dt as dt_util

    from custom_components.local_weather_forecast import sager as sg
    from custom_components.local_weather_forecast import solar
    from custom_components.local_weather_forecast.daily_forecast import DailyForecastGenerator
    from custom_components.local_weather_forecast.diurnal_persistence import diurnal_persistence
    from custom_components.local_weather_forecast.forecast_calculator import (
        HourlyForecastGenerator,
        PressureModel,
        TemperatureModel,
        ZambrettiForecaster,
    )
    from custom_components.local_weather_forecast.analog import find_analogs
    from custom_components.local_weather_forecast.station_log import HourRecord
    from custom_components.local_weather_forecast.verification import DailyExtremesLearner, ForecastVerifier

    with gzip.open(DATA, "rt", encoding="utf-8") as f:
        data = json.load(f)
    meta = data.get("meta") or {}
    lat = float(os.environ.get("LWF_BACKTEST_LAT", meta.get("latitude") or 0.0))
    lon = float(os.environ.get("LWF_BACKTEST_LON", meta.get("longitude") or 0.0))
    elev = float(os.environ.get("LWF_BACKTEST_ELEVATION", meta.get("elevation") or 0.0))
    tz_name = os.environ.get("LWF_BACKTEST_TZ", meta.get("time_zone") or "UTC")
    model = os.environ.get("LWF_BACKTEST_MODEL", "enhanced")
    step = int(os.environ.get("LWF_BACKTEST_STEP", "3"))
    tz = ZoneInfo(tz_name)
    hass.config.latitude, hass.config.longitude, hass.config.elevation = lat, lon, elev
    hass.config.time_zone = tz_name
    dt_util.set_default_time_zone(tz)
    seasons = SEASONS_NORTH if lat >= 0 else {
        "winter": {6, 7, 8}, "spring": {9, 10, 11}, "summer": {12, 1, 2}, "autumn": {3, 4, 5}}

    s = {k: {int(r[0]): r for r in rows} for k, rows in data["stats"].items()}

    def val(key, end_ts, col=1):
        r = s.get(key, {}).get(int(end_ts - 3600))
        return None if r is None else r[col]

    def at(key, ts):
        a, b = val(key, ts), val(key, ts + 3600)
        return None if a is None or b is None else (a + b) / 2

    actual = defaultdict(lambda: [None, None])   # local day -> [high, low]
    for ts, r in s["t"].items():
        if r[2] is None or r[3] is None:
            continue
        a = actual[datetime.fromtimestamp(ts + 1800, tz).date()]
        a[0] = r[3] if a[0] is None else max(a[0], r[3])
        a[1] = r[2] if a[1] is None else min(a[1], r[2])

    hours = sorted(s["p"])
    assert len(hours) > 30 * 24, "at least 30 days of history are needed"
    start, end = hours[0] + 15 * 86400, hours[-1] - 3 * 86400
    learner = DailyExtremesLearner({})
    # The learning of the live integration: hourly correction and analog forecast
    learn = os.environ.get("LWF_BACKTEST_LEARN", "1") != "0"
    verifier = ForecastVerifier.__new__(ForecastVerifier)
    verifier._data = {"models": {}}
    verifier._save = lambda: None
    log: list = []
    log_index: dict = {}
    logged_until = None

    def hour_record(ts):
        p_ = val("p", ts)
        if p_ is None:
            return None
        p3_ = val("p", ts - 3 * 3600)
        temp_, rr_ = val("t", ts), val("rr", ts, 3)
        ws_ = val("ws", ts)
        rain = None
        if rr_ is not None and temp_ is not None and temp_ > 2:
            rain = 1.0 if rr_ > 0 else 0.0
        return HourRecord(
            t=datetime.fromtimestamp(ts, timezone.utc).isoformat(), p=p_,
            dp3=None if p3_ is None else p_ - p3_, temp=temp_, rh=val("rh", ts),
            wd=val("wd", ts), ws=None if ws_ is None else ws_ / 3.6, rain_mm=rain)
    hourly_err, daily_rows, steps = [], [], []

    for T in range(int(start) - int(start) % 3600, int(end), step * 3600):
        p, p3 = val("p", T), val("p", T - 3 * 3600)
        t, t1, t2 = val("t", T), val("t", T - 3600), val("t", T - 7200)
        if None in (p, p3, t, t1, t2):
            continue
        # value at T estimated from the hour means before T (no future data)
        t, t1 = t + 0.5 * (t - t1), t1 + 0.5 * (t1 - t2)
        rh, wd = val("rh", T), val("wd", T)
        ws_kmh = val("ws", T)
        ws = ws_kmh / 3.6 if ws_kmh is not None else None
        rr = val("rr", T, 3)
        raining = rr is not None and rr > 0
        now = datetime.fromtimestamp(T, timezone.utc)
        d0 = now.astimezone(tz).date()
        past = [actual[d0 - timedelta(days=i)] for i in range(1, 15)]
        past = [x for x in past if x[0] is not None]
        climate = (statistics.mean(x[0] for x in past), statistics.mean(x[1] for x in past)) if len(past) >= 7 else None

        tracker = sg.SagerTracker()
        for h in range(7, -1, -1):
            th = T - h * 3600
            ph, wdh, wsh = val("p", th), val("wd", th), val("ws", th)
            if ph is not None:
                tracker.add(datetime.fromtimestamp(th, timezone.utc), ph, wdh, wsh / 3.6 if wsh is not None else None)
        sky, _ = sg.sager_sky_level(None, raining, sg.sager_condition_from_pressure(p))
        sager, _ = tracker.predict(now, lat, sky)
        doy = solar.day_of_year(now)
        up = solar.solar_elevation_deg(lat, doy, solar.solar_hour(now.hour, lon, doy)) > -0.833
        hass.states.async_set("sun.sun", "above_horizon" if up else "below_horizon", {})
        condition = ("snowy" if t < 0 else "rainy") if raining else (
            "cloudy" if p < 1013 else "partlycloudy" if p < 1020 else ("sunny" if up else "clear-night"))

        analog = None
        if learn:
            for h in range(int(logged_until or T - 3600) + 3600, T + 1, 3600):
                measured_h = at("t", h)
                if measured_h is not None:
                    verifier.verify(model, measured_h, now=datetime.fromtimestamp(h, timezone.utc))
                    verifier.verify_analog(measured_h, datetime.fromtimestamp(h, timezone.utc), model=model)
                    verifier.verify_persistence(measured_h, datetime.fromtimestamp(h, timezone.utc), model=model)
                rec = hour_record(h)
                if rec is not None:
                    log.append(rec)
                    log_index[rec.t] = rec
            logged_until = T
            now_rec = hour_record(T)
            if now_rec is not None:
                analog = find_analogs(log[-24 * 400:], now_rec)

        with freeze_time(now + timedelta(minutes=2)):
            gen = HourlyForecastGenerator(
                hass, PressureModel(p, p - p3),
                TemperatureModel(t, t - t1, solar_radiation=None, humidity=rh, wind_speed=ws, hass=hass,
                                 latitude=lat, longitude=lon, hemisphere="north" if lat >= 0 else "south"),
                ZambrettiForecaster(hass=hass, latitude=lat, solar_radiation=None),
                wind_direction=int(wd) if wd is not None else None, wind_speed=float(ws or 0.0),
                latitude=lat, elevation=elev, current_rain_rate=rr or 0.0, forecast_model=model,
                current_condition=condition, longitude=lon)
            gen.sager_code = sager.code if sager is not None else None
            if learn:
                gen.temperature_correction = lambda lead, target: verifier.correction(model, lead, target)
                if analog is not None:
                    gen.analog = analog
                    gen.analog_weights = (0.0, verifier.analog_weights(model)[1])
                gen.persistence = diurnal_persistence(log_index.get, t, now, 72)
                gen.persistence_weight = verifier.persistence_weight(model)
            midnight = datetime.combine(d0, datetime.min.time(), tz).timestamp()
            today = [r for k, r in s["t"].items() if midnight <= k and k + 3600 <= T and r[2] is not None]
            measured = (min([r[2] for r in today] + [t]), max([r[3] for r in today] + [t]))
            hourly = gen.generate(hours_count=72, interval_hours=1)
            if learn:
                verifier.record(model, hourly[:24], now=now)
                if gen.analog_pairs:
                    verifier.record_analog(gen.analog_pairs, now=now, model=model)
                if gen.persistence_pairs:
                    verifier.record_persistence(gen.persistence_pairs, now=now, model=model)
            gen.generate = lambda hours_count=72, interval_hours=1, _h=hourly: [dict(x) for x in _h]
            daily = DailyForecastGenerator(gen, climatology=climate, measured_today=measured).generate(3)
            for day in learner.pending_days(before=d0.isoformat()):
                a = actual.get(datetime.fromisoformat(day).date())
                if a and a[0] is not None:
                    learner.verify(day, a[0], a[1])
                else:
                    learner.state["pending"].pop(day, None)
            learner.record(daily, now)
            daily = learner.apply(daily, now, measured_today=measured)

        for i, f in enumerate(hourly[:25]):
            ft = datetime.fromisoformat(f["datetime"])
            lead = round((ft - now).total_seconds() / 3600)
            if i:
                steps.append(f["temperature"] - hourly[i - 1]["temperature"])
            a = at("t", T + lead * 3600)
            if a is not None and 1 <= lead <= 24:
                # reference: the same hour yesterday (only what was measured before T)
                y = at("t", T + lead * 3600 - 86400) if lead < 24 else None
                hourly_err.append((ft.astimezone(tz).month, lead, f["temperature"] - a,
                                   None if y is None else y - a))
        for f in daily or []:
            day = datetime.fromisoformat(f["datetime"]).astimezone(tz).date()
            lead = (day - d0).days
            if lead in (0, 1, 2) and actual[day][0] is not None:
                daily_rows.append((day.month, lead, f["temperature"] - actual[day][0], f["templow"] - actual[day][1]))

    report = {"model": model, "step_h": step, "learning": learn,
              "analog weight": verifier.analog_weights(model)[1] if learn else None}
    if learn:
        report.update({f"analog {k}": v for k, v in verifier.analog_summary(model).items() if "rain" not in k})
        report["persistence weight"] = verifier.persistence_weight(model)
        report.update({f"persistence {k}": v for k, v in verifier.persistence_summary(model).items()})
    for name, months in {"all": set(range(1, 13)), **seasons}.items():
        e = [x for x in hourly_err if x[0] in months]
        report[f"hourly MAE {name}"] = _mean([abs(x[2]) for x in e])
        report[f"hourly bias {name}"] = _mean([x[2] for x in e])
        d = [x for x in daily_rows if x[0] in months]
        for lead in (0, 1, 2):
            r = [x for x in d if x[1] == lead]
            if r:
                report[f"day {lead} high MAE {name}"] = _mean([abs(x[2]) for x in r])
                report[f"day {lead} low MAE {name}"] = _mean([abs(x[3]) for x in r])
    for lead in (1, 3, 6, 12, 23):
        report[f"hourly MAE lead {lead} h"] = _mean([abs(x[2]) for x in hourly_err if x[1] == lead])
        report[f"  same hour yesterday, lead {lead} h"] = _mean(
            [abs(x[3]) for x in hourly_err if x[1] == lead and x[3] is not None])
    report["hour-to-hour jumps > 2.5 °C"] = sum(1 for x in steps if abs(x) > 2.5)
    print()
    for key, value in report.items():
        print(f"{key:34} {value}")
    if os.environ.get("LWF_BACKTEST_OUT"):
        with open(os.environ["LWF_BACKTEST_OUT"], "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
    assert hourly_err, "no forecast could be checked"
