"""Minimal in-memory stand-in for google.cloud.firestore's AsyncClient.

Supports exactly what huckleberry-api uses: document get/set(merge)/update
(dotted paths, DELETE_FIELD), subcollections, and simple where/order_by
queries streamed asynchronously. Lets the tests run the real library code
instead of mocking its methods.

Writes go through the real google-cloud-firestore client's write builders
(``_helpers.pbs_for_set_with_merge`` / ``pbs_for_set_no_merge`` /
``pbs_for_update``), so invalid writes raise the same errors the real client
would, and the resulting update mask is applied the way the server applies it
(e.g. merging an empty map replaces the field). Data round-trips through
protobuf encoding, so map ordering is not preserved - as in production.
"""

import copy
import operator

from google.api_core.exceptions import NotFound
from google.cloud.firestore_v1 import _helpers
from google.cloud.firestore_v1.field_path import FieldPath

_DOC_PREFIX = "projects/fake/databases/(default)/documents/"

_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def _apply_write(doc: dict, write) -> None:
    """Apply a Write protobuf's update_mask to a stored document, like the server does."""
    fields = _helpers.decode_dict(write.update.fields, None)
    for path in write.update_mask.field_paths:
        parts = FieldPath.from_api_repr(path).parts
        source, present = fields, True
        for part in parts:
            if isinstance(source, dict) and part in source:
                source = source[part]
            else:
                present = False
                break
        target = doc
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                target[part] = {}
            target = target[part]
        if present:
            target[parts[-1]] = copy.deepcopy(source)
        else:
            target.pop(parts[-1], None)


def _get_path(data: dict, dotted: str):
    current = data
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


class FakeSnapshot:
    def __init__(self, doc_id: str, data: dict | None):
        self.id = doc_id
        self._data = copy.deepcopy(data) if data is not None else None

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self):
        return copy.deepcopy(self._data) if self._data is not None else None


class FakeDocumentReference:
    def __init__(self, db: "FakeFirestore", path: str):
        self._db = db
        self.path = path
        self.id = path.rsplit("/", 1)[-1]

    def collection(self, name: str) -> "FakeCollection":
        return FakeCollection(self._db, f"{self.path}/{name}")

    async def get(self, timeout=None, **_kwargs) -> FakeSnapshot:
        return FakeSnapshot(self.id, self._db.docs.get(self.path))

    async def set(self, data: dict, merge: bool = False) -> None:
        name = _DOC_PREFIX + self.path
        if merge:
            [write] = _helpers.pbs_for_set_with_merge(name, data, merge)
            _apply_write(self._db.docs.setdefault(self.path, {}), write)
        else:
            [write] = _helpers.pbs_for_set_no_merge(name, data)
            self._db.docs[self.path] = _helpers.decode_dict(write.update.fields, None)

    async def update(self, data: dict) -> None:
        [write] = _helpers.pbs_for_update(_DOC_PREFIX + self.path, data, None)
        if self.path not in self._db.docs:
            raise NotFound(f"No document to update: {self.path}")
        _apply_write(self._db.docs[self.path], write)


class FakeQuery:
    def __init__(self, collection: "FakeCollection", filters=(), order=None):
        self._collection = collection
        self._filters = list(filters)
        self._order = order

    def where(self, field_path=None, op_string=None, value=None, *, filter=None):
        if filter is not None:
            field_path, op_string, value = filter.field_path, filter.op_string, filter.value
        return FakeQuery(self._collection, [*self._filters, (field_path, op_string, value)], self._order)

    def order_by(self, field_path, **_kwargs):
        return FakeQuery(self._collection, self._filters, field_path)

    async def stream(self):
        matches = []
        for doc_id, data in self._collection._children():
            ok = True
            for field, op, value in self._filters:
                actual = _get_path(data, field)
                try:
                    if actual is None or not _OPS[op](actual, value):
                        ok = False
                        break
                except TypeError:
                    ok = False
                    break
            if ok:
                matches.append((doc_id, data))
        if self._order:
            matches.sort(key=lambda item: _get_path(item[1], self._order))
        for doc_id, data in matches:
            yield FakeSnapshot(doc_id, data)


class FakeCollection(FakeQuery):
    def __init__(self, db: "FakeFirestore", path: str):
        self._db = db
        self.path = path
        super().__init__(self)

    def document(self, doc_id: str) -> FakeDocumentReference:
        return FakeDocumentReference(self._db, f"{self.path}/{doc_id}")

    def _children(self):
        prefix = self.path + "/"
        for path, data in list(self._db.docs.items()):
            rest = path[len(prefix):] if path.startswith(prefix) else None
            if rest and "/" not in rest:
                yield rest, data


class FakeFirestore:
    """In-memory document store keyed by full document path."""

    def __init__(self):
        self.docs: dict[str, dict] = {}

    def collection(self, name: str) -> FakeCollection:
        return FakeCollection(self, name)

    def document(self, path: str) -> FakeDocumentReference:
        return FakeDocumentReference(self, path)

    # Test helpers -------------------------------------------------------
    def get(self, path: str) -> dict | None:
        return copy.deepcopy(self.docs.get(path))

    def seed(self, path: str, data: dict) -> None:
        self.docs[path] = copy.deepcopy(data)

    def subcollection(self, path: str) -> list[dict]:
        prefix = path + "/"
        return [
            copy.deepcopy(data)
            for doc_path, data in self.docs.items()
            if doc_path.startswith(prefix) and "/" not in doc_path[len(prefix):]
        ]
