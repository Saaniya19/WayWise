from datetime import datetime, timedelta, timezone
import asyncio
from unittest.mock import Mock, patch

import pytest

from app.models.common import Location
from app.models.routing import (
    Route,
    RouteResult,
    Leg,
    Segment,
    TravelMode,
    TransitDetails,
    TransitStop,
)
from app.config import GOOGLE_SNAPPING_TOLERANCE_METERS
from app.services.journey_composer import (
    build_journey,
    compose_direct_journey,
    compose_multimodal_journey,
    build_access_segments,
    build_access_connector,
    requires_walking_connector,
    build_egress_segments,
)

from app.services.segment_builder import (
    create_segment,
    build_movement_segment,
    segments_are_continuous,
)

from app.services.transit_composer import (
    build_segments_from_transit_route,
)
from app.services.journey_alternatives import compose_journey_alternatives

from app.utils.geometry import merge_polylines

import polyline


DEPARTURE_TIME = datetime(
    2026, 11, 24, 8, 0, tzinfo=timezone.utc
)

ORIGIN = Location(
    name="University of Waterloo",
    latitude=43.4723,
    longitude=-80.5449,
)

PARKING = Location(
    name="Kitchener GO Parking",
    latitude=43.4550,
    longitude=-80.4790,
)

BOARDING = Location(
    name="Kitchener GO Station",
    latitude=43.4555,
    longitude=-80.4785,
)

ALIGHTING = Location(
    latitude=43.6453,
    longitude=-79.3806,
)

DESTINATION = Location(
    name="CN Tower",
    latitude=43.6426,
    longitude=-79.3871,
)


def time_at(minutes):
    return DEPARTURE_TIME + timedelta(minutes=minutes)



def build_selected_access(
    *, origin, transit_start, start_time, mode, route,
    requires_parking=True, parking_location=None, connector_route=None,
):
    """Build a selected access leg using the separate production builders."""
    segments = build_access_segments(
        origin=origin,
        transit_start=transit_start,
        start_time=start_time,
        mode=mode,
        route=route,
        requires_parking=requires_parking,
        parking_location=parking_location,
    )
    if segments is None:
        return None
    if connector_route is not None:
        return build_access_connector(
            access_segments=segments,
            transit_start=transit_start,
            connector_route=connector_route,
        )
    if mode == TravelMode.DRIVE and requires_walking_connector(
        parking_location if parking_location is not None else transit_start,
        segments[-1].endLocation,
        transit_start,
    ):
        return None
    return segments


def run_composer(driving_routes, walking_routes, transit_routes, *, parking_location=PARKING):
    """Exercise the async production explorer with deterministic route results."""
    routes_by_mode = {
        TravelMode.DRIVE: driving_routes,
        TravelMode.WALK: walking_routes,
        TravelMode.TRANSIT: transit_routes,
    }
    lookup = Mock(side_effect=lambda **kwargs: RouteResult(
        routes=routes_by_mode[kwargs["mode"]]
    ))

    async def fetch_routes(origin, destination, mode, departure_time):
        return lookup(
            origin=origin, destination=destination,
            mode=mode, departure_time=departure_time,
        )

    journeys = asyncio.run(compose_journey_alternatives(
        origin=ORIGIN,
        destination=DESTINATION,
        departure_time=DEPARTURE_TIME,
        fetch_routes=fetch_routes,
        boarding_location=BOARDING,
        access_mode=TravelMode.DRIVE,
        requires_parking=True,
        parking_location=parking_location,
    ))
    return (journeys[0] if journeys else None), lookup


@pytest.mark.parametrize(
    ("time_offset_seconds", "latitude_offset", "expected"),
    [
        (0, 0, True),
        (1, 0, False),
        (-1, 0, False),
        (0, 0.00008, True),   # About 9 m.
        (0, 0.00010, True),   # About 11 m.
        (0, 0.00022, True),   # About 24.5 m.
        (0, 0.00023, False),  # About 25.6 m.
    ],
)
def test_segments_are_continuous(time_offset_seconds, latitude_offset, expected):
    first = create_segment("DRIVE", ORIGIN, BOARDING, DEPARTURE_TIME, 60)
    snapped_start = Location(
        latitude=BOARDING.latitude + latitude_offset,
        longitude=BOARDING.longitude,
    )
    route = Route(
        start_location=snapped_start,
        end_location=DESTINATION,
        duration_seconds=60,
        distance_meters=100,
    )
    second = build_movement_segment(
        route=route,
        mode=TravelMode.WALK,
        origin=BOARDING,
        destination=DESTINATION,
        start_time=first.endTime + timedelta(seconds=time_offset_seconds),
    )

    assert second is not None  # The route start is within the configured snapping tolerance.
    assert segments_are_continuous([first, second]) is expected


