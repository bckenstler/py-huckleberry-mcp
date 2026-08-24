"""Main MCP server entry point for Huckleberry baby tracking."""

import sys
import asyncio
import traceback
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from fastmcp import FastMCP

from huckleberry_mcp.tools.children import register_children_tools
from huckleberry_mcp.tools.sleep import register_sleep_tools
from huckleberry_mcp.tools.feeding import register_feeding_tools
from huckleberry_mcp.tools.diaper import register_diaper_tools
from huckleberry_mcp.tools.growth import register_growth_tools


def _load_env() -> None:
    """Load credentials from a .env file, if one exists.

    Variables already present in the environment always win, so an MCP client's
    `env` block takes precedence over .env.
    """
    # Source checkout: .env at the project root, next to pyproject.toml.
    # MCP clients launch the server with an arbitrary working directory, so
    # resolve this relative to the package rather than to the cwd.
    project_env = Path(__file__).resolve().parents[2] / ".env"
    if project_env.is_file():
        load_dotenv(project_env, override=False)
        return

    # Installed as a package: fall back to searching upward from the cwd.
    found = find_dotenv(usecwd=True)
    if found:
        load_dotenv(found, override=False)


_load_env()

# Create FastMCP server instance
mcp = FastMCP("huckleberry-mcp")

# Register all tools from modules
register_children_tools(mcp)
register_sleep_tools(mcp)
register_feeding_tools(mcp)
register_diaper_tools(mcp)
register_growth_tools(mcp)


async def main():
    """Main entry point for the MCP server."""
    try:
        print("Initializing Huckleberry MCP server...", file=sys.stderr)
        print("Server ready and waiting for requests", file=sys.stderr)

        # Run the server using FastMCP's async method
        # Authentication will happen lazily when tools are called
        await mcp.run_async()

    except Exception:
        traceback.print_exc()
        sys.exit(1)


def run():
    """Entry point for the CLI command."""
    asyncio.run(main())


if __name__ == "__main__":
    run()
