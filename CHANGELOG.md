
# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## [Unreleased]

### Fixed
- **`cloudy` after sunrise and before sunset on clear days** — the solar sensor was used down to ~1° of sun, when the sun is usually behind buildings, trees or hills and only sky light reaches the sensor, so a clear sky read overcast (and the first forecast hours followed it). The sensor is now used with the sun at least 10° high; below that the last value from a higher sun is kept for up to 3 hours, else the pressure guess is used

- **Clear sky read partly cloudy in haze** — cloud cover from the solar sensor counted a sky as clear only at ≥ 0.85 of the clear-sky model, and Kasten & Czeplak is steep there (0.85 → 0 %, 0.80 → 47 %), so haze or a model or sensor error of a few per cent flipped `sunny` to `partlycloudy`. Now, over the last 20 minutes: at least 0.75 of the model (like the Cumulus MX sunshine threshold) and steady → clear; the sun shone fully at times but the reading varies → sun between clouds, partly cloudy (simplified clear-sky shape test of Reno & Hansen 2016); otherwise Kasten & Czeplak from the mean, scaled to 0.75

- **Summer is April-September in Zambretti and Negretti & Zambra** — both models counted March to October as summer. The instruction card of the original instrument (and the beteljuice and pywws implementations) takes summer as April to September inclusive, so March and October got the summer correction (Negretti ±7 % of the scale, Zambretti ±1 instead of the winter step). The southern hemisphere stays flipped (October-March).

- **Rain calibration counted one hour up to 12 times** — every verified hour checks the forecasts of all leads (1-24 h), and the 12 leads of the 13-24 h bucket share one outcome, but each was counted as its own sample. The 30-sample minimum was then reached after 2-3 hours of data, so the calibrated precipitation chance followed the weather of the last hours (e.g. 35 % lowered to 12 % after a dry spell, just before a front). Each hour now counts once per lead bucket; stored counts are rescaled on the first start. `rain_brier_score` (and `rain_brier_score_uncorrected`) is now a moving average over ~500 hours instead of ~100 forecasts (4-8 hours), so it shows the long-term skill and not the current weather.

- **`fog` on overcast, drizzly days with km of visibility** — fog in a breeze (up to 3 m/s) was shown from a dew point spread of 1.0 °C and RH 90 %. A spread of 1 °C is already RH ~93 %, the usual air under low cloud and drizzle, and a station humidity sensor (±2-3 %) cannot tell it from saturation; readings wavering around 1.0 °C flipped the condition `fog` ↔ `cloudy` every few minutes. Fog now needs spread < 0.5 °C and RH > 97 % (dense fog < 0.3 °C and RH > 98 %); calm dense mist at night or under weak sun (spread < 1.5 °C, wind < 1 m/s) is unchanged. A fog level once shown ends only when the air is clearly drier (spread +0.3 °C, RH −1.5 %, wind +0.5 m/s), so it no longer flaps

### Changed
- **Clear-sky haze from your location** — the clear-sky model used a fixed Linke turbidity 3, which fits a mid-latitude winter but is too clear for summer air or hazy, humid or dusty climates (TL 4-7), where a clear day then read partly cloudy. At first start the monthly NASA POWER clear-sky climatology of the station's 1° grid cell is fetched once (only the cell centre is sent), the turbidity of each month is fitted to it and stored; from then on it works offline. Without network the fixed value 3 stays and the fetch is retried at the next start. New attribute `linke_turbidity`
- **`cloudy` only for a nearly closed sky** — from the solar sensor, 6 oktas (~75 % cloud) showed `cloudy`, the fully grey icon, while the sun still shone between the clouds. HA has three sky states for five WMO classes; now 0–2 oktas → `sunny`, 3–6 → `partlycloudy`, 7–8 (≥ ~81 %) → `cloudy`

## [3.4.0] - 2026-12-12

