"""S02-19 phase C: the DevStack evidence run's credential intake and preflight.

The credentials are delivered outside GitHub (#148) into one folder on the powerful PC, given
to the runner with `--credentials DIR`:

    endpoint.json   {"auth_url": "https://<host>/.../v3",
                     "storage_url": "https://<host>[:<port>][/swift]/v1/AUTH_<project_id>",
                     "project_id": "<32 hex>",
                     "plain_http": ["http://<host>[:80|:5000|:8080][/<API path>]", ...]}
                    plain-HTTP URLs on the same hosts (port 80 on each), whose connection must be
                    refused
    ca.pem          the CA that verifies both HTTPS endpoints
    uploader.json   one Keystone application credential per role, each
    reader.json       {"auth_type": "v3applicationcredential", "auth_url",
    cleanup.json       "application_credential_id", "application_credential_secret"}
    teacher.json    the synthetic teacher's own Keystone user, who logs in like a human:
                      {"auth_type": "v3password", "auth_url", "user_id", "user_secret"}

An application-credential token is a service identity and never a human teacher (#37, 19 Dec
decision), so the teacher is the only password login. The uploader's token-validation
credential is not in this folder: it comes in a second folder (--validator DIR) that holds
exactly validator.json, the application credential the uploader's Keystone validator uses
(#168), so the runner's six files stay six.

Root reads them, so each folder and every file are checked on what is actually opened: the
folder owned by root or the account that ran sudo, nobody else may enter it; each file regular,
one hard link, owned like the folder, mode 0400 or 0600, small, never through a link. Nothing
else may be in a folder. No value is ever printed or recorded.

Before anything starts, the preflight shows what #148 asks of the endpoints and credentials:
plain HTTP refused; Keystone verified over HTTPS with the delivered CA only, refused without it
and under a name outside the certificate; each role's token scoped and carrying its one role;
the access matrix below on throwaway objects in the checkpoint container; then the teacher's
password login scoped to the module's project with the module role, and the validation
credential: its own token (service project, exactly the service role), able to validate the
teacher's token with GET, and refused by Swift and by the Keystone user list.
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
VALIDATOR_FILES = {'validator.json'}
USER_ID = re.compile(r'[0-9a-f]{32}')
# Keystone's role for validating another identity's token with GET /v3/auth/tokens
# (identity:validate_token); the validation credential carries it and nothing else.
VALIDATOR_ROLE = 'service'
FILE_LIMIT = 16 * 1024
CA_LIMIT = 64 * 1024
PROJECT = re.compile(r'[0-9a-f]{32}')
CREDENTIAL_VALUE_SHAPE = re.compile(r'[\x21-\x7e]{8,512}')    # printable, no spaces; never echoed
CREDENTIAL_ID = re.compile(r'[0-9a-f]{32}')
PLAIN_HTTP_LIMIT = 8
# Plain-HTTP probes go only to reviewed ports: 80 (Apache, which serves DevStack's /identity and
# /swift), 5000 (Keystone's historical port) and 8080 (the Swift proxy's own port). Every endpoint
# host must be probed on port 80, so a closed unrelated port can never stand in for the listener
# that actually serves the API.
PLAIN_HTTP_REQUIRED_PORT = 80
PLAIN_HTTP_PORTS = frozenset({80, 5000, 8080})
WRONG_NAME = 'cirrus-s0219-wrong-name.invalid'
PROBE_BYTES = b's0219 preflight object: synthetic, deleted by the run\n'


class DeliveryError(ValueError):
    """The delivered folder or one of its files is unsafe or malformed (values never shown)."""


class Delivery:
    """What the folder holds, checked. `credentials` maps uploader/reader/cleanup to their
    application-credential documents and teacher to the teacher's password login; `ca_file` is
    the delivered CA's path."""

    def __init__(self, endpoint, credentials, ca_file):
        self.auth_url = endpoint['auth_url'].rstrip('/')
        self.storage_url = endpoint['storage_url'].rstrip('/')
        self.project_id = endpoint['project_id']
        self.plain_http = list(endpoint['plain_http'])
        self.credentials, self.ca_file = credentials, ca_file

    def secrets(self):
        return [c.get('application_credential_secret') or c['user_secret'] for c in self.credentials.values()]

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
    if _https(document['auth_url'], 'auth_url') not in ('/v3', '/identity/v3'):
        raise DeliveryError('auth_url must use /v3 or /identity/v3')
    _https(document['storage_url'], 'storage_url')
    if not swift.account_path(document['storage_url'], project):
        raise DeliveryError('storage_url must end in /v1/AUTH_<project_id> or /swift/v1/AUTH_<project_id>')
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
    hosts = {urllib.parse.urlsplit(document[key]).hostname for key in ('auth_url', 'storage_url')}
    paths = plain_http_paths(document)
    for url in plain:
        parts = urllib.parse.urlsplit(url)
        if parts.hostname not in hosts or parts.path.rstrip('/') not in paths:
            raise DeliveryError('plain_http entries must be on the auth_url or storage_url host, at the root '
                                'or an API path (' + ', '.join(sorted(p or '/' for p in paths)) + ')')
        if (parts.port or 80) not in PLAIN_HTTP_PORTS:
            raise DeliveryError('plain_http ports must be one of '
                                + ', '.join(str(port) for port in sorted(PLAIN_HTTP_PORTS)))
    if len(set(plain)) != len(plain):
        raise DeliveryError('plain_http entries must not repeat')
    probed = {urllib.parse.urlsplit(url).hostname for url in plain
              if (urllib.parse.urlsplit(url).port or 80) == PLAIN_HTTP_REQUIRED_PORT}
    if hosts - probed:
        raise DeliveryError(f'plain_http must probe port {PLAIN_HTTP_REQUIRED_PORT} on every host of '
                            'auth_url and storage_url')
    return document