def test_build_journey_merges_walks_without_mutating_inputs():
    segments = [
        create_segment("WALK", ORIGIN, BOARDING, DEPARTURE_TIME, 60, 80),
        create_segment(
            "WALK", BOARDING, DESTINATION, DEPARTURE_TIME + timedelta(seconds=60), 90, 100
        ),
    ]
    original_segments = [segment.model_dump() for segment in segments]

    journey = build_journey(segments, DEPARTURE_TIME)

    assert journey is not None
    assert journey.journeyType == "WALK_ONLY"
    assert journey.departureTime == DEPARTURE_TIME
    assert journey.arrivalTime == DEPARTURE_TIME + timedelta(seconds=150)
    assert journey.totalDurationSeconds == 150
    assert journey.transferCount == 0
    (merged_walk,) = journey.segments
    assert merged_walk.startLocation == ORIGIN
    assert merged_walk.endLocation == DESTINATION
    assert merged_walk.durationSeconds == 150
    assert merged_walk.distanceMeters == 180
    assert [segment.model_dump() for segment in segments] == original_segments


@pytest.mark.parametrize("malformed_index", [0, 1])
def test_build_journey_omits_malformed_merged_geometry(malformed_index):
    segments = [
        create_segment(
            "WALK", ORIGIN, BOARDING, DEPARTURE_TIME, 60, 80,
            encoded_polyline=polyline.encode([
                (ORIGIN.latitude, ORIGIN.longitude),
                (BOARDING.latitude, BOARDING.longitude),
            ]),
        ),
        create_segment(
            "WALK", BOARDING, DESTINATION, DEPARTURE_TIME + timedelta(seconds=60), 90, 100,
            encoded_polyline=polyline.encode([
                (BOARDING.latitude, BOARDING.longitude),
                (DESTINATION.latitude, DESTINATION.longitude),
            ]),
        ),
    ]
    segments[malformed_index] = segments[malformed_index].model_copy(
        update={"encodedPolyline": "?"}
    )

    journey = build_journey(segments, DEPARTURE_TIME)

    assert journey is not None
    (walk,) = journey.segments
    assert walk.encodedPolyline is None
    assert walk.durationSeconds == 150
    assert walk.distanceMeters == 180


def test_build_journey_rejects_disconnected_walks():
    first = create_segment("WALK", ORIGIN, BOARDING, DEPARTURE_TIME, 60)
    disconnected_start = BOARDING.model_copy(
        update={"latitude": BOARDING.latitude + 0.0003}
    )
    second = create_segment(
        "WALK", disconnected_start, DESTINATION, first.endTime, 90
    )

    assert build_journey([first, second], DEPARTURE_TIME) is None


def test_build_journey_rejects_empty_segments():
    with pytest.raises(ValueError, match="A journey requires at least one segment"):
        build_journey([], DEPARTURE_TIME)


@pytest.fixture
def direct_route():
    return Route(
        start_location=ORIGIN,
        end_location=DESTINATION,
        duration_seconds=90,
        distance_meters=500,
        encoded_polyline=polyline.encode([
            (ORIGIN.latitude, ORIGIN.longitude),
            (DESTINATION.latitude, DESTINATION.longitude),
        ]),
    )


@pytest.mark.parametrize(
    ("mode", "kind", "journey_type"),
    [
        (TravelMode.WALK, "WALK", "WALK_ONLY"),
        (TravelMode.DRIVE, "DRIVE", "DRIVE_ONLY"),
        (TravelMode.BICYCLE, "BIKE", "BIKE_ONLY"),
    ],
)
def test_compose_direct_journey(direct_route, mode, kind, journey_type):
    departure = DEPARTURE_TIME.astimezone(timezone(timedelta(hours=-5))).replace(
        microsecond=500_000
    )
    direct_route.legs = [Leg(segments=[Segment(mode=mode)])]
    original_route = direct_route.model_dump()

    with patch("app.services.google_routes_client.get_routes") as get_routes:
        journey = compose_direct_journey(
            origin=ORIGIN,
            destination=DESTINATION,
            departure_time=departure,
            mode=mode,
            route=direct_route,
        )

    get_routes.assert_not_called()
    assert journey is not None
    assert journey.journeyType == journey_type
    assert journey.departureTime == DEPARTURE_TIME
    assert journey.departureTime.tzinfo is timezone.utc
    assert journey.arrivalTime == DEPARTURE_TIME + timedelta(seconds=90)
    assert journey.totalDurationSeconds == 90
    assert journey.transferCount == 0
    (segment,) = journey.segments
    assert segment.kind == kind
    assert segment.startLocation == ORIGIN
    assert segment.endLocation == DESTINATION
    assert segment.distanceMeters == 500
    assert segment.encodedPolyline == direct_route.encoded_polyline
    assert direct_route.model_dump() == original_route


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("end_location", BOARDING),
        ("duration_seconds", None),
        ("duration_seconds", -1),
        ("distance_meters", None),
        ("distance_meters", -1),
        ("legs", [Leg(segments=[Segment(mode=TravelMode.DRIVE)])]),
    ],
)
def test_compose_direct_journey_rejects_infeasible_route(direct_route, field, value):
    setattr(direct_route, field, value)
    assert compose_direct_journey(
        origin=ORIGIN,
        destination=DESTINATION,
        departure_time=DEPARTURE_TIME,
        mode=TravelMode.WALK,
        route=direct_route,
    ) is None


