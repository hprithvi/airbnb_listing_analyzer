from __future__ import annotations

import httpx

from db.database import fetch_all, insert_raw_response, upsert_listing_details
from scraper.pdp_client import extract_pdp_data, fetch_room_html, parse_details
from scraper.rate_limiter import AsyncRateLimiter


async def scrape_listing_details(
    listing_id: str,
    rate_limiter: AsyncRateLimiter,
    client: httpx.AsyncClient,
) -> bool:
    async with rate_limiter.throttle():
        try:
            resp = await fetch_room_html(client, listing_id)
        except httpx.RequestError as exc:
            print(f"  [detail] Network error for {listing_id}: {exc}")
            return False

    insert_raw_response(listing_id, "room_page", resp.status_code, resp.text)

    if resp.status_code != 200:
        print(f"  [detail] HTTP {resp.status_code} for {listing_id}")
        return False

    data = extract_pdp_data(resp.text)
    if not data:
        print(f"  [detail] No PDP data in room page for {listing_id}")
        return False

    upsert_listing_details(parse_details(data, listing_id))
    return True


async def scrape_city_details(city: str) -> int:
    rows = fetch_all(
        "SELECT id FROM listings WHERE city = %s ORDER BY last_seen_at DESC",
        (city,),
    )
    listing_ids = [r["id"] for r in rows]
    print(f"  Fetching details for {len(listing_ids)} listings in {city}")

    rate_limiter = AsyncRateLimiter(concurrency=1, min_delay=3.0, max_delay=5.0)
    success = 0
    async with httpx.AsyncClient() as client:
        for i, lid in enumerate(listing_ids, 1):
            ok = await scrape_listing_details(lid, rate_limiter, client)
            if ok:
                success += 1
            if i % 10 == 0:
                print(f"  Progress: {i}/{len(listing_ids)} ({success} OK)")
    return success
