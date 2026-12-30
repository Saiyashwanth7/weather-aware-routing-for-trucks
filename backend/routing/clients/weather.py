"""Hourly forecasts for every checkpoint of a trip.

Open-Meteo is the main source (free, no API key, one request carries many locations).
If it fails or its limit is used up, the US National Weather Service is the backup.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .. import conf
from ..domain.types import Weather
from ..errors import ServiceError
from . import nws
from .cache import TTLCache
from .http import get_json

HOURLY = "wind_speed_10m,wind_gusts_10m,rain,showers,snowfall"
CHUNK = 40  # locations per request

# Open-Meteo counts every location as a call and allows 600 a minute, so one trip may use half.
MAX_LOCATIONS = 300
# The backup needs two requests per location, so it gets a much smaller share.
MAX_BACKUP_LOCATIONS = 120

BACKUP_NOTE = (
    "The main weather service is unavailable, so this trip uses US National Weather Service "
    "forecasts. They are less detailed: nearby checkpoints share a forecast, and short bursts of "
    "heavy rain or snow can look weaker than they are."
)

log = logging.getLogger(__name__)
_cache = TTLCache(ttl=3600, max_items=2000)


def _key(lat, lng):
    return round(lat, 2), round(lng, 2)


def share_locations(keys, limit):
    """Pick at most `limit` places to ask about. Returns {key: the key whose forecast it uses}.

    Short trips keep one forecast per checkpoint. On long trips, checkpoints in the same square of
    the map share one, and the squares grow only until the trip fits. The forecast is always taken
    at a real checkpoint (the one nearest the middle), so it is a place on the road.
    """
    keys = sorted(set(keys))
    if len(keys) <= limit:
        return {key: key for key in keys}

    size = 0.05  # degrees, about 3.5 miles
    while True:
        squares = {}
        for lat, lng in keys:
            square = (round(lat / size), round(lng / size))
            squares.setdefault(square, []).append((lat, lng))
        if len(squares) <= limit:
            break
        size *= 1.25

    shared = {}
    for (row, col), members in squares.items():
        middle = (row * size, col * size)
        chosen = min(
            members, key=lambda k: (k[0] - middle[0]) ** 2 + (k[1] - middle[1]) ** 2
        )
        shared.update({key: chosen for key in members})
    return shared


def _sum(a, b):
    return None if a is None and b is None else (a or 0) + (b or 0)


def _fetch_chunk(keys, start_date, end_date):
    data = get_json(
        conf.OPEN_METEO_URL,
        {
            "latitude": ",".join(f"{la:.2f}" for la, _ in keys),
            "longitude": ",".join(f"{ln:.2f}" for _, ln in keys),
            "hourly": HOURLY,
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",  # rain and snowfall then come back in inches per hour
            "timezone": "GMT",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        what="Weather service",
        retry_rate_limit=False,
    )
    locations = data if isinstance(data, list) else [data]
    if len(locations) != len(keys):
        raise ServiceError("Weather service returned an unexpected response.", 502)
    out = {}
    for key, loc in zip(keys, locations):
        hourly = loc["hourly"]
        out[key] = {
            "start": datetime.strptime(hourly["time"][0], "%Y-%m-%dT%H:%M").replace(
                tzinfo=timezone.utc
            ),
            "wind": hourly["wind_speed_10m"],
            "gust": hourly["wind_gusts_10m"],
            "rain": [_sum(a, b) for a, b in zip(hourly["rain"], hourly["showers"])],
            "snow": hourly["snowfall"],
        }
    return out


def _fetch_open_meteo(keys, start_date, end_date):
    grid, missing = {}, []
    for key in keys:
        hit = _cache.get((key, start_date, end_date))
        if hit is None:
            missing.append(key)
        else:
            grid[key] = hit

    def fetch_and_cache(chunk):
        records = _fetch_chunk(chunk, start_date, end_date)
        for key, rec in records.items():
            _cache.set((key, start_date, end_date), rec)
        return records

    chunks = [missing[i : i + CHUNK] for i in range(0, len(missing), CHUNK)]
    if chunks:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for records in pool.map(fetch_and_cache, chunks):
                grid.update(records)
    return grid


def fetch_forecast(points, start_date, end_date) -> ForecastGrid:
    """Hourly weather for (lat, lng) points, from Open-Meteo or, if that fails, from the NWS.

    One trip never mixes the two sources, so its routes are always compared on equal terms.
    """
    today = datetime.now(timezone.utc).date()
    end_date = min(end_date, today + timedelta(days=conf.MAX_FORECAST_DAYS))
    start_date = max(start_date, today - timedelta(days=30))
    if start_date > end_date:
        raise ServiceError(
            f"Forecasts only reach {conf.MAX_FORECAST_DAYS} days ahead. Pick an earlier departure.",
            400,
        )

    keys = {_key(la, ln) for la, ln in points}
    shared = share_locations(keys, MAX_LOCATIONS)
    try:
        records = _fetch_open_meteo(
            sorted(set(shared.values())), start_date, end_date
        )
        note = None
    except ServiceError as exc:
        log.warning("Open-Meteo failed (%s), trying the backup", exc.message)
        shared = share_locations(keys, MAX_BACKUP_LOCATIONS)
        records = nws.fetch(sorted(set(shared.values())))
        if not records:
            raise  # the backup has nothing either: report the original problem
        note = BACKUP_NOTE

    grid = {key: records[used] for key, used in shared.items() if used in records}
    return ForecastGrid(grid, note)


class ForecastGrid:
    """Look up conditions at a place and time (nearest forecast hour)."""

    def __init__(self, grid, note=None):
        self.grid = grid
        self.note = note  # something the user should know about these forecasts

    def at(self, lat, lng, when) -> Weather | None:
        rec = self.grid.get(_key(lat, lng))
        if rec is None:
            return None
        idx = round((when - rec["start"]).total_seconds() / 3600)
        if idx < 0 or idx >= len(rec["wind"]):
            return None
        wind, rain, snow = rec["wind"][idx], rec["rain"][idx], rec["snow"][idx]
        if wind is None or rain is None or snow is None:
            return None  # a missing value is unknown weather, not calm weather
        gust = rec["gust"][idx]
        return Weather(
            wind_mph=wind,
            rain_in_hr=rain,
            snow_in_hr=snow,
            gust_mph=wind if gust is None else gust,
        )
