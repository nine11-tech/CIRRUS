"""Attendance integration tests using an isolated PostgreSQL cluster."""

from hashlib import md5, sha256
import json
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4


DATABASE_URL = os.environ.get("CIRRUS_TEST_DATABASE_URL")


@unittest.skipUnless(DATABASE_URL or os.environ.get("CIRRUS_POSTGRES_TESTS") == "1",
                     "PostgreSQL opt-in: make test-postgresql")
class AttendanceStorePostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from services.attendance.store import postgres_connector

        if not DATABASE_URL:
            from psycopg.conninfo import make_conninfo
            from tests.test_postgresql_schema import postgresql

            cluster = cls.enterClassContext(postgresql.TemporaryPostgres())
            dsn = make_conninfo(host=cluster.env["PGHOST"], port=cluster.env["PGPORT"],
                                dbname=cluster.env["PGDATABASE"], user=cluster.env["PGUSER"])
            cls.connector = staticmethod(postgres_connector(dsn))
            return
        parsed = urlsplit(DATABASE_URL)
        database_name = parsed.path.lstrip("/")
        if not database_name.startswith("cirrus_s02_19_test_"):
            raise RuntimeError("S02-19 PostgreSQL tests require a cirrus_s02_19_test_* database")

        from database import migrate

        migrate.apply(DATABASE_URL)
        cls.connector = staticmethod(postgres_connector(DATABASE_URL))

    def seed_session(self):
        suffix = uuid4().hex
        snapshot = f"snap{suffix}"
        module = f"mod{suffix}"
        session = f"sess{suffix}"
        with self.connector() as db:
            db.execute(
                "INSERT INTO attendance.roster_snapshots "
                "(snapshot_id, module_id, roster_version, source_id, captured_at, copied_by, "
                "correlation_id, row_count) VALUES (%s, %s, 1, %s, now(), %s, %s, 1)",
                (snapshot, module, f"src{suffix}", f"admin{suffix}", f"corr{suffix}"),
            )
            db.execute(
                "INSERT INTO attendance.roster_rows "
                "(snapshot_id, student_id, roster_position, student_name) VALUES (%s, %s, 1, %s)",
                (snapshot, f"student{suffix}", "Synthetic Student"),
            )
            db.execute(
                "INSERT INTO attendance.sessions "
                "(session_id, snapshot_id, created_by, correlation_id) VALUES (%s, %s, %s, %s)",
                (session, snapshot, f"teacher{suffix}", f"corr{suffix}"),
            )
        return {"session_id": session, "snapshot_id": snapshot, "module_id": module,
                "suffix": suffix}

    def reservation(self, binding, content, *, correlation=None):
        from services.attendance.store import reserve_upload

        digest = sha256(content).hexdigest()
        return reserve_upload(
            self.connector, requester_id=f"teacher{binding['suffix']}",
            session_id=binding["session_id"], idempotency_key="synthetic-upload",
            request_digest=digest, expected_etag=md5(content, usedforsecurity=False).hexdigest(),
            correlation_id=correlation or f"corr{binding['suffix']}", container="cirrus-photos",
            content_type="image/png", retention_seconds=3600, delete_at=4_000_000_000,
            now_epoch=1_800_000_000,
        )

    def test_idempotency_conflict_and_complete_reference_outbox_atomically(self):
        from infrastructure.swift.http_adapter import WireObjectRef
        from services.attendance.store import complete_upload, ServiceError, unpublished

        binding = self.seed_session()
        content = b"synthetic-photo-bytes"
        first = self.reservation(binding, content)
        second = self.reservation(binding, content, correlation="new-correlation")
        self.assertEqual(first.object_id, second.object_id)
        self.assertEqual(first.photo_id, second.photo_id)
        self.assertEqual(second.correlation_id, first.correlation_id)
        with self.assertRaises(ServiceError) as conflict:
            self.reservation(binding, b"different synthetic bytes")
        self.assertEqual(conflict.exception.status, 409)

        ref = WireObjectRef(first.container, first.object_id, first.expected_etag)
        photo_id, correlation = complete_upload(
            self.connector, first, ref, now=lambda: "2026-12-10T00:00:00Z",
            make_id=lambda: f"event{binding['suffix']}",
        )
        self.assertEqual((photo_id, correlation), (first.photo_id, first.correlation_id))
        with self.connector() as db:
            photo = db.execute(
                "SELECT container, object_id, etag FROM attendance.photo_objects WHERE photo_id = %s",
                (first.photo_id,),
            ).fetchone()
            stored = db.execute(
                "SELECT state FROM attendance.photo_upload_requests WHERE photo_id = %s",
                (first.photo_id,),
            ).fetchone()
        self.assertEqual(photo, {"container": first.container, "object_id": first.object_id,
                                 "etag": first.expected_etag})
        outbox = next(row for row in unpublished(self.connector)
                      if row["event_id"] == f"event{binding['suffix']}")
        self.assertEqual(outbox["topic"], "photo.stored")
        event = json.loads(outbox["value"])
        self.assertEqual(event["payload"]["object_ref"], {
            "container": first.container, "object_id": first.object_id, "etag": first.expected_etag,
        })
        self.assertEqual(outbox["record_key"].decode(), first.photo_id)
        self.assertEqual(stored["state"], "stored")

    def test_event_encoding_failure_rolls_back_reference_and_state(self):
        from infrastructure.swift.http_adapter import WireObjectRef
        from services.attendance.store import complete_upload

        binding = self.seed_session()
        content = b"synthetic-photo-bytes"
        reservation = self.reservation(binding, content)
        ref = WireObjectRef(reservation.container, reservation.object_id, reservation.expected_etag)
        with self.assertRaises(Exception):
            complete_upload(self.connector, reservation, ref, now=lambda: "not-a-timestamp",
                            make_id=lambda: f"event{binding['suffix']}")
        with self.connector() as db:
            photo_count = db.execute(
                "SELECT count(*) AS n FROM attendance.photo_objects WHERE photo_id = %s",
                (reservation.photo_id,),
            ).fetchone()["n"]
            event_count = db.execute(
                "SELECT count(*) AS n FROM attendance.outbox WHERE event_id = %s",
                (f"event{binding['suffix']}",),
            ).fetchone()["n"]
            state = db.execute(
                "SELECT state FROM attendance.photo_upload_requests WHERE photo_id = %s",
                (reservation.photo_id,),
            ).fetchone()["state"]
        self.assertEqual((photo_count, event_count, state), (0, 0, "reserved"))

    def test_pending_upload_blocks_finalization(self):
        from psycopg.errors import CheckViolation

        binding = self.seed_session()
        self.reservation(binding, b"synthetic-photo-bytes")
        with self.assertRaises(CheckViolation):
            with self.connector() as db:
                suffix = binding["suffix"]
                db.execute(
                    "INSERT INTO attendance.finalizations "
                    "(finalization_id, session_id, result_id, review_id, finalized_by, finalized_at, "
                    "reason, correlation_id) VALUES (%s, %s, %s, %s, %s, now(), %s, %s)",
                    (f"fin{suffix}", binding["session_id"], f"result{suffix}", f"review{suffix}",
                     f"teacher{suffix}", "synthetic pending upload", f"corr{suffix}"),
                )

    def test_expired_reservation_no_longer_blocks_or_reuses_upload(self):
        from services.attendance.store import reserve_upload

        binding = self.seed_session()
        content = b"synthetic-expired-photo"
        digest = sha256(content).hexdigest()
        args = {
            "requester_id": f"teacher{binding['suffix']}",
            "session_id": binding["session_id"],
            "idempotency_key": "expired-upload",
            "request_digest": digest,
            "expected_etag": md5(content, usedforsecurity=False).hexdigest(),
            "correlation_id": f"corr{binding['suffix']}",
            "container": "cirrus-photos", "content_type": "image/png",
            "retention_seconds": 60, "delete_at": 1_700_000_000,
        }
        original = reserve_upload(self.connector, **args, now_epoch=1_699_999_999)
        expired = reserve_upload(self.connector, **args, now_epoch=1_700_000_001)
        self.assertEqual(original.state, "reserved")
        self.assertEqual(expired.state, "expired")


if __name__ == "__main__":
    unittest.main()