@pytest.mark.parametrize(
    ("mode", "departure_time", "message"),
    [
        (TravelMode.TRANSIT, DEPARTURE_TIME, "Unsupported direct journey mode"),
        (TravelMode.WALK, DEPARTURE_TIME.replace(tzinfo=None), "must be timezone-aware"),
    ],
)
def test_compose_direct_journey_rejects_invalid_caller_inputs(
    direct_route, mode, departure_time, message
):
    with pytest.raises(ValueError, match=message):
        compose_direct_journey(
            origin=ORIGIN,
            destination=DESTINATION,
            departure_time=departure_time,
            mode=mode,
            route=direct_route,
        )


@pytest.mark.parametrize(
    ("mode", "kind"),
    [(TravelMode.WALK, "WALK"), (TravelMode.BICYCLE, "BIKE")],
)
@pytest.mark.parametrize(
    ("end_offset", "expected"), [(0.00005, True), (0.0003, False)]
)
def test_compose_access_segments_uses_actual_route_end(
    direct_route, mode, kind, end_offset, expected
):
    direct_route.end_location = Location(
        latitude=BOARDING.latitude + end_offset,
        longitude=BOARDING.longitude,
    )
    with patch("app.services.google_routes_client.get_routes") as get_routes:
        segments = build_access_segments(
            origin=ORIGIN,
            transit_start=BOARDING,
            start_time=DEPARTURE_TIME,
            mode=mode,
            route=direct_route,
        )

    get_routes.assert_not_called()
    if not expected:
        assert segments is None
        return
    assert segments is not None
    (segment,) = segments
    assert segment.kind == kind
    assert segment.startLocation == ORIGIN
    assert segment.startTime == DEPARTURE_TIME
    assert segment.endLocation == direct_route.end_location
    assert segment.endTime == DEPARTURE_TIME + timedelta(seconds=90)
    assert segment.distanceMeters == 500
    assert segment.encodedPolyline == direct_route.encoded_polyline


@pytest.mark.parametrize(
    ("requires_parking", "kind", "duration"),
    [(True, "PARK", 120), (False, "DROP_OFF", 60)],
)
def test_drive_access_activity_uses_actual_endpoint(
    direct_route, requires_parking, kind, duration
):
    direct_route.end_location = Location(
        latitude=BOARDING.latitude + 0.00005,
        longitude=BOARDING.longitude,
    )
    segments = build_access_segments(
        origin=ORIGIN,
        transit_start=BOARDING,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=direct_route,
        requires_parking=requires_parking,
    )

    assert segments is not None
    drive, activity = segments
    assert drive.kind == "DRIVE"
    assert activity.kind == kind
    assert activity.startLocation == activity.endLocation == direct_route.end_location
    assert activity.startTime == drive.endTime
    assert activity.durationSeconds == duration
    assert activity.endTime == DEPARTURE_TIME + timedelta(seconds=90 + duration)
    assert activity.distanceMeters is None
    assert activity.encodedPolyline is None
    assert activity.transitDetails is None


def test_drive_access_uses_configured_parking_duration(direct_route, monkeypatch):
    monkeypatch.setattr("app.services.segment_builder.PARKING_DURATION_SECONDS", 45)
    segments = build_access_segments(
        origin=ORIGIN,
        transit_start=DESTINATION,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=direct_route,
    )

    assert segments is not None
    assert segments[-1].kind == "PARK"
    assert segments[-1].endTime == DEPARTURE_TIME + timedelta(seconds=135)


@pytest.mark.parametrize(
    ("start_offset", "end_offset", "expected"),
    [(0, 0.00005, True), (0.0003, 0, False), (0, 0.0003, False)],
)
def test_drive_access_parking_connector(
    driving_route, walking_route, start_offset, end_offset, expected
):
    walking_route.start_location = PARKING.model_copy(
        update={"latitude": PARKING.latitude + start_offset}
    )
    walking_route.end_location = BOARDING.model_copy(
        update={"latitude": BOARDING.latitude + end_offset}
    )
    segments = build_selected_access(
        origin=ORIGIN,
        transit_start=BOARDING,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=driving_route,
        parking_location=PARKING,
        connector_route=walking_route,
    )

    if not expected:
        assert segments is None
        return
    assert segments is not None
    drive, park, walk = segments
    assert (drive.kind, park.kind, walk.kind) == ("DRIVE", "PARK", "WALK")
    assert walk.startLocation == park.endLocation
    assert walk.startTime == park.endTime
    assert walk.endLocation == walking_route.end_location
    assert walk.endTime == time_at(40)


