"""Sleep tracking tools for Huckleberry MCP server.

Timer State Machine
-------------------
Sleep sessions follow this state machine: IDLE -> RUNNING <-> PAUSED -> COMPLETED/CANCELLED

Valid operations by state:
- start_sleep: IDLE -> RUNNING (fails if a session is already active, unless
  start_time is given, in which case the active session's start is moved)
- pause_sleep: RUNNING -> PAUSED (fails if not running)
- resume_sleep: PAUSED -> RUNNING (fails if not paused)
- complete_sleep: RUNNING/PAUSED -> saved to history (fails if no active session)
- cancel_sleep: RUNNING/PAUSED -> discarded (fails if no active session)

Only one sleep session can be active per child at a time.
"""

from datetime import timedelta
from typing import Any, Dict, List, Optional

from huckleberry_api.firebase_types import FirebaseSleepDetails

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import (
    parse_iso_datetime,
    resolve_date_range,
    resolve_time,
    seconds_to_minutes,
    timestamp_to_local_iso,
)
from .children import validate_child_uid
from .timers import get_sleep_timer, require_state, timer_state


async def log_sleep(
    child_uid: str,
    start_time: str,
    end_time: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Directly log a completed sleep session without using the timer.

    Useful for retroactive logging or importing sleep data. Does not require
    an active timer session.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Sleep start time in ISO format (e.g., "2026-01-30T14:30:00" or "2026-01-30T14:30:00Z").
                    Times without an offset are interpreted in the user's timezone.
        end_time: Sleep end time in ISO format (optional if duration_minutes provided)
        duration_minutes: Sleep duration in minutes (optional if end_time provided)
        notes: Optional notes to attach to the sleep entry

    Returns:
        Dict with keys:
        - success (bool): True if sleep was logged
        - message (str): Human-readable confirmation
        - start_time (str): Logged start time in local ISO format
        - end_time (str): Logged end time in local ISO format
        - duration_minutes (int): Total sleep duration in minutes

    Raises:
        ValueError: If neither end_time nor duration_minutes is provided, if both are
                    provided, or if the end is not after the start
        Exception: When API fails
    """
    try:
        if end_time is None and duration_minutes is None:
            raise ValueError("Either end_time or duration_minutes must be provided")
        if end_time is not None and duration_minutes is not None:
            raise ValueError("Provide either end_time or duration_minutes, not both")

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()

        start_dt = parse_iso_datetime(start_time, tz)
        if duration_minutes is not None:
            if duration_minutes <= 0:
                raise ValueError("duration_minutes must be positive")
            end_dt = start_dt + timedelta(minutes=duration_minutes)
        else:
            end_dt = parse_iso_datetime(end_time, tz)
            if end_dt <= start_dt:
                raise ValueError("end_time must be after start_time")

        details = FirebaseSleepDetails(notes=notes) if notes else None
        await api.log_sleep(child_uid, start_time=start_dt, end_time=end_dt, details=details)

        return {
            "success": True,
            "message": f"Sleep logged for child {child_uid}",
            "start_time": timestamp_to_local_iso(start_dt.timestamp(), tz),
            "end_time": timestamp_to_local_iso(end_dt.timestamp(), tz),
            "duration_minutes": int((end_dt - start_dt).total_seconds() // 60),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log sleep: {str(e)}")


async def start_sleep(child_uid: str, start_time: Optional[str] = None) -> Dict[str, Any]:
    """
    Begin a sleep tracking session.

    Starts the sleep timer for the specified child. Only one sleep session
    can be active per child at a time. If a session is already active and
    start_time is given, the active session's start time is corrected instead.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Optional time the child fell asleep in ISO format. Defaults to now.

    Returns:
        Dict with keys:
        - success (bool): True if session started (or its start was adjusted)
        - message (str): Human-readable confirmation
        - timestamp (str): Session start time in local ISO format

    Raises:
        ValueError: If child_uid or start_time is invalid
        Exception: If a sleep session is already active (and no start_time given), or API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None

        state = timer_state(await get_sleep_timer(api, child_uid))
        if state != "idle" and start_dt is None:
            raise Exception(f"A sleep session is already {state} for child {child_uid}")

        await api.start_sleep(child_uid, start_time=start_dt)

        effective = start_dt or resolve_time(None, tz)
        verb = "start time adjusted" if state != "idle" else "started"
        return {
            "success": True,
            "message": f"Sleep tracking {verb} for child {child_uid}",
            "timestamp": timestamp_to_local_iso(effective.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to start sleep session: {str(e)}")


async def pause_sleep(child_uid: str) -> Dict[str, Any]:
    """
    Pause an active sleep tracking session.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if session paused
        - message (str): Human-readable confirmation
        - timestamp (str): Pause time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no active (running) sleep session exists, or API fails

    Precondition:
        A sleep session must be active and running (started via start_sleep, not paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_sleep_timer(api, child_uid), ("running",), "sleep", "pause sleep")

        await api.pause_sleep(child_uid)

        return {
            "success": True,
            "message": f"Sleep tracking paused for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to pause sleep session: {str(e)}")


async def resume_sleep(child_uid: str) -> Dict[str, Any]:
    """
    Resume a paused sleep tracking session.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if session resumed
        - message (str): Human-readable confirmation
        - timestamp (str): Resume time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no paused sleep session exists, or API fails

    Precondition:
        A sleep session must be paused (via pause_sleep).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_sleep_timer(api, child_uid), ("paused",), "sleep", "resume sleep")

        await api.resume_sleep(child_uid)

        return {
            "success": True,
            "message": f"Sleep tracking resumed for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to resume sleep session: {str(e)}")


async def complete_sleep(
    child_uid: str,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Complete and save a sleep tracking session.

    Ends the active sleep session and saves it to the child's sleep history.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Optional corrected start time in ISO format (defaults to the timer's start)
        end_time: Optional corrected end time in ISO format (defaults to the pause time
                  if paused, otherwise now)

    Returns:
        Dict with keys:
        - success (bool): True if session completed and saved
        - message (str): Human-readable confirmation
        - timestamp (str): Completion time in local ISO format

    Raises:
        ValueError: If child_uid or a time is invalid, or end_time precedes start_time
        Exception: If no active sleep session exists (running or paused), or API fails

    Precondition:
        A sleep session must be active (running or paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None
        end_dt = parse_iso_datetime(end_time, tz) if end_time else None

        require_state(await get_sleep_timer(api, child_uid), ("running", "paused"), "sleep", "complete sleep")

        await api.complete_sleep(child_uid, start_time=start_dt, end_time=end_dt)

        return {
            "success": True,
            "message": f"Sleep tracking completed and saved for child {child_uid}",
            "timestamp": resolve_time(None, tz).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to complete sleep session: {str(e)}")


async def cancel_sleep(child_uid: str) -> Dict[str, Any]:
    """
    Cancel and discard a sleep tracking session.

    Ends the active sleep session without saving it. The session data is discarded.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if session cancelled
        - message (str): Human-readable confirmation
        - timestamp (str): Cancellation time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no active sleep session exists (running or paused), or API fails

    Precondition:
        A sleep session must be active (running or paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_sleep_timer(api, child_uid), ("running", "paused"), "sleep", "cancel sleep")

        await api.cancel_sleep(child_uid)

        return {
            "success": True,
            "message": f"Sleep tracking cancelled for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to cancel sleep session: {str(e)}")


async def get_sleep_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Get sleep history for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 7 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now

    Returns:
        List of dicts sorted by start time, each containing:
        - start_time (str): Sleep start time in local ISO format
        - end_time (str): Sleep end time in local ISO format
        - duration_minutes (int): Total sleep duration in minutes
        - notes (str | None): Notes if recorded

    Raises:
        ValueError: If a date is malformed
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=7)

        intervals = await api.list_sleep_intervals(child_uid, range_start, range_end)

        result = []
        for interval in sorted(intervals, key=lambda i: float(i.start)):
            duration = float(interval.duration or 0)
            result.append({
                "start_time": timestamp_to_local_iso(interval.start, tz),
                "end_time": timestamp_to_local_iso(float(interval.start) + duration, tz),
                "duration_minutes": seconds_to_minutes(duration),
                "notes": interval.details.notes if interval.details else None,
            })

        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get sleep history: {str(e)}")


def register_sleep_tools(mcp):
    """Register sleep tracking tools with FastMCP instance."""
    mcp.tool()(log_sleep)
    mcp.tool()(start_sleep)
    mcp.tool()(pause_sleep)
    mcp.tool()(resume_sleep)
    mcp.tool()(complete_sleep)
    mcp.tool()(cancel_sleep)
    mcp.tool()(get_sleep_history)
