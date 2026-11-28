"""Breast pumping tools for Huckleberry MCP server.

Timer State Machine
-------------------
Pump sessions follow: IDLE -> RUNNING <-> PAUSED -> COMPLETED/CANCELLED

- start_pump: IDLE -> RUNNING (fails if active, unless start_time is given to move the start)
- pause_pump: RUNNING -> PAUSED
- resume_pump: PAUSED -> RUNNING
- complete_pump: RUNNING/PAUSED -> saved to history with the pumped amounts
- cancel_pump: RUNNING/PAUSED -> discarded
"""

from typing import Any, Dict, List, Optional

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import (
    parse_iso_datetime,
    require_choice,
    resolve_date_range,
    resolve_time,
    seconds_to_minutes,
    timestamp_to_local_iso,
)
from .children import validate_child_uid
from .timers import ensure_tracker_document, get_pump_timer, require_state, timer_state

VOLUME_UNITS = ("oz", "ml")


def _validate_amounts(
    left_amount: Optional[float],
    right_amount: Optional[float],
    total_amount: Optional[float],
) -> None:
    if total_amount is not None:
        if left_amount is not None or right_amount is not None:
            raise ValueError("Provide either total_amount or left_amount/right_amount, not both")
    elif left_amount is None and right_amount is None:
        raise ValueError("Provide total_amount, or left_amount and/or right_amount")
    for name, value in (("left_amount", left_amount), ("right_amount", right_amount),
                        ("total_amount", total_amount)):
        if value is not None and value < 0:
            raise ValueError(f"{name} must not be negative")


def _side_amounts(left_amount, right_amount, total_amount):
    """The library needs both sides together in left/right mode; fill a missing side with 0."""
    if total_amount is not None:
        return None, None, float(total_amount)
    return float(left_amount or 0), float(right_amount or 0), None


