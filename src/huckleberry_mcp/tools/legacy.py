"""Convert growth entries written by earlier versions of this server.

Versions of huckleberry-mcp before the huckleberry-api 0.5 upgrade wrote
imperial growth with unit codes ``"lbs"`` (decimal pounds) and ``"in"``
(inches). The Huckleberry app reads those correctly, but huckleberry-api 0.5
only accepts the codes the app itself writes: ``"lbs.oz"`` (decimal pounds)
and ``"ft.in"`` (decimal feet). Because the library validates the whole
``health/{child_uid}`` document before every health write, a single such
``prefs.lastGrowthEntry`` makes log_growth, log_temperature and log_medicine
fail, and such history rows are skipped from health history.

Converting keeps every measurement the same: weights are unchanged and
heights in inches are re-expressed in feet (divided by 12).
"""

from typing import Any, Dict, List

from google.cloud.firestore_v1.field_path import FieldPath

from ..auth import get_authenticated_api
from .children import validate_child_uid
from .errors import tool_errors

# unit field -> (legacy code, app code, value field, factor applied to the stored value)
# "lbs" values are decimal pounds - the same thing the app stores under "lbs.oz".
# "in" values are inches; the app's own "ft.in" stores decimal feet, so divide by 12.
LEGACY_UNIT_FIXES = {
    "weightUnits": ("lbs", "lbs.oz", "weight", 1.0),
    "heightUnits": ("in", "ft.in", "height", 1 / 12),
}

REPAIR_HINT = (
    " This child's health data contains growth entries saved by an older version of "
    "huckleberry-mcp in a unit format the current huckleberry-api library can't read. "
    "Run repair_growth_units to convert them (measurements stay the same)."
)


def _fixes_for(entry: Any) -> Dict[str, Any]:
    """Return {field: new_value} that converts a legacy growth entry dict to app units."""
    if not isinstance(entry, dict):
        return {}
    fixes: Dict[str, Any] = {}
    for unit_field, (legacy, current, value_field, factor) in LEGACY_UNIT_FIXES.items():
        if entry.get(unit_field) != legacy:
            continue
        fixes[unit_field] = current
        value = entry.get(value_field)
        if isinstance(value, (int, float)) and factor != 1.0:
            fixes[value_field] = float(value) * factor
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
            batch = data.get("data")
            if not isinstance(batch, dict):
                continue  # list-shaped batches can't be updated in place by field path
            for key, entry in batch.items():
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


async def health_error_message(child_uid: str | None, error: Exception) -> str:
    """Append the repair hint to an error when legacy growth units are the likely cause."""
    message = str(error)
    if "lbs.oz" in message or "ft.in" in message:
        return message + REPAIR_HINT
    if child_uid is None:
        return message
    try:
        api = await get_authenticated_api()
        if await has_legacy_last_growth(api, child_uid):
            return message + REPAIR_HINT
    except Exception:
        pass
    return message


@tool_errors("repair growth units")
async def repair_growth_units(child_uid: str, dry_run: bool = True) -> Dict[str, Any]:
    """
    Convert growth entries saved by older versions of this server to the format the
    current huckleberry-api library accepts.

    Older versions saved imperial measurements with unit codes "lbs" and "in". The app reads
    those fine, but the library only accepts the app's own codes, "lbs.oz" (decimal pounds)
    and "ft.in" (decimal feet). Until converted, logging growth, temperature or medicine fails
    for the child, and those entries are missing from growth/health history. Measurements stay
    the same: weights and head sizes are unchanged; heights in inches are stored as feet.

    Args:
        child_uid: The child's unique identifier (from list_children)
        dry_run: If True (default), only report what would change. Set False to convert.

    Returns:
        Dict with keys:
        - dry_run (bool): Whether this was a dry run
        - entries_found (int): Number of growth entries in the older unit format
        - entries_fixed (int): Number of entries converted (0 on a dry run)
        - message (str): Human-readable summary

    Raises:
        ValueError: If child_uid is invalid
        Exception: When API fails
    """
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
        message = "No growth entries in the older unit format found; nothing to convert."
    elif dry_run:
        message = (
            f"Found {len(found)} growth entr{'y' if len(found) == 1 else 'ies'} in the older unit "
            "format. Call again with dry_run=False to convert them."
        )
    else:
        message = f"Converted {fixed} growth entr{'y' if fixed == 1 else 'ies'}."

    return {
        "dry_run": dry_run,
        "entries_found": len(found),
        "entries_fixed": fixed,
        "message": message,
    }


def register_legacy_tools(mcp):
    """Register data-repair tools with FastMCP instance."""
    mcp.tool()(repair_growth_units)
