"""History must not silently drop entries the library can't parse.

huckleberry-api stops reading at the first entry that fails validation and
returns the partial list. These tests seed such entries and check that every
readable entry is still returned, plus a warning naming the unreadable ones.
"""

from datetime import datetime, timezone

import pytest
from fastmcp import Client

from huckleberry_mcp.server import mcp
from huckleberry_mcp.tools import activity, diaper, feeding, growth, health, sleep
from tests.conftest import CHILD

BASE = 1768068000  # 2026-01-10T13:00:00-05:00
DAY = {"start_date": "2026-01-10", "end_date": "2026-01-10"}
DAY_RANGE = (datetime(2026, 1, 10, 5, tzinfo=timezone.utc), datetime(2026, 1, 11, 5, tzinfo=timezone.utc))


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
    assert temp_problem == "amount: Expected a number (got 'hot')"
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


async def test_concurrent_reads_dont_trigger_each_others_re_read(api, db, monkeypatch):
    """Two children read at once; only the one with a bad entry should take the re-read path."""
    import asyncio

    from huckleberry_mcp.tools import history
    from tests.conftest import OTHER_CHILD

    _seed_diapers(db)  # CHILD: clean
    for i in range(3):  # OTHER_CHILD: one unreadable entry
        row = {"mode": "pee", "start": BASE + i * 3600, "offset": 300.0}
        if i == 0:
            row["color"] = "orange"
        db.seed(f"diaper/{OTHER_CHILD}/intervals/o{i}", row)

    re_reads = []
    original = history._tolerant_read

    async def counting_tolerant_read(api_, source, child_uid, *args):
        re_reads.append(child_uid)
        return await original(api_, source, child_uid, *args)

    monkeypatch.setattr(history, "_tolerant_read", counting_tolerant_read)

    # The in-memory store never suspends, so make it yield between entries; otherwise the
    # two reads would run back to back and never actually overlap.
    from tests import fake_firestore

    original_stream = fake_firestore.FakeQuery.stream

    async def interleaving_stream(self):
        async for snapshot in original_stream(self):
            await asyncio.sleep(0)
            yield snapshot

    monkeypatch.setattr(fake_firestore.FakeQuery, "stream", interleaving_stream)
    start, end = DAY_RANGE
    clean, bad = await asyncio.gather(
        history.read_history(api, "diaper", CHILD, start, end, None),
        history.read_history(api, "diaper", OTHER_CHILD, start, end, None),
    )
    assert re_reads == [OTHER_CHILD]
    assert len(clean[0]) == 5 and clean[1] == []
    assert len(bad[0]) == 2 and len(bad[1]) == 1


def test_capture_ignores_other_trackers_messages():
    import logging

    from huckleberry_mcp.tools.history import (
        _ACTIVE_CAPTURE,
        LIBRARY_LOGGER,
        _FetchErrorCapture,
        _install_dispatcher,
    )

    _install_dispatcher()
    capture = _FetchErrorCapture("diaper intervals")
    logger = logging.getLogger(LIBRARY_LOGGER)
    token = _ACTIVE_CAPTURE.set(capture)
    try:
        logger.error("Error fetching sleep intervals: %s", "boom")
        assert capture.messages == []
        logger.error("Error fetching diaper intervals: %s", "boom")
        assert len(capture.messages) == 1
    finally:
        _ACTIVE_CAPTURE.reset(token)


async def test_library_errors_still_reach_stderr_when_host_has_no_log_handlers(api, db, capsys, monkeypatch):
    """Our capture handler must not swallow the library's own error output.

    (pytest installs its own log handlers, so simulate a host that configured none.)
    """
    from huckleberry_mcp.tools import history

    monkeypatch.setattr(history, "_host_has_handlers", lambda logger: False)
    _seed_diapers(db, bad_index=1)
    await diaper.get_diaper_history(CHILD, **DAY)
    assert "Error fetching diaper intervals" in capsys.readouterr().err


async def test_library_errors_not_duplicated_when_host_has_handlers(api, db, capsys, monkeypatch):
    from huckleberry_mcp.tools import history

    monkeypatch.setattr(history, "_host_has_handlers", lambda logger: True)
    _seed_diapers(db, bad_index=1)
    await diaper.get_diaper_history(CHILD, **DAY)
    assert "Error fetching diaper intervals" not in capsys.readouterr().err


async def test_parallel_reads_each_print_their_errors_once(api, db, capsys, monkeypatch):
    """Two reads at once with no host logging: both errors reach stderr, each exactly once."""
    import asyncio

    from huckleberry_mcp.tools import history
    from tests import fake_firestore

    monkeypatch.setattr(history, "_host_has_handlers", lambda logger: False)
    original_stream = fake_firestore.FakeQuery.stream

    async def interleaving_stream(self):
        async for snapshot in original_stream(self):
            await asyncio.sleep(0)
            yield snapshot

    monkeypatch.setattr(fake_firestore.FakeQuery, "stream", interleaving_stream)
    _seed_diapers(db, bad_index=1)
    db.seed(f"sleep/{CHILD}/intervals/s_bad", {"start": BASE, "duration": "long", "offset": 300})
    await asyncio.gather(
        diaper.get_diaper_history(CHILD, **DAY), sleep.get_sleep_history(CHILD, **DAY)
    )
    err = capsys.readouterr().err
    assert err.count("Error fetching diaper intervals") == 1
    assert err.count("Error fetching sleep intervals") == 1


