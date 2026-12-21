from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from db.database import fetch_all, fetch_one, insert_calendar_snapshots, insert_raw_response
from scraper.pdp_client import (
    calendar_errors,
    default_config,
    discover_pdp_config,
    fetch_calendar_json,
    parse_calendar,
)
from scraper.rate_limiter import AsyncRateLimiter

_SKIP_IF_SCRAPED_WITHIN_HOURS = 20


def _was_recently_scraped(listing_id: str) -> bool:
    row = fetch_one(
        "SELECT MAX(scraped_at) as last FROM calendar_snapshots WHERE listing_id = %s",
        (listing_id,),
    )
    if not row or not row["last"]:
        return False
    last_dt = datetime.fromisoformat(row["last"])
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=_SKIP_IF_SCRAPED_WITHIN_HOURS)
    return last_dt > cutoff


async def _load_config(listing_id: str, rate_limiter: AsyncRateLimiter) -> dict:
    async with rate_limiter.throttle():
        try:
            return await discover_pdp_config(listing_id)
        except Exception as exc:
            print(f"  [calendar] Config discovery failed, using defaults: {exc}")
            return default_config()


async def _fetch_calendar(
    listing_id: str,
    rate_limiter: AsyncRateLimiter,
    client: httpx.AsyncClient,
    config: dict,
) -> int:
    if _was_recently_scraped(listing_id):
        return 0

    async with rate_limiter.throttle():
        try:
            resp = await fetch_calendar_json(client, listing_id, config)
        except httpx.RequestError as exc:
            print(f"  [calendar] Network error for {listing_id}: {exc}")
            return 0

    insert_raw_response(listing_id, "calendar_graphql", resp.status_code, resp.text)

    if resp.status_code != 200:
        print(f"  [calendar] HTTP {resp.status_code} for {listing_id}")
        return 0

    data = resp.json()
    errors = calendar_errors(data)
    if errors:
        print(f"  [calendar] GraphQL errors for {listing_id}: {errors}")

    rows = parse_calendar(data, listing_id, datetime.now(timezone.utc).isoformat())
    insert_calendar_snapshots([(r["listing_id"], r["date"], r["status"], r["price"], r["scraped_at"]) for r in rows])
    return len(rows)


async def scrape_city_calendar(city: str) -> int:
    rows = fetch_all(
        "SELECT id FROM listings WHERE city = %s ORDER BY last_seen_at DESC",
        (city,),
    )
    listing_ids = [r["id"] for r in rows]
    print(f"  Scraping calendar for {len(listing_ids)} listings in {city}")
    if not listing_ids:
        return 0

    rate_limiter = AsyncRateLimiter(concurrency=1, min_delay=3.0, max_delay=5.0)
    config = await _load_config(listing_ids[0], rate_limiter)
    total_days = 0
    scraped_listings = 0

    async with httpx.AsyncClient() as client:
        for i, lid in enumerate(listing_ids, 1):
            days = await _fetch_calendar(lid, rate_limiter, client, config)
            if days > 0:
                scraped_listings += 1
                total_days += days
            if i % 10 == 0:
                print(f"  Progress: {i}/{len(listing_ids)} ({scraped_listings} scraped, {total_days} day-rows)")

    print(f"  Calendar scrape done: {scraped_listings} listings, {total_days} day-rows inserted")
    return total_days
