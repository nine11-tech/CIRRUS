"""Synthetic transport records only; never live cloud authorization evidence."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import md5
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from infrastructure.swift.local_adapter import AccessDenied, InvalidObject, ObjectNotFound, SwiftAdapterError
from scripts.checks.least_privilege import PolicyError
from services.recognition import swift_reader as reader
from services.recognition.worker import RecognitionWorker, process_message
from tests.test_recognition_worker import Broker, Message, photo_event
from scripts.kafka import events


PROJECT = "a" * 32
URL = f"https://swift.example.invalid/v1/AUTH_{PROJECT}"
CONTENT = b"synthetic local image bytes"


class RecognitionSwiftReaderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "credential.json"
        self.credential = {"auth_type": "v3applicationcredential",
                           "auth_url": "https://identity.example.invalid/v3",
                           "application_credential_id": "b" * 32,
                           "application_credential_secret": "fixture-value-only"}
        self.write()
        self.token = {"token": {"project": {"id": PROJECT}, "methods": ["application_credential"],
                                "roles": [{"name": "cirrus-swift-reader"}],
                                "expires_at": "2099-01-01T00:00:00Z"}}
        self.calls = []
        self.status = 200
        self.body = CONTENT

    def write(self):
        self.path.write_text(json.dumps(self.credential))
        self.path.chmod(0o600)

    def transport(self, method, url, headers, body, limit, context):
        self.calls.append((method, url, headers, body, limit, context))
        if method == "POST":
            return 201, {"X-Subject-Token": "fixture-token-only"}, json.dumps(self.token).encode()
        return self.status, {}, self.body

    def start(self, **kwargs):
        with patch.object(reader, "https_request", self.transport):
            return RecognitionWorker.from_service_credential(
                self.path, lambda image: "completed", project_id=PROJECT,
                storage_url=URL, max_photo_bytes=1024, decoder=lambda image: image, **kwargs)

    def ref(self):
        return {"container": "cirrus-photos", "object_id": "synthetic-photo",
                "etag": md5(CONTENT, usedforsecurity=False).hexdigest()}

    def test_worker_startup_authenticates_and_reads_with_no_password_or_anonymous_fallback(self):
        worker = self.start()
        call = self.calls[0]
        self.assertEqual(call[:2], ("POST", "https://identity.example.invalid/v3/auth/tokens"))
        identity = json.loads(call[3])["auth"]["identity"]
        self.assertEqual(identity["methods"], ["application_credential"])
        self.assertEqual(identity["application_credential"]["id"], "b" * 32)
        self.assertEqual(call[5].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(call[5].check_hostname)
        self.assertGreaterEqual(call[5].minimum_version, ssl.TLSVersion.TLSv1_2)
        event = photo_event()
        event["payload"]["object_ref"] = self.ref()
        key, value = events.encode("photo.stored", event)
        decision = worker.handle(key, value, partition=0, offset=0)
        self.assertEqual(decision.kind, "completed")
        get = self.calls[1]
        self.assertEqual(get[:2], ("GET", URL + "/cirrus-photos/synthetic-photo"))
        self.assertEqual(get[2], {"X-Auth-Token": "fixture-token-only"})
        self.assertEqual(get[4], 1024)

    def test_password_http_and_unsafe_file_stop_startup_before_any_network(self):
        for key, value in (("auth_type", "password"), ("auth_url", "http://identity.example.invalid/v3")):
            original = dict(self.credential)
            self.credential[key] = value
            self.write()
            with self.assertRaises(PolicyError):
                self.start()
            self.assertEqual(self.calls, [])
            self.credential = original
        self.write()
        self.path.chmod(0o644)
        with self.assertRaises(PolicyError):
            self.start()
        self.assertEqual(self.calls, [])

    def test_bad_scope_roles_method_expiry_stop_startup(self):
        original = deepcopy(self.token)
        for key, value in (("project", {"id": "c" * 32}), ("roles", [{"name": "admin"}]),
                           ("methods", ["password"]), ("expires_at", "2000-01-01T00:00:00Z"),
                           ("expires_at", "2099-01-01")):
            self.token = deepcopy(original)
            self.token["token"][key] = value
            with self.subTest(field=key), self.assertRaises(PolicyError):
                self.start()

    def test_auth_failures_and_malformed_responses_have_safe_errors(self):
        for response in ((401, {}, b"private-response"), (302, {}, b""),
                         (201, {}, b"not-json"), (201, {}, json.dumps(self.token).encode())):
            with patch.object(reader, "https_request", return_value=response):
                with self.assertRaises(PolicyError) as caught:
                    RecognitionWorker.from_service_credential(self.path, lambda _: "completed",
                        project_id=PROJECT, storage_url=URL, max_photo_bytes=1024)
            self.assertNotIn("fixture-value", str(caught.exception))
            self.assertNotIn("private-response", str(caught.exception))

    def test_unapproved_endpoint_and_size_stop_before_authentication(self):
        for url in (URL.replace("https:", "http:"), URL + "?x=1", URL.replace(PROJECT, "c" * 32),
                    URL + "/cirrus-photos", URL + "\n"):
            with self.subTest(url=url), self.assertRaises(PolicyError):
                reader.SwiftReader(self.path, project_id=PROJECT, storage_url=url,
                                   max_photo_bytes=1024, _request=self.transport)
        for limit in (0, -1, True, None):
            with self.assertRaises(PolicyError):
                reader.SwiftReader(self.path, project_id=PROJECT, storage_url=URL,
                                   max_photo_bytes=limit, _request=self.transport)
        self.assertEqual(self.calls, [])

    def test_read_denials_and_size_fail_without_retry_or_fallback(self):
        storage = self.start().storage
        ref = storage.resolve(self.ref())
        for status, error in ((403, AccessDenied), (404, ObjectNotFound),
                               (302, SwiftAdapterError), (500, SwiftAdapterError)):
            self.status = status
            before = len(self.calls)
            with self.subTest(status=status), self.assertRaises(error):
                storage.fetch(ref, actor="recognition-worker")
            self.assertEqual(len(self.calls), before + 1)
        self.status = 200
        for body in (b"", b"x" * 1025, "not-bytes"):
            self.body = body
            with self.assertRaises(SwiftAdapterError):
                storage.fetch(ref, actor="recognition-worker")

    def test_reference_and_actor_cannot_change_scope_or_paths(self):
        storage = self.start().storage
        before = len(self.calls)
        for change in ({"container": "other"}, {"object_id": "../other"}, {"object_id": "a/b"},
                       {"etag": "bad"}, {"token": "untrusted"}):
            with self.assertRaises((AccessDenied, InvalidObject)):
                storage.resolve({**self.ref(), **change})
        ref = storage.resolve(self.ref())
        with self.assertRaises(AccessDenied):
            storage.fetch(ref, actor="anonymous")
        self.assertEqual(len(self.calls), before)

    def test_redirect_handler_never_forwards_headers(self):
        self.assertIsNone(reader.NoRedirect().redirect_request(None, None, 302, "", {}, URL))

    def test_expired_token_is_not_sent_to_swift(self):
        storage = self.start().storage
        storage._expires = datetime(2000, 1, 1, tzinfo=timezone.utc)
        before = len(self.calls)
        with self.assertRaises(reader.ServiceAuthenticationRequired):
            storage.fetch(storage.resolve(self.ref()), actor="recognition-worker")
        self.assertEqual(len(self.calls), before)

    def test_crossing_token_expiry_is_fatal_without_dlq_publish_or_offset_commit(self):
        current = [datetime(2030, 1, 1, tzinfo=timezone.utc)]

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return current[0]

        self.token["token"]["expires_at"] = (current[0] + timedelta(seconds=2)).isoformat()
        with patch.object(reader, "datetime", Clock):
            worker = self.start()
            def message(name, offset):
                event = photo_event(object_id=name)
                event["payload"]["object_ref"] = {**self.ref(), "object_id": name}
                key, value = events.encode("photo.stored", event)
                return Message(key, value, offset=offset)
            first_broker = Broker()
            self.assertEqual(process_message(worker, first_broker, message("before-expiry", 0)).kind, "completed")
            self.assertEqual(len(first_broker.committed), 1)
            current[0] += timedelta(seconds=2)
            before = len(self.calls)
            for offset in (1, 2):
                broker = Broker()
                with self.assertRaises(reader.ServiceAuthenticationRequired):
                    process_message(worker, broker, message(f"after-expiry-{offset}", offset))
                self.assertEqual(broker.published, [])
                self.assertEqual(broker.committed, [])
            self.assertEqual(len(self.calls), before)
            self.assertEqual(sum(call[0] == "POST" for call in self.calls), 1)
            self.assertEqual(len(worker.jobs), 1)

    def test_server_401_is_fatal_and_latched_without_committing(self):
        worker = self.start()
        event = photo_event()
        event["payload"]["object_ref"] = self.ref()
        key, value = events.encode("photo.stored", event)
        self.status = 401
        broker = Broker()
        before = len(self.calls)
        with self.assertRaises(reader.ServiceAuthenticationRequired):
            process_message(worker, broker, Message(key, value))
        self.assertEqual(len(self.calls), before + 1)
        self.status = 200
        with self.assertRaises(reader.ServiceAuthenticationRequired):
            process_message(worker, broker, Message(key, value))
        self.assertEqual(len(self.calls), before + 1)
        self.assertEqual(broker.published, [])
        self.assertEqual(broker.committed, [])
        self.assertEqual(worker.jobs, {})

    def test_transport_bounds_response_and_does_not_follow_redirects(self):
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"x" * 11
        opener = MagicMock()
        opener.open.return_value = response
        context = ssl.create_default_context()
        with patch.object(reader, "build_opener", return_value=opener) as build:
            with self.assertRaisesRegex(SwiftAdapterError, "size limit"):
                reader.https_request("GET", URL, {}, None, 10, context)
        response.read.assert_called_once_with(11)
        self.assertTrue(any(isinstance(handler, reader.NoRedirect) for handler in build.call_args.args))
        self.assertTrue(any(isinstance(handler, reader.HTTPSHandler) for handler in build.call_args.args))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL CLI required for disposable HTTPS server")
    def test_real_https_worker_startup_and_redirect_refusal(self):
        # Synthetic loopback integration: exercise urllib + TLS, not just a fake transport.
        directory = self.path.parent
        certificate, key = directory / "ca.pem", directory / "server.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", str(key), "-out", str(certificate)],
                       check=True, capture_output=True, timeout=20)
        calls, state, document = [], {"redirect": False}, deepcopy(self.token)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if body["auth"]["identity"]["methods"] != ["application_credential"]:
                    self.send_error(400)
                    return
                self.send_response(201)
                self.send_header("X-Subject-Token", "fixture-token-only")
                self.end_headers()
                self.wfile.write(json.dumps(document).encode())

            def do_GET(self):
                calls.append(("GET", self.path))
                if self.headers.get("X-Auth-Token") != "fixture-token-only":
                    self.send_error(401)
                    return
                self.send_response(302 if state["redirect"] else 200)
                if state["redirect"]:
                    self.send_header("Location", "/must-not-follow")
                self.end_headers()
                self.wfile.write(CONTENT)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"https://localhost:{server.server_port}"
        self.credential["auth_url"] = base + "/v3"
        self.write()
        worker = RecognitionWorker.from_service_credential(self.path, lambda _: "completed",
            project_id=PROJECT, storage_url=base + f"/v1/AUTH_{PROJECT}",
            max_photo_bytes=1024, cafile=str(certificate))
        ref = worker.storage.resolve(self.ref())
        self.assertEqual(worker.storage.fetch(ref, actor="recognition-worker"), CONTENT)
        state["redirect"] = True
        before = len(calls)
        with self.assertRaises(SwiftAdapterError):
            worker.storage.fetch(ref, actor="recognition-worker")
        self.assertEqual(len(calls), before + 1)
        self.assertFalse(any(path == "/must-not-follow" for _, path in calls))
        with self.assertRaises(PolicyError):
            RecognitionWorker.from_service_credential(self.path, lambda _: "completed",
                project_id=PROJECT, storage_url=base + f"/v1/AUTH_{PROJECT}", max_photo_bytes=1024)


if __name__ == "__main__":
    unittest.main()
