import os
from math import isfinite
from pathlib import Path

GOOGLE_ROUTE_MATRIX_URL = os.getenv(
    "GOOGLE_ROUTE_MATRIX_URL",
    "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
)

GOOGLE_ROUTES_URL = os.getenv(
    "GOOGLE_ROUTES_URL",
    "https://routes.googleapis.com/directions/v2:computeRoutes",
)

# Per-request timeouts for each Google endpoint, in seconds.
GOOGLE_ROUTES_TIMEOUT_SECONDS = float(
    os.getenv("GOOGLE_ROUTES_TIMEOUT_SECONDS", "15")
)
GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS = float(
    os.getenv("GOOGLE_ROUTE_MATRIX_TIMEOUT_SECONDS", "15")
)

PLANNING_TIMEOUT_SECONDS = float(os.getenv("PLANNING_TIMEOUT_SECONDS", "10"))
MAX_CONCURRENT_ROUTE_REQUESTS = int(os.getenv("MAX_CONCURRENT_ROUTE_REQUESTS", "10"))
GOOGLE_REQUEST_TIMEOUT_SECONDS = float(os.getenv("GOOGLE_REQUEST_TIMEOUT_SECONDS", "5"))

for name, timeout in (
    ("PLANNING_TIMEOUT_SECONDS", PLANNING_TIMEOUT_SECONDS),
    ("GOOGLE_REQUEST_TIMEOUT_SECONDS", GOOGLE_REQUEST_TIMEOUT_SECONDS),
):
    if not isfinite(timeout) or timeout <= 0:
        raise ValueError(f"{name} must be finite and positive")

if MAX_CONCURRENT_ROUTE_REQUESTS <= 0:
    raise ValueError("MAX_CONCURRENT_ROUTE_REQUESTS must be positive")

# Max origins x destinations per Route Matrix request (TRAFFIC_AWARE limit).
ROUTE_MATRIX_MAX_ELEMENTS = int(
    os.getenv("ROUTE_MATRIX_MAX_ELEMENTS", "625")
)

TRANSIT_CATALOGUE_PATH = Path(os.getenv(
    "TRANSIT_CATALOGUE_PATH",
    str(Path(__file__).resolve().parent / "data" / "transit_locations.json"),
))

# Generous top speed, only for the straight-line pre-filter.
MAX_DRIVING_SPEED_KMH = float(os.getenv("MAX_DRIVING_SPEED_KMH", "130"))

DROP_OFF_ACCESS_BUFFER_SECONDS = int(
    os.getenv("DROP_OFF_ACCESS_BUFFER_SECONDS", "60")
)

if DROP_OFF_ACCESS_BUFFER_SECONDS < 0:
    raise ValueError("Drop-off access buffer cannot be negative")

GOOGLE_SNAPPING_TOLERANCE_METERS = int(
    os.getenv("GOOGLE_SNAPPING_TOLERANCE_METERS", "150")
)

SEGMENT_CONTINUITY_TOLERANCE_METERS = int(
    os.getenv("SEGMENT_CONTINUITY_TOLERANCE_METERS", "25")
)

PARKING_DURATION_SECONDS = int(
    os.getenv("PARKING_DURATION_SECONDS", "120")
)

MAX_ACCESS_ROUTE_ALTERNATIVES = 3
MAX_CONNECTOR_ROUTE_ALTERNATIVES = 2
MAX_TRANSIT_ROUTE_ALTERNATIVES = 3
MAX_EGRESS_ROUTE_ALTERNATIVES = 3

MAX_JOURNEY_ALTERNATIVES = 10
MAX_ROUTE_REQUESTS = 15
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
LOG_FORMAT = os.getenv("LOG_FORMAT", "console").strip().lower()
