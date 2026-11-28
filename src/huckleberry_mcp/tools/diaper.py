"""Diaper and potty tracking tools for Huckleberry MCP server."""

import typing
from typing import Any, Dict, List, Optional

from huckleberry_api.firebase_types import DiaperMode, PooColor, PooConsistency, PottyResult

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import require_choice, resolve_date_range, resolve_time, timestamp_to_local_iso
from .children import validate_child_uid

DIAPER_MODES = typing.get_args(DiaperMode)
AMOUNTS = ("little", "medium", "big")
COLORS = typing.get_args(PooColor)
CONSISTENCIES = typing.get_args(PooConsistency)
POTTY_RESULTS = typing.get_args(PottyResult)

# Stored quantity values -> amount names (the app uses 0/50/100)
_QUANTITY_NAMES = {0.0: "little", 50.0: "medium", 100.0: "big"}


def _validate_event_fields(
    mode: str,
    pee_amount: Optional[str],
    poo_amount: Optional[str],
    color: Optional[str],
    consistency: Optional[str],
) -> None:
    require_choice(mode, DIAPER_MODES, "mode")
    if pee_amount:
        require_choice(pee_amount, AMOUNTS, "pee_amount")
    if poo_amount:
        require_choice(poo_amount, AMOUNTS, "poo_amount")
    if color:
        require_choice(color, COLORS, "color")
    if consistency:
        require_choice(consistency, CONSISTENCIES, "consistency")


def _quantity_name(value) -> Optional[str]:
    if value is None:
        return None
    return _QUANTITY_NAMES.get(float(value))


async def log_diaper(
    child_uid: str,
    mode: str = "both",
    pee_amount: Optional[str] = None,
    poo_amount: Optional[str] = None,
    color: Optional[str] = None,
    consistency: Optional[str] = None,
    diaper_rash: bool = False,
    notes: Optional[str] = None,
    timestamp: Optional[str] = None
) -> Dict[str, Any]:
    """
    Log a diaper change.

    Args:
        child_uid: The child's unique identifier (from list_children)
        mode: Diaper mode - "pee", "poo", "both", or "dry"
        pee_amount: Pee amount - "little", "medium", or "big" (optional)
        poo_amount: Poo amount - "little", "medium", or "big" (optional)
        color: Color of poo - "yellow", "brown", "black", "green", "red", or "gray" (optional)
        consistency: Consistency of poo - "solid", "loose", "runny", "mucousy", "hard", "pebbles", or "diarrhea" (optional)
        diaper_rash: Whether baby has diaper rash (default False)
        notes: Optional notes about this diaper change
        timestamp: Optional timestamp in ISO format for retroactive logging. If not provided, uses current time.

    Returns:
        Dict with keys:
        - success (bool): True if diaper change was logged
        - message (str): Human-readable confirmation
        - mode (str): The logged mode ("pee", "poo", "both", or "dry")
        - color (str | None): Color if provided, None otherwise
        - consistency (str | None): Consistency if provided, None otherwise
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If mode, color, consistency, or amount values are invalid
        Exception: When API fails
    """
    try:
        _validate_event_fields(mode, pee_amount, poo_amount, color, consistency)

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        change_dt = resolve_time(timestamp, tz)

        await api.log_diaper(
            child_uid,
            start_time=change_dt,
            mode=mode,
            pee_amount=pee_amount or None,
            poo_amount=poo_amount or None,
            color=color or None,
            consistency=consistency or None,
            diaper_rash=diaper_rash,
            notes=notes or None,
        )

        message_parts = [f"Logged diaper change ({mode})"]
        if color:
            message_parts.append(f"color: {color}")
        if consistency:
            message_parts.append(f"consistency: {consistency}")

        return {
            "success": True,
            "message": f"{', '.join(message_parts)} for child {child_uid}",
            "mode": mode,
            "color": color,
            "consistency": consistency,
            "timestamp": timestamp_to_local_iso(change_dt.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log diaper change: {str(e)}")


async def log_potty(
    child_uid: str,
    how_it_happened: str,
    mode: str = "pee",
    pee_amount: Optional[str] = None,
    poo_amount: Optional[str] = None,
    color: Optional[str] = None,
    consistency: Optional[str] = None,
    notes: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a potty-training event.

    Args:
        child_uid: The child's unique identifier (from list_children)
        how_it_happened: "wentPotty" (used the potty), "accident", or "satButDry"
        mode: What happened - "pee", "poo", "both", or "dry" (default "pee")
        pee_amount: Pee amount - "little", "medium", or "big" (optional)
        poo_amount: Poo amount - "little", "medium", or "big" (optional)
        color: Color of poo - "yellow", "brown", "black", "green", "red", or "gray" (optional)
        consistency: Consistency of poo - "solid", "loose", "runny", "mucousy", "hard", "pebbles", or "diarrhea" (optional)
        notes: Optional notes
        timestamp: Optional time in ISO format. Defaults to now.

    Returns:
        Dict with keys:
        - success (bool): True if logged
        - message (str): Human-readable confirmation
        - mode (str): The logged mode
        - how_it_happened (str): The logged result
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If any value is invalid
        Exception: When API fails
    """
    try:
        require_choice(how_it_happened, POTTY_RESULTS, "how_it_happened")
        _validate_event_fields(mode, pee_amount, poo_amount, color, consistency)

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        event_dt = resolve_time(timestamp, tz)

        await api.log_potty(
            child_uid,
            start_time=event_dt,
            mode=mode,
            how_it_happened=how_it_happened,
            pee_amount=pee_amount or None,
            poo_amount=poo_amount or None,
            color=color or None,
            consistency=consistency or None,
            notes=notes or None,
        )

        return {
            "success": True,
            "message": f"Logged potty event ({mode}, {how_it_happened}) for child {child_uid}",
            "mode": mode,
            "how_it_happened": how_it_happened,
            "timestamp": timestamp_to_local_iso(event_dt.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log potty event: {str(e)}")


async def get_diaper_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Get diaper change and potty history for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 7 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now

    Returns:
        List of dicts sorted by time, each containing:
        - timestamp (str): Event time in local ISO format
        - mode (str): "pee", "poo", "both", or "dry"
        - is_potty (bool): True for potty-training events, False for diaper changes
        - how_it_happened (str | None): Potty result ("wentPotty", "accident", "satButDry")
        - pee_amount (str | None): "little", "medium" or "big" if recorded
        - poo_amount (str | None): "little", "medium" or "big" if recorded
        - color (str | None): Poo color if recorded
        - consistency (str | None): Poo consistency if recorded
        - diaper_rash (bool): Whether diaper rash was recorded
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

        intervals = await api.list_diaper_intervals(child_uid, range_start, range_end)

        result = []
        for interval in sorted(intervals, key=lambda i: float(i.start)):
            quantity = interval.quantity
            result.append({
                "timestamp": timestamp_to_local_iso(interval.start, tz),
                "mode": interval.mode,
                "is_potty": bool(interval.isPotty),
                "how_it_happened": interval.howItHappened,
                "pee_amount": _quantity_name(quantity.pee) if quantity else None,
                "poo_amount": _quantity_name(quantity.poo) if quantity else None,
                "color": interval.color,
                "consistency": interval.consistency,
                "diaper_rash": bool(interval.diaperRash),
                "notes": interval.notes,
            })

        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get diaper history: {str(e)}")


def register_diaper_tools(mcp):
    """Register diaper tracking tools with FastMCP instance."""
    mcp.tool()(log_diaper)
    mcp.tool()(log_potty)
    mcp.tool()(get_diaper_history)
