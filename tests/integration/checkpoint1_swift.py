"""S02-19 checkpoint: a small Swift v1 client and the throwaway Swift container.

The client authenticates with Swift's v1 auth (tempauth: X-Auth-User/X-Auth-Key on
<auth_url>/auth/v1.0, answered with X-Auth-Token and X-Storage-Url). Both the pinned Swift
all-in-one container and the TEST STAND-IN object store answer it. It is the runner's own
probe and cleanup client, kept separate from the storage adapter the checkpoint checks.
Keystone application credentials for the DevStack acceptance run are added in phase C.

The throwaway container runs the pinned image (`images.swift-saio` in
infrastructure/versions.toml). For each run the runner generates:
- a random 32-hex account, so storage URLs look like `/v1/AUTH_<project_id>`;
- three tempauth users replacing the image's default test users: `uploader` (writes, through
  the container write ACL), `reader` (reads, through the read ACL) and `cleanup` (the account
  admin that creates the container and deletes the run's object);
- a CA and a server certificate for 127.0.0.1, so the proxy serves only HTTPS. The CA key is
  deleted as soon as the certificate is signed; clients verify against the CA certificate.
The container and everything generated are removed afterwards.
"""
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
ROLES = ('uploader', 'reader', 'cleanup')
ADMIN_ROLE = 'cleanup'
AUTH_TYPE = 'v1tempauth'   # never converted to or from Keystone application credentials
READY_SECONDS = 120
TLS_DIR = '/etc/swift/tls'
TEMPAUTH_USERS = re.compile(r'(\[filter:tempauth\]\nuse = egg:swift#tempauth\n)(?:user_[^\n]*\n)+')
ACCOUNT = re.compile(r'[0-9a-f]{32}')


class SwiftError(OSError):
    """A Swift request that failed at the HTTP level (other than the status asked about)."""


def tls_context(cafile):
    """Verify against `cafile` (hostname included), or the system store for None. TLS 1.2 is
    set explicitly: the default minimum depends on the platform's OpenSSL configuration (on
    GitHub's Ubuntu runner it is MINIMUM_SUPPORTED)."""
    context = ssl.create_default_context(cafile=cafile or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class SwiftClient:
    """One identity: {"user": "account:name", "key": ...} against a v1 auth endpoint."""

    def __init__(self, auth_url, identity, *, cafile=None, timeout=10):
        self.auth_url, self.identity, self.timeout = auth_url.rstrip('/'), identity, timeout
        self.context = tls_context(cafile) if self.auth_url.startswith('https:') else None
        self.token = self.storage_url = None

    @classmethod
    def from_file(cls, path, *, cafile=None):
        """A credential file the runner wrote: {"auth_type": "v1tempauth", "auth_url", "user", "key"}."""
        credential = json.loads(Path(path).read_text(encoding='utf-8'))
        if credential.get('auth_type') != AUTH_TYPE:
            raise SwiftError(f'credential type {credential.get("auth_type")!r} is not supported here; '
                             'Keystone application credentials come in phase C')
        return cls(credential['auth_url'], credential, cafile=cafile)

    def _open(self, request):
        return urllib.request.urlopen(request, timeout=self.timeout, context=self.context)

    def authenticate(self):
        request = urllib.request.Request(f'{self.auth_url}/auth/v1.0', headers={
            'X-Auth-User': self.identity['user'], 'X-Auth-Key': self.identity['key']})
        try:
            with self._open(request) as response:
                self.token = response.headers['X-Auth-Token']
                self.storage_url = response.headers['X-Storage-Url'].rstrip('/')
        except urllib.error.HTTPError as error:
            raise SwiftError(f'authentication failed with HTTP {error.code}') from None
        if not self.token or not self.storage_url:
            raise SwiftError('authentication returned no token or storage URL')
        if not self.storage_url.startswith(self.auth_url.split('/auth', 1)[0] + '/'):
            raise SwiftError('the storage URL is not on the authenticated endpoint')
        return self.storage_url

    def request(self, method, container, object_id=None, *, data=None, headers=None, anonymous=False):
        """(status, headers, body). HTTP errors are returned, not raised; a 401 with a token
        authenticates again once."""
        if self.storage_url is None:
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
                if error.code == 401 and not anonymous and attempt == 1:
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


def start(run_dir, identities, port):
    """Start the throwaway Swift container. Returns (name, auth_url, ca_file)."""
    run_dir = Path(run_dir)
    conf = run_dir / 'proxy-server.conf'
    conf.write_text(proxy_config(identities))
    conf.chmod(0o644)   # read by the container's swift user; the run folder itself is owner-only
    tls = run_dir / 'tls'
    tls.mkdir(mode=0o700)
    ca_file, server = make_tls(tls)
    name = f'cirrus-swift-check-{uuid.uuid4().hex[:12]}'
    # create, copy, start: the configuration reaches the container through the Docker API, so
    # this also works when the runner itself runs in a container next to the daemon.
    subprocess.run(['docker', 'create', '--rm', '--name', name, '--memory', '1g',
                    '--security-opt', 'no-new-privileges:true', '-p', f'127.0.0.1:{port}:8080', image()],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        subprocess.run(['docker', 'cp', str(conf), f'{name}:/etc/swift/proxy-server.conf'], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(['docker', 'cp', str(server), f'{name}:{TLS_DIR}'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['docker', 'start', name], check=True, stdout=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        stop(name)
        raise
    auth_url = f'https://127.0.0.1:{port}'
    context = tls_context(ca_file)
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f'{auth_url}/healthcheck', timeout=2, context=context) as response:
                if response.status == 200:
                    return name, auth_url, ca_file
        except OSError:
            pass
        time.sleep(1)
    stop(name)
    raise RuntimeError(f'the Swift container was not ready over HTTPS within {READY_SECONDS} s')


def stop(name):
    subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running(name):
    result = subprocess.run(['docker', 'ps', '-q', '--filter', f'name=^{name}$'], capture_output=True, text=True)
    return bool(result.stdout.strip())
