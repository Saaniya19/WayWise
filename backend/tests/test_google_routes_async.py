import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import httpx
import pytest

from app.models.candidates import TransitStation
from app.models.common import Location
from app.models.routing import TravelMode
from app.services import google_routes_client as routes


ORIGIN = Location(latitude=43.4643, longitude=-80.5204)
DESTINATION = Location(latitude=43.6453, longitude=-79.3806)


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")


def run_with_google(handler, operation, *args):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await operation(client, *args)

    return asyncio.run(run())


@pytest.mark.parametrize("mode", list(TravelMode))
def test_async_routes_payload_and_field_mask(mode):
    departure = datetime.now(timezone(timedelta(hours=-5))) + timedelta(days=1)
    expected_departure = departure.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def respond(request):
        assert str(request.url) == routes.GOOGLE_ROUTES_URL
        assert request.headers["X-Goog-Api-Key"] == "test-key"
        body = json.loads(request.content)
        assert body["travelMode"] == mode.value
        assert body["computeAlternativeRoutes"] is True
        assert body.get("routingPreference") == ("TRAFFIC_AWARE" if mode == TravelMode.DRIVE else None)
        assert body.get("departureTime") == (
            expected_departure if mode in (TravelMode.DRIVE, TravelMode.TRANSIT) else None
        )
        mask = request.headers["X-Goog-FieldMask"].split(",")
        assert "routes.duration" in mask
        assert ("routes.legs.steps.transitDetails" in mask) == (mode == TravelMode.TRANSIT)
        assert request.extensions["timeout"]["read"] == routes.GOOGLE_REQUEST_TIMEOUT_SECONDS
        return httpx.Response(200, json={"routes": []})

    result = run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, mode, departure)
    assert result.routes == []


@pytest.mark.parametrize("mode", [TravelMode.DRIVE, TravelMode.TRANSIT])
def test_async_elapsed_departure_uses_current_traffic_only_for_drive(mode):
    departure = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def respond(request):
        expected = departure.strftime("%Y-%m-%dT%H:%M:%SZ") if mode == TravelMode.TRANSIT else None
        assert json.loads(request.content).get("departureTime") == expected
        return httpx.Response(200, json={"routes": []})

    run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, mode, departure)


@pytest.mark.parametrize("mode", [TravelMode.WALK, TravelMode.BICYCLE])
def test_sync_walk_and_bike_omit_departure_time(monkeypatch, mode):
    post = Mock(return_value=Mock(status_code=200, json=Mock(return_value={"routes": []})))
    monkeypatch.setattr(routes.requests, "post", post)
    routes.get_routes(ORIGIN, DESTINATION, mode, datetime.now(timezone.utc))
    assert "departureTime" not in post.call_args.kwargs["json"]


def test_async_routes_normalizes_a_realistic_response():
    payload = {
        "routes": [{
            "duration": "120s",
            "distanceMeters": 1000,
            "legs": [{
                "steps": [{
                    "travelMode": "DRIVE",
                    "staticDuration": "120s",
                    "distanceMeters": 1000,
                }],
            }],
        }],
    }

    def respond(request):
        return httpx.Response(200, json=payload)

    result = run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, TravelMode.DRIVE)
    assert len(result.routes) == 1
    assert result.routes[0].duration_seconds == 120
    assert result.routes[0].distance_meters == 1000
    assert result.routes[0].legs[0].segments[0].mode == TravelMode.DRIVE


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (401, routes.GoogleRoutesAuthenticationError, "authentication"),
        (403, routes.GoogleRoutesAuthenticationError, "permission"),
        (429, routes.GoogleRoutesQuotaError, "quota"),
        (503, routes.GoogleRoutesError, "request failed"),
        (200, routes.GoogleRoutesError, "invalid JSON"),
    ],
)
def test_async_routes_classifies_http_and_json_errors(status, error, message):
    def respond(request):
        return httpx.Response(status, content=b"not JSON")

    with pytest.raises(error, match=message):
        run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, TravelMode.WALK)


def test_async_routes_classifies_timeouts():
    def respond(request):
        raise httpx.ReadTimeout("test timeout", request=request)

    with pytest.raises(routes.GoogleRoutesError, match="timed out"):
        run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, TravelMode.WALK)


def test_async_routes_rejects_missing_key_before_http(monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY")

    def respond(request):
        pytest.fail("Missing credentials should prevent outbound HTTP")

    with pytest.raises(routes.GoogleRoutesAuthenticationError, match="GOOGLE_MAPS_API_KEY"):
        run_with_google(respond, routes.get_routes_async, ORIGIN, DESTINATION, TravelMode.WALK)


@pytest.mark.parametrize(
    ("end", "mode", "station_side", "point_side"),
    [
        ("ACCESS", TravelMode.DRIVE, "destinations", "origins"),
        ("EGRESS", TravelMode.BICYCLE, "origins", "destinations"),
    ],
)
def test_async_matrix_batches_and_normalizes_in_both_directions(
    monkeypatch, end, mode, station_side, point_side
):
    monkeypatch.setattr(routes, "ROUTE_MATRIX_MAX_ELEMENTS", 1)
    stations = [
        TransitStation(id="a", name="Station A", location=ORIGIN),
        TransitStation(id="b", name="Station B", location=Location(latitude=43.5, longitude=-80.2)),
    ]
    seen = []

    def respond(request):
        assert str(request.url) == routes.GOOGLE_ROUTE_MATRIX_URL
        assert request.headers["X-Goog-FieldMask"] == routes.ROUTE_MATRIX_FIELD_MASK
        body = json.loads(request.content)
        assert body["travelMode"] == mode.value
        assert body.get("routingPreference") == ("TRAFFIC_AWARE" if mode == TravelMode.DRIVE else None)
        assert body[point_side][0]["waypoint"]["location"]["latLng"]["latitude"] == DESTINATION.latitude
        assert len(body[station_side]) == 1
        seen.append(body[station_side][0]["waypoint"]["location"]["latLng"]["latitude"])
        if len(seen) == 1:
            return httpx.Response(200, json=[{
                "condition": "ROUTE_EXISTS", "duration": "60s", "distanceMeters": 1000
            }])
        return httpx.Response(200, json=[{"condition": "ROUTE_NOT_FOUND"}])

    results = run_with_google(respond, routes.get_route_matrix_async, DESTINATION, stations, end, mode)
    assert seen == [station.location.latitude for station in stations]
    assert [result.station.id for result in results] == ["a", "b"]
    assert [result.routeStatus for result in results] == ["OK", "NO_ROUTE"]
    assert results[0].durationSeconds == 60
    assert results[0].distanceMeters == 1000


def test_async_matrix_with_no_stations_skips_http():
    def respond(request):
        pytest.fail("An empty batch should not make an HTTP request")

    assert run_with_google(
        respond, routes.get_route_matrix_async, ORIGIN, [], "ACCESS", TravelMode.DRIVE
    ) == []
