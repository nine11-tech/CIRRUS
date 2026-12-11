"""S02-19 phase C: the DevStack evidence run's credential intake and preflight.

The credentials are delivered outside GitHub (#148) into one folder on the powerful PC, given
to the runner with `--credentials DIR`:

    endpoint.json   {"auth_url": "https://<host>/.../v3",
                     "storage_url": "https://<host>:<port>/v1/AUTH_<project_id>",
                     "project_id": "<32 hex>",
                     "plain_http": ["http://<host>:5000", ...]}   URLs that must refuse plain HTTP
    ca.pem          the CA that verifies both HTTPS endpoints
    uploader.json   one Keystone application credential per role, each
    reader.json       {"auth_type": "v3applicationcredential", "auth_url",
    cleanup.json       "application_credential_id", "application_credential_secret"}
    teacher.json    the synthetic teacher whose token the runner uploads with

Root reads it, so the folder and every file are checked on what is actually opened: the folder
owned by root or the account that ran sudo, nobody else may enter it; each file regular, one
hard link, owned like the folder, mode 0400 or 0600, small, never through a link. Nothing else
may be in the folder. No value is ever printed or recorded.

Before anything starts, the preflight shows what #148 asks of the endpoints and credentials:
plain HTTP refused; Keystone verified over HTTPS with the delivered CA only, refused without it
and under a name outside the certificate; each role's token scoped and carrying its one role;
and the access matrix below on throwaway objects in the checkpoint container.
"""
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import urllib.error
import urllib.parse
import urllib.request

import checkpoint1_swift as swift

ROLES = ('uploader', 'reader', 'cleanup')
FILES = {'endpoint.json', 'ca.pem', 'teacher.json', *(f'{role}.json' for role in ROLES)}
FILE_LIMIT = 16 * 1024
CA_LIMIT = 64 * 1024
PROJECT = re.compile(r'[0-9a-f]{32}')
CREDENTIAL_VALUE_SHAPE = re.compile(r'[\x21-\x7e]{8,512}')    # printable, no spaces; never echoed
CREDENTIAL_ID = re.compile(r'[0-9a-f]{32}')
PLAIN_HTTP_LIMIT = 8
WRONG_NAME = 'cirrus-s0219-wrong-name.invalid'
PROBE_BYTES = b's0219 preflight object: synthetic, deleted by the run\n'


class DeliveryError(ValueError):
    """The delivered folder or one of its files is unsafe or malformed (values never shown)."""


class Delivery:
    """What the folder holds, checked. `credentials` maps uploader/reader/cleanup/teacher to the
    application-credential document; `ca_file` is the delivered CA's path."""

    def __init__(self, endpoint, credentials, ca_file):
        self.auth_url = endpoint['auth_url'].rstrip('/')
        self.storage_url = endpoint['storage_url'].rstrip('/')
        self.project_id = endpoint['project_id']
        self.plain_http = list(endpoint['plain_http'])
        self.credentials, self.ca_file = credentials, ca_file

    def secrets(self):
        return [c['application_credential_secret'] for c in self.credentials.values()]

    def hosts(self):
        return sorted({urllib.parse.urlsplit(url).hostname for url in (self.auth_url, self.storage_url, *self.plain_http)})


def _read(folder_fd, name, owner, limit):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
    except OSError:
        raise DeliveryError(f'{name} is missing or is a link') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DeliveryError(f'{name} must be a regular file with one link')
        if info.st_uid not in (0, owner) or stat.S_IMODE(info.st_mode) not in (0o400, 0o600):
            raise DeliveryError(f'{name} must be owned like the folder, mode 0400 or 0600')
        if info.st_size > limit:
            raise DeliveryError(f'{name} is larger than {limit} bytes')
        data = os.read(fd, limit + 1)
        if len(data) != info.st_size:
            raise DeliveryError(f'{name} changed while it was read')
        return data
    finally:
        os.close(fd)


def _https(url, what):
    try:
        scheme, _, _ = swift.endpoint(url)
    except swift.SwiftError:
        raise DeliveryError(f'{what} must be a plain https URL') from None
    if scheme != 'https':
        raise DeliveryError(f'{what} must use HTTPS')
    return urllib.parse.urlsplit(url).path.rstrip('/')


