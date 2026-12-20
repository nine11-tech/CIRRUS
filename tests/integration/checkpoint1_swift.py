"""S02-19 checkpoint: a small Swift v1 client and the throwaway Swift container.

The client authenticates with Swift's v1 auth (tempauth: X-Auth-User/X-Auth-Key on
<auth_url>/auth/v1.0, answered with X-Auth-Token and X-Storage-Url). Both the pinned Swift
all-in-one container and the TEST STAND-IN object store answer it. It is the runner's own
probe and cleanup client, kept separate from the storage adapter the checkpoint checks.
For the DevStack evidence run (phase C) it also authenticates with a Keystone v3
application credential (KeystoneSwiftClient): the token must be scoped to the expected
project, issued for the application-credential method, and carry exactly the expected role;
the storage URL is the configured one, never taken from the token's catalog. The synthetic
teacher logs in with Keystone's password method instead (teacher_token), because an
application-credential token is a service identity and never a human teacher.

The throwaway container runs the pinned image (`images.swift-saio` in
infrastructure/versions.toml). For each run the runner generates:
- a random 32-hex account, so storage URLs look like `/v1/AUTH_<project_id>`;
- three tempauth users replacing the image's default test users: `uploader` (writes, through
  the container write ACL), `reader` (reads, through the read ACL) and `cleanup` (the account
  admin that creates the container and deletes the run's object);
- a CA and a server certificate for 127.0.0.1, so the proxy serves only HTTPS. The CA key is
  deleted as soon as the certificate is signed; clients verify against the CA certificate.
The container and everything generated are removed afterwards.

The client never follows a redirect, and it checks the storage URL Swift returns before it
sends a token there: same scheme, host and port as the authenticated endpoint, under /v1/.
HTTPS is required except on a loopback address (the stand-in object store). Every key and
token it handles is added to a Redactor, so diagnostics can be cleaned of them.
"""
import base64
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
ROLES = ('uploader', 'reader', 'cleanup')
ADMIN_ROLE = 'cleanup'
AUTH_TYPE = 'v1tempauth'   # never converted to or from Keystone application credentials
KEYSTONE_AUTH_TYPE = 'v3applicationcredential'
KEYSTONE_FIELDS = {'auth_type', 'auth_url', 'application_credential_id', 'application_credential_secret'}
KEYSTONE_BODY_LIMIT = 1024 * 1024
# The synthetic teacher logs in like a human: Keystone's password method for one user ID.
TEACHER_AUTH_TYPE = 'v3password'
TEACHER_FIELDS = {'auth_type', 'auth_url', 'user_id', 'user_secret'}
READY_SECONDS = 120
TLS_DIR = '/etc/swift/tls'
TEMPAUTH_USERS = re.compile(r'(\[filter:tempauth\]\nuse = egg:swift#tempauth\n)(?:user_[^\n]*\n)+')
ACCOUNT = re.compile(r'[0-9a-f]{32}')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,255}')
# Literal addresses only: a name such as "localhost" is resolved through /etc/hosts and DNS.
LOOPBACK = {'127.0.0.1', '::1'}
# Token shapes redacted even when the runner never saw the value (a service's own session):
# Swift tempauth tokens, the stand-in's tokens, Keystone Fernet tokens (gAAAAA...), auth
# headers (X-Subject-Token is Keystone's) and application-credential secrets or passwords in
# JSON or key=value form.
REDACT_PATTERNS = (re.compile(r'AUTH_tk[0-9a-f]{16,}'), re.compile(r'standin-[0-9a-f]{32}'),
                   re.compile(r'gAAAAA[A-Za-z0-9_=-]{40,}'),
                   re.compile(r'(?i)((?:x-auth-(?:key|token)|x-storage-token|x-subject-token|authorization)["\']?\s*[:=]\s*)'
                              r'(?:bearer\s+)?["\']?[^\s"\',}]+'),
                   re.compile(r'(?i)(\b(?:application_credential_secret|secret|password|key)["\']?\s*[:=]\s*)'
                              r'["\']?[^\s"\',}]+'))


class SwiftError(OSError):
    """A Swift request that failed at the HTTP level (other than the status asked about)."""