@pytest.mark.parametrize(
    ("target_offset", "actual_offset", "expected"),
    [
        (0.00005, 0.00005, True),
        (0.0003, 0.00005, False),
        (0.00005, 0.0003, False),
        (None, 0.0003, False),
    ],
)
def test_drive_access_without_connector(
    driving_route, target_offset, actual_offset, expected
):
    parking_location = (
        BOARDING.model_copy(update={"latitude": BOARDING.latitude + target_offset})
        if target_offset is not None
        else None
    )
    driving_route.end_location = BOARDING.model_copy(
        update={"latitude": BOARDING.latitude + actual_offset}
    )
    segments = build_access_segments(
        origin=ORIGIN,
        transit_start=BOARDING,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=driving_route,
        parking_location=parking_location,
    )
    assert segments is not None
    needs_connector = requires_walking_connector(
        parking_location if parking_location is not None else BOARDING,
        segments[-1].endLocation,
        BOARDING,
    )
    assert needs_connector is not expected
    assert [segment.kind for segment in segments] == ["DRIVE", "PARK"]
    assert segments[-1].endLocation == driving_route.end_location


@pytest.mark.parametrize("include_connector", [False, True])
def test_drive_access_same_coordinates(direct_route, include_connector):
    parking_location = DESTINATION.model_copy(update={"name": "Station parking"})
    connector = Route(
        start_location=DESTINATION,
        end_location=DESTINATION,
        duration_seconds=60,
        distance_meters=50,
    )
    segments = build_selected_access(
        origin=ORIGIN,
        transit_start=DESTINATION,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=direct_route,
        parking_location=parking_location,
        connector_route=connector if include_connector else None,
    )

    assert segments is not None
    assert [segment.kind for segment in segments] == (
        ["DRIVE", "PARK", "WALK"] if include_connector else ["DRIVE", "PARK"]
    )
    expected_seconds = 270 if include_connector else 210
    assert segments[-1].endTime == DEPARTURE_TIME + timedelta(seconds=expected_seconds)


@pytest.mark.parametrize(
    ("case", "distance", "expected"),
    [
        ("same_point", None, True),
        ("same_point", 0, True),
        ("different_endpoints", None, False),
        ("unrelated_snap", None, False),
        ("parking_far_from_station", None, False),
        ("same_point", 40, True),
    ],
)
def test_zero_length_connector_requires_confirmed_snap_near_parking(
    driving_route, case, distance, expected
):
    station = Location(latitude=43.455686, longitude=-80.49313)
    parking = Location(latitude=43.4555622, longitude=-80.4930501)
    snapped = Location(latitude=43.4555554, longitude=-80.4930702)
    start = end = snapped
    if case == "different_endpoints":
        end = station
    elif case == "unrelated_snap":
        start = end = station.model_copy(update={"latitude": station.latitude + 0.0002})
    elif case == "parking_far_from_station":
        parking = Location(latitude=43.454, longitude=-80.49313)
        start = end = parking

    driving_route.end_location = parking
    walking_route = Route(
        start_location=start, end_location=end,
        duration_seconds=0, distance_meters=distance,
    )
    segments = build_selected_access(
        origin=ORIGIN, transit_start=station, start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE, route=driving_route,
        parking_location=parking, connector_route=walking_route,
    )

    if expected:
        assert segments is not None
        expected_kinds = ["DRIVE", "PARK"] if distance in (None, 0) else ["DRIVE", "PARK", "WALK"]
        assert [segment.kind for segment in segments] == expected_kinds
        assert segments[1].endLocation == parking
        if distance:
            assert segments[-1].distanceMeters == distance
    else:
        assert segments is None


def test_compose_access_segments_rejects_route_to_wrong_station(direct_route):
    assert build_access_segments(
        origin=ORIGIN,
        transit_start=BOARDING,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.WALK,
        route=direct_route,
    ) is None


@pytest.mark.parametrize(
    ("mode", "kind"),
    [(TravelMode.WALK, "WALK"), (TravelMode.DRIVE, "DRIVE"), (TravelMode.BICYCLE, "BIKE")],
)
def test_post_transit_segments_start_after_trailing_walk(transit_route, mode, kind):
    transit = build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, time_at(40))
    assert transit is not None
    assert transit[-1].kind == "WALK"
    route = Route(
        start_location=DESTINATION,
        end_location=ORIGIN,
        duration_seconds=90,
        distance_meters=500,
    )

    segments = build_egress_segments(
        origin=transit[-1].endLocation,
        destination=ORIGIN,
        start_time=transit[-1].endTime,
        mode=mode,
        route=route,
    )

    assert segments is not None
    (segment,) = segments
    assert segment.kind == kind
    assert segment.startLocation == DESTINATION
    assert segment.startTime == time_at(85)
    assert segment.endLocation == ORIGIN
    assert segment.endTime == time_at(85) + timedelta(seconds=90)


