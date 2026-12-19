import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
from threading import Thread

from services.attendance.__main__ import _factory
from services.auth.keystone import (IdentityUnavailable, KeystoneValidator, ModuleMapping, TrustedGrants,
                                    _credential, _endpoint)
from services.auth.policy import Scope, allows
from test_attendance_upload import FakeDB, FakeUploadService, IMAGE, multipart
from services.attendance.http import attendance_server


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
TEST_MAX_AGE = timedelta(minutes=5)
FRESH = NOW + TEST_MAX_AGE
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


def grants(subject, project, _methods=None, _roles=None):
    return TrustedGrants(subject, project, frozenset({"password"}), frozenset({"teacher"}),
                         frozenset({"synthetic-group"}),
                         frozenset({("synthetic-group", "synthetic-project", "teacher")}), NOW, FRESH, False)


MODULE_MAP = {"synthetic-module": ModuleMapping("synthetic-project", "teacher")}


class KeystoneAttendanceTests(unittest.TestCase):
    def validator(self, opener=None, resolver=grants):
        return KeystoneValidator(CREDENTIAL, cafile="synthetic-ca", service_project="service-project",
                                 grant_resolver=resolver, module_map=MODULE_MAP,
                                 max_evidence_age=TEST_MAX_AGE,
                                 opener=opener or Opener(), clock=lambda: NOW)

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
        def empty(_s, _p, *_context):
            return replace(grants(_s, _p), assignments=frozenset())
        self.assertFalse(allows(self.validator(resolver=empty).validate("token"), RULE, scope))
        self.assertFalse(allows(self.validator(Opener(subject=document(role="student"))).validate("token"), RULE, scope))
        service = Opener(subject=document(methods=["application_credential"]))
        self.assertFalse(allows(self.validator(service).validate("token"), RULE, scope))
        wrong_project = Opener(subject=document(project="other-project"))
        def resolver(_s, _p, *_context):
            return grants(_s, _p)
        self.assertFalse(allows(self.validator(wrong_project, resolver).validate("token"), RULE, scope))
        self.assertFalse(allows(self.validator(resolver=lambda *_: None).validate("token"), RULE, scope))
        def stale(_s, _p, *_context):
            return replace(grants(_s, _p), valid_until=NOW)
        self.assertFalse(allows(self.validator(resolver=stale).validate("token"), RULE, scope))
        def no_timezone(_s, _p, *_context):
            return replace(grants(_s, _p), valid_until=datetime(2026, 1, 2))
        with self.assertRaises(IdentityUnavailable):
            self.validator(resolver=no_timezone).validate("token")

    def test_evidence_must_match_current_identity_membership_and_assignment(self):
        scope = Scope("synthetic-project", "synthetic-module")
        evidence = grants("synthetic-teacher", "synthetic-project")
        invalid = (
            replace(evidence, subject_id="other-subject"),
            replace(evidence, project_id="other-project"),
            replace(evidence, methods=frozenset({"token"})),
            replace(evidence, verified_roles=frozenset({"member"})),
            replace(evidence, group_ids=frozenset()),
            replace(evidence, assignments=frozenset()),
            replace(evidence, assignments=frozenset({("synthetic-group", "other-project", "teacher")})),
            replace(evidence, assignments=frozenset({("other-group", "synthetic-project", "teacher")})),
            replace(evidence, observed_at=FRESH),
            replace(evidence, valid_until=NOW),
            replace(evidence, revoked=True),
        )
        for item in invalid:
            with self.subTest(item=item):
                identity = self.validator(resolver=lambda *_: item).validate("token")
                self.assertFalse(allows(identity, RULE, scope))

    def test_fresh_resolver_called_again_after_revocation(self):
        evidence = grants("synthetic-teacher", "synthetic-project")
        responses = iter((evidence, replace(evidence, revoked=True)))
        validator = self.validator(resolver=lambda *_: next(responses))
        scope = Scope("synthetic-project", "synthetic-module")
        self.assertTrue(allows(validator.validate("token"), RULE, scope))
        self.assertFalse(allows(validator.validate("token"), RULE, scope))

    def test_resolver_receives_verified_context_without_bearer(self):
        received = []
        def resolver(*context):
            received.append(context)
            return grants(*context)
        self.validator(resolver=resolver).validate("synthetic-teacher-token")
        self.assertEqual(received, [("synthetic-teacher", "synthetic-project",
                                     frozenset({"password"}), frozenset({"teacher"}))])

    def test_mapping_cannot_create_grants_or_invent_teacher_role(self):
        scope = Scope("synthetic-project", "synthetic-module")
        for mapping in ({"synthetic-module": ModuleMapping("synthetic-project", "")},
                        {"synthetic-module": {"project_id": "synthetic-project", "required_role": "teacher"}},
                        {"bad module": ModuleMapping("synthetic-project", "teacher")}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                KeystoneValidator(CREDENTIAL, cafile="synthetic-ca", service_project="service-project",
                                  module_map=mapping, opener=Opener(), clock=lambda: NOW)
        evidence = replace(grants("synthetic-teacher", "synthetic-project"),
                           verified_roles=frozenset({"member"}),
                           assignments=frozenset({("synthetic-group", "synthetic-project", "member")}))
        validator = KeystoneValidator(CREDENTIAL, cafile="synthetic-ca", service_project="service-project",
                                      module_map={"synthetic-module": ModuleMapping("synthetic-project", "member")},
                                      grant_resolver=lambda *_: evidence, max_evidence_age=TEST_MAX_AGE,
                                      opener=Opener(subject=document(role="member")), clock=lambda: NOW)
        self.assertFalse(allows(validator.validate("token"), RULE, scope))

    def test_module_mapping_is_a_read_only_snapshot(self):
        mapping = dict(MODULE_MAP)
        validator = KeystoneValidator(CREDENTIAL, cafile="synthetic-ca", service_project="service-project",
                                      module_map=mapping, grant_resolver=grants,
                                      max_evidence_age=TEST_MAX_AGE,
                                      opener=Opener(), clock=lambda: NOW)
        mapping.clear()
        with self.assertRaises(TypeError):
            validator.module_map["synthetic-module"] = ModuleMapping("other-project", "teacher")
        self.assertTrue(allows(validator.validate("token"), RULE,
                               Scope("synthetic-project", "synthetic-module")))

    def test_password_is_required_and_application_credentials_are_never_human(self):
        scope = Scope("synthetic-project", "synthetic-module")
        for methods in (["token"], ["application_credential"], ["password", "application_credential"]):
            with self.subTest(methods=methods):
                identity = self.validator(Opener(subject=document(methods=methods))).validate("token")
                self.assertFalse(identity.human)
                self.assertFalse(allows(identity, RULE, scope))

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

        def stale_grants(_subject, _project, *_context):
            return replace(grants(_subject, _project), valid_until=NOW)

        def wrong_module(_subject, _project, *_context):
            return replace(grants(_subject, _project), group_ids=frozenset({"other-group"}))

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
                                             module_map=MODULE_MAP, max_evidence_age=TEST_MAX_AGE,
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
