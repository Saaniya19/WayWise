from datetime import datetime, timedelta, timezone

import pytest

from app.core.metrics import RequestMetrics
from app.models.common import Location
from app.models.journey import TransitDetails
from app.models.planning import TravelConstraints
from app.services.journey_composer import build_journey
from app.services.segment_builder import create_segment
from app.services.journey_results import process_journey_results


DEPARTURE = datetime(2030, 1, 1, tzinfo=timezone.utc)
ORIGIN = Location(latitude=43.47, longitude=-80.54)
STATION = Location(latitude=43.46, longitude=-80.50)
DESTINATION = Location(latitude=43.645, longitude=-79.38)
OTHER_PARKING = Location(latitude=43.46, longitude=-80.5001)


def direct(mode, seconds):
    return build_journey([
        create_segment(
            mode, ORIGIN, DESTINATION, DEPARTURE, seconds, distance_meters=1000,
        ),
    ], DEPARTURE)


def via_transit(
    drive=None, walk=60, departure_offset=900, parking=STATION, line="30", drive_meters=5000,
):
    clock = DEPARTURE
    segments = []
    current_location = ORIGIN

    def add(kind, end, seconds, **kwargs):
        nonlocal current_location, clock
        segment = create_segment(kind, current_location, end, clock, seconds, **kwargs)
        segments.append(segment)
        current_location, clock = segment.endLocation, segment.endTime

    if drive is not None:
        add("DRIVE", parking, drive, distance_meters=drive_meters)
        add("PARK", parking, 120)
    add("WALK", STATION, walk, distance_meters=100)
    transit_start = DEPARTURE + timedelta(seconds=departure_offset)
    add("WAIT", STATION, int((transit_start - clock).total_seconds()))
    details = TransitDetails(
        agencyName="GO", serviceName=None, routeShortName=line, vehicleType="BUS",
        boardingStop=STATION, alightingStop=DESTINATION, headsign="Toronto",
        timingBasis="SCHEDULED",
    )
    add("TRANSIT", DESTINATION, 1800, transit_details=details)
    journey = build_journey(segments, DEPARTURE)
    assert journey is not None
    return journey


def process(journeys, **constraints):
    return process_journey_results(
        journeys, TravelConstraints.model_validate(constraints), metrics=RequestMetrics()
    )


def test_returns_fastest_walk_only_and_keeps_direct_drive_options():
    slow_walk = direct("WALK", 600)
    fast_walk = direct("WALK", 480)
    drives = [direct("DRIVE", 360), direct("DRIVE", 400)]

    result = process(
        [slow_walk, *drives, fast_walk],
        driving={"limitType": "TIME", "initialLimit": 600},
    )

    assert result.journeys == [*drives, fast_walk]
    assert result.constraint_rejected_count == 0
    assert result.redundant_count == 1


def test_filter_before_choosing_fastest_drive_to_same_scheduled_rides():
    fastest_but_too_far = via_transit(drive=200, drive_meters=6000)
    slow = via_transit(drive=400, drive_meters=3000)
    fastest_eligible = via_transit(drive=300, drive_meters=3500)

    result = process(
        [fastest_but_too_far, slow, fastest_eligible],
        driving={"limitType": "DISTANCE", "initialLimit": 4},
        transit={"maxTransfers": 0},
    )

    assert result.journeys == [fastest_eligible]
    assert result.constraint_rejected_count == 1
    assert result.redundant_count == 1


def test_keeps_different_parking_locations_and_scheduled_rides():
    slow = via_transit(drive=400)
    fast = via_transit(drive=300)
    different_parking = via_transit(drive=400, parking=OTHER_PARKING)
    later_bus = via_transit(drive=400, departure_offset=960)
    different_bus = via_transit(drive=400, line="31")
    walk_to_bus = via_transit()

    result = process(
        [slow, different_parking, later_bus, different_bus, fast, walk_to_bus],
        driving={"limitType": "TIME", "initialLimit": 600},
        transit={"maxTransfers": 0},
    )

    assert {journey.id for journey in result.journeys} == {
        journey.id for journey in (fast, different_parking, later_bus, different_bus, walk_to_bus)
    }
    assert result.redundant_count == 1


def test_keeps_fastest_walking_alternative_for_the_same_rides():
    slow = via_transit(walk=180)
    fast = via_transit(walk=90)
    later = via_transit(walk=180, departure_offset=960)

    result = process([slow, later, fast], transit={"maxTransfers": 0})

    assert result.journeys == [fast, later]
    assert result.redundant_count == 1


@pytest.mark.parametrize(
    ("journey", "constraints"),
    [
        (direct("DRIVE", 100), {}),
        (direct("BIKE", 100), {"biking": {"limitType": "TIME", "finalLimit": 600}}),
        (via_transit(), {}),
        (direct("WALK", 600), {"maxWalkingSegmentMinutes": 2}),
    ],
)
def test_filters_disabled_modes_and_walking_limits(journey, constraints):
    result = process([journey], **constraints)

    assert result.journeys == []
    assert result.constraint_rejected_count == 1
    assert result.redundant_count == 0


def test_empty_search_has_no_rejections_or_journeys():
    result = process([])
    assert result.journeys == []
    assert result.constraint_rejected_count == result.redundant_count == 0



def test_pipeline_removes_exact_duplicates_and_ranks_without_a_result_cap():
    slow = direct("DRIVE", 450)
    duplicated = direct("DRIVE", 300)
    fastest = direct("DRIVE", 180)

    result = process(
        [slow, duplicated, fastest, duplicated.model_copy(update={"id": "another-id"})],
        driving={"limitType": "TIME", "initialLimit": 600},
    )

    assert [journey.totalDurationSeconds for journey in result.journeys] == [180, 300, 450]
    assert result.redundant_count == 1



def test_equally_fast_walk_variants_keep_the_same_winner_in_any_input_order():
    one = direct("WALK", 300)
    two = one.model_copy(update={
        "id": "another-walk",
        "segments": [one.segments[0].model_copy(update={"encodedPolyline": "another-geometry"})],
    })

    forward = process([one, two])
    assert len(forward.journeys) == 1
    assert process([two, one]).journeys == forward.journeys
