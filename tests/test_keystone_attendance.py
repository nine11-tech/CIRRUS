import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
from threading import Thread

from services.attendance.__main__ import _factory
from services.auth.keystone import IdentityUnavailable, KeystoneValidator, TrustedGrants, _credential, _endpoint
from services.auth.policy import Scope, allows
from test_attendance_upload import FakeDB, FakeUploadService, IMAGE, multipart
from services.attendance.http import attendance_server


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
FRESH = datetime(2026, 1, 2, tzinfo=timezone.utc)
CREDENTIAL = {"auth_type": "v3applicationcredential", "auth_url": "https://identity.example/v3",
              "application_credential_id": "synthetic-id", "application_credential_secret": "synthetic-secret"}
RULE = {"allowed_roles": ["teacher"], "required_permission": "attendance.upload",
        "module_scope_required": True}


def document(*, project="synthetic-project", role="teacher", expiry="2027-01-01T00:00:00Z", methods=None):
    return {"token": {"user": {"id": "synthetic-teacher"}, "project": {"id": project},
                      "roles": [{"name": role}], "methods": methods or ["password"], "expires_at": expiry}}


class Response:
    def __init__(self, status, body, headers=None):
        self.status, self.headers = status, headers or {}
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self, size):
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class Opener:
    def __init__(self, subject=None, status=200, failure=None):
        self.subject, self.status, self.failure = subject or document(), status, failure
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.failure:
            raise self.failure
        if request.method == "POST":
            return Response(201, document(project="service-project", role="service",
                                          methods=["application_credential"]),
                            {"X-Subject-Token": "synthetic-service-token"})
        return Response(self.status, self.subject)


def grants(subject, project):
    assert (subject, project) == ("synthetic-teacher", "synthetic-project")
    return TrustedGrants(True, {"synthetic-module": frozenset({"attendance.upload"})}, FRESH)


