import pytest

from app.models.planning import NO_LIMIT, TravelConstraints
from app.models.routing import TravelMode
from app.services.scenario_generator import (
    eligible_baseline_modes,
    eligible_movement_modes,
)


WALK = TravelMode.WALK
DRIVE = TravelMode.DRIVE
BIKE = TravelMode.BICYCLE
TRANSIT = TravelMode.TRANSIT


@pytest.mark.parametrize("walking_limit", [None, 0])
def test_walking_is_always_explored(walking_limit):
    constraints = TravelConstraints(maxWalkingSegmentMinutes=walking_limit)

    assert eligible_movement_modes(constraints, initial=True) == (WALK,)
    assert eligible_movement_modes(constraints, initial=False) == (WALK,)
    assert eligible_baseline_modes(constraints) == (WALK,)


def test_zero_transfers_still_enables_ordinary_transit():
    constraints = TravelConstraints.model_validate({"transit": {"maxTransfers": 0}})

    assert eligible_baseline_modes(constraints) == (WALK, TRANSIT)


def test_initial_drive_and_final_bike_are_independent():
    constraints = TravelConstraints.model_validate({
        "driving": {"limitType": "TIME", "maxInitialSeconds": 600, "maxFinalSeconds": 0},
        "biking": {"limitType": "DISTANCE", "maxFinalKm": NO_LIMIT},
    })

    assert eligible_movement_modes(constraints, initial=True) == (WALK, DRIVE)
    assert eligible_movement_modes(constraints, initial=False) == (WALK, BIKE)
    assert eligible_baseline_modes(constraints) == (WALK, DRIVE)


def test_initial_bike_and_final_drive_are_independent():
    constraints = TravelConstraints.model_validate({
        "biking": {"limitType": "TIME", "maxInitialSeconds": NO_LIMIT},
        "driving": {"limitType": "DISTANCE", "maxInitialKm": 0, "maxFinalKm": 3},
    })

    assert eligible_movement_modes(constraints, initial=True) == (WALK, BIKE)
    assert eligible_movement_modes(constraints, initial=False) == (WALK, DRIVE)
    assert eligible_baseline_modes(constraints) == (WALK, BIKE)


def test_all_modes_enabled():
    constraints = TravelConstraints.model_validate({
        "driving": {"limitType": "DISTANCE", "maxInitialKm": NO_LIMIT, "maxFinalKm": 5},
        "biking": {"limitType": "TIME", "maxInitialSeconds": 300, "maxFinalSeconds": NO_LIMIT},
        "transit": {"maxTransfers": 2},
    })

    assert eligible_movement_modes(constraints, initial=True) == (WALK, DRIVE, BIKE)
    assert eligible_movement_modes(constraints, initial=False) == (WALK, DRIVE, BIKE)
    assert eligible_baseline_modes(constraints) == (WALK, DRIVE, BIKE, TRANSIT)