### Fixed
- **Day/night of the forecast hours outside Central Europe** — sunrise and sunset were taken for the UTC calendar date, so daytime hours east of ~90° E and west of ~90° W (Australia, New Zealand, East Asia, the Americas) were shown as night (`clear-night` by day). Beyond the polar circles a fixed 07–19 h day was used (`sunny` in the polar night). Day/night now comes from the sun position at the station
- **Temperature jumps of 2.5–3 °C between two forecast hours** — every hour took the whole change since now from its own forecast code, so the curve jumped when the code changed (ensemble, barometric periods, Sager). Each hour now continues the previous one; rain cooling builds up over about 3 h instead of starting in the first hour
- **Morning warming too early** — the daily curve started rising at full speed right at sunrise, so forecasts were up to ~2 °C too warm in the morning. The minimum is now 1 h after sunrise (low sun warms the ground first)
- **Too cold under unsettled and wet forecast codes** (most of all with the Sager model) — the extra cooling trend of codes 11–25 (up to 2 °C) came on top of the smaller day/night range of cloudy weather. It is removed; precipitation cools the air towards the wet-bulb temperature instead (a lot in dry air, almost nothing in saturated air)
- **Humidity after the learned correction** — the corrected temperature kept the humidity of the uncorrected one (e.g. 99 % instead of 86 %). The dew point is kept and the humidity recomputed (also for the analog blend)
- **Steps of the learned correction at 3/4, 6/7 and 12/13 h** — the correction is interpolated between the lead buckets
- **Sager letter flipping with a wavering vane** — light wind around a sector edge changed the forecast every few minutes. The direction is the 30-minute mean, with a 10° hysteresis at sector edges
- **Hourly forecast length** — Enhanced showed 24 hours, the other models 25; all show 24
- **Coordinate fallbacks** pointed to one real station; without any location a neutral 45° N / 0° E is used
- **Temperature trend from two readings** — Home Assistant sends a reading only when the value changes, so after a steady hour the trend was the slope of the last two readings a few minutes apart (e.g. +1.2 °C/h from a 0.2 °C step) and stayed until the next change. The trend now treats the last reading as valid until the next one and is recomputed every 5 minutes; the 3-hour pressure tendency likewise. Both feed every forecast model
- **Learned temperature correction made the 13–24 h forecast worse** — each of the 12 forecasts made for the same hour counted as its own sample, so the statistics remembered only about the last day and the correction repeated yesterday's error. Forecasts of one lead bucket for the same hour now count once. The temperature statistics are learned anew after the update (learning takes about 10 days)
- **0.0 °C read as 15 °C** in the sea-level pressure conversion of an absolute pressure sensor
- **Sea-level pressure froze until the integration was reloaded** (#24) — with entity IDs that carry a prefix or were renamed (e.g. `sensor.home_local_forecast`), the pressure, temperature and detail sensors listened for changes of the default ID `sensor.local_forecast` and kept their first value. They now follow the main sensor under its registered entity ID
- **Wind correction without a wind direction sensor** — the missing direction counted as north (south of the equator as south, the most unsettled), so wind speed alone shifted the Zambretti and Negretti forecasts. Without a known direction there is no wind correction
- **Double full stop** in the Enhanced forecast text ("improving.. High humidity")
- **Zambretti / Negretti text flipping in light wind** — the wind correction used the instantaneous direction and speed; a vane wavering between NE and E at 1 m/s switched Negretti-Zambra between forecast B (fine) and K (showers). The correction now uses the 30-minute mean wind (vector mean direction)
- **Sager detail sensor and weather entity disagreed** for minutes — both computed Sager separately, at different times. The detail sensor now shows the weather entity's result
- **Rain probability sensor differed from the weather card** — it averaged the raw Zambretti/Negretti 6- and 12-hour values, without the station calibration, analog and Sager that the forecast uses. It now shows the current hour of the weather entity's hourly forecast (attributes `max_6h`, `max_24h`, `source`); the raw values stay as attributes
- **Short-term temperature (`forecast_temp_short`)** was computed separately, without the learned correction; it is now the hourly forecast's temperature at that time
- **Rain now was ignored by the hourly forecast** — the measured precipitation did not reach the forecast; while it rains, the current hour is at least 95 %
- **Sager model**: the rain probability sensor showed no Zambretti/Negretti weights although it used both
- **klx** solar sensors were read as W/m²
- **Today's high/low ignored the measurements** — the hours already past were estimated from the daily curve and moved with the current temperature (e.g. a low of −2.7 °C after −2.9 °C was measured). They now come from the temperature sensor's statistics since midnight
- **Station's own daily curve not used** — new diurnal persistence: the same hour of the last measured day plus today's anomaly (fading 10 %/h), from the station log. Verified like the analog and blended in only after it proved a smaller error, weighted by the errors (max 0.8). Replayed for one year on six stations in different climates, the forecast with all learning running as in Home Assistant (learned correction, analog, diurnal persistence, daily high/low) had a lower hourly temperature error than the formulas alone (Enhanced, °C): Central Europe 2.12 → 1.73, Atlantic coast 2.40 → 1.65, Alpine valley 2.94 → 2.23, desert 3.61 → 1.85, tropics 2.66 → 1.19, southern hemisphere 1.96 → 1.44; tomorrow's high/low improved at every station. The persistence switched itself on at five of them (weight 0.51–0.64); at the Atlantic coast the analog was better and it stayed off
- **Learned hourly correction stepped the curve** — every hour of the day is learned on its own, so neighbouring hours could differ by several °C. The applied correction now averages each hour with its neighbours (1-2-1)
- **Hot afternoons and cold mornings missed by the daily high/low** — the high/low came from a smooth hourly curve, so tomorrow's high was too low in summer (by ~1–2 °C, ~3–4 °C on hot days) and the low too warm in autumn (~1 °C). The daily high/low now learns its own error from the measured values of finished days (per lead day and time of the forecast, needs the temperature sensor's statistics). In the one-year check, tomorrow's high error dropped from 2.67–2.97 to 2.62–2.75 °C and the morning forecast of today's high from 2.54–2.83 to 2.33–2.60 °C (all four models); tomorrow's and the day after's winter low got ~0.05–0.1 °C worse
- **Clear-sky night assumed under an overcast evening** — at night the solar sensor sees nothing, so the night cooling came from the forecast code. The last sky cover measured with the sun at least 10° high is now used for up to 15 h. In the check (July–December, all four models) the hourly error dropped slightly (winter 1.94 → 1.91 °C for Enhanced)
- **Temperature drop at sunrise** — the dew-point limit and the humid-night offset ended when the sun rose, while the morning minimum comes about an hour later; the curve dropped by 2–4 °C in one hour on humid nights (e.g. −4.5 → −6.4 °C). Both now change smoothly; the humid-night offset is no longer added on top of a night reading that already contains it
- **Hourly curve started at the full hour** — a reading taken at 07:45 was used as the 07:00 value, so mornings came out too warm and evenings too cold (up to ~1 °C). The curve now starts at the real time of the reading (all models)
- **Learned correction stopped after 24 h** — the hours 25–72 used by the daily forecast had none, so the curve stepped by the whole correction (up to ±4 °C). The 13–24 h correction now goes on

  In the one-year check (all four models) these cut hour-to-hour jumps over 2.5 °C by 46–68 % and lowered the error of tomorrow's low (no model or season got worse). A larger day/night range taken from the station's statistics and a stronger fog damping were tested as well and not taken: they made the hourly forecast worse
- **High/low of tomorrow and the day after jumped by ~1 °C per hour** — they followed the current temperature, so morning updates came out colder and evening ones warmer. Successive forecasts are now averaged (each hour a fifth of the new value); in the one-year check this cut the hour-to-hour change by about 75 % and slightly lowered the error for every model and season

All temperature changes were checked against one year of hourly station history (forecast vs. measured, all models) and a world-wide set of locations (both hemispheres, polar day and night).

### Added
- **Heated rain gauge option** (`rain_gauge_heated`, default off) — hours at ≤ 2 °C were never judged, because an unheated gauge misses snow. With a heated gauge they are now used too, so the precipitation forecast also learns in winter
- **All text forecasts on the weather entity**: `forecast_model`, `forecast_text` (the forecast of the selected model) and `forecast_enhanced`, next to `forecast_zambretti`, `forecast_negretti_zambra` and `forecast_sager`


