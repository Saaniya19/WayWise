from dotenv import load_dotenv
load_dotenv()

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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


def _post_to_google(
    url: str,
    body: dict,
    field_mask: str,
    timeout: float,
    api_name: str,
):
    """POST to a Google routing endpoint; raise GoogleRoutesError on failure."""
    api_key = os.getenv("GOOGLE_MAPS_API_KEY")

    if not api_key:
        raise GoogleRoutesError(
            "GOOGLE_MAPS_API_KEY environment variable is missing"
        )

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
    }

    try:
        response = requests.post(
            url,
            headers=headers,
            json=body,
            timeout=timeout,
        )

        if response.status_code == 429:
            raise GoogleRoutesQuotaError(f"{api_name} quota exceeded")

        if response.status_code in (401, 403):
            raise GoogleRoutesAuthenticationError(
                f"{api_name} authentication or permission error"
            )

        response.raise_for_status()
        return response.json()

    except requests.Timeout as exc:
        raise GoogleRoutesError(f"{api_name} request timed out") from exc

    except requests.RequestException as exc:
        raise GoogleRoutesError(
            f"{api_name} request failed: {exc}"
        ) from exc

    except ValueError as exc:
        raise GoogleRoutesError(f"{api_name} returned invalid JSON") from exc


def get_routes(
    origin: Coordinates,
    destination: Coordinates,
    mode: TravelMode,
    departure_time: datetime | None = None,
) -> RouteResult:

    body = _build_request_body(
        origin, destination, mode, departure_time
    )

    if departure_time is not None:
        if departure_time.tzinfo is None:
            raise ValueError(
                "departure_time must be timezone-aware"
            )

        body["departureTime"] = (
            departure_time.astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )

    data = _post_to_google(
        GOOGLE_ROUTES_URL,
        body,
        get_field_mask(mode),
        GOOGLE_ROUTES_TIMEOUT_SECONDS,
        "Google Routes API",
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


def get_route_matrix(
    point: Location,
    stations: list[TransitStation],
    end: CandidateEnd,
    mode: TravelMode,
) -> list[TransferCandidateDistance]:
    """ACCESS: point -> stations. EGRESS: stations -> point.

    Uses current traffic, so EGRESS times are estimates.
    """
    distances = []

    for start in range(0, len(stations), ROUTE_MATRIX_MAX_ELEMENTS):
        batch_stations = stations[start:start + ROUTE_MATRIX_MAX_ELEMENTS]
        locations = [station.location for station in batch_stations]

        if end == "ACCESS":
            data = _request_route_matrix([point], locations, mode)
        else:
            data = _request_route_matrix(locations, [point], mode)

        try:
            distances.extend(normalize_route_matrix(
                data, end, mode, batch_stations
            ))
        except RouteMatrixResponseError as exc:
            raise GoogleRoutesError(str(exc)) from exc

    return distances


def _request_route_matrix(
    origins: list[Location],
    destinations: list[Location],
    mode: TravelMode,
) -> list[dict]:
    """Send one Route Matrix request and return Google's raw JSON list."""
    body = {
        "origins": [_matrix_waypoint(o) for o in origins],
        "destinations": [_matrix_waypoint(d) for d in destinations],
        "travelMode": mode.value,
    }

    # Use current traffic for drive times. Google only allows this for
    # driving, and bills these requests at its higher "Pro" rate.
    if mode == TravelMode.DRIVE:
        body["routingPreference"] = "TRAFFIC_AWARE"

    data = _post_to_google(
        GOOGLE_ROUTE_MATRIX_URL,
        body,
        ROUTE_MATRIX_FIELD_MASK,
        GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS,
        "Google Route Matrix API",
    )

    if not isinstance(data, list):
        raise GoogleRoutesError(
            "Google Route Matrix API returned an unexpected response"
        )

    return data
