"""S02-19 checkpoint: a small Swift v1 client and the throwaway Swift container.

The client authenticates with Swift's v1 auth (tempauth: X-Auth-User/X-Auth-Key on
<auth_url>/auth/v1.0, answered with X-Auth-Token and X-Storage-Url). Both the pinned Swift
all-in-one container and the TEST STAND-IN object store answer it. Keystone authentication
for the DevStack acceptance run is added in phase C, with R2's endpoint details.

The throwaway container runs the pinned image (`images.swift-saio` in
infrastructure/versions.toml) with a proxy configuration whose tempauth users are generated
for the run, so none of the image's default test passwords are used. It is removed afterwards.
"""
import re
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = 's0219'
READY_SECONDS = 120
TEMPAUTH_USERS = re.compile(r'(\[filter:tempauth\]\nuse = egg:swift#tempauth\n)(?:user_[^\n]*\n)+')


class SwiftError(OSError):
    """A Swift request that failed at the HTTP level (other than the status asked about)."""


class SwiftClient:
    """One identity: {"user": "account:name", "key": ...} against a v1 auth endpoint."""

    def __init__(self, auth_url, identity, *, timeout=10):
        self.auth_url, self.identity, self.timeout = auth_url.rstrip('/'), identity, timeout
        self.token = self.storage_url = None

    def authenticate(self):
        request = urllib.request.Request(f'{self.auth_url}/auth/v1.0', headers={
            'X-Auth-User': self.identity['user'], 'X-Auth-Key': self.identity['key']})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                self.token = response.headers['X-Auth-Token']
                self.storage_url = response.headers['X-Storage-Url'].rstrip('/')
        except urllib.error.HTTPError as error:
            raise SwiftError(f'authentication failed with HTTP {error.code}') from None
        if not self.token or not self.storage_url:
            raise SwiftError('authentication returned no token or storage URL')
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
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as error:
                if error.code == 401 and not anonymous and attempt == 1:
                    self.authenticate()
                    continue
                return error.code, dict(error.headers), b''
        raise AssertionError('unreachable')


def ensure_container(owner, container, readers):
    """Create (or update) the private container with read access for `readers` only."""
    status, _, _ = owner.request('PUT', container, headers={'X-Container-Read': ','.join(readers)})
    if status not in (201, 202, 204):
        raise SwiftError(f'container {container} could not be created (HTTP {status})')


def image():
    pins = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return pins['images']['swift-saio']['target']


def replace_users(base, identities):
    """`base` with its tempauth users replaced by this run's: the uploader is the account
    admin, the others plain users. The image's default test users are all removed."""
    users = ''.join(f'user_{ACCOUNT}_{role} = {identity["key"]}{" .admin" if role == "uploader" else ""}\n'
                    for role, identity in identities.items())
    config, count = TEMPAUTH_USERS.subn(lambda match: match.group(1) + users, base)
    if count != 1:
        raise RuntimeError('the pinned Swift image has no tempauth user block to replace')
    return config


def proxy_config(identities):
    """The pinned image's proxy-server.conf with only this run's tempauth users."""
    base = subprocess.run(['docker', 'run', '--rm', '--entrypoint', 'cat', image(),
                           '/etc/swift/proxy-server.conf'], capture_output=True, text=True, check=True).stdout
    return replace_users(base, identities)


def make_identities(new_key):
    return {role: {'user': f'{ACCOUNT}:{role}', 'key': new_key()} for role in ('uploader', 'worker', 'reader')}


def start(run_dir, identities, port):
    """Start the throwaway Swift container. Returns (name, auth_url)."""
    conf = Path(run_dir) / 'proxy-server.conf'
    conf.write_text(proxy_config(identities))
    conf.chmod(0o644)   # read by the container's swift user; the run folder itself is owner-only
    name = f'cirrus-swift-check-{uuid.uuid4().hex[:12]}'
    # create, copy, start: the configuration reaches the container through the Docker API, so
    # this also works when the runner itself runs in a container next to the daemon.
    subprocess.run(['docker', 'create', '--rm', '--name', name, '--memory', '1g',
                    '--security-opt', 'no-new-privileges:true', '-p', f'127.0.0.1:{port}:8080', image()],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        subprocess.run(['docker', 'cp', str(conf), f'{name}:/etc/swift/proxy-server.conf'], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(['docker', 'start', name], check=True, stdout=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        stop(name)
        raise
    auth_url = f'http://127.0.0.1:{port}'
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f'{auth_url}/healthcheck', timeout=2) as response:
                if response.status == 200:
                    return name, auth_url
        except OSError:
            pass
        time.sleep(1)
    stop(name)
    raise RuntimeError(f'the Swift container was not ready within {READY_SECONDS} s')


def stop(name):
    subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running(name):
    result = subprocess.run(['docker', 'ps', '-q', '--filter', f'name=^{name}$'], capture_output=True, text=True)
    return bool(result.stdout.strip())
