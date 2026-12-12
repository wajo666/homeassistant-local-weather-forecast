# Backtest on your own station

A change to a forecast formula should be checked against real weather, not
only against unit tests. Replay your station's history (Home Assistant
long-term statistics, at least 30 days, one year covers every season):

1. Export the history on the Home Assistant host (standard library only,
   the database is opened read only):
   ```bash
   python3 tools/backtest/export_history.py --db /config/home-assistant_v2.db \
       --config-dir /config --out lwf_history.json.gz \
       --pressure sensor.your_pressure --temperature sensor.your_temperature \
       --humidity sensor.your_humidity --wind-speed sensor.your_wind_speed \
       --wind-direction sensor.your_wind_direction --rain-rate sensor.your_rain_rate
   ```
   Only `--pressure` and `--temperature` are required.
2. Replay it before and after your change, for each forecast model:
   ```bash
   LWF_BACKTEST_DATA=lwf_history.json.gz LWF_BACKTEST_MODEL=enhanced \
       LWF_BACKTEST_OUT=before.json pytest tests/test_backtest_replay.py -s
   ```
   `LWF_BACKTEST_MODEL` is `enhanced`, `zambretti`, `negretti` or `sager`;
   `LWF_BACKTEST_STEP` (hours between forecasts, default 3) trades speed for detail.
3. Compare the reports: the hourly error by season and lead time, the error
   of the daily high/low, and the number of hour-to-hour jumps. Keep a change
   only if no season and no model gets worse.

The forecast at each step sees only what the station measured up to then.
The replay uses the sensors listed above; solar radiation is not replayed.
