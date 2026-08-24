"""Child management tools for Huckleberry MCP server."""

import asyncio
import time
from typing import Any, Dict, List, Optional
from ..auth import get_authenticated_api


# Every tool calls validate_child_uid() before doing its real work, so an
# uncached lookup adds a network round trip to all of them. The child list
# changes rarely, so a short TTL removes that cost without going stale in
# practice. Staleness that does matter is handled at the call sites:
# list_children() always refreshes, and validate_child_uid() retries a miss
# against a fresh list before rejecting it.
_CHILDREN_TTL_SECONDS = 300

_children_cache: Optional[List[Dict[str, Any]]] = None
_children_cached_at: float = 0.0
_children_lock = asyncio.Lock()


def _reset_children_cache() -> None:
    """Drop the cached child list. Used by tests."""
    global _children_cache, _children_cached_at
    _children_cache = None
    _children_cached_at = 0.0


def _cache_is_fresh() -> bool:
    return (
        _children_cache is not None
        and time.monotonic() - _children_cached_at < _CHILDREN_TTL_SECONDS
    )


async def _fetch_children(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Return the raw child list from the API, cached for a short TTL."""
    global _children_cache, _children_cached_at

    if not force_refresh and _cache_is_fresh():
        return _children_cache

    async with _children_lock:
        # Another caller may have refreshed the cache while we waited.
        if not force_refresh and _cache_is_fresh():
            return _children_cache

        api = await get_authenticated_api()
        children = api.get_children()

        _children_cache = children
        _children_cached_at = time.monotonic()
        return children


async def list_children() -> List[Dict[str, Any]]:
    """
    List all child profiles registered in the Huckleberry account.

    Use this tool first to get child_uid values needed by other tools.

    Returns:
        List of dicts, each containing:
        - uid (str): Unique identifier for the child, required by all other tools
        - name (str): Child's display name
        - birth_date (str): Child's birth date in ISO format

    Raises:
        Exception: When API authentication fails or request errors
    """
    try:
        # Always refresh: this is an explicit request to see the current list,
        # so it should reflect children added in the app moments ago.
        children = await _fetch_children(force_refresh=True)

        result = []
        for child in children:
            result.append({
                "uid": child.get("uid"),
                "name": child.get("name"),
                # The API field is "birthday", not "birthDate".
                "birth_date": child.get("birthday"),
            })

        return result

    except Exception as e:
        raise Exception(f"Failed to list children: {str(e)}")


async def get_child_name(child_uid: str) -> Optional[str]:
    """
    Get a child's name from their UID.

    Args:
        child_uid: The child's unique identifier (from list_children)

    Returns:
        The child's name as a string, or None if child_uid not found

    Raises:
        Exception: When API authentication fails or request errors
    """
    try:
        children = await _fetch_children()

        for child in children:
            if child.get("uid") == child_uid:
                return child.get("name")

        # Not in the cached list: it may be a child added since we last looked.
        for child in await _fetch_children(force_refresh=True):
            if child.get("uid") == child_uid:
                return child.get("name")

        return None

    except Exception as e:
        raise Exception(f"Failed to get child name: {str(e)}")


async def validate_child_uid(child_uid: str) -> bool:
    """
    Validate that a child_uid exists.

    Args:
        child_uid: The child's unique identifier

    Returns:
        True if valid, raises exception otherwise
    """
    try:
        children = await _fetch_children()
        valid_uids = [child.get("uid") for child in children]

        if child_uid not in valid_uids:
            # Don't reject on a stale list: a child added since the last fetch
            # would otherwise be unusable until the TTL expired.
            children = await _fetch_children(force_refresh=True)
            valid_uids = [child.get("uid") for child in children]

        if child_uid not in valid_uids:
            raise ValueError(
                f"Invalid child_uid '{child_uid}'. "
                f"Valid UIDs: {', '.join(valid_uids)}"
            )

        return True

    except ValueError:
        raise
    except Exception as e:
        raise Exception(f"Failed to validate child_uid: {str(e)}")


def register_children_tools(mcp):
    """Register child management tools with FastMCP instance."""
    mcp.tool()(list_children)
    mcp.tool()(get_child_name)


