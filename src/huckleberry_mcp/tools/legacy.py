"""Repair growth entries written by earlier versions of this server.

Versions of huckleberry-mcp before the huckleberry-api 0.5 upgrade wrote
imperial growth measurements with unit codes ``"lbs"`` and ``"in"``. The app
(and huckleberry-api 0.5's strict models) use ``"lbs.oz"`` and ``"ft.in"``
for the same decimal-pound / inch values. huckleberry-api validates the whole
``health/{child_uid}`` document before every health write, so a single legacy
``prefs.lastGrowthEntry`` makes log_growth, log_temperature and log_medicine
fail, and legacy history rows are skipped from health history.
"""

from typing import Any, Dict, List

from google.cloud.firestore_v1.field_path import FieldPath

from ..auth import get_authenticated_api
from .children import validate_child_uid

LEGACY_UNIT_FIXES = {
    "weightUnits": {"lbs": "lbs.oz"},
    "heightUnits": {"in": "ft.in"},
}

REPAIR_HINT = (
    " This child's health data contains growth entries written by an older version of "
    "huckleberry-mcp with legacy unit codes. Run repair_growth_units to fix them."
)


def _fixes_for(entry: Any) -> Dict[str, str]:
    """Return {field: new_value} for legacy unit codes in a growth entry dict."""
    if not isinstance(entry, dict):
        return {}
    fixes = {}
    for field, mapping in LEGACY_UNIT_FIXES.items():
        value = entry.get(field)
        if value in mapping:
            fixes[field] = mapping[value]
    return fixes


async def find_legacy_growth_units(api, child_uid: str) -> List[Dict[str, Any]]:
    """List every place a legacy growth unit code appears for this child.

    Returns entries of the form {"ref": <document reference>, "prefix": <field path parts
    leading to the growth entry>, "fixes": {field: new_value}}.
    """
    client = await api._get_firestore_client()
    health_ref = client.collection("health").document(child_uid)
    found: List[Dict[str, Any]] = []

    snapshot = await health_ref.get()
    root = snapshot.to_dict() or {}
    last_growth = (root.get("prefs") or {}).get("lastGrowthEntry")
    fixes = _fixes_for(last_growth)
    if fixes:
        found.append({"ref": health_ref, "prefix": ("prefs", "lastGrowthEntry"), "fixes": fixes})

    async for doc in health_ref.collection("data").stream():
        data = doc.to_dict() or {}
        doc_ref = health_ref.collection("data").document(doc.id)
        if data.get("multi"):
            for key, entry in (data.get("data") or {}).items():
                fixes = _fixes_for(entry)
                if fixes:
                    found.append({"ref": doc_ref, "prefix": ("data", key), "fixes": fixes})
        else:
            fixes = _fixes_for(data)
            if fixes:
                found.append({"ref": doc_ref, "prefix": (), "fixes": fixes})

    return found


async def has_legacy_last_growth(api, child_uid: str) -> bool:
    """Cheap check: does prefs.lastGrowthEntry carry a legacy unit code?"""
    client = await api._get_firestore_client()
    snapshot = await client.collection("health").document(child_uid).get()
    root = snapshot.to_dict() or {}
    return bool(_fixes_for((root.get("prefs") or {}).get("lastGrowthEntry")))


async def health_error_message(child_uid: str, error: Exception) -> str:
    """Append the repair hint to an error when legacy growth units are the likely cause."""
    message = str(error)
    if "lbs.oz" in message or "ft.in" in message:
        return message + REPAIR_HINT
    try:
        api = await get_authenticated_api()
        if await has_legacy_last_growth(api, child_uid):
            return message + REPAIR_HINT
    except Exception:
        pass
    return message


async def repair_growth_units(child_uid: str, dry_run: bool = True) -> Dict[str, Any]:
    """
    Fix growth entries saved by older versions of this server with legacy unit codes.

    Older versions saved imperial measurements with weight unit "lbs" and height unit "in".
    The Huckleberry app uses "lbs.oz" and "ft.in" for the same values. Until fixed, logging
    growth, temperature or medicine fails for the child, and those entries are missing from
    growth/health history. Only the unit codes are changed; measurement values are untouched.

    Args:
        child_uid: The child's unique identifier (from list_children)
        dry_run: If True (default), only report what would change. Set False to apply the fix.

    Returns:
        Dict with keys:
        - dry_run (bool): Whether this was a dry run
        - entries_found (int): Number of growth entries with legacy unit codes
        - entries_fixed (int): Number of entries updated (0 on a dry run)
        - message (str): Human-readable summary

    Raises:
        ValueError: If child_uid is invalid
        Exception: When API fails
    """
    try:
        await validate_child_uid(child_uid)
        api = await get_authenticated_api()

        found = await find_legacy_growth_units(api, child_uid)
        fixed = 0
        if not dry_run:
            for item in found:
                await item["ref"].update({
                    FieldPath(*item["prefix"], field).to_api_repr(): value
                    for field, value in item["fixes"].items()
                })
                fixed += 1

        if not found:
            message = "No legacy growth unit codes found; nothing to repair."
        elif dry_run:
            message = (
                f"Found {len(found)} growth entr{'y' if len(found) == 1 else 'ies'} with legacy unit "
                "codes. Call again with dry_run=False to fix them."
            )
        else:
            message = f"Fixed unit codes on {fixed} growth entr{'y' if fixed == 1 else 'ies'}."

        return {
            "dry_run": dry_run,
            "entries_found": len(found),
            "entries_fixed": fixed,
            "message": message,
        }

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to repair growth units: {str(e)}")


def register_legacy_tools(mcp):
    """Register data-repair tools with FastMCP instance."""
    mcp.tool()(repair_growth_units)