def check_endpoint(document):
    if not isinstance(document, dict) or set(document) != {'auth_url', 'storage_url', 'project_id', 'plain_http'}:
        raise DeliveryError('endpoint.json must hold exactly auth_url, storage_url, project_id and plain_http')
    project = document['project_id']
    if not isinstance(project, str) or not PROJECT.fullmatch(project):
        raise DeliveryError('project_id must be 32 lowercase hex characters')
    if not _https(document['auth_url'], 'auth_url').endswith('/v3'):
        raise DeliveryError('auth_url must end in /v3')
    if _https(document['storage_url'], 'storage_url') != f'/v1/AUTH_{project}':
        raise DeliveryError('storage_url must end in /v1/AUTH_<project_id>')
    plain = document['plain_http']
    if not isinstance(plain, list) or not 1 <= len(plain) <= PLAIN_HTTP_LIMIT:
        raise DeliveryError(f'plain_http must list 1 to {PLAIN_HTTP_LIMIT} http:// URLs that must be refused')
    for url in plain:
        try:
            scheme, _, _ = swift.endpoint(url) if isinstance(url, str) else ('', None, None)
        except swift.SwiftError:
            scheme = ''
        if scheme != 'http':
            raise DeliveryError('plain_http entries must be http:// URLs')
    return document


def check_credential(name, document, auth_url):
    if not isinstance(document, dict) or set(document) != swift.KEYSTONE_FIELDS \
            or document['auth_type'] != swift.KEYSTONE_AUTH_TYPE:
        raise DeliveryError(f'{name} must be exactly a v3applicationcredential document')
    if not isinstance(document['auth_url'], str) or document['auth_url'].rstrip('/') != auth_url:
        raise DeliveryError(f'{name}: auth_url must be the one in endpoint.json')
    if not isinstance(document['application_credential_id'], str) \
            or not CREDENTIAL_ID.fullmatch(document['application_credential_id']):
        raise DeliveryError(f'{name}: application_credential_id must be 32 lowercase hex characters')
    if not isinstance(document['application_credential_secret'], str) \
            or not CREDENTIAL_VALUE_SHAPE.fullmatch(document['application_credential_secret']):
        raise DeliveryError(f'{name}: application_credential_secret has an unexpected shape')
    return document


def read_delivery(folder, trusted_owner):
    """Check and read the delivered folder. `trusted_owner` is the UID that ran sudo (or root's 0)."""
    try:
        folder_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise DeliveryError('the credentials folder is missing, not a folder, or a link') from None
    try:
        info = os.fstat(folder_fd)
        if info.st_uid not in (0, trusted_owner) or stat.S_IMODE(info.st_mode) & 0o077:
            raise DeliveryError('the credentials folder must be owned by root or the sudo account, '
                                'with no group or other access (0700)')
        names = set(os.listdir(folder_fd))
        if names != FILES:
            raise DeliveryError(f'the credentials folder must hold exactly {sorted(FILES)}')
        owner = info.st_uid
        endpoint_doc = check_endpoint(_json(_read(folder_fd, 'endpoint.json', owner, FILE_LIMIT), 'endpoint.json'))
        ca = _read(folder_fd, 'ca.pem', owner, CA_LIMIT)
        if not ca.startswith(b'-----BEGIN CERTIFICATE-----') or b'PRIVATE KEY' in ca:
            raise DeliveryError('ca.pem must hold certificates only, never a key')
        credentials = {}
        for role in (*ROLES, 'teacher'):
            name = f'{role}.json'
            credentials[role] = check_credential(name, _json(_read(folder_fd, name, owner, FILE_LIMIT), name),
                                                 endpoint_doc['auth_url'].rstrip('/'))
    finally:
        os.close(folder_fd)
    ids = [c['application_credential_id'] for c in credentials.values()]
    found = [c['application_credential_secret'] for c in credentials.values()]
    if len(set(ids)) != len(ids) or len(set(found)) != len(found):
        raise DeliveryError('each role needs its own application credential (no ID or secret reused)')
    return Delivery(endpoint_doc, credentials, Path(folder) / 'ca.pem')


def _json(data, name):
    try:
        return json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise DeliveryError(f'{name} is not valid JSON') from None


# ------------------------------------------------------------------ preflight: endpoints

def plain_http_refused(url, timeout=5):
    """'refused' when nothing answers plain HTTP there; otherwise the HTTP status it gave."""
    try:
        with swift.no_redirect_opener().open(url, timeout=timeout) as response:
            return f'answered HTTP {response.status}'
    except urllib.error.HTTPError as error:
        error.close()
        return f'answered HTTP {error.code}'
    except (urllib.error.URLError, OSError):
        return 'refused'


def tls_handshake(url, context, server_hostname=None, timeout=5):
    """'verified', 'certificate refused' or 'unreachable' for a TLS handshake to url's host."""
    _, host, port = swift.endpoint(url)
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=server_hostname or host):
                return 'verified'
    except ssl.SSLCertVerificationError:
        return 'certificate refused'
    except (OSError, ssl.SSLError):
        return 'unreachable'


