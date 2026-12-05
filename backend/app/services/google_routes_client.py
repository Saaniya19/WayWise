from dotenv import load_dotenv
load_dotenv()

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import datetime, timezone

import httpx
import requests

from app.models.candidates import (
    CandidateEnd,
    TransferCandidateDistance,
    TransitStation,
)
from app.models.common import Location
from app.models.routing import Coordinates, RouteResult, TravelMode
from app.services.google_routes_normalizer import (
    RouteMatrixResponseError,
    normalize_route_matrix,
    normalize_routes,
)
from app.config import (
    GOOGLE_REQUEST_TIMEOUT_SECONDS,
    GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS,
    GOOGLE_ROUTE_MATRIX_URL,
    GOOGLE_ROUTES_TIMEOUT_SECONDS,
    GOOGLE_ROUTES_URL,
    ROUTE_MATRIX_MAX_ELEMENTS,
)

BASE_FIELDS = [
    "routes.duration",
    "routes.distanceMeters",
    "routes.polyline.encodedPolyline",
    "routes.legs.startLocation",
    "routes.legs.endLocation",
    "routes.legs.steps.travelMode",
    "routes.legs.steps.staticDuration",
    "routes.legs.steps.distanceMeters",
    "routes.legs.steps.startLocation",
    "routes.legs.steps.endLocation",
    "routes.legs.steps.polyline.encodedPolyline",
]

TRANSIT_FIELDS = [
    "routes.legs.steps.transitDetails",
]


def get_field_mask(mode: TravelMode) -> str:
    fields = BASE_FIELDS.copy()

    if mode == TravelMode.TRANSIT:
        fields.extend(TRANSIT_FIELDS)

    return ",".join(fields)



class GoogleRoutesError(Exception):
    """Raised when the Google Routes API request fails."""

class GoogleRoutesQuotaError(GoogleRoutesError):
    pass

class GoogleRoutesAuthenticationError(GoogleRoutesError):
    pass


