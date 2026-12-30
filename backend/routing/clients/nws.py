"""Backup forecasts from the US National Weather Service (free, no API key, US only).

Used only when Open-Meteo fails. Differences that matter:
  * two requests per place: one to find its forecast grid, one to read the forecast
  * about 7 days of forecast, and nothing outside the US
  * rain and snow come as totals over several hours (usually 6), so we spread them evenly.
    A short, heavy burst therefore looks weaker than it would in a true hourly forecast.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .. import conf
from ..errors import ServiceError
from .cache import TTLCache
from .http import get_json

log = logging.getLogger(__name__)

WORKERS = 10
TIME_BUDGET = 45  # seconds for all places together; places not reached have no forecast
HOUR = timedelta(hours=1)
SNOW_TO_WATER = 10  # rule of thumb: 10 inches of snow melt to 1 inch of water

_TO_MPH = {"wmoUnit:km_h-1": 0.621371, "wmoUnit:m_s-1": 2.236936}
_TO_INCHES = {"wmoUnit:mm": 1 / 25.4}
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?")

_grid_urls = TTLCache(ttl=86400, max_items=2000)  # a place never moves to another grid
_forecasts = TTLCache(ttl=3600, max_items=500)


def _period(valid_time):
    """'2026-12-30T06:00:00+00:00/PT6H' -> (start, 6)"""
    start, duration = valid_time.split("/")
    match = _DURATION.match(duration)
    days, hours = (int(g or 0) for g in match.groups()) if match else (0, 0)
    start = datetime.fromisoformat(start).astimezone(timezone.utc)
    return start.replace(minute=0, second=0, microsecond=0), max(1, days * 24 + hours)


def _by_hour(layer, units, is_total=False):
    """Expand a layer into {hour: value}. A total (rain, snow) is divided over its hours."""
    values = layer.get("values") or []
    if not values:
        return {}
    factor = units[layer["uom"]]
    out = {}
    for item in values:
        if item["value"] is None:
            continue
        start, hours = _period(item["validTime"])
        value = item["value"] * factor / (hours if is_total else 1)
        for i in range(hours):
            out[start + i * HOUR] = value
    return out


def parse_forecast(properties):
    """Turn NWS grid data into the same hourly arrays that weather.py builds from Open-Meteo."""
    wind = _by_hour(properties["windSpeed"], _TO_MPH)
    gust = _by_hour(properties["windGust"], _TO_MPH)
    water = _by_hour(properties["quantitativePrecipitation"], _TO_INCHES, is_total=True)
    snow = _by_hour(properties["snowfallAmount"], _TO_INCHES, is_total=True)
    if not wind or not water:
        return None

    start = min(wind)
    hours = [start + i * HOUR for i in range(int((max(wind) - start) / HOUR) + 1)]
    # Warm places may publish no snow layer at all. That means no snow, not missing data.
    snow_at = snow.get if snow else (lambda hour: 0.0)

    rain = []
    for hour in hours:
        total, snowfall = water.get(hour), snow_at(hour)
        # NWS counts melted snow in the water total, so take it out to avoid counting it twice.
        rain.append(
            None
            if total is None or snowfall is None
            else max(0.0, total - snowfall / SNOW_TO_WATER)
        )
    return {
        "start": start,
        "wind": [wind.get(h) for h in hours],
        "gust": [gust.get(h) for h in hours],
        "rain": rain,
        "snow": [snow_at(h) for h in hours],
    }


def _get(url):
    return get_json(url, what="Backup weather service", retries=1, timeout=10)


def _fetch_one(key, deadline):
    """Forecast for one (lat, lng), or None when NWS has nothing for it."""
    hit = _forecasts.get(key)
    if hit is not None:
        return hit
    if time.monotonic() > deadline:
        return None
    try:
        url = _grid_urls.get(key)
        if url is None:
            point = _get(f"{conf.NWS_URL}/points/{key[0]:.2f},{key[1]:.2f}")
            url = point["properties"]["forecastGridData"]
            _grid_urls.set(key, url)
        record = parse_forecast(_get(url)["properties"])
    except ServiceError as exc:
        log.warning("No backup forecast for %s: %s", key, exc.message)
        return None
    except (KeyError, TypeError, ValueError):
        log.warning("Unexpected backup forecast format for %s", key, exc_info=True)
        return None
    if record is not None:
        _forecasts.set(key, record)
    return record


def fetch(keys):
    """Returns {(lat, lng): hourly arrays}. Places without a forecast are left out."""
    deadline = time.monotonic() + TIME_BUDGET
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        records = pool.map(lambda key: _fetch_one(key, deadline), keys)
        return {key: rec for key, rec in zip(keys, records) if rec is not None}
