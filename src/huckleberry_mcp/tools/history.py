"""History reads that don't silently drop entries.

huckleberry-api's ``list_*`` history methods validate entries one at a time
inside a single ``try`` block. The first stored entry that doesn't match the
library's strict models (for example a value the app added after the library
was written) aborts the loop: the method logs "Error fetching ..." and returns
only the entries read so far, with no error.

``read_history`` calls the library method as usual and watches for that log
message. If it appears, it re-reads the range entry by entry with the same
library models, keeps every entry that validates, and reports the ones that
don't, so the tool can return complete history plus a warning.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any, Dict, List, Tuple

from google.cloud import firestore
from huckleberry_api.firebase_types import (
    FirebaseActivityIntervalData,
    FirebaseDiaperData,
    FirebaseFeedIntervalData,
    FirebasePumpIntervalData,
    FirebaseSleepIntervalData,
    HealthDataEntry,
)
from pydantic import TypeAdapter, ValidationError

from ..utils import timestamp_to_local_iso

# huckleberry-api logs through this logger name (see huckleberry_api/_common.py)
LIBRARY_LOGGER = "huckleberry_api.api"


@dataclass(frozen=True)
class HistorySource:
    method: str  # HuckleberryAPI method name
    collection: str  # root collection, e.g. "sleep"
    subcollection: str  # "intervals" (or "data" for health)
    adapter: TypeAdapter


SOURCES: Dict[str, HistorySource] = {
    "sleep": HistorySource("list_sleep_intervals", "sleep", "intervals", TypeAdapter(FirebaseSleepIntervalData)),
    "feed": HistorySource("list_feed_intervals", "feed", "intervals", TypeAdapter(FirebaseFeedIntervalData)),
    "diaper": HistorySource("list_diaper_intervals", "diaper", "intervals", TypeAdapter(FirebaseDiaperData)),
    "health": HistorySource("list_health_entries", "health", "data", TypeAdapter(HealthDataEntry)),
    "pump": HistorySource("list_pump_intervals", "pump", "intervals", TypeAdapter(FirebasePumpIntervalData)),
    "activity": HistorySource(
        "list_activity_intervals", "activities", "intervals", TypeAdapter(FirebaseActivityIntervalData)
    ),
}


class _FetchErrorCapture(logging.Handler):
    """Collects the library's 'Error fetching ...' log records."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Error fetching"):
            self.messages.append(message)


def _describe_problem(data: Dict[str, Any], error: ValidationError, tz: tzinfo | None) -> Dict[str, Any]:
    start = data.get("start")
    when = timestamp_to_local_iso(start, tz) if isinstance(start, (int, float)) else None
    details = []
    for issue in error.errors()[:3]:
        location = ".".join(str(part) for part in issue.get("loc", ()))
        value = issue.get("input")
        details.append(f"{location}: {issue.get('msg')} (got {value!r})")
    return {"time": when, "problem": "; ".join(details) or str(error)}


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
            skipped.append(_describe_problem(data, error, tz))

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
        batch = (doc.to_dict() or {}).get("data") or {}
        for entry in batch.values():
            entry_start = entry.get("start") if isinstance(entry, dict) else None
            if isinstance(entry_start, (int, float)) and start_ts <= entry_start < end_ts:
                take(entry)

    return entries, skipped


async def read_history(
    api, tracker: str, child_uid: str, start: datetime, end: datetime, tz: tzinfo | None
) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """Return (entries, skipped) for a tracker's history in [start, end).

    ``skipped`` lists entries that exist but couldn't be read, each as
    {"time": local ISO time or None, "problem": description}. It is empty
    in the normal case, where the library's own result is returned unchanged.
    """
    source = SOURCES[tracker]
    capture = _FetchErrorCapture()
    library_logger = logging.getLogger(LIBRARY_LOGGER)
    library_logger.addHandler(capture)
    try:
        entries = await getattr(api, source.method)(child_uid, start, end)
    finally:
        library_logger.removeHandler(capture)

    if not capture.messages:
        return entries, []
    return await _tolerant_read(api, source, child_uid, start, end, tz)


def skipped_warning(skipped: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The trailing warning item history tools append when entries couldn't be read."""
    if not skipped:
        return []
    return [{
        "warning": (
            f"{len(skipped)} stored entr{'y' if len(skipped) == 1 else 'ies'} in this range could not be "
            "read and are not included above. They exist in the Huckleberry app but contain values "
            "the huckleberry-api library doesn't recognize."
        ),
        "skipped": skipped,
    }]
