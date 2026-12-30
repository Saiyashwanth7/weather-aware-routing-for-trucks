"""Location sharing, the Open-Meteo client and the switch to the backup. No network."""
from datetime import datetime, timedelta, timezone

import pytest

from routing.clients import weather
from routing.clients.cache import TTLCache
from routing.errors import RateLimitError, ServiceError

NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
TODAY = NOW.date()
LONG_TRIP = [(47.0 - i * 0.02, -122.0 + i * 0.04) for i in range(990)]


def record(wind=10.0, rain=0.0, snow=0.0):
    return {"start": NOW, "wind": [wind], "gust": [None], "rain": [rain], "snow": [snow]}


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    monkeypatch.setattr(weather, "_cache", TTLCache())


def open_meteo_reply(url, params, **kwargs):
    count = len(params["latitude"].split(","))
    hours = [f"{TODAY.isoformat()}T{h:02d}:00" for h in range(24)]
    place = {"hourly": {"time": hours, "wind_speed_10m": [12.0] * 24, "wind_gusts_10m": [20.0] * 24,
                        "rain": [0.1] * 24, "showers": [0.2] * 24, "snowfall": [0.0] * 24}}
    return place if count == 1 else [place] * count


def refuse(*args, **kwargs):
    raise RateLimitError("Weather service is busy right now (HTTP 429).")


def test_a_short_trip_keeps_one_forecast_per_checkpoint():
    keys = [(30.0, -97.0), (30.01, -97.0)]
    assert weather.share_locations(keys, 300) == {k: k for k in keys}


@pytest.mark.parametrize("limit", [300, 60])
def test_a_long_trip_fits_the_limit_and_uses_real_checkpoints(limit):
    keys = {weather._key(*p) for p in LONG_TRIP}
    shared = weather.share_locations(keys, limit)
    assert set(shared) == keys
    assert limit / 3 < len(set(shared.values())) <= limit
    assert set(shared.values()) <= keys


def test_a_long_trip_asks_open_meteo_for_at_most_300_places(monkeypatch):
    asked = []

    def reply(url, params, **kwargs):
        asked.append(len(params["latitude"].split(",")))
        return open_meteo_reply(url, params)

    monkeypatch.setattr(weather, "get_json", reply)
    forecast = weather.fetch_forecast(LONG_TRIP, TODAY, TODAY)
    assert sum(asked) <= 300
    noon = datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=timezone.utc)
    assert all(forecast.at(lat, lng, noon) is not None for lat, lng in LONG_TRIP)
    assert forecast.at(*LONG_TRIP[0], noon).rain_in_hr == pytest.approx(0.3)  # rain + showers
    assert forecast.note is None


def test_a_repeated_trip_comes_from_the_cache(monkeypatch):
    monkeypatch.setattr(weather, "get_json", open_meteo_reply)
    weather.fetch_forecast(LONG_TRIP[:5], TODAY, TODAY)
    monkeypatch.setattr(weather, "get_json", refuse)
    assert weather.fetch_forecast(LONG_TRIP[:5], TODAY, TODAY).note is None


def test_the_backup_is_used_when_open_meteo_refuses(monkeypatch):
    asked = []

    def backup(keys):
        asked.extend(keys)
        return {key: record(wind=33.0) for key in keys}

    monkeypatch.setattr(weather, "get_json", refuse)
    monkeypatch.setattr(weather.nws, "fetch", backup)
    forecast = weather.fetch_forecast(LONG_TRIP, TODAY, TODAY)
    assert len(asked) <= weather.MAX_BACKUP_LOCATIONS
    assert forecast.at(*LONG_TRIP[-1], NOW).wind_mph == 33.0
    assert "National Weather Service" in forecast.note


def test_the_original_error_is_reported_when_the_backup_has_nothing(monkeypatch):
    monkeypatch.setattr(weather, "get_json", refuse)
    monkeypatch.setattr(weather.nws, "fetch", lambda keys: {})
    with pytest.raises(RateLimitError, match="429"):
        weather.fetch_forecast(LONG_TRIP[:3], TODAY, TODAY)


def test_a_departure_past_the_forecast_never_reaches_the_backup(monkeypatch):
    monkeypatch.setattr(weather.nws, "fetch", lambda keys: pytest.fail("backup was called"))
    far = TODAY + timedelta(days=40)
    with pytest.raises(ServiceError) as caught:
        weather.fetch_forecast(LONG_TRIP[:3], far, far)
    assert caught.value.status == 400


@pytest.mark.parametrize("gap", ["wind", "rain", "snow"])
def test_a_missing_value_means_no_forecast(gap):
    forecast = weather.ForecastGrid({(30.0, -97.0): record(**{gap: None})})
    assert forecast.at(30.0, -97.0, NOW) is None
