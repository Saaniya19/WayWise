
import pytest

from app.models.candidates import TransferCandidate, TransitStation
from app.models.common import Location
from app.models.planning import NO_LIMIT, TravelConstraints
from app.models.routing import TravelMode
from app.services.scenario_generator import (
    TransitScenario,
    generate_transit_scenarios,
)


WALK = TravelMode.WALK
DRIVE = TravelMode.DRIVE
BIKE = TravelMode.BICYCLE
TRANSIT = TravelMode.TRANSIT


@pytest.mark.parametrize("walking_limit", [None, 0])
def test_walking_is_always_explored(walking_limit):
    constraints = TravelConstraints(maxWalkingSegmentMinutes=walking_limit)

    assert constraints.access_modes == (WALK,)
    assert constraints.egress_modes == (WALK,)
    assert constraints.direct_search_modes == (WALK,)


def test_zero_transfers_still_enables_ordinary_transit():
    constraints = TravelConstraints.model_validate({
        "transit": {"maxTransfers": 0}
    })

    assert constraints.direct_search_modes == (WALK, TRANSIT)


def test_initial_drive_and_final_bike_are_independent():
    constraints = TravelConstraints.model_validate({
        "driving": {
            "limitType": "TIME",
            "initialLimit": 600,
            "finalLimit": 0,
        },
        "biking": {
            "limitType": "DISTANCE",
            "finalLimit": NO_LIMIT,
        },
    })

    assert constraints.access_modes == (WALK, DRIVE)
    assert constraints.egress_modes == (WALK, BIKE)
    assert constraints.direct_search_modes == (WALK, DRIVE)


def test_initial_bike_and_final_drive_are_independent():
    constraints = TravelConstraints.model_validate({
        "biking": {
            "limitType": "TIME",
            "initialLimit": NO_LIMIT,
        },
        "driving": {
            "limitType": "DISTANCE",
            "initialLimit": 0,
            "finalLimit": 3,
        },
    })

    assert constraints.access_modes == (WALK, BIKE)
    assert constraints.egress_modes == (WALK, DRIVE)
    assert constraints.direct_search_modes == (WALK, BIKE)


def test_all_modes_enabled():
    constraints = TravelConstraints.model_validate({
        "driving": {
            "limitType": "DISTANCE",
            "initialLimit": NO_LIMIT,
            "finalLimit": 5,
        },
        "biking": {
            "limitType": "TIME",
            "initialLimit": 300,
            "finalLimit": NO_LIMIT,
        },
        "transit": {"maxTransfers": 2},
    })

    assert constraints.access_modes == (WALK, DRIVE, BIKE)
    assert constraints.egress_modes == (WALK, DRIVE, BIKE)
    assert constraints.direct_search_modes == (WALK, DRIVE, BIKE, TRANSIT)


def make_candidate(station_id, end, mode, duration=60):
    return TransferCandidate(
        station=TransitStation(
            id=station_id,
            name=station_id,
            location=Location(latitude=43.5, longitude=-79.5),
        ),
        end=end,
        accessMode=mode,
        durationSeconds=duration,
    )


@pytest.fixture
def transfer_constraints():
    return TravelConstraints.model_validate({
        "driving": {
            "limitType": "TIME",
            "initialLimit": 600,
        },
        "biking": {
            "limitType": "DISTANCE",
            "finalLimit": 4,
        },
        "transit": {"maxTransfers": 2},
    })


def test_scenarios_interleave_one_sided_and_combined_mode_pairs(
    transfer_constraints,
):
    # Deliberately pass longer durations first to verify that the candidate
    # service's priority is kept, even if it differs from duration order.
    drive_a = make_candidate("a", "ACCESS", DRIVE, duration=120)
    drive_b = make_candidate("b", "ACCESS", DRIVE)
    bike_c = make_candidate("c", "EGRESS", BIKE, duration=120)
    bike_d = make_candidate("d", "EGRESS", BIKE)

    scenarios = generate_transit_scenarios(
        transfer_constraints,
        initial_candidates=[drive_a, drive_b],
        final_candidates=[bike_c, bike_d],
    )

    assert scenarios == [
        TransitScenario(final_candidate=bike_c),
        TransitScenario(initial_candidate=drive_a),
        TransitScenario(drive_a, bike_c),
        TransitScenario(final_candidate=bike_d),
        TransitScenario(initial_candidate=drive_b),
        TransitScenario(drive_a, bike_d),
        TransitScenario(drive_b, bike_c),
        TransitScenario(drive_b, bike_d),
    ]


def test_scenarios_keep_first_candidate_per_side_mode_and_station(
    transfer_constraints,
):
    drive = make_candidate("a", "ACCESS", DRIVE)
    duplicate_drive = make_candidate("a", "ACCESS", DRIVE, duration=10)
    bike = make_candidate("a", "EGRESS", BIKE)

    scenarios = generate_transit_scenarios(
        transfer_constraints,
        initial_candidates=[drive, duplicate_drive],
        final_candidates=[bike, bike],
    )

    assert scenarios == [
        TransitScenario(final_candidate=bike),
        TransitScenario(initial_candidate=drive),
        TransitScenario(drive, bike),
    ]


def test_scenarios_skip_ineligible_modes_and_wrong_ends(
    transfer_constraints,
):
    drive = make_candidate("a", "ACCESS", DRIVE)

    assert generate_transit_scenarios(
        transfer_constraints,
        initial_candidates=[
            drive,
            make_candidate("b", "ACCESS", BIKE),
            make_candidate("c", "EGRESS", DRIVE),
            make_candidate("d", "ACCESS", WALK),
        ],
        final_candidates=[make_candidate("e", "EGRESS", DRIVE)],
    ) == [TransitScenario(initial_candidate=drive)]


def test_no_transfer_scenarios_without_transit(transfer_constraints):
    constraints = transfer_constraints.model_copy(
        update={"transit": None}
    )

    assert generate_transit_scenarios(
        constraints,
        initial_candidates=[make_candidate("a", "ACCESS", DRIVE)],
        final_candidates=[make_candidate("b", "EGRESS", BIKE)],
    ) == []


def test_no_transfer_scenarios_without_candidates(transfer_constraints):
    assert generate_transit_scenarios(
        transfer_constraints,
        initial_candidates=[],
        final_candidates=[],
    ) == []