class KeystoneAttendanceTests(unittest.TestCase):
    def validator(self, opener=None, resolver=grants):
        return KeystoneValidator(CREDENTIAL, cafile="synthetic-ca", service_project="service-project",
                                 grant_resolver=resolver, opener=opener or Opener(), clock=lambda: NOW)

    def test_valid_scoped_identity_and_wire_headers(self):
        opener = Opener()
        identity = self.validator(opener).validate("synthetic-teacher-token")
        self.assertTrue(allows(identity, RULE, Scope("synthetic-project", "synthetic-module")))
        self.assertFalse(allows(identity, RULE, Scope("other-project", "synthetic-module")))
        self.assertFalse(allows(identity, RULE, Scope("synthetic-project", "other-module")))
        self.assertEqual([r.method for r, _ in opener.requests], ["POST", "GET"])
        self.assertEqual(opener.requests[1][0].get_header("X-auth-token"), "synthetic-service-token")
        self.assertEqual(opener.requests[1][0].get_header("X-subject-token"), "synthetic-teacher-token")
        self.assertEqual([t for _, t in opener.requests], [10, 10])

    def test_missing_invalid_revoked_and_expired(self):
        validator = self.validator()
        for value in (None, "", "bad\nheader"):
            self.assertIsNone(validator.validate(value))
        self.assertIsNone(self.validator(Opener(status=404)).validate("revoked"))
        self.assertIsNone(self.validator(Opener(subject=document(expiry="2025-01-01T00:00:00Z"))).validate("expired"))

    def test_invalid_subject_scope_and_user_rejected(self):
        for field in ("project", "user"):
            for value in (None, [], "invalid", {}, {"id": ""}, {"id": 123}):
                subject = document()
                if value is None:
                    del subject["token"][field]
                else:
                    subject["token"][field] = value
                with self.subTest(field=field, value=value):
                    self.assertIsNone(self.validator(Opener(subject=subject)).validate("token"))
            subject = document()
            subject["token"][field] = None
            self.assertIsNone(self.validator(Opener(subject=subject)).validate("token"))

    def test_missing_grants_wrong_role_and_service_classification_deny(self):
        scope = Scope("synthetic-project", "synthetic-module")
        self.assertFalse(allows(self.validator(resolver=None).validate("token"), RULE, scope))
        def empty(_s, _p):
            return TrustedGrants(True, {"synthetic-module": frozenset()}, FRESH)
        self.assertFalse(allows(self.validator(resolver=empty).validate("token"), RULE, scope))
        self.assertFalse(allows(self.validator(Opener(subject=document(role="student"))).validate("token"), RULE, scope))
        service = Opener(subject=document(methods=["application_credential"]))
        self.assertFalse(allows(self.validator(service).validate("token"), RULE, scope))
        wrong_project = Opener(subject=document(project="other-project"))
        def resolver(_s, _p):
            return TrustedGrants(True, {"synthetic-module": frozenset({"attendance.upload"})}, FRESH)
        self.assertFalse(allows(self.validator(wrong_project, resolver).validate("token"), RULE, scope))
        self.assertFalse(allows(self.validator(resolver=lambda *_: None).validate("token"), RULE, scope))
        def stale(_s, _p):
            return TrustedGrants(True, {"synthetic-module": frozenset({"attendance.upload"})}, NOW)
        self.assertFalse(allows(self.validator(resolver=stale).validate("token"), RULE, scope))
        def no_timezone(_s, _p):
            return TrustedGrants(True, {}, datetime(2026, 1, 2))
        with self.assertRaises(IdentityUnavailable):
            self.validator(resolver=no_timezone).validate("token")

    def test_attendance_http_statuses(self):
        unscoped = document()
        del unscoped["token"]["project"]
        domain_scoped = document()
        del domain_scoped["token"]["project"]
        domain_scoped["token"]["domain"] = {"id": "synthetic-domain"}

        class FailedServiceAuthentication(Opener):
            def open(self, request, timeout):
                self.requests.append((request, timeout))
                return Response(401, {"error": "synthetic-secret"})

        def stale_grants(_subject, _project):
            return TrustedGrants(True, {"synthetic-module": frozenset({"attendance.upload"})}, NOW)

        def wrong_module(_subject, _project):
            return TrustedGrants(True, {"other-module": frozenset({"attendance.upload"})}, FRESH)

        scenarios = ((Opener(), grants, 201), (Opener(status=404), grants, 401),
                     (Opener(subject=unscoped), grants, 401),
                     (Opener(subject=domain_scoped), grants, 401),
                     (Opener(), None, 403), (Opener(), stale_grants, 403), (Opener(), wrong_module, 403),
                     (Opener(subject=document(methods=["application_credential"])), grants, 403),
                     (Opener(failure=TimeoutError("synthetic-secret")), grants, 503),
                     (FailedServiceAuthentication(), grants, 503))
        for opener, resolver, expected in scenarios:
            with self.subTest(expected=expected):
                upload = FakeUploadService()
                server = attendance_server(("127.0.0.1", 0), connect=FakeDB,
                                           token_validator=self.validator(opener, resolver),
                                           upload_service=upload, project_id="synthetic-project",
                                           max_photo_bytes=1024)
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                log_patch = patch("services.attendance.http.LOGGER.error")
                logged = log_patch.start()
                try:
                    content_type, body = multipart(('Content-Disposition: form-data; name="file"; '
                                                    'filename="synthetic.png"\r\nContent-Type: image/png', IMAGE))
                    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                    connection.request("POST", "/api/v1/attendance/sessions/synthetic-session/photos", body,
                                       {"Authorization": "Bearer token", "Content-Type": content_type,
                                        "X-Correlation-ID": "synthetic-correlation",
                                        "Idempotency-Key": "synthetic-idempotency"})
                    response = connection.getresponse()
                    payload = response.read()
                    self.assertEqual(response.status, expected)
                    self.assertNotIn(b"synthetic-secret", payload)
                    self.assertNotIn("synthetic-secret", str(logged.call_args_list))
                    self.assertNotIn(b"synthetic-service-token", payload)
                    self.assertNotIn("synthetic-service-token", str(logged.call_args_list))
                    self.assertEqual(len(upload.calls), int(expected == 201))
                    connection.close()
                finally:
                    log_patch.stop()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)

    def test_malformed_and_unavailable_fail_closed_without_leaking(self):
        for opener in (Opener(subject=b'{"token":1,"token":2}'), Opener(subject=b"x" * (1024 * 1024 + 1)),
                       Opener(status=302),
                       Opener(status=401), Opener(failure=TimeoutError("synthetic-secret")),
                       Opener(failure=ssl.SSLError("synthetic-secret")),
                       Opener(failure=OSError("synthetic-secret"))):
            with self.subTest(opener=opener), self.assertRaises(IdentityUnavailable) as error:
                self.validator(opener).validate("token")
            self.assertNotIn("synthetic-secret", str(error.exception))
        with self.assertRaises(IdentityUnavailable):
            self.validator(resolver=lambda *_: "untrusted").validate("token")

        def unavailable(*_args):
            raise OSError("synthetic-secret")
        with self.assertRaises(IdentityUnavailable) as error:
            self.validator(resolver=unavailable).validate("token")
        self.assertNotIn("synthetic-secret", str(error.exception))

    def test_rejects_wrong_service_scope_before_subject_validation(self):
        class WrongService(Opener):
            def open(self, request, timeout):
                self.requests.append((request, timeout))
                return Response(201, document(project="wrong-project", role="service",
                                              methods=["application_credential"]),
                                {"X-Subject-Token": "synthetic-service-token"})

        opener = WrongService()
        with self.assertRaises(IdentityUnavailable):
            self.validator(opener).validate("token")
        self.assertEqual([request.method for request, _ in opener.requests], ["POST"])

    def test_unsafe_endpoints(self):
        userinfo_url = "https://" + "example-user" + ":" + "example-password" + "@identity.example/v3"
        for value in ("http://identity.example/v3", "https://identity.example/v3?x=1",
                      userinfo_url, "https://identity.example/v3/other"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _endpoint(value)

    @unittest.skipUnless(shutil.which("openssl") and shutil.which("sh"), "needs OpenSSL and sh")
    def test_real_tls_certificate_hostname_and_redirect_guards(self):
        class Handler(BaseHTTPRequestHandler):
            redirect = False
            calls = []

            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.calls.append("POST")
                self.send_response(201)
                self.send_header("X-Subject-Token", "synthetic-service-token")
                self.end_headers()
                self.wfile.write(json.dumps(document(project="service-project", role="service",
                                                     methods=["application_credential"])).encode())

            def do_GET(self):
                self.calls.append("GET")
                if self.redirect:
                    self.send_response(302)
                    self.send_header("Location", "http://localhost:1/steal")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(document()).encode())

        with tempfile.TemporaryDirectory() as directory:
            generator = Path(__file__).resolve().parents[1] / "scripts/tls/make-test-ca.sh"
            subprocess.run(["sh", str(generator), directory, "svc=localhost"],
                           check=True, capture_output=True)
            server = HTTPServer(("127.0.0.1", 0), Handler)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(os.path.join(directory, "svc.pem"), os.path.join(directory, "svc.key"))
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                port = server.server_address[1]
                config = dict(CREDENTIAL, auth_url=f"https://localhost:{port}/v3")
                def client(ca, url=None):
                    return KeystoneValidator(dict(config, auth_url=url or config["auth_url"]), cafile=ca,
                                             service_project="service-project", grant_resolver=grants,
                                             clock=lambda: NOW)
                ca = os.path.join(directory, "ca.pem")
                self.assertTrue(allows(client(ca).validate("teacher-token"), RULE,
                                       Scope("synthetic-project", "synthetic-module")))
                with self.assertRaises(IdentityUnavailable):
                    client(os.path.join(directory, "rogue-ca.pem")).validate("teacher-token")
                with self.assertRaises(IdentityUnavailable):
                    client(ca, f"https://127.0.0.1:{port}/v3").validate("teacher-token")
                Handler.redirect = True
                before = len(Handler.calls)
                with self.assertRaises(IdentityUnavailable):
                    client(ca).validate("teacher-token")
                self.assertEqual(Handler.calls[before:], ["POST", "GET"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW") and hasattr(os, "geteuid"), "POSIX credential policy")
    def test_credential_file_and_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "credentials.json")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump(CREDENTIAL, stream)
            os.chmod(path, 0o600)
            self.assertEqual(_credential(path), CREDENTIAL)
            with patch.dict(os.environ, {"CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE": path,
                                        "CIRRUS_KEYSTONE_CA_FILE": "synthetic-ca",
                                        "CIRRUS_KEYSTONE_SERVICE_PROJECT_ID": "service-project"}):
                with patch("services.auth.keystone.ssl.create_default_context"):
                    self.assertIsInstance(_factory("services.auth.keystone:attendance_validator"), KeystoneValidator)
            os.chmod(path, 0o644)
            with self.assertRaises(ValueError):
                _credential(path)
            os.chmod(path, 0o600)
            link = os.path.join(directory, "link")
            os.symlink(path, link)
            with self.assertRaises(ValueError):
                _credential(link)
            os.link(path, os.path.join(directory, "hardlink"))
            with self.assertRaises(ValueError):
                _credential(path)
            with self.assertRaises(ValueError):
                _credential(path + ".missing")
