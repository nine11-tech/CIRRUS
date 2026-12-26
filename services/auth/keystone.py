"""Keystone token validation and the rights each CIRRUS service derives from it."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
import re
import ssl
import stat
from threading import Lock
from types import MappingProxyType
import urllib.error
import urllib.parse
import urllib.request

from .policy import Identity

_LIMIT = 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9._~+/\-=]{1,8192}\Z", re.ASCII)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)

# The Keystone role of a person who loads the official roster. It is CIRRUS's own role: OpenStack's
# `admin` is cloud-wide by default, even when assigned on one project, and gives nothing here.
ADMIN_ROLE = "cirrus-admin"
# Role names an Identity may carry. A verified ADMIN_ROLE becomes the contracts' role `admin`.
_IDENTITY_ROLES = frozenset({"teacher", "admin", "student", "worker"})
# Keystone roles CIRRUS gives a meaning to. A token that holds two of them gets no rights.
_KNOWN_ROLES = _IDENTITY_ROLES | {ADMIN_ROLE}
# The one definition of what a verified teacher may do: on themselves, and on each module
# whose group assignment Keystone confirms. The contracts decide the operations.
TEACHER_SELF = frozenset({"auth.self.read", "auth.access-check"})
TEACHER_MODULE = frozenset({
    "students.read", "students.roster.read", "recognition.read",
    "attendance.create", "attendance.read", "attendance.upload", "attendance.reconcile",
    "attendance.review", "attendance.finalize", "attendance.export",
})
# What a verified administrator may do, in Students only: create records on the project, then enrol
# and publish on its reviewed modules. The roster read gives the version a publication must name.
ADMIN_PROJECT = frozenset({"students.manage"})
ADMIN_MODULE = frozenset({"students.manage", "students.roster.read"})
# Each service's validator keeps only its own part of the teacher set.
AUTH_PERMISSIONS = TEACHER_SELF | TEACHER_MODULE
STUDENTS_PERMISSIONS = frozenset({"students.read", "students.roster.read"})
RECOGNITION_PERMISSIONS = frozenset({"recognition.read"})
ATTENDANCE_PERMISSIONS = TEACHER_MODULE - STUDENTS_PERMISSIONS - RECOGNITION_PERMISSIONS
# The only rights the private service map may hand out: reads between CIRRUS services.
SERVICE_PERMISSIONS = frozenset({"students.roster.read", "recognition.read", "attendance.read"})


class IdentityUnavailable(Exception):
    """A sanitized identity dependency failure; callers must deny access.

    `operation` and `outcome` are fixed words chosen in this module, plus at most an HTTP
    status number. They never hold a token, an ID, a URL or a body, so they may be logged.
    """

    def __init__(self, message, operation="call", outcome="no response"):
        super().__init__(message)
        self.operation, self.outcome = operation, outcome


def log_identity_failure(logger, error):
    """Write one line for a failed Keystone call. Return False for any other exception."""
    if not isinstance(error, IdentityUnavailable):
        return False
    logger.error("Keystone %s failed: %s", error.operation, error.outcome)
    return True


def _operation(method, path):
    """The logged name of a Keystone call. The path itself holds IDs and is never logged."""
    if path == "/auth/tokens":
        return "service login" if method == "POST" else "token validation"
    return "group lookup" if path.startswith("/users/") else "role lookup"


def _no_answer(error):
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return "timeout" if isinstance(reason, TimeoutError) else "no response"


@dataclass(frozen=True)
class TrustedGrants:
    """Evidence from a trusted resolver, freshly checked against Keystone on each call.

    Assignments are (group ID, project ID, role name) tuples. The resolver must
    verify membership, project assignments and revocation; fixtures are not proof.
    """

    subject_id: str
    project_id: str
    methods: frozenset[str]
    verified_roles: frozenset[str]
    group_ids: frozenset[str]
    assignments: frozenset[tuple[str, str, str]]
    observed_at: datetime
    valid_until: datetime
    revoked: bool


@dataclass(frozen=True)
class ModuleMapping:
    """Reviewed translation only; it supplies no Keystone membership or assignment."""

    project_id: str
    required_role: str


@dataclass(frozen=True)
class ServiceGrant:
    """Reviewed rights of one service identity, keyed by its Keystone user ID."""

    project_id: str
    modules: frozenset[str]
    permissions: frozenset[str]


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


def private_bytes(path):
    """Read a private file without following symlinks in any path component."""
    if (not isinstance(path, str) or not os.path.isabs(path)
            or path != os.path.normpath(path) or path == os.path.sep):
        raise ValueError
    parts = path.split(os.path.sep)[1:]
    directory = os.open(os.path.sep, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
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
    finally:
        os.close(directory)
    if len(raw) > 16384:
        raise ValueError
    return raw


def _private_object(path):
    data = _json(private_bytes(path))
    if type(data) is not dict:
        raise ValueError
    return data


def _module_scopes(path):
    try:
        data = _private_object(path)
        result = {}
        for module, entry in data.items():
            if (not isinstance(module, str) or not _ID.fullmatch(module)
                    or type(entry) is not dict or set(entry) != {"project_id", "required_role"}
                    or not isinstance(entry["project_id"], str) or not _ID.fullmatch(entry["project_id"])
                    or not isinstance(entry["required_role"], str) or not _ID.fullmatch(entry["required_role"])):
                raise ValueError
            result[module] = ModuleMapping(entry["project_id"], entry["required_role"])
        return result
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, AttributeError):
        raise ValueError("invalid Attendance module scopes file") from None


def _names(values):
    """A non-empty JSON list of distinct strings."""
    if (type(values) is not list or not values or any(not isinstance(value, str) for value in values)
            or len(set(values)) != len(values)):
        raise ValueError
    return frozenset(values)


def _service_identities(path, module_map):
    """Read the reviewed service map. It may only narrow to reviewed modules and read rights."""
    try:
        data = _private_object(path)
        if not data:
            raise ValueError
        result = {}
        for subject, entry in data.items():
            if (not _ID.fullmatch(subject) or type(entry) is not dict
                    or set(entry) != {"project_id", "modules", "permissions"}
                    or not isinstance(entry["project_id"], str)):
                raise ValueError
            modules, permissions = _names(entry["modules"]), _names(entry["permissions"])
            if (not permissions <= SERVICE_PERMISSIONS
                    or any(module not in module_map or module_map[module].project_id != entry["project_id"]
                           for module in modules)):
                raise ValueError
            result[subject] = ServiceGrant(entry["project_id"], modules, permissions)
        return result
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, AttributeError):
        raise ValueError("invalid Keystone service identities file") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RenewableToken:
    """One bearer kept in memory and renewed shortly before it expires.

    `issue` returns (bearer, expiry) or raises. Parallel callers share one renewal, and share
    its failure. The failure is not remembered: the next caller tries again.
    """

    def __init__(self, issue, clock, *, margin=timedelta(seconds=60)):
        self._issue, self._clock, self._margin = issue, clock, margin
        self._lock = Lock()
        self._current = None
        self._failure = None  # (operation, outcome) of the last renewal, for callers that waited
        self._finished = 0

    def _usable(self, margin):
        current = self._current
        return current[0] if current is not None and self._clock() < current[1] - margin else None

    def __call__(self):
        bearer = self._usable(self._margin)
        if bearer is not None:
            return bearer
        seen = self._finished
        with self._lock:
            waited = self._finished != seen
            # A renewal that ended while this caller waited also answers this caller.
            bearer = self._usable(timedelta(0) if waited else self._margin)
            if bearer is not None:
                return bearer
            if waited:
                raise IdentityUnavailable("Keystone service authentication failed",
                                          *(self._failure or ("service login", "no response")))
            self._current = self._failure = None
            try:
                self._current = self._issue()
            except IdentityUnavailable as error:
                self._failure = error.operation, error.outcome
                raise
            finally:
                self._finished += 1
            return self._current[0]

    def discard(self, bearer):
        """Forget a bearer Keystone no longer accepts, unless it was already replaced."""
        with self._lock:
            if self._current is not None and self._current[0] == bearer:
                self._current = None


class KeystoneClient:
    """Verified HTTPS to one Keystone endpoint with one application credential."""

    def __init__(self, credential, *, cafile, opener=None, clock=None):
        self.credential = credential
        self.endpoint = _endpoint(credential["auth_url"])
        if not isinstance(cafile, str) or not cafile.strip():
            raise ValueError("Keystone CA file is required")
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if opener is None:
            context = ssl.create_default_context(cafile=cafile)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=context))
        self.opener = opener

    def _request(self, method, *, headers=None, payload=None, path="/auth/tokens"):
        status = None
        try:
            request = urllib.request.Request(self.endpoint + path, method=method,
                                             headers=headers or {}, data=payload)
            try:
                response = self.opener.open(request, timeout=10)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                status = response.status
                response_headers = response.headers
                body = response.read(_LIMIT + 1)
            if len(body) > _LIMIT:
                raise ValueError
            # A redirect is never followed; callers refuse every status they do not expect.
            return status, response_headers, body
        except Exception as error:
            outcome = _no_answer(error)
            if outcome != "timeout" and status is not None:
                outcome = f"HTTP {status:d}"
            raise IdentityUnavailable("Keystone identity dependency unavailable",
                                      _operation(method, path), outcome) from None

    def issue(self, project, role):
        """Authenticate; accept only a token for exactly this project, method and role."""
        payload = {"auth": {"identity": {"methods": ["application_credential"],
                    "application_credential": {"id": self.credential["application_credential_id"],
                                               "secret": self.credential["application_credential_secret"]}}}}
        status, headers, body = self._request("POST", headers={"Content-Type": "application/json"},
                                               payload=json.dumps(payload).encode())
        try:
            token = _json(body)["token"]
            bearer = headers.get("X-Subject-Token")
            if (status != 201 or not isinstance(bearer, str) or not _TOKEN.fullmatch(bearer)
                    or token["project"]["id"] != project
                    or token["methods"] != ["application_credential"]
                    or [r["name"] for r in token["roles"]] != [role]
                    or _expiry(token["expires_at"]) <= self.clock()):
                raise ValueError
            return bearer, _expiry(token["expires_at"])
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError, AttributeError):
            raise IdentityUnavailable("Keystone service authentication failed",
                                      "service login", f"HTTP {status:d}") from None


class KeystoneValidator(KeystoneClient):
    def __init__(self, credential, *, cafile, service_project, grant_resolver=None, module_map=None,
                 max_evidence_age=None, permissions=ATTENDANCE_PERMISSIONS, service_map=None,
                 opener=None, clock=None):
        super().__init__(credential, cafile=cafile, opener=opener, clock=clock)
        if type(permissions) is not frozenset or not permissions <= AUTH_PERMISSIONS:
            raise ValueError("invalid service permissions")
        self.permissions = permissions
        if not isinstance(service_project, str) or not _ID.fullmatch(service_project):
            raise ValueError("invalid Keystone service project")
        self.service_project = service_project
        self.grant_resolver = grant_resolver
        if ((max_evidence_age is not None and
             (type(max_evidence_age) is not timedelta or max_evidence_age <= timedelta(0)))
                or (grant_resolver is not None and max_evidence_age is None)):
            raise ValueError("invalid maximum evidence age")
        self.max_evidence_age = max_evidence_age
        if module_map is None:
            module_map = {}
        if (type(module_map) is not dict or any(
                not isinstance(module, str) or not _ID.fullmatch(module)
                or type(mapping) is not ModuleMapping
                or not isinstance(mapping.project_id, str) or not _ID.fullmatch(mapping.project_id)
                or not isinstance(mapping.required_role, str) or not _ID.fullmatch(mapping.required_role)
                for module, mapping in module_map.items())):
            raise ValueError("invalid module mapping")
        self.module_map = MappingProxyType(module_map.copy())
        service_map = {} if service_map is None else service_map
        if (type(service_map) is not dict or any(
                type(grant) is not ServiceGrant or not grant.permissions <= SERVICE_PERMISSIONS
                for grant in service_map.values())):
            raise ValueError("invalid service identities")
        self.service_map = MappingProxyType(service_map.copy())
        # Only students_validator() turns this on. Elsewhere an administrator has no rights.
        self.administration = False
        # Only the validator's own token is reused. Callers are checked on every request.
        self._service_token = RenewableToken(lambda: self.issue(self.service_project, "service"),
                                             lambda: self.clock())

    def _get(self, path, headers=None):
        """GET as the validation service. Renew once if Keystone stopped accepting its token."""
        for last in (False, True):
            bearer = self._service_token()
            status, _, body = self._request("GET", path=path, headers={**(headers or {}), "X-Auth-Token": bearer})
            if status != 401 or last:
                return status, body
            self._service_token.discard(bearer)

    def human_role(self, methods, role_names):
        """The one role a person may use here, or None: a pure password login and no second CIRRUS role."""
        held = role_names & _KNOWN_ROLES
        if methods == {"password"} and (held == {"teacher"} or (self.administration and held == {ADMIN_ROLE})):
            return next(iter(held))
        return None

    def validate(self, credential):
        if not isinstance(credential, str) or not _TOKEN.fullmatch(credential):
            return None
        status, body = self._get("/auth/tokens", {"X-Subject-Token": credential})
        if status == 404:
            return None
        if status != 200:
            raise IdentityUnavailable("Keystone token validation failed",
                                      "token validation", f"HTTP {status:d}")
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
            methods_set = frozenset(methods)
            role_names = frozenset(r["name"] for r in roles)
            names = role_names & _IDENTITY_ROLES
            # A trust acts for somebody else: with impersonation the token names the teacher, while
            # a colleague logged in with their own password. CIRRUS has no delegation.
            if "OS-TRUST:trust" in token:
                return Identity(subject, project, names, False)
            if methods_set == {"application_credential"}:
                return self._service_identity(subject, project, role_names)
            # The token alone never establishes a grant: the group assignment below does.
            human_role = self.human_role(methods_set, role_names)
            if human_role is None:
                return Identity(subject, project, names, False)
            if self.grant_resolver is not None and (type(self.max_evidence_age) is not timedelta
                                                    or self.max_evidence_age <= timedelta(0)):
                return Identity(subject, project, names, False)
            grants = (self.grant_resolver(subject, project, methods_set, role_names)
                      if self.grant_resolver else None)
            if grants is None:
                return Identity(subject, project, names, False)
            if (type(grants) is not TrustedGrants or type(grants.revoked) is not bool
                    or type(grants.methods) is not frozenset or type(grants.verified_roles) is not frozenset
                    or type(grants.group_ids) is not frozenset or type(grants.assignments) is not frozenset
                    or any(not isinstance(v, str) or not _ID.fullmatch(v)
                           for v in (grants.subject_id, grants.project_id, *grants.methods,
                                     *grants.group_ids))
                    or any(not isinstance(v, str) or not 1 <= len(v) <= 255
                           for v in grants.verified_roles)
                    or any(type(a) is not tuple or len(a) != 3 or any(
                        not isinstance(v, str) or not _ID.fullmatch(v) for v in a)
                           for a in grants.assignments)
                    or any(not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None
                           for t in (grants.observed_at, grants.valid_until))):
                raise ValueError
            now = self.clock()
            if (grants.revoked or grants.subject_id != subject or grants.project_id != project
                    or grants.methods != methods_set or grants.verified_roles != role_names
                    or grants.observed_at > now or grants.valid_until <= now
                    or grants.valid_until <= grants.observed_at
                    or now - grants.observed_at > self.max_evidence_age
                    or grants.valid_until - grants.observed_at > self.max_evidence_age):
                return Identity(subject, project, names, False)
            administrator = human_role == ADMIN_ROLE

            def granted(role):
                return role in grants.verified_roles and any(
                    (group, project, role) in grants.assignments for group in grants.group_ids)

            modules = {
                module: ADMIN_MODULE if administrator else TEACHER_MODULE & self.permissions
                for module, mapping in self.module_map.items()
                if mapping.project_id == project
                and granted(ADMIN_ROLE if administrator else mapping.required_role)
            }
            if not modules:
                return Identity(subject, project, names, False)
            if administrator:
                return Identity(subject, project, frozenset({"admin"}), True,
                                project_permissions=ADMIN_PROJECT, module_permissions=modules)
            return Identity(subject, project, names, True, TEACHER_SELF & self.permissions,
                            module_permissions=modules)
        except IdentityUnavailable:
            raise  # Already sanitized: fixed text, at most with an HTTP status.
        except Exception:
            raise IdentityUnavailable("Keystone identity response or grants invalid",
                                      "token validation", f"HTTP {status:d}") from None

    def _service_identity(self, subject, project, role_names):
        """Rights of a reviewed service user, or none. Never a human."""
        denied = Identity(subject, project, role_names & _IDENTITY_ROLES, False)
        grant = self.service_map.get(subject)
        # Compare every role in the token: any role besides `worker`, known or not, gives no rights.
        if grant is None or grant.project_id != project or role_names != {"worker"}:
            return denied
        permissions = grant.permissions & self.permissions
        if not permissions:
            return denied
        return Identity(subject, project, frozenset({"worker"}), False,
                        module_permissions={module: permissions for module in grant.modules})


def _configured_validator(permissions, *, services=False):
    credential = _credential(os.environ.get("CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE"))
    scopes_path = os.environ.get("CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE")
    module_map = _module_scopes(scopes_path) if scopes_path is not None else {}
    services_path = os.environ.get("CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE") if services else None
    service_map = _service_identities(services_path, module_map) if services_path is not None else {}
    return KeystoneValidator(credential, cafile=os.environ.get("CIRRUS_KEYSTONE_CA_FILE"),
                             service_project=os.environ.get("CIRRUS_KEYSTONE_SERVICE_PROJECT_ID"),
                             module_map=module_map, permissions=permissions, service_map=service_map)


def attendance_validator():
    """Factory: default denies module access until an approved grant source is integrated."""
    return _configured_validator(ATTENDANCE_PERMISSIONS)


class KeystoneGroupResolver:
    """Read current direct group grants over the validator's verified HTTPS transport.

    No grant cache or pagination following: incomplete collections fail closed.
    The service credential requires explicitly reviewed read permissions on these APIs.
    """

    def __init__(self, validator):
        self.validator = validator

    def _collection(self, path, key):
        status, body = self.validator._get(path)
        operation, outcome = _operation("GET", path), f"HTTP {status:d}"
        if status != 200:
            raise IdentityUnavailable(f"Keystone grant lookup failed with HTTP {status:d}", operation, outcome)
        try:
            data = _json(body)
            if (type(data) is not dict or type(data.get(key)) is not list
                    or type(data.get("links")) is not dict
                    or data["links"].get("next") is not None
                    or len(data[key]) > 64):
                raise ValueError("incomplete Keystone grant collection")
            result, names = {}, set()
            for item in data[key]:
                if (type(item) is not dict or not isinstance(item.get("id"), str)
                        or not _ID.fullmatch(item["id"]) or item["id"] in result):
                    raise ValueError("ambiguous Keystone grant collection")
                if key == "roles":
                    if not isinstance(item.get("name"), str) or item["name"] in names:
                        raise ValueError("ambiguous Keystone role")
                    names.add(item["name"])
                result[item["id"]] = item
            return result
        except (ValueError, UnicodeError, RecursionError):
            raise IdentityUnavailable("Keystone identity response or grants invalid", operation, outcome) from None

    def __call__(self, subject, project, methods, roles):
        human_role = self.validator.human_role(methods, roles)
        if human_role is None:
            return None
        required = {m.required_role for m in self.validator.module_map.values() if m.project_id == project}
        if not required:
            return None
        if human_role == ADMIN_ROLE:
            required = {ADMIN_ROLE}
        observed = self.validator.clock()
        groups = self._collection(f"/users/{subject}/groups", "groups")
        assignments = set()
        for group in groups:
            values = self._collection(f"/projects/{project}/groups/{group}/roles", "roles")
            for role in values.values():
                name = role["name"]
                if name in roles and name in required:
                    assignments.add((group, project, name))
        # Membership must still exist after role lookup. A changed set invalidates
        # the observation; no atomic snapshot across Keystone endpoints is claimed.
        if set(groups) != set(self._collection(f"/users/{subject}/groups", "groups")):
            return None
        return TrustedGrants(subject, project, methods, roles, frozenset(groups),
                             frozenset(assignments), observed,
                             observed + self.validator.max_evidence_age, False)


def _live_validator(permissions, *, services=True):
    """Re-read Keystone grants for every request; nothing about a caller is remembered."""
    validator = _configured_validator(permissions, services=services)
    if not validator.module_map:
        raise ValueError("live validator requires module scopes")
    validator.max_evidence_age = timedelta(seconds=15)
    validator.grant_resolver = KeystoneGroupResolver(validator)
    return validator


def live_attendance_validator():
    """Attendance rights only."""
    return _live_validator(ATTENDANCE_PERMISSIONS)


def recognition_validator():
    """recognition.read only."""
    return _live_validator(RECOGNITION_PERMISSIONS)


def students_validator():
    """Student and roster reads, and the only validator that accepts a roster administrator."""
    validator = _live_validator(STUDENTS_PERMISSIONS)
    validator.administration = True
    return validator


def auth_validator():
    """Self rights and the whole teacher set: /me and access checks answer for every service.

    No CIRRUS service calls Auth, so service identities get no rights here. An administrator gets
    none either: loading a roster calls Students only (ADR 0008).
    """
    return _live_validator(AUTH_PERMISSIONS, services=False)
