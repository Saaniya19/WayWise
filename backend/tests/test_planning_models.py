
import pytest

from datetime import datetime, timezone
from pydantic import ValidationError

from app.models.planning import (
    NO_LIMIT,
    DrivingConstraint,
    TransitConstraint,
    TravelConstraints,
    PlanningRequest,
    PlanningError,
    PlanningResponse,
)


@pytest.mark.parametrize(
    "initial, final",
    [
        (15, None),
        (None, 5),
        (15, 5),
    ],
)
def testValidDrivingConstraint(initial, final):
    constraint = DrivingConstraint(
        limitType="DISTANCE",
        maxInitialKm=initial,
        maxFinalKm=final,
    )
    assert constraint.maxInitialKm == initial
    assert constraint.maxFinalKm == final


def testZeroDrivingLimitBecomesNone():
    constraint = DrivingConstraint(
        limitType="TIME",
        maxInitialSeconds=0,
        maxFinalSeconds=600,
    )
    assert constraint.maxInitialSeconds is None
    assert constraint.maxFinalSeconds == 600


@pytest.mark.parametrize("limitType, field", [
    ("TIME", "maxInitialSeconds"),
    ("DISTANCE", "maxFinalKm"),
])
def testNoLimitAccepted(limitType, field):
    constraint = DrivingConstraint(limitType=limitType, **{field: NO_LIMIT})
    assert getattr(constraint, field) == NO_LIMIT


def testAllZeroDrivingLimitsInvalid():
    with pytest.raises(ValidationError):
        DrivingConstraint(limitType="DISTANCE", maxInitialKm=0, maxFinalKm=0)


@pytest.mark.parametrize(
    "limitType, maxValue",
    [
        ("SPEED", 20),
        ("TIME", 0),
        ("DISTANCE", -5),
        ("TIME", float("inf")),
        ("TIME", float("nan")),
    ]
)
def testInvalidDrivingConstraint(limitType, maxValue):
    with pytest.raises(ValidationError):
        DrivingConstraint(
            limitType=limitType,
            maxValue=maxValue
        )


@pytest.mark.parametrize("maxTransfers", [0, 1, 3])
def testValidTransitConstraint(maxTransfers):
    constraint = TransitConstraint(maxTransfers=maxTransfers)

    assert constraint.maxTransfers == maxTransfers


@pytest.mark.parametrize("maxTransfers", [-1, 1.5, "2", True])
def testInvalidTransitConstraint(maxTransfers):
    with pytest.raises(ValidationError):
        TransitConstraint(maxTransfers=maxTransfers)



def testValidTravelConstraints():
    constraints = TravelConstraints(
        maxWalkingSegmentMinutes=10,
        driving=DrivingConstraint(
            limitType="DISTANCE",
            maxInitialKm=15,
            maxFinalKm=5,
        ),
        transit=TransitConstraint(maxTransfers=1),
    )

    assert constraints.maxWalkingSegmentMinutes == 10
    assert constraints.driving.maxInitialKm == 15
    assert constraints.driving.maxFinalKm == 5
    assert constraints.transit.maxTransfers == 1


def testWalkingOnlyConstraints():
    constraints = TravelConstraints(
        maxWalkingSegmentMinutes=15,
        driving=None,
        transit=None
    )

    assert constraints.driving is None
    assert constraints.transit is None


@pytest.mark.parametrize(
    "walkingMinutes",
    [-5, float("inf"), float("nan")],
)
def testInvalidWalkingLimit(walkingMinutes):
    with pytest.raises(ValidationError):
        TravelConstraints(maxWalkingSegmentMinutes=walkingMinutes)
        
def testZeroWalkingLimit():
    constraints = TravelConstraints(maxWalkingSegmentMinutes=0)
    assert constraints.maxWalkingSegmentMinutes == 0


