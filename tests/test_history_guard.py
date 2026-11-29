"""History must not silently drop entries the library can't parse.

huckleberry-api stops reading at the first entry that fails validation and
returns the partial list. These tests seed such entries and check that every
readable entry is still returned, plus a warning naming the unreadable ones.
"""

from fastmcp import Client

from huckleberry_mcp.server import mcp
from huckleberry_mcp.tools import activity, diaper, feeding, growth, health, sleep
from tests.conftest import CHILD

BASE = 1768068000  # 2026-01-10T13:00:00-05:00
DAY = {"start_date": "2026-01-10", "end_date": "2026-01-10"}


def _seed_diapers(db, bad_index=None, bad_field=("color", "orange")):
    for i in range(5):
        row = {"mode": "pee", "start": BASE + i * 3600, "offset": 300.0}
        if i == bad_index:
            row[bad_field[0]] = bad_field[1]
        db.seed(f"diaper/{CHILD}/intervals/r{i}", row)


async def test_unreadable_entry_does_not_hide_later_entries(api, db):
    _seed_diapers(db, bad_index=1)
    result = await diaper.get_diaper_history(CHILD, **DAY)

    entries, warning = result[:-1], result[-1]
    # The library alone would return only the first entry; we get all four readable ones
    assert [e["timestamp"][11:16] for e in entries] == ["13:00", "15:00", "16:00", "17:00"]
    assert "1 stored entry" in warning["warning"]
    [skipped] = warning["skipped"]
    assert skipped["time"] == "2026-01-10T14:00:00-05:00"
    assert "color" in skipped["problem"] and "'orange'" in skipped["problem"]


async def test_no_warning_when_everything_is_readable(api, db):
    _seed_diapers(db)
    result = await diaper.get_diaper_history(CHILD, **DAY)
    assert len(result) == 5
    assert all("warning" not in entry for entry in result)


async def test_bad_entry_inside_a_batched_document(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch", {
        "multi": True,
        "data": {
            "a": {"start": BASE, "duration": 600, "offset": 300},
            "b": {"start": BASE + 3600, "duration": "ten minutes", "offset": 300},  # unreadable
            "c": {"start": BASE + 7200, "duration": 1200, "offset": 300},
        },
    })
    result = await sleep.get_sleep_history(CHILD, **DAY)
    entries, warning = result[:-1], result[-1]
    assert [e["duration_minutes"] for e in entries] == [10, 20]
    assert warning["skipped"][0]["time"] == "2026-01-10T14:00:00-05:00"


async def test_unknown_bottle_type_in_feeding_history(api, db):
    db.seed(f"feed/{CHILD}/intervals/f1", {
        "mode": "bottle", "start": BASE, "bottleType": "Formula", "amount": 3, "units": "oz", "offset": 300,
    })
    db.seed(f"feed/{CHILD}/intervals/f2", {
        "mode": "bottle", "start": BASE + 60, "bottleType": "Juice", "amount": 2, "units": "oz", "offset": 300,
    })
    db.seed(f"feed/{CHILD}/intervals/f3", {
        "mode": "breast", "start": BASE + 120, "lastSide": "left", "leftDuration": 300, "offset": 300,
    })
    result = await feeding.get_feeding_history(CHILD, **DAY)
    assert [e.get("mode") for e in result[:-1]] == ["bottle", "breast"]
    assert result[-1]["skipped"][0]["time"] == "2026-01-10T13:01:00-05:00"


async def test_growth_history_skips_old_format_entry(api, db):
    db.seed(f"health/{CHILD}/data/old", {
        "mode": "growth", "start": BASE, "offset": 300, "weight": 11.0, "weightUnits": "lbs",
    })
    db.seed(f"health/{CHILD}/data/new", {
        "mode": "growth", "start": BASE + 60, "offset": 300, "weight": 11.5, "weightUnits": "lbs.oz",
    })
    result = await growth.get_growth_history(CHILD, **DAY)
    assert [e["weight"] for e in result[:-1]] == [11.5]
    assert "weightUnits" in result[-1]["skipped"][0]["problem"]


async def test_warning_survives_the_mcp_layer(api, db):
    _seed_diapers(db, bad_index=0)
    async with Client(mcp) as client:
        response = await client.call_tool("get_diaper_history", {"child_uid": CHILD, **DAY})
    items = response.structured_content["result"]
    assert len(items) == 5 and "warning" in items[-1]


# --- Review follow-ups -------------------------------------------------------------

def _seed_health(db, doc_id, **fields):
    db.seed(f"health/{CHILD}/data/{doc_id}", {"offset": 300, **fields})


async def test_filtered_tools_only_warn_about_their_own_kind(api, db):
    """An unreadable temperature must not produce a warning in growth history."""
    _seed_health(db, "g1", mode="growth", start=BASE, weight=5.0, weightUnits="kg")
    _seed_health(db, "t_bad", mode="temperature", start=BASE + 60, amount="hot", units="C")

    assert len(await growth.get_growth_history(CHILD, **DAY)) == 1  # no warning item
    temps = await health.get_health_history(CHILD, entry_type="temperature", **DAY)
    assert temps[-1]["skipped"][0]["mode"] == "temperature"
    meds = await health.get_health_history(CHILD, entry_type="medication", **DAY)
    assert all("warning" not in item for item in meds)


