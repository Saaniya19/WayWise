import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core.metrics import RequestMetrics
from app.models.candidates import TransitStation
from app.models.common import Location
from app.models.routing import TravelMode
from app.services import google_routes_client, route_request_cache
from app.services.google_routes_client import GoogleRoutesError
from app.services.route_request_cache import RouteRequestCache


ORIGIN = Location(latitude=43.47, longitude=-80.54)
DESTINATION = Location(latitude=43.46, longitude=-80.48)
DEPARTURE = datetime.now(timezone.utc) + timedelta(days=1)
STATIONS = [
    TransitStation(id="one", name="One", location=ORIGIN),
    TransitStation(id="two", name="Two", location=DESTINATION),
]


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")


@asynccontextmanager
async def planning_cache(handler, metrics, seconds=2):
    async with RouteRequestCache.for_planning(
        deadline=asyncio.get_running_loop().time() + seconds,
        metrics=metrics,
        transport=httpx.MockTransport(handler),
    ) as cache:
        yield cache


def test_joined_request_survives_one_waiter_cancelling_and_caches_empty_result():
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        metrics = RequestMetrics()

        async def respond(request):
            started.set()
            await release.wait()
            return httpx.Response(200, json={"routes": []})

        async with planning_cache(respond, metrics) as cache:
            first = asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK))
            await started.wait()
            second = asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK))
            await asyncio.sleep(0)

            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first

            release.set()
            assert (await second).routes == []
            assert (await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)).routes == []

        assert metrics.snapshot()["counters"] == {
            "route_cache_misses": 1,
            "google_requests": 1,
            "route_in_flight_joins": 1,
            "route_cache_hits": 1,
        }

    asyncio.run(run())


def test_cache_key_uses_coordinates_mode_and_applicable_departure():
    async def run():
        metrics = RequestMetrics()

        def respond(request):
            return httpx.Response(200, json={"routes": []})

        async with planning_cache(respond, metrics) as cache:
            await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.TRANSIT, DEPARTURE)
            await cache.get_routes_async(
                ORIGIN, DESTINATION, TravelMode.TRANSIT,
                DEPARTURE.astimezone(timezone(timedelta(hours=-5))),
            )
            await cache.get_routes_async(
                ORIGIN, DESTINATION, TravelMode.TRANSIT, DEPARTURE + timedelta(minutes=1)
            )
            await cache.get_routes_async(DESTINATION, ORIGIN, TravelMode.TRANSIT, DEPARTURE)
            await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK, DEPARTURE)
            await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)

        assert metrics.snapshot()["counters"]["google_requests"] == 4
        assert metrics.snapshot()["counters"]["route_cache_hits"] == 2

    asyncio.run(run())


def test_failed_response_is_neither_cached_nor_retried_automatically():
    async def run():
        metrics = RequestMetrics()
        statuses = iter([503, 200])

        def respond(request):
            return httpx.Response(next(statuses), json={"routes": []})

        async with planning_cache(respond, metrics) as cache:
            with pytest.raises(GoogleRoutesError, match="request failed"):
                await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)
            assert metrics.snapshot()["counters"]["google_requests"] == 1

            result = await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)
            assert result.routes == []
        assert metrics.snapshot()["counters"]["google_requests"] == 2

    asyncio.run(run())


