"""Check live BookMyShow access from the current host, without sending alerts."""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.sources.base import SourceError, WatchSpec
from app.sources.bookmyshow import BookMyShowAdapter


async def check(city: str, movie_id: str | None) -> int:
    proxy = settings.bookmyshow_proxy_url.get_secret_value()
    print("BookMyShow connection:", "configured proxy" if proxy else "direct from this host")
    adapter = BookMyShowAdapter(
        min_interval=settings.source_min_interval_seconds, proxy_url=proxy,
    )
    try:
        # Probe the live endpoint explicitly: the bundled directory is useful in
        # the UI, but must never make this connectivity check report a false pass.
        await adapter._get("/api/explore/v1/discover/regions")
        cities = await adapter.list_cities()
        print("Live cities:", len(cities))
        _, movies = await adapter.list_movies(city)
        print("Movies:", len(movies))
        venues = await adapter.list_venues(city)
        print("Theatres:", len(venues))
        if movie_id:
            snapshot = await adapter.fetch_shows(WatchSpec(
                city_code=city, movie_query=movie_id, movie_id=movie_id, stop_when_open=True,
            ))
            print("Movie status:", snapshot.movie_status, "Shows:", len(snapshot.shows))
        print("PASS: live BookMyShow requests succeeded on this network.")
        return 0
    except SourceError as error:
        print("FAIL:", error)
        return 1
    finally:
        await adapter.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", default="MUMBAI", help="BookMyShow region code, e.g. MUMBAI or TIRU")
    parser.add_argument("--movie-id", help="Also check a movie's booking API (ET code)")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(check(args.city, args.movie_id)))