def plain_http_paths(document):
    """The paths a plain_http probe may use: the root, the auth_url path, and the storage API
    root and account path (with the storage URL's own prefix)."""
    auth = urllib.parse.urlsplit(document['auth_url']).path.rstrip('/')
    storage = urllib.parse.urlsplit(document['storage_url']).path.rstrip('/')
    return {'', auth, storage.rsplit('/AUTH_', 1)[0], storage}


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


def check_teacher(document, auth_url):
    if not isinstance(document, dict) or set(document) != swift.TEACHER_FIELDS \
            or document['auth_type'] != swift.TEACHER_AUTH_TYPE:
        raise DeliveryError('teacher.json must be exactly a v3password document (auth_type, auth_url, user_id, '
                            'user_secret); an application credential cannot be a human teacher')
    if not isinstance(document['auth_url'], str) or document['auth_url'].rstrip('/') != auth_url:
        raise DeliveryError('teacher.json: auth_url must be the one in endpoint.json')
    if not isinstance(document['user_id'], str) or not USER_ID.fullmatch(document['user_id']):
        raise DeliveryError('teacher.json: user_id must be 32 lowercase hex characters')
    if not isinstance(document['user_secret'], str) or not CREDENTIAL_VALUE_SHAPE.fullmatch(document['user_secret']):
        raise DeliveryError('teacher.json: user_secret has an unexpected shape')
    return document


def _open_folder(folder, trusted_owner, files, what):
    """(fd, owner) for a delivered folder holding exactly `files`; the caller closes fd."""
    try:
        folder_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise DeliveryError(f'the {what} folder is missing, not a folder, or a link') from None
    try:
        info = os.fstat(folder_fd)
        if info.st_uid not in (0, trusted_owner) or stat.S_IMODE(info.st_mode) & 0o077:
            raise DeliveryError(f'the {what} folder must be owned by root or the sudo account, '
                                'with no group or other access (0700)')
        if set(os.listdir(folder_fd)) != files:
            raise DeliveryError(f'the {what} folder must hold exactly {sorted(files)}')
    except BaseException:
        os.close(folder_fd)
        raise
    return folder_fd, info.st_uid


