import os

GOOGLE_ROUTES_URL = os.getenv(
    "GOOGLE_ROUTES_URL",
    "https://routes.googleapis.com/directions/v2:computeRoutes",
)

DROP_OFF_ACCESS_BUFFER_SECONDS = int(
    os.getenv("DROP_OFF_ACCESS_BUFFER_SECONDS", "60")
)

if DROP_OFF_ACCESS_BUFFER_SECONDS < 0:
    raise ValueError("Drop-off access buffer cannot be negative")

GOOGLE_SNAPPING_TOLERANCE_METERS = int(
    os.getenv("GOOGLE_SNAPPING_TOLERANCE_METERS", "100")
)

SEGMENT_CONTINUITY_TOLERANCE_METERS = int(
    os.getenv("SEGMENT_CONTINUITY_TOLERANCE_METERS", "10")
)

PARKING_DURATION_SECONDS = int(
    os.getenv("PARKING_DURATION_SECONDS", "120")
)

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
LOG_FORMAT = os.getenv("LOG_FORMAT", "console").strip().lower()
