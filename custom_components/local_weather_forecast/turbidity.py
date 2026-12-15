"""Monthly Linke turbidity for the station location.

The clear-sky model (Ineichen & Perez) needs the Linke turbidity TL: how
much haze, aerosol and water vapour dim the sunlight. A fixed TL 3 fits a
mid-latitude winter, but summer air or a humid, dusty or polluted climate
is hazier (TL 4-7), so a fixed value makes the clear sky too bright there
and a clear day reads partly cloudy.

Once, when the integration starts without stored values, the monthly
clear-sky climatology of the station's 1° grid cell is fetched from NASA
POWER (CERES SYN1deg clear-sky surface irradiance, 2001 to date): 12 daily
totals in kWh/m². For each month TL is fitted so that the clear-sky model,
integrated over the mid-month day at the station, gives the same daily
total. Only the centre of the 1° cell is sent, never the exact location.
The values are stored and used offline from then on; year-to-year changes
(±0.1-0.3 TL) are small against the seasonal swing (~2 TL), so a single
fetch is enough. Without network or on any error TL 3 is used and the
fetch is tried again at the next start.

NASA POWER data are free to use; source: NASA Langley Research Center
(LaRC) POWER Project, https://power.larc.nasa.gov
"""
from __future__ import annotations

from datetime import datetime
import logging
import math
from typing import Any

from homeassistant.helpers.storage import Store

from .calculations import calculate_theoretical_max_solar_radiation
from .const import DOMAIN
from .solar import day_of_year_for_month, solar_elevation_deg

_LOGGER = logging.getLogger(__name__)

DEFAULT_LINKE_TURBIDITY = 3.0
TL_MIN = 1.5
TL_MAX = 8.0

NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/climatology/point"
NASA_POWER_PARAMETER = "CLRSKY_SFC_SW_DWN"
FETCH_TIMEOUT_S = 30

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.turbidity"

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_STEP_H = 1 / 6  # 10-minute steps for the daily integral


def grid_cell(latitude: float, longitude: float) -> tuple[float, float]:
    """Centre of the 1° grid cell of the NASA POWER solar data."""
    lat = max(-89.999, min(89.999, float(latitude)))
    lon = ((float(longitude) + 180.0) % 360.0) - 180.0
    return math.floor(lat) + 0.5, math.floor(lon) + 0.5


def clear_sky_daily_kwh(
    linke_turbidity: float, latitude: float, elevation_m: float, doy: int
) -> float:
    """Clear-sky global irradiation of a day in kWh/m² (Ineichen & Perez)."""
    total = 0.0
    steps = int(round(24 / _STEP_H))
    for i in range(steps):
        solar_time = (i + 0.5) * _STEP_H
        elevation = solar_elevation_deg(latitude, doy, solar_time)
        if elevation > 0:
            total += calculate_theoretical_max_solar_radiation(
                solar_elevation_deg=elevation,
                elevation_m=elevation_m,
                linke_turbidity=linke_turbidity,
                day_of_year=doy,
            ) * _STEP_H
    return total / 1000.0


def fit_linke_turbidity(
    daily_kwh: float | None, latitude: float, elevation_m: float, doy: int
) -> float | None:
    """TL for which the clear-sky model gives the measured clear-sky daily total.

    None when there is no value or no sun (polar night). Kept within
    TL_MIN-TL_MAX: values outside come from data or model error.
    """
    try:
        target = float(daily_kwh)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(target) or target <= 0:
        return None
    if clear_sky_daily_kwh(TL_MIN, latitude, elevation_m, doy) < 0.05:
        return None
    low, high = TL_MIN, TL_MAX
    if target >= clear_sky_daily_kwh(low, latitude, elevation_m, doy):
        return low
    if target <= clear_sky_daily_kwh(high, latitude, elevation_m, doy):
        return high
    for _ in range(25):
        mid = (low + high) / 2
        if clear_sky_daily_kwh(mid, latitude, elevation_m, doy) > target:
            low = mid
        else:
            high = mid
    return round((low + high) / 2, 2)


def parse_power_response(data: Any) -> list[float | None] | None:
    """12 monthly clear-sky daily totals from a NASA POWER climatology reply."""
    try:
        values = data["properties"]["parameter"][NASA_POWER_PARAMETER]
        result: list[float | None] = []
        for month in _MONTHS:
            value = float(values[month])
            result.append(value if math.isfinite(value) and value >= 0 else None)
    except (KeyError, TypeError, ValueError):
        return None
    return result