def read_delivery(folder, trusted_owner):
    """Check and read the delivered folder. `trusted_owner` is the UID that ran sudo (or root's 0)."""
    folder_fd, owner = _open_folder(folder, trusted_owner, FILES, 'credentials')
    try:
        endpoint_doc = check_endpoint(_json(_read(folder_fd, 'endpoint.json', owner, FILE_LIMIT), 'endpoint.json'))
        auth_url = endpoint_doc['auth_url'].rstrip('/')
        ca = _read(folder_fd, 'ca.pem', owner, CA_LIMIT)
        if not ca.startswith(b'-----BEGIN CERTIFICATE-----') or b'PRIVATE KEY' in ca:
            raise DeliveryError('ca.pem must hold certificates only, never a key')
        credentials = {}
        for role in ROLES:
            name = f'{role}.json'
            credentials[role] = check_credential(name, _json(_read(folder_fd, name, owner, FILE_LIMIT), name), auth_url)
        credentials['teacher'] = check_teacher(
            _json(_read(folder_fd, 'teacher.json', owner, FILE_LIMIT), 'teacher.json'), auth_url)
    finally:
        os.close(folder_fd)
    ids = [credentials[role]['application_credential_id'] for role in ROLES]
    found = [credentials[role]['application_credential_secret'] for role in ROLES] + [credentials['teacher']['user_secret']]
    if len(set(ids)) != len(ids) or len(set(found)) != len(found):
        raise DeliveryError('each role needs its own application credential (no ID or secret reused)')
    return Delivery(endpoint_doc, credentials, Path(folder) / 'ca.pem')


def read_validator(folder, trusted_owner, delivery):
    """The uploader's token-validation credential, from its own folder (exactly validator.json):
    an application credential for the same Keystone, its ID and secret used nowhere else."""
    folder_fd, owner = _open_folder(folder, trusted_owner, VALIDATOR_FILES, 'validator')
    try:
        document = check_credential('validator.json', _json(_read(folder_fd, 'validator.json', owner, FILE_LIMIT),
                                                            'validator.json'), delivery.auth_url)
    finally:
        os.close(folder_fd)
    if document['application_credential_id'] in [c.get('application_credential_id') for c in delivery.credentials.values()] \
            or document['application_credential_secret'] in delivery.secrets():
        raise DeliveryError('the validation credential must be its own (no ID or secret shared with the six files)')
    return document


def _json(data, name):
    try:
        return json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise DeliveryError(f'{name} is not valid JSON') from None


# ------------------------------------------------------------------ preflight: endpoints

def plain_http_refused(url, timeout=5):
    """What a plain-HTTP request to url met. Only 'refused' (the TCP connection was refused:
    nothing listens there) passes. Any HTTP answer, 403 included, is 'answered HTTP <status>';
    the other failures are 'timeout', 'name not resolved' or 'unreachable', and fail too, so a
    wrong or dead URL never counts as evidence."""
    try:
        with swift.no_redirect_opener().open(url, timeout=timeout) as response:
            return f'answered HTTP {response.status}'
    except urllib.error.HTTPError as error:
        error.close()
        return f'answered HTTP {error.code}'
    except (urllib.error.URLError, OSError) as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if isinstance(reason, ConnectionRefusedError):
            return 'refused'
        if isinstance(reason, socket.gaierror):
            return 'name not resolved'
        if isinstance(reason, TimeoutError):
            return 'timeout'
        return 'unreachable'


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
    results['plain_http'] = 'refused' if all(a == 'refused' for a in answers) else 'FAILED'
    results['plain_http_outcomes'] = answers   # in endpoint.json order; no URL is recorded
    if results['plain_http'] != 'refused':
        others = ', '.join(sorted({a for a in answers if a != 'refused'}))
        problems.append(f'{answers.count("refused")} of {len(answers)} plain-HTTP URLs refused the connection; '
                        f'all must be (got {others}). An HTTP answer, 403 included, is not a refusal')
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
            problems.append(f'{name}: TLS must be refused without the delivered CA ({without_ca}); a private CA is '
                            'expected, kept out of the system trust store (give it to the openstack CLI with OS_CACERT)')
        if wrong_name != 'certificate refused':
            problems.append(f'{name}: TLS must be refused under a name outside the certificate ({wrong_name})')
    return results, problems


# ------------------------------------------------------------------ preflight: access matrix

# How DevStack Swift limits each credential. access_rules (the evidence setting): Keystone
# application-credential access rules per role (ACCESS_RULES), which need `service_type =
# object-store` in Swift's authtoken section. acl: container ACLs only, where a write ACL also
# allows DELETE, so the uploader's DELETE and the cleanup PUT cannot be refused; both are then
# recorded as known gaps, and an evidence run refuses this setting.
#
# A refusal is 401 or 403, and the status alone does not say why: a 401 is also what an
# expired or invalid token gets, which would make a forbidden operation look denied. So every
# refusal is followed by a control, an allowed HEAD of the probe object with the same
# credential and the same token (no new login in between); the refusal counts only if the
# control succeeds. The record keeps the status codes as they came, without naming a cause.
ENFORCEMENT = ('access_rules', 'acl')
ACCESS_RULES = {'uploader': ('PUT', 'GET', 'HEAD'), 'reader': ('GET', 'HEAD'), 'cleanup': ('HEAD', 'DELETE')}
REFUSED = frozenset({401, 403})
CONTROL = ('HEAD', 200)


