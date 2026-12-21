from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from db.database import fetch_all, insert_booking_event

# Airbnb calendar dates are local to the listing; all supported cities are in India.
_LOCAL_TZ = timezone(timedelta(hours=5, minutes=30))


def _get_listing_ids(city: str) -> list[str]:
    rows = fetch_all("SELECT id FROM listings WHERE city = %s", (city,))
    return [r["id"] for r in rows]


def _local_date(scraped_at: str) -> date:
    dt = datetime.fromisoformat(scraped_at)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_LOCAL_TZ).date()


def detect_events(rows: list[dict]) -> list[tuple[str, str, str]]:
    """Return (date, event_type, detected_at) for status flips between consecutive snapshots.

    A flip only counts if the calendar date was still in the future when the later
    snapshot was taken. Past and same-day dates always show as unavailable, so a flip
    on them is the date passing, not a booking.
    """
    by_date: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        by_date.setdefault(row["date"], []).append((row["scraped_at"], row["status"]))

    events = []
    for cal_date, snapshots in by_date.items():
        snapshots.sort(key=lambda s: s[0])
        for (_, prev_status), (curr_at, curr_status) in zip(snapshots, snapshots[1:]):
            if prev_status == curr_status:
                continue
            if date.fromisoformat(cal_date) <= _local_date(curr_at):
                continue
            event_type = "booked" if curr_status == "blocked" else "cancelled"
            events.append((cal_date, event_type, curr_at))
    return events


def _diff_listing(listing_id: str) -> int:
    rows = fetch_all(
        "SELECT date, status, scraped_at FROM calendar_snapshots WHERE listing_id = %s",
        (listing_id,),
    )
    events = detect_events(rows)
    for cal_date, event_type, detected_at in events:
        insert_booking_event(listing_id, cal_date, event_type, detected_at)
    return len(events)


def run_diff_for_city(city: str) -> int:
    listing_ids = _get_listing_ids(city)
    total_events = 0
    for lid in listing_ids:
        total_events += _diff_listing(lid)
    print(f"[diff] {city}: {total_events} status flips found across {len(listing_ids)} listings")
    return total_events