class Redactor:
    """Removes known secrets (raw, JSON-escaped, base64 and hex) and token-shaped values."""
    MARK = '[REDACTED]'

    def __init__(self):
        self.secrets = set()

    def add(self, value):
        if isinstance(value, str) and len(value) >= 8:
            raw = value.encode()
            self.secrets |= {value, json.dumps(value)[1:-1], raw.hex(), base64.b64encode(raw).decode(),
                             base64.urlsafe_b64encode(raw).decode()}
        return value

    def __call__(self, text):
        text = str(text)
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, self.MARK)
        for pattern in REDACT_PATTERNS:
            text = pattern.sub(lambda m: (m.group(1) if m.groups() else '') + self.MARK, text)
        return text

    def leaks(self, text):
        """True if `text` still holds a known secret."""
        return any(secret in str(text) for secret in self.secrets)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow: urllib then raises the 3xx as an HTTPError, and no header is re-sent."""

    def redirect_request(self, *args, **kwargs):
        return None


# Path prefixes a Keystone-backed storage URL may sit under: the root, or DevStack's Apache
# "/swift" mount, as the services' adapter accepts (infrastructure/swift/http_adapter.py).
STORAGE_PREFIXES = ('', '/swift')


def account_path(url, project_id):
    """True when url's path is exactly <prefix>/v1/AUTH_<project_id> for an allowed prefix."""
    return urllib.parse.urlsplit(url).path.rstrip('/') in {f'{prefix}/v1/AUTH_{project_id}'
                                                         for prefix in STORAGE_PREFIXES}