def test_matrix_batches_share_slots_and_client_with_compute_routes(monkeypatch):
    monkeypatch.setattr(route_request_cache, "MAX_CONCURRENT_ROUTE_REQUESTS", 2)
    monkeypatch.setattr(google_routes_client, "ROUTE_MATRIX_MAX_ELEMENTS", 1)

    async def run():
        active = 0
        peak = 0
        full = asyncio.Event()
        release = asyncio.Event()
        requests = []
        metrics = RequestMetrics()

        async def respond(request):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            requests.append(request.url.path)
            if active == 2:
                full.set()
            try:
                await release.wait()
                if request.url.path.endswith("computeRouteMatrix"):
                    return httpx.Response(200, json=[{"condition": "ROUTE_NOT_FOUND"}])
                return httpx.Response(200, json={"routes": []})
            finally:
                active -= 1

        async with planning_cache(respond, metrics) as cache:
            jobs = [
                asyncio.create_task(cache.get_route_matrix_async(
                    ORIGIN, STATIONS, "ACCESS", TravelMode.DRIVE
                )),
                asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)),
                asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.DRIVE)),
            ]
            await full.wait()
            assert len(requests) == 2
            assert any(path.endswith("computeRouteMatrix") for path in requests)
            assert any(path.endswith("computeRoutes") for path in requests)
            release.set()
            matrix, *_ = await asyncio.gather(*jobs)

        assert peak == 2
        assert len(matrix) == 2
        assert metrics.snapshot()["counters"]["google_requests"] == 4

    asyncio.run(run())


def test_deadline_aborts_active_request_and_prevents_queued_requests(monkeypatch):
    monkeypatch.setattr(route_request_cache, "MAX_CONCURRENT_ROUTE_REQUESTS", 1)

    async def run():
        started = asyncio.Event()
        aborted = asyncio.Event()
        metrics = RequestMetrics()

        async def respond(request):
            started.set()
            try:
                await asyncio.Future()
            finally:
                aborted.set()

        async with planning_cache(respond, metrics, seconds=0.1) as cache:
            first = asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK))
            await started.wait()
            second = asyncio.create_task(cache.get_route_matrix_async(
                ORIGIN, STATIONS, "ACCESS", TravelMode.DRIVE
            ))
            failures = await asyncio.gather(first, second, return_exceptions=True)

        assert all(isinstance(error, TimeoutError) for error in failures)
        assert aborted.is_set()
        assert metrics.snapshot()["counters"]["google_requests"] == 1

    asyncio.run(run())


def test_cache_exit_drains_route_and_matrix_before_closing_http_client():
    async def run():
        both_started = asyncio.Event()
        events = []
        metrics = RequestMetrics()

        async def respond(request):
            events.append("started")
            if events.count("started") == 2:
                both_started.set()
            try:
                await asyncio.Future()
            finally:
                events.append("cancelled")

        class RecordingTransport(httpx.MockTransport):
            async def aclose(self):
                events.append("closed")
                await super().aclose()

        async with RouteRequestCache.for_planning(
            deadline=asyncio.get_running_loop().time() + 2,
            metrics=metrics,
            transport=RecordingTransport(respond),
        ) as cache:
            route = asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK))
            matrix = asyncio.create_task(cache.get_route_matrix_async(
                ORIGIN, STATIONS, "ACCESS", TravelMode.DRIVE
            ))
            await both_started.wait()

        for waiter in (route, matrix):
            with pytest.raises(asyncio.CancelledError):
                await waiter
        assert events == ["started", "started", "cancelled", "cancelled", "closed"]

        with pytest.raises(RuntimeError, match="active planning cache"):
            await cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK)

    asyncio.run(run())


def test_driving_departure_that_expires_in_http_queue_uses_current_traffic(monkeypatch):
    monkeypatch.setattr(route_request_cache, "MAX_CONCURRENT_ROUTE_REQUESTS", 1)
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    departure = now + timedelta(seconds=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(google_routes_client, "datetime", Clock)

    async def run():
        nonlocal now
        started = asyncio.Event()
        release = asyncio.Event()

        async def respond(request):
            body = json.loads(request.content)
            if body["travelMode"] == "WALK":
                started.set()
                await release.wait()
            else:
                assert "departureTime" not in body
            return httpx.Response(200, json={"routes": []})

        async with planning_cache(respond, RequestMetrics()) as cache:
            walk = asyncio.create_task(cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.WALK))
            await started.wait()
            drive = asyncio.create_task(
                cache.get_routes_async(ORIGIN, DESTINATION, TravelMode.DRIVE, departure)
            )
            # Let the driving request reach the occupied HTTP slot before moving the clock.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            now += timedelta(seconds=2)
            release.set()
            await asyncio.gather(walk, drive)

    asyncio.run(run())
