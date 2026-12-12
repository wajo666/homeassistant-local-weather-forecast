"""Diurnal persistence: yesterday's curve at the station plus today's anomaly."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

from custom_components.local_weather_forecast.station_log import HourRecord

NOW = datetime(2026, 7, 2, 10, 20, tzinfo=timezone.utc)
HOUR0 = NOW.replace(minute=0)


def _log(temps: dict[int, float]):
    """temps: hours relative to HOUR0 -> temperature."""
    recs = {
        (HOUR0 + timedelta(hours=h)).isoformat(): HourRecord(t=(HOUR0 + timedelta(hours=h)).isoformat(), p=1015.0, temp=t)
        for h, t in temps.items()
    }
    return recs.get


def test_yesterday_curve_plus_fading_anomaly():
    from custom_components.local_weather_forecast.diurnal_persistence import PERSISTENCE_DECAY, diurnal_persistence

    # yesterday 10:00 was 20 °C, 13:00 26 °C; now it is 22 °C (2 °C warmer)
    out = diurnal_persistence(_log({-24: 20.0, -21: 26.0}), 22.0, NOW, 3)
    assert abs(out[3] - (26.0 + 2.0 * PERSISTENCE_DECAY ** 3)) < 1e-6
    assert 1 not in out and 2 not in out   # no reference hour logged


def test_beyond_a_day_the_last_measured_day_is_used():
    from custom_components.local_weather_forecast.diurnal_persistence import diurnal_persistence

    out = diurnal_persistence(_log({-24: 20.0, -48 + 30: 18.0}), 20.0, NOW, 30)
    assert abs(out[30] - 18.0) < 1e-6      # 30 h ahead: same hour, the day before yesterday... +24 h


def test_no_reference_now_gives_nothing():
    from custom_components.local_weather_forecast.diurnal_persistence import diurnal_persistence

    assert diurnal_persistence(_log({-21: 26.0}), 22.0, NOW, 3) == {}
    assert diurnal_persistence(_log({-24: 20.0, -21: 26.0}), None, NOW, 3) == {}


def _forecasts(temps):
    return [{"datetime": (HOUR0 + timedelta(hours=i + 1)).isoformat(), "temperature": t, "dew_point": 5.0}
            for i, t in enumerate(temps)]


def test_generator_blends_by_the_proven_weight_and_keeps_pairs():
    from custom_components.local_weather_forecast import forecast_calculator
    from custom_components.local_weather_forecast.forecast_calculator import HourlyForecastGenerator

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    freeze_time = lambda _t: patch.object(forecast_calculator, "datetime", _Now)

    gen = HourlyForecastGenerator.__new__(HourlyForecastGenerator)
    gen.persistence = {1: 20.0, 2: 24.0}
    gen.persistence_weight = 0.5
    fc = _forecasts([10.0, 12.0, 14.0])
    with freeze_time(NOW):
        gen._apply_persistence(fc)
    assert [f["temperature"] for f in fc] == [15.0, 18.0, 14.0]
    assert fc[0]["raw_temperature"] == 10.0
    assert [(p[1], p[2], p[3]) for p in gen.persistence_pairs] == [(1, 10.0, 20.0), (2, 12.0, 24.0)]

    gen.persistence_weight = 0.0               # not proven yet: pairs only
    fc = _forecasts([10.0, 12.0])
    with freeze_time(NOW):
        gen._apply_persistence(fc)
    assert [f["temperature"] for f in fc] == [10.0, 12.0] and len(gen.persistence_pairs) == 2


def _verifier():
    from custom_components.local_weather_forecast.verification import ForecastVerifier

    with patch("custom_components.local_weather_forecast.verification.Store") as store:
        store.return_value.async_delay_save = Mock()
        return ForecastVerifier(MagicMock(), "e")


def test_weight_only_after_the_reference_proved_better():
    from custom_components.local_weather_forecast.verification import ANALOG_MIN_SAMPLES

    ver = _verifier()
    assert ver.persistence_weight("enhanced") == 0.0
    for i in range(ANALOG_MIN_SAMPLES + 5):
        t0 = HOUR0 + timedelta(hours=i)
        target = (t0 + timedelta(hours=1)).isoformat()
        ver.record_persistence([(target, 1, 10.0, 13.0)], now=t0, model="enhanced")
        ver.verify_persistence(14.0, t0 + timedelta(hours=1), model="enhanced")
    w = ver.persistence_weight("enhanced")
    # model error 4, reference error 1: weight 4 / (4 + 1), capped
    assert abs(w - min(0.8, 4.0 / 5.0)) < 1e-6
    assert ver.persistence_summary("enhanced")["samples"] >= ANALOG_MIN_SAMPLES


def test_worse_reference_is_never_used():
    from custom_components.local_weather_forecast.verification import ANALOG_MIN_SAMPLES

    ver = _verifier()
    for i in range(ANALOG_MIN_SAMPLES + 5):
        t0 = HOUR0 + timedelta(hours=i)
        ver.record_persistence([((t0 + timedelta(hours=1)).isoformat(), 1, 13.0, 10.0)], now=t0, model="enhanced")
        ver.verify_persistence(14.0, t0 + timedelta(hours=1), model="enhanced")
    assert ver.persistence_weight("enhanced") == 0.0
