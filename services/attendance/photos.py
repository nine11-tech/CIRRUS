"""Photo upload transaction across attendance PostgreSQL and private Swift."""

from hashlib import md5, sha256
import time

from services.recognition.image_policy import InvalidPhoto, decode_photo

from . import store


MAX_MULTIPART_OVERHEAD = 64 * 1024
ALLOWED_TYPES = {"image/jpeg", "image/png"}


def sniff_content_type(content):
    if not isinstance(content, bytes):
        return None
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8"):
        return "image/jpeg"
    return None


class PhotoUploadService:
    def __init__(self, *, connect, writer, project_id, container, max_photo_bytes,
                 retention_seconds, now_epoch=time.time, now=None, make_id=None):
        if (not isinstance(project_id, str) or not project_id
                or not isinstance(container, str) or not container):
            raise ValueError("attendance project and Swift container are required")
        if (isinstance(max_photo_bytes, bool) or not isinstance(max_photo_bytes, int)
                or max_photo_bytes < 1):
            raise ValueError("max_photo_bytes must be positive")
        if (isinstance(retention_seconds, bool) or not isinstance(retention_seconds, int)
                or not 1 <= retention_seconds <= 2_147_483_647):
            raise ValueError("retention_seconds must fit a positive PostgreSQL integer")
        self.connect, self.writer = connect, writer
        self.project_id, self.container = project_id, container
        self.max_photo_bytes = max_photo_bytes
        self.retention_seconds = retention_seconds
        self.now_epoch = now_epoch
        self.now = now
        self.make_id = make_id

    def upload(self, identity, *, session_id, idempotency_key, correlation_id,
               content, declared_type):
        """Reserve a stable object ID, write the bytes, then atomically store ref + outbox."""
        content_type = sniff_content_type(content)
        if (not content or len(content) > self.max_photo_bytes
                or content_type is None or content_type != declared_type):
            raise store.ServiceError(422)
        try:
            decode_photo(content)
        except InvalidPhoto:
            raise store.ServiceError(422) from None
        request_digest = sha256(content).hexdigest()
        expected_etag = md5(content, usedforsecurity=False).hexdigest()
        now_epoch = int(self.now_epoch())
        reservation = store.reserve_upload(
            self.connect, requester_id=identity.subject_id, session_id=session_id,
            idempotency_key=idempotency_key, request_digest=request_digest,
            expected_etag=expected_etag, correlation_id=correlation_id,
            container=self.container, content_type=content_type,
            retention_seconds=self.retention_seconds,
            delete_at=now_epoch + self.retention_seconds, now_epoch=now_epoch,
        )
        if reservation.state == "stored":
            return response(reservation.photo_id, reservation.session_id,
                            reservation.correlation_id)
        if reservation.state != "reserved":
            raise store.ServiceError(409)
        remaining = reservation.delete_at - int(self.now_epoch())
        if remaining < 1:
            raise store.ServiceError(409)
        try:
            receipt = self.writer.upload(
                container=reservation.container, object_id=reservation.object_id,
                content=content, content_type=reservation.content_type,
                retention_seconds=remaining, delete_at=reservation.delete_at,
            )
        except OSError:
            # A PUT may have succeeded while its response was lost. Ask the
            # write-scoped adapter for metadata only; never overwrite or delete
            # an ambiguous object and never read photo bytes through the writer.
            try:
                receipt = self.writer.inspect(
                    container=reservation.container, object_id=reservation.object_id,
                )
            except OSError:
                raise store.ServiceError(503) from None
            if receipt is None:
                # Keep the reservation so a retry can use the same stable ID.
                raise store.ServiceError(503) from None
            if (receipt.ref.container != reservation.container
                    or receipt.ref.object_id != reservation.object_id
                    or receipt.ref.etag != reservation.expected_etag
                    or receipt.delete_at != reservation.delete_at):
                raise store.ServiceError(409) from None
        if receipt.delete_at != reservation.delete_at:
            raise store.ServiceError(503)
        if reservation.delete_at <= int(self.now_epoch()):
            raise store.ServiceError(409)
        event_id = self.make_id
        now = self.now
        photo_id, original_correlation = store.complete_upload(
            self.connect, reservation, receipt.ref,
            **({"now": now} if now else {}),
            **({"make_id": event_id} if event_id else {}),
        )
        return response(photo_id, session_id, original_correlation)


def response(photo_id, session_id, correlation_id):
    return {
        "photo_id": photo_id,
        "state": "stored",
        "session_id": session_id,
        "correlation_id": correlation_id,
    }
