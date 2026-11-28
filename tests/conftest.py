"""Shared fixtures: a real HuckleberryAPI wired to an in-memory Firestore."""

import time
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from huckleberry_api import HuckleberryAPI

from huckleberry_mcp import auth
from tests.fake_firestore import FakeFirestore

TZ_NAME = "America/New_York"
TZ = ZoneInfo(TZ_NAME)
CHILD = "child1"
OTHER_CHILD = "child2"
USER_UID = "user1"


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch):
    """Give every test a fresh global auth state that can never log in for real."""
    fresh = auth.HuckleberryAuth()

    async def _no_real_login():
        raise auth.HuckleberryAuthError("Tests must use the `api` fixture; real login is disabled")

    monkeypatch.setattr(fresh, "authenticate", _no_real_login)
    monkeypatch.setattr(auth, "_auth", fresh)
    return fresh


@pytest.fixture
def db() -> FakeFirestore:
    store = FakeFirestore()
    store.seed(f"users/{USER_UID}", {
        "email": "parent@example.com",
        "childList": [
            {"cid": CHILD, "nickname": "Ally"},
            {"cid": OTHER_CHILD, "nickname": "Ben"},
        ],
    })
    store.seed(f"childs/{CHILD}", {"childsName": "Alice", "birthdate": "2025-06-01", "gender": "F"})
    store.seed(f"childs/{OTHER_CHILD}", {"gender": "M"})
    # Tracker root documents (sleep/{child}, pump/{child}, ...) are deliberately NOT
    # seeded: a child who never used a tracker in the app has none, and several
    # library writes call update(), which fails on a missing document.
    return store


@pytest.fixture
def api(db, monkeypatch) -> HuckleberryAPI:
    """A real, 'authenticated' HuckleberryAPI whose Firestore is the in-memory fake."""
    monkeypatch.setenv("HUCKLEBERRY_EMAIL", "parent@example.com")
    monkeypatch.setenv("HUCKLEBERRY_PASSWORD", "secret")
    monkeypatch.setenv("HUCKLEBERRY_TIMEZONE", TZ_NAME)

    instance = HuckleberryAPI(
        email="parent@example.com",
        password="secret",
        timezone=TZ_NAME,
        websession=MagicMock(),
    )
    instance.id_token = "token"
    instance.refresh_token = "refresh"
    instance.user_uid = USER_UID
    instance.token_expires_at = time.time() + 3600
    instance._get_firestore_client = AsyncMock(return_value=db)
    instance.list_solids_curated_foods = AsyncMock(return_value=[])

    instance.ensure_session = AsyncMock()
    auth._auth.api = instance
    auth._auth.timezone = TZ_NAME
    return instance
