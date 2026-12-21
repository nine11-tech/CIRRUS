"""Deterministic, in-memory Swift boundary used only by offline contract tests.

It performs no HTTP or Keystone calls and must never be presented as real Swift
evidence.  The interface deliberately models private reads, retention, deletion
and stable failure modes so the real adapter can replace it without changing its
callers.
"""
from dataclasses import dataclass
from hashlib import md5
import re
import time


class SwiftAdapterError(Exception):
    """Base class for failures that callers may map to transport responses."""


class AccessDenied(SwiftAdapterError):
    pass


class ObjectNotFound(SwiftAdapterError):
    pass


class ObjectConflict(SwiftAdapterError):
    pass


class RetentionExpired(ObjectNotFound):
    pass


class InvalidObject(SwiftAdapterError):
    pass


_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True)
class ObjectRef:
    container: str
    object_id: str
    etag: str
    delete_at: int


@dataclass
class _Stored:
    content: bytes
    ref: ObjectRef
    owner: str
    readers: frozenset[str]


class LocalSwiftAdapter:
    """Fail-closed local substitute; all objects are private by construction."""

    def __init__(self, *, clock=time.time):
        self._clock = clock
        self._objects = {}

    @staticmethod
    def _validate_name(value, label):
        if not isinstance(value, str) or not _NAME.fullmatch(value):
            raise InvalidObject(f"invalid {label}")

    @staticmethod
    def _validate_actor(actor):
        if not isinstance(actor, str) or not actor or actor != actor.strip():
            raise AccessDenied("a scoped actor is required")

    def upload(self, *, container, object_id, content, actor, retention_seconds,
               readers=()):
        self._validate_name(container, "container")
        self._validate_name(object_id, "object_id")
        self._validate_actor(actor)
        if not isinstance(content, bytes) or not content:
            raise InvalidObject("content must be non-empty bytes")
        if isinstance(retention_seconds, bool) or not isinstance(retention_seconds, int) \
                or retention_seconds <= 0:
            raise InvalidObject("retention_seconds must be a positive integer")
        key = (container, object_id)
        if key in self._objects and not self._expired(self._objects[key]):
            raise ObjectConflict("object already exists")
        now = int(self._clock())
        # Swift ETags are MD5 values; used here as an object integrity identifier,
        # never as a password hash or security signature.
        etag = md5(content, usedforsecurity=False).hexdigest()
        ref = ObjectRef(container, object_id, etag, now + retention_seconds)
        if isinstance(readers, (str, bytes)):
            raise InvalidObject("readers must be an iterable of scoped actor names")
        reader_values = tuple(readers)
        if any(not isinstance(value, str) or not value or value != value.strip()
               for value in reader_values):
            raise InvalidObject("readers must contain scoped actor names")
        allowed = frozenset((actor, *reader_values))
        self._objects[key] = _Stored(content, ref, actor, allowed)
        return ref

    def fetch(self, ref, *, actor):
        stored = self._lookup(ref)
        self._validate_actor(actor)
        if actor not in stored.readers:
            raise AccessDenied("private object read denied")
        return stored.content

    def delete(self, ref, *, actor):
        stored = self._lookup(ref)
        self._validate_actor(actor)
        if actor != stored.owner:
            raise AccessDenied("only the object owner may delete it")
        del self._objects[(ref.container, ref.object_id)]

    def _expired(self, stored):
        return int(self._clock()) >= stored.ref.delete_at

    def _lookup(self, ref):
        if not isinstance(ref, ObjectRef):
            raise InvalidObject("an ObjectRef is required")
        key = (ref.container, ref.object_id)
        stored = self._objects.get(key)
        if stored is None:
            raise ObjectNotFound("object not found")
        if stored.ref != ref:
            raise ObjectNotFound("object reference mismatch")
        if self._expired(stored):
            del self._objects[key]
            raise RetentionExpired("object retention has expired")
        return stored
