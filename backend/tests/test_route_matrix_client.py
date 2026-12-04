from unittest.mock import Mock, patch

import pytest
import requests

from app.config import (
    GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS,
    ROUTE_MATRIX_MAX_ELEMENTS,
)
from app.models.candidates import TransitStation
from app.models.common import Location
from app.models.routing import TravelMode
from app.services.google_routes_client import (
    GoogleRoutesAuthenticationError,
    GoogleRoutesError,
    GoogleRoutesQuotaError,
    get_route_matrix,
)


ORIGIN = Location(latitude=43.4643, longitude=-80.5204)
DESTINATION = Location(latitude=43.6453, longitude=-79.3806)
DRIVE = TravelMode.DRIVE


def station(id, lat, lon):
    return TransitStation(id=id, name=id,
                          location=Location(latitude=lat, longitude=lon))


KITCHENER = station("GO:KI", 43.4557, -80.4931)
GUELPH = station("GO:GL", 43.5468, -80.2489)


def ok_response(payload):
    return Mock(status_code=200, json=Mock(return_value=payload),
                raise_for_status=Mock())


def found(index_key, index, seconds=60, meters=1000):
    return {index_key: index, "status": {}, "condition": "ROUTE_EXISTS",
            "duration": f"{seconds}s", "distanceMeters": meters}


def access_found(index, **kwargs):
    return found("destinationIndex", index, **kwargs)


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fake-key")


@patch("app.services.google_routes_client.requests.post")
def test_access_leg_returns_one_distance_per_station(mock_post, api_key):
    # Google answers out of order; each result is matched to its station.
    mock_post.return_value = ok_response([
        access_found(1, seconds=1500, meters=30000),
        {"destinationIndex": 0, "status": {}, "condition": "ROUTE_EXISTS",
         "duration": "420.4s", "distanceMeters": 4100},
    ])

    kitchener, guelph = get_route_matrix(
        ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)

    assert (kitchener.station, kitchener.end, kitchener.mode) == (
        KITCHENER, "ACCESS", DRIVE)
    assert kitchener.routeStatus == "OK"
    assert kitchener.durationSeconds == 420
    assert kitchener.distanceMeters == 4100
    assert guelph.station == GUELPH
    assert guelph.durationSeconds == 1500


@patch("app.services.google_routes_client.requests.post")
def test_access_leg_goes_from_point_to_stations(mock_post, api_key):
    mock_post.return_value = ok_response([access_found(0), access_found(1)])

    get_route_matrix(ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)

    body = mock_post.call_args.kwargs["json"]
    assert len(body["origins"]) == 1
    assert body["origins"][0]["waypoint"]["location"]["latLng"] == {
        "latitude": ORIGIN.latitude, "longitude": ORIGIN.longitude}
    assert len(body["destinations"]) == 2


@patch("app.services.google_routes_client.requests.post")
def test_egress_leg_goes_from_stations_to_point(mock_post, api_key):
    # At the EGRESS end, stations are the request's origins.
    mock_post.return_value = ok_response([
        found("originIndex", 1, seconds=900, meters=12000),
        found("originIndex", 0),
    ])

    kitchener, guelph = get_route_matrix(
        DESTINATION, [KITCHENER, GUELPH], "EGRESS", DRIVE)

    body = mock_post.call_args.kwargs["json"]
    assert len(body["origins"]) == 2
    assert body["destinations"][0]["waypoint"]["location"]["latLng"] == {
        "latitude": DESTINATION.latitude, "longitude": DESTINATION.longitude}
    assert guelph.station == GUELPH
    assert guelph.end == "EGRESS"
    assert guelph.durationSeconds == 900


@patch("app.services.google_routes_client.requests.post")
def test_no_route_and_error_are_told_apart(mock_post, api_key):
    mock_post.return_value = ok_response([
        {"destinationIndex": 0, "condition": "ROUTE_NOT_FOUND"},
        {"destinationIndex": 1,
         "status": {"code": 5, "message": "not found"}},
    ])

    kitchener, guelph = get_route_matrix(
        ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)

    assert kitchener.routeStatus == "NO_ROUTE"
    assert guelph.routeStatus == "ERROR"
    assert kitchener.durationSeconds is None
    assert guelph.durationSeconds is None


