"""Tests for diaper/potty tools, exercising the real huckleberry-api against the in-memory Firestore."""

import pytest

from huckleberry_mcp.tools import diaper
from tests.conftest import CHILD

START = "2026-01-10T13:00:00"


def _intervals(db):
    return sorted(db.subcollection(f"diaper/{CHILD}/intervals"), key=lambda i: i["start"])


async def test_log_diaper_full(api, db):
    result = await diaper.log_diaper(
        CHILD, mode="both", pee_amount="big", poo_amount="little", color="yellow",
        consistency="runny", diaper_rash=True, notes="blowout", timestamp=START,
    )
    assert result["timestamp"] == "2026-01-10T13:00:00-05:00"
    [interval] = _intervals(db)
    assert interval["mode"] == "both"
    assert interval["quantity"] == {"pee": 100.0, "poo": 0.0}
    assert interval["color"] == "yellow" and interval["consistency"] == "runny"
    assert interval["diaperRash"] is True and interval["notes"] == "blowout"
    assert db.get(f"diaper/{CHILD}")["prefs"]["lastDiaper"]["mode"] == "both"


async def test_log_diaper_minimal(api, db):
    await diaper.log_diaper(CHILD, mode="dry")
    [interval] = _intervals(db)
    assert interval["mode"] == "dry"
    assert "quantity" not in interval and "color" not in interval


@pytest.mark.parametrize("kwargs,match", [
    ({"mode": "wet"}, "Invalid mode"),
    ({"pee_amount": "huge"}, "Invalid pee_amount"),
    ({"poo_amount": "huge"}, "Invalid poo_amount"),
    ({"color": "purple"}, "Invalid color"),
    ({"consistency": "chunky"}, "Invalid consistency"),
])
async def test_log_diaper_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await diaper.log_diaper(CHILD, **kwargs)
    assert _intervals(db) == []


async def test_log_potty(api, db):
    result = await diaper.log_potty(CHILD, "wentPotty", mode="pee", timestamp=START)
    assert result["how_it_happened"] == "wentPotty"
    [interval] = _intervals(db)
    assert interval["isPotty"] is True and interval["howItHappened"] == "wentPotty"
    assert db.get(f"diaper/{CHILD}")["prefs"]["lastPotty"]["mode"] == "pee"


async def test_log_potty_invalid_result(api, db):
    with pytest.raises(ValueError, match="Invalid how_it_happened"):
        await diaper.log_potty(CHILD, "success")


async def test_history(api, db):
    await diaper.log_diaper(CHILD, mode="poo", poo_amount="medium", color="green", timestamp=START)
    await diaper.log_potty(CHILD, "accident", mode="pee", timestamp="2026-01-10T15:00:00")
    await diaper.log_diaper(CHILD, mode="pee", timestamp="2026-01-12T09:00:00")

    history = await diaper.get_diaper_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert len(history) == 2
    assert history[0] == {
        "timestamp": "2026-01-10T13:00:00-05:00",
        "mode": "poo",
        "is_potty": False,
        "how_it_happened": None,
        "pee_amount": None,
        "poo_amount": "medium",
        "color": "green",
        "consistency": None,
        "diaper_rash": False,
        "notes": None,
    }
    assert history[1]["is_potty"] is True and history[1]["how_it_happened"] == "accident"
