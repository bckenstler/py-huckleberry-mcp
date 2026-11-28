"""Activity tracking tools (bath, tummy time, story time, ...) for Huckleberry MCP server.

Activities: bath, tummyTime, storyTime, screenTime, skinToSkin, outdoorPlay,
indoorPlay, brushTeeth. Only one activity timer can be active at a time;
use switch_activity to change which activity the running timer tracks.
"""

from typing import Any, Dict, List, Optional

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import (
    parse_iso_datetime,
    resolve_date_range,
    resolve_time,
    seconds_to_minutes,
    timestamp_to_local_iso,
)
from .children import validate_child_uid
from .timers import (
    ACTIVITY_MODES,
    ensure_tracker_document,
    get_activity_timers,
    require_state,
    timer_state,
)

_MODE_LOOKUP = {m.casefold(): m for m in ACTIVITY_MODES}


def normalize_activity(activity: str) -> str:
    """Accept 'tummyTime', 'tummy time', 'tummy_time', 'Tummy-Time' etc."""
    key = "".join(ch for ch in (activity or "") if ch.isalnum()).casefold()
    if key not in _MODE_LOOKUP:
        raise ValueError(
            f"Invalid activity '{activity}'. Must be one of: {', '.join(ACTIVITY_MODES)}"
        )
    return _MODE_LOOKUP[key]


async def _active_activity(api, child_uid: str):
    """Return (mode, timer) for the active activity timer, or (None, None)."""
    for mode, timer in (await get_activity_timers(api, child_uid)).items():
        if timer_state(timer) != "idle":
            return mode, timer
    return None, None