def matrix_steps(container, other, a, b, enforcement):
    """(name, role, method, container, object, expected statuses, gap statuses). Statuses in
    `gap` pass but are recorded as known gaps (acl only). The object is written, read, refused
    to the others, offered to the uploader's DELETE, then deleted by cleanup."""
    acl = enforcement == 'acl'
    return [
        ('uploader writes', 'uploader', 'PUT', container, a, {201}, set()),
        ('reader reads', 'reader', 'GET', container, a, {200}, set()),
        ('anonymous read refused', None, 'GET', container, a, {401}, set()),
        ('reader write refused', 'reader', 'PUT', container, b, REFUSED, set()),
        ('reader delete refused', 'reader', 'DELETE', container, a, REFUSED, set()),
        ('cleanup write refused', 'cleanup', 'PUT', container, b, REFUSED, {201} if acl else set()),
        ('uploader other container refused', 'uploader', 'HEAD', other, None, REFUSED, set()),
        ('reader other container refused', 'reader', 'HEAD', other, None, REFUSED, set()),
        ('cleanup other container refused', 'cleanup', 'HEAD', other, None, REFUSED, set()),
        ('uploader delete refused', 'uploader', 'DELETE', container, a, REFUSED, {204} if acl else set()),
        ('cleanup deletes', 'cleanup', 'DELETE', container, a, {204, 404}, set()),
        ('object gone', 'cleanup', 'HEAD', container, a, {404}, set()),
        ('second object gone', 'cleanup', 'DELETE', container, b, {204, 404}, set()),
    ]


def run_matrix(clients, container, run_id, enforcement='access_rules'):
    """Run the access matrix with `clients` (role -> client). Returns (statuses, controls,
    gaps, problems): `controls` maps each refused step to its control's status. A 404 on the
    other container means the role can see the whole account."""
    if enforcement not in ENFORCEMENT:
        raise ValueError(f'enforcement must be one of {ENFORCEMENT}')
    a, b = preflight_objects(run_id)
    other = f'cirrus-s0219-preflight-other-{run_id}'
    statuses, controls, gaps, problems = {}, {}, [], []
    for name, role, method, where, object_id, expected, gap in matrix_steps(container, other, a, b, enforcement):
        client = clients[role or 'reader']
        data = PROBE_BYTES if method == 'PUT' else None
        headers = {'If-None-Match': '*', 'Content-Type': 'text/plain'} if method == 'PUT' else None
        status, _, body = client.request(method, where, object_id, data=data, headers=headers,
                                         anonymous=role is None, reauthenticate=False)
        statuses[name] = status
        if status in gap:
            gaps.append(f'{name}: allowed (HTTP {status}); container ACLs cannot refuse it, access rules can')
        elif status not in expected:
            problems.append(f'access matrix: {name}: HTTP {status}, expected {sorted(expected)}')
        elif name == 'reader reads' and body != PROBE_BYTES:
            problems.append('access matrix: reader read different bytes than the uploader wrote')
        if expected is REFUSED and status in REFUSED:
            method, wanted = CONTROL
            controls[name], _, _ = client.request(method, container, a, reauthenticate=False)
            if controls[name] != wanted:
                problems.append(f'access matrix: {name}: refused (HTTP {status}), but the same token was then '
                                f'refused an allowed {method} (HTTP {controls[name]}, expected {wanted}); the '
                                'token may be expired or invalid, so the refusal is not evidence')
    return statuses, controls, gaps, problems


def preflight_objects(run_id):
    return [f's0219-preflight-{run_id}-a', f's0219-preflight-{run_id}-b']


# ------------------------------------------------------------------ preflight: token validation

def _call(url, method, headers, context, timeout=10):
    """(status, body) for one request over verified HTTPS; a redirect is not followed."""
    request = urllib.request.Request(url, method=method, headers=headers)
    try:
        with swift.no_redirect_opener(context).open(request, timeout=timeout) as response:
            return response.status, response.read(swift.KEYSTONE_BODY_LIMIT + 1)
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, b''
    except (OSError, urllib.error.URLError, ValueError):
        return 0, b''  # unavailable; only sanitized status is recorded


