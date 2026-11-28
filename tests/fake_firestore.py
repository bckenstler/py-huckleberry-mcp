"""Minimal in-memory stand-in for google.cloud.firestore's AsyncClient.

Supports exactly what huckleberry-api uses: document get/set(merge)/update
(dotted paths, DELETE_FIELD), subcollections, and simple where/order_by
queries streamed asynchronously. Lets the tests run the real library code
instead of mocking its methods.
"""

import copy
import operator

from google.api_core.exceptions import NotFound
from google.cloud.firestore import DELETE_FIELD
from google.cloud.firestore_v1.field_path import parse_field_path

_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def _deep_merge(target: dict, data: dict) -> None:
    for key, value in data.items():
        if value is DELETE_FIELD:
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(_strip_sentinels(value))


def _strip_sentinels(value):
    if isinstance(value, dict):
        return {k: _strip_sentinels(v) for k, v in value.items() if v is not DELETE_FIELD}
    return value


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
        if merge and self.path in self._db.docs:
            _deep_merge(self._db.docs[self.path], data)
        else:
            self._db.docs[self.path] = copy.deepcopy(_strip_sentinels(data))

    async def update(self, data: dict) -> None:
        if self.path not in self._db.docs:
            raise NotFound(f"No document to update: {self.path}")
        doc = self._db.docs[self.path]
        for dotted, value in data.items():
            parts = parse_field_path(dotted)
            parent = doc
            for part in parts[:-1]:
                parent = parent.setdefault(part, {})
            if value is DELETE_FIELD:
                parent.pop(parts[-1], None)
            else:
                parent[parts[-1]] = copy.deepcopy(_strip_sentinels(value))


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
