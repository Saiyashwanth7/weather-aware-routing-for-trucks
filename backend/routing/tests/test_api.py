"""POST /api/analyze from request to JSON, with fake places, routes and weather."""
from datetime import datetime, timedelta, timezone

import pytest
from rest_framework.test import APIRequestFactory

from routing.api import views
from routing.errors import RateLimitError

ROUTE = {"coords": [(30.0, -97.0), (30.0, -96.0)], "miles": 60, "seconds": 3600, "seg_seconds": None}


@pytest.fixture(autouse=True)
def fake_places_and_routes(monkeypatch):
    monkeypatch.setattr(views.geocode, "resolve", lambda place: {"label": "X", "lat": 30.0, "lng": -97.0})
    monkeypatch.setattr(views.routing_client, "get_routes", lambda a, b: ([ROUTE], ["Only one route found."]))


def post(**changes):
    body = {
        "origin": "Austin, TX",
        "destination": "Houston, TX",
        "departure": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "load_weight_lb": 30000,
        "interval_miles": 25,
        **changes,
    }
    return views.AnalyzeView.as_view()(APIRequestFactory().post("/api/analyze", body, format="json"))


def test_routing_and_weather_warnings_both_reach_the_user(monkeypatch):
    monkeypatch.setattr(views.trip_planner, "analyze_routes",
                        lambda *args: {"routes": [], "warnings": ["Backup source in use."]})
    response = post()
    assert response.status_code == 200
    assert response.data["warnings"] == ["Only one route found.", "Backup source in use."]


def test_a_weather_failure_becomes_a_readable_502(monkeypatch):
    def fail(*args):
        raise RateLimitError("Weather service is busy right now (HTTP 429).")

    monkeypatch.setattr(views.trip_planner, "analyze_routes", fail)
    response = post()
    assert response.status_code == 502
    assert "busy" in response.data["error"]


@pytest.mark.parametrize("bad", [{"interval_miles": 7}, {"load_weight_lb": -1}, {"origin": ""}])
def test_bad_input_is_rejected(bad):
    assert post(**bad).status_code == 400