async def test_activity_filter_ignores_other_activities_problems(api, db):
    db.seed(f"activities/{CHILD}/intervals/a1", {"mode": "bath", "start": BASE, "offset": 300})
    db.seed(f"activities/{CHILD}/intervals/a2", {"mode": "tummyTime", "start": BASE + 60, "offset": 300,
                                                 "duration": "long"})
    baths = await activity.get_activity_history(CHILD, activity="bath", **DAY)
    assert len(baths) == 1 and "warning" not in baths[0]
    everything = await activity.get_activity_history(CHILD, **DAY)
    assert everything[-1]["skipped"][0]["mode"] == "tummyTime"


async def test_problem_names_the_real_field_for_union_types(api, db):
    _seed_health(db, "t_bad", mode="temperature", start=BASE, amount="hot", units="C")
    db.seed(f"feed/{CHILD}/intervals/f_bad", {
        "mode": "bottle", "start": BASE, "bottleType": "Juice", "amount": 2, "units": "oz", "offset": 300,
    })
    temp_problem = (await health.get_health_history(CHILD, **DAY))[-1]["skipped"][0]["problem"]
    assert temp_problem == "amount: Invalid value (got 'hot')"
    assert "FirebaseGrowthData" not in temp_problem and "FirebaseMedicationData" not in temp_problem

    feed_problem = (await feeding.get_feeding_history(CHILD, **DAY))[-1]["skipped"][0]["problem"]
    assert feed_problem.startswith("bottleType:") and "'Juice'" in feed_problem
    assert "FirebaseBreastFeedIntervalData" not in feed_problem and ";" not in feed_problem


async def test_batched_entry_without_a_valid_time_is_reported_not_dropped(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch", {
        "multi": True,
        "data": {
            "ok": {"start": BASE, "duration": 600, "offset": 300},
            "no_time": {"start": "1768068000", "duration": 600, "offset": 300},
        },
    })
    result = await sleep.get_sleep_history(CHILD, **DAY)
    assert [e["duration_minutes"] for e in result[:-1]] == [10]
    [skipped] = result[-1]["skipped"]
    assert skipped["time"] is None and "start time" in skipped["problem"]


async def test_skipped_entries_are_in_time_order(api, db):
    db.seed(f"diaper/{CHILD}/intervals/r_late", {"mode": "pee", "start": BASE + 7200, "offset": 300,
                                                  "color": "orange"})
    db.seed(f"diaper/{CHILD}/intervals/batch", {"multi": True, "data": {
        "x": {"mode": "pee", "start": BASE + 3600, "offset": 300, "color": "teal"},
        "y": {"mode": "pee", "start": BASE, "offset": 300, "color": "pink"},
        "z": {"mode": "pee", "offset": 300},
    }})
    skipped = (await diaper.get_diaper_history(CHILD, **DAY))[-1]["skipped"]
    assert [s["time"][11:16] if s["time"] else None for s in skipped] == ["13:00", "14:00", "15:00", None]


async def test_old_format_growth_rows_point_to_the_repair_tool(api, db):
    _seed_health(db, "old", mode="growth", start=BASE, weight=11.0, weightUnits="lbs")
    warning = (await growth.get_growth_history(CHILD, **DAY))[-1]["warning"]
    assert "repair_growth_units" in warning

    db.docs.pop(f"health/{CHILD}/data/old")
    _seed_health(db, "weird", mode="growth", start=BASE, weight=11.0, weightUnits="stone")
    assert "repair_growth_units" not in (await growth.get_growth_history(CHILD, **DAY))[-1]["warning"]


def test_detection_only_reacts_to_its_own_trackers_log():
    """Concurrent reads of other trackers must not trigger this tracker's re-read."""
    import logging

    from huckleberry_mcp.tools.history import LIBRARY_LOGGER, _FetchErrorCapture

    capture = _FetchErrorCapture("diaper intervals")
    logger = logging.getLogger(LIBRARY_LOGGER)
    logger.addHandler(capture)
    try:
        logger.error("Error fetching sleep intervals: %s", "boom")
        assert capture.messages == []
        logger.error("Error fetching diaper intervals: %s", "boom")
        assert len(capture.messages) == 1
    finally:
        logger.removeHandler(capture)


def _fail_streams_for(monkeypatch, path, times):
    """Make Firestore queries on one collection raise 503 the first `times` times."""
    import pytest as _pytest
    from google.api_core.exceptions import ServiceUnavailable

    from tests import fake_firestore

    original = fake_firestore.FakeQuery.stream
    calls = {"n": 0}

    async def stream(self):
        if self._collection.path == path and calls["n"] < times:
            calls["n"] += 1
            raise ServiceUnavailable("backend unavailable")
        async for snapshot in original(self):
            yield snapshot

    monkeypatch.setattr(fake_firestore.FakeQuery, "stream", stream)
    return _pytest


async def test_persistent_api_error_is_reported_not_returned_as_empty_history(api, db, monkeypatch):
    """Intended: the library swallows the error and returns []; the tool raises instead."""
    import pytest as _pytest

    _seed_diapers(db)
    _fail_streams_for(monkeypatch, f"diaper/{CHILD}/intervals", times=99)
    with _pytest.raises(Exception, match="Failed to get diaper history: 503"):
        await diaper.get_diaper_history(CHILD, **DAY)


async def test_transient_api_error_is_recovered_by_the_re_read(api, db, monkeypatch):
    _seed_diapers(db)
    _fail_streams_for(monkeypatch, f"diaper/{CHILD}/intervals", times=1)
    result = await diaper.get_diaper_history(CHILD, **DAY)
    assert len(result) == 5 and all("warning" not in item for item in result)
