"""Keystone token validation for Attendance; grants require an approved resolver."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import re
import ssl
import stat
import urllib.error
import urllib.parse
import urllib.request

from .policy import Identity

_LIMIT = 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9._~+/\-=]{1,8192}\Z", re.ASCII)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)


class IdentityUnavailable(Exception):
    """A sanitized identity dependency failure; callers must deny access."""


@dataclass(frozen=True)
class TrustedGrants:
    """A resolver's current, verified classification and module grants."""

    human: bool
    module_permissions: dict[str, frozenset[str]]
    valid_until: datetime


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid constant")))


def _expiry(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("invalid expiry")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _endpoint(value):
    if not isinstance(value, str) or value != value.strip() or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("invalid Keystone endpoint")
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or parsed.path.rstrip("/") not in ("/v3", "/identity/v3")
                or "%" in parsed.netloc or "\\" in value or (port is not None and port < 1)):
            raise ValueError
    except ValueError:
        raise ValueError("invalid Keystone endpoint") from None
    return value.rstrip("/")


def _credential(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                    or info.st_nlink != 1 or info.st_size > 16384):
                raise ValueError
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(16385)
        finally:
            os.close(fd)
        if len(raw) > 16384:
            raise ValueError
        data = _json(raw)
        if (type(data) is not dict or set(data) != {"auth_type", "auth_url", "application_credential_id",
                                                       "application_credential_secret"}
                or data["auth_type"] != "v3applicationcredential"):
            raise ValueError
        _endpoint(data["auth_url"])
        for key in ("application_credential_id", "application_credential_secret"):
            if not isinstance(data[key], str) or not 1 <= len(data[key]) <= 4096 or data[key] != data[key].strip():
                raise ValueError
        return data
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, AttributeError):
        raise ValueError("invalid Keystone credential file") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class KeystoneValidator:
    def __init__(self, credential, *, cafile, service_project, grant_resolver=None, opener=None, clock=None):
        self.credential = credential
        self.endpoint = _endpoint(credential["auth_url"])
        if not isinstance(service_project, str) or not _ID.fullmatch(service_project):
            raise ValueError("invalid Keystone service project")
        if not isinstance(cafile, str) or not cafile.strip():
            raise ValueError("Keystone CA file is required")
        self.service_project = service_project
        self.grant_resolver = grant_resolver
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if opener is None:
            context = ssl.create_default_context(cafile=cafile)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=context))
        self.opener = opener

    def _request(self, method, *, headers=None, payload=None):
        try:
            request = urllib.request.Request(self.endpoint + "/auth/tokens", method=method,
                                             headers=headers or {}, data=payload)
            try:
                response = self.opener.open(request, timeout=10)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                status = response.status
                response_headers = response.headers
                body = response.read(_LIMIT + 1)
            if len(body) > _LIMIT or 300 <= status < 400:
                raise ValueError
            return status, response_headers, body
        except Exception:
            raise IdentityUnavailable("Keystone identity dependency unavailable") from None

    def _service_token(self):
        payload = {"auth": {"identity": {"methods": ["application_credential"],
                    "application_credential": {"id": self.credential["application_credential_id"],
                                               "secret": self.credential["application_credential_secret"]}}}}
        status, headers, body = self._request("POST", headers={"Content-Type": "application/json"},
                                               payload=json.dumps(payload).encode())
        try:
            token = _json(body)["token"]
            service_token = headers.get("X-Subject-Token")
            if (status != 201 or not isinstance(service_token, str) or not _TOKEN.fullmatch(service_token)
                    or token["project"]["id"] != self.service_project
                    or token["methods"] != ["application_credential"]
                    or [r["name"] for r in token["roles"]] != ["service"]
                    or _expiry(token["expires_at"]) <= self.clock()):
                raise ValueError
            return service_token
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError, AttributeError):
            raise IdentityUnavailable("Keystone service authentication failed") from None

    def validate(self, credential):
        if not isinstance(credential, str) or not _TOKEN.fullmatch(credential):
            return None
        service_token = self._service_token()
        status, _, body = self._request("GET", headers={"X-Auth-Token": service_token,
                                                        "X-Subject-Token": credential})
        if status == 404:
            return None
        if status != 200:
            raise IdentityUnavailable("Keystone token validation failed")
        try:
            token = _json(body)["token"]
            user, scope = token.get("user"), token.get("project")
            if type(user) is not dict or type(scope) is not dict:
                return None
            subject, project = user.get("id"), scope.get("id")
            if (not isinstance(subject, str) or not _ID.fullmatch(subject)
                    or not isinstance(project, str) or not _ID.fullmatch(project)):
                return None
            roles = token["roles"]
            methods = token["methods"]
            if (type(roles) is not list or not roles or type(methods) is not list or not methods
                    or any(type(r) is not dict or not isinstance(r.get("name"), str) for r in roles)
                    or any(not isinstance(m, str) or not m for m in methods)):
                raise ValueError
            if _expiry(token["expires_at"]) <= self.clock():
                return None
            names = frozenset(r["name"] for r in roles) & {"teacher", "admin", "student", "worker"}
            # Authentication methods alone do not establish human status.
            grants = self.grant_resolver(subject, project) if self.grant_resolver else None
            if grants is None:
                return Identity(subject, project, names, False)
            if (type(grants) is not TrustedGrants or type(grants.human) is not bool
                    or type(grants.module_permissions) is not dict
                    or not isinstance(grants.valid_until, datetime)
                    or grants.valid_until.tzinfo is None or grants.valid_until.utcoffset() is None
                    or any(not isinstance(k, str) or not _ID.fullmatch(k) or type(v) is not frozenset
                           or not all(isinstance(p, str) for p in v)
                           for k, v in grants.module_permissions.items())):
                raise ValueError
            if grants.valid_until <= self.clock():
                return Identity(subject, project, names, False)
            # A service application credential cannot be treated as a human teacher.
            human = grants.human and "application_credential" not in methods
            permissions = grants.module_permissions.copy() if human else {}
            return Identity(subject, project, names, human, module_permissions=permissions)
        except Exception:
            raise IdentityUnavailable("Keystone identity response or grants invalid") from None


def attendance_validator():
    """Factory: default denies module access until an approved grant source is integrated."""
    credential = _credential(os.environ.get("CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE"))
    return KeystoneValidator(credential, cafile=os.environ.get("CIRRUS_KEYSTONE_CA_FILE"),
                             service_project=os.environ.get("CIRRUS_KEYSTONE_SERVICE_PROJECT_ID"))
