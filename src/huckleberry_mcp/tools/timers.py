"""Live timer state helpers and the get_active_timers tool.

huckleberry-api >= 0.2 silently ignores invalid timer transitions (for example
pausing a timer that is not running just logs and returns). The MCP tools
promise explicit errors for those cases, so they read the timer state first
with the helpers below and raise ``TimerStateError`` when the transition is
not valid.
"""

from typing import Any, Dict, Optional

from huckleberry_api.firebase_types import (
    FirebaseActivityDocumentData,
    FirebasePumpDocumentData,
)

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import ms_to_local_iso, timestamp_to_local_iso
from .children import validate_child_uid

ACTIVITY_MODES = (
    "bath",
    "tummyTime",
    "storyTime",
    "screenTime",
    "skinToSkin",
    "outdoorPlay",
    "indoorPlay",
    "brushTeeth",
)


class TimerStateError(Exception):
    """Raised when a timer operation is invalid for the current timer state."""


async def _read_document(api, collection: str, child_uid: str, model):
    """Read and validate a tracker root document (pump/activities have no public getter)."""
    client = await api._get_firestore_client()
    snapshot = await client.collection(collection).document(child_uid).get(timeout=10.0)
    return model.model_validate(snapshot.to_dict() or {})


async def ensure_tracker_document(api, collection: str, child_uid: str) -> None:
    """Create an empty tracker root document (e.g. pump/{child_uid}) if it doesn't exist.

    Some library writes save the history row first and then call update() on the
    root document, which fails with NotFound for a child who has never used that
    tracker in the app - leaving a half-written entry that a retry would duplicate.
    """
    client = await api._get_firestore_client()
    ref = client.collection(collection).document(child_uid)
    snapshot = await ref.get(timeout=10.0)
    if not snapshot.exists:
        await ref.set({}, merge=True)


async def get_sleep_timer(api, child_uid: str):
    """Return the sleep timer model (or None)."""
    doc = await api.get_sleep(child_uid)
    return doc.timer if doc else None


async def get_nursing_timer(api, child_uid: str):
    """Return the nursing (breastfeeding) timer model (or None)."""
    doc = await api.get_nursing(child_uid)
    return doc.timer if doc else None


async def get_pump_timer(api, child_uid: str):
    """Return the pump timer model (or None)."""
    doc = await _read_document(api, "pump", child_uid, FirebasePumpDocumentData)
    return doc.timer


async def get_activity_timers(api, child_uid: str) -> Dict[str, Any]:
    """Return {mode: timer entry} for every activity mode that has a timer entry."""
    doc = await _read_document(api, "activities", child_uid, FirebaseActivityDocumentData)
    if not doc.timer:
        return {}
    return {
        mode: getattr(doc.timer, mode)
        for mode in ACTIVITY_MODES
        if getattr(doc.timer, mode) is not None
    }


def timer_state(timer) -> str:
    """Summarize a timer model as 'idle', 'running' or 'paused'."""
    if timer is None or not timer.active:
        return "idle"
    return "paused" if timer.paused else "running"


def require_state(timer, allowed: tuple[str, ...], tracker: str, action: str) -> str:
    """Raise TimerStateError unless the timer is in one of the allowed states."""
    state = timer_state(timer)
    if state in allowed:
        return state
    if state == "idle":
        raise TimerStateError(f"Cannot {action}: no active {tracker} session")
    if state == "running" and "paused" in allowed:
        raise TimerStateError(f"Cannot {action}: {tracker} session is running, not paused")
    if state == "paused" and "running" in allowed:
        raise TimerStateError(f"Cannot {action}: {tracker} session is paused")
    raise TimerStateError(f"Cannot {action}: a {tracker} session is already active ({state})")


async def get_active_timers(child_uid: str) -> Dict[str, Any]:
    """
    Show which timers (sleep, breastfeeding, pumping, activity) are currently running or paused.

    Use this before pause/resume/complete/cancel calls to check what is in progress.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - sleep (dict): state ("idle", "running", "paused"), start_time (str | None)
        - feeding (dict): state, start_time, active_side ("left"/"right"/None),
          left_duration_minutes, right_duration_minutes (time accumulated on each
          side before the current segment)
        - pump (dict): state, start_time
        - activity (dict): state, activity (mode name or None), start_time

    Raises:
        ValueError: If child_uid is invalid
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()

        sleep = await get_sleep_timer(api, child_uid)
        sleep_state = timer_state(sleep)
        sleep_info: Dict[str, Optional[Any]] = {
            "state": sleep_state,
            "start_time": ms_to_local_iso(sleep.timerStartTime, tz) if sleep_state != "idle" else None,
        }

        feed = await get_nursing_timer(api, child_uid)
        feed_state = timer_state(feed)
        feed_info: Dict[str, Optional[Any]] = {"state": feed_state, "start_time": None,
                                               "active_side": None,
                                               "left_duration_minutes": None,
                                               "right_duration_minutes": None}
        if feed_state != "idle":
            start = feed.feedStartTime or feed.timerStartTime
            feed_info.update({
                "start_time": timestamp_to_local_iso(start, tz) if start else None,
                "active_side": next(
                    (s for s in (feed.activeSide, feed.lastSide) if s in ("left", "right")), None
                ),
                "left_duration_minutes": int((feed.leftDuration or 0) // 60),
                "right_duration_minutes": int((feed.rightDuration or 0) // 60),
            })

        pump = await get_pump_timer(api, child_uid)
        pump_state = timer_state(pump)
        pump_info = {
            "state": pump_state,
            "start_time": ms_to_local_iso(pump.startTime, tz) if pump_state != "idle" else None,
        }

        activity_info: Dict[str, Optional[Any]] = {"state": "idle", "activity": None, "start_time": None}
        for mode, entry in (await get_activity_timers(api, child_uid)).items():
            state = timer_state(entry)
            if state != "idle":
                activity_info = {
                    "state": state,
                    "activity": mode,
                    "start_time": ms_to_local_iso(entry.startTime, tz),
                }
                break

        return {
            "sleep": sleep_info,
            "feeding": feed_info,
            "pump": pump_info,
            "activity": activity_info,
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get active timers: {str(e)}")


def register_timer_tools(mcp):
    """Register timer status tools with FastMCP instance."""
    mcp.tool()(get_active_timers)
