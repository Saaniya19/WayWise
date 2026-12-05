import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.models.common import Location
from app.models.routing import TravelMode
from app.services.journey_alternatives import (
    compose_journey_alternatives,
)
from app.services.route_request_cache import RouteRequestCache

logging.getLogger("app.services.journey_composer").setLevel(logging.DEBUG)
logging.basicConfig(level=logging.INFO)

origin = Location(
    name="University of Waterloo",
    latitude=43.4723,
    longitude=-80.5449,
)

parking = Location(
    name="Kitchener GO Parking",
    latitude=43.4550,
    longitude=-80.4790,
)

boarding = Location(
    name="Kitchener GO Station",
    latitude=43.4555,
    longitude=-80.4785,
)

destination = Location(
    name="CN Tower",
    latitude=43.6426,
    longitude=-79.3871,
)

departure_time = datetime.now(timezone.utc) + timedelta(minutes=5)

async def main():
    # Keep the original standalone exploration budget during the async migration.
    cache = RouteRequestCache()

    async def fetch_routes(origin, destination, mode, departure_time):
        return await asyncio.to_thread(cache.get_routes, origin, destination, mode, departure_time)

    journeys = await compose_journey_alternatives(
        origin=origin,
        destination=destination,
        parking_location=parking,
        boarding_location=boarding,
        departure_time=departure_time,
        access_mode=TravelMode.DRIVE,
        requires_parking=True,
        fetch_routes=fetch_routes,
    )

    print(f"Generated {len(journeys)} feasible journeys")
    for index, journey in enumerate(journeys, start=1):
        print(f"\nJourney {index}")
        print(journey.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
