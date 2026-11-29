"""Growth tracking tools for Huckleberry MCP server."""

from typing import Any, Dict, List, Literal, Optional

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import require_choice, resolve_date_range, resolve_time, timestamp_to_local_iso
from .children import validate_child_uid
from .errors import tool_errors
from .history import read_history, skipped_for_mode, skipped_warning
from .legacy import REPAIR_HINT, has_legacy_last_growth
from .timers import ensure_tracker_document

# How the Huckleberry app stores imperial growth (verified against app-entered data):
#   weightUnits "lbs.oz" -> decimal pounds (6 lb 3 oz is stored as 6.1875)
#   heightUnits "ft.in"  -> decimal FEET   (18.5 in is stored as 1.5417)
#   headUnits   "hin"    -> inches
# huckleberry-api writes the height value as given, so imperial heights must be
# converted from inches to feet before logging, and back to inches when reading.
INCHES_PER_FOOT = 12.0
MEASUREMENT_SYSTEMS: tuple[Literal["imperial", "metric"], ...] = ("imperial", "metric")

_UNIT_LABELS = {"kg": "kg", "lbs.oz": "lb", "cm": "cm", "ft.in": "in", "hcm": "cm", "hin": "in"}


def _format_pounds(pounds: float) -> str:
    whole = int(pounds)
    ounces = round((pounds - whole) * 16, 1)
    if ounces >= 16:
        whole, ounces = whole + 1, 0.0
    return f"{whole} lb {ounces:g} oz"


def growth_reading(entry) -> Dict[str, Any]:
    """Present a stored growth entry in everyday units (lb / in / kg / cm)."""
    height = entry.height
    if height is not None and entry.heightUnits == "ft.in":
        height = round(float(height) * INCHES_PER_FOOT, 2)
    weight_display = None
    if entry.weight is not None and entry.weightUnits == "lbs.oz":
        weight_display = _format_pounds(float(entry.weight))
    return {
        "weight": entry.weight,
        "height": height,
        "head": entry.head,
        "weight_units": _UNIT_LABELS.get(entry.weightUnits, entry.weightUnits),
        "height_units": _UNIT_LABELS.get(entry.heightUnits, entry.heightUnits),
        "head_units": _UNIT_LABELS.get(entry.headUnits, entry.headUnits),
        "weight_display": weight_display,
    }


@tool_errors("log growth measurements", health=True)
async def log_growth(
    child_uid: str,
    weight: Optional[float] = None,
    height: Optional[float] = None,
    head: Optional[float] = None,
    units: str = "imperial",
    timestamp: Optional[str] = None
) -> Dict[str, Any]:
    """
    Log growth measurements.

    At least one measurement (weight, height, or head) must be provided.

    Args:
        child_uid: The child's unique identifier (from list_children)
        weight: Weight measurement (decimal pounds if imperial - e.g. 6 lb 3 oz is 6.1875 -
                or kg if metric) (optional)
        height: Height/length measurement (inches if imperial, cm if metric) (optional)
        head: Head circumference (inches if imperial, cm if metric) (optional)
        units: Measurement system - "imperial" or "metric" (default "imperial")
        timestamp: Optional timestamp in ISO format for retroactive logging. If not provided, uses current time.

    Returns:
        Dict with keys:
        - success (bool): True if measurements were logged
        - message (str): Human-readable confirmation with recorded values
        - weight (float | None): Logged weight value, None if not provided
        - height (float | None): Logged height value, None if not provided
        - head (float | None): Logged head circumference, None if not provided
        - units (str): Measurement system used ("imperial" or "metric")
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If units is invalid, no measurements provided, or a measurement is not positive
        Exception: When API fails
    """
    system = require_choice(units, MEASUREMENT_SYSTEMS, "units")

    provided = {k: v for k, v in (("weight", weight), ("height", height), ("head", head)) if v is not None}
    if not provided:
        raise ValueError(
            "At least one measurement (weight, height, or head) must be provided."
        )
    for name, value in provided.items():
        if value <= 0:
            raise ValueError(f"{name} must be a positive number")

    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    tz = get_user_timezone()
    measured_dt = resolve_time(timestamp, tz)
    await ensure_tracker_document(api, "health", child_uid)

    await api.log_growth(
        child_uid,
        start_time=measured_dt,
        weight=weight,
        # The app stores imperial height in decimal feet
        height=height / INCHES_PER_FOOT if (height is not None and system == "imperial") else height,
        head=head,
        units=system,
    )

    measurements = []
    if weight is not None:
        measurements.append(f"weight: {weight}{'lbs' if units == 'imperial' else 'kg'}")
    if height is not None:
        measurements.append(f"height: {height}{'in' if units == 'imperial' else 'cm'}")
    if head is not None:
        measurements.append(f"head: {head}{'in' if units == 'imperial' else 'cm'}")

    return {
        "success": True,
        "message": f"Logged growth measurements ({', '.join(measurements)}) for child {child_uid}",
        "weight": weight,
        "height": height,
        "head": head,
        "units": units,
        "timestamp": timestamp_to_local_iso(measured_dt.timestamp(), tz),
    }


