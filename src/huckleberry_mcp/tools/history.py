"""History reads that don't silently drop entries.

huckleberry-api's ``list_*`` history methods validate entries one at a time
inside a single ``try`` block. The first stored entry that doesn't match the
library's strict models (for example a value the app added after the library
was written) aborts the loop: the method logs "Error fetching ..." and returns
only the entries read so far, with no error (upstream issue
Woyken/py-huckleberry-api#84).

``read_history`` calls the library method as usual and watches for that log
message. If it appears, it re-reads the range entry by entry with the same
library models, keeps every entry that validates, and reports the ones that
don't, so the tool can return complete history plus a warning.

Known limits (inherent to detecting via the library's log, until #84 is fixed
upstream):
- If the host stops the library's logger from emitting ERROR records (raises its
  level, disables it, filters it, or calls ``logging.disable``), truncation can't
  be detected from the log. ``read_history`` checks for that and then always does
  the entry-by-entry read instead (correct, but one extra Firestore read).
- The library logs the same message when a Firestore call fails
  (``GoogleAPICallError``). That also triggers the re-read: a transient error is
  recovered from, and a persistent one now raises (the tool reports
  "Failed to get ... history") instead of returning partial data. This is
  intended - an error is better than a silently incomplete history.
- The library validates each batched ("multi") document as a whole, whatever its
  dates. Once any batch holds an unreadable entry, every history read for that
  tracker logs the error and so takes the re-read path (two Firestore reads).
- Entries with no usable start time can't be placed in a date range; they are
  reported on every read of that tracker, labelled as having no time.

``tests/test_library_contract.py`` pins every library detail used here.
"""

import contextvars
import logging
import reprlib
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Any, Dict, List, Optional, Tuple

from google.cloud import firestore
from huckleberry_api.firebase_types import (
    FirebaseActivityIntervalData,
    FirebaseBottleFeedIntervalData,
    FirebaseBreastFeedIntervalData,
    FirebaseDiaperData,
    FirebaseFeedIntervalData,
    FirebaseGrowthData,
    FirebaseMedicationData,
    FirebasePumpIntervalData,
    FirebaseSleepIntervalData,
    FirebaseSolidsFeedIntervalData,
    FirebaseTemperatureData,
    HealthDataEntry,
)
from pydantic import BaseModel, TypeAdapter, ValidationError

from ..utils import timestamp_to_local_iso
from .legacy import REPAIR_HINT, _fixes_for

# huckleberry-api logs through this logger name (see huckleberry_api/_common.py)
LIBRARY_LOGGER = "huckleberry_api.api"


@dataclass(frozen=True)
class HistorySource:
    method: str  # HuckleberryAPI method name
    collection: str  # root collection, e.g. "sleep"
    subcollection: str  # "intervals" (or "data" for health)
    adapter: TypeAdapter
    log_subject: str  # what the library's message names, e.g. "Error fetching sleep intervals"
    # For union types: the single model for each "mode", so errors name the real problem
    models_by_mode: Dict[str, type[BaseModel]] = field(default_factory=dict)


SOURCES: Dict[str, HistorySource] = {
    "sleep": HistorySource(
        "list_sleep_intervals", "sleep", "intervals", TypeAdapter(FirebaseSleepIntervalData), "sleep intervals"
    ),
    "feed": HistorySource(
        "list_feed_intervals", "feed", "intervals", TypeAdapter(FirebaseFeedIntervalData), "feed intervals",
        models_by_mode={
            "breast": FirebaseBreastFeedIntervalData,
            "bottle": FirebaseBottleFeedIntervalData,
            "solids": FirebaseSolidsFeedIntervalData,
        },
    ),
    "diaper": HistorySource(
        "list_diaper_intervals", "diaper", "intervals", TypeAdapter(FirebaseDiaperData), "diaper intervals"
    ),
    "health": HistorySource(
        "list_health_entries", "health", "data", TypeAdapter(HealthDataEntry), "health entries",
        models_by_mode={
            "growth": FirebaseGrowthData,
            "medication": FirebaseMedicationData,
            "temperature": FirebaseTemperatureData,
        },
    ),
    "pump": HistorySource(
        "list_pump_intervals", "pump", "intervals", TypeAdapter(FirebasePumpIntervalData), "pump intervals"
    ),
    "activity": HistorySource(
        "list_activity_intervals", "activities", "intervals", TypeAdapter(FirebaseActivityIntervalData),
        "activity intervals",
    ),
}


