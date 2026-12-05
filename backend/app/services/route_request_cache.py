import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, TypeVar

import httpx
from anyio import CancelScope, fail_after

from app.config import MAX_CONCURRENT_ROUTE_REQUESTS
from app.core.metrics import RequestMetrics
from app.models.candidates import CandidateEnd, TransferCandidateDistance, TransitStation
from app.models.common import Location
from app.models.routing import Coordinates, RouteResult, TravelMode
from app.services.exploration_budget import ExplorationBudget
from app.services.google_routes_client import get_route_matrix_async, get_routes, get_routes_async


RouteRequestKey = tuple[
    float,
    float,
    float,
    float,
    TravelMode,
    datetime | None,
]


T = TypeVar("T")


class RouteRequestCache:
    """Cache route requests within a single journey planning request."""

    def __init__(self, budget: ExplorationBudget | None = None):
        self.budget = budget if budget is not None else ExplorationBudget()
        self._cache: dict[RouteRequestKey, RouteResult] = {}
        self._client: httpx.AsyncClient | None = None
        self._in_flight: dict[RouteRequestKey, asyncio.Task[RouteResult]] = {}
        self._pending: set[asyncio.Task[Any]] = set()

    @classmethod
    @asynccontextmanager
    async def for_planning(
        cls,
        *,
        deadline: float,
        metrics: RequestMetrics,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> AsyncIterator["RouteRequestCache"]:
        """Own routing resources until all outbound work has been drained.

        The deadline is an absolute time from the running event loop's clock.
        """
        cache = cls()
        cache._deadline = deadline
        cache._metrics = metrics
        cache._slots = asyncio.Semaphore(MAX_CONCURRENT_ROUTE_REQUESTS)
        client = httpx.AsyncClient(transport=transport)
        cache._client = client

        try:
            yield cache
        finally:
            cache._client = None
            # Shield cleanup if the request itself was cancelled.
            with CancelScope(shield=True):
                pending = tuple(cache._pending)
                for task in pending:
                    task.cancel()

                await asyncio.gather(*pending, return_exceptions=True)
                await client.aclose()

    def _remaining_time(self) -> float:
        remaining = self._deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError("Planning deadline reached")
        return remaining

    def _active_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("Async routing requires an active planning cache")

        self._remaining_time()
        return self._client

    @asynccontextmanager
    async def _request_slot(self) -> AsyncIterator[None]:
        # The same deadline covers queueing for a slot and waiting on Google.
        with fail_after(self._remaining_time()):
            async with self._slots:
                self._active_client()
                self._metrics.increment("google_requests")
                yield

    def _start_request(self, request: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        task = asyncio.create_task(request)
        self._pending.add(task)
        task.add_done_callback(self._request_done)
        return task

    def _request_done(self, task: asyncio.Task[Any]) -> None:
        self._pending.discard(task)
        # Every consumer may have cancelled while the shared request was running.
        if not task.cancelled():
            task.exception()

    @staticmethod
    def _make_key(
        origin: Coordinates,
        destination: Coordinates,
        mode: TravelMode,
        departure_time: datetime | None,
    ) -> RouteRequestKey:

        if departure_time is not None:
            if departure_time.utcoffset() is None:
                raise ValueError(
                    "departure_time must be timezone-aware"
                )

            departure_time = departure_time.astimezone(timezone.utc)

        return (
            origin.latitude,
            origin.longitude,
            destination.latitude,
            destination.longitude,
            mode,
            departure_time,
        )

    def get_routes(
        self,
        origin: Coordinates,
        destination: Coordinates,
        mode: TravelMode,
        departure_time: datetime | None = None,
    ) -> RouteResult | None:

        key = self._make_key(
            origin,
            destination,
            mode,
            departure_time,
        )

        # Reuse previously retrieved routes.
        if key in self._cache:
            return self._cache[key]

        # Only consume budget for new route requests.
        if not self.budget.try_consume_route_request():
            return None

        result = get_routes(
            origin=origin,
            destination=destination,
            mode=mode,
            departure_time=departure_time,
        )

        # Cache results even when no routes were found.
        self._cache[key] = result

        return result

    async def get_routes_async(
        self,
        origin: Coordinates,
        destination: Coordinates,
        mode: TravelMode,
        departure_time: datetime | None = None,
    ) -> RouteResult:
        client = self._active_client()
        applicable_departure = (
            departure_time if mode in (TravelMode.DRIVE, TravelMode.TRANSIT) else None
        )
        key = self._make_key(origin, destination, mode, applicable_departure)

        if key in self._cache:
            self._metrics.increment("route_cache_hits")
            return self._cache[key]

        task = self._in_flight.get(key)
        if task is None:
            self._metrics.increment("route_cache_misses")
            task = self._start_request(self._fetch_routes(client, key, origin, destination))
            self._in_flight[key] = task
        else:
            self._metrics.increment("route_in_flight_joins")

        # Cancelling one scenario must not cancel another scenario's lookup.
        return await asyncio.shield(task)

    async def _fetch_routes(
        self,
        client: httpx.AsyncClient,
        key: RouteRequestKey,
        origin: Coordinates,
        destination: Coordinates,
    ) -> RouteResult:
        mode, departure_time = key[-2:]
        try:
            result = await get_routes_async(
                client, origin, destination, mode, departure_time,
                request_slot=self._request_slot,
            )
            self._cache[key] = result
            return result
        finally:
            self._in_flight.pop(key, None)

    async def get_route_matrix_async(
        self,
        point: Location,
        stations: list[TransitStation],
        end: CandidateEnd,
        mode: TravelMode,
    ) -> list[TransferCandidateDistance]:
        """Fetch Matrix batches through the same HTTP slots as Compute Routes."""
        client = self._active_client()
        return await self._start_request(get_route_matrix_async(
            client, point, stations, end, mode, request_slot=self._request_slot
        ))