def test_compose_multimodal_journey_reuses_selected_portions(
    driving_route, walking_route, transit_route
):
    access = build_selected_access(
        origin=ORIGIN, transit_start=BOARDING, start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE, route=driving_route,
        parking_location=PARKING, connector_route=walking_route,
    )
    assert access is not None
    transit = build_segments_from_transit_route(
        transit_route, access[-1].endLocation, DESTINATION, access[-1].endTime
    )
    assert transit is not None
    final = build_egress_segments(
        origin=transit[-1].endLocation, destination=ORIGIN,
        start_time=transit[-1].endTime, mode=TravelMode.BICYCLE,
        route=Route(
            start_location=DESTINATION, end_location=ORIGIN,
            duration_seconds=120, distance_meters=500,
        ),
    )
    assert final is not None
    supplied = [access, transit, final]
    before = [[segment.model_dump() for segment in portion] for portion in supplied]

    with patch("app.services.google_routes_client.get_routes") as get_routes:
        for _ in range(2):
            journey = compose_multimodal_journey(
                origin=ORIGIN, destination=ORIGIN, departure_time=DEPARTURE_TIME,
                access_segments=access, transit_segments=transit,
                post_transit_segments=final,
            )
            assert journey is not None
            assert journey.journeyType == "DRIVE_BIKE_WALK_TRANSIT"
            assert journey.arrivalTime == time_at(87)
            assert journey.totalDurationSeconds == 5220
            assert journey.transferCount == 0
            assert [segment.kind for segment in journey.segments] == [
                "DRIVE", "PARK", "WALK", "WAIT", "TRANSIT", "WALK", "BIKE"
            ]
    get_routes.assert_not_called()
    assert [[segment.model_dump() for segment in portion] for portion in supplied] == before


def test_compose_multimodal_journey_without_optional_portions(transit_route):
    transit = build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, time_at(45))
    assert transit is not None
    ride = transit[0]

    journey = compose_multimodal_journey(
        origin=BOARDING, destination=ALIGHTING, departure_time=time_at(45),
        transit_segments=[ride], post_transit_segments=[],
    )

    assert journey is not None
    assert journey.journeyType == "TRANSIT_ONLY"
    assert journey.segments == [ride]
    assert journey.totalDurationSeconds == 1800


def test_compose_multimodal_journey_revalidates_copied_wait(transit_route):
    transit = build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, time_at(40))
    assert transit is not None
    wait, ride, walk = transit
    assert wait.kind == "WAIT"
    invalid_wait = wait.model_copy(update={"encodedPolyline": "??"})

    assert compose_multimodal_journey(
        origin=BOARDING,
        destination=DESTINATION,
        departure_time=time_at(40),
        transit_segments=[invalid_wait, ride, walk],
    ) is None


@pytest.mark.parametrize(
    "problem", ["missing_ride", "drive_between_rides", "disconnected_final", "wrong_destination"]
)
def test_compose_multimodal_journey_rejects_invalid_portions(transit_route, problem):
    transit = build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, time_at(45))
    assert transit is not None
    ride, walk = transit
    destination = DESTINATION
    final = None
    if problem == "missing_ride":
        transit = [walk]
    elif problem == "drive_between_rides":
        drive = create_segment("DRIVE", ALIGHTING, ALIGHTING, ride.endTime, 60)
        next_ride = ride.model_copy(update={
            "id": "second-ride",
            "startTime": drive.endTime,
            "endTime": drive.endTime + timedelta(seconds=ride.durationSeconds),
        })
        transit = [ride, drive, next_ride]
        destination = ALIGHTING
    elif problem == "disconnected_final":
        final = [create_segment("BIKE", BOARDING, DESTINATION, walk.endTime, 60)]
    else:
        destination = ORIGIN

    assert compose_multimodal_journey(
        origin=BOARDING, destination=destination, departure_time=time_at(45),
        transit_segments=transit, post_transit_segments=final,
    ) is None


def test_transit_rejects_actual_end_outside_snapping_tolerance(transit_route):
    # Route endpoint is inside the snapping tolerance, but the actual final
    # walking endpoint is just outside it (while still close to the route end).
    threshold = GOOGLE_SNAPPING_TOLERANCE_METERS / 111_195
    transit_route.end_location = DESTINATION.model_copy(
        update={"latitude": DESTINATION.latitude + threshold - 0.00005}
    )
    transit_route.legs[0].segments[-1].end_location = DESTINATION.model_copy(
        update={"latitude": DESTINATION.latitude + threshold + 0.00005}
    )

    assert build_segments_from_transit_route(
        transit_route, BOARDING, DESTINATION, time_at(40)
    ) is None


