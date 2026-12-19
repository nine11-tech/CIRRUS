"""Offline runner-protocol boundary; live grant resolution remains unwired.

The runner's teacher application-credential token is synthetic. These tests do not
start the Phase C runner or claim that its real credential handoff is integrated.
"""

import http.client
import json
import os
import ssl
import tempfile
import unittest
from dataclasses import replace
from threading import Thread
from unittest.mock import patch

from services.attendance.__main__ import _factory
from services.attendance.http import OPERATION, attendance_server
from services.auth.policy import Scope, allows
from test_attendance_upload import FakeDB, FakeUploadService, IMAGE, multipart
from test_keystone_attendance import CREDENTIAL, NOW, TEST_MAX_AGE, Opener, Response, document, grants


SUBJECT = "synthetic-teacher-bearer"


def granted(_subject, _project, *_context):
    return grants(_subject, _project)


def request_upload(validator):
    upload = FakeUploadService()
    server = attendance_server(("127.0.0.1", 0), connect=FakeDB, token_validator=validator,
                               upload_service=upload, project_id="synthetic-project", max_photo_bytes=1024)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        content_type, body = multipart(('Content-Disposition: form-data; name="file"; '
                                        'filename="synthetic.png"\r\nContent-Type: image/png', IMAGE))
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        try:
            connection.request("POST", "/api/v1/attendance/sessions/synthetic-session/photos", body,
                               {"Authorization": "Bearer " + SUBJECT, "Content-Type": content_type,
                                "X-Correlation-ID": "synthetic-correlation",
                                "Idempotency-Key": "synthetic-idempotency"})
            response = connection.getresponse()
            return response.status, response.read(), upload.calls
        finally:
            connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@unittest.skipUnless(hasattr(os, "O_NOFOLLOW") and hasattr(os, "geteuid"), "POSIX credential policy")
class PhaseCBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.credential_file = os.path.join(self.folder.name, "validator.json")
        with open(self.credential_file, "w", encoding="utf-8") as stream:
            json.dump(CREDENTIAL, stream)
        os.chmod(self.credential_file, 0o600)
        self.settings = {"CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE": self.credential_file,
                         "CIRRUS_KEYSTONE_CA_FILE": "synthetic-ca",
                         "CIRRUS_KEYSTONE_SERVICE_PROJECT_ID": "service-project"}

    def make_factory(self, opener):
        with patch.dict(os.environ, self.settings, clear=True):
            with patch("services.auth.keystone.ssl.create_default_context"), \
                    patch("services.auth.keystone.urllib.request.build_opener", return_value=opener):
                validator = _factory("services.auth.keystone:attendance_validator")
        validator.clock = lambda: NOW
        validator.max_evidence_age = TEST_MAX_AGE  # Test-only injection; production has no resolver.
        return validator

    def test_runner_application_credential_stays_nonhuman_even_with_grant(self):
        opener = Opener(subject=document(methods=["application_credential"]))
        validator = self.make_factory(opener)
        validator.grant_resolver = granted  # synthetic resolver only; never production configuration
        identity = validator.validate(SUBJECT)
        self.assertFalse(identity.human)
        self.assertEqual(identity.module_permissions, {})
        scope = Scope("synthetic-project", "synthetic-module")
        real_rule = OPERATION["x-authorization"]
        self.assertFalse(real_rule.get("human_only", False))
        self.assertFalse(allows(identity, real_rule, scope))
        self.assertFalse(allows(identity, {**real_rule, "human_only": True}, scope))
        status, body, calls = request_upload(validator)
        self.assertEqual(status, 403)
        self.assertEqual(calls, [])
        self.assertNotIn(CREDENTIAL["application_credential_secret"].encode(), body)
        post, get = opener.requests[:2]
        sent = json.loads(post[0].data)["auth"]["identity"]["application_credential"]
        self.assertEqual(sent["id"], CREDENTIAL["application_credential_id"])
        self.assertEqual(sent["secret"], CREDENTIAL["application_credential_secret"])
        self.assertEqual(get[0].method, "GET")
        self.assertTrue(get[0].full_url.endswith("/v3/auth/tokens"))
        self.assertEqual(get[0].get_header("X-auth-token"), "synthetic-service-token")
        self.assertEqual(get[0].get_header("X-subject-token"), SUBJECT)
        self.assertNotEqual(get[0].get_header("X-auth-token"), SUBJECT)

    def test_missing_expired_and_revoked_grants_return_403(self):
        def expired(_subject, _project, *_context):
            return replace(granted(_subject, _project), valid_until=NOW)

        # A revoked association is represented as absent by the trusted resolver.
        for resolver in (None, expired, lambda *_: None):
            with self.subTest(resolver=resolver):
                validator = self.make_factory(Opener())
                validator.grant_resolver = resolver
                status, body, calls = request_upload(validator)
                self.assertEqual(status, 403)
                self.assertEqual(calls, [])
                self.assertNotIn(CREDENTIAL["application_credential_secret"].encode(), body)

    def test_wrong_project_or_role_returns_403(self):
        for claims in (document(project="another-project"), document(role="student")):
            with self.subTest(claims=claims):
                validator = self.make_factory(Opener(subject=claims))
                validator.grant_resolver = granted
                status, _, calls = request_upload(validator)
                self.assertEqual(status, 403)
                self.assertEqual(calls, [])

    def test_invalid_subject_is_401_and_service_failure_is_503(self):
        for opener, expected in ((Opener(status=404), 401),
                                 (Opener(failure=TimeoutError("synthetic-secret")), 503)):
            with self.subTest(expected=expected), patch("services.attendance.http.LOGGER.error") as logged:
                status, body, calls = request_upload(self.make_factory(opener))
                self.assertEqual(status, expected)
                self.assertEqual(calls, [])
                self.assertNotIn(b"synthetic-secret", body)
                self.assertNotIn("synthetic-secret", str(logged.call_args_list))

    def test_wrong_validation_service_project_or_role_returns_503(self):
        class InvalidService(Opener):
            def __init__(self, claims):
                super().__init__()
                self.claims = claims

            def open(self, request, timeout):
                self.requests.append((request, timeout))
                return Response(201, self.claims, {"X-Subject-Token": "synthetic-service-token"})

        for claims in (document(project="wrong-project", role="service", methods=["application_credential"]),
                       document(project="service-project", role="admin", methods=["application_credential"])):
            with self.subTest(claims=claims), patch("services.attendance.http.LOGGER.error"):
                opener = InvalidService(claims)
                status, _, calls = request_upload(self.make_factory(opener))
                self.assertEqual(status, 503)
                self.assertEqual(calls, [])
                self.assertEqual([request.method for request, _ in opener.requests], ["POST"])

    def test_factory_requires_all_settings_and_safe_file(self):
        for missing in self.settings:
            settings = dict(self.settings)
            del settings[missing]
            with self.subTest(missing=missing), patch.dict(os.environ, settings, clear=True):
                with patch("services.auth.keystone.ssl.create_default_context"):
                    with self.assertRaises(ValueError):
                        _factory("services.auth.keystone:attendance_validator")
        os.chmod(self.credential_file, 0o644)
        with self.assertRaises(ValueError):
            self.make_factory(Opener())
        os.chmod(self.credential_file, 0o600)
        with patch("services.auth.keystone.os.open", side_effect=PermissionError("synthetic-secret")):
            with self.assertRaises(ValueError) as error:
                self.make_factory(Opener())
        self.assertNotIn("synthetic-secret", str(error.exception))

    def test_factory_rejects_http_and_invalid_ca(self):
        insecure = dict(CREDENTIAL, auth_url="http://identity.example/v3")
        with open(self.credential_file, "w", encoding="utf-8") as stream:
            json.dump(insecure, stream)
        with self.assertRaises(ValueError):
            self.make_factory(Opener())
        with open(self.credential_file, "w", encoding="utf-8") as stream:
            json.dump(CREDENTIAL, stream)
        settings = dict(self.settings, CIRRUS_KEYSTONE_CA_FILE=os.path.join(self.folder.name, "missing-ca"))
        with patch.dict(os.environ, settings, clear=True), self.assertRaises((OSError, ssl.SSLError)):
            _factory("services.auth.keystone:attendance_validator")
