import hashlib
import http.client
import json
import struct
import unittest
from unittest.mock import patch
from threading import Thread
import zlib

from services.attendance import photos, store
from services.attendance.http import attendance_server, parse_multipart
from services.auth.policy import Identity
from infrastructure.swift.errors import ServiceAuthenticationRequired


def _chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


IMAGE = (b"\x89PNG\r\n\x1a\n"
         + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
         + _chunk(b"IDAT", zlib.compress(b"\0\x22\x66\xaa"))
         + _chunk(b"IEND", b""))
IDENTITY = Identity(
    subject_id="synthetic-teacher", project_id="synthetic-project",
    roles=frozenset({"teacher"}), human=True,
    module_permissions={"synthetic-module": frozenset({"attendance.upload"})},
)


def reservation(*, state="reserved", digest=None, etag=None):
    return store.UploadReservation(
        requester_id=IDENTITY.subject_id, session_id="synthetic-session",
        idempotency_key="synthetic-idempotency",
        request_digest=digest or hashlib.sha256(IMAGE).hexdigest(),
        expected_etag=etag or hashlib.md5(IMAGE, usedforsecurity=False).hexdigest(),
        photo_id="synthetic-photo", container="cirrus-photos", object_id="synthetic-object",
        module_id="synthetic-module", snapshot_id="synthetic-roster", roster_version=3,
        content_type="image/png", correlation_id="synthetic-correlation",
        retention_seconds=3600, delete_at=5000, state=state,
    )


def multipart(*parts, boundary="synthetic-boundary"):
    body = bytearray()
    for headers, value in parts:
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(headers.encode("ascii"))
        body.extend(b"\r\n\r\n")
        body.extend(value)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", bytes(body)


