r"""Export the station history for a backtest from the Home Assistant database.

Reads the long-term (hourly) statistics of your station's sensors from
``home-assistant_v2.db`` (SQLite, read only) and writes them, converted to
°C / hPa / km/h / mm/h, into a gzip JSON file that
``tests/test_backtest_replay.py`` replays hour by hour.

Only the Python standard library is needed, so it can run on the Home
Assistant host itself. Nothing is sent anywhere.

Example (the database is opened read only, Home Assistant keeps running)::

    python3 export_history.py --db /config/home-assistant_v2.db \
        --config-dir /config \
        --pressure sensor.station_pressure --temperature sensor.station_temperature \
        --humidity sensor.station_humidity --wind-speed sensor.station_wind_speed \
        --wind-direction sensor.station_wind_direction --rain-rate sensor.station_rain_rate \
        --out lwf_history.json.gz
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3

# key in the export -> command line option
SENSORS = {
    "p": "pressure",
    "t": "temperature",
    "rh": "humidity",
    "ws": "wind_speed",
    "wd": "wind_direction",
    "rr": "rain_rate",
}
REQUIRED = ("p", "t")


def _pressure(v: float, unit: str) -> float:
    unit = (unit or "hPa").lower()
    if unit in ("inhg",):
        return v * 33.8639
    if unit in ("mmhg",):
        return v * 1.33322
    if unit in ("kpa",):
        return v * 10.0
    if unit in ("pa",):
        return v / 100.0
    if unit in ("psi",):
        return v * 68.9476
    return v  # hPa, mbar


def _temperature(v: float, unit: str) -> float:
    if unit in ("°F", "F"):
        return (v - 32.0) * 5.0 / 9.0
    if unit in ("K",):
        return v - 273.15
    return v


def _wind(v: float, unit: str) -> float:
    unit = (unit or "km/h").lower()
    if unit == "m/s":
        return v * 3.6
    if unit == "mph":
        return v * 1.609344
    if unit in ("kn", "kt", "knots"):
        return v * 1.852
    if unit == "ft/s":
        return v * 1.09728
    return v  # km/h


def _rain_rate(v: float, unit: str) -> float:
    return v * 25.4 if (unit or "").lower() in ("in/h", "in/hr") else v


CONVERT = {"p": _pressure, "t": _temperature, "ws": _wind, "rr": _rain_rate}


def export(db_path: str, sensors: dict[str, str], config_dir: str | None = None) -> dict:
    """Hourly statistics rows [start_ts, mean, min, max] per key, in metric units."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        stats: dict[str, list] = {}
        for key, entity_id in sensors.items():
            row = con.execute(
                "SELECT id, unit_of_measurement FROM statistics_meta WHERE statistic_id = ?",
                (entity_id,),
            ).fetchone()
            if row is None:
                raise SystemExit(f"{entity_id}: no long-term statistics (state_class missing?)")
            meta_id, unit = row
            conv = CONVERT.get(key)
            rows = []
            for start, mean, low, high in con.execute(
                "SELECT start_ts, mean, min, max FROM statistics WHERE metadata_id = ? ORDER BY start_ts",
                (meta_id,),
            ):
                vals = [mean, low, high]
                if conv is not None:
                    vals = [None if v is None else round(conv(v, unit), 3) for v in vals]
                rows.append([start, *vals])
            stats[key] = rows
    finally:
        con.close()
    meta = {}
    if config_dir:
        try:
            with open(os.path.join(config_dir, ".storage", "core.config"), encoding="utf-8") as f:
                core = json.load(f)["data"]
            meta = {k: core.get(k) for k in ("latitude", "longitude", "elevation", "time_zone")}
        except (OSError, KeyError, ValueError) as err:
            raise SystemExit(f"core.config not readable: {err}") from err
    return {"meta": meta, "stats": stats}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--db", required=True, help="path to home-assistant_v2.db")
    parser.add_argument("--config-dir", help="HA config folder (location and time zone)")
    for key, name in SENSORS.items():
        parser.add_argument(
            "--" + name.replace("_", "-"), required=key in REQUIRED, help=f"{name} entity id"
        )
    parser.add_argument("--out", default="lwf_history.json.gz")
    args = parser.parse_args()
    sensors = {key: getattr(args, name) for key, name in SENSORS.items() if getattr(args, name)}
    data = export(args.db, sensors, args.config_dir)
    with gzip.open(args.out, "wt", encoding="utf-8") as f:
        json.dump(data, f)
    print(f"{args.out}: " + ", ".join(f"{k} {len(v)} h" for k, v in data["stats"].items()))


if __name__ == "__main__":
    main()