async def log_activity(
    child_uid: str,
    activity: str,
    start_time: Optional[str] = None,
    duration_minutes: Optional[float] = None,
    end_time: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a completed activity without using the timer.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: One of "bath", "tummyTime", "storyTime", "screenTime", "skinToSkin",
                  "outdoorPlay", "indoorPlay", "brushTeeth" (spaces/underscores are ok)
        start_time: Start time in ISO format. Defaults to now.
        duration_minutes: Optional duration in minutes (alternative to end_time)
        end_time: Optional end time in ISO format (alternative to duration_minutes)
        notes: Optional notes

    Returns:
        Dict with keys:
        - success (bool), message (str)
        - activity (str): Normalized activity name
        - start_time (str): Local ISO start time
        - duration_minutes (int | None)

    Raises:
        ValueError: If activity is invalid, both end_time and duration_minutes are given,
                    or end_time is before start_time
        Exception: If a timer for the same activity is running or paused, or API fails
    """
    try:
        mode = normalize_activity(activity)
        if end_time is not None and duration_minutes is not None:
            raise ValueError("Provide either end_time or duration_minutes, not both")
        if duration_minutes is not None and duration_minutes < 0:
            raise ValueError("duration_minutes must not be negative")

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = resolve_time(start_time, tz)

        # The library's log_activity resets that activity's live timer, which would
        # silently discard a session in progress.
        if timer_state((await get_activity_timers(api, child_uid)).get(mode)) != "idle":
            raise Exception(
                f"A {mode} timer is in progress; complete or cancel it before logging a past {mode}"
            )
        await ensure_tracker_document(api, "activities", child_uid)

        duration_sec: Optional[float] = None
        if duration_minutes is not None:
            duration_sec = float(duration_minutes) * 60
        elif end_time is not None:
            end_dt = parse_iso_datetime(end_time, tz)
            if end_dt < start_dt:
                raise ValueError("end_time must not be before start_time")
            duration_sec = (end_dt - start_dt).total_seconds()

        await api.log_activity(
            child_uid,
            mode=mode,
            start_time=start_dt,
            duration=duration_sec,
            notes=notes,
        )

        return {
            "success": True,
            "message": f"Logged {mode} for child {child_uid}",
            "activity": mode,
            "start_time": timestamp_to_local_iso(start_dt.timestamp(), tz),
            "duration_minutes": seconds_to_minutes(duration_sec) if duration_sec is not None else None,
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log activity: {str(e)}")


async def start_activity(child_uid: str, activity: str, start_time: Optional[str] = None) -> Dict[str, Any]:
    """
    Start an activity timer.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: Activity to time (see log_activity for the list)
        start_time: Optional start in ISO format (defaults to now). If this activity is
                    already being timed, start_time corrects its start instead.

    Returns:
        Dict with keys: success (bool), message (str), activity (str), timestamp (str)

    Raises:
        ValueError: If activity or start_time is invalid
        Exception: If another activity is active (use switch_activity), this activity is
                   already active and no start_time was given, or API fails
    """
    try:
        mode = normalize_activity(activity)
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None

        active_mode, _ = await _active_activity(api, child_uid)
        if active_mode is not None and active_mode != mode:
            raise Exception(
                f"{active_mode} is already being timed; use switch_activity or complete it first"
            )
        if active_mode == mode and start_dt is None:
            raise Exception(f"{mode} is already being timed for child {child_uid}")

        await api.start_activity(child_uid, mode, start_time=start_dt)

        effective = start_dt or resolve_time(None, tz)
        verb = "start time adjusted" if active_mode == mode else "started"
        return {
            "success": True,
            "message": f"{mode} timer {verb} for child {child_uid}",
            "activity": mode,
            "timestamp": timestamp_to_local_iso(effective.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to start activity: {str(e)}")


async def _transition(child_uid: str, activity: Optional[str], allowed: tuple, action: str):
    """Resolve the target activity (default: the active one) and check its state."""
    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    if activity is not None:
        mode = normalize_activity(activity)
        timer = (await get_activity_timers(api, child_uid)).get(mode)
    else:
        mode, timer = await _active_activity(api, child_uid)
        if mode is None:
            raise Exception(f"Cannot {action}: no active activity timer")
    require_state(timer, allowed, f"{mode} activity", action)
    return api, mode


async def pause_activity(child_uid: str, activity: Optional[str] = None) -> Dict[str, Any]:
    """
    Pause the running activity timer.

    Note: as in the Huckleberry app, the saved activity spans from its start to when it
    is completed; time spent paused is not subtracted.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: Optional activity name; defaults to whichever activity is active

    Returns:
        Dict with keys: success (bool), message (str), activity (str), timestamp (str)

    Raises:
        Exception: If no running activity timer exists, or API fails
    """
    try:
        api, mode = await _transition(child_uid, activity, ("running",), "pause activity")
        await api.pause_activity(child_uid, mode)
        return {
            "success": True,
            "message": f"{mode} timer paused for child {child_uid}",
            "activity": mode,
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to pause activity: {str(e)}")


async def resume_activity(child_uid: str, activity: Optional[str] = None) -> Dict[str, Any]:
    """
    Resume a paused activity timer.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: Optional activity name; defaults to whichever activity is active

    Returns:
        Dict with keys: success (bool), message (str), activity (str), timestamp (str)

    Raises:
        Exception: If no paused activity timer exists, or API fails
    """
    try:
        api, mode = await _transition(child_uid, activity, ("paused",), "resume activity")
        await api.resume_activity(child_uid, mode)
        return {
            "success": True,
            "message": f"{mode} timer resumed for child {child_uid}",
            "activity": mode,
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to resume activity: {str(e)}")


async def complete_activity(
    child_uid: str,
    activity: Optional[str] = None,
    notes: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Stop the activity timer and save it to history.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: Optional activity name; defaults to whichever activity is active
        notes: Optional notes
        end_time: Optional corrected end time in ISO format (defaults to pause time or now)

    Returns:
        Dict with keys: success (bool), message (str), activity (str), timestamp (str)

    Raises:
        Exception: If no active activity timer exists, or API fails
    """
    try:
        tz = get_user_timezone()
        end_dt = parse_iso_datetime(end_time, tz) if end_time else None
        api, mode = await _transition(child_uid, activity, ("running", "paused"), "complete activity")
        await api.complete_activity(child_uid, mode, end_time=end_dt, notes=notes)
        return {
            "success": True,
            "message": f"{mode} saved for child {child_uid}",
            "activity": mode,
            "timestamp": resolve_time(None, tz).isoformat(),
        }
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to complete activity: {str(e)}")


async def cancel_activity(child_uid: str, activity: Optional[str] = None) -> Dict[str, Any]:
    """
    Cancel and discard the activity timer.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: Optional activity name; defaults to whichever activity is active

    Returns:
        Dict with keys: success (bool), message (str), activity (str), timestamp (str)

    Raises:
        Exception: If no active activity timer exists, or API fails
    """
    try:
        api, mode = await _transition(child_uid, activity, ("running", "paused"), "cancel activity")
        await api.cancel_activity(child_uid, mode)
        return {
            "success": True,
            "message": f"{mode} timer cancelled for child {child_uid}",
            "activity": mode,
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to cancel activity: {str(e)}")


async def switch_activity(child_uid: str, activity: str) -> Dict[str, Any]:
    """
    Change which activity the running/paused activity timer is tracking.

    Args:
        child_uid: The child's unique identifier (from list_children)
        activity: The activity to switch to

    Returns:
        Dict with keys: success (bool), message (str), activity (str), previous_activity (str), timestamp (str)

    Raises:
        ValueError: If activity is invalid
        Exception: If no activity timer is active, it is already tracking that activity, or API fails
    """
    try:
        mode = normalize_activity(activity)
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        active_mode, _ = await _active_activity(api, child_uid)
        if active_mode is None:
            raise Exception("Cannot switch activity: no active activity timer")
        if active_mode == mode:
            raise Exception(f"The active timer is already tracking {mode}")

        await api.switch_activity(child_uid, mode)

        return {
            "success": True,
            "message": f"Switched activity timer from {active_mode} to {mode} for child {child_uid}",
            "activity": mode,
            "previous_activity": active_mode,
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to switch activity: {str(e)}")


async def get_activity_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    activity: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Get activity history.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 7 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now
        activity: Optional filter to a single activity

    Returns:
        List of dicts sorted by time, each containing:
        - activity (str)
        - start_time (str): Local ISO start time
        - end_time (str | None): Local ISO end time when a duration is recorded
        - duration_minutes (int | None)
        - notes (str | None)

    Raises:
        ValueError: If activity or a date is invalid
        Exception: When API fails
    """
    try:
        mode_filter = normalize_activity(activity) if activity else None
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=7)

        intervals = await api.list_activity_intervals(child_uid, range_start, range_end)

        result = []
        for interval in sorted(intervals, key=lambda i: float(i.start)):
            if mode_filter and interval.mode != mode_filter:
                continue
            duration = interval.duration
            result.append({
                "activity": interval.mode,
                "start_time": timestamp_to_local_iso(interval.start, tz),
                "end_time": (
                    timestamp_to_local_iso(float(interval.start) + float(duration), tz)
                    if duration is not None else None
                ),
                "duration_minutes": seconds_to_minutes(duration) if duration is not None else None,
                "notes": interval.notes,
            })
        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get activity history: {str(e)}")


def register_activity_tools(mcp):
    """Register activity tools with FastMCP instance."""
    mcp.tool()(log_activity)
    mcp.tool()(start_activity)
    mcp.tool()(pause_activity)
    mcp.tool()(resume_activity)
    mcp.tool()(complete_activity)
    mcp.tool()(cancel_activity)
    mcp.tool()(switch_activity)
    mcp.tool()(get_activity_history)