def monthly_turbidity(
    daily_by_month: list[float | None], latitude: float, elevation_m: float
) -> list[float | None]:
    """Fitted TL for each month (None where no value)."""
    return [
        fit_linke_turbidity(daily, latitude, elevation_m, day_of_year_for_month(month))
        for month, daily in enumerate(daily_by_month, start=1)
    ]


def turbidity_for_day(monthly: list[float | None], doy: int) -> float:
    """TL for a day of year, linear between the mid-month values."""
    centres = [day_of_year_for_month(m) for m in range(1, 13)]
    values = [DEFAULT_LINKE_TURBIDITY if v is None else float(v) for v in monthly]
    for i in range(12):
        start = centres[i]
        end = centres[i + 1] if i < 11 else centres[0] + 365
        day = doy if doy >= centres[0] else doy + 365
        if start <= day <= end:
            frac = (day - start) / (end - start)
            return values[i] + frac * (values[(i + 1) % 12] - values[i])
    return values[0]


class TurbidityClimatology:
    """Monthly TL of the station's grid cell, fetched once and stored."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] | None = None
        self._cell: tuple[float, float] | None = None

    async def async_load(self) -> None:
        """Load stored values; anything malformed is ignored."""
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Stored turbidity could not be loaded: %s", err)
            stored = None
        self._data = stored if self._valid(stored) else None

    @staticmethod
    def _valid(data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        cell, values = data.get("cell"), data.get("tl")
        if not (isinstance(cell, list) and len(cell) == 2):
            return False
        if not (isinstance(values, list) and len(values) == 12):
            return False
        return all(v is None or isinstance(v, (int, float)) for v in values)

    def set_location(self, latitude: float, longitude: float) -> None:
        """Station location; stored values of another grid cell are not used."""
        self._cell = grid_cell(latitude, longitude)

    def needs_fetch(self, latitude: float, longitude: float) -> bool:
        """True without stored values or when they belong to another grid cell."""
        if self._data is None:
            return True
        return tuple(self._data["cell"]) != grid_cell(latitude, longitude)

    def value(self, when: datetime) -> float:
        """TL for the date (DEFAULT_LINKE_TURBIDITY without matching data)."""
        if self._data is None:
            return DEFAULT_LINKE_TURBIDITY
        if self._cell is not None and tuple(self._data["cell"]) != self._cell:
            return DEFAULT_LINKE_TURBIDITY
        return turbidity_for_day(self._data["tl"], when.timetuple().tm_yday)

    async def async_fetch(
        self, session: Any, latitude: float, longitude: float, elevation_m: float
    ) -> bool:
        """Fetch the climatology of the grid cell, fit and store TL; False on any error."""
        cell = grid_cell(latitude, longitude)
        params = {
            "parameters": NASA_POWER_PARAMETER,
            "community": "RE",
            "latitude": cell[0],
            "longitude": cell[1],
            "format": "JSON",
        }
        try:
            timeout = _client_timeout()
            async with session.get(NASA_POWER_URL, params=params, timeout=timeout) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        except Exception as err:  # noqa: BLE001
            _LOGGER.info(
                "Clear-sky climatology not available (%s); using Linke turbidity %.1f",
                err, DEFAULT_LINKE_TURBIDITY,
            )
            return False
        daily = parse_power_response(data)
        if daily is None or all(v is None for v in daily):
            _LOGGER.info(
                "Clear-sky climatology reply not usable; using Linke turbidity %.1f",
                DEFAULT_LINKE_TURBIDITY,
            )
            return False
        if self._hass is not None:
            values = await self._hass.async_add_executor_job(
                monthly_turbidity, daily, float(latitude), float(elevation_m or 0)
            )
        else:
            values = monthly_turbidity(daily, float(latitude), float(elevation_m or 0))
        self._data = {"cell": [cell[0], cell[1]], "tl": values,
                      "source": "NASA POWER CLRSKY_SFC_SW_DWN climatology"}
        await self._store.async_save(self._data)
        _LOGGER.info("Monthly Linke turbidity for grid cell %s: %s", cell, values)
        return True


def _client_timeout() -> Any:
    try:
        import aiohttp

        return aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S)
    except ImportError:  # pragma: no cover
        return FETCH_TIMEOUT_S