def keystone_links_https(auth_url, context, timeout=5):
    """The Keystone v3 version document over verified HTTPS: 200, every link https."""
    try:
        with swift.no_redirect_opener(context).open(auth_url, timeout=timeout) as response:
            if response.status != 200:
                return False
            links = json.loads(response.read(64 * 1024))['version']['links']
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(links) and all(str(link.get('href', '')).startswith('https://') for link in links)


def check_endpoints(delivery):
    """Points 1-3 of the #148 checklist. Returns (results, problems)."""
    results, problems = {}, []
    answers = [plain_http_refused(url) for url in delivery.plain_http]
    results['plain_http'] = 'refused' if all(a == 'refused' for a in answers) else 'ANSWERED'
    if results['plain_http'] != 'refused':
        problems.append(f'{answers.count("refused")} of {len(answers)} plain-HTTP URLs refused; all must be')
    trusted = swift.tls_context(str(delivery.ca_file))
    results['keystone_https'] = 'ok' if keystone_links_https(delivery.auth_url, trusted) else 'FAILED'
    if results['keystone_https'] != 'ok':
        problems.append('Keystone did not answer 200 with https-only links over HTTPS verified by the delivered CA')
    for name, url in (('keystone', delivery.auth_url), ('swift', delivery.storage_url)):
        with_ca = tls_handshake(url, trusted)
        without_ca = tls_handshake(url, swift.tls_context(None))
        wrong_name = tls_handshake(url, trusted, server_hostname=WRONG_NAME)
        results[f'{name}_tls'] = {'delivered_ca': with_ca, 'system_store_only': without_ca,
                                  'wrong_name': wrong_name}
        if with_ca != 'verified':
            problems.append(f'{name}: TLS not verified with the delivered CA ({with_ca})')
        if without_ca != 'certificate refused':
            problems.append(f'{name}: TLS must be refused without the delivered CA ({without_ca})')
        if wrong_name != 'certificate refused':
            problems.append(f'{name}: TLS must be refused under a name outside the certificate ({wrong_name})')
    return results, problems


# ------------------------------------------------------------------ preflight: access matrix

def matrix_steps(container, other, a, b):
    """(name, role, method, container, object, expected statuses). Order matters: the object is
    written, read and refused to the others, then the uploader's DELETE is tried (a write ACL
    alone allows it: recorded, never hidden), then cleanup deletes it."""
    return [
        ('uploader writes', 'uploader', 'PUT', container, a, {201}),
        ('reader reads', 'reader', 'GET', container, a, {200}),
        ('anonymous read refused', None, 'GET', container, a, {401}),
        ('reader write refused', 'reader', 'PUT', container, b, {403}),
        ('reader delete refused', 'reader', 'DELETE', container, a, {403}),
        ('cleanup write refused', 'cleanup', 'PUT', container, b, {403}),
        ('uploader other container refused', 'uploader', 'HEAD', other, None, {403}),
        ('reader other container refused', 'reader', 'HEAD', other, None, {403}),
        ('cleanup other container refused', 'cleanup', 'HEAD', other, None, {403}),
        ('uploader delete', 'uploader', 'DELETE', container, a, {403, 204}),
        ('cleanup deletes', 'cleanup', 'DELETE', container, a, {204, 404}),
        ('object gone', 'cleanup', 'HEAD', container, a, {404}),
    ]


def run_matrix(clients, container, run_id):
    """Run the access matrix with `clients` (role -> client). Returns (results, problems,
    uploader_delete). A 404 on the other container means the role can see the whole account."""
    a, b = f's0219-preflight-{run_id}-a', f's0219-preflight-{run_id}-b'
    other = f'cirrus-s0219-preflight-other-{run_id}'
    results, problems, uploader_delete = {}, [], None
    for name, role, method, where, object_id, expected in matrix_steps(container, other, a, b):
        client = clients[role or 'reader']
        data = PROBE_BYTES if method == 'PUT' else None
        headers = {'If-None-Match': '*', 'Content-Type': 'text/plain'} if method == 'PUT' else None
        status, _, body = client.request(method, where, object_id, data=data, headers=headers,
                                         anonymous=role is None)
        results[name] = status
        if name == 'uploader delete':
            uploader_delete = 'denied' if status == 403 else 'ALLOWED (known gap: the write ACL allows DELETE)'
        if status not in expected:
            problems.append(f'access matrix: {name}: HTTP {status}, expected {sorted(expected)}')
        elif name == 'reader reads' and body != PROBE_BYTES:
            problems.append('access matrix: reader read different bytes than the uploader wrote')
    return results, problems, uploader_delete


def preflight_objects(run_id):
    return [f's0219-preflight-{run_id}-a', f's0219-preflight-{run_id}-b']