async def log_pump(
    child_uid: str,
    start_time: Optional[str] = None,
    duration_minutes: Optional[float] = None,
    left_amount: Optional[float] = None,
    right_amount: Optional[float] = None,
    total_amount: Optional[float] = None,
    units: str = "oz",
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a completed pumping session without using the timer.

    Give either total_amount, or per-side left_amount/right_amount.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Session start in ISO format. Defaults to now.
        duration_minutes: Optional session length in minutes
        left_amount: Amount pumped from the left side
        right_amount: Amount pumped from the right side
        total_amount: Total amount pumped (alternative to per-side amounts)
        units: "oz" (default) or "ml"
        notes: Optional notes

    Returns:
        Dict with keys:
        - success (bool): True if logged
        - message (str): Human-readable confirmation
        - total_amount (float): Total amount pumped
        - units (str): Units used
        - start_time (str): Session start in local ISO format

    Raises:
        ValueError: If amounts are missing/conflicting/negative or units invalid
        Exception: When API fails
    """
    try:
        require_choice(units, VOLUME_UNITS, "units")
        _validate_amounts(left_amount, right_amount, total_amount)
        if duration_minutes is not None and duration_minutes < 0:
            raise ValueError("duration_minutes must not be negative")
        left, right, total = _side_amounts(left_amount, right_amount, total_amount)

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = resolve_time(start_time, tz)
        await ensure_tracker_document(api, "pump", child_uid)

        await api.log_pump(
            child_uid,
            start_time=start_dt,
            duration=duration_minutes * 60 if duration_minutes is not None else None,
            left_amount=left,
            right_amount=right,
            total_amount=total,
            units=units,
            notes=notes,
        )

        amount = total if total is not None else left + right
        return {
            "success": True,
            "message": f"Logged pumping session ({amount}{units}) for child {child_uid}",
            "total_amount": amount,
            "units": units,
            "start_time": timestamp_to_local_iso(start_dt.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log pumping session: {str(e)}")


async def start_pump(child_uid: str, start_time: Optional[str] = None) -> Dict[str, Any]:
    """
    Start the pumping timer.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Optional start in ISO format (defaults to now). If a pump timer is
                    already active, giving start_time corrects its start instead.

    Returns:
        Dict with keys: success (bool), message (str), timestamp (str, local ISO start time)

    Raises:
        ValueError: If child_uid or start_time is invalid
        Exception: If a pump session is already active (and no start_time given), or API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None

        state = timer_state(await get_pump_timer(api, child_uid))
        if state != "idle" and start_dt is None:
            raise Exception(f"A pumping session is already {state} for child {child_uid}")

        await api.start_pump(child_uid, start_time=start_dt)

        effective = start_dt or resolve_time(None, tz)
        verb = "start time adjusted" if state != "idle" else "started"
        return {
            "success": True,
            "message": f"Pumping timer {verb} for child {child_uid}",
            "timestamp": timestamp_to_local_iso(effective.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to start pumping session: {str(e)}")


async def pause_pump(child_uid: str) -> Dict[str, Any]:
    """
    Pause the running pumping timer.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys: success (bool), message (str), timestamp (str)

    Raises:
        Exception: If no running pump session exists, or API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_pump_timer(api, child_uid), ("running",), "pumping", "pause pumping")

        await api.pause_pump(child_uid)

        return {
            "success": True,
            "message": f"Pumping timer paused for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to pause pumping session: {str(e)}")


async def resume_pump(child_uid: str) -> Dict[str, Any]:
    """
    Resume a paused pumping timer.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys: success (bool), message (str), timestamp (str)

    Raises:
        Exception: If no paused pump session exists, or API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_pump_timer(api, child_uid), ("paused",), "pumping", "resume pumping")

        await api.resume_pump(child_uid)

        return {
            "success": True,
            "message": f"Pumping timer resumed for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to resume pumping session: {str(e)}")


async def complete_pump(
    child_uid: str,
    left_amount: Optional[float] = None,
    right_amount: Optional[float] = None,
    total_amount: Optional[float] = None,
    units: Optional[str] = None,
    notes: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Stop the pumping timer and save the session with the amounts pumped.

    Give either total_amount, or per-side left_amount/right_amount.

    Args:
        child_uid: The child's unique identifier (from list_children)
        left_amount: Amount pumped from the left side
        right_amount: Amount pumped from the right side
        total_amount: Total amount pumped (alternative to per-side amounts)
        units: "oz" or "ml" (defaults to the units set on the timer, else "ml")
        notes: Optional notes
        end_time: Optional corrected end time in ISO format (defaults to pause time or now)

    Returns:
        Dict with keys: success (bool), message (str), total_amount (float), units (str), timestamp (str)

    Raises:
        ValueError: If amounts are missing/conflicting/negative or units invalid
        Exception: If no active pump session exists, or API fails
    """
    try:
        if units is not None:
            require_choice(units, VOLUME_UNITS, "units")
        _validate_amounts(left_amount, right_amount, total_amount)
        left, right, total = _side_amounts(left_amount, right_amount, total_amount)

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        end_dt = parse_iso_datetime(end_time, tz) if end_time else None

        timer = await get_pump_timer(api, child_uid)
        require_state(timer, ("running", "paused"), "pumping", "complete pumping")
        units = units or timer.units or "ml"

        await api.complete_pump(
            child_uid,
            end_time=end_dt,
            left_amount=left,
            right_amount=right,
            total_amount=total,
            units=units,
            notes=notes,
        )

        amount = total if total is not None else left + right
        return {
            "success": True,
            "message": f"Pumping session saved ({amount}{units}) for child {child_uid}",
            "total_amount": amount,
            "units": units,
            "timestamp": resolve_time(None, tz).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to complete pumping session: {str(e)}")


async def cancel_pump(child_uid: str) -> Dict[str, Any]:
    """
    Cancel and discard the active pumping timer.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys: success (bool), message (str), timestamp (str)

    Raises:
        Exception: If no active pump session exists, or API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_pump_timer(api, child_uid), ("running", "paused"), "pumping", "cancel pumping")

        await api.cancel_pump(child_uid)

        return {
            "success": True,
            "message": f"Pumping timer cancelled for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to cancel pumping session: {str(e)}")


async def get_pump_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Get pumping history.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 7 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now

    Returns:
        List of dicts sorted by time, each containing:
        - start_time (str): Session start in local ISO format
        - duration_minutes (int): Session length in minutes (0 if not recorded)
        - left_amount (float | None), right_amount (float | None): Per-side amounts
          (None when only a total was recorded)
        - total_amount (float): Total amount pumped
        - units (str): "oz" or "ml"
        - notes (str | None)

    Raises:
        ValueError: If a date is malformed
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=7)

        intervals = await api.list_pump_intervals(child_uid, range_start, range_end)

        result = []
        for interval in sorted(intervals, key=lambda i: float(i.start)):
            per_side = interval.entryMode == "leftright"
            result.append({
                "start_time": timestamp_to_local_iso(interval.start, tz),
                "duration_minutes": seconds_to_minutes(interval.duration),
                "left_amount": interval.leftAmount if per_side else None,
                "right_amount": interval.rightAmount if per_side else None,
                "total_amount": float(interval.leftAmount or 0) + float(interval.rightAmount or 0),
                "units": interval.units,
                "notes": interval.notes,
            })
        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get pump history: {str(e)}")


def register_pump_tools(mcp):
    """Register pumping tools with FastMCP instance."""
    mcp.tool()(log_pump)
    mcp.tool()(start_pump)
    mcp.tool()(pause_pump)
    mcp.tool()(resume_pump)
    mcp.tool()(complete_pump)
    mcp.tool()(cancel_pump)
    mcp.tool()(get_pump_history)
