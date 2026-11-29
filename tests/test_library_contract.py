"""Contract tests: the huckleberry-api internals that tools/history.py depends on.

tools/history.py works around the library silently truncating history (upstream
issue Woyken/py-huckleberry-api#84). To do that it relies on library details
that are NOT public API:

  1. On an unreadable entry, each list_* method logs an ERROR starting with
     "Error fetching" on the "huckleberry_api.api" logger (that's how we detect it).
  2. HuckleberryAPI._get_firestore_client() exists and is async (used to re-read).
  3. The storage layout: <collection>/<child>/<subcollection> per tracker,
     entries filtered/ordered by "start", plus batched {"multi": True, "data": {...}}
     documents.
  4. The library's own pydantic models describe what list_* returns.

These tests exercise the library ALONE (no tool code), so an update that changes
any of this fails here with a message naming the broken assumption. They also
flag the good outcome: if the library stops truncating, the guard can go.

Run against a new library version before bumping the pin:
    uv pip install --upgrade-package huckleberry-api huckleberry-api && uv run pytest tests/test_library_contract.py
(CI's weekly "latest-library" job does exactly this.)
"""

import inspect
import logging
from datetime import datetime, timezone

import pytest
from huckleberry_api import HuckleberryAPI

from huckleberry_mcp.tools.history import LIBRARY_LOGGER, SOURCES, _tolerant_read
from tests.conftest import CHILD

BASE = 1768068000  # 2026-01-10T18:00:00Z
RANGE = (datetime(2026, 1, 10, tzinfo=timezone.utc), datetime(2026, 1, 11, tzinfo=timezone.utc))

# A valid stored entry per tracker, and a field override that makes it unreadable.
VALID = {
    "sleep": {"duration": 600, "offset": 300.0},
    "feed": {"mode": "bottle", "bottleType": "Formula", "amount": 3, "units": "oz", "offset": 300.0},
    "diaper": {"mode": "pee", "offset": 300.0},
    "health": {"mode": "growth", "weight": 5.0, "weightUnits": "kg", "offset": 300.0},
    "pump": {"entryMode": "total", "leftAmount": 1.0, "rightAmount": 1.0, "units": "oz", "offset": 300.0},
    "activity": {"mode": "bath", "duration": 300, "offset": 300.0},
}
INVALID = {
    "sleep": {"duration": "ten minutes"},
    "feed": {"bottleType": "Juice"},
    "diaper": {"color": "orange"},
    "health": {"weightUnits": "stone"},
    "pump": {"entryMode": "both-ish"},
    "activity": {"mode": "swimming"},
}
TRACKERS = sorted(SOURCES)


def _entry(tracker: str, start: float, bad: bool = False) -> dict:
    row = {**VALID[tracker], "start": start}
    if bad:
        row.update(INVALID[tracker])
    return row


def _path(tracker: str) -> str:
    source = SOURCES[tracker]
    return f"{source.collection}/{CHILD}/{source.subcollection}"


def _seed(db, tracker: str, bad_index: int | None = None, count: int = 4) -> None:
    for i in range(count):
        db.seed(f"{_path(tracker)}/e{i}", _entry(tracker, BASE + i * 3600, bad=(i == bad_index)))


async def _library_list(api, tracker: str):
    return await getattr(api, SOURCES[tracker].method)(CHILD, *RANGE)


def test_tracker_fixtures_cover_every_history_source():
    assert set(VALID) == set(INVALID) == set(SOURCES)


@pytest.mark.parametrize("tracker", TRACKERS)
def test_history_methods_exist_with_expected_signature(tracker):
    method = getattr(HuckleberryAPI, SOURCES[tracker].method, None)
    assert method is not None and inspect.iscoroutinefunction(method), (
        f"huckleberry-api no longer has async {SOURCES[tracker].method}(); update SOURCES in tools/history.py"
    )
    params = list(inspect.signature(method).parameters)
    assert params[:4] == ["self", "child_uid", "start_time", "end_time"], (
        f"{SOURCES[tracker].method} signature changed to {params}; update read_history's call"
    )