async def test_other_library_warnings_still_reach_stderr_during_a_read(api, db, capsys, monkeypatch):
    """Unrelated library records (e.g. a token warning) logged mid-read must not be hidden."""
    import logging

    from huckleberry_mcp.tools import history

    monkeypatch.setattr(history, "_host_has_handlers", lambda logger: False)
    original = api.list_diaper_intervals

    async def noisy_list(*args):
        logging.getLogger(history.LIBRARY_LOGGER).warning("token refresh failed, retrying")
        return await original(*args)

    monkeypatch.setattr(api, "list_diaper_intervals", noisy_list)
    _seed_diapers(db)
    await diaper.get_diaper_history(CHILD, **DAY)
    assert capsys.readouterr().err.count("token refresh failed, retrying") == 1


async def test_non_string_mode_does_not_crash_history(api, db):
    """A list-valued mode used to raise TypeError and fail the whole history call."""
    db.seed(f"feed/{CHILD}/intervals/ok", {
        "mode": "bottle", "start": BASE, "bottleType": "Formula", "amount": 3, "units": "oz", "offset": 300,
    })
    db.seed(f"feed/{CHILD}/intervals/weird", {"mode": ["bottle"], "start": BASE + 60, "offset": 300})
    _seed_health(db, "h_weird", mode={"kind": "growth"}, start=BASE, weight=5.0)

    feed_result = await feeding.get_feeding_history(CHILD, **DAY)
    assert [e["mode"] for e in feed_result[:-1]] == ["bottle"]
    assert feed_result[-1]["skipped"][0]["problem"].startswith("unsupported mode ['bottle']")
    health_result = await health.get_health_history(CHILD, **DAY)
    assert health_result[-1]["skipped"][0]["problem"].startswith("unsupported mode {'kind': 'growth'}")


async def test_batch_level_problems_are_not_called_undated_entries(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch", {"multi": True, "data": {"bad": None}})
    db.seed(f"sleep/{CHILD}/intervals/batch2", {"multi": True, "data": {
        "a": {"duration": 60, "offset": 300}, "b": {"duration": 60, "offset": 300},
    }})
    warning = (await sleep.get_sleep_history(CHILD, **DAY))[-1]["warning"]
    assert "1 part of batched records could not be read" in warning
    assert "2 stored entries with no usable time could not be read (they can't be placed" in warning


async def test_unsupported_mode_is_named_plainly(api, db):
    db.seed(f"feed/{CHILD}/intervals/f1", {"mode": "formula", "start": BASE, "offset": 300})
    [skipped] = (await feeding.get_feeding_history(CHILD, **DAY))[-1]["skipped"]
    assert skipped["problem"].startswith("unsupported mode 'formula'")
    assert "Breast" not in skipped["problem"]


async def test_malformed_batch_entries_are_reported_not_dropped(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch1", {"multi": True, "data": {
        "ok": {"start": BASE, "duration": 600, "offset": 300},
        "null_entry": None,
    }})
    db.seed(f"sleep/{CHILD}/intervals/batch2", {"multi": True, "data": [
        {"start": BASE + 3600, "duration": 1200, "offset": 300},
    ]})
    result = await sleep.get_sleep_history(CHILD, **DAY)
    assert [e["duration_minutes"] for e in result[:-1]] == [10, 20]
    [skipped] = result[-1]["skipped"]
    assert "not a record (got None)" in skipped["problem"]


async def test_undated_entries_are_not_described_as_in_range(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch", {"multi": True, "data": {
        "no_time": {"duration": 600, "offset": 300},
    }})
    warning = (await sleep.get_sleep_history(CHILD, **DAY))[-1]["warning"]
    assert "in this range" not in warning and "no usable time" in warning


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


def test_our_dispatcher_does_not_count_as_a_host_handler():
    import logging

    from huckleberry_mcp.tools.history import _DISPATCHER, _host_has_handlers

    logger = logging.getLogger("hb_test_isolated.child")
    parent = logging.getLogger("hb_test_isolated")
    parent.propagate = False  # isolate from pytest's root handlers
    logger.addHandler(_DISPATCHER)
    try:
        assert _host_has_handlers(logger) is False
        extra = logging.NullHandler()
        parent.addHandler(extra)
        assert _host_has_handlers(logger) is True
        parent.removeHandler(extra)
    finally:
        logger.removeHandler(_DISPATCHER)
        parent.propagate = True