class Writer:
    def __init__(self, receipt=None, error=None, inspection=None):
        self.receipt, self.error, self.inspection = receipt, error, inspection
        self.calls, self.inspections = [], []

    def upload(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.receipt

    def inspect(self, **kwargs):
        self.inspections.append(kwargs)
        return self.inspection


class FakeDB:
    def execute(self, query, params):
        class Result:
            @staticmethod
            def fetchone():
                return {
                    "session_id": "synthetic-session", "snapshot_id": "synthetic-roster",
                    "revision": 1, "module_id": "synthetic-module", "roster_version": 3,
                    "created_by": IDENTITY.subject_id, "finalized": False,
                }
        return Result()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TokenValidator:
    def __init__(self, identity):
        self.identity = identity

    def validate(self, token):
        return self.identity if token == "synthetic-bearer" else None


class FakeUploadService:
    def __init__(self):
        self.calls = []

    def upload(self, identity, **kwargs):
        self.calls.append((identity, kwargs))
        return {
            "photo_id": "synthetic-photo", "state": "stored",
            "session_id": "synthetic-session", "correlation_id": kwargs["correlation_id"],
        }


class PhotoUploadTests(unittest.TestCase):
    def test_http_endpoint_authenticates_scopes_and_returns_contract_response(self):
        upload = FakeUploadService()
        server = attendance_server(
            ("127.0.0.1", 0), connect=FakeDB, token_validator=TokenValidator(IDENTITY),
            upload_service=upload, project_id="synthetic-project", max_photo_bytes=1024,
        )
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            content_type, body = multipart(
                ('Content-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
                 'Content-Type: image/png', IMAGE),
            )
            connection = http.client.HTTPConnection(*server.server_address, timeout=5)
            connection.request(
                "POST", "/api/v1/attendance/sessions/synthetic-session/photos",
                body=body, headers={
                    "Authorization": "Bearer synthetic-bearer",
                    "Content-Type": content_type,
                    "Content-Length": str(len(body)),
                    "X-Correlation-ID": "synthetic-correlation",
                    "Idempotency-Key": "synthetic-idempotency",
                },
            )
            response = connection.getresponse()
            payload = response.read()
            self.assertEqual(response.status, 201)
            self.assertEqual(response.getheader("X-Correlation-ID"), "synthetic-correlation")
            self.assertEqual(json.loads(payload)["photo_id"], "synthetic-photo")
            self.assertEqual(len(upload.calls), 1)
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_http_endpoint_denies_missing_auth_before_upload(self):
        upload = FakeUploadService()
        server = attendance_server(
            ("127.0.0.1", 0), connect=FakeDB, token_validator=TokenValidator(None),
            upload_service=upload, project_id="synthetic-project", max_photo_bytes=1024,
        )
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            content_type, body = multipart(
                ('Content-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
                 'Content-Type: image/png', IMAGE),
            )
            connection = http.client.HTTPConnection(*server.server_address, timeout=5)
            connection.request(
                "POST", "/api/v1/attendance/sessions/synthetic-session/photos",
                body=body, headers={
                    "Authorization": "Bearer denied",
                    "Content-Type": content_type,
                    "X-Correlation-ID": "synthetic-correlation",
                    "Idempotency-Key": "synthetic-idempotency",
                },
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 401)
            response.read()
            self.assertEqual(upload.calls, [])
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_multipart_accepts_exact_file_and_matching_trace(self):
        content_type, body = multipart(
            ('Content-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
             'Content-Type: image/png', IMAGE),
            ('Content-Disposition: form-data; name="correlation_id"\r\n'
             'Content-Type: text/plain; charset=us-ascii', b"synthetic-correlation"),
        )
        content, media_type, correlation = parse_multipart(content_type, body, max_photo_bytes=1024)
        self.assertEqual((content, media_type, correlation),
                         (IMAGE, "image/png", "synthetic-correlation"))

    def test_multipart_rejects_missing_file_duplicate_fields_unknown_parts_and_oversize(self):
        cases = [
            multipart(('Content-Disposition: form-data; name="correlation_id"\r\n'
                       'Content-Type: text/plain', b"x")),
            multipart(('Content-Disposition: form-data; name="file"\r\n'
                       'Content-Type: image/png', IMAGE),
                      ('Content-Disposition: form-data; name="file"\r\n'
                       'Content-Type: image/png', IMAGE)),
            multipart(('Content-Disposition: form-data; name="secret"\r\n'
                       'Content-Type: text/plain', b"x")),
            multipart(('Content-Disposition: form-data; name="file"\r\n'
                       'Content-Type: image/png', b"x" * 20)),
        ]
        for content_type, body in cases:
            with self.subTest(body_len=len(body)), self.assertRaises(store.ServiceError):
                parse_multipart(content_type, body, max_photo_bytes=10)

    def test_multipart_rejects_transfer_encoding_preamble_and_bad_boundary(self):
        content_type, body = multipart(
            ('Content-Disposition: form-data; name="file"\r\n'
             'Content-Type: image/png\r\nContent-Transfer-Encoding: base64', IMAGE),
        )
        for content_type, body in (
            (content_type, body),
            ("multipart/form-data", body),
            ("multipart/form-data; boundary=bad", b"preamble\r\n" + body),
        ):
            with self.subTest(content_type=content_type), self.assertRaises(store.ServiceError):
                parse_multipart(content_type, body, max_photo_bytes=1024)

    def test_multipart_rejects_duplicate_disposition_and_boundary_parameters(self):
        content_type, body = multipart(
            ('Content-Disposition: form-data; name="file"; name="correlation_id"\r\n'
             'Content-Type: image/png', IMAGE),
        )
        with self.assertRaises(store.ServiceError):
            parse_multipart(content_type, body, max_photo_bytes=1024)
        with self.assertRaises(store.ServiceError):
            parse_multipart(content_type + "; boundary=other", body, max_photo_bytes=1024)

    def test_upload_stores_reference_and_returns_original_trace(self):
        ref = type("Ref", (), {"container": "cirrus-photos", "object_id": "synthetic-object",
                               "etag": hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()})()
        receipt = type("Receipt", (), {"ref": ref, "delete_at": 5000})()
        writer = Writer(receipt)
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=writer, project_id="synthetic-project",
            container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
            now_epoch=lambda: 1000,
        )
        with patch.object(photos.store, "reserve_upload", return_value=reservation()) as reserve, \
             patch.object(photos.store, "complete_upload",
                          return_value=("synthetic-photo", "synthetic-correlation")) as complete:
            result = service.upload(
                IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
            )
        self.assertEqual(result, {
            "photo_id": "synthetic-photo", "state": "stored",
            "session_id": "synthetic-session", "correlation_id": "synthetic-correlation",
        })
        self.assertNotIn("content", reserve.call_args.kwargs)
        self.assertEqual(writer.calls[0]["delete_at"], 5000)
        complete.assert_called_once()

    def test_stored_retry_returns_original_receipt_without_swift_or_new_outbox(self):
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=Writer(), project_id="synthetic-project",
            container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
            now_epoch=lambda: 1000,
        )
        with patch.object(photos, "decode_photo"), \
             patch.object(photos.store, "reserve_upload", return_value=reservation(state="stored")), \
             patch.object(photos.store, "complete_upload") as complete:
            result = service.upload(
                IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                correlation_id="new-correlation", content=IMAGE, declared_type="image/png",
            )
        self.assertEqual(result["correlation_id"], "synthetic-correlation")
        complete.assert_not_called()

    def test_writer_timeout_leaves_reservation_for_same_key_retry(self):
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=Writer(error=TimeoutError()),
            project_id="synthetic-project", container="cirrus-photos",
            max_photo_bytes=1024, retention_seconds=3600, now_epoch=lambda: 1000,
        )
        with patch.object(photos.store, "reserve_upload", return_value=reservation()) as reserve, \
             patch.object(photos.store, "complete_upload") as complete:
            with self.assertRaises(store.ServiceError) as error:
                service.upload(
                    IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                    correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
                )
        self.assertEqual(error.exception.status, 503)
        reserve.assert_called_once()
        complete.assert_not_called()

    def test_authentication_failure_does_not_reconcile_or_complete_upload(self):
        writer = Writer(error=ServiceAuthenticationRequired("synthetic invalid scope"))
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=writer, project_id="synthetic-project", container="cirrus-photos",
            max_photo_bytes=1024, retention_seconds=3600, now_epoch=lambda: 1000,
        )
        with patch.object(photos.store, "reserve_upload", return_value=reservation()) as reserve, \
             patch.object(photos.store, "complete_upload") as complete:
            with self.assertRaises(ServiceAuthenticationRequired):
                service.upload(
                    IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                    correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
                )
        reserve.assert_called_once()
        complete.assert_not_called()
        self.assertEqual(writer.inspections, [])

    def test_ambiguous_writer_timeout_reconciles_matching_metadata_only(self):
        ref = type("Ref", (), {"container": "cirrus-photos", "object_id": "synthetic-object",
                               "etag": hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()})()
        receipt = type("Receipt", (), {"ref": ref, "delete_at": 5000})()
        writer = Writer(error=TimeoutError(), inspection=receipt)
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=writer, project_id="synthetic-project",
            container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
            now_epoch=lambda: 1000,
        )
        with patch.object(photos, "decode_photo"), \
             patch.object(photos.store, "reserve_upload", return_value=reservation()), \
             patch.object(photos.store, "complete_upload",
                          return_value=("synthetic-photo", "synthetic-correlation")) as complete:
            result = service.upload(
                IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
            )
        self.assertEqual(result["photo_id"], "synthetic-photo")
        self.assertEqual(writer.inspections, [{
            "container": "cirrus-photos", "object_id": "synthetic-object",
        }])
        complete.assert_called_once()

    def test_ambiguous_writer_timeout_refuses_missing_or_conflicting_object(self):
        good_ref = type("Ref", (), {"container": "cirrus-photos", "object_id": "synthetic-object",
                                    "etag": hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()})()
        bad_ref = type("Ref", (), {"container": "cirrus-photos", "object_id": "synthetic-object",
                                   "etag": "f" * 32})()
        cases = (None, type("Receipt", (), {"ref": bad_ref, "delete_at": 5000})(),
                 type("Receipt", (), {"ref": good_ref, "delete_at": 5001})())
        for inspection in cases:
            writer = Writer(error=TimeoutError(), inspection=inspection)
            service = photos.PhotoUploadService(
                connect=lambda: None, writer=writer, project_id="synthetic-project",
                container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
                now_epoch=lambda: 1000,
            )
            with self.subTest(inspection=inspection), \
                 patch.object(photos, "decode_photo"), \
                 patch.object(photos.store, "reserve_upload", return_value=reservation()), \
                 patch.object(photos.store, "complete_upload") as complete:
                with self.assertRaises(store.ServiceError) as error:
                    service.upload(
                        IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                        correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
                    )
                self.assertIn(error.exception.status, (409, 503))
                complete.assert_not_called()

    def test_expired_object_is_not_announced_after_slow_swift_write(self):
        ref = type("Ref", (), {"container": "cirrus-photos", "object_id": "synthetic-object",
                               "etag": hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()})()
        receipt = type("Receipt", (), {"ref": ref, "delete_at": 5000})()
        clock_values = iter((1000, 1000, 5000))
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=Writer(receipt), project_id="synthetic-project",
            container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
            now_epoch=lambda: next(clock_values),
        )
        with patch.object(photos, "decode_photo"), \
             patch.object(photos.store, "reserve_upload", return_value=reservation()), \
             patch.object(photos.store, "complete_upload") as complete:
            with self.assertRaises(store.ServiceError) as error:
                service.upload(
                    IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                    correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
                )
        self.assertEqual(error.exception.status, 409)
        complete.assert_not_called()

    def test_upload_rejects_mime_spoof_and_bad_image_before_reserving(self):
        service = photos.PhotoUploadService(
            connect=lambda: None, writer=Writer(), project_id="synthetic-project",
            container="cirrus-photos", max_photo_bytes=1024, retention_seconds=3600,
        )
        with patch.object(photos.store, "reserve_upload") as reserve:
            with self.assertRaises(store.ServiceError):
                service.upload(
                    IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                    correlation_id="synthetic-correlation", content=b"not image", declared_type="image/png",
                )
            reserve.assert_not_called()
        with patch.object(photos, "decode_photo", side_effect=photos.InvalidPhoto()), \
             patch.object(photos.store, "reserve_upload") as reserve:
            with self.assertRaises(store.ServiceError) as error:
                service.upload(
                    IDENTITY, session_id="synthetic-session", idempotency_key="synthetic-idempotency",
                    correlation_id="synthetic-correlation", content=IMAGE, declared_type="image/png",
                )
        self.assertEqual(error.exception.status, 422)
        reserve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
