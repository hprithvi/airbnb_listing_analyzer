import json
from datetime import datetime, timezone
from pathlib import Path

from scraper.pdp_client import (
    _config_from_request,
    _overview_number,
    default_config,
    extract_pdp_data,
    listing_gid,
    parse_calendar,
    parse_details,
    parse_listing_attributes,
)

FIXTURES = Path(__file__).parent / "fixtures"
LISTING_ID = "1719470283378787714"
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def _calendar():
    return json.loads((FIXTURES / f"calendar_{LISTING_ID}.json").read_text())


def _pdp():
    return extract_pdp_data((FIXTURES / f"room_{LISTING_ID}.html").read_text())


def test_listing_gid_matches_airbnb_relay_id():
    assert listing_gid(LISTING_ID) == "RGVtYW5kU3RheUxpc3Rpbmc6MTcxOTQ3MDI4MzM3ODc4NzcxNA=="


def test_parse_calendar_rows():
    rows = parse_calendar(_calendar(), LISTING_ID, "2026-12-21T12:00:00+00:00")
    assert len(rows) == 62
    assert rows[0] == {
        "listing_id": LISTING_ID,
        "date": "2026-12-01",
        "status": "blocked",
        "price": None,
        "scraped_at": "2026-12-21T12:00:00+00:00",
    }
    assert rows[-1]["date"] == "2027-01-31"
    assert {r["status"] for r in rows} == {"available", "blocked"}


def test_parse_calendar_handles_empty_or_error_payload():
    assert parse_calendar({}, LISTING_ID, "t") == []
    assert parse_calendar({"data": {"node": None}, "errors": [{"message": "x"}]}, LISTING_ID, "t") == []


def test_extract_pdp_data_missing_tag():
    assert extract_pdp_data("<html></html>") == {}


def test_parse_details():
    d = parse_details(_pdp(), LISTING_ID, now=NOW)
    assert d["listing_id"] == LISTING_ID
    assert d["review_count"] == 35
    assert d["review_score"] == 5
    assert d["superhost"] == 1
    assert d["host_since"] == "2026-07"
    assert d["property_type"] == "Entire rental unit"
    amenities = json.loads(d["amenities"])
    assert "Hairdryer" in amenities
    assert len(amenities) == 53
    assert d["description"].startswith('"Welcome to Casa Luna')
    assert "<br" not in d["description"]


def test_parse_details_empty_payload():
    d = parse_details({}, LISTING_ID, now=NOW)
    assert d["review_count"] == 0
    assert d["review_score"] is None
    assert d["superhost"] == 0
    assert d["amenities"] == "[]"


def test_parse_listing_attributes():
    a = parse_listing_attributes(_pdp())
    assert a == {
        "room_type": "ENTIRE_HOME",
        "bedrooms": 1,
        "bathrooms": 1.0,
        "max_guests": 4,
        "neighbourhood": "Khobra Vaddo, North Goa",
        "lat": 15.5495,
        "lon": 73.7632,
    }


def test_overview_number_variants():
    assert _overview_number(["1.5 shared bathrooms"], "bathroom") == 1.5
    assert _overview_number(["2 bedrooms"], "bedroom") == 2
    assert _overview_number(["Studio"], "bedroom") is None


def test_parse_listing_attributes_studio():
    data = {"data": {"node": {"pdpPresentation": {"overview": {"items": ["2 guests", "Studio", "1 bed", "1 bathroom"]}}}}}
    assert parse_listing_attributes(data)["bedrooms"] == 0


def test_config_from_request_captures_hash_and_key():
    config = default_config()
    url = "https://www.airbnb.co.in/api/v3/StaysPdpAtomicAvailabilityCalendarV2Query/" + "a" * 64 + "?x=1"
    _config_from_request(url, {"x-airbnb-api-key": "k"}, config)
    assert config == {"api_key": "k", "calendar_hash": "a" * 64}


def test_config_from_request_ignores_other_calls():
    config = default_config()
    _config_from_request("https://www.airbnb.co.in/api/v3/Header/" + "b" * 64, {"x-airbnb-api-key": "k"}, config)
    assert config == default_config()