@pytest.mark.parametrize("invalid_field", ["walk_distance", "ride_distance", "stop_count"])
def test_transit_rejects_negative_step_data(transit_route, invalid_field):
    ride, walk = transit_route.legs[0].segments
    if invalid_field == "walk_distance":
        walk.distance_meters = -1
    elif invalid_field == "ride_distance":
        ride.distance_meters = -1
    else:
        ride.transit_details.stop_count = -1

    assert build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, time_at(40)) is None


def test_transit_normalizes_ready_time_for_exact_boarding(transit_route):
    ready_time = time_at(45).astimezone(timezone(timedelta(hours=-5))).replace(
        microsecond=500_000
    )
    segments = build_segments_from_transit_route(transit_route, BOARDING, DESTINATION, ready_time)

    assert segments is not None
    assert [segment.kind for segment in segments] == ["TRANSIT", "WALK"]
    assert segments[0].startTime == time_at(45)
    assert segments[0].startTime.tzinfo is timezone.utc


def test_transit_rejects_naive_ready_time(transit_route):
    with pytest.raises(ValueError, match="start_time must be timezone-aware"):
        build_segments_from_transit_route(
            transit_route, BOARDING, DESTINATION, time_at(40).replace(tzinfo=None)
        )


def test_post_transit_segments_reject_start_gap_within_snapping_tolerance(direct_route):
    direct_route.start_location = ORIGIN.model_copy(
        update={"latitude": ORIGIN.latitude + 0.0003}
    )
    assert build_egress_segments(
        origin=ORIGIN,
        destination=DESTINATION,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.WALK,
        route=direct_route,
    ) is None


def test_post_transit_segments_reject_transit_mode(direct_route):
    with pytest.raises(ValueError, match="Unsupported post-transit mode"):
        build_egress_segments(
            origin=ORIGIN,
            destination=DESTINATION,
            start_time=DEPARTURE_TIME,
            mode=TravelMode.TRANSIT,
            route=direct_route,
        )


def test_compose_access_segments_rejects_transit_mode(direct_route):
    with pytest.raises(ValueError, match="Unsupported access mode"):
        build_access_segments(
            origin=ORIGIN,
            transit_start=DESTINATION,
            start_time=DEPARTURE_TIME,
            mode=TravelMode.TRANSIT,
            route=direct_route,
        )


@pytest.fixture
def driving_route():
    return Route(
        duration_seconds=1800,
        distance_meters=20000,
        start_location=ORIGIN,
        end_location=PARKING,
    )


@pytest.fixture
def walking_route():
    return Route(
        duration_seconds=480,
        distance_meters=600,
        start_location=PARKING,
        end_location=BOARDING,
    )


@pytest.fixture
def transit_route():
    return Route(
        duration_seconds=2700,
        distance_meters=70000,
        start_location=BOARDING,
        end_location=DESTINATION,
        legs=[
            Leg(
                segments=[
                    Segment(
                        mode=TravelMode.TRANSIT,
                        duration_seconds=1800,
                        distance_meters=69300,
                        start_location=BOARDING,
                        end_location=ALIGHTING,
                        transit_details=TransitDetails(
                            departure_stop=TransitStop(
                                name="Kitchener GO",
                                location=BOARDING,
                            ),
                            arrival_stop=TransitStop(
                                name="Union Station",
                                location=ALIGHTING,
                            ),
                            departure_time=time_at(45),
                            arrival_time=time_at(75),
                            line_name="Kitchener",
                            agency_name="GO Transit",
                            vehicle_type="TRAIN",
                            route_short_name="KI",
                            headsign="Union Station",
                            stop_count=8,
                        ),
                    ),
                    Segment(
                        mode=TravelMode.WALK,
                        duration_seconds=600,
                        distance_meters=700,
                        start_location=ALIGHTING,
                        end_location=DESTINATION,
                    ),
                ]
            )
        ],
    )


def compose_selected_drive_journey(driving_route, walking_route, transit_route):
    access = build_selected_access(
        origin=ORIGIN,
        transit_start=BOARDING,
        start_time=DEPARTURE_TIME,
        mode=TravelMode.DRIVE,
        route=driving_route,
        parking_location=PARKING,
        connector_route=walking_route,
    )
    if access is None:
        return None

    transit = build_segments_from_transit_route(
        transit_route, access[-1].endLocation, DESTINATION, access[-1].endTime
    )
    if transit is None:
        return None

    return compose_multimodal_journey(
        origin=ORIGIN,
        destination=DESTINATION,
        departure_time=DEPARTURE_TIME,
        access_segments=access,
        transit_segments=transit,
    )


def test_successful_journey(
    driving_route,
    walking_route,
    transit_route,
):
    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    assert journey.journeyType == "DRIVE_WALK_TRANSIT"

    assert [s.kind for s in journey.segments] == [
        "DRIVE",
        "PARK",
        "WALK",
        "WAIT",
        "TRANSIT",
        "WALK",
    ]

    assert journey.segments[0].startLocation == ORIGIN
    assert journey.segments[-1].endLocation == DESTINATION

    assert journey.departureTime == DEPARTURE_TIME
    assert journey.arrivalTime == time_at(85)

    assert journey.totalDurationSeconds == 5100
    assert journey.transferCount == 0


