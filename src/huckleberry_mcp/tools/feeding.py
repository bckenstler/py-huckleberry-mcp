"""Feeding tracking tools for Huckleberry MCP server.

Timer State Machine
-------------------
Breastfeeding sessions follow this state machine: IDLE -> RUNNING <-> PAUSED -> COMPLETED/CANCELLED

Valid operations by state:
- start_breastfeeding: IDLE -> RUNNING (fails if a session is already active, unless
  start_time is given, in which case the active session's start is moved)
- pause_feeding: RUNNING -> PAUSED (fails if not running)
- resume_feeding: PAUSED -> RUNNING (fails if not paused)
- switch_feeding_side: RUNNING/PAUSED -> same state (fails if no active session;
  a paused session stays paused)
- complete_feeding: RUNNING/PAUSED -> saved to history (fails if no active session)
- cancel_feeding: RUNNING/PAUSED -> discarded (fails if no active session)

Only one feeding session can be active per child at a time.
"""

import typing
from datetime import timedelta
from typing import Any, Dict, List, Optional

from huckleberry_api.firebase_types import BottleType, SolidsReaction
from huckleberry_api.models import SolidsFoodReference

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
from .timers import get_nursing_timer, require_state, timer_state

BOTTLE_TYPES = typing.get_args(BottleType)
VOLUME_UNITS = ("oz", "ml")
SIDES = ("left", "right")
SOLIDS_REACTIONS = typing.get_args(SolidsReaction)