@tool_errors("get latest growth")
async def get_latest_growth(child_uid: str) -> Dict[str, Any]:
    """
    Get the latest growth measurements for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys (when measurements exist):
        - weight (float | None): Latest weight (decimal pounds or kg)
        - height (float | None): Latest height (inches or cm)
        - head (float | None): Latest head circumference (inches or cm)
        - weight_units (str | None): "lb" or "kg"
        - height_units (str | None): "in" or "cm"
        - head_units (str | None): "in" or "cm"
        - weight_display (str | None): Imperial weight as pounds and ounces, e.g. "6 lb 3 oz"
        - timestamp (str): Measurement time in local ISO format

        OR when no measurements exist:
        - message (str): "No growth measurements found for this child"

    Raises:
        Exception: When API fails
    """
    await validate_child_uid(child_uid)
    api = await get_authenticated_api()

    growth = await api.get_latest_growth(child_uid)

    if growth is None and await has_legacy_last_growth(api, child_uid):
        raise Exception("The latest growth entry is in the older unit format." + REPAIR_HINT)
    if growth is None or (growth.weight is None and growth.height is None and growth.head is None):
        return {
            "message": "No growth measurements found for this child"
        }

    return {
        **growth_reading(growth),
        "timestamp": timestamp_to_local_iso(growth.start, get_user_timezone()),
    }


@tool_errors("get growth history")
async def get_growth_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Get growth measurement history for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 30 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now

    Returns:
        List of dicts sorted by time, each containing:
        - timestamp (str): Measurement time in local ISO format
        - weight (float | None), height (float | None), head (float | None)
        - weight_units, height_units, head_units (str | None): "lb"/"kg", "in"/"cm", "in"/"cm"
        - weight_display (str | None): Imperial weight as pounds and ounces

        If some stored entries can't be read (values the huckleberry-api library doesn't
        recognize), every readable entry is still returned and one final item is appended:
        {"warning": str, "skipped": [{"time": str | None, "mode": str | None, "problem": str}, ...]}
        (at most 20 listed; "more_skipped": int counts any others).
        Tell the user about it rather than ignoring it.

    Raises:
        ValueError: If a date is malformed
        Exception: When API fails
    """
    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    tz = get_user_timezone()
    range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=30)

    entries, skipped = await read_history(api, "health", child_uid, range_start, range_end, tz)

    result = []
    for entry in sorted(entries, key=lambda e: float(e.start)):
        if entry.mode != "growth":
            continue
        result.append({
            "timestamp": timestamp_to_local_iso(entry.start, tz),
            **growth_reading(entry),
        })

    return result + skipped_warning(skipped_for_mode(skipped, "growth"))


def register_growth_tools(mcp):
    """Register growth tracking tools with FastMCP instance."""
    mcp.tool()(log_growth)
    mcp.tool()(get_latest_growth)
    mcp.tool()(get_growth_history)