async def test_skipped_order_is_stable_when_times_tie(api, db):
    """Entries with no time all tie on time; their order must not depend on map ordering."""
    keys = ["k3", "k1", "k2"]

    def seed(order):
        db.seed(f"sleep/{CHILD}/intervals/batch", {"multi": True, "data": {
            key: {"duration": 60 * (int(key[1]) + 1), "offset": 300, "mode_hint": key} for key in order
        }})

    seen = []
    for order in (keys, list(reversed(keys)), sorted(keys)):
        seed(order)
        result = await sleep.get_sleep_history(CHILD, **DAY)
        # Same problem text for all three, so compare by the underlying storage order
        seen.append([item["problem"] for item in result[-1]["skipped"]])
    assert seen[0] == seen[1] == seen[2]

    from huckleberry_mcp.tools import history

    seed(keys)  # stored in a scrambled order: k3, k1, k2
    entries, skipped = await history._tolerant_read(
        api, history.SOURCES["sleep"], CHILD, *DAY_RANGE, None
    )
    assert [item["_where"] for item in skipped] == ["batch/k1", "batch/k2", "batch/k3"]


async def test_huge_bad_values_are_truncated_in_the_warning(api, db):
    _seed_diapers(db, bad_index=1, bad_field=("color", "x" * 5000))
    [skipped] = (await diaper.get_diaper_history(CHILD, **DAY))[-1]["skipped"]
    assert len(skipped["problem"]) < 300 and "..." in skipped["problem"]


def test_dispatcher_left_over_from_a_module_reload_is_replaced():
    """A reload creates a new dispatcher; the stale one must be removed, not counted as the host's."""
    import logging

    from huckleberry_mcp.tools import history

    class StaleDispatcher(logging.Handler):  # what an earlier copy of the module left behind
        is_huckleberry_mcp_dispatcher = True

        def emit(self, record):
            pass

    library_logger = logging.getLogger(history.LIBRARY_LOGGER)
    stale = StaleDispatcher()
    library_logger.addHandler(stale)
    try:
        history._install_dispatcher()
        ours = [h for h in library_logger.handlers if history._is_dispatcher(h)]
        assert ours == [history._DISPATCHER]
        # And a marked handler never counts as the host's own
        isolated = logging.getLogger("hb_test_reload")
        isolated.propagate = False
        isolated.addHandler(stale)
        assert history._host_has_handlers(isolated) is False
        isolated.removeHandler(stale)
    finally:
        library_logger.removeHandler(stale)


@pytest.mark.parametrize("silence", ["disabled", "level", "filter", "global_disable"])
async def test_history_stays_complete_when_the_library_logger_is_silenced(api, db, silence):
    """If the host silences the library's logger, detection is impossible: always re-read instead."""
    import logging

    from huckleberry_mcp.tools import history

    library_logger = logging.getLogger(history.LIBRARY_LOGGER)
    saved = (library_logger.disabled, library_logger.level, list(library_logger.filters))
    try:
        if silence == "disabled":
            library_logger.disabled = True
        elif silence == "level":
            library_logger.setLevel(logging.CRITICAL)
        elif silence == "filter":
            library_logger.addFilter(lambda record: False)
        else:
            logging.disable(logging.ERROR)
        _seed_diapers(db, bad_index=1)
        result = await diaper.get_diaper_history(CHILD, **DAY)
    finally:
        logging.disable(logging.NOTSET)
        library_logger.disabled, _, library_logger.filters = saved[0], None, saved[2]
        library_logger.setLevel(saved[1])
    assert len(result) == 5 and "warning" in result[-1]


async def test_repair_hint_only_when_repair_can_fix_the_entry(api, db):
    """Undated or list-batched old-format rows stay unreadable after repair: don't suggest it."""
    from huckleberry_mcp.tools import legacy

    legacy_row = {"mode": "growth", "offset": 300, "weight": 11.0, "weightUnits": "lbs"}
    db.seed(f"health/{CHILD}/data/undated_batch", {"multi": True, "data": {"a": dict(legacy_row)}})
    db.seed(f"health/{CHILD}/data/list_batch", {"multi": True, "data": [{**legacy_row, "start": BASE}]})

    warning = (await growth.get_growth_history(CHILD, **DAY))[-1]["warning"]
    assert "repair_growth_units" not in warning

    # The repair tool copes with the list-shaped batch (skips it) instead of crashing; it still
    # finds the undated map-batch row (converting its units is harmless, it just stays undated)
    result = await legacy.repair_growth_units(CHILD, dry_run=True)
    assert result["entries_found"] == 1

    # A dated old-format row in a document still gets the hint
    _seed_health(db, "old", mode="growth", start=BASE, weight=11.0, weightUnits="lbs")
    assert "repair_growth_units" in (await growth.get_growth_history(CHILD, **DAY))[-1]["warning"]


async def test_many_skipped_entries_are_capped_in_the_listing(api, db):
    from huckleberry_mcp.tools.history import MAX_SKIPPED_LISTED

    count = MAX_SKIPPED_LISTED + 7
    for i in range(count):
        db.seed(f"diaper/{CHILD}/intervals/bad{i:03}",
                {"mode": "pee", "start": BASE + i * 60, "offset": 300, "color": "orange"})
    warning = (await diaper.get_diaper_history(CHILD, **DAY))[-1]
    assert len(warning["skipped"]) == MAX_SKIPPED_LISTED
    assert warning["more_skipped"] == 7
    assert warning["warning"].startswith(f"{count} stored entries")