def testMissingModeFields():
    constraints = TravelConstraints()

    assert constraints.maxWalkingSegmentMinutes is None
    assert constraints.biking is None
    assert constraints.driving is None
    assert constraints.transit is None



def testValidPlanningRequest():
    request = PlanningRequest(
        origin={
            "latitude": 43.4723,
            "longitude": -80.5449
        },
        destination={
            "latitude": 43.6452,
            "longitude": -79.3806
        },
        constraints={
            "maxWalkingSegmentMinutes": 10,
            "driving": {
                "limitType": "DISTANCE",
                "maxInitialKm": 15,
                "maxFinalKm": 5
            },
            "transit": {
                "maxTransfers": 1
            }
        }
    )

    assert request.origin.latitude == 43.4723
    assert request.constraints.driving.maxInitialKm == 15
    assert request.constraints.driving.maxFinalKm == 5

    result = request.model_dump()

    assert "parkingDurationMinutes" not in result
    assert "maxWalkingSegmentMinutes" in result["constraints"]


@pytest.fixture
def departure_request_payload(monkeypatch):
    from app.models import planning

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2030, 1, 1, 11, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(planning, "datetime", FixedDatetime)
    return {
        "origin": {"latitude": 43.4723, "longitude": -80.5449},
        "destination": {"latitude": 43.6452, "longitude": -79.3806},
        "constraints": {},
    }


@pytest.mark.parametrize("departure", [{}, {"departureTime": None}])
def testOptionalDepartureTime(departure_request_payload, departure):
    request = PlanningRequest.model_validate(departure_request_payload | departure)
    assert request.departureTime is None


def testFutureDepartureTimeNormalizesToUtc(departure_request_payload):
    request = PlanningRequest.model_validate(
        departure_request_payload | {"departureTime": "2030-01-01T07:00:00.125-05:00"}
    )
    assert request.departureTime == datetime(2030, 1, 1, 12, 0, 0, 125000, timezone.utc)
    assert request.departureTime.tzinfo is timezone.utc


@pytest.mark.parametrize(
    "departure, message",
    [
        ("invalid", "valid datetime"),
        ("2030-01-01T12:00:00", "must include timezone information"),
        ("2030-01-01T05:59:59-05:00", "must not be in the past"),
    ],
)
def testInvalidDepartureTime(departure_request_payload, departure, message):
    with pytest.raises(ValidationError, match=message):
        PlanningRequest.model_validate(
            departure_request_payload | {"departureTime": departure}
        )


def testMissingDestination():
    with pytest.raises(ValidationError):
        PlanningRequest(
            origin={
                "latitude": 43.4723,
                "longitude": -80.5449
            },
            constraints={
                "maxWalkingSegmentMinutes": 10,
                "driving": None,
                "transit": None
            }
        )


def testPlanningError():
    error = PlanningError(
        code="NO_VALID_ROUTES",
        message="No journeys satisfy the requested constraints.",
        journeyId=None
    )

    assert error.code == "NO_VALID_ROUTES"
    assert error.journeyId is None


def testEmptyPlanningResponse():
    response = PlanningResponse(
        requestId="request-123",
        departureTime=datetime.now(timezone.utc),
        journeys=[],
        isPartial=False,
        errors=[]
    )

    assert response.requestId == "request-123"
    assert response.journeys == []
    assert response.errors == []
    assert response.isPartial is False


def testResponseWithError():
    response = PlanningResponse(
        requestId="request-123",
        departureTime=datetime.now(timezone.utc),
        errors=[
            PlanningError(
                code="PROVIDER_FAILURE",
                message="Transit route search failed.",
                journeyId=None
            )
        ],
        isPartial=True
    )

    assert response.isPartial is True
    assert len(response.errors) == 1
    assert response.errors[0].code == "PROVIDER_FAILURE"


def testNaiveDepartureTime():
    with pytest.raises(ValidationError):
        PlanningResponse(
            requestId="request-123",
            departureTime=datetime(2026, 10, 22, 10, 0),
        )