def test_drive_transit_without_walking(driving_route, transit_route):
    driving_route.end_location = BOARDING
    ride = transit_route.legs[0].segments[0]
    ride.end_location = DESTINATION
    ride.transit_details.arrival_stop.location = DESTINATION
    transit_route.legs[0].segments = [ride]

    journey, mock = run_composer(
        [driving_route], [], [transit_route], parking_location=BOARDING
    )

    assert journey is not None
    assert journey.journeyType == "DRIVE_TRANSIT"
    assert [segment.kind for segment in journey.segments] == [
        "DRIVE", "PARK", "WAIT", "TRANSIT"
    ]
    assert mock.call_count == 2


def test_transit_details_propagation(
    driving_route,
    walking_route,
    transit_route,
):
    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    transit = next(
        s for s in journey.segments
        if s.kind == "TRANSIT"
    )

    details = transit.transitDetails

    assert details is not None
    assert details.agencyName == "GO Transit"
    assert details.serviceName == "Kitchener"
    assert details.vehicleType == "TRAIN"
    assert details.routeShortName == "KI"
    assert details.headsign == "Union Station"
    assert details.stopCount == 8
    assert details.timingBasis == "SCHEDULED"


def test_parking_duration(
    driving_route,
    walking_route,
    transit_route,
):
    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    parking = journey.segments[1]

    assert parking.kind == "PARK"
    assert parking.durationSeconds == 120
    assert parking.startTime == time_at(30)
    assert parking.endTime == time_at(32)

    assert parking.startLocation == PARKING
    assert parking.endLocation == PARKING
    assert parking.distanceMeters is None


def test_waiting_duration(
    driving_route,
    walking_route,
    transit_route,
):
    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    waiting = journey.segments[3]

    assert waiting.kind == "WAIT"
    assert waiting.durationSeconds == 300
    assert waiting.startTime == time_at(40)
    assert waiting.endTime == time_at(45)
    assert waiting.distanceMeters is None


def test_merge_polylines():
    first_points = [
        (43.450, -80.480),
        (43.451, -80.481),
    ]

    second_points = [
        (43.451, -80.481),
        (43.452, -80.482),
    ]

    result = merge_polylines([
        polyline.encode(first_points),
        polyline.encode(second_points),
    ])

    assert result is not None
    assert polyline.decode(result) == [
        (43.450, -80.480),
        (43.451, -80.481),
        (43.452, -80.482),
    ]


def test_merge_polylines_missing_geometry():
    encoded = polyline.encode([(43.450, -80.480)])

    assert merge_polylines([None, encoded]) is None
    assert merge_polylines([encoded, None]) is None
    assert merge_polylines([None, None]) is None


def test_chronological_consistency(
    driving_route,
    walking_route,
    transit_route,
):
    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    for segment in journey.segments:
        assert segment.startTime.utcoffset() is not None
        assert segment.endTime.utcoffset() is not None

        assert segment.endTime >= segment.startTime

        assert segment.durationSeconds == (
            segment.endTime - segment.startTime
        ).total_seconds()

    for previous, current in zip(
        journey.segments,
        journey.segments[1:],
    ):
        assert previous.endTime == current.startTime

    assert journey.totalDurationSeconds == sum(
        segment.durationSeconds
        for segment in journey.segments
    )

    assert journey.totalDurationSeconds == (
        journey.arrivalTime - journey.departureTime
    ).total_seconds()


def test_transit_request_departure_time(
    driving_route,
    walking_route,
    transit_route,
):
    journey, mock = run_composer(
        [driving_route],
        [walking_route],
        [transit_route],
    )

    assert journey is not None

    assert mock.call_count == 3
    transit_call = next(
        call for call in mock.call_args_list
        if call.kwargs["mode"] == TravelMode.TRANSIT
    )

    # 30 minutes driving + 2 minutes parking
    # + 8 minutes walking = 40 minutes.
    assert transit_call.kwargs["departure_time"] == (
        time_at(40)
    )

    assert transit_call.kwargs["origin"] == BOARDING
    assert transit_call.kwargs["destination"] == DESTINATION


@pytest.mark.parametrize(
    "train_departure, expected_feasible",
    [
        (35, False),
        (39, False),
        (40, True),
        (41, True),
        (45, True),
    ],
)
def test_train_feasibility(
    driving_route,
    walking_route,
    transit_route,
    train_departure,
    expected_feasible,
):
    details = (
        transit_route.legs[0]
        .segments[0]
        .transit_details
    )

    details.departure_time = time_at(train_departure)
    details.arrival_time = time_at(train_departure + 30)

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    if expected_feasible:
        assert journey is not None

        transit = next(
            s for s in journey.segments
            if s.kind == "TRANSIT"
        )

        assert transit.startTime == time_at(
            train_departure
        )

        assert journey.totalDurationSeconds == (
            train_departure + 40
        ) * 60

    else:
        assert journey is None


