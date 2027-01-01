"""HTTPS Swift adapters for scoped upload and recognition identities.

Credentials are loaded from an owner-only file. Endpoints never come from Kafka
references, redirects are refused, TLS certificate/hostname checks stay enabled,
and object reads are bounded before bytes are returned to the worker.
"""

from dataclasses import dataclass
import hashlib
import json
import os
import re
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

from infrastructure.swift.errors import ServiceAuthenticationRequired


_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MD5 = re.compile(r"^[a-f0-9]{32}$")
_MAX_AUTH_RESPONSE = 1024 * 1024
_MAX_RESPONSE = 64 * 1024


class SwiftTransportError(OSError):
    """Sanitized transport or non-authentication Swift failure."""


class SwiftObjectMissing(SwiftTransportError):
    pass


class SwiftObjectConflict(SwiftTransportError):
    pass


class SwiftObjectTooLarge(SwiftTransportError):
    pass


@dataclass(frozen=True)
class WireObjectRef:
    container: str
    object_id: str
    etag: str

    def __post_init__(self):
        if (not isinstance(self.container, str) or not _NAME.fullmatch(self.container)
                or not isinstance(self.object_id, str) or not _ID.fullmatch(self.object_id)
                or not isinstance(self.etag, str) or not _MD5.fullmatch(self.etag)):
            raise ValueError("invalid Swift object reference")

    @classmethod
    def from_dict(cls, value):
        if type(value) is not dict or set(value) != {"container", "object_id", "etag"}:
            raise ValueError("invalid Swift object reference")
        return cls(value["container"], value["object_id"], value["etag"])

    def as_dict(self):
        return {"container": self.container, "object_id": self.object_id, "etag": self.etag}


@dataclass(frozen=True)
class UploadReceipt:
    ref: WireObjectRef
    delete_at: int


# Path prefixes a Keystone-backed Swift endpoint may sit under: the root, or DevStack's
# Apache "/swift" mount (https://<host>/swift/v1/AUTH_<project>). Nothing else.
SWIFT_PATH_PREFIXES = ("", "/swift")


def _keystone_account_path(path, project_id):
    return path.rstrip("/") in {prefix + "/v1/AUTH_" + project_id for prefix in SWIFT_PATH_PREFIXES}


def _endpoint(value):
    parts = urllib.parse.urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment):
        raise ValueError("Swift and Keystone endpoints must be verified HTTPS URLs")
    return parts


def _credential(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except (OSError, TypeError, ValueError):
        raise ValueError("Swift credential file is invalid") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1
                or info.st_size > 16 * 1024):
            raise ValueError("Swift credential file must be owner-only, single-link and mode 0400 or 0600")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(16 * 1024 + 1)
        if len(raw) > 16 * 1024:
            raise ValueError("Swift credential file is invalid")
        value = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ValueError("Swift credential file is invalid") from None
    finally:
        os.close(fd)
    if type(value) is not dict:
        raise ValueError("Swift credential file is invalid")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _Provider:
    def __init__(self, *, auth_url, storage_url, cafile=None, timeout=10, opener=None):
        _endpoint(auth_url)
        _endpoint(storage_url)
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or timeout <= 0):
            raise ValueError("Swift request timeout must be positive")
        self.auth_url = auth_url.rstrip("/")
        self.storage_url = storage_url.rstrip("/")
        self.timeout = timeout
        context = ssl.create_default_context(cafile=cafile or None)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.opener = opener or urllib.request.build_opener(
            _NoRedirect, urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
        )
        self.token = None

    def _open(self, request):
        try:
            return self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            if 300 <= error.code < 400:
                error.close()
                raise SwiftTransportError("Swift redirect refused") from None
            return error

    def _auth_request(self, request):
        response = self._open(request)
        status = response.status
        headers = response.headers
        body = response.read(_MAX_AUTH_RESPONSE + 1)
        response.close()
        if len(body) > _MAX_AUTH_RESPONSE:
            raise SwiftTransportError("Swift authentication response too large")
        return status, headers, body

    def authenticate(self):
        raise NotImplementedError

    def request(self, method, container, object_id, *, data=None, headers=None, max_bytes=0):
        for value in (container, object_id):
            if not isinstance(value, str) or not _NAME.fullmatch(value):
                raise ValueError("invalid Swift object path")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("invalid Swift response bound")
        path = (self.storage_url + "/" + urllib.parse.quote(container, safe="") + "/"
                + urllib.parse.quote(object_id, safe=""))
        for attempt in (0, 1):
            if self.token is None:
                self.authenticate()
            request_headers = dict(headers or {})
            request_headers["X-Auth-Token"] = self.token
            request = urllib.request.Request(path, data=data, method=method, headers=request_headers)
            response = self._open(request)
            status, response_headers = response.status, response.headers
            body = response.read(max_bytes + 1 if max_bytes else _MAX_RESPONSE)
            response.close()
            if status == 401 and attempt == 0:
                self.token = None
                continue
            if status == 401:
                raise ServiceAuthenticationRequired("Swift credentials rejected or expired")
            return status, response_headers, body
        raise ServiceAuthenticationRequired("Swift credentials rejected or expired")