def _build_request_body(
    origin: Coordinates,
    destination: Coordinates,
    mode: TravelMode,
    departure_time: datetime | None = None,
) -> dict:
    body = {
        "origin": {
            "location": {
                "latLng": {
                    "latitude": origin.latitude,
                    "longitude": origin.longitude,
                }
            }
        },
        "destination": {
            "location": {
                "latLng": {
                    "latitude": destination.latitude,
                    "longitude": destination.longitude,
                }
            }
        },
        "travelMode": mode.value,
        "computeAlternativeRoutes": True,
    }

    if mode == TravelMode.DRIVE:
        body["routingPreference"] = "TRAFFIC_AWARE"

    if departure_time is not None:
        if departure_time.utcoffset() is None:
            raise ValueError(
                "departure_time must be timezone-aware"
            )

        if mode in (TravelMode.DRIVE, TravelMode.TRANSIT):
            body["departureTime"] = (
                departure_time.astimezone(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )

    return body


def _google_headers(field_mask: str) -> dict[str, str]:
    api_key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not api_key:
        raise GoogleRoutesAuthenticationError(
            "GOOGLE_MAPS_API_KEY environment variable is missing"
        )

    return {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
    }


def _read_google_response(response: requests.Response | httpx.Response, api_name: str):
    if response.status_code == 429:
        raise GoogleRoutesQuotaError(f"{api_name} quota exceeded")

    if response.status_code in (401, 403):
        raise GoogleRoutesAuthenticationError(
            f"{api_name} authentication or permission error"
        )

    response.raise_for_status()
    try:
        return response.json()
    except ValueError as exc:
        raise GoogleRoutesError(f"{api_name} returned invalid JSON") from exc


def _post_to_google(
    url: str,
    body: dict,
    field_mask: str,
    timeout: float,
    api_name: str,
):
    headers = _google_headers(field_mask)
    try:
        response = requests.post(url, headers=headers, json=body, timeout=timeout)
        return _read_google_response(response, api_name)
    except requests.Timeout as exc:
        raise GoogleRoutesError(f"{api_name} request timed out") from exc
    except requests.RequestException as exc:
        raise GoogleRoutesError(f"{api_name} request failed: {exc}") from exc


RequestSlot = Callable[[], AbstractAsyncContextManager[None]]


async def _post_to_google_async(
    client: httpx.AsyncClient,
    url: str,
    body: dict,
    field_mask: str,
    api_name: str,
    *,
    request_slot: RequestSlot,
    driving_departure: datetime | None = None,
):
    headers = _google_headers(field_mask)
    try:
        async with request_slot():
            # A driving departure can expire while waiting for an HTTP slot.
            if driving_departure is not None and driving_departure <= datetime.now(timezone.utc):
                body.pop("departureTime")

            response = await client.post(
                url, headers=headers, json=body, timeout=GOOGLE_REQUEST_TIMEOUT_SECONDS
            )
        return _read_google_response(response, api_name)
    except httpx.TimeoutException as exc:
        raise GoogleRoutesError(f"{api_name} request timed out") from exc
    except httpx.HTTPError as exc:
        raise GoogleRoutesError(f"{api_name} request failed") from exc


def get_routes(
    origin: Coordinates,
    destination: Coordinates,
    mode: TravelMode,
    departure_time: datetime | None = None,
) -> RouteResult:

    body = _build_request_body(
        origin, destination, mode, departure_time
    )

    data = _post_to_google(
        GOOGLE_ROUTES_URL,
        body,
        get_field_mask(mode),
        GOOGLE_ROUTES_TIMEOUT_SECONDS,
        "Google Routes API",
    )

    return normalize_routes(data)


async def get_routes_async(
    client: httpx.AsyncClient,
    origin: Coordinates,
    destination: Coordinates,
    mode: TravelMode,
    departure_time: datetime | None = None,
    *,
    request_slot: RequestSlot = nullcontext,
) -> RouteResult:
    """Fetch and normalize routes using the caller's HTTP client."""
    body = _build_request_body(origin, destination, mode, departure_time)
    data = await _post_to_google_async(
        client,
        GOOGLE_ROUTES_URL,
        body,
        get_field_mask(mode),
        "Google Routes API",
        request_slot=request_slot,
        driving_departure=departure_time if mode == TravelMode.DRIVE else None,
    )
    return normalize_routes(data)


ROUTE_MATRIX_FIELD_MASK = ",".join([
    "originIndex",
    "destinationIndex",
    "status",
    "condition",
    "duration",
    "distanceMeters",
])


def _matrix_waypoint(point: Location) -> dict:
    return {
        "waypoint": {
            "location": {
                "latLng": {
                    "latitude": point.latitude,
                    "longitude": point.longitude,
                }
            }
        }
    }


def _matrix_batches(
    point: Location,
    stations: list[TransitStation],
    end: CandidateEnd,
    mode: TravelMode,
) -> Iterator[tuple[list[TransitStation], dict]]:
    """Build each Matrix payload alongside the stations its indices refer to."""
    for start in range(0, len(stations), ROUTE_MATRIX_MAX_ELEMENTS):
        batch = stations[start:start + ROUTE_MATRIX_MAX_ELEMENTS]
        locations = [station.location for station in batch]
        origins, destinations = ([point], locations) if end == "ACCESS" else (locations, [point])
        body = {
            "origins": [_matrix_waypoint(origin) for origin in origins],
            "destinations": [_matrix_waypoint(destination) for destination in destinations],
            "travelMode": mode.value,
        }
        if mode == TravelMode.DRIVE:
            body["routingPreference"] = "TRAFFIC_AWARE"
        yield batch, body


def _normalize_matrix_batch(
    data: object,
    end: CandidateEnd,
    mode: TravelMode,
    stations: list[TransitStation],
) -> list[TransferCandidateDistance]:
    if not isinstance(data, list):
        raise GoogleRoutesError("Google Route Matrix API returned an unexpected response")

    try:
        return normalize_route_matrix(data, end, mode, stations)
    except RouteMatrixResponseError as exc:
        raise GoogleRoutesError(str(exc)) from exc


def get_route_matrix(
    point: Location,
    stations: list[TransitStation],
    end: CandidateEnd,
    mode: TravelMode,
) -> list[TransferCandidateDistance]:
    """Get current route estimates to or from the given stations."""
    distances = []
    for batch, body in _matrix_batches(point, stations, end, mode):
        data = _post_to_google(
            GOOGLE_ROUTE_MATRIX_URL,
            body,
            ROUTE_MATRIX_FIELD_MASK,
            GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS,
            "Google Route Matrix API",
        )
        distances.extend(_normalize_matrix_batch(data, end, mode, batch))
    return distances


async def get_route_matrix_async(
    client: httpx.AsyncClient,
    point: Location,
    stations: list[TransitStation],
    end: CandidateEnd,
    mode: TravelMode,
    *,
    request_slot: RequestSlot = nullcontext,
) -> list[TransferCandidateDistance]:
    """Get current route estimates in batches using the caller's HTTP client."""
    distances = []
    for batch, body in _matrix_batches(point, stations, end, mode):
        data = await _post_to_google_async(
            client,
            GOOGLE_ROUTE_MATRIX_URL,
            body,
            ROUTE_MATRIX_FIELD_MASK,
            "Google Route Matrix API",
            request_slot=request_slot,
        )
        distances.extend(_normalize_matrix_batch(data, end, mode, batch))
    return distances
