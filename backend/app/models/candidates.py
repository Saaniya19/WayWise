from typing import Literal

from pydantic import BaseModel, Field

from app.models.common import Location
from app.models.planning import NoLimit
from app.models.routing import TravelMode


# ACCESS: origin -> station. EGRESS: station -> destination.
CandidateEnd = Literal["ACCESS", "EGRESS"]

# NO_ROUTE: no road between the points. ERROR: Google couldn't evaluate it.
RouteStatus = Literal["OK", "NO_ROUTE", "ERROR"]

ParkingStatus = Literal["free", "paid_only", "unknown", "none"]


class TransitStation(BaseModel):
    id: str
    name: str
    location: Location
    services: list[str] = Field(default_factory=list)
    parkingStatus: ParkingStatus = "unknown"


class DrivingLimit(BaseModel):
    value: float | NoLimit
    limitType: Literal["TIME", "DISTANCE"]  # seconds or kilometres


class TransferCandidateDistance(BaseModel):
    """Travel time and distance between one end of the trip and a station."""
    station: TransitStation
    end: CandidateEnd
    mode: TravelMode

    routeStatus: RouteStatus
    durationSeconds: int | None = Field(default=None, ge=0)
    distanceMeters: int | None = Field(default=None, ge=0)


class TransferCandidate(BaseModel):
    """A station reachable within the user's limit for that end and mode."""
    station: TransitStation
    end: CandidateEnd
    accessMode: TravelMode = TravelMode.DRIVE
    requiresParking: bool = False

    # Station coordinates for now (parking lot coordinates aren't verified).
    parkingLocation: Location | None = None

    durationSeconds: int = Field(ge=0)
    distanceMeters: int | None = Field(default=None, ge=0)