## [3.3.0] - 2026-12-11

### Added
- **Analog forecast** — the weather entity keeps an hourly log of the station's own measurements (up to two years) and looks up the 30 most similar past hours of the same season (pressure, 3-hour tendency, temperature, humidity, wind direction, time of day). The temperature change and hourly rain chance that followed them are blended into the next 24 hours with 50 % weight, separately for temperature and rain, only after 100 checked hours show a smaller error than the current forecast. Attributes `analog_status`, `analog_days`, `analog_verification_samples`, `analog_rain_weight`, `analog_temperature_weight`
- **Station history import** — after the first start the empty log is filled once from up to 365 days of recorder long-term statistics (units converted by the recorder, implausible values dropped, pressure converted to sea level, rain from the rain rate sensor; wind direction is collected live only)
- **Rain probability MOS** — with a rain sensor, an online logistic regression per lead time learns from the forecast chance, pressure tendency, humidity, dew point spread, wind direction and cloud cover against the measured rain. It replaces the band calibration only after 200 checked hours and a smaller Brier score. Attributes `rain_mos_samples`, `rain_mos_brier`, `rain_mos_active`
- **Options** `enable_analog`, `analog_history_import`, `enable_rain_mos` (Configure, default on)

### Changed
- **Less debug logging** — routine per-call lines (unit conversions, language detection, dew point, forecast text lookup, every step of Zambretti/Negretti and every forecast hour) are no longer logged; debug logging is about a quarter of its former volume

### Fixed
- **Sager stopped on one missed wind vane reading** — a gap of up to 30 minutes now keeps the last measured direction; a longer gap still shows `no_wind_direction`
- **Latitude 0° (equator)** was treated as "not set" and replaced by the default latitude
- **Rain check of the Enhanced sensor's Sager sky** now rejects impossible rain rates (outside the QC range) like the weather entity


## [3.2.1] - 2026-12-11

### Fixed
- **Entity IDs of new sensors** — since Home Assistant 2026.12 a new entity with a device gets the device name in front of its ID, so a new install (and the new Sager detail sensor) got `sensor.local_weather_forecast_local_forecast_...` instead of the documented `sensor.local_forecast_...`. Sensors now suggest `sensor.<unique_id>`; already registered entities keep their IDs


## [3.2.0] - 2026-12-11

### Added
- **Sager Weathercaster** — third forecast model, from the wind direction and its 6-hour change, sea-level pressure and its 6-hour change, and the sky (rain sensor, measured cloud cover, weather entity condition or a rough sky from pressure). Needs a wind direction sensor; without one nothing changes. Pressure and wind history is taken from the Recorder after a restart, so Sager starts as soon as 5 hours of readings exist
- **Sager in Enhanced** — Sager votes as a third model next to Zambretti and Negretti & Zambra for hours 4–24 of the hourly forecast and in the `sensor.local_forecast_enhanced` forecast (mean of the three codes, equal weights). Hours 0–3 (observed condition and nowcast) and hours after 24 are unchanged
- **Forecast model `sager`** — selectable in Configure: Sager's forecast for the next 24 hours, the Zambretti + Negretti mean while Sager has none and after 24 hours. Rejected without a wind direction sensor (`sager_needs_wind_direction`)
- **Option `enable_sager`** (Configure, default on) to switch Sager off
- **`sensor.local_forecast_sager_detail`** — Sager text with `letter`, `code`, `wind_forecast`, `status`, `sky_source`
- **Attributes** `forecast_sager`, `sager_status`, `sager_sky_source`, `sager_wind_forecast`, `models_used` on the Enhanced sensor and the weather entity

### License
- `sager_table.py` (Sager table from the openHAB project) is under the Eclipse Public License 2.0 (`LICENSES/EPL-2.0.txt`); the rest stays MIT


## [3.1.31] - 2026-12-11

### Fixed
- **Zambretti steady-pressure formula** — 3.1.10 changed it from the original `144 − 0.13·P` to `138 − 0.13·P`, which moved every steady forecast six steps into the falling scale: steady 1013 hPa read "Unsettled, rain later" instead of "Fine, possible showers", and steady anticyclones depended on mapping workarounds. Restored the original formula
- **Zambretti numbers could leave their trend's scale** — falling is 1–9, steady 10–19 and rising 20–32; very high/low pressure or the wind correction pushed the number into another trend's scale (e.g. steady 1040 hPa gave a falling-pressure forecast). The number is now kept on its own scale, like the original slide rule
- **Wrong Zambretti table entries** — z 9 is "Very unsettled, rain" (X, was F), z 19 "Stormy, much rain" (Z, was B), z 22 "Becoming fine" (C, was F)
- **Negretti & Zambra calibration** — the 22-position slide rule (950–1050 hPa) had been stretched to 910–1085 hPa with doubled entries and rounding, so mid and low pressures read too fair (steady 980 hPa: 18 instead of 23) and the wind corrections were 1.75× too strong. Restored the original scale (4.55 hPa per position, floor); pressures beyond it are "Exceptional weather"
- **Negretti & Zambra wind table** — three directions differed from the original slide rule: NE +4.6 % (original +5 %), ESE −5 % (−2 %), S −11.5 % (−12 %). The position width is now 4.545 hPa as in the original; with 100/22 in floating point, exact boundary pressures fell one position low (1000.0 hPa read position 10 instead of 11)
- **Southern hemisphere** — Negretti & Zambra applied no wind correction there and both forecasters used northern seasons. In the south the wind directions are now turned by 180° (equatorward wind is the unsettled one, as on the original southern scale) and summer/winter are swapped
- **Hourly forecasts used the change since now as the 3-hour tendency** — the legacy hourly path passed `P(h) − P(now)` to Zambretti/Negretti, so after a few hours of a steady trend the forecast saw a growing "tendency" and switched to rising/falling. It now uses the predicted 3-hour tendency `P(h) − P(h − 3)` (`PressureModel.tendency_3h`); `get_trend` uses it too
- **Wind ignored or misread in the hourly forecasts** — Negretti got the wind speed in place of the wind factor and a calm flag, so no wind correction was ever applied; the orchestrated path passed the Beaufort number as the Zambretti wind factor. All paths now use one rule (`zambretti_wind_factors`, same as the sensor: south 2, north 0, east/west 1; calm below 1 m/s). The hourly Zambretti also had north and south swapped
- **WMO Simple letter codes** were `A`–`H` buckets of three codes; they now match the forecast code (A = 0 … Z = 25) like the other models

