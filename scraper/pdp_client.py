from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone

import httpx

from scraper.rate_limiter import random_user_agent

_BASE = "https://www.airbnb.co.in"
_LOCALE = "en-IN"
_CURRENCY = "INR"
_CALENDAR_OP = "StaysPdpAtomicAvailabilityCalendarV2Query"
_MONTHS_TO_FETCH = 6

# Fallbacks, last seen on the live site 2026-12-21. Persisted-query hashes rotate,
# so discover_pdp_config() captures fresh values from a real room-page load.
DEFAULT_API_KEY = "d306zoyjsyarp7ifhu67rjxn52tv0t20"
DEFAULT_CALENDAR_HASH = "5243dc1d86e9862e69b2dde8ca0dbe7ae8e19134baa8d9272064cb5e183d93bd"

_DEFERRED_RE = re.compile(
    r'<script id="data-deferred-state-0"[^>]*type="application/json"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_HASH_RE = re.compile(rf"/api/v3/{_CALENDAR_OP}/([0-9a-f]{{64}})")


def default_config() -> dict:
    return {"api_key": DEFAULT_API_KEY, "calendar_hash": DEFAULT_CALENDAR_HASH}


def listing_gid(listing_id: str) -> str:
    return base64.b64encode(f"DemandStayListing:{listing_id}".encode()).decode()


def room_url(listing_id: str) -> str:
    return f"{_BASE}/rooms/{listing_id}"


def _config_from_request(url: str, headers: dict, config: dict) -> None:
    m = _HASH_RE.search(url)
    if not m:
        return
    config["calendar_hash"] = m.group(1)
    if headers.get("x-airbnb-api-key"):
        config["api_key"] = headers["x-airbnb-api-key"]


async def discover_pdp_config(listing_id: str) -> dict:
    from playwright.async_api import async_playwright

    config = default_config()
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True, args=["--disable-blink-features=AutomationControlled"]
        )
        context = await browser.new_context(user_agent=random_user_agent(), locale=_LOCALE)
        await context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        )
        page = await context.new_page()
        page.on("request", lambda req: _config_from_request(req.url, req.headers, config))
        try:
            await page.goto(room_url(listing_id), wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(8000)
        finally:
            await browser.close()
    return config


def _calendar_params(listing_id: str, calendar_hash: str, now: datetime) -> dict:
    variables = {
        "listingId": listing_gid(listing_id),
        "input": {
            "month": now.month,
            "year": now.year,
            "count": _MONTHS_TO_FETCH,
            "returnPropertyLevelCalendarIfApplicable": False,
        },
    }
    extensions = {"persistedQuery": {"version": 1, "sha256Hash": calendar_hash}}
    return {
        "operationName": _CALENDAR_OP,
        "locale": _LOCALE,
        "currency": _CURRENCY,
        "variables": json.dumps(variables, separators=(",", ":")),
        "extensions": json.dumps(extensions, separators=(",", ":")),
    }


def _api_headers(api_key: str, listing_id: str) -> dict:
    return {
        "x-airbnb-api-key": api_key,
        "User-Agent": random_user_agent(),
        "Accept": "application/json",
        "content-type": "application/json",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": room_url(listing_id),
    }


async def fetch_calendar_json(
    client: httpx.AsyncClient, listing_id: str, config: dict
) -> httpx.Response:
    url = f"{_BASE}/api/v3/{_CALENDAR_OP}/{config['calendar_hash']}"
    params = _calendar_params(listing_id, config["calendar_hash"], datetime.now(timezone.utc))
    headers = _api_headers(config["api_key"], listing_id)
    return await client.get(url, params=params, headers=headers, timeout=30)


def parse_calendar(data: dict, listing_id: str, scraped_at: str) -> list[dict]:
    calendar = (((data.get("data") or {}).get("node") or {}).get("pdpAvailabilityCalendar")) or {}
    rows = []
    for month in calendar.get("calendarMonths") or []:
        for day in month.get("days") or []:
            rows.append({
                "listing_id": listing_id,
                "date": day.get("calendarDate"),
                "status": "available" if day.get("available") else "blocked",
                "price": None,
                "scraped_at": scraped_at,
            })
    return rows


def calendar_errors(data: dict) -> list[str]:
    return [e.get("message", str(e)) for e in data.get("errors") or []]


async def fetch_room_html(client: httpx.AsyncClient, listing_id: str) -> httpx.Response:
    headers = {
        "User-Agent": random_user_agent(),
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-IN,en;q=0.9",
    }
    return await client.get(room_url(listing_id), headers=headers, timeout=30, follow_redirects=True)


def extract_pdp_data(html: str) -> dict:
    m = _DEFERRED_RE.search(html)
    if not m:
        return {}
    try:
        niobe = json.loads(m.group(1)).get("niobeClientData") or []
    except json.JSONDecodeError:
        return {}
    for key, value in niobe:
        if key.startswith("StaysPdpSections"):
            return value
    return {}


def _node(data: dict) -> dict:
    return ((data.get("data") or {}).get("node")) or {}


def _present_amenities(presentation: dict) -> list[str]:
    groups = (presentation.get("amenities") or {}).get("seeAllAmenitiesGroups") or []
    return [a["title"] for g in groups for a in g.get("amenities") or [] if a.get("available")]


def _host_since(time_as_host: dict | None, now: datetime) -> str | None:
    if not time_as_host:
        return None
    months = now.year * 12 + now.month - 1 - (time_as_host.get("years") or 0) * 12 - (time_as_host.get("months") or 0)
    return f"{months // 12:04d}-{months % 12 + 1:02d}"


def _plain_text(html: str | None) -> str | None:
    if not html:
        return None
    return re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", html)).strip()


def parse_details(data: dict, listing_id: str, now: datetime | None = None) -> dict:
    node = _node(data)
    presentation = node.get("pdpPresentation") or {}
    rating = (node.get("listingRatingStats") or {}).get("overallRatingStats") or {}
    passport = (presentation.get("hostInfo") or {}).get("passportData") or {}
    long_desc = ((presentation.get("descriptions") or {}).get("longDescriptionHtml") or {})
    count = rating.get("ratingCount")
    return {
        "listing_id": listing_id,
        "review_count": int(count) if count is not None else 0,
        "review_score": rating.get("ratingAverage"),
        "host_since": _host_since(passport.get("timeAsHost"), now or datetime.now(timezone.utc)),
        "superhost": 1 if passport.get("isSuperhost") else 0,
        "amenities": json.dumps(_present_amenities(presentation)),
        "property_type": (presentation.get("sharingConfig") or {}).get("propertyType") or node.get("propertyType"),
        "description": _plain_text(long_desc.get("localizedStringWithTranslationPreference")),
    }


def _overview_number(items: list[str], word: str) -> float | None:
    for item in items:
        m = re.match(rf"([\d.]+)\s+(?:\w+\s+)?{word}", item)
        if m:
            return float(m.group(1))
    return None


def parse_listing_attributes(data: dict) -> dict:
    node = _node(data)
    presentation = node.get("pdpPresentation") or {}
    items = (presentation.get("overview") or {}).get("items") or []
    coord = (node.get("location") or {}).get("coordinate") or {}
    bedrooms = _overview_number(items, "bedroom")
    if bedrooms is None and any(i.lower() == "studio" for i in items):
        bedrooms = 0
    return {
        "room_type": node.get("spaceType"),
        "bedrooms": int(bedrooms) if bedrooms is not None else None,
        "bathrooms": _overview_number(items, "bathroom"),
        "max_guests": node.get("personCapacity") or presentation.get("personCapacity"),
        "neighbourhood": (presentation.get("location") or {}).get("locationName") or presentation.get("localizedLocation"),
        "lat": coord.get("latitude"),
        "lon": coord.get("longitude"),
    }
