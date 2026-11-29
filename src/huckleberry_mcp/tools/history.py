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
- If the host process raises the ``huckleberry_api`` logger above ERROR or
  disables logging, no record is emitted and truncation can't be detected.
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


# The capture belonging to the history read running in the current asyncio task.
# Library log records are emitted in the caller's task, so concurrent reads (other
# trackers, or the same tracker for another child) never see each other's records.
_ACTIVE_CAPTURE: contextvars.ContextVar["_FetchErrorCapture | None"] = contextvars.ContextVar(
    "huckleberry_mcp_active_capture", default=None
)


class _FetchErrorCapture(logging.Handler):
    """Collects this call's 'Error fetching <subject>: ...' log records."""

    def __init__(self, subject: str) -> None:
        super().__init__(level=logging.ERROR)
        self.prefix = f"Error fetching {subject}"
        self.records: List[logging.LogRecord] = []

    @property
    def messages(self) -> List[str]:
        return [record.getMessage() for record in self.records]

    def emit(self, record: logging.LogRecord) -> None:
        if _ACTIVE_CAPTURE.get() is not self:
            return
        if record.getMessage().startswith(self.prefix):
            self.records.append(record)


def _start_of(data: Dict[str, Any]) -> Optional[float]:
    start = data.get("start")
    return float(start) if isinstance(start, (int, float)) and not isinstance(start, bool) else None


# Trailing location parts pydantic adds for each member of a union-typed field
_TYPE_TAGS = {"int", "float", "str", "bool", "none", "list", "dict"}


def _problem_text(source: HistorySource, data: Dict[str, Any], error: ValidationError) -> str:
    # For union types, re-validate against the one model this entry's mode selects, so the
    # message names the actual bad field instead of complaints from unrelated union members.
    mode = data.get("mode")
    if source.models_by_mode and mode not in source.models_by_mode:
        return f"unsupported mode {mode!r} (expected one of: {', '.join(source.models_by_mode)})"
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
        got = "" if isinstance(value, dict) else f" (got {value!r})"
        message = issues[0].get("msg") if len(issues) == 1 else "Invalid value"
        details.append(f"{location}: {message}{got}")
    return "; ".join(details) or str(error)


def _skipped_item(source: HistorySource, data: Dict[str, Any], problem: str, tz: tzinfo | None) -> Dict[str, Any]:
    start = _start_of(data)
    mode = data.get("mode")
    return {
        "time": timestamp_to_local_iso(start, tz) if start is not None else None,
        "mode": mode if isinstance(mode, str) else None,
        "problem": problem,
        "repairable": bool(_fixes_for(data)),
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

    def take(data: Dict[str, Any]) -> None:
        try:
            entries.append(source.adapter.validate_python(data))
        except ValidationError as error:
            skipped.append(_skipped_item(source, data, _problem_text(source, data, error), tz))

    regular = (
        entries_ref.where(filter=firestore.FieldFilter("start", ">=", start_ts))
        .where(filter=firestore.FieldFilter("start", "<", end_ts))
        .order_by("start")
        .stream()
    )
    async for doc in regular:
        data = doc.to_dict()
        if data and not data.get("multi"):
            take(data)

    # Batched "multi" documents can't be filtered by the nested start time in the query
    async for doc in entries_ref.where(filter=firestore.FieldFilter("multi", "==", True)).stream():
        batch = (doc.to_dict() or {}).get("data")
        if isinstance(batch, dict):
            batch_entries = list(batch.values())
        elif isinstance(batch, list):
            batch_entries = batch
        else:
            batch_entries = []
            if batch is not None:
                skipped.append(_skipped_item(
                    source, {}, f"batched document {doc.id!r} has unreadable data ({type(batch).__name__})", tz
                ))
        for entry in batch_entries:
            if not isinstance(entry, dict):
                # Report rather than silently drop
                skipped.append(_skipped_item(
                    source, {}, f"entry in batched document {doc.id!r} is not a record (got {entry!r})", tz
                ))
                continue
            entry_start = _start_of(entry)
            if entry_start is None:
                # Can't place it in any date range; report it (as having no time) rather than drop it
                skipped.append(_skipped_item(source, entry, "entry has no valid start time", tz))
            elif start_ts <= entry_start < end_ts:
                take(entry)

    # Firestore maps are unordered: return skipped entries in time order (unknown times last)
    skipped.sort(key=lambda item: (item["_start"] is None, item["_start"] or 0.0))
    return entries, skipped


def _host_has_handlers(logger: logging.Logger) -> bool:
    """Whether the host configured any handler that will show the library's records."""
    return logger.hasHandlers()


async def read_history(
    api, tracker: str, child_uid: str, start: datetime, end: datetime, tz: tzinfo | None
) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """Return (entries, skipped) for a tracker's history in [start, end).

    ``skipped`` lists entries that exist but couldn't be read (see ``_skipped_item``).
    It is empty in the normal case, where the library's own result is returned unchanged.
    """
    source = SOURCES[tracker]
    capture = _FetchErrorCapture(source.log_subject)
    library_logger = logging.getLogger(LIBRARY_LOGGER)
    # Python prints records to stderr (logging.lastResort) only when no handler exists;
    # adding ours would hide the library's errors, so forward them in that case.
    host_has_handlers = _host_has_handlers(library_logger)
    token = _ACTIVE_CAPTURE.set(capture)
    library_logger.addHandler(capture)
    try:
        entries = await getattr(api, source.method)(child_uid, start, end)
    finally:
        library_logger.removeHandler(capture)
        _ACTIVE_CAPTURE.reset(token)

    if not host_has_handlers and logging.lastResort is not None:
        for record in capture.records:
            logging.lastResort.handle(record)

    if not capture.records:
        return entries, []
    return await _tolerant_read(api, source, child_uid, start, end, tz)


def skipped_for_mode(skipped: List[Dict[str, Any]], mode: Optional[str]) -> List[Dict[str, Any]]:
    """Keep skipped entries relevant to a mode filter (or whose mode couldn't be read)."""
    if mode is None:
        return skipped
    return [item for item in skipped if item["mode"] in (mode, None)]


def skipped_warning(skipped: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The trailing warning item history tools append when entries couldn't be read."""
    if not skipped:
        return []
    in_range = sum(1 for item in skipped if item["time"] is not None)
    undated = len(skipped) - in_range
    parts = []
    if in_range:
        parts.append(
            f"{in_range} stored entr{'y' if in_range == 1 else 'ies'} in this range could not be read "
            f"and {'is' if in_range == 1 else 'are'} not included above."
        )
    if undated:
        parts.append(
            f"{undated} stored entr{'y' if undated == 1 else 'ies'} with no usable time could not be "
            "read (it can't be placed in any date range, so it is reported on every history read)."
        )
    message = " ".join(parts) + (
        " They exist in the Huckleberry app but contain values the huckleberry-api library doesn't recognize."
    )
    if any(item["repairable"] for item in skipped):
        message += REPAIR_HINT
    return [{
        "warning": message,
        "skipped": [
            {"time": item["time"], "mode": item["mode"], "problem": item["problem"]} for item in skipped
        ],
    }]
