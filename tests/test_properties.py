"""Property-based tests for time handling and growth unit conversion."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from huckleberry_mcp.tools.growth import INCHES_PER_FOOT, _format_pounds, growth_reading
from huckleberry_mcp.utils import (
    parse_iso_datetime,
    resolve_date_range,
    seconds_to_minutes,
    timestamp_to_local_iso,
)

ZONES = st.sampled_from(
    ["America/New_York", "America/Los_Angeles", "Europe/London", "Asia/Kolkata", "Australia/Lord_Howe", "UTC"]
)
# Whole seconds within 2020-2035 (covers many DST transitions)
TIMESTAMPS = st.integers(min_value=1577836800, max_value=2082758400)
DATES = st.dates(min_value=datetime(2020, 1, 1).date(), max_value=datetime(2035, 12, 31).date())


@given(ts=TIMESTAMPS, zone=ZONES)
def test_local_iso_round_trips_to_the_same_instant(ts, zone):
    tz = ZoneInfo(zone)
    iso = timestamp_to_local_iso(ts, tz)
    assert parse_iso_datetime(iso, tz).timestamp() == ts


@given(ts=TIMESTAMPS, zone=ZONES, other=ZONES)
def test_explicit_offsets_override_the_user_timezone(ts, zone, other):
    iso = datetime.fromtimestamp(ts, tz=ZoneInfo(zone)).isoformat()
    assert parse_iso_datetime(iso, ZoneInfo(other)).timestamp() == ts


@given(ts=TIMESTAMPS)
def test_z_suffix_means_utc(ts):
    iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert parse_iso_datetime(iso, ZoneInfo("America/New_York")).timestamp() == ts


@given(start=DATES, days=st.integers(min_value=0, max_value=60), zone=ZONES)
def test_date_range_covers_whole_local_days_inclusive(start, days, zone):
    tz = ZoneInfo(zone)
    end = start + timedelta(days=days)
    range_start, range_end = resolve_date_range(start.isoformat(), end.isoformat(), tz, default_days=7)

    # Starts at local midnight of start_date, ends at local midnight after end_date
    assert range_start.date() == start and (range_start.hour, range_start.minute) == (0, 0)
    assert range_end.date() == end + timedelta(days=1) and (range_end.hour, range_end.minute) == (0, 0)
    # Every instant on the end date is inside the range, even across DST changes
    last_moment_of_end_date = datetime.combine(end, datetime.max.time(), tzinfo=tz)
    assert range_start.timestamp() <= last_moment_of_end_date.timestamp() < range_end.timestamp()
    # Length is the number of local days, give or take DST shifts (max 1h each way)
    hours = (range_end.timestamp() - range_start.timestamp()) / 3600
    assert abs(hours - 24 * (days + 1)) <= 1


@given(seconds=st.floats(min_value=0, max_value=10**7, allow_nan=False))
def test_seconds_to_minutes_floors(seconds):
    minutes = seconds_to_minutes(seconds)
    assert minutes * 60 <= seconds < (minutes + 1) * 60


@given(inches=st.floats(min_value=10, max_value=60, allow_nan=False))
def test_imperial_height_round_trips_through_app_feet(inches):
    """log_growth stores inches / 12 under 'ft.in'; readings convert back to inches."""
    stored = SimpleNamespace(
        weight=None, weightUnits=None, height=inches / INCHES_PER_FOOT, heightUnits="ft.in",
        head=None, headUnits=None,
    )
    reading = growth_reading(stored)
    assert reading["height_units"] == "in"
    assert abs(reading["height"] - inches) < 0.01


@settings(max_examples=300)
@given(pounds=st.integers(min_value=1, max_value=60), ounces=st.integers(min_value=0, max_value=15))
def test_pounds_display_matches_app_encoding(pounds, ounces):
    """The app stores 6 lb 3 oz as 6.1875; the display must recover lb and oz exactly."""
    assert _format_pounds(pounds + ounces / 16) == f"{pounds} lb {ounces} oz"


@given(value=st.floats(min_value=0.5, max_value=80, allow_nan=False))
def test_pounds_display_never_shows_16_ounces(value):
    text = _format_pounds(value)
    ounces = float(text.split(" lb ")[1].removesuffix(" oz"))
    assert 0 <= ounces < 16