class TempAuthProvider(_Provider):
    """SAIO rehearsal only; the credential file is never accepted as Keystone."""

    def __init__(self, credential, *, storage_url, project_id, cafile=None, **kwargs):
        if set(credential) != {"auth_type", "auth_url", "user", "key"}:
            raise ValueError("invalid tempauth credential fields")
        if credential["auth_type"] != "v1tempauth":
            raise ValueError("credential is not a tempauth identity")
        if any(not isinstance(credential[key], str) or not credential[key]
               for key in ("user", "key")):
            raise ValueError("invalid tempauth identity")
        if not isinstance(project_id, str) or not re.fullmatch(r"[a-f0-9]{32}", project_id):
            raise ValueError("invalid rehearsal account scope")
        expected_path = "/v1/AUTH_" + project_id
        if _endpoint(storage_url).path.rstrip("/") != expected_path:
            raise ValueError("Swift URL does not match the rehearsal account")
        self.expected_storage_url = storage_url.rstrip("/")
        self.user, self.key = credential["user"], credential["key"]
        super().__init__(auth_url=credential["auth_url"], storage_url=storage_url,
                         cafile=cafile, **kwargs)

    def authenticate(self):
        request = urllib.request.Request(self.auth_url + "/auth/v1.0", headers={
            "X-Auth-User": self.user, "X-Auth-Key": self.key,
        })
        status, headers, _ = self._auth_request(request)
        if status in (401, 403):
            raise ServiceAuthenticationRequired("Swift tempauth credentials rejected")
        if status != 200:
            raise SwiftTransportError("Swift authentication failed")
        auth_value = headers.get("X-Auth-Token")
        storage_url = (headers.get("X-Storage-Url") or "").rstrip("/")
        if (not auth_value or not storage_url
                or _endpoint(storage_url).netloc != _endpoint(self.expected_storage_url).netloc
                or _endpoint(storage_url).path.rstrip("/") != _endpoint(self.expected_storage_url).path.rstrip("/")):
            raise SwiftTransportError("Swift authentication response is invalid")
        self.storage_url, self.token = storage_url, auth_value