@patch("app.services.google_routes_client.requests.post")
def test_request_body_headers_and_timeout(mock_post, api_key):
    mock_post.return_value = ok_response([access_found(0)])

    get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)

    _, kwargs = mock_post.call_args
    body = kwargs["json"]
    assert body["travelMode"] == "DRIVE"
    # No departure time yet: Google uses "now", with current traffic.
    assert "departureTime" not in body
    assert body["routingPreference"] == "TRAFFIC_AWARE"
    assert kwargs["timeout"] == GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS
    mask = kwargs["headers"]["X-Goog-FieldMask"]
    for field in ("originIndex", "destinationIndex", "duration",
                  "distanceMeters", "condition", "status"):
        assert field in mask


@patch("app.services.google_routes_client.requests.post")
def test_large_station_lists_are_batched(mock_post, api_key):
    many = [station(f"S{i}", 43.4557, -80.4931)
            for i in range(ROUTE_MATRIX_MAX_ELEMENTS + 5)]

    def answer(*args, json, **kwargs):
        return ok_response(
            [access_found(i) for i in range(len(json["destinations"]))])

    mock_post.side_effect = answer

    distances = get_route_matrix(ORIGIN, many, "ACCESS", DRIVE)

    assert mock_post.call_count == 2
    # Positions restart at 0 in each batch but map back to the right station.
    assert [d.station.id for d in distances] == [s.id for s in many]


def test_no_stations_makes_no_request():
    with patch("app.services.google_routes_client.requests.post") as post:
        assert get_route_matrix(ORIGIN, [], "ACCESS", DRIVE) == []
        post.assert_not_called()


@pytest.mark.parametrize("bad_index", [2, -1, "1", 1.0])
@patch("app.services.google_routes_client.requests.post")
def test_invalid_index_raises(mock_post, bad_index, api_key):
    mock_post.return_value = ok_response([
        access_found(0), {**access_found(0), "destinationIndex": bad_index}])

    with pytest.raises(GoogleRoutesError, match="invalid destinationIndex"):
        get_route_matrix(ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)


@patch("app.services.google_routes_client.requests.post")
def test_missing_station_raises(mock_post, api_key):
    mock_post.return_value = ok_response([access_found(0)])

    with pytest.raises(GoogleRoutesError, match="missing stations"):
        get_route_matrix(ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)


@patch("app.services.google_routes_client.requests.post")
def test_duplicate_station_raises(mock_post, api_key):
    mock_post.return_value = ok_response(
        [access_found(0), access_found(1), access_found(1)])

    with pytest.raises(GoogleRoutesError, match="more than once"):
        get_route_matrix(ORIGIN, [KITCHENER, GUELPH], "ACCESS", DRIVE)


def test_missing_api_key(monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    with pytest.raises(GoogleRoutesError, match="GOOGLE_MAPS_API_KEY"):
        get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)


@pytest.mark.parametrize(
    "status_code, error",
    [(429, GoogleRoutesQuotaError), (403, GoogleRoutesAuthenticationError)],
)
@patch("app.services.google_routes_client.requests.post")
def test_http_errors(mock_post, status_code, error, api_key):
    mock_post.return_value = Mock(status_code=status_code)
    with pytest.raises(error):
        get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)


@patch("app.services.google_routes_client.requests.post")
def test_timeout(mock_post, api_key):
    mock_post.side_effect = requests.Timeout()
    with pytest.raises(GoogleRoutesError, match="timed out"):
        get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)


@patch("app.services.google_routes_client.requests.post")
def test_non_list_response(mock_post, api_key):
    mock_post.return_value = ok_response({"error": "nope"})
    with pytest.raises(GoogleRoutesError, match="unexpected"):
        get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)


@patch("app.services.google_routes_client.requests.post")
def test_zero_values_may_be_omitted(mock_post, api_key):
    # Google's JSON leaves out fields whose value is 0.
    mock_post.return_value = ok_response([
        {"status": {}, "condition": "ROUTE_EXISTS"},
    ])

    [kitchener] = get_route_matrix(ORIGIN, [KITCHENER], "ACCESS", DRIVE)

    assert kitchener.routeStatus == "OK"
    assert kitchener.durationSeconds == 0
    assert kitchener.distanceMeters == 0