class _FetchErrorCapture:
    """Collects one history call's 'Error fetching <subject>: ...' log records."""

    def __init__(self, subject: str) -> None:
        self.prefix = f"Error fetching {subject}"
        self.records: List[logging.LogRecord] = []

    @property
    def messages(self) -> List[str]:
        return [record.getMessage() for record in self.records]

    def offer(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR and record.getMessage().startswith(self.prefix):
            self.records.append(record)


# The capture of the history read running in the current asyncio task. The library logs in
# the caller's task, so concurrent reads (other trackers, or the same tracker for another
# child) never see each other's records.
_ACTIVE_CAPTURE: contextvars.ContextVar[_FetchErrorCapture | None] = contextvars.ContextVar(
    "huckleberry_mcp_active_capture", default=None
)


class _LibraryLogDispatcher(logging.Handler):
    """The single, permanent handler this module puts on the library's logger.

    Identified by the ``is_huckleberry_mcp_dispatcher`` marker rather than by identity, so a
    module reload (which creates a new class and instance) replaces the old one cleanly.

    - Hands each record to the capture of the call that produced it (via the contextvar).
    - Because any attached handler stops Python's last-resort stderr output, it does that job
      itself: when the host configured no other handler, every library record at WARNING or
      above is printed to stderr exactly once, as it would be without this module.
    """

    is_huckleberry_mcp_dispatcher = True

    def emit(self, record: logging.LogRecord) -> None:
        capture = _ACTIVE_CAPTURE.get()
        if capture is not None:
            capture.offer(record)
        last_resort = logging.lastResort
        if (
            last_resort is not None
            and record.levelno >= last_resort.level
            and not _host_has_handlers(logging.getLogger(record.name))
        ):
            last_resort.handle(record)


_DISPATCHER = _LibraryLogDispatcher()


def _is_dispatcher(handler: logging.Handler) -> bool:
    return getattr(handler, "is_huckleberry_mcp_dispatcher", False) is True


def _install_dispatcher() -> None:
    library_logger = logging.getLogger(LIBRARY_LOGGER)
    for handler in list(library_logger.handlers):
        if _is_dispatcher(handler) and handler is not _DISPATCHER:
            library_logger.removeHandler(handler)  # left over from a module reload
    if _DISPATCHER not in library_logger.handlers:
        library_logger.addHandler(_DISPATCHER)


def _library_can_report_errors() -> bool:
    """Whether the library's ERROR records will reach our dispatcher (see module docstring)."""
    library_logger = logging.getLogger(LIBRARY_LOGGER)
    return (
        not library_logger.disabled
        and not library_logger.filters
        and library_logger.isEnabledFor(logging.ERROR)
    )


def _host_has_handlers(logger: logging.Logger) -> bool:
    """Whether the host configured any handler (other than ours) that will see this logger's records."""
    current: logging.Logger | None = logger
    while current is not None:
        if any(not _is_dispatcher(handler) for handler in current.handlers):
            return True
        if not current.propagate:
            return False
        current = current.parent
    return False


_SHORT_REPR = reprlib.Repr(maxstring=60, maxother=60, maxlist=5, maxdict=5, maxlevel=2)


def _short(value: Any) -> str:
    """A bounded repr, so one huge stored value can't flood the tool output."""
    return _SHORT_REPR.repr(value)


def _start_of(data: Dict[str, Any]) -> Optional[float]:
    start = data.get("start")
    return float(start) if isinstance(start, (int, float)) and not isinstance(start, bool) else None


# Trailing location parts pydantic adds for each member of a union-typed field
_TYPE_TAGS = {"int", "float", "str", "bool", "none", "list", "dict"}


def _problem_text(source: HistorySource, data: Dict[str, Any], error: ValidationError) -> str:
    # For union types, re-validate against the one model this entry's mode selects, so the
    # message names the actual bad field instead of complaints from unrelated union members.
    mode = data.get("mode")
    if source.models_by_mode and (not isinstance(mode, str) or mode not in source.models_by_mode):
        return f"unsupported mode {_short(mode)} (expected one of: {', '.join(source.models_by_mode)})"
    model = source.models_by_mode.get(mode) if isinstance(mode, str) else None
    if model is not None:
        try:
            model.model_validate(data)
        except ValidationError as focused:
            error = focused
    # Group pydantic's per-type sub-errors (e.g. "amount.int" + "amount.float" for a
    # number field) under the field itself, keeping at most 3 fields.
    grouped: Dict[str, List[Any]] = {}
    for issue in error.errors():
        parts = [str(part) for part in issue.get("loc", ())]
        while parts and parts[-1] in _TYPE_TAGS:
            parts.pop()
        grouped.setdefault(".".join(parts) or "entry", []).append(issue)
    details = []
    for location, issues in list(grouped.items())[:3]:
        value = issues[0].get("input")
        got = "" if isinstance(value, dict) else f" (got {_short(value)})"
        message = issues[0].get("msg") if len(issues) == 1 else _expected(issues)
        details.append(f"{location}: {message}{got}")
    return "; ".join(details) or str(error)


def _expected(issues: List[Any]) -> str:
    """One message for a union-typed field's per-type sub-errors (e.g. int | float)."""
    kinds = {str(issue.get("type", "")).split("_")[0] for issue in issues}
    if kinds <= {"int", "float"}:
        return "Expected a number"
    return "Invalid value"


def _skipped_item(
    source: HistorySource,
    data: Dict[str, Any],
    problem: str,
    tz: tzinfo | None,
    kind: str = "entry",
    where: str = "",
    in_list_batch: bool = False,
) -> Dict[str, Any]:
    """kind: "entry" (a dated entry), "undated" (no usable time) or "batch" (a malformed batch).

    ``where`` is the storage location (document id, plus the key inside a batch); it only
    breaks ties so the order is stable.
    """
    start = _start_of(data)
    mode = data.get("mode")
    return {
        "_kind": kind,
        "_where": where,
        "time": timestamp_to_local_iso(start, tz) if start is not None else None,
        "mode": mode if isinstance(mode, str) else None,
        "problem": problem,
        # repair_growth_units can only fix dated entries stored as documents or map batches:
        # an undated entry stays unreadable after repair, and list-shaped batches can't be
        # updated in place by field path.
        "repairable": kind == "entry" and not in_list_batch and bool(_fixes_for(data)),
        "_start": start,
    }


async def _tolerant_read(
    api, source: HistorySource, child_uid: str, start: datetime, end: datetime, tz: tzinfo | None
) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """Read every entry in [start, end) one by one, validating each separately."""
    start_ts, end_ts = start.timestamp(), end.timestamp()
    client = await api._get_firestore_client()
    entries_ref = client.collection(source.collection).document(child_uid).collection(source.subcollection)

    entries: List[Any] = []
    skipped: List[Dict[str, Any]] = []

    def take(data: Dict[str, Any], where: str, in_list_batch: bool = False) -> None:
        try:
            entries.append(source.adapter.validate_python(data))
        except ValidationError as error:
            skipped.append(_skipped_item(
                source, data, _problem_text(source, data, error), tz, where=where, in_list_batch=in_list_batch
            ))

    regular = (
        entries_ref.where(filter=firestore.FieldFilter("start", ">=", start_ts))
        .where(filter=firestore.FieldFilter("start", "<", end_ts))
        .order_by("start")
        .stream()
    )
    async for doc in regular:
        data = doc.to_dict()
        if data and not data.get("multi"):
            take(data, doc.id)

    # Batched "multi" documents can't be filtered by the nested start time in the query
    async for doc in entries_ref.where(filter=firestore.FieldFilter("multi", "==", True)).stream():
        batch = (doc.to_dict() or {}).get("data")
        if isinstance(batch, dict):
            batch_entries = [(f"{doc.id}/{key}", value) for key, value in batch.items()]
        elif isinstance(batch, list):
            batch_entries = [(f"{doc.id}/{index}", value) for index, value in enumerate(batch)]
        else:
            batch_entries = []
            if batch is not None:
                skipped.append(_skipped_item(
                    source, {}, f"batched document {doc.id!r} has unreadable data ({type(batch).__name__})", tz,
                    kind="batch", where=doc.id,
                ))
        for where, entry in batch_entries:
            if not isinstance(entry, dict):
                # Report rather than silently drop
                skipped.append(_skipped_item(
                    source, {}, f"entry in batched document {doc.id!r} is not a record (got {_short(entry)})", tz,
                    kind="batch", where=where,
                ))
                continue
            entry_start = _start_of(entry)
            if entry_start is None:
                # Can't place it in any date range; report it (as having no time) rather than drop it
                skipped.append(_skipped_item(
                    source, entry, "entry has no valid start time", tz, kind="undated", where=where
                ))
            elif start_ts <= entry_start < end_ts:
                take(entry, where, in_list_batch=isinstance(batch, list))

    # Firestore maps are unordered: return skipped entries in a stable order - by time
    # (unknown times last), then by storage location so ties don't reorder between calls
    skipped.sort(key=lambda item: (item["_start"] is None, item["_start"] or 0.0, item["_where"]))
    return entries, skipped


async def read_history(
    api, tracker: str, child_uid: str, start: datetime, end: datetime, tz: tzinfo | None
) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """Return (entries, skipped) for a tracker's history in [start, end).

    ``skipped`` lists entries that exist but couldn't be read (see ``_skipped_item``).
    It is empty in the normal case, where the library's own result is returned unchanged.
    """
    source = SOURCES[tracker]
    if not _library_can_report_errors():
        # Truncation would be invisible, so read entry by entry every time
        return await _tolerant_read(api, source, child_uid, start, end, tz)
    _install_dispatcher()
    capture = _FetchErrorCapture(source.log_subject)
    token = _ACTIVE_CAPTURE.set(capture)
    try:
        entries = await getattr(api, source.method)(child_uid, start, end)
    finally:
        _ACTIVE_CAPTURE.reset(token)

    if not capture.records:
        return entries, []
    return await _tolerant_read(api, source, child_uid, start, end, tz)


def skipped_for_mode(skipped: List[Dict[str, Any]], mode: Optional[str]) -> List[Dict[str, Any]]:
    """Keep skipped entries relevant to a mode filter (or whose mode couldn't be read)."""
    if mode is None:
        return skipped
    return [item for item in skipped if item["mode"] in (mode, None)]


# Cap on how many skipped entries are listed individually (counts in the message are exact)
MAX_SKIPPED_LISTED = 20


def skipped_warning(skipped: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The trailing warning item history tools append when entries couldn't be read."""
    if not skipped:
        return []
    def count(kind: str) -> int:
        return sum(1 for item in skipped if item["_kind"] == kind)

    def entries(n: int) -> str:
        return f"{n} stored entr{'y' if n == 1 else 'ies'}"

    in_range, undated, batch = count("entry"), count("undated"), count("batch")
    parts = []
    if in_range:
        parts.append(
            f"{entries(in_range)} in this range could not be read and "
            f"{'is' if in_range == 1 else 'are'} not included above."
        )
    if undated:
        parts.append(
            f"{entries(undated)} with no usable time could not be read ("
            f"{'it' if undated == 1 else 'they'} can't be placed in any date range, so "
            f"{'it is' if undated == 1 else 'they are'} reported on every history read)."
        )
    if batch:
        parts.append(
            f"{batch} part{'' if batch == 1 else 's'} of batched records could not be read at all, so "
            "entries from any date may be missing (reported on every history read)."
        )
    message = " ".join(parts) + (
        " They exist in the Huckleberry app but contain values the huckleberry-api library doesn't recognize."
    )
    if any(item["repairable"] for item in skipped):
        message += REPAIR_HINT
    warning: Dict[str, Any] = {
        "warning": message,
        "skipped": [
            {"time": item["time"], "mode": item["mode"], "problem": item["problem"]}
            for item in skipped[:MAX_SKIPPED_LISTED]
        ],
    }
    if len(skipped) > MAX_SKIPPED_LISTED:
        warning["more_skipped"] = len(skipped) - MAX_SKIPPED_LISTED
    return [warning]
