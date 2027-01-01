import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from infrastructure.swift.errors import ServiceAuthenticationRequired
from infrastructure.swift.http_adapter import (
    KeystoneApplicationCredentialProvider,
    SwiftObjectAdapter,
    SwiftObjectConflict,
    SwiftObjectTooLarge,
    SwiftTransportError,
    TempAuthProvider,
    WireObjectRef,
    provider_from_file,
    _credential,
)


PROJECT = "a" * 32
STORAGE = f"https://swift.example.test/v1/AUTH_{PROJECT}"
AUTH = "https://identity.example.test/identity/v3"
CONTENT = b"synthetic-bytes"


class Response:
    def __init__(self, status, headers=None, body=b""):
        self.status, self.headers, self.body = status, headers or {}, body
        self.limits = []

    def read(self, limit=-1):
        self.limits.append(limit)
        return self.body if limit < 0 else self.body[:limit]

    def close(self):
        pass


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FixedProvider:
    def __init__(self, response):
        self.responses = list(response) if isinstance(response, list) else [response]
        self.calls = []

    def request(self, method, container, object_id, **kwargs):
        self.calls.append((method, container, object_id, kwargs))
        return self.responses.pop(0)


class SwiftAdapterTests(unittest.TestCase):
    def test_reference_has_exact_wire_fields_and_immutable_values(self):
        ref = WireObjectRef("cirrus-photos", "synthetic-object", "f" * 32)
        self.assertEqual(ref.as_dict(), {
            "container": "cirrus-photos",
            "object_id": "synthetic-object",
            "etag": "f" * 32,
        })
        for value in (
            {"container": "cirrus-photos", "object_id": "synthetic-object",
             "etag": "f" * 32, "url": STORAGE},
            {"container": "cirrus-photos", "object_id": "../secret", "etag": "f" * 32},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                WireObjectRef.from_dict(value)

    def test_fetch_is_scoped_bounded_and_checks_etag(self):
        etag = __import__("hashlib").md5(CONTENT, usedforsecurity=False).hexdigest()
        provider = FixedProvider((200, {"ETag": f'"{etag}"'}, CONTENT))
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="recognition-worker", max_photo_bytes=32)
        ref = adapter.resolve({"container": "cirrus-photos", "object_id": "synthetic-object",
                               "etag": etag})
        self.assertEqual(adapter.fetch(ref, actor="recognition-worker"), CONTENT)
        self.assertEqual(provider.calls[0][3]["max_bytes"], 32)
        self.assertEqual(provider.calls[0][3]["headers"], {"If-Match": etag})
        with self.assertRaises(PermissionError):
            adapter.fetch(ref, actor="attendance-uploader")
        with self.assertRaises(ValueError):
            adapter.resolve({"container": "untrusted-container", "object_id": "x", "etag": etag})

    def test_reader_instance_cannot_write_or_reconcile_uploads(self):
        provider = FixedProvider([])
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="recognition-worker", max_photo_bytes=128)
        with self.assertRaises(PermissionError):
            adapter.upload(container="cirrus-photos", object_id="synthetic-object",
                           content=CONTENT, content_type="image/png", retention_seconds=10)
        with self.assertRaises(PermissionError):
            adapter.inspect(container="cirrus-photos", object_id="synthetic-object")
        self.assertEqual(provider.calls, [])

    def test_fetch_stops_at_limit_plus_one_and_rejects_oversize_object(self):
        provider = FixedProvider((200, {}, b"x" * 11))
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="recognition-worker", max_photo_bytes=10)
        ref = WireObjectRef("cirrus-photos", "synthetic-object", "f" * 32)
        with self.assertRaises(SwiftObjectTooLarge):
            adapter.fetch(ref, actor="recognition-worker")
        self.assertEqual(provider.calls[0][3]["max_bytes"], 10)

    def test_writer_uses_reserved_id_and_create_only_put(self):
        import hashlib
        etag = hashlib.md5(CONTENT, usedforsecurity=False).hexdigest()
        provider = FixedProvider([
            (201, {"ETag": etag}, b""),
            (200, {"ETag": etag, "X-Delete-At": "4600"}, b""),
        ])
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="attendance-uploader", max_photo_bytes=128,
                                     clock=lambda: 1000)
        receipt = adapter.upload(container="cirrus-photos", object_id="synthetic-object",
                                 content=CONTENT, content_type="image/png",
                                 retention_seconds=3600, delete_at=4600)
        self.assertEqual(receipt.ref.etag, etag)
        self.assertEqual(receipt.delete_at, 4600)
        self.assertEqual(provider.calls[0][3]["headers"]["X-Delete-At"], "4600")
        self.assertEqual(provider.calls[0][3]["headers"]["If-None-Match"], "*")
        self.assertEqual(provider.calls[1][0], "HEAD")
        with self.assertRaises(SwiftObjectTooLarge):
            adapter.upload(container="cirrus-photos", object_id="synthetic-object",
                           content=b"x" * 129, content_type="image/png", retention_seconds=10)

    def test_writer_refuses_existing_object_without_overwriting(self):
        adapter = SwiftObjectAdapter(FixedProvider((412, {}, b"")),
                                     container="cirrus-photos", actor="attendance-uploader",
                                     max_photo_bytes=128, clock=lambda: 1000)
        with self.assertRaises(SwiftObjectConflict):
            adapter.upload(container="cirrus-photos", object_id="synthetic-object",
                           content=CONTENT, content_type="image/png", retention_seconds=10,
                           delete_at=4600)

    def test_writer_inspects_only_object_metadata_for_ambiguous_put(self):
        etag = __import__("hashlib").md5(CONTENT, usedforsecurity=False).hexdigest()
        provider = FixedProvider((200, {"ETag": f'"{etag}"', "X-Delete-At": "4600"}, b""))
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="attendance-uploader", max_photo_bytes=128)
        receipt = adapter.inspect(container="cirrus-photos", object_id="synthetic-object")
        self.assertEqual(receipt.ref.etag, etag)
        self.assertEqual(receipt.delete_at, 4600)
        self.assertEqual(provider.calls[0][:3], ("HEAD", "cirrus-photos", "synthetic-object"))
        self.assertNotIn("data", provider.calls[0][3])

    def test_writer_inspection_distinguishes_missing_and_rejects_bad_metadata(self):
        missing = SwiftObjectAdapter(FixedProvider((404, {}, b"")), container="cirrus-photos",
                                     actor="attendance-uploader", max_photo_bytes=128)
        self.assertIsNone(missing.inspect(container="cirrus-photos", object_id="synthetic-object"))
        invalid = SwiftObjectAdapter(FixedProvider((200, {"ETag": "bad", "X-Delete-At": "4600"}, b"")),
                                     container="cirrus-photos", actor="attendance-uploader",
                                     max_photo_bytes=128)
        with self.assertRaises(SwiftTransportError):
            invalid.inspect(container="cirrus-photos", object_id="synthetic-object")

    def test_writer_requires_swift_to_confirm_retention_metadata(self):
        import hashlib
        etag = hashlib.md5(CONTENT, usedforsecurity=False).hexdigest()
        provider = FixedProvider([
            (201, {"ETag": etag}, b""),
            (200, {"ETag": etag, "X-Delete-At": "4601"}, b""),
        ])
        adapter = SwiftObjectAdapter(provider, container="cirrus-photos",
                                     actor="attendance-uploader", max_photo_bytes=128,
                                     clock=lambda: 1000)
        with self.assertRaises(SwiftTransportError):
            adapter.upload(container="cirrus-photos", object_id="synthetic-object",
                           content=CONTENT, content_type="image/png", retention_seconds=3600,
                           delete_at=4600)

    def test_credential_files_require_single_link_owner_mode_0400_or_0600_and_exact_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "credential.json"
            path.write_text(json.dumps({
                "auth_type": "v1tempauth", "auth_url": "https://swift.example.test",
                "user": "synthetic-account:uploader", "key": "synthetic-secret",
            }))
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "SAIO rehearsal"):
                provider_from_file(path, storage_url=STORAGE, project_id=PROJECT,
                                   actor="attendance-uploader")
            provider = provider_from_file(path, storage_url=STORAGE, project_id=PROJECT,
                                          actor="attendance-uploader", opener=Opener(), allow_tempauth=True)
            self.assertIsInstance(provider, TempAuthProvider)
            path.chmod(0o400)
            provider_from_file(path, storage_url=STORAGE, project_id=PROJECT,
                                actor="attendance-uploader", opener=Opener(), allow_tempauth=True)
            path.chmod(0o640)
            with self.assertRaises(ValueError):
                provider_from_file(path, storage_url=STORAGE, project_id=PROJECT,
                                   actor="attendance-uploader", opener=Opener(), allow_tempauth=True)

    def test_runtime_credential_loader_refuses_unsafe_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "credential.json"
            path.write_text('{"auth_type":"fixture"}')
            path.chmod(0o600)
            info = path.stat()
            fields = {key: getattr(info, key) for key in ("st_mode", "st_uid", "st_nlink", "st_size")}
            for changes in ({"st_uid": info.st_uid + 1}, {"st_size": 16385}):
                with self.subTest(changes=changes), patch("infrastructure.swift.http_adapter.os.fstat",
                                                         return_value=SimpleNamespace(**(fields | changes))):
                    with self.assertRaises(ValueError):
                        _credential(path)
            link = Path(folder) / "link"
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                _credential(link)
            link.unlink()
            os.link(path, link)
            with self.assertRaises(ValueError):
                _credential(path)
            with self.assertRaises(ValueError):
                _credential(Path(folder))

    def test_temp_auth_uses_only_its_identity_and_refuses_auth_failure(self):
        opener = Opener(Response(401))
        provider = TempAuthProvider(
            {"auth_type": "v1tempauth", "auth_url": "https://swift.example.test",
             "user": "synthetic-account:uploader", "key": "synthetic-key"},
            storage_url=STORAGE, project_id=PROJECT, opener=opener,
        )
        with self.assertRaises(ServiceAuthenticationRequired):
            provider.authenticate()
        request = opener.requests[0][0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("X-auth-key"), "synthetic-key")

    def test_temp_auth_pins_the_returned_account_url(self):
        opener = Opener(Response(200, {
            "X-Auth-Token": "synthetic-token",
            "X-Storage-Url": f"https://swift.example.test/v1/AUTH_{'b' * 32}",
        }))
        provider = TempAuthProvider(
            {"auth_type": "v1tempauth", "auth_url": "https://swift.example.test",
             "user": "synthetic-account:reader", "key": "synthetic-key"},
            storage_url=STORAGE, project_id=PROJECT, opener=opener,
        )
        with self.assertRaises(SwiftTransportError):
            provider.authenticate()

    def test_keystone_provider_accepts_only_the_root_or_swift_account_path(self):
        credential = {"auth_type": "v3applicationcredential", "auth_url": AUTH,
                      "application_credential_id": "synthetic-id",
                      "application_credential_secret": "EXAMPLE-SECRET"}
        mounted = STORAGE.replace("/v1/", "/swift/v1/")
        provider = KeystoneApplicationCredentialProvider(
            credential, storage_url=mounted, project_id=PROJECT, cafile=None,
            expected_role="cirrus-swift-reader")
        self.assertEqual(provider.storage_url, mounted)
        for path in ("/object/v1/", "/swift/swift/v1/", "/v1/swift/", "/Swift/v1/"):
            with self.subTest(path), self.assertRaises(ValueError):
                KeystoneApplicationCredentialProvider(
                    credential, storage_url=STORAGE.replace("/v1/", path), project_id=PROJECT,
                    cafile=None, expected_role="cirrus-swift-reader")
        with self.assertRaises(ValueError):
            KeystoneApplicationCredentialProvider(
                credential, storage_url=mounted.replace(PROJECT, "b" * 32), project_id=PROJECT,
                cafile=None, expected_role="cirrus-swift-reader")

    def test_keystone_provider_requires_https_v3_before_authentication(self):
        opener = Opener()
        for auth_url in ("https://identity.example.test/v3", AUTH, AUTH + "/"):
            credential = {"auth_type": "v3applicationcredential", "auth_url": auth_url,
                          "application_credential_id": "synthetic-id",
                          "application_credential_secret": "EXAMPLE-SECRET"}
            with self.subTest(auth_url=auth_url):
                provider = KeystoneApplicationCredentialProvider(
                    credential, storage_url=STORAGE, project_id=PROJECT,
                    expected_role="cirrus-swift-reader", opener=opener)
                self.assertEqual(provider.auth_url, auth_url.rstrip("/"))
        for auth_url in ("https://identity.example.test/identity", "https://identity.example.test/",
                         "https://identity.example.test/v2.0", AUTH + "extra", AUTH + "/auth/tokens",
                         AUTH.replace("https:", "http:")):
            credential["auth_url"] = auth_url
            with self.subTest(auth_url=auth_url), self.assertRaises(ValueError):
                KeystoneApplicationCredentialProvider(
                    credential, storage_url=STORAGE, project_id=PROJECT,
                    expected_role="cirrus-swift-reader", opener=opener)
        self.assertEqual(opener.requests, [])

    def test_keystone_provider_pins_https_independently_of_catalog(self):
        response_document = {
            "token": {
                "project": {"id": PROJECT},
                "methods": ["application_credential"],
                "roles": [{"name": "cirrus-swift-reader"}],
                "catalog": [{"type": "object-store",
                             "endpoints": [{"url": STORAGE.replace("https:", "http:"), "interface": "public"}]}],
            },
        }
        opener = Opener(Response(201, {"X-Subject-Token": "synthetic-token"},
                                 json.dumps(response_document).encode()))
        provider = KeystoneApplicationCredentialProvider(
            {"auth_type": "v3applicationcredential", "auth_url": AUTH,
             "application_credential_id": "synthetic-id",
             "application_credential_secret": "EXAMPLE-SECRET"},
            storage_url=STORAGE, project_id=PROJECT, cafile=None,
            expected_role="cirrus-swift-reader", opener=opener,
        )
        provider.authenticate()
        payload = json.loads(opener.requests[0][0].data)
        self.assertEqual(set(payload["auth"]), {"identity"})
        self.assertEqual(provider.storage_url, STORAGE)
        for claim, replacement in (("project", {"id": "b" * 32}), ("roles", []),
                                   ("roles", [{"name": "cirrus-swift-reader"}, {"name": "admin"}]),
                                   ("methods", ["password"])):
            invalid = {"token": {**response_document["token"], claim: replacement}}
            provider.opener = Opener(Response(201, {"X-Subject-Token": "synthetic-token"},
                                              json.dumps(invalid).encode()))
            provider.token = "previous-synthetic-token"
            with self.assertRaises(ServiceAuthenticationRequired):
                provider.authenticate()
            self.assertIsNone(provider.token)

        missing_methods = {**response_document["token"]}
        missing_methods.pop("methods")
        for body in (json.dumps({"token": missing_methods}).encode(), b"not-json", b"[" * 10000):
            with self.subTest(size=len(body)):
                provider.opener = Opener(Response(201, {"X-Subject-Token": "synthetic-token"}, body))
                provider.token = "previous-synthetic-token"
                with self.assertRaises(ServiceAuthenticationRequired):
                    provider.authenticate()
                self.assertIsNone(provider.token)

    def test_endpoint_rejects_http_and_redirects_are_not_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "credential.json"
            path.write_text(json.dumps({
                "auth_type": "v1tempauth", "auth_url": "https://swift.example.test",
                "user": "synthetic-account:uploader", "key": "synthetic-secret",
            }))
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                SwiftObjectAdapter.from_credential_file(
                    path, container="photos", actor="recognition-worker",
                    max_photo_bytes=100, storage_url="http://swift.example.test/v1/AUTH_x",
                    project_id="a" * 32, allow_tempauth=True,
                )


if __name__ == "__main__":
    unittest.main()