class KeystoneApplicationCredentialProvider(_Provider):
    """DevStack identity using a scoped Keystone application credential."""

    def __init__(self, credential, *, storage_url, project_id, cafile=None,
                 expected_role, **kwargs):
        fields = {"auth_type", "auth_url", "application_credential_id",
                  "application_credential_secret"}
        if set(credential) != fields or credential["auth_type"] != "v3applicationcredential":
            raise ValueError("invalid Keystone application-credential fields")
        if not _endpoint(credential["auth_url"]).path.rstrip("/").endswith("/v3"):
            raise ValueError("Keystone application credentials require an HTTPS v3 URL")
        if not isinstance(project_id, str) or not re.fullmatch(r"[a-f0-9]{32}", project_id):
            raise ValueError("invalid Swift project scope")
        if not _keystone_account_path(_endpoint(storage_url).path, project_id):
            raise ValueError("Swift URL does not match the Keystone project")
        if (not isinstance(expected_role, str) or not expected_role
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", expected_role)
                or any(not isinstance(credential[key], str) or not credential[key]
                       for key in ("application_credential_id", "application_credential_secret"))):
            raise ValueError("invalid Keystone application credential")
        self.project_id = project_id
        self.expected_role = expected_role
        self.credential_id = credential["application_credential_id"]
        self.credential_secret = credential["application_credential_secret"]
        super().__init__(auth_url=credential["auth_url"], storage_url=storage_url,
                         cafile=cafile, **kwargs)

    def authenticate(self):
        payload = {
            "auth": {
                "identity": {
                    "methods": ["application_credential"],
                    "application_credential": {
                        "id": self.credential_id,
                        "secret": self.credential_secret,
                    },
                },
            },
        }
        request = urllib.request.Request(
            self.auth_url.rstrip("/") + "/auth/tokens",
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json"},
        )
        status, headers, body = self._auth_request(request)
        if status in (401, 403):
            raise ServiceAuthenticationRequired("Keystone application credential rejected")
        if status not in (200, 201) or not headers.get("X-Subject-Token"):
            raise SwiftTransportError("Keystone authentication failed")
        try:
            response_document = json.loads(body)
            project = response_document["token"]["project"]["id"]
            methods = response_document["token"]["methods"]
            roles = [role["name"] for role in response_document["token"]["roles"]]
            valid = (project == self.project_id and methods == ["application_credential"]
                     and roles == [self.expected_role])
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            valid = False
        if not valid:
            self.token = None
            raise ServiceAuthenticationRequired("Keystone token scope is invalid")
        self.token = headers["X-Subject-Token"]


def provider_from_file(path, *, storage_url, project_id, cafile=None, actor,
                       timeout=10, opener=None, allow_tempauth=False):
    credential = _credential(path)
    providers = {
        "v1tempauth": TempAuthProvider,
        "v3applicationcredential": KeystoneApplicationCredentialProvider,
    }
    provider = providers.get(credential.get("auth_type"))
    if provider is None:
        raise ValueError("unsupported Swift credential type")
    options = {"storage_url": storage_url, "cafile": cafile,
               "timeout": timeout, "opener": opener}
    if provider is KeystoneApplicationCredentialProvider:
        roles = {
            "attendance-uploader": "cirrus-swift-uploader",
            "recognition-worker": "cirrus-swift-reader",
        }
        options.update(project_id=project_id, expected_role=roles.get(actor))
        if options["expected_role"] is None:
            raise ValueError("no Keystone Swift role is assigned to this actor")
    else:
        if allow_tempauth is not True:
            raise ValueError("TempAuth requires explicit SAIO rehearsal mode")
        options["project_id"] = project_id
    return provider(credential, **options)


