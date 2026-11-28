"""Growth tracking tools for Huckleberry MCP server."""

from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import require_choice, resolve_date_range, resolve_time, timestamp_to_local_iso
from .children import validate_child_uid
from .timers import ensure_tracker_document
from .legacy import REPAIR_HINT, has_legacy_last_growth, health_error_message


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
        weight: Weight measurement (lbs if imperial, kg if metric) (optional)
        height: Height measurement (inches if imperial, cm if metric) (optional)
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
    try:
        require_choice(units, ("imperial", "metric"), "units")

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
            height=height,
            head=head,
            units=units,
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

    except ValidationError as e:
        # Raised by huckleberry-api when stored data doesn't match its schema
        raise Exception(f"Failed to log growth measurements: {await health_error_message(child_uid, e)}")
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log growth measurements: {await health_error_message(child_uid, e)}")


async def get_latest_growth(child_uid: str) -> Dict[str, Any]:
    """
    Get the latest growth measurements for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        Dict with keys (when measurements exist):
        - weight (float | None): Latest weight value
        - height (float | None): Latest height value
        - head (float | None): Latest head circumference
        - weight_units (str | None): "kg" or "lbs.oz" (imperial)
        - height_units (str | None): "cm" or "ft.in" (imperial)
        - head_units (str | None): "hcm" (cm) or "hin" (inches)
        - timestamp (str): Measurement time in local ISO format

        OR when no measurements exist:
        - message (str): "No growth measurements found for this child"

    Raises:
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()

        growth = await api.get_latest_growth(child_uid)

        if growth is None and await has_legacy_last_growth(api, child_uid):
            raise Exception("Latest growth entry uses legacy unit codes." + REPAIR_HINT)
        if growth is None or (growth.weight is None and growth.height is None and growth.head is None):
            return {
                "message": "No growth measurements found for this child"
            }

        return {
            "weight": growth.weight,
            "height": growth.height,
            "head": growth.head,
            "weight_units": growth.weightUnits,
            "height_units": growth.heightUnits,
            "head_units": growth.headUnits,
            "timestamp": timestamp_to_local_iso(growth.start, get_user_timezone()),
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get latest growth: {str(e)}")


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
        - weight_units (str | None), height_units (str | None), head_units (str | None)

    Raises:
        ValueError: If a date is malformed
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=30)

        entries = await api.list_health_entries(child_uid, range_start, range_end)

        result = []
        for entry in sorted(entries, key=lambda e: float(e.start)):
            if entry.mode != "growth":
                continue
            result.append({
                "timestamp": timestamp_to_local_iso(entry.start, tz),
                "weight": entry.weight,
                "height": entry.height,
                "head": entry.head,
                "weight_units": entry.weightUnits,
                "height_units": entry.heightUnits,
                "head_units": entry.headUnits,
            })

        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get growth history: {str(e)}")


def register_growth_tools(mcp):
    """Register growth tracking tools with FastMCP instance."""
    mcp.tool()(log_growth)
    mcp.tool()(get_latest_growth)
    mcp.tool()(get_growth_history)
