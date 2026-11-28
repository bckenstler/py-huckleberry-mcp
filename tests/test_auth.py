"""Tests for authentication module."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from huckleberry_mcp.auth import HuckleberryAuth, HuckleberryAuthError, get_authenticated_api


@pytest.fixture
def auth():
    """Create a fresh auth instance for each test."""
    return HuckleberryAuth()


@pytest.fixture
def mock_env(monkeypatch):
    """Mock environment variables."""
    monkeypatch.setenv("HUCKLEBERRY_EMAIL", "test@example.com")
    monkeypatch.setenv("HUCKLEBERRY_PASSWORD", "testpassword")
    monkeypatch.setenv("HUCKLEBERRY_TIMEZONE", "America/New_York")


def test_load_credentials_success(auth, mock_env):
    """Test successful credential loading."""
    auth.load_credentials()
    assert auth.email == "test@example.com"
    assert auth.password == "testpassword"
    assert auth.timezone == "America/New_York"


def test_load_credentials_missing_email(auth, monkeypatch):
    """Test error when email is missing."""
    monkeypatch.setenv("HUCKLEBERRY_PASSWORD", "testpassword")
    monkeypatch.delenv("HUCKLEBERRY_EMAIL", raising=False)

    with pytest.raises(HuckleberryAuthError, match="Missing credentials"):
        auth.load_credentials()


def test_load_credentials_missing_password(auth, monkeypatch):
    """Test error when password is missing."""
    monkeypatch.setenv("HUCKLEBERRY_EMAIL", "test@example.com")
    monkeypatch.delenv("HUCKLEBERRY_PASSWORD", raising=False)

    with pytest.raises(HuckleberryAuthError, match="Missing credentials"):
        auth.load_credentials()


def test_load_credentials_default_timezone(auth, monkeypatch):
    """Test default timezone when not specified."""
    monkeypatch.setenv("HUCKLEBERRY_EMAIL", "test@example.com")
    monkeypatch.setenv("HUCKLEBERRY_PASSWORD", "testpassword")
    monkeypatch.delenv("HUCKLEBERRY_TIMEZONE", raising=False)

    auth.load_credentials()
    assert auth.timezone == "America/New_York"


def _patched_api(user=object(), auth_error=None):
    mock_api = MagicMock()
    mock_api.authenticate = AsyncMock(side_effect=auth_error)
    mock_api.get_user = AsyncMock(return_value=user)
    mock_api.stop_all_listeners = AsyncMock()
    return mock_api


@pytest.mark.asyncio
async def test_authenticate_success(auth, mock_env):
    """Authentication creates an aiohttp session and verifies the user profile."""
    mock_api = _patched_api()
    with patch("huckleberry_mcp.auth.HuckleberryAPI", return_value=mock_api) as mock_api_class:
        await auth.authenticate()

        assert auth.api is mock_api
        kwargs = mock_api_class.call_args.kwargs
        assert kwargs["email"] == "test@example.com"
        assert kwargs["password"] == "testpassword"
        assert kwargs["timezone"] == "America/New_York"
        assert kwargs["websession"] is auth.session
        mock_api.authenticate.assert_awaited_once()
        mock_api.get_user.assert_awaited_once()
    await auth.close()
    assert auth.api is None and auth.session is None


@pytest.mark.asyncio
async def test_authenticate_failure_closes_session(auth, mock_env):
    """A failed login raises HuckleberryAuthError and does not leak the HTTP session."""
    mock_api = _patched_api(auth_error=Exception("Auth failed"))
    with patch("huckleberry_mcp.auth.HuckleberryAPI", return_value=mock_api) as mock_api_class:
        with pytest.raises(HuckleberryAuthError, match="Failed to authenticate"):
            await auth.authenticate()
        assert mock_api_class.call_args.kwargs["websession"].closed
    assert auth.api is None


@pytest.mark.asyncio
async def test_authenticate_missing_profile(auth, mock_env):
    """A login without a user document is reported as an auth error."""
    with patch("huckleberry_mcp.auth.HuckleberryAPI", return_value=_patched_api(user=None)):
        with pytest.raises(HuckleberryAuthError, match="User profile not found"):
            await auth.authenticate()
    assert auth.api is None


def test_invalid_timezone(auth, monkeypatch):
    """An unknown IANA timezone is rejected up front."""
    monkeypatch.setenv("HUCKLEBERRY_EMAIL", "test@example.com")
    monkeypatch.setenv("HUCKLEBERRY_PASSWORD", "testpassword")
    monkeypatch.setenv("HUCKLEBERRY_TIMEZONE", "Mars/Olympus_Mons")
    with pytest.raises(HuckleberryAuthError, match="Invalid HUCKLEBERRY_TIMEZONE"):
        auth.load_credentials()


def test_get_api_not_authenticated(auth):
    """Test getting API when not authenticated."""
    with pytest.raises(HuckleberryAuthError, match="Not authenticated"):
        auth.get_api()


@pytest.mark.asyncio
async def test_concurrent_calls_authenticate_once(auth, mock_env):
    """Concurrent first tool calls share one login."""
    import asyncio
    mock_api = _patched_api()
    with patch("huckleberry_mcp.auth.HuckleberryAPI", return_value=mock_api) as mock_api_class:
        results = await asyncio.gather(*(auth.ensure_authenticated() for _ in range(5)))
        assert all(r is mock_api for r in results)
        assert mock_api_class.call_count == 1
    await auth.close()
