from analysis.snapshot_diff import detect_events

DAY1 = "2026-12-20T20:30:00+00:00"  # 2026-12-21 02:00 IST
DAY2 = "2026-12-21T20:30:00+00:00"  # 2026-12-22 02:00 IST


def snap(date, status, scraped_at):
    return {"date": date, "status": status, "scraped_at": scraped_at}


def test_future_available_to_blocked_is_booking():
    rows = [snap("2026-12-30", "available", DAY1), snap("2026-12-30", "blocked", DAY2)]
    assert detect_events(rows) == [("2026-12-30", "booked", DAY2)]


def test_future_blocked_to_available_is_cancellation():
    rows = [snap("2026-12-30", "blocked", DAY1), snap("2026-12-30", "available", DAY2)]
    assert detect_events(rows) == [("2026-12-30", "cancelled", DAY2)]


def test_date_that_passed_between_snapshots_is_ignored():
    rows = [snap("2026-12-21", "available", DAY1), snap("2026-12-21", "blocked", DAY2)]
    assert detect_events(rows) == []


def test_same_day_flip_is_ignored():
    rows = [snap("2026-12-22", "available", DAY1), snap("2026-12-22", "blocked", DAY2)]
    assert detect_events(rows) == []


def test_scrape_time_uses_india_date_not_utc():
    late_utc = "2026-12-21T19:00:00+00:00"  # already 2026-12-22 00:30 in IST
    rows = [snap("2026-12-22", "available", DAY1), snap("2026-12-22", "blocked", late_utc)]
    assert detect_events(rows) == []


def test_unchanged_status_gives_no_event():
    rows = [snap("2026-12-30", "blocked", DAY1), snap("2026-12-30", "blocked", DAY2)]
    assert detect_events(rows) == []


def test_single_snapshot_gives_no_event():
    assert detect_events([snap("2026-12-30", "blocked", DAY1)]) == []


def test_unsorted_input_is_ordered_by_scrape_time():
    rows = [snap("2026-12-30", "blocked", DAY2), snap("2026-12-30", "available", DAY1)]
    assert detect_events(rows) == [("2026-12-30", "booked", DAY2)]


def test_booking_then_cancellation_gives_both_events():
    day3 = "2026-12-22T20:30:00+00:00"
    rows = [
        snap("2026-12-30", "available", DAY1),
        snap("2026-12-30", "blocked", DAY2),
        snap("2026-12-30", "available", day3),
    ]
    assert detect_events(rows) == [
        ("2026-12-30", "booked", DAY2),
        ("2026-12-30", "cancelled", day3),
    ]


def test_naive_timestamp_is_treated_as_utc():
    rows = [snap("2026-12-30", "available", "2026-12-20T20:30:00"),
            snap("2026-12-30", "blocked", "2026-12-21T20:30:00")]
    assert detect_events(rows) == [("2026-12-30", "booked", "2026-12-21T20:30:00")]
