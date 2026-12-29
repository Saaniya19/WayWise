from datetime import datetime, timedelta, timezone

import pytest

from app.models.common import Location
from app.models.journey import TransitDetails
from app.services.journey_composer import build_journey
from app.services.segment_builder import create_segment
from app.services.journey_ranking import rank_journeys


DEPARTURE = datetime(2030, 1, 1, tzinfo=timezone.utc)
ORIGIN = Location(latitude=43.47, longitude=-80.54)


def journey_with(*legs):
    clock = DEPARTURE
    current = ORIGIN
    segments = []
    for index, (kind, seconds) in enumerate(legs, start=1):
        stationary = kind in ("WAIT", "PARK")
        end = current if stationary else Location(
            latitude=ORIGIN.latitude + index * 0.001, longitude=ORIGIN.longitude,
        )
        details = None
        if kind == "TRANSIT":
            details = TransitDetails(
                agencyName="GO", serviceName=None, routeShortName=str(index),
                vehicleType="BUS", boardingStop=current, alightingStop=end,
                headsign="Toronto", timingBasis="SCHEDULED",
            )

        segment = create_segment(
            kind, current, end, clock, seconds,
            distance_meters=None if stationary else 100,
            transit_details=details,
        )
        segments.append(segment)
        clock, current = segment.endTime, end

    journey = build_journey(segments, DEPARTURE)
    assert journey is not None
    return journey


def test_duration_includes_parking_and_waiting():
    driving = journey_with(("DRIVE", 50), ("PARK", 70), ("WAIT", 30), ("TRANSIT", 20))
    walking = journey_with(("WALK", 140))

    assert rank_journeys([driving, walking]) == [walking, driving]


def test_duration_then_transfers_then_walking_break_ties():
    fastest = journey_with(("TRANSIT", 40), ("TRANSIT", 50))
    more_transfers = journey_with(("TRANSIT", 60), ("TRANSIT", 60))
    more_walking = journey_with(("WALK", 30), ("TRANSIT", 90))
    less_walking = journey_with(("WALK", 20), ("TRANSIT", 100))

    assert rank_journeys([more_transfers, more_walking, fastest, less_walking]) == [
        fastest, less_walking, more_walking, more_transfers,
    ]


def test_duplicate_identity_ignores_ids_labels_and_timezone_offsets():
    original = journey_with(("DRIVE", 300)).model_copy(update={"id": "a"})
    segment = original.segments[0]
    eastern = timezone(timedelta(hours=-5))
    duplicate_segment = segment.model_copy(update={
        "id": "different-segment-id",
        "startTime": segment.startTime.astimezone(eastern),
        "endTime": segment.endTime.astimezone(eastern),
        "startLocation": segment.startLocation.model_copy(update={"name": "Another label"}),
    })
    duplicate = original.model_copy(update={"id": "z", "segments": [duplicate_segment]})

    assert rank_journeys([duplicate, original]) == [original]
    assert rank_journeys([original, duplicate]) == [original]


def test_distinct_routes_remain_and_final_tie_break_is_stable():
    one = journey_with(("DRIVE", 300))
    segment = one.segments[0].model_copy(update={"encodedPolyline": "different-geometry"})
    two = one.model_copy(update={"id": "second-route", "segments": [segment]})

    forward = rank_journeys([one, two])
    assert len(forward) == 2
    assert rank_journeys([two, one]) == forward


def test_explicit_cap_applies_after_deduplication_and_ranking():
    slow = journey_with(("DRIVE", 300))
    fast = journey_with(("DRIVE", 180))

    assert rank_journeys([slow, slow, fast], max_results=1) == [fast]
    assert rank_journeys([slow, fast], max_results=0) == []
    assert rank_journeys([slow, fast]) == [fast, slow]
    assert rank_journeys([]) == []
    assert rank_journeys([fast]) == [fast]
    with pytest.raises(ValueError, match="non-negative"):
        rank_journeys([fast], max_results=-1)
