"""Authentication handler for Huckleberry API."""

import asyncio
import os
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from huckleberry_api import HuckleberryAPI

DEFAULT_TIMEZONE = "America/New_York"


class HuckleberryAuthError(Exception):
    """Raised when authentication fails."""


class HuckleberryAuth:
    """Manages authentication with the Huckleberry API.

    huckleberry-api >= 0.2 is fully async and needs a shared aiohttp session,
    which this class owns. Call ``close()`` on shutdown.
    """

    def __init__(self):
        self.api: HuckleberryAPI | None = None
        self.session: aiohttp.ClientSession | None = None
        self.email: str | None = None
        self.password: str | None = None
        self.timezone: str | None = None
        self._lock: asyncio.Lock | None = None

    def load_credentials(self) -> None:
        """Load credentials from environment variables."""
        self.email = os.getenv("HUCKLEBERRY_EMAIL")
        self.password = os.getenv("HUCKLEBERRY_PASSWORD")
        self.timezone = os.getenv("HUCKLEBERRY_TIMEZONE", DEFAULT_TIMEZONE)

        if not self.email or not self.password:
            raise HuckleberryAuthError(
                "Missing credentials. Please set HUCKLEBERRY_EMAIL and "
                "HUCKLEBERRY_PASSWORD environment variables."
            )

        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise HuckleberryAuthError(
                f"Invalid HUCKLEBERRY_TIMEZONE '{self.timezone}'. "
                "Use an IANA name such as 'America/New_York'."
            ) from e

    async def authenticate(self) -> None:
        """Authenticate with the Huckleberry API."""
        if not self.email or not self.password:
            self.load_credentials()

        session = aiohttp.ClientSession()
        try:
            api = HuckleberryAPI(
                email=self.email,
                password=self.password,
                timezone=self.timezone,
                websession=session,
            )
            await api.authenticate()

            # Verify we can read the account profile (also validates Firestore access)
            user = await api.get_user()
            if user is None:
                raise HuckleberryAuthError("User profile not found for this account")

        except Exception as e:
            await session.close()
            if isinstance(e, HuckleberryAuthError):
                raise
            raise HuckleberryAuthError(
                f"Failed to authenticate with Huckleberry API: {str(e)}"
            ) from e

        self.api = api
        self.session = session
        print("Successfully authenticated with Huckleberry API", file=sys.stderr)

    async def ensure_authenticated(self) -> HuckleberryAPI:
        """Authenticate once, even if several tool calls arrive concurrently."""
        if self.api:
            return self.api
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not self.api:
                await self.authenticate()
        return self.get_api()

    def get_api(self) -> HuckleberryAPI:
        """Get the authenticated API instance."""
        if not self.api:
            raise HuckleberryAuthError(
                "Not authenticated. Call authenticate() first."
            )
        return self.api

    async def close(self) -> None:
        """Release the HTTP session and listeners."""
        api, session = self.api, self.session
        self.api = None
        self.session = None
        if api is not None:
            try:
                await api.stop_all_listeners()
            except Exception:
                pass
        if session is not None and not session.closed:
            await session.close()


# Global auth instance
_auth = HuckleberryAuth()


async def get_authenticated_api() -> HuckleberryAPI:
    """Get an authenticated Huckleberry API instance."""
    return await _auth.ensure_authenticated()


def get_user_timezone() -> ZoneInfo:
    """The user's configured timezone (HUCKLEBERRY_TIMEZONE)."""
    name = _auth.timezone or os.getenv("HUCKLEBERRY_TIMEZONE", DEFAULT_TIMEZONE)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


async def close_api() -> None:
    """Close the shared API session (call on server shutdown)."""
    await _auth.close()