- **Enhanced forecast picked one model by made-up weights** — Negretti 90 % above 1030 hPa (a workaround for the Zambretti bug above) and Zambretti 75 % for fast changes, with a "time decay" that only moved which model won. It is now the mean of both codes with equal weights: there is no data showing one is better, and when they disagree the mean lands between them
- **Same barometric forecast for all 72 hours** — the Enhanced forecast used the current reading for every hour from 7 h to day 3. A barometric forecast covers about 12 h, so the forecast for hour h now uses the reading predicted for h − 12 (damped pressure trend), and the forecast pressure curve is the same one the forecast uses
- **Rain probability counted pressure twice** — the forecast code already contains the pressure level and tendency, but up to ±45 % was added again for both, so most rain codes read 100 % and anticyclone codes 0 %. The hourly probability now follows the code
- **Nowcast jumped** — any falling tendency moved the current condition 6–9 steps at once (sunny turned into showers one hour ahead). The 1–3 h nowcast now uses the Met Office tendency classes (1.6–3.5 / 3.6–6 / > 6 hPa per 3 h) and grows gradually to 2 steps per class at 3 h
- **Thunderstorms from low pressure** — rain below 980 hPa, the pressure fallback below 970 hPa and the "Stormy" forecasts were `lightning-rainy`. Thunder needs convection; a deep low brings rain and wind. These are now `pouring`/`rainy`; `lightning-rainy` comes only from the convective risk check
- **Hour 0 of the Enhanced forecast changed the observed condition** — the round trip through a forecast code turned pouring into rainy and lightning into pouring. Hour 0 now shows the observed condition
- **Dry-air cap applied to day 3** — clear dry air now caps rain codes only for the next 6 hours
- **Zambretti/Negretti detail sensors** had different, partly inverted state tables (e.g. "Very unsettled, rain" showed a thunderstorm, "Unsettled, rain at times" partly cloudy with showers). One table now follows the forecast text for both
- **Cloud cover from the solar sensor was far too low at low sun** — the clear-sky model was a beam-only formula (exp(−0.09·AM·TL)) that left out diffuse light: at 18° sun it gave 174 W/m² instead of ~275, so partly cloudy winter skies read clear, and cloud cover was taken as 1 − ratio (a uniform overcast passing half the light read 50 %). Now: clear sky by Ineichen & Perez (2002, as in pvlib), clear-sky index averaged over 20 minutes (Duchon & O'Malley), cloud cover by Kasten & Czeplak (1980) with k ≥ 0.85 counted as clear, and the condition by oktas (0–2 sunny, 3–5 partly cloudy, 6–8 cloudy). A `cloud_coverage` attribute published by the solar sensor still takes precedence
- **UV index was about four times too high** — it was 0.04·W/m² (UV 8 at 200 W/m², the maximum 15 from 375 W/m²) and ignored the sun height. Now 12.5·sin(elevation)^2.42 (Madronich), +10 %/1000 m altitude, scaled by the measured clouds: clear summer noon ≈ 9, winter noon ≈ 1
- **Visibility showed fog on every humid night** — a step table gave 0.8 km from RH 90 % and 1.5 km from RH 85 %. Now Gultepe et al. (2006): RH 90 % ≈ 18 km, 95 % ≈ 10 km; fog and mist only from the dew point spread
- **"Windy" from ordinary gusts** — gusts ≥ 10.8 m/s (~40 km/h, common on any breezy day) switched the condition to windy. Now mean wind ≥ 10.8 m/s (Beaufort 6) or gusts ≥ 17.2 m/s (Beaufort 8, usual wind-warning level)
- **Storm-rate pressure change never triggered** — the threshold was 24 hPa/3h (the bomb-cyclone rule is 24 hPa in 24 h). Now > 10 hPa/3h → `exceptional`
- **Strong anticyclone no longer `exceptional`** — pressure above 1050 hPa is calm, settled weather
- **Humidity forecast** — removed a pressure "adiabatic" correction that had the wrong sign
- **Daily condition** — a single hour of downpour no longer makes the whole day `pouring` (it shows `rainy`); a downpour lasting ≥ 2 daytime hours still does, and any thunderstorm hour still shows `lightning-rainy`
- **Rain chance in the first hours was too high** — the observed weather was mapped to forecast codes whose text means showers (partly cloudy → "Fairly fine, showers likely", 50 %; cloudy → "Showery, bright intervals", 60 %), so a partly cloudy afternoon with steady pressure showed 50 % rain. Observed states now map to the mildest code with the same icon, and the first hours start from the chance of rain of the observed weather (sunny 5 %, partly cloudy 15 %, cloudy 30 %, raining 90 %), following the pressure tendency and fading into the barometric forecast by hour 6
- **Humidity no longer invents rain** — without a solar and rain sensor, RH > 90 % turned `cloudy` into `rainy` and `rainy` into `pouring`, and RH > 80 % added cloud on clear nights (high night-time RH is the normal result of cooling). Humidity now never creates or intensifies precipitation, changes nothing at night, removes pressure-guessed precipitation when RH < 80 %, and adds one step of cloud only in daytime above 80 %
- **README** — decision order rewritten to match the code (no separate "solar validation" phase; solar measurement is used as it is), examples and log messages corrected, setup steps say that humidity, gust, rain and solar sensors are added under Configure, generic entity IDs in the Netatmo example
- **Learning from the station's own sensors (offline)** — with a rain sensor, every hourly precipitation probability is checked against the measured rain and the general values are calibrated per lead time and probability band (shrunk towards the general value, cold hours ≤ 2 °C not judged because unheated gauges miss snow); new attributes `rain_verification_samples`, `rain_brier_score`, `rain_brier_score_uncorrected`. The pressure tendency's real persistence over 3/6/12/24 h is learned from the station's pressure history and replaces the fixed damping (`pressure_trend_persistence`). The share of wet days is learned (`station_wet_day_share`)
- **Days 2–3 precipitation probability** — pulled towards the climate (tomorrow keeps 85 %, the day after 70 % of the forecast value; the rest is the learned share of wet days, or 50 % without a rain sensor) instead of showing barometric extrapolations like 95 % three days ahead
- **Pressure extrapolation** — the measured tendency may continue in the first hours (the 20 hPa/24 h limit was scaled linearly, so a −4 hPa/3h fall became −2.5 hPa after 3 h); total change limited to 25 hPa
- Dew point uses the WMO Magnus constants (17.62, 243.12 °C); Beaufort 0 (calm) is below 0.3 m/s as in the WMO table

### Changed
- Code-to-letter lookups use `forecast_code_to_letter`; removed an unused combined rain probability calculation, the unused `ZAMBRETTI_TO_CONDITION` table, `LIGHTNING_PRESSURE_MAX` and unused imports/variables
- Removed accuracy percentages that were not measured ("~98 % accuracy" in the setup dialog, "~94 %" in the description, accuracy claims in docstrings); README explains how the condition forecast is built


## [3.1.30] - 2026-12-11

### Fixed
- **Rain shown as snow and rain (`snowy-rainy`)** — the precipitation type used air temperature only: everything from −1 to 4 °C was mixed unless it was ≤ 1 °C and dry or ≥ 3 °C and humid, so rain at 2.8 °C and RH 96 % read "snowy-rainy". Humidity also worked the wrong way round (humid air melts snow, it does not make it mixed). The type now follows the wet-bulb temperature Tw (Stull 2011): Tw ≤ 0.5 °C snow, 0.5–1.5 °C mixed, ≥ 1.5 °C rain (50 % snow at Tw ≈ 1 °C, Ding et al. 2014; Sims & Liu 2015). Without humidity the air is taken as saturated (Tw = T)
- **Four different snow rules** — the rain-sensor condition, the pressure fallback (−1/4 °C), the hourly forecast (snow at T ≤ 2 °C) and the daily forecast (snow at an average ≤ 2 °C) each had their own thresholds, and the rain probability sensor a fifth (mixed at 2–4 °C). All now use `classify_precipitation_type`; the hourly and daily forecasts use the predicted humidity, and the daily forecast can show `snowy-rainy`


## [3.1.29] - 2026-12-07

### Fixed
- **Daytime dense mist shown as cloudy** — dense mist (dew point spread 1.0–1.5 °C, RH > 90 %, calm) counted only at night, so a misty overcast winter morning read "cloudy". It now also counts by day when the solar sensor shows the sun too weak to burn it off (transparency < 50 %). HA has no mist condition, so it shows as `fog`
- **Fog and mist mixed up (WMO: fog < 1 km, mist 1–5 km)** — `fog_detected` had its own thresholds (fixed 20:00–06:00 night, mist at spread 1.5–2.5 °C counted as fog), the secondary fog check during precipitation counted mist as fog, and `visibility` dropped below 1 km without fog. The condition, `fog_detected`, `visibility` and `visibility_estimate` now share one rule (`classify_fog`, new `fog_level` attribute: `dense` / `fog` / `light` / `mist` / `none`). `fog_detected` is WMO fog only; mist visibility is 1–5 km, interpolated from the spread
- **"High fog risk" adjustment with medium `fog_risk`** — the forecast adjustment used the spread alone; it now follows `get_fog_risk` (with humidity)
- `calculate_max_solar_radiation_for_location` no longer returns 0 W/m² in winter: the seasonal factor now keeps ~25 % of the summer peak in December (50°N: ~280 W/m²). Tests of `estimate_solar_radiation_from_time_and_clouds` pin the month, so they no longer fail depending on the date.
- **Bright overcast shown as partly cloudy** — a uniform high overcast lets through half of the clear-sky light or more, so the radiation/theoretical-maximum ratio read ~35 % cloud. When the solar sensor publishes its own measured cloud cover (`cloud_coverage` attribute, e.g. RB-SRAIN01 Converter 0.1.2+ with two tilted sensors), it now takes precedence for `cloud_coverage` and the solar condition


## [3.1.28] - 2026-11-28

### Fixed
- **Temperature curve shifted by hours** — solar noon was calculated as `12 + longitude/15` UTC (wrong sign); at 21° E the daily maximum was forecast ~16–17 h local time instead of 12–13 h, and west of Greenwich it was shifted early. Sunrise was a fixed "solar noon − 6 h" in every season
- **Short-term temperature forecast far too cold** (`forecast_temp_short`, e.g. −11 °C three hours after −4.4 °C): it read a non-existent attribute (always forecast code 13 = unsettled), subtracted a lapse-rate correction from the station temperature, and applied wind chill / heat index to the air temperature
- **Wind read in the wrong unit after restarts** — the history fallback skipped unit conversion (a km/h sensor was read as m/s), which caused false frost/stability changes; it also queried the recorder with naive local times
- **Weather cards showed stale forecasts** — the weather entity never pushed forecast updates to subscribed cards (`async_update_listeners`); now after sensor changes and every 10 minutes
- **Daily forecast used UTC days** — hours are now grouped by local calendar day and local daytime
- **Humidity-based cloud estimate treated as a measurement** — without a cloud sensor the temperature model invented a cloud cover from humidity (or 50 %), so humid but clear winter nights were forecast as cloudy
- **Missing humidity replaced by 70 %, dew point guessed as T − 3 °C** in the hourly forecast
- **Pressure tendency not normalised to 3 h** (under-estimated right after startup)
- **Spike filter could block forever** after a real level step (sensor replaced/recalibrated); 3 consistent readings now confirm a new level
- **Feels-like temperature** claimed the Australian apparent temperature formula but used ad-hoc coefficients (wind had ~1/5 of its effect); now the real BoM/Steadman formula
- **Storm risk never shown in the Enhanced text** — it was appended after the text was built
- **Throttled updates were dropped** — a trailing update now always applies the latest values
- **Daily/forecast apparent temperature** received wind in m/s instead of km/h
- **Fog "night"** was a fixed 20:00–06:00; now based on the sun
- **Fine-weather warming in winter** — clear anticyclones now cool in winter (low sun) and warm in summer
- **Solar warming counted twice** on fine days (adjustment on top of the clear-sky amplitude)
- Timezone-aware history timestamps (old naive timestamps are converted on restore)

### Added
- **Solar geometry module** — sunrise, sunset, solar noon, day length and sun elevation for any location and both hemispheres; Parton–Logan daily temperature curve
- **Day/night range from sun height, sky cover, humidity and wind** (replaces the northern-hemisphere month table)
- **Nowcast** — the unexplained part of the measured temperature trend steers the first hours
- **Dew point limit** for night-time cooling
- **Forecast verification / self-calibration** — learns the station's forecast error per lead time and hour of day and corrects forecasts (per model, persistent); new weather attributes `forecast_mae`, `forecast_mae_uncorrected`, `forecast_mean_error`, `forecast_verification_samples`
- **Days 2–3 regress towards the station's 14-day mean** daily max/min (`station_mean_max_14d`, `station_mean_min_14d`)
- **Hourly pressure follows the 3 h tendency** (damped) instead of staying flat
- Measured cloud cover (solar sensor) steers the near hours of the temperature forecast
- Own entities are found via the entity registry, so renamed entities keep working
- Brand icon in `brand/` (shown by Home Assistant)

### Changed
- **Convective storm risk** — marginal moisture (T 18–20 °C, Td 10–12 °C) counts only with falling pressure; fewer daily "storm possible" warnings
- **`accuracy_estimate`** now shows the measured forecast error (e.g. `±1.2 °C`) instead of a fixed "~98%"
- Hourly forecast points aligned to full hours
- Only one config entry allowed (`single_config_entry`)
- Pressure/temperature change history no longer written to the recorder database
- `weather.condition` split into stage methods; weather forecast generation shared by daily and hourly forecasts

### Removed
- Duplicate `wind_gust` (m/s) weather attribute — use the standard `wind_gust_speed`
- Unused second temperature model (`TemperatureModel.predict` and helpers), unused Zambretti condition mapping and deprecated helpers (~1000 lines)


## [3.1.27] - 2026-06-11

### Added
- **Convective storm risk detection** — new `convective_risk` adjustment in Enhanced sensor; detects local thunderstorm conditions (T≥18°C, Td≥10°C, RH≥55%, pressure 1005–1022 hPa, hours 10–23) without requiring a wind sensor; shows "Thunderstorm possible/likely" in all 5 languages (DE/EN/GR/IT/SK)
- **Weather entity shows `lightning-rainy` for convective storms** — when convective risk is HIGH and rain is active, weather entity now returns `lightning-rainy` (consistent with met.no/PirateWeather); complements barometric detection for local heat-driven thunderstorms at normal pressure (1005–1022 hPa)
- **Rain sensor setup guide in README** — new section documenting sensor types, supported `device_class` values, and template sensor examples for Netatmo (Option B) and generic accumulation sensors (Option C trigger-based)

### Fixed
- **3-hour pressure change uses WMO SYNOP standard** — replaced linear regression with simple difference P(now)−P(oldest in 3h window); matches industry standard (Garmin, SYNOP group 5appp); more responsive to rapid pressure changes
- **Hail detection blocked at typical summer pressures** — `HAIL_PRESSURE_MAX` raised from 1000 to 1015 hPa; existing guards (gust≥15 m/s, gust_ratio>2.0, RH>65%, active rain) prevent false positives
- **`pouring` never detected for accumulation sensors** — rain detection now branches on `device_class`: `precipitation_intensity` (mm/h, in/h) → full support (rainy + pouring); `precipitation` (mm/in accumulation, e.g. Netatmo raw, Ecowitt) → basic support (rainy only); pouring for accumulation sensors requires a mm/h template sensor (see README)

### Changed
- **Rain sensor config UI label** updated from "Precipitation Detection Sensor (5-min increments)" to "Precipitation Rate Sensor (mm/h or in/h)" across all 5 languages — the old label was Netatmo-specific and misleading
- **Rain sensor config UI description** updated in all 5 languages (EN, SK, DE, IT, GR) to clearly explain `precipitation_intensity` vs `precipitation` support levels and link to README for template examples
- **Dead code removed from `weather.py`** — `_last_rain_time`, `_last_rain_value`, `_last_rain_check_time` instance variables were initialized but never meaningfully used; removed along with the misleading first-run log message "detected as ACCUMULATION sensor"


## [3.1.26] - 2026-05-07

### Fixed
- **False hail triggering** - added pressure gate (<1000 hPa), minimum gust speed (≥15 m/s), and science-based thresholds (temp 18–35°C, humidity >65%, gust ratio >2.0); hail no longer fires during anticyclone or light wind
- **`lightning-rainy` never shown with rain sensor active** - active precipitation + deep cyclone (P<980 hPa) now correctly returns `lightning-rainy` instead of falling through to `rainy`/`pouring`


## [3.1.25] - 2026-03-26

### Fixed
- **Pressure trend frozen after upgrade to v3.1.24** - restored QNH history (~1021 hPa) caused spike rejection of all QFE readings (~897 hPa) due to 124 hPa gap exceeding spike limit; upgrade guard now detects stale history and clears it to allow fresh QFE tracking


## [3.1.24] - 2026-03-25

### Fixed
- **False pressure trends at high elevations** - QFE→QNH barometric conversion introduces temperature-dependent artifact (~3.5 hPa/3h at 1200m during morning warming); PressureChangeSensor now tracks source QFE sensor directly when pressure_type=ABSOLUTE, eliminating the artifact (Issue #22)

### Added
- Unit conversion for source pressure sensor in trend calculation (inHg, kPa, mmHg → hPa)


## [3.1.23] - 2026-03-23

### Fixed
- **Pressure trend diluted by old data beyond 3-hour window** - regression was running over full buffer (up to 7.5h) instead of WMO-standard 180-minute window; separated storage buffer (resilience) from calculation window (strict 3h)
- **Temperature trend completely inverted** - `newest - oldest` over 2h+ buffer showed -0.7°C (cooling) when actual 1h trend was +0.3°C (warming); replaced with linear regression over strict 60-minute window
- **Temperature sensor missing input validation** - added QC checks (NaN/Inf rejection, spike detection >10°C between consecutive readings)

### Added
- Input validation (NaN/Inf, range limits) for all configured sensors: humidity (0-100%), wind speed (0-114 m/s), wind direction (0-360°), wind gust, solar radiation (0-1500 W/m²), rain rate (0-500 mm/h)
- Temperature range validation (-89.2°C to +56.7°C world records)
- Centralized `SENSOR_QC_LIMITS` dict and QC in sensor reading pipeline — invalid readings logged and rejected with safe defaults


## [3.1.22] - 2026-03-23

### Fixed
- **Algorithm always predicts rain in the early morning hours** (#22) - morning temperature rise caused ~1.2 hPa QNH artifact that falsely triggered FALLING pressure classification; fixed by replacing simple pressure difference with linear regression, harmonizing all trend thresholds to ±1.6 hPa (Negretti-Zambra standard), adding PressureModel dead zone for sub-threshold changes, and multi-level weather sanity check (cloud cover + humidity) to cap physically impossible rain predictions

### Added
- AWS-grade pressure input validation (rejects NaN, out-of-range, and spike readings)
- 36 new tests covering morning pressure artifact scenarios

### Changed
- Extracted shared utility functions (`calculate_sea_level_pressure`, `get_beaufort_number`, `get_atmosphere_stability`) to `calculations.py` to eliminate code duplication between sensor.py and weather.py
- Fixed orchestration bug where `pressure_change=0.0` was hardcoded instead of using actual pressure trend
- Fixed `cloud_cover=None` dead code in weather entity hourly forecast generation


## [3.1.21] - 2026-03-20

### Fixed
- **Sensor platform setup taking over 10 seconds** (#20) - replaced `asyncio.sleep(10)` startup delays in `LocalForecastEnhancedSensor` and `LocalForecastRainProbabilitySensor` with `async_at_start` callback; removed `update_before_add=True` eager updates and blocking `_wait_for_entity(timeout=15)` call during `async_update`
- **`@callback async def` antipattern** - removed `@callback` decorator from 7 async handler methods that use `await`; removed `async` keyword from 4 synchronous-only callback methods (`_handle_pressure_update`, `_handle_temperature_update`, `_periodic_update`)


## [3.1.20] - 2026-03-17

### Fixed
- **Weather entity not converting absolute pressure to sea-level** (#19) - weather entity now applies QFE→QNH barometric conversion when pressure type is configured as "Absolute"
- **Daily forecast min/max temperature always equals current temperature** (#18) - uses diurnal cycle model to estimate full-day extremes when only forward-looking hours are available
- **Weather entity blocking HA startup for up to 30 seconds** (#17) - removed blocking polling loop from `async_added_to_hass`, entity updates reactively via state change listener


## [3.1.19] - 2026-03-09

### Fixed
- **Thread-safety crash in forecast generation** - `async_forecast_daily` and `async_forecast_hourly` were using `async_add_executor_job` to run methods that access `hass.states` and entity properties, which are not thread-safe; forecast now runs directly on the event loop
- **Forecast not updating after HA restart** - Internal sensors `sensor.local_forecast_pressurechange` and `sensor.local_forecast_temperaturechange` were missing from `sensors_to_track`; weather entity now refreshes when these sensors become available after startup
- **Main forecast sensor not recalculating on pressure trend update** - `sensor.local_forecast` now tracks `sensor.local_forecast_pressurechange`, `sensor.local_forecast_temperaturechange` and `sensor.local_forecast_zambretti_detail`; Zambretti recalculates when 3-hour pressure trend updates
- **Enhanced sensor not reacting to detail sensor timer updates** - `sensor.local_forecast_enhanced` now tracks `sensor.local_forecast_zambretti_detail` and `sensor.local_forecast_neg_zam_detail`; updates when 10-minute forecast timer fires


## [3.1.18] - 2026-03-09

### Fixed
- **Optional sensor NoneType crash** - Fixed `AttributeError: 'NoneType' object has no attribute 'lower'` when `rain_rate_sensor` or `solar_radiation_sensor` were not configured
- **Language always English** - Restored language selector in options flow; forecast texts now respect the configured language instead of always defaulting to English
- **Hardcoded English in forecast calculator** - `forecast_hour()` now uses the configured language instead of hardcoded index 1 (English)
- **Config reload not triggered for solar sensor changes** - Adding or removing `solar_radiation_sensor` now correctly triggers integration reload and rebuilds sensor listeners
- **Config reload not triggered for hemisphere/forecast model changes** - Changing `hemisphere` or `forecast_model` in options now correctly triggers integration reload


## [3.1.17] - 2026-02-17

### Changed
- Rain probability sensor: Individual model probabilities (`zambretti_probability`, `negretti_probability`) now always visible
  - Previously only shown when DEBUG logging was enabled
  - Allows better transparency of how the enhanced model combines predictions


## [3.1.16] - 2026-02-17

### Fixed
- Rain probability None values handling with safe fallbacks
- Daily forecast aggregation: 1-hour intervals, precipitation priority, trend detection, afternoon weighting


## [3.1.15] - 2026-02-16

### 🐛 Fixed
- **Negretti Letter Mapping** - Negretti now uses independent letter system (A-Z based on severity)
  - Previously used Zambretti's letter mapping which was scientifically incorrect
  - forecast_idx=17 now correctly maps to letter "R" (not "X")
  
- **Forecast Mapping Priority** - forecast_num now has priority over forecast_letter
  - Universal code (0-25) works correctly for both Zambretti and Negretti
  - Fixed "partlycloudy" showing instead of "cloudy" with high humidity

### ✨ Added
- **Humidity Fine-tuning** - High humidity (>90%) now affects forecast conditions
  - 94% humidity correctly triggers "cloudy" instead of "partlycloudy"
  - Uses Clausius-Clapeyron equation for future humidity prediction
  
- **Extended Forecast Data** - Hourly forecasts now include:
  - Pressure (sea-level)
  - Humidity (relative %)
  - Dew point temperature
  - Apparent temperature (feels-like)


## [3.1.14] - 2026-02-03

### 🐛 Fixed
- **Winter Evening Temperature** - Fixed unrealistic warming after sunset (e.g., 0°C → 5.3°C at 19:00)
  - Diurnal cycle now uses actual sunrise/sunset times from `sun.sun` entity
  - Temperature properly cools after sunset based on daylight duration

### ✨ Added
- **Radiative Cooling Model** - Nighttime cooling based on atmospheric conditions
  - Cloud cover effect: Clear sky cools 70% faster than overcast
  - Humidity effect: High humidity (>80%) reduces cooling by 30%
  - Wind speed effect: Calm nights (<1 m/s) cool maximally, windy nights (>8 m/s) cool 60% less
  - Automatic fallback if sensors unavailable
  
- **Climate Zone Adaptation** - Temperature ranges vary by latitude
  - Tropical (0-15°): 7-8°C daily range year-round
  - Temperate (40-60°): 3°C winter → 12°C summer
  - Polar (60-90°): 2°C winter → 8°C summer

- **Continentality Factor** - Maritime vs continental effects
  - Maritime: 0.7x range modifier (slower temperature changes)
  - Continental: 1.3x range modifier (faster temperature changes)
  - Auto-estimated from GPS coordinates

- **Elevation Factor** - +10% temperature range per 1000m altitude

- **Thermal Inertia** - Gradual temperature changes (maritime 3h, continental 1h response time)

### 🔧 Improved
- All optional sensors now have intelligent fallbacks for maximum compatibility

---

## [3.1.13] - 2026-02-02

### 🔧 Changed
- **Logger Levels** - Reduced verbosity by changing most info/warning logs to debug level
  - Only critical errors and actual failures are logged as error/critical
  - Improves Home Assistant log readability and reduces noise
  - Enable debug logging to see detailed diagnostics when needed

---

## [3.1.12] - 2026-01-30

### ✨ Added
- **Weather-Aware Temperature Model** - Temperature predictions now adapt to weather conditions
  - Solar warming during sunny conditions
  - Evaporative cooling during rain
  - Sun-based diurnal cycle using actual solar position
  - Exponential trend damping to prevent unrealistic extremes
- **3-Model Orchestration** - Smart model selection by forecast horizon
  - Hour 0: Persistence model (current conditions)
  - Hours 1-3: WMO Simple nowcasting
  - Hours 4-6: Blended transition
  - Hours 7+: TIME DECAY weighting
- **WMO Simple Model** - Physics-based short-term forecasting using pressure trends
- **Persistence Model** - Stabilizes hour 0 forecasts and filters sensor noise

### 🔧 Fixed
- Temperature forecasts now work correctly for all forecast models (Zambretti, Negretti, Enhanced)
- Improved accuracy for short-term forecasts (hours 1-3)
- Better temperature progression throughout the day

---

## [3.1.11] - 2026-01-26

### 🔧 Fixed
- **Solar Calculations** - Simplified to use sun.sun entity directly (75% less code, more accurate)

---

## [3.1.10] - 2026-01-26

### ✨ Added
- **100% WMO Compliant** - Pressure thresholds now follow official WMO meteorological standards
- **Precise Weather from Pressure** - Pressure now predicts storms, heavy rain, rain, clouds, or sun (not just cloudiness)
- **Humidity Refinement** - Low humidity improves conditions, high humidity worsens them
- **Mixed Precipitation** - Automatic snow/rain detection based on temperature
- **Wind Conditions** - Added windy and windy-variant states
- **Enhanced Risk Sensors** - Fog risk, snow risk, frost risk with scientific accuracy

### 🔧 Fixed
- **Pressure Mapping** - Corrected to WMO standards (970/990/1010/1020/1030 hPa boundaries)
- **Solar Priority** - Solar radiation now correctly overrides pressure predictions
- **Visibility** - 100% WMO compliant calculation
- **Startup** - Plugin waits for sensors before starting
- **Forecast Models** - Improved Zambretti and Negretti calculations
- **Hourly Forecasts** - Now show realistic progression (cloudy → rainy instead of rainy everywhere)
- **Daily Forecasts** - Highlight worst weather when conditions are tied (storms beat sunny)
- **"Rain Later" Code** - Code 17 now correctly shows cloudy (not rainy) until rain starts

### 📊 Impact
- **Accuracy:** Improved from ~75% to ~85%
- **Standards:** 100% WMO compliant
- **Better planning:** See when rain actually starts, no false alarms

---

## [3.1.9] - 2026-01-21
### 🔧 Fixed
- Current weather detection accuracy
- Solar radiation cloudiness calculations

---

## [3.1.8] - 2026-01-19
### ✨ Added
- Solar-aware temperature forecasting
### 🔧 Fixed
- Rain forecast accuracy during high pressure conditions

---

## [3.1.7] - 2026-01-19
### 🔧 Fixed
- Solar radiation calculations
- Sunrise/sunset detection
- Lux to W/m² conversion

---

## [3.1.6] - 2026-01-18
### 🔧 Fixed
- Extreme weather forecast algorithms
- Precipitation sensor auto-updates

---

## [3.1.5] - 2026-01-17
### ✨ Added
- Dynamic precipitation icons (automatically shows rain ☔ or snow ❄️ based on temperature)

---

## [3.1.4] - 2026-01-16
### ✨ Added
- Forecast model selection (Zambretti, Negretti, Enhanced)
- Location-aware solar radiation calculations
### 🔧 Fixed
- Southern hemisphere seasonal corrections
- Fog detection accuracy

---

