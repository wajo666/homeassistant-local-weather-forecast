"""Solar geometry and diurnal temperature curve (pure formulas, any location).

Everything here is computed from latitude, longitude and date only, so it
works the same in every country and in both hemispheres:

- solar declination, equation of time, solar noon, day length
- local apparent solar time and solar elevation
- diurnal temperature position following Parton & Logan (1981):
  sine curve from the minimum (1 h after sunrise) to the afternoon maximum,
  then an exponential decay through the night back to the minimum
- typical diurnal temperature range from the noon sun elevation

Reference: Parton, W.J. & Logan, J.A. (1981). A model for diurnal variation
in soil and air temperature. Agricultural Meteorology 23, 205-216.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math

# Used only when no station location is known at all (no HA config): a
# neutral mid-latitude point on the prime meridian, not any real station
FALLBACK_LATITUDE = 45.0
FALLBACK_LONGITUDE = 0.0

# Hours from sunrise to the temperature minimum (the morning rise starts
# slowly while the low sun warms the ground first)
MIN_TEMP_LAG_H = 1.0

# Parton-Logan night decay coefficient for screen-level air temperature
NIGHT_DECAY_B = 2.2


def day_of_year(when: datetime) -> int:
    """Return the day of year (1-366)."""
    return when.timetuple().tm_yday


def day_of_year_for_month(month: int) -> int:
    """Representative day of year (15th) for a month 1-12."""
    month = max(1, min(12, int(month)))
    return datetime(2001, month, 15).timetuple().tm_yday


def solar_declination_deg(doy: int) -> float:
    """Solar declination in degrees (Cooper 1969)."""
    return 23.44 * math.sin(math.radians(360.0 * (284 + doy) / 365.0))


def equation_of_time_min(doy: int) -> float:
    """Equation of time in minutes (apparent minus mean solar time)."""
    b = math.radians(360.0 * (doy - 81) / 364.0)
    return 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)


def solar_noon_utc(longitude: float, doy: int) -> float:
    """UTC hour (fractional) of solar noon.

    Positive longitude = east of Greenwich, where the sun culminates EARLIER
    than 12:00 UTC (e.g. 21.25° E → about 10:35 UTC).
    """
    return 12.0 - longitude / 15.0 - equation_of_time_min(doy) / 60.0


def solar_hour(utc_hour: float, longitude: float, doy: int) -> float:
    """Local apparent solar time (0-24) for a UTC hour."""
    return (utc_hour + longitude / 15.0 + equation_of_time_min(doy) / 60.0) % 24.0


def day_length_hours(latitude: float, doy: int) -> float:
    """Length of the day (sun above horizon) in hours; 0 polar night, 24 polar day."""
    phi = math.radians(max(-89.9, min(89.9, latitude)))
    delta = math.radians(solar_declination_deg(doy))
    x = -math.tan(phi) * math.tan(delta)
    if x <= -1.0:
        return 24.0
    if x >= 1.0:
        return 0.0
    return 2.0 * math.degrees(math.acos(x)) / 15.0


def solar_elevation_deg(latitude: float, doy: int, solar_time: float) -> float:
    """Solar elevation angle in degrees at a local apparent solar time."""
    phi = math.radians(latitude)
    delta = math.radians(solar_declination_deg(doy))
    hour_angle = math.radians(15.0 * (solar_time - 12.0))
    sin_elev = (math.sin(phi) * math.sin(delta)
                + math.cos(phi) * math.cos(delta) * math.cos(hour_angle))
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_elev))))


# Sun centre this far below the horizon at sunrise/sunset (refraction and
# solar radius), the same definition Home Assistant's sun.sun uses
SUNRISE_ELEVATION_DEG = -0.833


def sun_elevation_at(when: datetime, latitude: float, longitude: float) -> float:
    """Solar elevation (degrees) at an instant; naive times are taken as UTC."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    utc = when.astimezone(timezone.utc)
    doy = day_of_year(utc)
    utc_hour = utc.hour + utc.minute / 60.0 + utc.second / 3600.0
    return solar_elevation_deg(latitude, doy, solar_hour(utc_hour, longitude, doy))


def is_sun_up(when: datetime, latitude: float, longitude: float) -> bool:
    """True when the sun is above the horizon at that instant (any place, polar too)."""
    return sun_elevation_at(when, latitude, longitude) > SUNRISE_ELEVATION_DEG


def noon_elevation_deg(latitude: float, doy: int) -> float:
    """Maximum (noon) solar elevation in degrees."""
    return 90.0 - abs(latitude - solar_declination_deg(doy))


def peak_lag_hours(day_length: float) -> float:
    """Hours between solar noon and the daily temperature maximum.

    Short winter days peak about 1-1.5 h after solar noon, long summer days
    about 2-2.5 h after (station data: Nov maxima mostly 12-13 h local time
    with solar noon at 11:25).
    """
    return max(1.0, min(2.5, 0.5 + 0.1 * day_length))


def sun_factor(latitude: float, doy: int, solar_time: float) -> float:
    """Relative sun strength 0-1 (0 = below horizon, 1 = today's noon)."""
    elev = solar_elevation_deg(latitude, doy, solar_time)
    if elev <= 0:
        return 0.0
    noon = noon_elevation_deg(latitude, doy)
    if noon <= 0:
        return 0.0
    return max(0.0, min(1.0, math.sin(math.radians(elev)) / math.sin(math.radians(noon))))


def diurnal_position(utc_hour: float, latitude: float, longitude: float, doy: int) -> float:
    """Position in the diurnal temperature cycle: 0 = daily minimum, 1 = maximum.

    Parton-Logan shape in local solar time:
    - Day (sunrise → sunset): sin(pi * m / (D + 2a)), m = hours since sunrise,
      D = day length, a = lag of the maximum after solar noon
    - Night (sunset → sunrise): exponential decay from the sunset value to 0
      at sunrise, fast in the evening and slowing towards morning.
    """
    s = solar_hour(utc_hour, longitude, doy)
    d = day_length_hours(latitude, doy)
    a = peak_lag_hours(d)

    if d <= 0.5:
        # Polar night: practically no solar-driven cycle
        return 0.5
    if d >= 23.5:
        # Polar day: smooth cosine with the maximum after solar noon
        return 0.5 + 0.5 * math.cos(2 * math.pi * (s - (12.0 + a)) / 24.0)

    lag = max(0.0, min(MIN_TEMP_LAG_H, d / 3.0))
    t_min = 12.0 - d / 2.0 + lag  # time of the minimum (solar time)
    sunset = 12.0 + d / 2.0
    day = d - lag  # minimum -> sunset
    if t_min <= s <= sunset:
        m = s - t_min
        return max(0.0, math.sin(math.pi * m / (day + 2 * a)))

    night_length = 24.0 - day
    n = (s - sunset) % 24.0  # hours since sunset
    p_set = math.sin(math.pi * day / (day + 2 * a))
    b = NIGHT_DECAY_B
    decay = (math.exp(-b * n / night_length) - math.exp(-b)) / (1.0 - math.exp(-b))
    return max(0.0, p_set * decay)


def typical_diurnal_range(latitude: float, doy: int) -> float:
    """Typical (average sky) day-night temperature range in °C.

    Driven by the noon sun elevation: ~4 °C on a mid-latitude winter day,
    ~7 °C in mid-latitude summer and the tropics. Sky cover, humidity and
    wind scale this further (see get_diurnal_amplitude_factor).
    """
    elev = max(0.0, noon_elevation_deg(latitude, doy))
    return 2.5 + 5.0 * math.sin(math.radians(elev))
