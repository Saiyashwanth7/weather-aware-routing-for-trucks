"""Reading National Weather Service data. The sample has the same shape as a real reply."""
import pytest

from routing.clients import nws
from routing.clients.cache import TTLCache
from routing.errors import ServiceError


def layer(uom, *values):
    return {"uom": f"wmoUnit:{uom}", "values": [{"validTime": t, "value": v} for t, v in values]}


def sample():
    return {
        "windSpeed": layer("km_h-1", ("2026-12-30T00:00:00+00:00/PT2H", 80.4672), ("2026-12-30T02:00:00+00:00/PT4H", 16.09344)),
        "windGust": layer("km_h-1", ("2026-12-30T00:00:00+00:00/PT6H", 96.56064)),
        "quantitativePrecipitation": layer("mm", ("2026-12-30T00:00:00+00:00/PT6H", 25.4 * 6)),
        "snowfallAmount": layer("mm", ("2026-12-30T00:00:00+00:00/PT6H", 0)),
    }


@pytest.fixture(autouse=True)
def empty_caches(monkeypatch):
    monkeypatch.setattr(nws, "_grid_urls", TTLCache())
    monkeypatch.setattr(nws, "_forecasts", TTLCache())


def test_units_and_periods_become_hourly_values():
    rec = nws.parse_forecast(sample())
    assert rec["start"].isoformat() == "2026-12-30T00:00:00+00:00"
    assert rec["wind"] == pytest.approx([50, 50, 10, 10, 10, 10], abs=0.01)
    assert rec["gust"] == pytest.approx([60] * 6, abs=0.01)
    assert rec["rain"] == pytest.approx([1.0] * 6)  # 6 inches spread over 6 hours


def test_melted_snow_is_not_counted_as_rain():
    data = sample()
    data["quantitativePrecipitation"] = layer("mm", ("2026-12-30T00:00:00+00:00/PT6H", 25.4))
    data["snowfallAmount"] = layer("mm", ("2026-12-30T00:00:00+00:00/PT6H", 254))
    rec = nws.parse_forecast(data)
    assert rec["snow"] == pytest.approx([10 / 6] * 6)
    assert rec["rain"] == pytest.approx([0.0] * 6)


def test_hours_without_rain_data_stay_unknown():
    data = sample()
    data["quantitativePrecipitation"] = layer("mm", ("2026-12-30T00:00:00+00:00/PT3H", 0))
    assert nws.parse_forecast(data)["rain"] == [0.0, 0.0, 0.0, None, None, None]


def test_an_empty_snow_layer_means_no_snow():
    data = sample()
    data["snowfallAmount"] = {"values": []}
    assert nws.parse_forecast(data)["snow"] == [0.0] * 6


@pytest.mark.parametrize("text, hours", [("PT6H", 6), ("P1D", 24), ("P1DT6H", 30), ("PT30M", 1)])
def test_durations(text, hours):
    assert nws._period(f"2026-12-30T00:00:00+00:00/{text}")[1] == hours


def test_places_outside_the_us_are_left_out(monkeypatch):
    def reply(url, **kwargs):
        if "/points/49.50" in url:
            raise ServiceError("Data Unavailable For Requested Point")
        if "/points/" in url:
            return {"properties": {"forecastGridData": "http://grid"}}
        return {"properties": sample()}

    monkeypatch.setattr(nws, "get_json", reply)
    assert list(nws.fetch([(30.27, -97.74), (49.5, -115.0)])) == [(30.27, -97.74)]


def test_an_unexpected_reply_is_no_forecast_instead_of_a_crash(monkeypatch):
    monkeypatch.setattr(nws, "get_json", lambda url, **kwargs: {"surprise": True})
    assert nws.fetch([(30.27, -97.74)]) == {}


def test_places_not_reached_in_time_are_left_out(monkeypatch):
    monkeypatch.setattr(nws, "TIME_BUDGET", -1)
    monkeypatch.setattr(nws, "get_json", lambda url, **kwargs: pytest.fail("no request expected"))
    assert nws.fetch([(30.27, -97.74)]) == {}
