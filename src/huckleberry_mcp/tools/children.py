"""Child management tools for Huckleberry MCP server."""

from typing import Any, Dict, List, Optional
from ..auth import get_authenticated_api


async def _get_child_refs(api) -> list:
    """Return the account's child references (users/{uid}.childList)."""
    user = await api.get_user()
    if user is None:
        raise Exception("User profile not found for this account")
    return list(user.childList)


async def list_children() -> List[Dict[str, Any]]:
    """
    List all child profiles registered in the Huckleberry account.

    Use this tool first to get child_uid values needed by other tools.

    Returns:
        List of dicts, each containing:
        - uid (str): Unique identifier for the child, required by all other tools
        - name (str | None): Child's display name
        - birth_date (str | None): Child's birth date as stored by the app

    Raises:
        Exception: When API authentication fails or request errors
    """
    try:
        api = await get_authenticated_api()
        refs = await _get_child_refs(api)

        result = []
        for ref in refs:
            child = await api.get_child(ref.cid)
            name = (child.childsName if child else None) or ref.nickname
            birth_date = child.birthdate if child else None
            result.append({
                "uid": ref.cid,
                "name": name,
                "birth_date": str(birth_date) if birth_date is not None else None,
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
        api = await get_authenticated_api()
        refs = await _get_child_refs(api)

        for ref in refs:
            if ref.cid == child_uid:
                child = await api.get_child(child_uid)
                return (child.childsName if child else None) or ref.nickname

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
        api = await get_authenticated_api()
        refs = await _get_child_refs(api)

        valid_uids = [ref.cid for ref in refs]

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