def endpoint(url):
    """(scheme, host, port) of an http(s) URL; userinfo, query and fragment are refused."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment:
        raise SwiftError('not a plain http(s) endpoint URL')
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def check_auth_url(url):
    """HTTPS, or plain HTTP on a loopback address only (the stand-in object store)."""
    scheme, host, _ = endpoint(url)
    if scheme != 'https' and host not in LOOPBACK:
        raise SwiftError('the Swift endpoint must use HTTPS (plain HTTP is allowed on loopback only)')
    return url


def no_redirect_opener(context=None):
    """An opener that follows no redirect and never uses a proxy: http_proxy, https_proxy and
    the other proxy environment settings are ignored, as in infrastructure/swift/http_adapter.py.
    Every check and every transport outcome is then about a direct connection to the delivered
    endpoint, never about a client-side proxy that answered or refused in its place."""
    handlers = [_NoRedirect, urllib.request.ProxyHandler({})]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def tls_context(cafile):
    """Verify against `cafile` (hostname included), or the system store for None. TLS 1.2 is
    set explicitly: the default minimum depends on the platform's OpenSSL configuration (on
    GitHub's Ubuntu runner it is MINIMUM_SUPPORTED)."""
    context = ssl.create_default_context(cafile=cafile or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class SwiftClient:
    """One identity: {"user": "account:name", "key": ...} against a v1 auth endpoint."""

    def __init__(self, auth_url, identity, *, cafile=None, timeout=10, redactor=None):
        self.auth_url, self.identity, self.timeout = check_auth_url(auth_url.rstrip('/')), identity, timeout
        self.redact = redactor or Redactor()
        self.redact.add(identity.get('key'))
        self.context = tls_context(cafile) if self.auth_url.startswith('https:') else None
        self.opener = no_redirect_opener(self.context)
        self.token = self.storage_url = None

    @classmethod
    def from_file(cls, path, *, cafile=None, redactor=None):
        """A credential file the runner wrote: {"auth_type": "v1tempauth", "auth_url", "user", "key"}."""
        credential = json.loads(Path(path).read_text(encoding='utf-8'))
        if credential.get('auth_type') != AUTH_TYPE:
            raise SwiftError(f'credential type {credential.get("auth_type")!r} is not supported here; '
                             'Keystone application credentials come in phase C')
        return cls(credential['auth_url'], credential, cafile=cafile, redactor=redactor)

    def _open(self, request):
        return self.opener.open(request, timeout=self.timeout)

    def authenticate(self):
        request = urllib.request.Request(f'{self.auth_url}/auth/v1.0', headers={
            'X-Auth-User': self.identity['user'], 'X-Auth-Key': self.identity['key']})
        self.token = self.storage_url = None
        try:
            with self._open(request) as response:
                issued = self.redact.add(response.headers['X-Auth-Token'])
                storage_url = (response.headers['X-Storage-Url'] or '').rstrip('/')
        except urllib.error.HTTPError as error:
            error.close()
            if 300 <= error.code < 400:
                raise SwiftError(f'authentication was redirected (HTTP {error.code}); redirects are refused') from None
            raise SwiftError(f'authentication failed with HTTP {error.code}') from None
        if not issued or not storage_url:
            raise SwiftError('authentication returned no token or storage URL')
        if endpoint(storage_url) != endpoint(self.auth_url) or \
                not urllib.parse.urlsplit(storage_url).path.startswith('/v1/'):
            raise SwiftError('the storage URL is not on the authenticated endpoint (scheme, host and port)')
        self.token, self.storage_url = issued, storage_url
        return self.storage_url

    def request(self, method, container, object_id=None, *, data=None, headers=None, anonymous=False,
                reauthenticate=True):
        """(status, headers, body). HTTP errors are returned, not raised; a 401 with a token
        authenticates again once, unless `reauthenticate` is false (the access matrix: one token
        per probe and its control). A redirect is refused: the token is never re-sent."""
        for name in (container, object_id):
            if name is not None and not NAME.fullmatch(name):
                raise SwiftError('container or object name outside the allowed characters')
        if self.storage_url is None or self.token is None:
            self.authenticate()
        for attempt in (1, 2):
            path = f'{self.storage_url}/{container}' + (f'/{object_id}' if object_id else '')
            sent = dict(headers or {})
            if not anonymous:
                sent['X-Auth-Token'] = self.token
            request = urllib.request.Request(path, data=data, method=method, headers=sent)
            try:
                with self._open(request) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as error:
                error.close()
                if 300 <= error.code < 400:
                    raise SwiftError(f'storage redirected the request (HTTP {error.code}); redirects are refused') \
                        from None
                if error.code == 401 and not anonymous and reauthenticate and attempt == 1:
                    self.authenticate()
                    continue
                return error.code, dict(error.headers), b''
        raise AssertionError('unreachable')


def ensure_container(admin, container, *, readers, writers):
    """Create (or update) the private container: read access for `readers`, object writes for
    `writers`, nothing for anyone else."""
    status, _, _ = admin.request('PUT', container, headers={'X-Container-Read': ','.join(readers),
                                                            'X-Container-Write': ','.join(writers)})
    if status not in (201, 202, 204):
        raise SwiftError(f'container {container} could not be created (HTTP {status})')


def image():
    pins = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return pins['images']['swift-saio']['target']


def new_account():
    return uuid.uuid4().hex


def make_identities(new_key, account):
    if not ACCOUNT.fullmatch(account):
        raise ValueError('the account must be 32 lowercase hex characters')
    return {role: {'user': f'{account}:{role}', 'key': new_key()} for role in ROLES}


def credential(identity, auth_url):
    """The one-identity file a service receives."""
    return {'auth_type': AUTH_TYPE, 'auth_url': auth_url, 'user': identity['user'], 'key': identity['key']}


def replace_users(base, identities):
    """`base` with its tempauth users replaced by this run's: the cleanup identity is the
    account admin, the others plain users that get access only through container ACLs. The
    image's default test users are all removed."""
    users = ''
    for role, identity in identities.items():
        account, name = identity['user'].split(':', 1)
        users += f'user_{account}_{name} = {identity["key"]}{" .admin" if role == ADMIN_ROLE else ""}\n'
    config, count = TEMPAUTH_USERS.subn(lambda match: match.group(1) + users, base)
    if count != 1:
        raise RuntimeError('the pinned Swift image has no tempauth user block to replace')
    return config


def enable_tls(base):
    """`base` with the proxy serving HTTPS from the run's certificate."""
    config, count = re.subn(r'^\[DEFAULT\]\n', f'[DEFAULT]\ncert_file = {TLS_DIR}/server.crt\n'
                                               f'key_file = {TLS_DIR}/server.key\n', base, flags=re.M)
    if count != 1:
        raise RuntimeError('the pinned Swift proxy configuration has no [DEFAULT] section')
    return config


def proxy_config(identities):
    """The pinned image's proxy-server.conf with only this run's users, serving HTTPS."""
    base = subprocess.run(['docker', 'run', '--rm', '--entrypoint', 'cat', image(),
                           '/etc/swift/proxy-server.conf'], capture_output=True, text=True, check=True).stdout
    return enable_tls(replace_users(base, identities))


def make_tls(folder):
    """A per-run CA and a server certificate for 127.0.0.1/localhost, signed by it. Returns
    (ca certificate, server folder). The CA key is removed once it has signed."""
    folder = Path(folder)
    server = folder / 'server'
    server.mkdir(mode=0o700)
    ca_key, ca_crt = folder / 'ca.key', folder / 'ca.crt'
    key, csr, crt = server / 'server.key', folder / 'server.csr', server / 'server.crt'
    extensions = folder / 'server.ext'
    extensions.write_text('basicConstraints = critical, CA:FALSE\nkeyUsage = critical, digitalSignature\n'
                          'extendedKeyUsage = serverAuth\nsubjectAltName = IP:127.0.0.1, DNS:localhost\n')

    def openssl(*args):
        subprocess.run(['openssl', *args], check=True, capture_output=True)
    try:
        openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                '-keyout', str(ca_key), '-out', str(ca_crt), '-days', '1', '-subj', '/CN=cirrus-s0219-run-ca',
                '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext', 'keyUsage=critical,keyCertSign')
        openssl('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                '-keyout', str(key), '-out', str(csr), '-subj', '/CN=127.0.0.1')
        openssl('x509', '-req', '-in', str(csr), '-CA', str(ca_crt), '-CAkey', str(ca_key), '-CAcreateserial',
                '-out', str(crt), '-days', '1', '-extfile', str(extensions))
    finally:
        for leftover in (ca_key, csr, extensions, folder / 'ca.srl'):
            leftover.unlink(missing_ok=True)
    os.chmod(key, 0o600)
    return ca_crt, server


def container_name():
    return f'cirrus-swift-check-{uuid.uuid4().hex[:12]}'


def start(run_dir, identities, port, name):
    """Start the throwaway Swift container `name` (the caller registers its removal first).
    Returns (auth_url, ca_file)."""
    # A root-only folder: the configuration holds every tempauth key of the run, and the
    # services, under their own UIDs, must not reach it.
    folder = Path(run_dir) / 'swift'
    folder.mkdir(mode=0o700)
    conf = folder / 'proxy-server.conf'
    conf.write_text(proxy_config(identities))
    conf.chmod(0o644)   # read by the container's swift user once copied in
    tls = folder / 'tls'
    tls.mkdir(mode=0o700)
    ca_file, server = make_tls(tls)
    # create, copy, start: the configuration reaches the container through the Docker API, so
    # this also works when the runner itself runs in a container next to the daemon.
    subprocess.run(['docker', 'create', '--rm', '--name', name, '--memory', '1g',
                    '--security-opt', 'no-new-privileges:true', '-p', f'127.0.0.1:{port}:8080', image()],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['docker', 'cp', str(conf), f'{name}:/etc/swift/proxy-server.conf'], check=True,
                   stdout=subprocess.DEVNULL)
    subprocess.run(['docker', 'cp', str(server), f'{name}:{TLS_DIR}'], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['docker', 'start', name], check=True, stdout=subprocess.DEVNULL)
    auth_url = f'https://127.0.0.1:{port}'
    opener = no_redirect_opener(tls_context(ca_file))
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        try:
            with opener.open(f'{auth_url}/healthcheck', timeout=2) as response:
                if response.status == 200:
                    return auth_url, ca_file
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError(f'the Swift container was not ready over HTTPS within {READY_SECONDS} s')


def _keystone_auth_url(auth_url):
    scheme, _, _ = endpoint(auth_url)
    if scheme != 'https' or not urllib.parse.urlsplit(auth_url).path.rstrip('/').endswith('/v3'):
        raise SwiftError('the Keystone auth URL must be HTTPS and end in /v3')
    return auth_url.rstrip('/')


def _keystone_login(auth_url, auth, what, *, context, timeout, redactor):
    """POST /v3/auth/tokens over verified HTTPS, no redirect. Returns (token, token document);
    the token is added to `redactor` before anything else is checked."""
    body = json.dumps({'auth': auth}, separators=(',', ':')).encode()
    request = urllib.request.Request(_keystone_auth_url(auth_url) + '/auth/tokens', data=body, method='POST',
                                     headers={'Content-Type': 'application/json'})
    try:
        with no_redirect_opener(context or tls_context(None)).open(request, timeout=timeout) as response:
            status, token = response.status, response.headers.get('X-Subject-Token')
            document = response.read(KEYSTONE_BODY_LIMIT + 1)
    except urllib.error.HTTPError as error:
        error.close()
        if 300 <= error.code < 400:
            raise SwiftError(f'Keystone redirected the request (HTTP {error.code}); redirects are refused') from None
        raise SwiftError(f'Keystone refused the {what} (HTTP {error.code})') from None
    if token and redactor is not None:
        redactor.add(token)
    if status != 201 or not token or len(document) > KEYSTONE_BODY_LIMIT:
        raise SwiftError(f'Keystone authentication failed (HTTP {status})')
    try:
        issued = json.loads(document)['token']
        if not isinstance(issued, dict) or not isinstance(issued['project']['id'], str) \
                or not isinstance(issued['methods'], list) \
                or not all(isinstance(entry['name'], str) for entry in issued['roles']):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise SwiftError('Keystone returned an unreadable token document') from None
    return token, issued


def keystone_token(credential, *, project_id, role=None, context=None, timeout=10, redactor=None):
    """A Keystone v3 token for an application credential, checked before it is used: HTTPS,
    no redirect, 201, scoped to `project_id`, issued for the application-credential method and,
    when `role` is given, carrying exactly that one role. Returns the token (added to `redactor`)."""
    if set(credential) != KEYSTONE_FIELDS or credential['auth_type'] != KEYSTONE_AUTH_TYPE:
        raise SwiftError('not a Keystone application credential')
    given = {field: credential[f'application_credential_{field}'] for field in ('id', 'secret')}
    auth = {'identity': {'methods': ['application_credential'], 'application_credential': given}}
    token, issued = _keystone_login(credential['auth_url'], auth, 'application credential', context=context,
                                    timeout=timeout, redactor=redactor)
    if issued['project']['id'] != project_id or issued['methods'] != ['application_credential']:
        raise SwiftError('the Keystone token is not an application-credential token for the expected project')
    if role is not None and [entry['name'] for entry in issued['roles']] != [role]:
        raise SwiftError(f'the Keystone token does not carry exactly the {role} role')
    return token


def teacher_token(credential, *, project_id, role, context=None, timeout=10, redactor=None):
    """The synthetic teacher's token, as a human teacher logs in (#37, 19 Dec decision): the
    password method for one Keystone user, scoped to the module's project. Checked: 201, the
    password method only (never an application credential, which stays a service identity),
    the same user, the expected project, and `role` among the token's roles (Keystone also
    lists the roles it implies). Returns the token (added to `redactor`)."""
    if set(credential) != TEACHER_FIELDS or credential['auth_type'] != TEACHER_AUTH_TYPE:
        raise SwiftError('not a Keystone password login for the synthetic teacher')
    user = {'id': credential['user_id'], 'password': credential['user_secret']}
    auth = {'identity': {'methods': ['password'], 'password': {'user': user}},
            'scope': {'project': {'id': project_id}}}
    token, issued = _keystone_login(credential['auth_url'], auth, 'teacher login', context=context,
                                    timeout=timeout, redactor=redactor)
    if issued['methods'] != ['password'] or 'application_credential' in issued:
        raise SwiftError('the teacher token was not issued for the password method alone')
    if not isinstance(issued.get('user'), dict) or issued['user'].get('id') != credential['user_id']:
        raise SwiftError('the teacher token belongs to another user')
    if issued['project']['id'] != project_id:
        raise SwiftError("the teacher token is not scoped to the module's project")
    if role not in [entry['name'] for entry in issued['roles']]:
        raise SwiftError(f'the teacher token does not carry the {role} role on the module\'s project')
    return token


class KeystoneSwiftClient(SwiftClient):
    """One Keystone application credential against the configured HTTPS storage URL. The token
    is checked by keystone_token; the storage URL never comes from the token's catalog."""

    def __init__(self, credential, *, storage_url, project_id, role, cafile, timeout=10, redactor=None):
        scheme, _, _ = endpoint(storage_url)
        if scheme != 'https' or not account_path(storage_url, project_id):
            raise SwiftError('the storage URL must be HTTPS and end in [/swift]/v1/AUTH_<project_id>')
        self.credential, self.project_id, self.role, self.timeout = credential, project_id, role, timeout
        self.auth_url = credential['auth_url'].rstrip('/')
        self.redact = redactor or Redactor()
        self.redact.add(credential.get('application_credential_secret'))
        self.context = tls_context(cafile)
        self.opener = no_redirect_opener(self.context)
        self.configured_url = storage_url.rstrip('/')
        self.token, self.storage_url = None, self.configured_url

    def authenticate(self):
        self.token = None
        self.token = keystone_token(self.credential, project_id=self.project_id, role=self.role,
                                    context=self.context, timeout=self.timeout, redactor=self.redact)
        self.storage_url = self.configured_url
        return self.storage_url
