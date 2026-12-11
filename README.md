# Home Assistant Local Weather Forecast

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)
[![GitHub release](https://img.shields.io/github/release/wajo666/homeassistant-local-weather-forecast.svg)](https://github.com/wajo666/homeassistant-local-weather-forecast/releases)

## 🌤️ Offline Weather Forecasting Without External APIs

Get accurate 3-day weather forecasts using only your local sensors. No cloud services, no API keys, no external dependencies.

**Developer:** [@wajo666](https://github.com/wajo666) | Inspired by [@HAuser1234](https://github.com/HAuser1234)'s original work

---

## ✨ Key Features

- 🎯 **Accurate Forecasts** - Works with basic sensors (pressure + temperature + humidity)
- 🔌 **100% Offline** - No internet connection required
- 📅 **3-Day Forecast** - Hourly (24h) + Daily (3 days)
- 🌍 **Multi-language** - Auto-detects Home Assistant UI language (EN, DE, SK, IT, EL)
- 🔄 **Auto Unit Conversion** - Use any units (°F, inHg, mph, km/h, etc.)
- 🌡️ **Realistic Temperature Curve** - Sunrise, sunset and solar noon calculated for your location (any country, both hemispheres)
- 🧠 **Self-Calibrating** - Learns the forecast error of your own station and corrects future forecasts (no external data)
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
- ☀️ **Solar Radiation Sensor** (W/m² or lux) - Real-time cloud detection (if the sensor publishes a measured `cloud_coverage` attribute, e.g. RB-SRAIN01 Converter 0.1.2+, that value is used)
- 🌧️ **Rain Sensor** - Definitive precipitation detection
- 💨 **Wind Speed + Direction** - Better forecast adjustments
- 💨 **Wind Gust** - Atmospheric stability detection

### Supported Units (Auto-Converted)

| Sensor | Supported Units | Examples |
|--------|-----------------|----------|
| **Pressure** | hPa, mbar, inHg, mmHg, kPa, psi | 1013 hPa, 29.92 inHg |
| **Temperature** | °C, °F, K | 20°C, 68°F |
| **Wind Speed** | m/s, km/h, mph, knots | 10 m/s, 36 km/h |
| **Rain Rate** | mm/h, in/h, mm, in | 2.5 mm/h, 0.1 in/h, 0.303 mm |
| **Solar Radiation** | W/m², lux | 850 W/m², 50000 lux |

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

Netatmo exposes three rain sensors, none of which are native mm/h. The best approach combines the instant sensor (gate: is it raining *right now?*) with the rolling hourly sensor (rate: how much per hour?):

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
          {% set instant = states('sensor.indoor_smart_rain_gauge_zrazky') | float(0) %}
          {% set hourly  = states('sensor.indoor_smart_rain_gauge_zrazky_za_poslednu_hodinu') | float(0) %}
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

The integration uses a **6-phase intelligent decision system** to determine current weather conditions:

#### 📊 Phase Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                     DECISION FLOW CHART                         │
└─────────────────────────────────────────────────────────────────┘

    PHASE 1: HARD OVERRIDES (Definitive - Returns Immediately)
    ┌──────────────────────────────────────────────────────────┐
    │ 0. Exceptional Weather (Hurricane, Bomb Cyclone, Hail)  │
    │ 1. Rain Sensor (Active precipitation detected)          │
    │ 2. Fog Detection (Temperature + Humidity + Dewpoint)    │
    └──────────────────────────────────────────────────────────┘
                              ↓ (if none detected)
                              
    PHASE 2: SOLAR RADIATION (Highest Accuracy - If Available)
    ┌──────────────────────────────────────────────────────────┐
    │ 3. Solar Cloudiness (Real-time cloud measurement)       │
    └──────────────────────────────────────────────────────────┘
                              ↓ (calculate baseline)
                              
    PHASE 3: PRESSURE BASELINE (Always Calculated)
    ┌──────────────────────────────────────────────────────────┐
    │ 5. Pressure-Based State (Current atmospheric pressure)  │
    └──────────────────────────────────────────────────────────┘
                              ↓ (if no solar)
                              
    PHASE 4: HUMIDITY FINE-TUNING (When Solar Not Available)
    ┌──────────────────────────────────────────────────────────┐
    │ Adjust cloudiness based on relative humidity            │
    └──────────────────────────────────────────────────────────┘
                              ↓ (validate)
                              
    PHASE 5: SOLAR VALIDATION (Final Check If Solar Available)
    ┌──────────────────────────────────────────────────────────┐
    │ Compare solar vs pressure+humidity (solar wins)          │
    └──────────────────────────────────────────────────────────┘
                              ↓ (final check)
                              
    PHASE 6: WIND OVERRIDE (High Wind Speed Only)
    ┌──────────────────────────────────────────────────────────┐
    │ Convert to "windy" if wind ≥10.8 m/s (Force 6+)         │
    └──────────────────────────────────────────────────────────┘
                              ↓
                         ✅ FINAL CONDITION
```

---

#### 🔴 PHASE 1: Hard Overrides (Definitive Detection)

**Priority 0: Exceptional Weather** ⚠️
- Pressure < 950 hPa → `exceptional` (Hurricane)
- Pressure > 1050 hPa → `exceptional` (Extreme high)  
- Rapid change > 24 hPa/3h → `exceptional` (Bomb cyclone)

**Priority 1: Rain Sensor** 🌧️
- Active precipitation detected → Immediate classification
- Precipitation type from the wet-bulb temperature Tw (temperature + humidity; without humidity Tw = T):
  - Tw ≤ 0.5°C → `snowy` (dry air keeps flakes frozen even at a few °C above zero)
  - Tw 0.5–1.5°C → `snowy-rainy`
  - Tw ≥ 1.5°C → liquid precipitation (e.g. 2.8°C at RH 96% is rain, Tw ≈ 2.4°C)
- The same rule sets snow/sleet in the pressure fallback, the hourly and daily forecasts and the rain probability icon
- Liquid precipitation:
  - P < 980 hPa + hail conditions → `hail`
  - P < 980 hPa → `lightning-rainy`
  - P 980–1015 hPa + hail conditions → `hail`
  - Convective HIGH risk (T≥22°C, Td≥14°C, RH≥65%, P 1005–1022 hPa) → `lightning-rainy`
  - Rate >7.5 mm/h → `pouring` *(only with `precipitation_intensity` sensor)*
  - Otherwise → `rainy`
- Hail conditions: 18–35°C + RH>65% + gust_ratio>2.0 + gust≥15 m/s + P<1015 hPa

> ⚠️ **Pouring detection requires `device_class: precipitation_intensity` (mm/h or in/h).**
> Accumulation sensors (`device_class: precipitation`, mm/in) detect rainy only.
> See [Rain Sensor Setup Guide](#-rain-sensor--setup-guide) below.

**Priority 2: Fog Detection** 🌫️
- Critical (always): Spread <0.5°C + RH>95%
- Likely: Spread <1.0°C + RH>93% + Wind<3m/s
- Likely: Spread 1.5-2.5°C + RH>85% + Wind<2m/s
- Possible: Spread 1.0-1.5°C + RH>90% + Night + Calm

> **Note:** If any condition in Phase 1 is met, evaluation ends immediately.

---

#### ☀️ PHASE 2: Solar Radiation (Real-Time Measurement)

**Priority 3: Solar Cloudiness Detection**
- Active during: Daytime + Sun elevation >0° + Radiation >10 W/m²
- Uses WMO Standards (oktas = eighths of sky):
  - Transparency ≥75% (0-2 oktas) → `sunny`
  - Transparency 50-75% (3-4 oktas) → `partlycloudy`
  - Transparency 12.5-50% (5-7 oktas) → `cloudy`
  - Transparency <12.5% (8 oktas) → `cloudy` (overcast)
- Result stored for validation in Phase 5

---

#### 🌪️ PHASE 3: Pressure Baseline (Always Calculated)

**Priority 5: Pressure-Based Current State**
- Direct atmospheric pressure mapping (WMO Standards):
  - <980 hPa → `lightning-rainy` (Deep cyclone)
  - 980-1000 hPa → `rainy/snowy` (Low pressure)
  - 1000-1010 hPa:
    - Falling >2 hPa/3h → `rainy` (Deteriorating)
    - Otherwise → `cloudy` (Stable)
  - 1010-1020 hPa → `partlycloudy` (Normal)
  - ≥1020 hPa → `sunny/clear-night` (High pressure)

---

#### 💧 PHASE 4: Humidity Fine-Tuning (No Solar Only)

**Humidity Adjustment**
- Applied when: Solar sensor not available or nighttime
- Increases cloudiness based on humidity:
  - RH >90% + `partlycloudy` → `cloudy`
  - RH >85% + `sunny/clear` → `partlycloudy`
- **Note:** Only upgrades cloudiness, never downgrades
- **Skipped** if solar available (solar data more accurate)

---

#### ✅ PHASE 5: Solar Validation (Final Override)

**Solar vs Pressure Comparison**
- Compares solar measurement with pressure+humidity result
- If difference ≥1 cloudiness level → Use SOLAR data
- Solar measurement overrides pressure-based prediction
- Example: Pressure suggests `cloudy` but solar shows `sunny` → Use `sunny`

> **Important:** Rain sensor determines precipitation, not pressure!

---

#### 💨 PHASE 6: Wind Override (High Wind Only)

**Wind Speed Check**
- Activates when: Wind ≥10.8 m/s (Beaufort Force 6+)
- Overrides only basic cloudiness:
  - `sunny/clear/partlycloudy` → `windy`
  - `cloudy` → `windy-variant`
- **Cannot override:** Rain, snow, fog (they have priority)

---

#### 🌙 Universal Post-Processing

Applied to all final conditions:
- **Night Mode:** Auto-converts `sunny` → `clear-night` after sunset

### Real-World Examples

**Example 1: Morning - Clear sky, pressure 1025 hPa, solar active**
```
PHASE 1: Hard Overrides
✅ Pressure 1025 hPa (normal) → No exceptional weather
✅ No rain detected → Skip Priority 1
✅ Humidity 60%, spread 5°C → No fog, skip Priority 2

PHASE 2: Solar Radiation
✅ Solar active: 900 W/m² (max 1100) → High transparency
✅ Solar (Priority 3): "sunny" (WMO: 0-2 oktas)

PHASE 3: Pressure Baseline
✅ Pressure 1025 hPa → "sunny" (high pressure)

PHASE 4: Humidity Fine-tuning
✅ Solar available → SKIP humidity (solar more accurate)

PHASE 5: Solar Validation
✅ Solar "sunny" vs Pressure "sunny" → Agreement

PHASE 6: Wind Check
✅ Wind 3.5 m/s (< 10.8) → No wind override

Result: SUNNY ☀️ (from solar radiation)
```

**Example 2: Afternoon - Light precipitation, temp 1.5°C, RH 97%**
```
PHASE 1: Hard Overrides
✅ Rain sensor: 2.5 mm/h detected
✅ Temp 1.5°C, RH 97% → wet-bulb 1.1°C (0.5–1.5°C) → Mixed precipitation

Result: SNOWY-RAINY 🌨️ (Priority 1, ends evaluation)
(All other phases skipped - rain sensor is definitive!)
```

**Example 3: Night - Foggy, pressure 1010 hPa**
```
PHASE 1: Hard Overrides
✅ No rain → Skip Priority 1
✅ Dewpoint spread 0.8°C, RH 96%, wind 1.5 m/s
✅ Spread <1.0°C + RH >93% + wind <3m/s → "fog"

Result: FOG 🌫️ (Priority 2, ends evaluation)
(All other phases skipped - fog detection is definitive!)
```

**Example 4: Day - Cloudy with high humidity, no solar sensor**
```
PHASE 1: Hard Overrides
✅ No exceptional weather, no rain, no fog

PHASE 2: Solar Radiation
✅ No solar sensor configured → Skip Priority 3

PHASE 3: Pressure Baseline
✅ Pressure 1012 hPa → "partlycloudy" (normal)

PHASE 4: Humidity Fine-tuning
✅ No solar → Use humidity fine-tuning
✅ RH 92% (high) + "partlycloudy" → Upgrade to "cloudy"

PHASE 5: Solar Validation
✅ No solar → Skip validation

PHASE 6: Wind Check
✅ Wind 2.1 m/s (< 10.8) → No wind override

Result: CLOUDY ☁️ (from pressure + humidity adjustment)
```

**Example 5: Evening - After sunset, pressure 1028 hPa**
```
PHASE 1: Hard Overrides
✅ No exceptional weather, no rain, no fog

PHASE 2: Solar Radiation
✅ Solar = 0 W/m² (night) → Skip Priority 3

PHASE 3: Pressure Baseline
✅ Pressure 1028 hPa + night → "clear-night" (high)

PHASE 4: Humidity Fine-tuning
✅ No solar (night) → Use humidity fine-tuning
✅ RH 55% (low) → No humidity adjustment needed

PHASE 5: Solar Validation
✅ No solar → Skip validation

PHASE 6: Wind Check
✅ Wind 4.2 m/s (< 10.8) → No wind override

Result: CLEAR-NIGHT 🌙 (from pressure, no adjustments)
```

**Example 6: Windy day - Pressure 1015 hPa, wind 12.5 m/s**
```
PHASE 1: Hard Overrides
✅ No exceptional weather, no rain, no fog

PHASE 2: Solar Radiation
✅ Solar = 450 W/m² (max 700) → Moderate transparency
✅ Solar (Priority 3): "partlycloudy" (WMO: 3-4 oktas)

PHASE 3: Pressure Baseline
✅ Pressure 1015 hPa → "partlycloudy" (normal)

PHASE 4: Humidity Fine-tuning
✅ Solar available → SKIP humidity

PHASE 5: Solar Validation
✅ Solar "partlycloudy" vs Pressure "partlycloudy" → Agreement

PHASE 6: Wind Check
✅ Wind 12.5 m/s (≥ 10.8) + condition "partlycloudy"
✅ Wind override: "partlycloudy" → "windy"

Result: WINDY 💨 (wind override of cloudiness condition)
```

---

## 🌡️ Temperature Forecast

The hourly and daily temperature forecast is calculated from formulas and your
own sensors only — the same way for all three forecast models (Zambretti,
Negretti & Zambra, Enhanced):

| Component | How it works |
|-----------|--------------|
| **Daily curve** | Solar geometry for your latitude/longitude and date (declination, equation of time). Minimum at sunrise, maximum 1–2.5 h after solar noon, fast cooling after sunset that slows towards morning (Parton & Logan model). |
| **Day/night range** | Typical range from the noon sun height (≈4 °C mid-latitude winter, ≈7 °C summer), scaled by sky cover, humidity and wind: clear calm nights cool much more than cloudy windy ones. |
| **Sky cover** | Measured by the solar radiation sensor for the next hours, then taken from the forecast model. |
| **Nowcast** | The part of the measured 1-hour trend that the daily curve does not explain (front, clouds arriving or clearing) steers the first 2–3 hours. |
| **Dew point limit** | At night the temperature is not forecast much below the dew point (dew/frost/fog release heat). |
| **Fine-weather tendency** | High pressure warms in summer but cools in winter (low sun cannot balance the night-time heat loss). |
| **Days 2–3** | Gradually pulled towards the mean daily max/min of your station's last 14 days (Home Assistant long-term statistics), because pressure-based forecasts lose skill beyond ~24 h. |

### 🧠 Forecast Verification (Self-Calibration)

Every hour the integration stores its hourly temperature forecast and later
compares it with the measured temperature. The mean error is learned per lead
time (1–3 h, 4–6 h, 7–12 h, 13–24 h) and hour of day, and subtracted from new
forecasts once enough samples exist (≈10 per bucket, i.e. after a few days).
This adapts the forecast to your microclimate and sensor placement. Statistics
are kept per forecast model and survive restarts.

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
   - Temperature, humidity (recommended)
   - Optional: wind, rain, solar radiation
3. **Configure Location:**
   - Elevation (auto-detected from HA)
   - Hemisphere (auto-detected)
4. **Choose Forecast Model:**
   - **Enhanced Dynamic** (recommended) - Most accurate
   - Zambretti - Traditional algorithm
   - Negretti & Zambra - Classic method
5. Done! ✅

### Options (Can Change Anytime)

Go to **Settings** → **Integrations** → **Local Weather Forecast** → **Configure**

- Change forecast model
- Add/remove optional sensors
- Adjust pressure sensor type
- Update elevation

---

## 📊 Available Entities

### Main Sensors

| Entity | Description |
|--------|-------------|
| `sensor.local_forecast` | Base forecast text with all attributes |
| `sensor.local_forecast_enhanced` | Enhanced forecast with fog/snow/frost/storm detection |
| `sensor.local_forecast_rain_probability` | Precipitation probability (0-100%) with dynamic icon (rain/snow) |
| `weather.local_weather_forecast_weather` | Weather entity (for weather cards); forecasts update live in cards |

### Supporting Sensors

| Entity | Description |
|--------|-------------|
| `sensor.local_forecast_pressure` | Current sea level pressure (hPa) |
| `sensor.local_forecast_temperature` | Current temperature (°C) |
| `sensor.local_forecast_pressurechange` | 3-hour pressure trend (hPa, scaled to 3 h when less history is available) |
| `sensor.local_forecast_temperaturechange` | 1-hour temperature trend (°C) |
| `sensor.local_forecast_zambretti_detail` | Zambretti forecast details |
| `sensor.local_forecast_neg_zam_detail` | Negretti-Zambra forecast details |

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

**Remember 6-Phase System:**
- **Phase 1:** Exceptional weather (Priority 0), Rain sensor (Priority 1), Fog detection (Priority 2) override ALL
- **Phase 2:** Solar radiation cloudiness detection (Priority 3) - if daytime + sensor available
- **Phase 3:** Pressure-based baseline (Priority 5) - always calculated
- **Phase 4:** Humidity fine-tuning - only if solar NOT available
- **Phase 5:** Solar validation - compares solar vs pressure+humidity
- **Phase 6:** Wind override - for high winds (≥10.8 m/s)

**Check Logs:**
Enable debug logging to see decision process:
```yaml
logger:
  default: info
  logs:
    custom_components.local_weather_forecast: debug
```

**Look for these log messages:**

**PHASE 1 - Hard Overrides:**
- `⚠️ EXCEPTIONAL WEATHER: Hurricane-force` - Priority 0 (extreme low pressure)
- `⚠️ EXCEPTIONAL WEATHER: Extreme high pressure` - Priority 0 (extreme high)
- `⚠️ EXCEPTIONAL WEATHER: Bomb cyclone` - Priority 0 (rapid change)
- `🧊 HAIL RISK: Severe thunderstorm` - Priority 0 (hail conditions)
- `Weather: SNOW precipitation detected` - Priority 1 (rain sensor + wet-bulb ≤ 0.5°C)
- `Weather: MIXED precipitation detected` - Priority 1 (rain sensor + wet-bulb 0.5–1.5°C)
- `PrecipType: T=…, RH=…, Tw=… → snow/mixed/rain` - precipitation type decision
- `Weather: FOG (CRITICAL)` - Priority 2 (critical fog)
- `Weather: FOG (LIKELY)` - Priority 2 (likely fog)

**PHASE 2 - Solar Radiation:**
- `Weather: Solar HIGH CONFIDENCE → clear skies` - Priority 3 (≥75% transparency)
- `Weather: Solar MEDIUM CONFIDENCE → scattered clouds` - Priority 3 (50-75%)
- `Weather: Solar LOW CONFIDENCE → mostly cloudy` - Priority 3 (12.5-50%)
- `Weather: Solar OVERCAST` - Priority 3 (<12.5%)
- `Weather: Solar radiation too low` - Skipped (twilight/night)

**PHASE 3 - Pressure Baseline:**
- `Weather: PRIORITY 5 - Current state from pressure: sunny` - Pressure ≥1020 hPa
- `Weather: PRIORITY 5 - Current state from pressure: rainy` - Pressure <1000 hPa
- `Weather: PRIORITY 5 - Current state from pressure: cloudy` - Pressure 1000-1010 hPa
- `Weather: PRIORITY 5 - Current state from pressure: partlycloudy` - Pressure 1010-1020 hPa

**PHASE 4 - Humidity Fine-tuning:**
- `Weather: PHASE 3 - SKIPPING humidity` - Solar active (solar more accurate)
- `Weather: PHASE 3 - Humidity adjustment:` - Applied (night/no solar)
- `Weather: PHASE 3 - No humidity adjustment needed` - RH too low for adjustment

**PHASE 5 - Solar Validation:**
- `Weather: PHASE 4 - Solar FINAL OVERRIDE!` - Solar overrode pressure+humidity
- `Weather: PHASE 4 - Solar validation: ... agreement` - Solar and pressure agree
- `Weather: No solar radiation available` - Skipped (no sensor/night)

**PHASE 6 - Wind Override:**
- `Weather: PHASE 5 - Wind override → windy` - Wind ≥10.8 m/s + clear/partly cloudy
- `Weather: PHASE 5 - Wind override → windy-variant` - Wind ≥10.8 m/s + cloudy
- `Weather: PHASE 5 - Strong wind detected ... NOT overriding` - Wind high but precipitation/fog

---

## 📚 Additional Documentation

- **[CHANGELOG.md](CHANGELOG.md)** - Version history
- **[WEATHER_CARDS.md](WEATHER_CARDS.md)** - Lovelace examples
- **[CONTRIBUTING.md](CONTRIBUTING.md)** - Development guide

---

## 🤝 Support & Contributing

- 🐛 **Report Issues:** [GitHub Issues](https://github.com/wajo666/homeassistant-local-weather-forecast/issues)
- 💬 **Discussions:** [GitHub Discussions](https://github.com/wajo666/homeassistant-local-weather-forecast/discussions)
- 🔧 **Contributing:** Pull requests welcome! See [CONTRIBUTING.md](CONTRIBUTING.md)

---

## 📜 License

MIT License - See [LICENSE](LICENSE) file

---

## 🙏 Credits

- Original inspiration: [@HAuser1234](https://github.com/HAuser1234)
- Zambretti algorithm: Negretti & Zambra (1920s)
- Modern implementation: [@wajo666](https://github.com/wajo666)

---

**⭐ If you find this useful, please star the repository!**