@pytest.mark.parametrize(
    "second_departure, expected_feasible",
    [
        (74, False),
        (75, True),
        (80, True),
    ],
)
def test_intermediate_connection(
    driving_route,
    walking_route,
    transit_route,
    second_departure,
    expected_feasible,
):
    second_ride = Segment(
        mode=TravelMode.TRANSIT,
        duration_seconds=600,
        distance_meters=2000,
        start_location=ALIGHTING,
        end_location=DESTINATION,
        transit_details=TransitDetails(
            departure_stop=TransitStop(
                location=ALIGHTING,
            ),
            arrival_stop=TransitStop(
                location=DESTINATION,
            ),
            departure_time=time_at(second_departure),
            arrival_time=time_at(second_departure + 10),
            agency_name="TTC",
            vehicle_type="BUS",
        ),
    )

    # Replace the final walking segment with a bus ride.
    transit_route.legs[0].segments[1] = second_ride

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    if expected_feasible:
        assert journey is not None
        assert journey.transferCount == 1

        transit_segments = [
            s for s in journey.segments
            if s.kind == "TRANSIT"
        ]

        assert len(transit_segments) == 2

    else:
        assert journey is None


@pytest.mark.parametrize(
    "unavailable_mode",
    [
        TravelMode.DRIVE,
        TravelMode.WALK,
        TravelMode.TRANSIT,
    ],
)
def test_no_available_route(
    driving_route,
    walking_route,
    transit_route,
    unavailable_mode,
):
    journey, _ = run_composer(
        [] if unavailable_mode == TravelMode.DRIVE
        else [driving_route],

        [] if unavailable_mode == TravelMode.WALK
        else [walking_route],

        [] if unavailable_mode == TravelMode.TRANSIT
        else [transit_route],
    )

    assert journey is None


@pytest.mark.parametrize(
    "missing_field",
    [
        "duration_seconds",
        "distance_meters",
        "start_location",
        "end_location",
    ],
)
def test_missing_driving_data(
    driving_route,
    walking_route,
    transit_route,
    missing_field,
):
    setattr(driving_route, missing_field, None)

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is None


@pytest.mark.parametrize(
    "missing_field",
    [
        "departure_time",
        "arrival_time",
        "departure_stop",
        "arrival_stop",
    ],
)
def test_missing_transit_data(
    driving_route,
    walking_route,
    transit_route,
    missing_field,
):
    details = (
        transit_route.legs[0]
        .segments[0]
        .transit_details
    )

    setattr(details, missing_field, None)

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is None


def test_disconnected_driving_route(
    driving_route,
    walking_route,
    transit_route,
):
    driving_route.end_location = Location(
        latitude=44.0,
        longitude=-79.0,
    )

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is None


def test_disconnected_transit_route(
    driving_route,
    walking_route,
    transit_route,
):
    transit_route.legs[0].segments[
        1
    ].start_location = Location(
        latitude=44.0,
        longitude=-79.0,
    )

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is None


def test_merge_consecutive_walking_segments(
    driving_route,
    walking_route,
    transit_route,
):
    extra_walk = Segment(
        mode=TravelMode.WALK,
        duration_seconds=60,
        distance_meters=50,
        start_location=BOARDING,
        end_location=BOARDING,
    )

    transit_route.legs[0].segments.insert(
        0, extra_walk
    )

    journey = compose_selected_drive_journey(
        driving_route, walking_route, transit_route
    )

    assert journey is not None

    walking = journey.segments[2]

    assert walking.kind == "WALK"
    assert walking.durationSeconds == 540
    assert walking.distanceMeters == 650

    waiting = journey.segments[3]

    assert waiting.kind == "WAIT"
    assert waiting.durationSeconds == 240

    for previous, current in zip(
        journey.segments,
        journey.segments[1:],
    ):
        assert not (
            previous.kind == "WALK"
            and current.kind == "WALK"
        )

    assert journey.totalDurationSeconds == 5100


def test_alternative_transit_route(
    driving_route,
    walking_route,
    transit_route,
):
    missed_route = transit_route.model_copy(deep=True)

    missed_details = (
        missed_route.legs[0]
        .segments[0]
        .transit_details
    )

    missed_details.departure_time = time_at(35)
    missed_details.arrival_time = time_at(65)

    journey, _ = run_composer(
        [driving_route],
        [walking_route],
        [missed_route, transit_route],
    )

    assert journey is not None

    transit = next(
        s for s in journey.segments
        if s.kind == "TRANSIT"
    )

    assert transit.startTime == time_at(45)