def check_validator(delivery, validator, service_project_id, bearer, redactor):
    """What the uploader's Keystone validator (#168) relies on, shown before the run: the
    validation credential's own token (service project, application-credential method, exactly
    the service role); GET /v3/auth/tokens with it validates the teacher's token (the deployed
    identity:validate_token policy allows it; HEAD is never used); and that token is refused by
    Swift and by the Keystone user list. Returns (results, problems); no value is recorded."""
    context = swift.tls_context(str(delivery.ca_file))
    results, problems = {}, []
    try:
        service_bearer = swift.keystone_token(validator, project_id=service_project_id, role=VALIDATOR_ROLE,
                                              context=context, redactor=redactor)
    except (swift.SwiftError, OSError) as error:
        results['token'] = 'FAILED'
        problems.append(f'validation credential: {redactor(str(error))}')
        return results, problems
    results['token'] = 'ok'
    status, body = _call(delivery.auth_url + '/auth/tokens', 'GET',
                         {'X-Auth-Token': service_bearer, 'X-Subject-Token': bearer}, context)
    results['validates_teacher'] = status
    try:
        validated = json.loads(body)['token'] if status == 200 else None
        same = validated['user']['id'] == delivery.credentials['teacher']['user_id'] \
            and validated['methods'] == ['password'] and validated['project']['id'] == delivery.project_id
    except (ValueError, KeyError, TypeError):
        same = False
    if status != 200 or not same:
        problems.append(f'validation credential: GET /v3/auth/tokens did not validate the teacher token '
                        f'(HTTP {status}); the deployed policy must allow identity:validate_token for it')
    results['teacher_swift_refused'], _ = _call(delivery.storage_url, 'HEAD',
                                               {'X-Auth-Token': bearer}, context)
    if results['teacher_swift_refused'] not in REFUSED:
        problems.append('teacher must have no Swift account access; check operator_roles')
    if same:
        try:
            _check_teacher_grants(delivery, service_bearer, context)
            results['group_grants'] = 'ok'
        except (ValueError, DeliveryError, KeyError, TypeError):
            results['group_grants'] = 'FAILED'
            problems.append('validation credential: current teacher group/project grant reads failed')
    else:
        results['group_grants'] = 'FAILED'
    for name, url, method in (('swift_refused', delivery.storage_url, 'HEAD'),
                              ('user_list_refused', delivery.auth_url + '/users', 'GET')):
        results[name], _ = _call(url, method, {'X-Auth-Token': service_bearer}, context)
        if results[name] not in REFUSED:
            problems.append(f'validation credential: {name.replace("_", " ")} expected 401 or 403, '
                            f'got HTTP {results[name]}; it must not reach storage or list users')
    return results, problems


def _grant_collection(url, key, bearer, context):
    status, body = _call(url, 'GET', {'X-Auth-Token': bearer}, context)
    if status != 200 or len(body) > swift.KEYSTONE_BODY_LIMIT:
        raise ValueError('grant read failed')
    data = json.loads(body.decode('utf-8'), object_pairs_hook=_unique_grant_fields)
    if (not isinstance(data, dict) or not isinstance(data.get(key), list)
            or not isinstance(data.get('links'), dict) or data['links'].get('next') is not None
            or len(data[key]) > 64):
        raise ValueError('incomplete grants')
    values = {}
    for item in data[key]:
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                or not USER_ID.fullmatch(item['id']) or item['id'] in values):
            raise ValueError('ambiguous grants')
        values[item['id']] = item
    return values


def _check_teacher_grants(delivery, bearer, context):
    subject = delivery.credentials['teacher']['user_id']
    url = delivery.auth_url + f'/users/{subject}/groups'
    groups = _grant_collection(url, 'groups', bearer, context)
    allowed = False
    for group in groups:
        roles = _grant_collection(delivery.auth_url +
                                 f'/projects/{delivery.project_id}/groups/{group}/roles',
                                 'roles', bearer, context)
        if any(role.get('name') == 'teacher' for role in roles.values()):
            allowed = True
    if not allowed or set(groups) != set(_grant_collection(url, 'groups', bearer, context)):
        raise ValueError('teacher group grant missing or changed')


def _unique_grant_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate grant field')
        result[key] = value
    return result
