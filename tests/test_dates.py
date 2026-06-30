from datetime import date

from meetingops_agent.analyzer import _normalize_due
from meetingops_agent.dates import anchor_due, parse_base_date, time_in_tz, today_in_tz

# 2026-06-19 is a Friday (weekday 4).
FRIDAY = date(2026, 6, 19)
SATURDAY = date(2026, 6, 20)


def test_anchor_relative_offsets():
    assert anchor_due("Today", FRIDAY) == "2026-06-19"
    assert anchor_due("EOD", FRIDAY) == "2026-06-19"
    assert anchor_due("End of day", FRIDAY) == "2026-06-19"
    assert anchor_due("Tomorrow", FRIDAY) == "2026-06-20"
    assert anchor_due("Day after tomorrow", FRIDAY) == "2026-06-21"


def test_anchor_weekday_is_strict_next():
    # Monday after a Friday base.
    assert anchor_due("Monday", FRIDAY) == "2026-06-22"
    # Same weekday as base means *next* week's occurrence, not today.
    assert anchor_due("Friday", FRIDAY) == "2026-06-26"


def test_anchor_this_and_next_week():
    assert anchor_due("This week", FRIDAY) == "2026-06-19"  # base's Friday
    # When base is past Friday (Saturday), "this week" stays at base.
    assert anchor_due("This week", SATURDAY) == "2026-06-20"
    assert anchor_due("Next week", FRIDAY) == "2026-06-26"


def test_anchor_none_and_garbage():
    assert anchor_due("Not specified", FRIDAY) is None
    assert anchor_due("", FRIDAY) is None
    assert anchor_due(None, FRIDAY) is None
    assert anchor_due("whenever you can", FRIDAY) is None
    # No base date -> cannot anchor.
    assert anchor_due("Tomorrow", None) is None


def test_anchor_literal_date_passthrough():
    assert anchor_due("2026-07-01", FRIDAY) == "2026-07-01"


def test_hinglish_label_handoff_from_analyzer():
    # The analyzer normalizes Hinglish to English labels; dates anchors them.
    assert anchor_due(_normalize_due("kal"), FRIDAY) == "2026-06-20"  # Tomorrow
    assert anchor_due(_normalize_due("somvar"), FRIDAY) == "2026-06-22"  # Monday
    assert anchor_due(_normalize_due("is hafte"), FRIDAY) == "2026-06-19"  # This week


def test_parse_base_date_formats():
    assert parse_base_date("2026-06-19 11:20 UTC") == date(2026, 6, 19)
    assert parse_base_date("2026-06-19") == date(2026, 6, 19)
    assert parse_base_date(None) is None
    assert parse_base_date("garbage") is None
    # Epoch milliseconds.
    assert parse_base_date("1750291200000") is not None


def test_time_in_tz_is_tz_aware():
    t = time_in_tz("09:30", "Asia/Kolkata")
    assert (t.hour, t.minute) == (9, 30)
    assert t.tzinfo is not None


def test_today_in_tz_returns_a_date():
    assert isinstance(today_in_tz("Asia/Kolkata"), date)