class SwiftObjectAdapter:
    """One-credential Swift facade; configure separate writer and reader instances."""

    def __init__(self, provider, *, container, actor, max_photo_bytes, clock=time.time):
        if not isinstance(container, str) or not _NAME.fullmatch(container):
            raise ValueError("invalid Swift container")
        if not isinstance(actor, str) or not _ID.fullmatch(actor):
            raise ValueError("invalid Swift actor")
        if (isinstance(max_photo_bytes, bool) or not isinstance(max_photo_bytes, int)
                or max_photo_bytes < 1):
            raise ValueError("max_photo_bytes must be positive")
        self.provider, self.container, self.actor = provider, container, actor
        self.max_photo_bytes, self.clock = max_photo_bytes, clock

    def resolve(self, object_ref):
        ref = WireObjectRef.from_dict(object_ref)
        if ref.container != self.container:
            raise ValueError("object reference names an unexpected container")
        return ref

    def fetch(self, ref, *, actor):
        if actor != self.actor or not isinstance(ref, WireObjectRef) or ref.container != self.container:
            raise PermissionError("Swift read scope denied")
        status, headers, body = self.provider.request(
            "GET", ref.container, ref.object_id,
            headers={"If-Match": ref.etag}, max_bytes=self.max_photo_bytes,
        )
        if status == 404:
            raise SwiftObjectMissing("Swift object not found")
        if status in (401, 403):
            raise ServiceAuthenticationRequired("Swift reader authorization failed")
        if status != 200:
            raise SwiftTransportError("Swift object read failed")
        if len(body) > self.max_photo_bytes:
            raise SwiftObjectTooLarge("Swift object exceeds the approved read limit")
        etag = (headers.get("ETag") or "").strip('"').lower()
        if (etag != ref.etag or hashlib.md5(body, usedforsecurity=False).hexdigest() != ref.etag):
            raise SwiftTransportError("Swift object integrity check failed")
        return body

    def upload(self, *, container, object_id, content, content_type, retention_seconds,
               delete_at=None):
        if self.actor != "attendance-uploader":
            raise PermissionError("Swift write scope denied")
        if (container != self.container or not isinstance(object_id, str) or not _ID.fullmatch(object_id)
                or not isinstance(content, bytes) or not content):
            raise ValueError("invalid Swift upload")
        if len(content) > self.max_photo_bytes:
            raise SwiftObjectTooLarge("Swift upload exceeds the approved limit")
        if content_type not in ("image/jpeg", "image/png"):
            raise ValueError("unsupported photo media type")
        if (isinstance(retention_seconds, bool) or not isinstance(retention_seconds, int)
                or retention_seconds <= 0):
            raise ValueError("retention_seconds must be positive")
        etag = hashlib.md5(content, usedforsecurity=False).hexdigest()
        current_time = int(self.clock())
        if delete_at is None:
            delete_at = current_time + retention_seconds
        if isinstance(delete_at, bool) or not isinstance(delete_at, int) or delete_at <= current_time:
            raise ValueError("delete_at must be a future integer epoch")
        # Attendance reserves object_id and binds it to this exact body digest
        # before the write. A timed-out create is reconciled with inspect(); this
        # method remains create-only and never overwrites an existing object.
        status, headers, _ = self.provider.request(
            "PUT", self.container, object_id, data=content,
            headers={"Content-Type": content_type, "X-Delete-At": str(delete_at),
                     "If-None-Match": "*"},
        )
        if status == 412:
            raise SwiftObjectConflict("Swift object already exists")
        if status in (401, 403):
            raise ServiceAuthenticationRequired("Swift writer authorization failed")
        if status not in (201, 202, 204):
            raise SwiftTransportError("Swift object write failed")
        returned = (headers.get("ETag") or "").strip('"').lower()
        if not returned or returned != etag:
            raise SwiftTransportError("Swift object write checksum did not match")
        receipt = self.inspect(container=self.container, object_id=object_id)
        if (receipt is None or receipt.ref.etag != etag or receipt.delete_at != delete_at):
            raise SwiftTransportError("Swift object metadata did not match the upload reservation")
        return receipt

    def inspect(self, *, container, object_id):
        """Read metadata for an ambiguous create response; never fetch photo bytes."""
        if self.actor != "attendance-uploader":
            raise PermissionError("Swift reconciliation scope denied")
        if (container != self.container or not isinstance(object_id, str)
                or not _ID.fullmatch(object_id)):
            raise ValueError("invalid Swift inspection target")
        status, headers, _ = self.provider.request("HEAD", container, object_id)
        if status == 404:
            return None
        if status in (401, 403):
            raise ServiceAuthenticationRequired("Swift writer reconciliation authorization failed")
        if status != 200:
            raise SwiftTransportError("Swift object reconciliation failed")
        etag = (headers.get("ETag") or "").strip('"').lower()
        delete_at = headers.get("X-Delete-At")
        if not _MD5.fullmatch(etag) or not isinstance(delete_at, str) or not delete_at.isascii() \
                or not delete_at.isdecimal() or delete_at != str(int(delete_at)):
            raise SwiftTransportError("Swift object reconciliation metadata is invalid")
        return UploadReceipt(WireObjectRef(container, object_id, etag), int(delete_at))

    @classmethod
    def from_credential_file(cls, path, *, container, actor, max_photo_bytes,
                             storage_url, project_id=None, cafile=None,
                             timeout=10, opener=None, clock=time.time, allow_tempauth=False):
        provider = provider_from_file(
            path, storage_url=storage_url, project_id=project_id, cafile=cafile,
            actor=actor, timeout=timeout, opener=opener, allow_tempauth=allow_tempauth,
        )
        return cls(provider, container=container, actor=actor, max_photo_bytes=max_photo_bytes,
                   clock=clock)
