"""Temperature and medicine tracking tools for Huckleberry MCP server."""

import typing
from typing import Any, Dict, List, Optional

from huckleberry_api.firebase_types import (
    FirebaseMedicationTypeDocument,
    HealthDataMode,
    MedicationUnits,
    TemperatureUnits,
)

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import optional_choice, require_choice, resolve_date_range, resolve_time, timestamp_to_local_iso
from .children import validate_child_uid
from .errors import tool_errors
from .growth import growth_reading
from .history import read_history, skipped_for_mode, skipped_warning
from .timers import ensure_tracker_document

TEMPERATURE_UNITS: tuple[TemperatureUnits, ...] = typing.get_args(TemperatureUnits)
MEDICINE_UNITS: tuple[MedicationUnits, ...] = typing.get_args(MedicationUnits)
HEALTH_ENTRY_TYPES: tuple[HealthDataMode, ...] = typing.get_args(HealthDataMode)


@tool_errors("log temperature", health=True)
async def log_temperature(
    child_uid: str,
    temperature: float,
    units: str = "F",
    notes: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a body-temperature measurement.

    Args:
        child_uid: The child's unique identifier (from list_children)
        temperature: Temperature value
        units: "F" (Fahrenheit, default) or "C" (Celsius)
        notes: Optional notes
        timestamp: When it was measured in ISO format. Defaults to now.

    Returns:
        Dict with keys:
        - success (bool): True if logged
        - message (str): Human-readable confirmation
        - temperature (float): Logged value
        - units (str): "F" or "C"
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If units is invalid or temperature is not positive
        Exception: When API fails
    """
    temp_units = require_choice(units.upper(), TEMPERATURE_UNITS, "units")
    if temperature <= 0:
        raise ValueError("temperature must be a positive number")

    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    tz = get_user_timezone()
    measured_dt = resolve_time(timestamp, tz)
    await ensure_tracker_document(api, "health", child_uid)

    await api.log_temperature(
        child_uid,
        start_time=measured_dt,
        amount=float(temperature),
        units=temp_units,
        notes=notes or None,
    )

    return {
        "success": True,
        "message": f"Logged temperature {temperature}°{temp_units} for child {child_uid}",
        "temperature": temperature,
        "units": temp_units,
        "timestamp": timestamp_to_local_iso(measured_dt.timestamp(), tz),
    }


@tool_errors("list medicines")
async def list_medicines(child_uid: str) -> List[Dict[str, Any]]:
    """
    List the medicines saved for a child (the names selectable in the app).

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        List of dicts, each containing:
        - name (str): Medicine name (use with log_medicine)
        - last_amount (float | None): Most recently recorded dose amount, if any
        - last_units (str | None): Units of that dose, if any

    Raises:
        Exception: When API fails
    """
    await validate_child_uid(child_uid)
    api = await get_authenticated_api()

    result = []
    for medicine in await api.list_medicine_types(child_uid):
        last = medicine.lastTake
        result.append({
            "name": medicine.name,
            "last_amount": last.amount if last else None,
            "last_units": last.units if last else None,
        })
    return result


@tool_errors("log medicine", health=True)
async def log_medicine(
    child_uid: str,
    medicine_name: str,
    amount: Optional[float] = None,
    units: Optional[str] = None,
    notes: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Log a medicine dose.

    The medicine is matched case-insensitively against the child's saved medicines
    (see list_medicines). If no saved medicine has that name, it is added.

    Args:
        child_uid: The child's unique identifier (from list_children)
        medicine_name: Medicine name, e.g. "Vitamin D" or "Tylenol"
        amount: Optional dose amount (requires units)
        units: Dose units - "ml", "oz", "tsp", or "drops" (required if amount is given)
        notes: Optional notes
        timestamp: When it was given in ISO format. Defaults to now.

    Returns:
        Dict with keys:
        - success (bool): True if logged
        - message (str): Human-readable confirmation
        - medicine_name (str): Name of the medicine logged
        - created_medicine (bool): True if the medicine was newly added for this child
        - amount (float | None), units (str | None)
        - timestamp (str): Logged time in local ISO format

    Raises:
        ValueError: If medicine_name is empty, units is invalid, or amount is given without units
        Exception: When API fails
    """
    name = (medicine_name or "").strip()
    if not name:
        raise ValueError("medicine_name must not be empty")
    dose_units = optional_choice(units.lower() if units else None, MEDICINE_UNITS, "units")
    if amount is not None:
        if amount < 0:
            raise ValueError("amount must not be negative")
        if dose_units is None:
            raise ValueError("units is required when amount is provided")

    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    tz = get_user_timezone()
    given_dt = resolve_time(timestamp, tz)
    await ensure_tracker_document(api, "health", child_uid)

    medicine: FirebaseMedicationTypeDocument | None = None
    for candidate in await api.list_medicine_types(child_uid):
        if candidate.name.strip().casefold() == name.casefold():
            medicine = candidate
            break
    created = medicine is None
    if medicine is None:
        medicine = await api.create_medicine_type(child_uid, name)

    await api.log_medicine(
        child_uid,
        start_time=given_dt,
        medicine_type=medicine,
        amount=amount,
        units=dose_units,
        notes=notes or "",
    )

    dose = f" ({amount} {dose_units})" if amount is not None else ""
    return {
        "success": True,
        "message": f"Logged {medicine.name}{dose} for child {child_uid}",
        "medicine_name": medicine.name,
        "created_medicine": created,
        "amount": amount,
        "units": dose_units,
        "timestamp": timestamp_to_local_iso(given_dt.timestamp(), tz),
    }


@tool_errors("get health history")
async def get_health_history(
    child_uid: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    entry_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Get temperature, medicine and growth history for a child.

    Args:
        child_uid: The child's unique identifier (from list_children)
        start_date: Start date in ISO format (YYYY-MM-DD), defaults to 30 days ago
        end_date: End date in ISO format (YYYY-MM-DD, inclusive), defaults to now
        entry_type: Optional filter - "temperature", "medication", or "growth"
                    (omitted, null or "" means all types)

    Returns:
        List of dicts sorted by time. Every entry has:
        - type (str): "temperature", "medication" or "growth"
        - timestamp (str): Time in local ISO format
        Temperature entries: temperature (float), units (str), notes (str | None)
        Medication entries: medicine_name (str), amount (float), units (str | None), notes (str)
        Growth entries: same fields as get_growth_history (heights in inches or cm)

        If some stored entries can't be read (values the huckleberry-api library doesn't
        recognize), every readable entry is still returned and one final item is appended:
        {"warning": str, "skipped": [{"time": str | None, "mode": str | None, "problem": str}, ...]}
        (at most 20 listed; "more_skipped": int counts any others).
        Tell the user about it rather than ignoring it.

    Raises:
        ValueError: If entry_type or a date is invalid
        Exception: When API fails
    """
    type_filter = optional_choice(entry_type, HEALTH_ENTRY_TYPES, "entry_type")

    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    tz = get_user_timezone()
    range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=30)

    entries, skipped = await read_history(api, "health", child_uid, range_start, range_end, tz)

    result = []
    for entry in sorted(entries, key=lambda e: float(e.start)):
        if type_filter is not None and entry.mode != type_filter:
            continue
        item: Dict[str, Any] = {
            "type": entry.mode,
            "timestamp": timestamp_to_local_iso(entry.start, tz),
        }
        if entry.mode == "temperature":
            item.update({"temperature": entry.amount, "units": entry.units, "notes": entry.notes})
        elif entry.mode == "medication":
            item.update({
                "medicine_name": entry.medication_name,
                "amount": entry.amount,
                "units": entry.units,
                "notes": entry.notes,
            })
        elif entry.mode == "growth":
            item.update(growth_reading(entry))
        result.append(item)

    return result + skipped_warning(skipped_for_mode(skipped, type_filter))


def register_health_tools(mcp):
    """Register temperature and medicine tools with FastMCP instance."""
    mcp.tool()(log_temperature)
    mcp.tool()(list_medicines)
    mcp.tool()(log_medicine)
    mcp.tool()(get_health_history)