async def log_bottle_feeding(
    child_uid: str,
    amount: float,
    bottle_type: str = "Formula",
    units: str = "oz",
    timestamp: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a bottle feeding session.

    Records a bottle feeding with the specified amount and content type. Supports
    retroactive logging by providing an optional timestamp.

    Args:
        child_uid: The child's unique identifier (from list_children)
        amount: Amount fed (in the specified units)
        bottle_type: What was fed - one of "Formula", "Breast Milk", "Tube Feeding",
                     "Cow Milk", "Goat Milk", "Soy Milk", or "Other"
        units: Measurement units - "oz" (ounces) or "ml" (milliliters)
        timestamp: When the feeding occurred in ISO format (e.g., "2026-01-30T14:30:00").
                   Defaults to current time if not provided.
        notes: Optional notes about the feeding

    Returns:
        Dict with keys:
        - success (bool): True if feeding was logged
        - message (str): Human-readable confirmation
        - amount (float): Amount fed
        - units (str): Measurement units used
        - bottle_type (str): Type of feeding
        - timestamp (str): Logged feeding time in local ISO format

    Raises:
        ValueError: If bottle_type or units are invalid, or amount is not positive
        Exception: When API fails
    """
    try:
        require_choice(bottle_type, BOTTLE_TYPES, "bottle_type")
        require_choice(units, VOLUME_UNITS, "units")
        if amount <= 0:
            raise ValueError("Amount must be a positive number")

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        feed_dt = resolve_time(timestamp, tz)

        await api.log_bottle(
            child_uid,
            start_time=feed_dt,
            amount=float(amount),
            bottle_type=bottle_type,
            units=units,
            notes=notes,
        )

        return {
            "success": True,
            "message": f"Bottle feeding logged: {amount}{units} of {bottle_type} for child {child_uid}",
            "amount": amount,
            "units": units,
            "bottle_type": bottle_type,
            "timestamp": timestamp_to_local_iso(feed_dt.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log bottle feeding: {str(e)}")


async def log_breastfeeding(
    child_uid: str,
    start_time: str,
    left_duration_minutes: Optional[int] = None,
    right_duration_minutes: Optional[int] = None,
    end_time: Optional[str] = None,
    last_side: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Directly log a completed breastfeeding session without using the timer.

    Useful for retroactive logging or importing past feeding data. Does not
    require an active timer session.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Feeding start time in ISO format (e.g., "2026-01-30T14:30:00" or "2026-01-30T14:30:00Z")
        left_duration_minutes: Duration on left breast in minutes (optional)
        right_duration_minutes: Duration on right breast in minutes (optional)
        end_time: Feeding end time in ISO format (optional, alternative to specifying durations)
        last_side: Which side finished on ("left" or "right"). Required if using end_time
                   (the whole duration is assigned to that side); otherwise defaults to
                   the side with the longer duration.
        notes: Optional notes about the feeding

    Returns:
        Dict with keys:
        - success (bool): True if feeding was logged
        - message (str): Human-readable confirmation
        - start_time (str): Logged start time in local ISO format
        - left_duration_minutes (int): Duration on left breast
        - right_duration_minutes (int): Duration on right breast
        - total_duration_minutes (int): Combined duration from both sides
        - last_side (str): Which side finished on ("left" or "right")

    Raises:
        ValueError: If invalid combination of parameters provided (e.g., both end_time and durations)
        Exception: When API fails
    """
    try:
        if last_side is not None:
            require_choice(last_side, SIDES, "last_side")

        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz)

        if end_time is not None:
            if left_duration_minutes is not None or right_duration_minutes is not None:
                raise ValueError("When using end_time, do not specify left_duration_minutes or right_duration_minutes")
            if last_side is None:
                raise ValueError("When using end_time, last_side is required to determine which breast to assign duration to")

            end_dt = parse_iso_datetime(end_time, tz)
            total_sec = (end_dt - start_dt).total_seconds()
            if total_sec <= 0:
                raise ValueError("end_time must be after start_time")
            left_sec = total_sec if last_side == "left" else 0.0
            right_sec = total_sec if last_side == "right" else 0.0
        else:
            if left_duration_minutes is None and right_duration_minutes is None:
                raise ValueError("Must provide either end_time OR at least one of left_duration_minutes/right_duration_minutes")

            left_sec = float(left_duration_minutes or 0) * 60
            right_sec = float(right_duration_minutes or 0) * 60
            if left_sec < 0 or right_sec < 0:
                raise ValueError("Durations must not be negative")
            if left_sec + right_sec <= 0:
                raise ValueError("Total duration must be positive")
            if last_side is None:
                last_side = "right" if right_sec >= left_sec else "left"
            end_dt = start_dt + timedelta(seconds=left_sec + right_sec)

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()

        await api.log_nursing(
            child_uid,
            start_time=start_dt,
            end_time=end_dt,
            side=last_side,
            left_duration=left_sec,
            right_duration=right_sec,
            notes=notes,
        )

        return {
            "success": True,
            "message": f"Breastfeeding logged for child {child_uid}",
            "start_time": timestamp_to_local_iso(start_dt.timestamp(), tz),
            "left_duration_minutes": seconds_to_minutes(left_sec),
            "right_duration_minutes": seconds_to_minutes(right_sec),
            "total_duration_minutes": seconds_to_minutes(left_sec + right_sec),
            "last_side": last_side,
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log breastfeeding: {str(e)}")


async def start_breastfeeding(
    child_uid: str,
    side: str,
    start_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Begin a breastfeeding tracking session.

    Starts the feeding timer on the specified breast. Only one feeding session
    can be active per child at a time. If a session is already active and
    start_time is given, the active session's start time is corrected instead.

    Args:
        child_uid: The child's unique identifier (from list_children)
        side: Which side to start on ("left" or "right")
        start_time: Optional session start in ISO format. Defaults to now.

    Returns:
        Dict with keys:
        - success (bool): True if session started
        - message (str): Human-readable confirmation
        - side (str): Which side feeding started on ("left" or "right")
        - timestamp (str): Session start time in local ISO format

    Raises:
        ValueError: If side is not "left" or "right", or child_uid is invalid
        Exception: If a feeding session is already active (and no start_time given), or API fails
    """
    try:
        side = require_choice(side.lower(), SIDES, "side")
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None

        state = timer_state(await get_nursing_timer(api, child_uid))
        if state != "idle" and start_dt is None:
            raise Exception(f"A feeding session is already {state} for child {child_uid}")

        await api.start_nursing(child_uid, side=side, start_time=start_dt)

        effective = start_dt or resolve_time(None, tz)
        verb = "start time adjusted" if state != "idle" else f"started on {side} side"
        return {
            "success": True,
            "message": f"Breastfeeding {verb} for child {child_uid}",
            "side": side,
            "timestamp": timestamp_to_local_iso(effective.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to start breastfeeding session: {str(e)}")


async def pause_feeding(child_uid: str) -> Dict[str, Any]:
    """
    Pause an active feeding tracking session.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if session paused
        - message (str): Human-readable confirmation
        - timestamp (str): Pause time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no active (running) feeding session exists, or API fails

    Precondition:
        A feeding session must be active and running (started via start_breastfeeding, not paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_nursing_timer(api, child_uid), ("running",), "feeding", "pause feeding")

        await api.pause_nursing(child_uid)

        return {
            "success": True,
            "message": f"Feeding tracking paused for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to pause feeding session: {str(e)}")


async def resume_feeding(child_uid: str, side: Optional[str] = None) -> Dict[str, Any]:
    """
    Resume a paused feeding tracking session.

    Args:
        child_uid: The child's unique identifier (from list_children)
        side: Optional side to resume on ("left" or "right"). Defaults to the last side used.

    Returns:
        Dict with keys:
        - success (bool): True if session resumed
        - message (str): Human-readable confirmation
        - timestamp (str): Resume time in local ISO format

    Raises:
        ValueError: If child_uid or side is invalid
        Exception: If no paused feeding session exists, or API fails

    Precondition:
        A feeding session must be paused (via pause_feeding).
    """
    try:
        if side is not None:
            side = require_choice(side.lower(), SIDES, "side")
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_nursing_timer(api, child_uid), ("paused",), "feeding", "resume feeding")

        await api.resume_nursing(child_uid, side=side)

        return {
            "success": True,
            "message": f"Feeding tracking resumed for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to resume feeding session: {str(e)}")


async def switch_feeding_side(child_uid: str) -> Dict[str, Any]:
    """
    Switch between left and right breast during breastfeeding.

    Toggles from left to right or right to left. A running timer continues on the
    new side; a paused timer stays paused (resume_feeding resumes on the new side).

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if side switched
        - message (str): Human-readable confirmation
        - side (str | None): The new active side, if known
        - timestamp (str): Switch time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no active feeding session exists (running or paused), or API fails

    Precondition:
        A feeding session must be active (running or paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        timer = await get_nursing_timer(api, child_uid)
        require_state(timer, ("running", "paused"), "feeding", "switch feeding side")

        current = timer.activeSide or timer.lastSide or "left"
        new_side = "right" if current == "left" else "left"
        was_paused = timer.paused

        await api.switch_nursing_side(child_uid)
        if was_paused:
            # The library always resumes on switch; keep the session paused as requested.
            await api.pause_nursing(child_uid)

        return {
            "success": True,
            "message": f"Switched feeding side to {new_side}" + (" (still paused)" if was_paused else ""),
            "side": new_side,
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to switch feeding side: {str(e)}")


async def complete_feeding(
    child_uid: str,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Complete and save a feeding tracking session.

    Ends the active feeding session and saves it to the child's feeding history.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_time: Optional corrected session start in ISO format
        end_time: Optional end of the current side segment in ISO format (defaults to now)

    Returns:
        Dict with keys:
        - success (bool): True if session completed and saved
        - message (str): Human-readable confirmation
        - timestamp (str): Completion time in local ISO format

    Raises:
        ValueError: If child_uid or a time is invalid
        Exception: If no active feeding session exists (running or paused), or API fails

    Precondition:
        A feeding session must be active (running or paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        start_dt = parse_iso_datetime(start_time, tz) if start_time else None
        end_dt = parse_iso_datetime(end_time, tz) if end_time else None

        timer = await get_nursing_timer(api, child_uid)
        require_state(timer, ("running", "paused"), "feeding", "complete feeding")
        if not timer.timerStartTime:
            # The library would silently skip saving such a session
            raise Exception("The active feeding session has no recorded start time; cancel it and log it with log_breastfeeding")

        await api.complete_nursing(child_uid, start_time=start_dt, end_time=end_dt)

        return {
            "success": True,
            "message": f"Feeding tracking completed and saved for child {child_uid}",
            "timestamp": resolve_time(None, tz).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to complete feeding session: {str(e)}")


async def cancel_feeding(child_uid: str) -> Dict[str, Any]:
    """
    Cancel and discard a feeding tracking session.

    Ends the active feeding session without saving it. The session data is discarded.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys:
        - success (bool): True if session cancelled
        - message (str): Human-readable confirmation
        - timestamp (str): Cancellation time in local ISO format

    Raises:
        ValueError: If child_uid is invalid
        Exception: If no active feeding session exists (running or paused), or API fails

    Precondition:
        A feeding session must be active (running or paused).
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        require_state(await get_nursing_timer(api, child_uid), ("running", "paused"), "feeding", "cancel feeding")

        await api.cancel_nursing(child_uid)

        return {
            "success": True,
            "message": f"Feeding tracking cancelled for child {child_uid}",
            "timestamp": resolve_time(None, get_user_timezone()).isoformat(),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to cancel feeding session: {str(e)}")


async def get_feeding_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Get feeding history (breastfeeding, bottle and solids) for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 7 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now

    Returns:
        List of dicts sorted by start time. Every entry has:
        - mode (str): "breast", "bottle" or "solids"
        - start_time (str): Feeding start time in local ISO format
        - notes (str | None): Notes if recorded
        - left_duration_minutes, right_duration_minutes (int for breast entries, None otherwise)
        Breast entries also have:
        - last_side (str)
        Bottle entries also have:
        - amount (float | None), units (str), bottle_type (str)
        Solids entries also have:
        - foods (list[str]): Food names (alphabetical), reactions (list[str]): e.g. ["LOVED"]

    Raises:
        ValueError: If a date is malformed
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=7)

        intervals = await api.list_feed_intervals(child_uid, range_start, range_end)

        result = []
        for interval in sorted(intervals, key=lambda i: float(i.start)):
            entry: Dict[str, Any] = {
                "mode": interval.mode,
                "start_time": timestamp_to_local_iso(interval.start, tz),
                "notes": interval.notes,
                "left_duration_minutes": None,
                "right_duration_minutes": None,
            }
            if interval.mode == "breast":
                entry.update({
                    "left_duration_minutes": seconds_to_minutes(interval.leftDuration),
                    "right_duration_minutes": seconds_to_minutes(interval.rightDuration),
                    "last_side": interval.lastSide,
                })
            elif interval.mode == "bottle":
                entry.update({
                    "amount": interval.amount,
                    "units": interval.units,
                    "bottle_type": interval.bottleType,
                })
            elif interval.mode == "solids":
                entry.update({
                    "foods": sorted(food.created_name for food in (interval.foods or {}).values()),
                    "reactions": sorted(r for r, on in (interval.reactions or {}).items() if on),
                })
            result.append(entry)

        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get feeding history: {str(e)}")


def _match_food(name: str, custom_foods: list, curated_foods: list):
    """Find a food by case-insensitive name (custom first, then curated name/aka)."""
    key = name.strip().casefold()
    for food in custom_foods:
        if food.name.strip().casefold() == key:
            return food
    for food in curated_foods:
        if food.name.strip().casefold() == key:
            return food
    for food in curated_foods:
        if any(alias.strip().casefold() == key for alias in (food.aka or [])):
            return food
    return None


async def search_solid_foods(child_uid: str, query: str, limit: int = 20) -> List[Dict[str, Any]]:
    """
    Search the solid foods catalog (Huckleberry's curated foods plus the child's custom foods).

    Use this to find the exact food names to pass to log_solids.

    Args:
        child_uid: The child's unique identifier (from list_children)
        query: Case-insensitive text to match against food names and aliases
        limit: Maximum number of results (default 20)

    Returns:
        List of dicts, each containing:
        - name (str): Food name to use with log_solids
        - source (str): "custom" or "curated"
        - is_common_allergen (bool | None): Curated foods only
        - recommended_age_to_start (float | None): Curated foods only

    Raises:
        ValueError: If child_uid is invalid or query is empty
        Exception: When API fails
    """
    try:
        key = query.strip().casefold()
        if not key:
            raise ValueError("query must not be empty")
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()

        results: List[Dict[str, Any]] = []
        for food in await api.list_solids_custom_foods(child_uid):
            if key in food.name.casefold():
                results.append({"name": food.name, "source": "custom",
                                "is_common_allergen": None, "recommended_age_to_start": None})
        for food in await api.list_solids_curated_foods():
            names = [food.name, *(food.aka or [])]
            if any(key in n.casefold() for n in names):
                results.append({
                    "name": food.name,
                    "source": "curated",
                    "is_common_allergen": food.is_common_allergen,
                    "recommended_age_to_start": food.recommended_age_to_start,
                })
        return results[: max(limit, 1)]

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to search solid foods: {str(e)}")


async def log_solids(
    child_uid: str,
    foods: List[str],
    amount: str = "medium",
    reaction: Optional[str] = None,
    notes: Optional[str] = None,
    timestamp: Optional[str] = None,
    create_missing_foods: bool = False,
) -> Dict[str, Any]:
    """
    Log a solid food meal.

    Food names are matched case-insensitively against the child's custom foods and
    Huckleberry's curated food catalog (use search_solid_foods to find names).

    Args:
        child_uid: The child's unique identifier (from list_children)
        foods: List of food names eaten, e.g. ["Banana", "Oatmeal"]
        amount: Amount eaten for each food, e.g. "small" or "medium" (default "medium")
        reaction: Optional reaction - "LOVED", "MEH", "HATED", or "ALLERGIC"
        notes: Optional notes about the meal
        timestamp: When the meal happened in ISO format. Defaults to now.
        create_missing_foods: If True, foods not found in either catalog are created as
                              custom foods for this child. If False (default), unknown
                              foods cause an error.

    Returns:
        Dict with keys:
        - success (bool): True if the meal was logged
        - message (str): Human-readable confirmation
        - foods (list[dict]): Each with name and source ("custom" or "curated")
        - created_foods (list[str]): Names of custom foods that were created
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If foods is empty, reaction is invalid, or a food is unknown
                    (and create_missing_foods is False)
        Exception: When API fails
    """
    try:
        names = [f.strip() for f in foods if f and f.strip()]
        if not names:
            raise ValueError("At least one food is required")
        if reaction is not None:
            reaction = require_choice(reaction.upper(), SOLIDS_REACTIONS, "reaction")
        amount = (amount or "").strip() or "medium"

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        meal_dt = resolve_time(timestamp, tz)

        custom_foods = await api.list_solids_custom_foods(child_uid)
        curated_foods = await api.list_solids_curated_foods()

        references: List[SolidsFoodReference] = []
        created: List[str] = []
        missing: List[str] = []
        seen_ids: set[str] = set()
        for name in names:
            food = _match_food(name, custom_foods, curated_foods)
            if food is None:
                if not create_missing_foods:
                    missing.append(name)
                    continue
                food = await api.create_solids_custom_food(child_uid, name)
                custom_foods.append(food)
                created.append(food.name)
            if food.id in seen_ids:
                continue
            seen_ids.add(food.id)
            references.append(
                SolidsFoodReference(id=food.id, source=food.source, name=food.name, amount=amount)
            )

        if missing:
            raise ValueError(
                f"Unknown food(s): {', '.join(missing)}. Use search_solid_foods to find "
                "catalog names, or set create_missing_foods=True to add them as custom foods."
            )

        await api.log_solids(
            child_uid,
            start_time=meal_dt,
            foods=references,
            notes=notes or "",
            reaction=reaction,
        )

        return {
            "success": True,
            "message": f"Solids logged ({', '.join(r.name for r in references)}) for child {child_uid}",
            "foods": [{"name": r.name, "source": r.source} for r in references],
            "created_foods": created,
            "timestamp": timestamp_to_local_iso(meal_dt.timestamp(), tz),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log solids: {str(e)}")


def register_feeding_tools(mcp):
    """Register feeding tracking tools with FastMCP instance."""
    mcp.tool()(log_bottle_feeding)
    mcp.tool()(log_breastfeeding)
    mcp.tool()(start_breastfeeding)
    mcp.tool()(pause_feeding)
    mcp.tool()(resume_feeding)
    mcp.tool()(switch_feeding_side)
    mcp.tool()(complete_feeding)
    mcp.tool()(cancel_feeding)
    mcp.tool()(get_feeding_history)
    mcp.tool()(search_solid_foods)
    mcp.tool()(log_solids)
