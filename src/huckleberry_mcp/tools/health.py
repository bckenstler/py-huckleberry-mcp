"""Temperature and medicine tracking tools for Huckleberry MCP server."""

import typing
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from huckleberry_api.firebase_types import MedicationUnits, TemperatureUnits

from ..auth import get_authenticated_api, get_user_timezone
from ..utils import require_choice, resolve_date_range, resolve_time, timestamp_to_local_iso
from .children import validate_child_uid
from .timers import ensure_tracker_document
from .legacy import health_error_message

TEMPERATURE_UNITS = typing.get_args(TemperatureUnits)
MEDICINE_UNITS = typing.get_args(MedicationUnits)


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
    try:
        units = require_choice(units.upper(), TEMPERATURE_UNITS, "units")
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
            units=units,
            notes=notes or None,
        )

        return {
            "success": True,
            "message": f"Logged temperature {temperature}°{units} for child {child_uid}",
            "temperature": temperature,
            "units": units,
            "timestamp": timestamp_to_local_iso(measured_dt.timestamp(), tz),
        }

    except ValidationError as e:
        # Raised by huckleberry-api when stored data doesn't match its schema
        raise Exception(f"Failed to log temperature: {await health_error_message(child_uid, e)}")
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log temperature: {await health_error_message(child_uid, e)}")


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
    try:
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

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to list medicines: {str(e)}")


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
    try:
        name = (medicine_name or "").strip()
        if not name:
            raise ValueError("medicine_name must not be empty")
        if units is not None:
            units = require_choice(units.lower(), MEDICINE_UNITS, "units")
        if amount is not None:
            if amount < 0:
                raise ValueError("amount must not be negative")
            if units is None:
                raise ValueError("units is required when amount is provided")

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        given_dt = resolve_time(timestamp, tz)
        await ensure_tracker_document(api, "health", child_uid)

        medicine = None
        for candidate in await api.list_medicine_types(child_uid):
            if candidate.name.strip().casefold() == name.casefold():
                medicine = candidate
                break
        created = medicine is None
        if created:
            medicine = await api.create_medicine_type(child_uid, name)

        await api.log_medicine(
            child_uid,
            start_time=given_dt,
            medicine_type=medicine,
            amount=amount,
            units=units,
            notes=notes or "",
        )

        dose = f" ({amount} {units})" if amount is not None else ""
        return {
            "success": True,
            "message": f"Logged {medicine.name}{dose} for child {child_uid}",
            "medicine_name": medicine.name,
            "created_medicine": created,
            "amount": amount,
            "units": units,
            "timestamp": timestamp_to_local_iso(given_dt.timestamp(), tz),
        }

    except ValidationError as e:
        # Raised by huckleberry-api when stored data doesn't match its schema
        raise Exception(f"Failed to log medicine: {await health_error_message(child_uid, e)}")
    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to log medicine: {await health_error_message(child_uid, e)}")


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

    Returns:
        List of dicts sorted by time. Every entry has:
        - type (str): "temperature", "medication" or "growth"
        - timestamp (str): Time in local ISO format
        Temperature entries: temperature (float), units (str), notes (str | None)
        Medication entries: medicine_name (str), amount (float), units (str | None), notes (str)
        Growth entries: weight, height, head (float | None) and their *_units

    Raises:
        ValueError: If entry_type or a date is invalid
        Exception: When API fails
    """
    try:
        if entry_type is not None:
            require_choice(entry_type, ("temperature", "medication", "growth"), "entry_type")

        await validate_child_uid(child_uid)
        api = await get_authenticated_api()
        tz = get_user_timezone()
        range_start, range_end = resolve_date_range(start_date, end_date, tz, default_days=30)

        entries = await api.list_health_entries(child_uid, range_start, range_end)

        result = []
        for entry in sorted(entries, key=lambda e: float(e.start)):
            if entry_type is not None and entry.mode != entry_type:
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
                item.update({
                    "weight": entry.weight,
                    "height": entry.height,
                    "head": entry.head,
                    "weight_units": entry.weightUnits,
                    "height_units": entry.heightUnits,
                    "head_units": entry.headUnits,
                })
            result.append(item)

        return result

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to get health history: {str(e)}")


def register_health_tools(mcp):
    """Register temperature and medicine tools with FastMCP instance."""
    mcp.tool()(log_temperature)
    mcp.tool()(list_medicines)
    mcp.tool()(log_medicine)
    mcp.tool()(get_health_history)