def test_private_firestore_client_accessor_still_exists():
    accessor = getattr(HuckleberryAPI, "_get_firestore_client", None)
    assert accessor is not None and inspect.iscoroutinefunction(accessor), (
        "HuckleberryAPI._get_firestore_client() is gone or no longer async. tools/history.py "
        "(re-read), tools/timers.py (pump/activity state) and tools/legacy.py all use it."
    )


@pytest.mark.parametrize("tracker", TRACKERS)
async def test_library_reads_the_storage_layout_we_assume(api, db, tracker):
    """Entries seeded where SOURCES says they live are exactly what the library returns."""
    _seed(db, tracker)
    db.seed(f"{_path(tracker)}/batch", {
        "multi": True,
        "data": {"m0": _entry(tracker, BASE + 30), "m_out_of_range": _entry(tracker, BASE - 86400)},
    })

    entries = await _library_list(api, tracker)

    assert len(entries) == 5, (
        f"huckleberry-api's {SOURCES[tracker].method} no longer reads {_path(tracker)} "
        "(regular + 'multi' documents) the way tools/history.py assumes; update SOURCES / _tolerant_read"
    )
    adapter = SOURCES[tracker].adapter
    for entry in entries:
        adapter.validate_python(entry.model_dump(by_alias=True, exclude_none=True))


@pytest.mark.parametrize("tracker", TRACKERS)
async def test_tolerant_reread_matches_library_on_clean_data(api, db, tracker):
    """Our re-read and the library must agree whenever nothing is wrong."""
    _seed(db, tracker)
    db.seed(f"{_path(tracker)}/batch", {"multi": True, "data": {"m0": _entry(tracker, BASE + 30)}})

    library = await _library_list(api, tracker)
    ours, skipped = await _tolerant_read(api, SOURCES[tracker], CHILD, *RANGE, None)

    assert skipped == []
    key = lambda e: float(e.start)  # noqa: E731
    assert [e.model_dump() for e in sorted(ours, key=key)] == [e.model_dump() for e in sorted(library, key=key)], (
        f"tools/history.py's re-read of {tracker} no longer matches huckleberry-api's own read"
    )


@pytest.mark.parametrize("tracker", TRACKERS)
async def test_library_truncation_is_detectable_from_its_log(api, db, tracker, caplog):
    """The detection signal read_history relies on, and the behaviour it guards against."""
    _seed(db, tracker, bad_index=1)

    with caplog.at_level(logging.ERROR, logger=LIBRARY_LOGGER):
        entries = await _library_list(api, tracker)

    prefix = f"Error fetching {SOURCES[tracker].log_subject}"
    signals = [r for r in caplog.records if r.name == LIBRARY_LOGGER and r.getMessage().startswith(prefix)]

    if not entries and not signals:
        pytest.fail(
            f"huckleberry-api's {SOURCES[tracker].method} returned nothing from {_path(tracker)}: the storage "
            "layout probably changed (see test_library_reads_the_storage_layout_we_assume)."
        )
    if len(entries) == 3:
        # All three readable entries came back, whether or not the library still logs the error
        pytest.fail(
            f"Good news: huckleberry-api's {SOURCES[tracker].method} no longer truncates on an unreadable "
            "entry (upstream #84 fixed?). The re-read guard in tools/history.py may no longer be needed - "
            "check how the library now reports skipped entries and simplify read_history."
        )
    assert signals, (
        f"huckleberry-api's {SOURCES[tracker].method} no longer logs '{prefix} ...' on the "
        f"'{LIBRARY_LOGGER}' logger when it hits an unreadable entry. read_history can't detect "
        "truncation any more: update LIBRARY_LOGGER / log_subject in tools/history.py."
    )
    assert len(entries) < 4, "library returned every entry despite logging an error; re-check tools/history.py"
