"""tools/backtest/export_history.py: statistics export with unit conversion."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3


def _tool():
    path = Path(__file__).parent.parent / "tools" / "backtest" / "export_history.py"
    spec = importlib.util.spec_from_file_location("export_history", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _db(tmp_path):
    db = tmp_path / "home-assistant_v2.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE statistics_meta (id INTEGER, statistic_id TEXT, unit_of_measurement TEXT)")
    con.execute("CREATE TABLE statistics (metadata_id INTEGER, start_ts REAL, mean REAL, min REAL, max REAL)")
    con.executemany("INSERT INTO statistics_meta VALUES (?, ?, ?)", [
        (1, "sensor.p", "inHg"), (2, "sensor.t", "°F"), (3, "sensor.w", "m/s")])
    con.executemany("INSERT INTO statistics VALUES (?, ?, ?, ?, ?)", [
        (1, 3600.0, 29.92, 29.9, 29.95), (2, 3600.0, 50.0, 41.0, 59.0), (3, 3600.0, 10.0, 5.0, 15.0)])
    con.commit()
    con.close()
    return db


def test_export_converts_to_metric_units(tmp_path):
    out = _tool().export(str(_db(tmp_path)), {"p": "sensor.p", "t": "sensor.t", "ws": "sensor.w"})
    p, t, w = out["stats"]["p"][0], out["stats"]["t"][0], out["stats"]["ws"][0]
    assert p[0] == 3600.0 and abs(p[1] - 1013.2) < 0.1
    assert t[1:] == [10.0, 5.0, 15.0]
    assert w[1:] == [36.0, 18.0, 54.0]


def test_export_reads_location_from_the_config_folder(tmp_path):
    (tmp_path / ".storage").mkdir()
    (tmp_path / ".storage" / "core.config").write_text(json.dumps({"data": {
        "latitude": 48.7, "longitude": 21.2, "elevation": 314, "time_zone": "Europe/Prague"}}))
    out = _tool().export(str(_db(tmp_path)), {"p": "sensor.p"}, str(tmp_path))
    assert out["meta"] == {"latitude": 48.7, "longitude": 21.2, "elevation": 314, "time_zone": "Europe/Prague"}
