# Home Assistant Local Weather Forecast

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)
[![GitHub release](https://img.shields.io/github/release/wajo666/homeassistant-local-weather-forecast.svg)](https://github.com/wajo666/homeassistant-local-weather-forecast/releases)

## 🌤️ Offline Weather Forecasting Without External APIs

Get 3-day weather forecasts using only your local sensors. No cloud services, no API keys, no external dependencies. The only network request is optional and one-off: the clear-sky haze climatology of your area (see Sky condition).

**Developer:** [@wajo666](https://github.com/wajo666) | Inspired by [@HAuser1234](https://github.com/HAuser1234)'s original work

---

## ✨ Key Features

- 🎯 **Local Forecasts** - Works with basic sensors (pressure + temperature + humidity)
- 🔌 **Offline** - No internet connection required (one optional request at first start fetches the haze climatology of your area; without it a fixed value is used)
- 📅 **3-Day Forecast** - Hourly (24h) + Daily (3 days)
- 🌍 **Multi-language** - Auto-detects Home Assistant UI language (EN, DE, SK, IT, EL)
- 🔄 **Auto Unit Conversion** - Use any units (°F, inHg, mph, km/h, etc.)
- 🌡️ **Realistic Temperature Curve** - Sunrise, sunset and solar noon calculated for your location (any country, both hemispheres)
- 🧠 **Self-Calibrating** - Learns from your own sensors (temperature error, how often it really rains, how pressure trends continue) and corrects future forecasts — no external data
- 🎨 **Easy Setup** - Modern UI configuration (no YAML)

---

## 📋 Requirements

| Component | Minimum | Recommended |
|-----------|---------|-------------|
| Home Assistant | 2024.12.0 | Latest |
| Python | 3.12 | 3.12+ |
| HACS | 1.32.0+ | Latest |

---

## 📏 Sensors You Need

### Required (Minimum)
- ✅ **Pressure Sensor** (atmospheric_pressure) - The core of weather prediction

### Highly Recommended
- ⚠️ **Temperature Sensor** - For snow/frost detection and better accuracy
- ⚠️ **Humidity Sensor** - For fog detection and moisture confirmation

### Optional (Enhanced Features)
- ☀️ **Solar Radiation Sensor** (W/m² or lux) - Real-time cloud detection (if the sensor publishes a measured `cloud_coverage` attribute, that value is used; otherwise the cloud cover is estimated from the radiation)
- 🌧️ **Rain Sensor** - Definitive precipitation detection
- 💨 **Wind Speed + Direction** - Wind correction of the Zambretti / Negretti forecasts (30-minute mean wind, so a wavering vane does not flip the forecast; no correction without a direction), `windy` condition, fog and night cooling; the wind direction also enables the **Sager Weathercaster** model
- 💨 **Wind Gust** - `windy` condition (gusts ≥ 17.2 m/s) and hail conditions

### Supported Units (Auto-Converted)

| Sensor | Supported Units | Examples |
|--------|-----------------|----------|
| **Pressure** | hPa, mbar, inHg, mmHg, kPa, psi | 1013 hPa, 29.92 inHg |
| **Temperature** | °C, °F, K | 20°C, 68°F |
| **Wind Speed** | m/s, km/h, mph, knots | 10 m/s, 36 km/h |
| **Rain Rate** | mm/h, in/h, mm, in | 2.5 mm/h, 0.1 in/h, 0.303 mm |
| **Solar Radiation** | W/m², lx, klx | 850 W/m², 50000 lx |

💡 **Don't worry about units!** The integration automatically converts everything (including lux → W/m², in/h → mm/h).

---

## 🌧️ Rain Sensor — Setup Guide

### Supported Sensor Types

| `device_class` | Units | `rainy` | `pouring` | Examples |
|----------------|-------|---------|-----------|---------|
| `precipitation_intensity` | mm/h, in/h | ✅ | ✅ | Ecowitt `rain_rate`, Froggit, WS80/WS90 native rate |
| `precipitation` | mm, in | ✅ | ❌ | Netatmo raw, generic accumulation sensor |

> ⚠️ **If your station only provides accumulation sensors (mm/in) and you want `pouring` detection, you must create a template sensor that outputs mm/h.** See examples below.

---

### Option A — Native rate sensor (recommended)

If your station provides a `rain_rate` or similar sensor with `device_class: precipitation_intensity` and unit `mm/h` or `in/h`, use it directly — no template needed:

```yaml
# In Local Weather Forecast config:
rain_rate_sensor: sensor.your_rain_rate_sensor
```

---

### Option B — Netatmo (instant + rolling hourly)

Netatmo exposes three rain sensors, none of which are native mm/h (replace the entity IDs below with yours). The best approach combines the instant sensor (gate: is it raining *right now?*) with the rolling hourly sensor (rate: how much per hour?):

```yaml
# configuration.yaml — template sensor
template:
  - sensor:
      - name: "Netatmo Rain Rate"
        unique_id: netatmo_rain_rate
        unit_of_measurement: "mm/h"
        device_class: precipitation_intensity
        state_class: measurement
        state: >
          {% set instant = states('sensor.netatmo_rain') | float(0) %}
          {% set hourly  = states('sensor.netatmo_rain_last_hour') | float(0) %}
          {% if instant > 0 %}
            {{ hourly | round(2) }}
          {% else %}
            0.0
          {% endif %}
```

> **Why this works:** The hourly rolling sensor is a true 60-minute sliding window calculated server-side by Netatmo — it equals mm/h directly. The instant sensor gates the output so the value drops to 0 immediately when rain stops (the hourly sensor would lag by up to 60 minutes on its own).

---

### Option C — Generic accumulation sensor only (trigger-based)

If you only have a single mm accumulation sensor (no hourly equivalent), use a trigger-based template to calculate mm/h dynamically from the update interval:

```yaml
# configuration.yaml — trigger-based template sensor
template:
  - trigger:
      - trigger: state
        entity_id: sensor.your_rain_mm_sensor
        not_to: ["unknown", "unavailable"]
    sensor:
      - name: "Rain Rate Calculated"
        unique_id: rain_rate_calculated
        unit_of_measurement: "mm/h"
        device_class: precipitation_intensity
        state_class: measurement
        state: >
          {% set mm = trigger.to_state.state | float(0) %}
          {% if mm <= 0 %}
            0.0
          {% else %}
            {% set elapsed_s = (
                trigger.to_state.last_changed -
                trigger.from_state.last_changed
              ).total_seconds() %}
            {% if 30 < elapsed_s < 1800 %}
              {{ (mm / (elapsed_s / 3600)) | round(2) }}
            {% else %}
              {{ (mm * 6) | round(2) }}
            {% endif %}
          {% endif %}
```

> **How it works:** Uses `last_changed` timestamps to calculate the actual measurement interval dynamically (works for 5-min, 6-min, 10-min — any interval). Falls back to a 10-minute assumption if the interval is outside a valid range (e.g. after a long dry period).

---



### 🌡️ Weather Detection Priority System

The current condition is decided in this order; the first step that applies wins:

```
 1. Exceptional  pressure < 950 hPa, or pressure change > 10 hPa/3h
 2. Rain sensor  precipitation measured → snowy / snowy-rainy / hail /
                 lightning-rainy / pouring / rainy
 3. Fog          dew point spread + humidity + wind
 4. Sky          solar sensor (daytime) → cloud cover in oktas
                 otherwise: pressure guess, refined by humidity
 5. Wind         sunny / partlycloudy / cloudy → windy / windy-variant
                 if mean wind ≥ 10.8 m/s or gusts ≥ 17.2 m/s
    Night        sunny → clear-night
```

---

#### 1. Exceptional Weather ⚠️
- Pressure < 950 hPa → `exceptional` (hurricane-force low)
- Pressure change > 10 hPa/3h → `exceptional` (storm-rate change; Met Office: > 6 hPa/3h is "very rapid")
- A strong anticyclone is settled weather and is not `exceptional`

#### 2. Rain Sensor 🌧️
- Active precipitation detected → immediate classification
- Precipitation type from the wet-bulb temperature Tw (temperature + humidity; without humidity Tw = T):
  - Tw ≤ 0.5°C → `snowy` (dry air keeps flakes frozen even at a few °C above zero)
  - Tw 0.5–1.5°C → `snowy-rainy`
  - Tw ≥ 1.5°C → liquid precipitation (e.g. 2.8°C at RH 96% is rain, Tw ≈ 2.4°C)
- The same rule sets snow/sleet in the pressure fallback, the hourly and daily forecasts and the rain probability icon
- Liquid precipitation:
  - Hail conditions → `hail`
  - Convective HIGH risk (T≥22°C, Td≥14°C, RH≥65%, P 1005–1022 hPa) → `lightning-rainy`
  - Rate >7.5 mm/h → `pouring` *(only with `precipitation_intensity` sensor)*
  - Otherwise → `rainy`
- Hail conditions: 18–35°C + RH>65% + gust_ratio>2.0 + gust≥15 m/s + P<1015 hPa
- Thunder (`lightning-rainy`) needs convection, so it comes only from the convective risk check — low pressure alone (a deep low) means rain and wind, not a thunderstorm

> ⚠️ **Pouring detection requires `device_class: precipitation_intensity` (mm/h or in/h).**
> Accumulation sensors (`device_class: precipitation`, mm/in) detect rainy only.
> See [Rain Sensor Setup Guide](#-rain-sensor--setup-guide) above.

#### 3. Fog 🌫️ (WMO: fog < 1 km visibility, mist 1–5 km)
- Dense fog: dew point spread <0.3°C + RH>98%
- Fog: spread <0.5°C + RH>97% + wind <3 m/s
- Dense mist (shown as `fog`): spread <1.5°C + RH>90% + wind <1 m/s, at night or when the sun is too weak to burn it off
- Once shown, fog ends only when the air is clearly drier (spread 0.3 °C higher, RH 1.5 % lower or wind 0.5 m/s stronger than the rule), so a reading wavering at a threshold does not flip `fog` ↔ `cloudy`
- Mist (spread <4°C + RH>85%) only lowers `visibility`; HA has no mist condition

#### 4. Sky ☀️☁️

**With a solar radiation sensor (daytime):**
- Cloud cover: the sensor's own `cloud_coverage` attribute if it has one, otherwise estimated:
  - Clear-sky radiation for the sun height, altitude and date (Ineichen & Perez 2002) with the Linke turbidity (haze) of the month at your location
  - The turbidity comes from the NASA POWER clear-sky climatology (CERES, 2001 to date) of your 1° grid cell: fetched once at first start (only the centre of the cell is sent, not your location), fitted to 12 monthly values, stored and used offline. Without network or on any error a fixed turbidity 3 is used and the fetch is tried again at the next start. In central Europe this gives ~2.9 in winter and ~4.7 in summer; hazy, humid or dusty climates get higher values, so a clear day is not read as partly cloudy. Attribute `linke_turbidity` shows the value in use. Data: NASA Langley Research Center (LaRC) POWER Project
  - Clear-sky index k = measured / clear-sky radiation, averaged over 20 minutes (one reading only shows whether the sun disc is covered right now)
  - Clear sky: k at least 0.75 (like the Cumulus MX sunshine threshold, a margin for haze and model or sensor error up to ~25 %) and steady over the 20 minutes
  - Sun between clouds: k reached 0.75 at times but varies (a clear sky follows the clear-sky curve smoothly, simplified shape test of Reno & Hansen 2016) → partly cloudy, 3-6 oktas
  - Otherwise cloud cover from the mean k by Kasten & Czeplak (1980); an overcast varies in thickness too, but the sun never shines through it
- Condition by oktas (eighths of sky). HA has three sky states for five WMO classes; its `cloudy` icon is a fully grey sky, so it is kept for a nearly closed sky:
  - 0-2 oktas (clear, few) → `sunny`
  - 3-6 oktas (scattered, broken) → `partlycloudy`
  - 7-8 oktas (nearly closed, overcast) → `cloudy`
- The measurement is used as it is; pressure and humidity do not change it
- Only with the sun at least 10° high: lower, the sun is often behind buildings, trees or hills and every sensor reads its worst. Below 10° the last value from a higher sun is kept for up to 3 hours (a clear afternoon stays clear at sunset); with none (morning) the pressure guess below is used

**Without solar data (no sensor, night, or sun below 10° with no recent reading):** a rough pressure guess — there is no WMO rule mapping pressure to sky condition. With a rain sensor the low-pressure ranges show `cloudy` and the sensor decides about precipitation:
- <990 hPa → `pouring` (or `snowy` / `snowy-rainy` by wet-bulb temperature)
- 990-1000 hPa → `rainy` (or snow/sleet)
- 1000-1013 hPa → `cloudy`
- 1013-1020 hPa → `partlycloudy`
- ≥1020 hPa → `sunny` / `clear-night`

then refined by humidity:
- Precipitation guessed from pressure (no rain sensor) needs RH ≥ 80 % — rain reaching the ground keeps the surface air near saturation; drier air → `cloudy`
- RH < 50 % → `cloudy` becomes `partlycloudy`
- RH > 80 % in daytime → one step more cloud (`sunny` → `partlycloudy` → `cloudy`)
- Humidity never creates or intensifies precipitation, and at night it changes nothing (high night-time RH is the normal result of cooling, not a sign of cloud)

#### 5. Wind 💨
- Activates when: mean wind ≥10.8 m/s (Beaufort 6+) or gusts ≥17.2 m/s (Beaufort 8, usual wind-warning level); gusts alone below that do not make a "windy" day
- Overrides only basic cloudiness:
  - `sunny/clear/partlycloudy` → `windy`
  - `cloudy` → `windy-variant`
- **Cannot override:** rain, snow, fog (they have priority)

#### 🌙 Night
- `sunny` → `clear-night` after sunset
- Day and night of the forecast hours come from the sun position at your location (any time zone, polar day and polar night); the current hour follows `sun.sun`

### Real-World Examples

**Example 1: Morning - Clear sky, pressure 1025 hPa, solar sensor**
```
1. Exceptional: 1025 hPa, change +0.4 hPa/3h → no
2. Rain sensor: 0 mm/h → no
3. Fog: RH 60 %, spread 5 °C → no
4. Sky: 1000 W/m² (clear sky 1100) → k 0.91 → 0 % cloud → "sunny"
5. Wind: 3.5 m/s → no override

Result: SUNNY ☀️ (from solar radiation)
```

**Example 2: Afternoon - Light precipitation, temp 1.5°C, RH 97%**
```
2. Rain sensor: 2.5 mm/h
   Temp 1.5 °C, RH 97 % → wet-bulb 1.1 °C (0.5–1.5 °C) → mixed

Result: SNOWY-RAINY 🌨️ (rain sensor decides, later steps skipped)
```

**Example 3: Night - Foggy, pressure 1010 hPa**
```
2. Rain sensor: no rain
3. Fog: spread 0.4 °C < 0.5, RH 97.5 % > 97, wind 1.5 m/s < 3 → "fog"

Result: FOG 🌫️ (later steps skipped)
```

**Example 4: Day - Humid, no solar sensor**
```
4. Sky: no solar sensor
   Pressure 1016 hPa → "partlycloudy"
   RH 88 % in daytime → one step more cloud → "cloudy"
5. Wind: 2.1 m/s → no override

Result: CLOUDY ☁️ (pressure + humidity)
```

**Example 5: Evening - After sunset, pressure 1028 hPa, RH 92 %**
```
4. Sky: night, no solar data
   Pressure 1028 hPa → "clear-night"
   Humidity: night → no change (high RH after sunset is normal)
5. Wind: 4.2 m/s → no override

Result: CLEAR-NIGHT 🌙
```

**Example 6: Windy day - Pressure 1015 hPa, wind 12.5 m/s**
```
4. Sky: 450 W/m² (clear sky 700), steady → k 0.64 → ~62 % cloud (5 oktas) → "partlycloudy"
5. Wind: mean 12.5 m/s ≥ 10.8 → "partlycloudy" becomes "windy"

Result: WINDY 💨
```

---

## 🌡️ Derived Values

| Value | Method |
|---|---|
| **Visibility** | From humidity by Gultepe et al. (2006): RH 80 % ≈ 28 km, 90 % ≈ 18 km, 95 % ≈ 10 km, 98 % ≈ 5 km. Fog (< 1 km) and mist (1–5 km) come only from the dew point spread, not from humidity alone. |
| **UV index** | From the sun height (12.5·sin(elevation)^2.42, Madronich 2007, +10 %/1000 m altitude, WHO) scaled by the clouds measured by the solar sensor. Clear summer noon ≈ 8–10, winter noon ≈ 1. Needs a solar sensor. |

## 🧭 Condition Forecast

**Zambretti** and **Negretti & Zambra** are two versions of the classic
barometric forecaster: sea-level pressure, 3-hour tendency (steady within
±1.6 hPa), season and wind direction give one of 26 forecasts from "Settled
fine" (A) to "Stormy, much rain" (Z). Both use the original scales
(Zambretti 1–32, Negretti & Zambra slide rule 950–1050 hPa). Pressures beyond
the scale give the end of the scale ("Exceptional weather" for Negretti).

**Enhanced** (recommended) builds the hourly forecast like this:

| Hours | Source |
|-------|--------|
| 0 | The observed current condition |
| 1–3 | Nowcast: current condition moved gradually with the pressure tendency (Met Office terms: rising/falling 1.6–3.5 hPa, quickly 3.6–6, very rapidly >6 hPa per 3 h) |
| 4–6 | Linear blend from the nowcast to the barometric forecast |
| 7+ | Mean of Zambretti and Negretti & Zambra, plus Sager up to hour 24 when it runs (equal weights — none has been shown to be better) |

A barometric forecast covers about the next 12 hours, so the forecast for
hour *h* uses the pressure reading predicted for *h − 12* (the measured
pressure trend continues with damping and levels off — learned from your
station's own pressure history once enough data exists). Rain codes are capped to
"Fairly fine" for the first 6 hours only when the air is clearly too dry
(cloud cover < 25 % and RH < 50 %, or RH < 35 % without a cloud measurement).

### Sager Weathercaster

The Sager Weathercaster (Raymond M. Sager, 1942) forecasts the next 12–24 hours
from the wind direction and its change over 6 hours, the sea-level pressure and
its 6-hour change, and the sky. It is used only when a **wind direction sensor**
is configured and the **Sager Weathercaster** option is on (default on).

| Input | Source | Without it |
|-------|--------|------------|
| Sea-level pressure + 6 h change | Pressure sensor (from Recorder history after a restart) | Sager waits until 5 h of readings exist (`sager_status: warming_up`) |
| Wind direction + 6 h change | Wind direction sensor (mean of the last 30 min; a new compass point only 10° past the sector edge, so a wavering vane does not flip the forecast) | Sager is not used (`no_wind_direction`) |
| Calm (no wind) | Wind speed sensor (< 0.3 m/s) | Wind is never treated as calm |
| Sky | Rain sensor (raining) → measured cloud cover (solar sensor) → weather entity condition → rough sky from pressure | — |

Sager's forecast letter (A–Y) is mapped to the same 0–25 forecast code as the
other models. In **Enhanced** it is a third vote next to Zambretti and Negretti
& Zambra for hours 4–24 (equal weights, mean of the three codes); hours 0–3 stay
the observed condition and nowcast, and after 24 hours Sager does not vote.
The `sensor.local_forecast_enhanced` forecast text (the barometric forecast for
now) also includes the Sager vote. The weather entity's current condition is
measured, not forecast, so Sager does not change it.
It can also be selected as its own **forecast model** (`sager`): the forecast
then uses Sager's code for the next 24 hours and the Zambretti + Negretti mean
when Sager has no forecast (warming up, missing table entry) and after 24 hours.
The precipitation probability sensor uses the Zambretti + Negretti values for
the Sager model (Sager gives no rain probability).

The Sager table (`sager_table.py`) comes from the
[openHAB Sager Weathercaster binding](https://github.com/openhab/openhab-addons/tree/main/bundles/org.openhab.binding.sagercaster)
and is licensed under the Eclipse Public License 2.0
([LICENSES/EPL-2.0.txt](LICENSES/EPL-2.0.txt)); the rest of the code is MIT.

A barometer cannot forecast thunderstorms (they need convection), so the
"stormy" forecasts are shown as heavy rain (`pouring`); `lightning-rainy`
comes only from the convective risk check.

**Precipitation probability** is a general value per forecast (from 5 % for
"Settled fine" to 95 % for "Stormy, much rain"), not tuned to a station. The
first hours start from the weather observed now (sunny 5 %, partly cloudy 15 %,
cloudy 30 %, raining 90 %), follow the pressure tendency and pass into the
barometric value by hour 6. While the rain sensor measures precipitation, the
current hour is at least 95 %. The daily value is the highest hourly value of the
daytime hours (07–19 h), pulled towards the climate for days 2–3. With a rain
sensor the probabilities are calibrated by your station's own record (see
Forecast Verification).

**Daily condition:** precipitation wins if it lasts at least 2 daytime hours
(a single hour of downpour shows `rainy`, any thunderstorm hour shows
`lightning-rainy`); otherwise the most frequent daytime condition, afternoon
hours counted double.

---

## 🌡️ Temperature Forecast

The hourly and daily temperature forecast is calculated from formulas and your
own sensors only — the same way for all three forecast models (Zambretti,
Negretti & Zambra, Enhanced):

| Component | How it works |
|-----------|--------------|
| **Daily curve** | Solar geometry for your latitude/longitude and date (declination, equation of time). Minimum about 1 h after sunrise (the low morning sun warms the ground first), maximum 1.5–3 h after solar noon, fast cooling after sunset that slows towards morning (Parton & Logan model). |
| **Day/night range** | Typical range from the noon sun height (≈4 °C mid-latitude winter, ≈7 °C summer), scaled by sky cover, humidity and wind: clear calm nights cool much more than cloudy windy ones. |
| **Sky cover** | Measured by the solar radiation sensor for the next hours, then taken from the forecast model. At night the last value measured with the sun at least 10° high is used for up to 15 h (an overcast evening usually stays overcast). |
| **Nowcast** | The part of the measured 1-hour trend that the daily curve does not explain (front, clouds arriving or clearing) steers the first 2–3 hours. |
| **Dew point limit** | The temperature is not forecast much below the dew point (dew/frost/fog release heat), at any hour, so the curve does not drop when the sun rises. |
| **Humid / dry nights** | Humid air cools less at night, very dry air more (up to ±0.6 °C). The offset builds up from the afternoon maximum to the morning minimum and fades as the temperature rises again; a night reading already contains it. |
| **Real-time start** | The curve starts at the time of the reading (e.g. 07:45), not at the full hour the forecast hours are counted from. |
| **Fine-weather tendency** | High pressure warms in summer but cools in winter (low sun cannot balance the night-time heat loss). |
| **Precipitation cooling** | Rain, showers and storms in the forecast cool the air towards its wet-bulb temperature (a lot in dry air, almost nothing in saturated air), building up over about 3 hours. Unsettled and wet forecasts have no other cooling trend. |
| **Continuous curve** | Each hour continues the previous one, so the curve does not jump when the forecast code changes from one hour to the next. |
| **Days 2–3** | Gradually pulled towards the mean daily max/min of your station's last 14 days (Home Assistant long-term statistics), because pressure-based forecasts lose skill beyond ~24 h. |
| **Today's high/low** | The hours already past are measured: the temperature sensor's min/max since local midnight (Home Assistant statistics) is combined with the forecast for the rest of the day. Without statistics the past extremes are estimated from the daily curve. |
| **Steady days 2–3** | The high/low of the coming days come from the current temperature, so they shifted with the hour they were computed at. Successive forecasts are averaged (lagged average): each hour the shown value moves a fifth of the way to the new forecast; after more than 3 h without an update the new forecast is taken as is. Today is not averaged. |

### 🧠 Forecast Verification (Self-Calibration)

Every hour the integration stores its hourly temperature forecast and later
compares it with the measured temperature. The mean error is learned per lead
time (1–3 h, 4–6 h, 7–12 h, 13–24 h, interpolated between them so there is no
step at their edges) and hour of day, and subtracted from new
forecasts once enough samples exist (10 verified days per lead bucket and hour).
Beyond 24 h (daily forecast) the 13–24 h correction for that hour of day goes on.

The daily high/low has its own learned correction: a smooth hourly curve
misses hot afternoons and cold mornings. When a day is over, its measured
high/low (Home Assistant statistics) is compared with every daily forecast made
for it, per lead day (today, tomorrow, the day after) and 3-hour window of the
time the forecast was made. Forecasts of one window count once per day; the
mean error (moving average over about 20 days, so it follows the seasons) is
added once 10 days were checked. Today is corrected only until noon, later its
measured values rule.
All forecasts of one lead bucket made for the same hour count as one sample,
because they are checked against the same weather. Each hour of the day is
learned on its own, so the applied correction averages it with the hours
before and after (1-2-1); the noise of single hours does not step the curve.
This adapts the forecast to your microclimate and sensor placement. The dew point
of a corrected hour is kept and its relative humidity recomputed for the
corrected temperature. Statistics are kept per forecast model and survive
restarts, so after switching the model its correction is learned anew.

Weather entity attributes:

| Attribute | Meaning |
|-----------|---------|
| `forecast_mae` | Mean absolute error of the shown forecast (°C) |
| `forecast_mae_uncorrected` | Same, before the learned correction |
| `forecast_mean_error` | Average bias of the formulas (+ = forecast too cold) |
| `forecast_verification_samples` | Number of verified predictions |
| `station_mean_max_14d`, `station_mean_min_14d` | Station climate used for days 2–3 |

`sensor.local_forecast_enhanced` → `accuracy_estimate` shows the measured
accuracy (e.g. `±1.2 °C`) once 48 predictions were verified.

The integration also learns from its own sensors, all offline:

| What | Needs | How |
|------|-------|-----|
| **Precipitation probability** | Rain sensor | Each hourly probability is checked against the rain sensor: did it rain in that hour? Per lead time and 10 % probability band, the general value is blended with how often it really rained here (after 30 checks per band; the general value keeps the weight of 50 checks). Hours at ≤ 2 °C are not judged (unheated gauges miss snow), unless the gauge is marked as heated (`rain_gauge_heated`). |
| **Days 2–3 probability** | — / rain sensor | A barometer has little skill beyond ~24 h, so the daily probability is pulled towards the climate: tomorrow keeps 85 %, the day after 70 % of the forecast value, the rest is the station's share of wet days (learned from the rain sensor after 14 days), or 50 % ("unknown") without one. |
| **Pressure trend** | — | Every hour the pressure and its 3-hour tendency are stored; 3, 6, 12 and 24 h later the change that really followed is compared with a straight continuation. The learned share replaces the default damping as samples accumulate. |

| Attribute | Meaning |
|-----------|---------|
| `rain_verification_samples` | Number of checked precipitation predictions |
| `rain_brier_score` / `rain_brier_score_uncorrected` | Brier score of the shown / general probabilities (0 = perfect, lower is better; 0.25 = always saying 50 %) |
| `station_wet_day_share` | Share of days with measured precipitation |
| `pressure_trend_persistence` | How much of a 3-hour tendency continued after 3/6/12/24 h (1 = fully) |

### 📚 Analog Forecast (Station History)

The weather entity keeps an hourly log of your station's own measurements
(sea-level pressure, 3-hour tendency, temperature, humidity, wind, whether it
rained, cloud cover) for up to two years. Every hour it looks up the 30 past
hours that were most similar to now (pressure, tendency, temperature,
humidity, wind direction and time of day, within ±45 days of today's date in
any year). What followed them - the temperature change after 3/6/12/24 h and
how often it rained in each of the next 24 hours - is the analog forecast. It
knows local effects (valley, coast, lee of a hill) that the general barometer
rules do not.

- **Inputs:** only your own sensors. Pressure is enough; every other sensor
  adds a feature. Rain is only used with a rain sensor (no sensor = unknown,
  never "dry").
- **History import:** on first start the empty log is filled once with up to
  365 days of Home Assistant's long-term statistics (`analog_history_import`).
  This works for sensors with a `state_class`. Wind direction is not imported
  (hourly means of an angle are meaningless), it is collected live.
- **Starts after:** 30 days in the log, and at least 30 past hours within
  ±45 days of today's date. Until then `analog_status` is `collecting`.
- **When it changes the forecast:** every analog prediction is checked like
  the main forecast. The analog gets 50 % weight in the next 24 hours only
  after 100 checked hours *and* a smaller error than the current forecast
  for the same hours (temperature: mean absolute error, rain: Brier score;
  all forecasts made for one hour count as one checked hour). This is kept
  per forecast model, so after switching the model the analog starts again.
  Temperature and rain are judged separately. Until then it only learns.
- **Off:** `enable_analog` in **Configure**. Needs the weather entity.

| Attribute (weather entity) | Meaning |
|-----------|---------|
| `analog_status` | `ok` (analogs found), `collecting` (log too short), `disabled` |
| `analog_days` | Days in the station log |
| `analog_verification_samples` | Checked hours of the analog temperature forecast |
| `analog_rain_weight` / `analog_temperature_weight` | Current weight of the analog in the forecast (0 or 0.5) |

**Diurnal persistence.** From the same log the temperature of every coming
hour is also taken as the same hour of the last measured day, shifted by how
much warmer or colder it is now than 24 hours ago (that shift fades by 10 %
per hour). It carries the station's own daily shape - desert, tropics, coast,
valley, sea breeze - that no formula knows. It is checked like the analog
(100 checked hours, smaller error than the forecast) and then blended in with
the weight `error of the forecast / (error of the forecast + error of the
persistence)`, at most 0.8. On a one-year replay of six stations in different
climates (Central Europe, Atlantic coast, Alpine valley, desert, tropics,
southern hemisphere) it switched itself on at five of them. Uses the station log, so it is off with
`enable_analog`.

| Attribute (weather entity) | Meaning |
|-----------|---------|
| `persistence_weight` | Current weight of the diurnal persistence in the temperature (0 until proven) |
| `persistence_verification_samples` | Checked hours |

### 🎯 Rain Probability MOS

With a rain sensor, a small logistic regression (model output statistics,
MOS) learns how the forecast rain chance and the current pressure tendency,
humidity, dew point spread, wind direction and cloud cover relate to the rain
your gauge measured in that hour. It is trained per lead time (1–3, 4–6, 7–12,
13–24 h) and forecast model, one step per checked hour. A missing sensor is
simply left out.

MOS replaces the 10 % band calibration above only after 200 checked hours in
that lead time *and* a smaller Brier score than the band calibration over the
last ~500 hours. Otherwise the band calibration stays. Without a rain sensor
nothing changes. MOS works in the weather entity's forecast, so it needs the
weather entity. Off: `enable_rain_mos` in **Configure**.

| Attribute (weather entity) | Meaning |
|-----------|---------|
| `rain_mos_samples` | Checked hours MOS has learned from |
| `rain_mos_brier` | Brier score of MOS (lower is better) |
| `rain_mos_active` | `true` when MOS gives the shown probability (in at least one lead time) |

---

## 🚀 Installation

### Via HACS (Recommended)

1. Open HACS in Home Assistant
2. Click **Integrations** → **⋮** (menu) → **Custom repositories**
3. Add repository URL: `https://github.com/wajo666/homeassistant-local-weather-forecast`
4. Category: **Integration**
5. Click **Add** → Find **Local Weather Forecast** → **Download**
6. **Restart Home Assistant**
7. Go to **Settings** → **Devices & Services** → **Add Integration**
8. Search for **Local Weather Forecast** and configure

### Manual Installation

1. Download latest release from [GitHub](https://github.com/wajo666/homeassistant-local-weather-forecast/releases)
2. Extract to `config/custom_components/local_weather_forecast/`
3. Restart Home Assistant
4. Add via UI: **Settings** → **Devices & Services** → **Add Integration**

---

## ⚙️ Configuration

### Quick Setup

1. **Add Integration** - Search "Local Weather Forecast"
2. **Select Sensors:**
   - Pressure sensor (required)
   - Temperature (recommended)
   - Optional: wind direction, wind speed
3. **Configure Location:**
   - Elevation (default from Home Assistant)
   - Pressure type: station pressure (QFE) or sea-level (QNH)
   - Hemisphere (auto-detected from Home Assistant's latitude)
4. **Choose Forecast Model:**
   - **Enhanced Dynamic** (recommended) - combines both models
   - Zambretti - Traditional algorithm
   - Negretti & Zambra - Classic method
5. Done! ✅
6. **Add humidity, wind gust, rain and solar sensors** under **Configure** (below) — they are not offered in the first setup step

### Options (Can Change Anytime)

Go to **Settings** → **Integrations** → **Local Weather Forecast** → **Configure**

- Add/remove sensors (humidity, wind gust, rain, solar radiation and the others)
- Change forecast model
- Adjust pressure type (QFE/QNH) and elevation
- Hemisphere
- Language of the forecast texts
- Enable/disable the weather entity
- Sager Weathercaster on/off (`enable_sager`, default on; needs a wind direction sensor)
- Analog forecast on/off (`enable_analog`, default on; needs the weather entity)
- History import for the analog forecast (`analog_history_import`, default on; runs once while the log is empty)
- Rain probability MOS on/off (`enable_rain_mos`, default on; needs a rain sensor and the weather entity)
- Heated rain gauge (`rain_gauge_heated`, default off): the gauge melts snow, so hours at ≤ 2 °C are also used to learn and check the precipitation forecast (rain calibration, rain MOS, analog rain, station log and its history import)

| Forecast model | Uses |
|----------------|------|
| `enhanced` (default) | Observed condition, nowcast, then the mean of Zambretti, Negretti & Zambra and (hours 4–24, when running) Sager |
| `zambretti` | Zambretti only |
| `negretti` | Negretti & Zambra only |
| `sager` | Sager for 24 hours, else the Zambretti + Negretti mean (needs a wind direction sensor and `enable_sager`) |

---

## 📊 Available Entities

### Main Sensors

| Entity | Description |
|--------|-------------|
| `sensor.local_forecast` | Base forecast text with all attributes |
| `sensor.local_forecast_enhanced` | Enhanced forecast with fog/snow/frost/storm detection |
| `sensor.local_forecast_rain_probability` | Precipitation probability (0-100%) of the current hour from the weather entity's hourly forecast, so sensor and weather card agree; attributes `max_6h`, `max_24h`, `source` (`hourly_forecast`, or `barometric` = Zambretti/Negretti 6/12-hour value until the weather entity has made its forecast), `zambretti_probability`, `negretti_probability`. Dynamic icon (rain/snow) |
| `weather.local_weather_forecast_weather` | Weather entity (for weather cards); forecasts update live in cards |

### Supporting Sensors

| Entity | Description |
|--------|-------------|
| `sensor.local_forecast_pressure` | Current sea level pressure (hPa) |
| `sensor.local_forecast_temperature` | Current temperature (°C) |
| `sensor.local_forecast_pressurechange` | 3-hour pressure trend (hPa, scaled to 3 h when less history is available). A sensor that holds its value sends no new readings, so the last reading counts until the next one; recomputed every 5 minutes |
| `sensor.local_forecast_temperaturechange` | 1-hour temperature trend (°C/h): slope of the last hour, the last reading counting until the next one; recomputed every 5 minutes, needs 30 minutes of data |
| `sensor.local_forecast_zambretti_detail` | Zambretti forecast details |
| `sensor.local_forecast_neg_zam_detail` | Negretti-Zambra forecast details |
| `sensor.local_forecast_sager_detail` | Sager forecast text; attributes `letter`, `code`, `wind_forecast`, `status`, `sky_source` (only while `enable_sager` is on). Shows the weather entity's Sager forecast, so both are always the same |

**Sager attributes** on `sensor.local_forecast_enhanced` and the weather entity:

| Attribute | Meaning |
|-----------|---------|
| `forecast_sager` | `[text, code, letter]`, or `null` when Sager has no forecast |
| `sager_status` | `ok`, `warming_up` (less than 5 h of readings), `no_wind_direction`, `no_sky`, `no_forecast` (no table entry), `disabled` |
| `sager_sky_source` | `rain_sensor`, `solar`, `condition`, `pressure` or `none` |
| `sager_wind_forecast` | Expected wind, e.g. `SW-W 6 Bft` (Beaufort only where Sager or the current wind gives it) |
| `models_used` | Models that make the barometric forecast of the selected model, e.g. `["zambretti", "negretti", "sager"]` |

**All text forecasts on the weather entity** (one place for a dashboard card):

| Attribute | Meaning |
|-----------|---------|
| `forecast_model` | Selected forecast model |
| `forecast_text` | Text forecast of the selected model (Enhanced: the ensemble text without the humidity/fog/frost notes; Sager: the Enhanced text while Sager has no forecast) |
| `forecast_enhanced` | Enhanced forecast text with its notes |
| `forecast_zambretti`, `forecast_negretti_zambra` | `"text, code, letter"` of the two barometric models |
| `forecast_sager` | Sager forecast (see above) |
| `pressure_trend` | `"text, index"` of the 3-hour pressure tendency |

> **Note:** Only one Local Weather Forecast instance can be configured.
> Entities can be renamed in the UI; the integration follows the new entity IDs.
>
> **Feels-like temperature** (`apparent_temperature`, `feels_like`) uses the
> Australian BoM / Steadman apparent temperature (same definition as e.g.
> Open-Meteo); in cold, humid or windy weather it is several degrees below the
> air temperature.

---

## 🎨 Dashboard Examples

### Basic Weather Card

```yaml
type: weather-forecast
entity: weather.local_weather_forecast_weather
forecast_type: daily
```

### Enhanced Entities Card

```yaml
type: entities
title: Local Weather
entities:
  - entity: weather.local_weather_forecast_weather
  - entity: sensor.local_forecast_enhanced
  - entity: sensor.local_forecast_rain_probability
    name: Precipitation
  - entity: sensor.local_forecast_pressure
  - entity: sensor.local_forecast_pressurechange
    name: Pressure Trend
```

More examples in **[WEATHER_CARDS.md](WEATHER_CARDS.md)**

---

## 🔧 Troubleshooting

### Sensor Shows "Unknown" or "Unavailable"

**Check:**
1. Source sensors are working (pressure, temperature, etc.)
2. Wait 10 minutes after installation (needs historical data)
3. Check Home Assistant logs for errors

### Forecast Seems Inaccurate

**Try:**
1. Give the self-calibration a few days (see `forecast_verification_samples` on the weather entity)
2. Check that HA's location (latitude/longitude) is correct — the daily temperature curve is calculated from it
3. Change forecast model (Enhanced → Zambretti or vice versa)
4. Add more optional sensors (humidity, wind, solar)
5. Verify pressure sensor calibration
6. Check elevation setting is correct

### Rain/Snow Not Detected

**Solutions:**
- Add rain sensor for definitive detection
- Add humidity sensor for better snow/fog detection
- Verify temperature sensor is working
- Check that precipitation probability sensor has valid data

### Weather Entity Shows Wrong Condition

**Remember the order** (first match wins): exceptional → rain sensor → fog → sky (solar, else pressure + humidity) → wind.

**Check Logs:**
Enable debug logging to see decision process:
```yaml
logger:
  default: info
  logs:
    custom_components.local_weather_forecast: debug
```

**Look for these log messages:**

- `⚠️ EXCEPTIONAL WEATHER: Hurricane-force low pressure` / `Storm-rate pressure change` - step 1
- `Weather: ⚠️ HAIL-FAVORABLE conditions detected!` - hail conditions present
- `Weather: Rain detected - temp=…` / `Weather: Heavy rain (POURING) detected` - step 2
- `PrecipType: T=…, RH=…, Tw=… → snow/mixed/rain` - precipitation type decision
- `Weather: FOG (…)` / `Weather: MIST (not fog)` - step 3
- `Weather: SOLAR → sunny|partlycloudy|cloudy (cloud cover N % = X oktas)` - step 4 with solar sensor
- `Weather: PRESSURE → …` - step 4 pressure guess
- `Weather: PHASE 3 - Humidity fine-tuning: A → B (RH=…)` - step 4 humidity refinement
- `Weather: PHASE 4 - Wind override → windy|windy-variant` - step 5
- `Weather: PHASE 4 - Strong wind detected … NOT overriding` - wind high but precipitation/fog

---

## 📚 Additional Documentation

- **[CHANGELOG.md](CHANGELOG.md)** - Version history
- **[WEATHER_CARDS.md](WEATHER_CARDS.md)** - Lovelace examples
- **[CONTRIBUTING.md](CONTRIBUTING.md)** - Development guide
- **[ADDING_LANGUAGE.md](ADDING_LANGUAGE.md)** - How to add a translation

---

## 🤝 Support & Contributing

- 🐛 **Report Issues:** [GitHub Issues](https://github.com/wajo666/homeassistant-local-weather-forecast/issues)
- 💬 **Discussions:** [GitHub Discussions](https://github.com/wajo666/homeassistant-local-weather-forecast/discussions)
- 🔧 **Contributing:** Pull requests welcome! See [CONTRIBUTING.md](CONTRIBUTING.md)

---

## 📜 License

MIT License - See [LICENSE](LICENSE) file

Exception: `custom_components/local_weather_forecast/sager_table.py` (Sager
Weathercaster table from openHAB) is under the Eclipse Public License 2.0 —
see [LICENSES/EPL-2.0.txt](LICENSES/EPL-2.0.txt).

---

## 🙏 Credits

- Original inspiration: [@HAuser1234](https://github.com/HAuser1234)
- Zambretti forecaster: Negretti & Zambra (1915); slide-rule algorithm after beteljuice
- Sager Weathercaster: Raymond M. Sager (1942); table from the openHAB project (EPL-2.0)
- Modern implementation: [@wajo666](https://github.com/wajo666)

---

**⭐ If you find this useful, please star the repository!**
