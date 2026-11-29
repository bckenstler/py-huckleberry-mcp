"""Shared utility functions for Huckleberry MCP server."""

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Sequence, TypeVar, cast

Choice = TypeVar("Choice", bound=str)


def iso_to_timestamp(iso_date: str, user_timezone: tzinfo | None = None) -> int:
    """Convert ISO date string (YYYY-MM-DD) to Unix timestamp.

    Args:
        iso_date: Date string in YYYY-MM-DD format
        user_timezone: If provided, interprets date as midnight in this timezone.
                       Otherwise defaults to UTC.

    Returns:
        Unix timestamp in seconds
    """
    dt = datetime.fromisoformat(iso_date)
    dt = dt.replace(tzinfo=user_timezone if user_timezone is not None else timezone.utc)
    return int(dt.timestamp())


def iso_datetime_to_timestamp(iso_datetime: str, user_timezone: tzinfo | None = None) -> int:
    """Convert ISO datetime string to Unix timestamp (seconds).

    Args:
        iso_datetime: ISO datetime string (e.g., "2026-01-25T08:15:00" or "2026-01-25T08:15:00Z")
        user_timezone: If provided and iso_datetime has no timezone, interprets the
                       datetime as being in this timezone.

    Returns:
        Unix timestamp in seconds
    """
    return int(parse_iso_datetime(iso_datetime, user_timezone).timestamp())


def parse_iso_datetime(iso_datetime: str, user_timezone: tzinfo | None = None) -> datetime:
    """Parse an ISO datetime string into a timezone-aware datetime.

    Naive datetimes are interpreted in ``user_timezone`` (or UTC if not given).

    Raises:
        ValueError: If the string is not a valid ISO datetime.
    """
    try:
        dt = datetime.fromisoformat(iso_datetime.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError) as e:
        raise ValueError(
            f"Invalid datetime '{iso_datetime}'. Use ISO format, e.g. 2026-01-30T14:30:00"
        ) from e

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=user_timezone if user_timezone is not None else timezone.utc)
    return dt


def resolve_time(iso_datetime: str | None, user_timezone: tzinfo | None = None) -> datetime:
    """Parse an optional ISO datetime, defaulting to now."""
    if iso_datetime:
        return parse_iso_datetime(iso_datetime, user_timezone)
    return datetime.now(user_timezone if user_timezone is not None else timezone.utc)


def resolve_date_range(
    start_date: str | None,
    end_date: str | None,
    user_timezone: tzinfo | None,
    default_days: int,
) -> tuple[datetime, datetime]:
    """Turn optional YYYY-MM-DD bounds into an aware [start, end) datetime range.

    ``end_date`` is inclusive: the range runs through the end of that day.
    Defaults: start = now - default_days, end = now.

    Raises:
        ValueError: If a date is malformed or the range is empty.
    """
    tz = user_timezone if user_timezone is not None else timezone.utc
    now = datetime.now(tz)

    def _parse_date(value: str, name: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError as e:
            raise ValueError(f"Invalid {name} '{value}'. Use YYYY-MM-DD format.") from e
        return parsed.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=tz)

    start = _parse_date(start_date, "start_date") if start_date else now - timedelta(days=default_days)
    end = _parse_date(end_date, "end_date") + timedelta(days=1) if end_date else now

    if end <= start:
        raise ValueError("end_date must not be before start_date")
    return start, end


def timestamp_to_local_iso(timestamp: float, user_timezone: tzinfo | None = None) -> str:
    """Convert Unix timestamp to ISO string in user's local timezone.

    Args:
        timestamp: Unix timestamp in seconds
        user_timezone: If provided, the returned ISO string will be in this timezone.

    Returns:
        ISO datetime string in user's local timezone (or UTC if no timezone provided)
    """
    dt = datetime.fromtimestamp(float(timestamp), tz=timezone.utc)
    if user_timezone:
        dt = dt.astimezone(user_timezone)
    return dt.isoformat()


def ms_to_local_iso(timestamp_ms: float | None, user_timezone: tzinfo | None = None) -> str | None:
    """Convert a millisecond Unix timestamp to local ISO string (None passes through)."""
    if timestamp_ms is None:
        return None
    return timestamp_to_local_iso(float(timestamp_ms) / 1000, user_timezone)


def seconds_to_minutes(seconds: float | int | None) -> int:
    """Convert a duration in seconds to whole minutes (None -> 0)."""
    if not seconds:
        return 0
    return int(float(seconds) // 60)


def require_choice(value: str, choices: Sequence[Choice], name: str) -> Choice:
    """Return value narrowed to the choices' type; raise ValueError if it isn't one of them."""
    if value not in choices:
        raise ValueError(f"Invalid {name} '{value}'. Must be one of: {', '.join(choices)}")
    return cast(Choice, value)


def optional_choice(value: str | None, choices: Sequence[Choice], name: str) -> Choice | None:
    """Like require_choice, but None or "" mean 'not provided'."""
    if not value:
        return None
    return require_choice(value, choices, name)
