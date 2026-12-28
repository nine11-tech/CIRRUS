"""S03-24 (#61): check a private input folder, then create every Secret and ConfigMap the release needs.

    python3 -B scripts/kubernetes/deploy_objects.py INPUT --valid-until TIME [--gateway-ip IP] [--namespace cirrus]   (dry run)
    python3 -B scripts/kubernetes/deploy_objects.py INPUT --valid-until TIME --gateway-ip IP --apply --context CONTEXT
        [--kubectl PATH]
    python3 -B scripts/kubernetes/deploy_objects.py --list

The objects come from the chart, never from a list kept here (objects()):
  - every {name, key} and {configMap, key} reference in charts/cirrus/values.yaml: the services'
    credentialFiles and configFiles, the PostgreSQL superuser Secret, the roles Job's logins and
    Kafka's keystore and CA;
    the top-level ha: block (S03-23's opt-in HA tier, off in the #61 release) is skipped: its
    objects are the operator's for the HA rehearsal (infrastructure/kubernetes/README.md);
  - the gateway's TLSStore Secret (gateway/tlsstore.yaml, a kubernetes.io/tls Secret) and the
    ConfigMaps its Keystone transport reads (gateway/middlewares.yaml).
tests/test_deploy_objects.py checks this list against the README's Secret table, and
make deploy-objects-check against every Secret and ConfigMap the rendered chart mounts.

INPUT holds one file per key, nothing else:

    INPUT/secret/<Secret name>/<key>          INPUT/configmap/<ConfigMap name>/<key>

INPUT and every folder in it is the operator's own, with no group or other access and no
symlink; every file is a regular file, mode 0600, owned by the operator, one link, at most 16384
bytes (the services' limit for private files). A missing or extra file stops the run. Each file is
then checked with the parsers the services use where they can run here:
  dsn                one line: a whole PostgreSQL DSN (host, dbname, user and password set; no
                     service, servicefile or passfile: the Students and Notifications rules; no hostaddr,
                     which libpq connects to instead of host) for
                     the login database/roles.py sets from this Secret (databaseRoles.logins), on
                     cirrus-postgres and the chart's database, with a 16-128 character password of
                     letters, digits, _ and - (roles.py LOGIN_KEY_SHAPE). With psycopg installed,
                     its conninfo parser and Notifications' require_whole_dsn must agree.
  password           cirrus-postgres: the same 16-128 character shape, no newline
  credential.json    services.auth.keystone._credential (a v3 application credential); no two
                     Secrets may hold the same application credential
  module-scopes.json services.auth.keystone._module_scopes
  service-identities.json  services.auth.keystone._service_identities, against those scopes
  keystore.pem       an unencrypted PKCS#8 key, then the broker certificate: the key matches it,
                     and it verifies against cirrus-kafka-ca for each name of kafka-cert.sh
  tls.crt, tls.key   the gateway pair: the key matches, and it verifies against cirrus-gateway-ca
                     (--gateway-ip also checks the address; --apply requires it, with no opt-out:
                     the gateway certificate is IP-only)
  ca.pem, ca.crt     PEM CA certificates only (one or more), each CA:TRUE
Every certificate in keystore.pem, tls.crt and the CA files must still be valid at --valid-until,
the end of the run window (ISO 8601 with an offset, e.g. 2027-01-16T00:00:00Z): openssl x509
-checkend. A certificate that would end during the run is refused now, not found on the day.
Nothing is created unless every check passes.

The dry run (default) prints, for each object, the kubectl command --apply runs and the object
with its keys but empty values (kubeconform-valid; make deploy-objects-check validates it).
--apply runs `kubectl create ... --dry-run=client -o json` and pipes that object into
`kubectl apply --server-side -f -`, so a rerun updates the object (server-side, so no
last-applied-configuration annotation holds a copy of the values). Values pass only through kubectl's own file
reads and that pipe: kubectl gets paths (--from-file=KEY=PATH, --cert, --key), never a literal;
nothing here prints a value, and kubectl's error text is shown only with every input value
removed. --apply needs --context, so the cluster is named, not taken from whatever is current,
and --gateway-ip, so the applied gateway pair is checked for the floating IP.
Needs Python 3.12+, OpenSSL 3 and, for --apply, kubectl. Exit 0 = done, 1 = a check failed,
2 = bad usage.
"""
import argparse
import ast
import base64
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402
from services.auth import keystone  # noqa: E402
from services.notifications.notifications import postgres as notifications_postgres  # noqa: E402

VALUES = ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml'
GATEWAY = ROOT / 'infrastructure/kubernetes/gateway'
STUDENTS_MAIN = ROOT / 'services/students/__main__.py'
KAFKA_CERT = ROOT / 'scripts/tls/kafka-cert.sh'
NAMESPACE = 'cirrus'
POSTGRES_SERVICE = 'cirrus-postgres'
KAFKA_CA, GATEWAY_CA = 'cirrus-kafka-ca', 'cirrus-gateway-ca'
MAX_BYTES = 16384
# Server-side apply: client-side apply would copy every value into the last-applied-configuration
# annotation, which kubectl describe shows.
FIELD_MANAGER = 'cirrus-deploy-objects'
TLS_KEYS = ('tls.crt', 'tls.key')
CA_KEYS = ('ca.pem', 'ca.crt')
PEM_BLOCK = re.compile(rb'-----BEGIN ([A-Z0-9 ]+)-----\r?\n[A-Za-z0-9+/=\r\n]+-----END \1-----\r?\n?')


class Problem(Exception):
    """A check failed. Its text names files and keys, never a value."""


# --- the objects, from the chart ----------------------------------------------------------

FLOW = re.compile(r'\{\s*(name|configMap):\s*([a-z0-9][a-z0-9.-]*)\s*,\s*key:\s*([A-Za-z0-9._-]+)\s*\}')
BLOCK_NAME = re.compile(r'^(\s*)(name|configMap):\s*([a-z0-9][a-z0-9.-]*)\s*$')
BLOCK_KEY = re.compile(r'^(\s*)key:\s*([A-Za-z0-9._-]+)\s*$')
LOGIN = re.compile(r'^[ ]+([a-z][a-z0-9_]*):\s*\{\s*name:\s*([a-z0-9-]+)\s*,\s*key:\s*([A-Za-z0-9._-]+)\s*\}', re.M)


def _strip_comment(line):
    return line.split(' #', 1)[0].rstrip() if not line.lstrip().startswith('#') else ''


def without_ha(text):
    """values.yaml without its top-level ha: block. S03-23's opt-in HA tier (off in the #61
    release) reads its own Secrets and ConfigMaps only when ha.enabled is true; this kit creates
    the release's objects, so it neither requires nor creates those."""
    return re.sub(r'(?m)^ha:\n(?:(?:[ #].*)?\n)*', '', text)


def values_references(text):
    """{(kind, name): {keys}} for every {name, key} (Secret) and {configMap, key} (ConfigMap)
    mapping in values.yaml, in flow or block style."""
    found = {}
    lines = [_strip_comment(line) for line in without_ha(text).splitlines()]
    for number, line in enumerate(lines):
        for field, name, key in FLOW.findall(line):
            found.setdefault(('ConfigMap' if field == 'configMap' else 'Secret', name), set()).add(key)
        block = BLOCK_NAME.match(line)
        if block:
            following = next((later for later in lines[number + 1:] if later.strip()), '')
            key = BLOCK_KEY.match(following)
            if key and key[1] == block[1]:
                kind = 'ConfigMap' if block[2] == 'configMap' else 'Secret'
                found.setdefault((kind, block[3]), set()).add(key[2])
    return found


def gateway_references(folder=GATEWAY):
    """The gateway's own objects: the TLSStore's kubernetes.io/tls Secret and the ConfigMaps it
    reads (JSON-style YAML)."""
    found = {}
    for path in sorted(folder.glob('*.yaml')):
        text = path.read_text(encoding='utf-8')
        for name in re.findall(r'"secretName":\s*"([a-z0-9-]+)"', text):
            found.setdefault(('Secret', name), set()).update(TLS_KEYS)
        for block in re.findall(r'\{[^{}]*"configMap":\s*"[a-z0-9-]+"[^{}]*\}', text):
            name = re.search(r'"configMap":\s*"([a-z0-9-]+)"', block)[1]
            key = re.search(r'"key":\s*"([A-Za-z0-9._-]+)"', block)
            found.setdefault(('ConfigMap', name), set()).add(key[1] if key else 'ca.crt')
    return found


def objects(values_text=None, gateway=GATEWAY):
    """{(kind, name): sorted keys}: every Secret and ConfigMap the release references."""
    merged = {}
    for source in (values_references(values_text if values_text is not None else VALUES.read_text(encoding='utf-8')),
                   gateway_references(gateway)):
        for ref, keys in source.items():
            merged.setdefault(ref, set()).update(keys)
    return {ref: sorted(keys) for ref, keys in sorted(merged.items())}


def secret_type(name, keys):
    return 'kubernetes.io/tls' if sorted(keys) == sorted(TLS_KEYS) else 'Opaque'


def role_logins(values_text=None):
    """{Secret name: login role} from databaseRoles.logins."""
    text = values_text if values_text is not None else VALUES.read_text(encoding='utf-8')
    block = re.search(r'^databaseRoles:\n((?:[ #].*\n|\n)*)', text, re.M)
    logins = re.search(r'^  logins:\n((?:    .*\n|\s*#.*\n|\n)*)', block[1], re.M) if block else None
    if not logins:
        raise Problem('values.yaml has no databaseRoles.logins')
    return {name: role for role, name, key in LOGIN.findall(logins[1]) if key == 'dsn'}


def postgres_database(values_text=None):
    text = values_text if values_text is not None else VALUES.read_text(encoding='utf-8')
    match = re.search(r'^postgres:\n(?:(?:  .*|\s*)\n)*?  database:\s*([a-z0-9_]+)\s*$', text, re.M)
    if not match:
        raise Problem('values.yaml has no postgres.database')
    return match[1]


def students_dsn_rules():
    """(required fields, forbidden keys) as services/students/__main__.py declares them, read
    without importing it (its imports need the service's dependencies)."""
    tree = ast.parse(STUDENTS_MAIN.read_text(encoding='utf-8'))
    found = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and len(node.targets) == 1
             and getattr(node.targets[0], 'id', None) in ('REQUIRED_DSN_FIELDS', 'FORBIDDEN_DSN_KEYS')}
    return tuple(found['REQUIRED_DSN_FIELDS']), tuple(found['FORBIDDEN_DSN_KEYS'])


# --- the input folder ---------------------------------------------------------------------

def folder_name(kind):
    return 'secret' if kind == 'Secret' else 'configmap'


def check_folder(path):
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise Problem(f'{path}: must be a folder, not a symlink')
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Problem(f'{path}: must be yours with no group or other access (chmod 700)')


def check_file(path):
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise Problem(f'{path}: is a symlink; give the file itself')
    if not stat.S_ISREG(info.st_mode):
        raise Problem(f'{path}: must be a regular file')
    if info.st_uid != os.geteuid():
        raise Problem(f'{path}: must be owned by you')
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise Problem(f'{path}: must be mode 0600 (chmod 600), is {stat.S_IMODE(info.st_mode):04o}')
    if info.st_nlink != 1:
        raise Problem(f'{path}: must have one link')
    if not 0 < info.st_size <= MAX_BYTES:
        raise Problem(f'{path}: must hold 1 to {MAX_BYTES} bytes')


def layout(root, wanted):
    """Every expected file present and checked, and nothing else in the folder."""
    try:
        check_folder(root)
    except Problem as problem:
        return [str(problem)]
    problems = []
    expected = {Path(folder_name(kind)) / name / key for (kind, name), keys in wanted.items() for key in keys}
    folders = {p.parent for p in expected} | {p.parent.parent for p in expected}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if relative in folders:
            try:
                check_folder(path)
            except Problem as problem:
                problems.append(str(problem))
        elif relative not in expected:
            problems.append(f'{path}: not a file the release uses; remove it')
    for relative in sorted(expected):
        path = root / relative
        if not os.path.lexists(path):
            problems.append(f'{path}: missing')
            continue
        try:
            check_file(path)
        except Problem as problem:
            problems.append(str(problem))
    return problems


# --- the contents -------------------------------------------------------------------------

def dsn_fields(dsn):
    """{field: value} of a libpq URI or key=value DSN (the field names matter here, values only
    for comparison; none is ever shown)."""
    if dsn.startswith(('postgresql://', 'postgres://')):
        parts = urlsplit(dsn)
        try:
            port = parts.port
        except ValueError:
            raise Problem('invalid port') from None
        fields = dict(parse_qsl(parts.query, keep_blank_values=True))
        fields.update({key: value for key, value in (
            ('host', unquote(parts.hostname or '')), ('dbname', unquote(parts.path.lstrip('/'))),
            ('user', unquote(parts.username or '')), ('password', unquote(parts.password or '')),
            ('port', str(port) if port else '')) if value})
        return fields
    try:
        return roles.conninfo_fields(dsn)
    except (roles.RoleError, ValueError):
        raise Problem('does not parse as key=value') from None


def check_dsn(path, login, database, namespace):
    raw = path.read_bytes().decode('utf-8', errors='strict')
    line = raw.strip()
    if not line or any(ord(c) < 32 for c in line):
        raise Problem(f'{path}: must hold exactly one DSN line')
    try:
        fields = dsn_fields(line)
        user, password = roles.dsn_login(line)
    except (Problem, roles.RoleError, ValueError) as error:
        raise Problem(f'{path}: not a PostgreSQL DSN ({error})' if isinstance(error, Problem)
                      else f'{path}: the DSN must name a user and a password') from None
    required, forbidden = students_dsn_rules()
    missing = [k for k in (*required, *notifications_postgres.REQUIRED_KEYS) if not fields.get(k)]
    if missing:
        raise Problem(f'{path}: the DSN must set {", ".join(sorted(set(missing)))}')
    given = sorted({k for k in (*forbidden, *notifications_postgres.FORBIDDEN_KEYS) if k in fields})
    if given:
        raise Problem(f'{path}: the DSN must not set {", ".join(given)}: nothing may complete it')
    if 'hostaddr' in fields:
        raise Problem(f'{path}: the DSN must not set hostaddr: libpq connects to it instead of host, '
                      f'so the destination would not be {POSTGRES_SERVICE}')
    if user != login:
        raise Problem(f'{path}: the DSN user must be {login}, the role database/roles.py sets from this Secret')
    if not roles.LOGIN_KEY_SHAPE.fullmatch(password):
        raise Problem(f'{path}: the password must be 16-128 letters, digits, _ or -')
    if fields['host'] not in (POSTGRES_SERVICE, f'{POSTGRES_SERVICE}.{namespace}.svc.cluster.local'):
        raise Problem(f'{path}: the DSN host must be {POSTGRES_SERVICE} (the chart\'s PostgreSQL Service)')
    if fields['dbname'] != database:
        raise Problem(f'{path}: the DSN dbname must be {database} (postgres.database)')
    if fields.get('port', '5432') != '5432':
        raise Problem(f'{path}: the DSN port must be 5432')
    try:  # the services' own parser, where it is installed
        from psycopg import ProgrammingError
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:
        return
    try:
        params = conninfo_to_dict(line)
        notifications_postgres.require_whole_dsn(params, {})
    except ProgrammingError:
        raise Problem(f'{path}: psycopg does not parse the DSN') from None
    except notifications_postgres.IncompleteDsn as error:
        raise Problem(f'{path}: {error}') from None
    if (params.get('user'), params.get('password'), params.get('host'), params.get('dbname')) != (
            user, password, fields['host'], fields['dbname']):
        raise Problem(f'{path}: psycopg reads the DSN differently from database/roles.py')


def check_password(path):
    data = path.read_bytes()
    if not roles.LOGIN_KEY_SHAPE.fullmatch(data.decode('ascii', errors='replace')):
        raise Problem(f'{path}: must be 16-128 letters, digits, _ or -, with no newline (write it with printf \'%s\')')


def pem_blocks(data):
    """[(label, DER)] of a file that holds PEM blocks and whitespace only."""
    blocks, rest = [], PEM_BLOCK.sub(b'', data)
    if rest.strip():
        raise ValueError('text outside PEM blocks')
    for match in PEM_BLOCK.finditer(data):
        body = b''.join(match[0].splitlines()[1:-1])
        blocks.append((match[1].decode(), base64.b64decode(body, validate=True)))
    return blocks


def openssl(*args, data=None):
    result = subprocess.run(['openssl', *map(str, args)], input=data, capture_output=True, check=False, timeout=60)
    return result.returncode, result.stdout


def check_lifetime(path, checkend):
    """Refuse a file holding a certificate that ends within checkend seconds (before the run window ends)."""
    try:
        certificates = [der for label, der in pem_blocks(path.read_bytes()) if label == 'CERTIFICATE']
    except (ValueError, base64.binascii.Error):
        return  # the file's own check names it
    for der in certificates:
        if openssl('x509', '-inform', 'DER', '-noout', '-checkend', checkend, data=der)[0]:
            raise Problem(f'{path}: a certificate ends before the end of the run window (--valid-until)')


def run_window_seconds(text, now=None):
    """Seconds from now to the end of the run window; ValueError unless it is a future time with an offset."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        raise ValueError('needs a UTC offset, for example 2027-01-16T00:00:00Z')
    seconds = int((when - (now or datetime.now(timezone.utc))).total_seconds())
    if seconds <= 0:
        raise ValueError('is not in the future')
    return seconds


def check_ca_bundle(path):
    try:
        blocks = pem_blocks(path.read_bytes())
    except (ValueError, base64.binascii.Error):
        raise Problem(f'{path}: must hold PEM certificates only') from None
    if not blocks or any(label != 'CERTIFICATE' for label, _ in blocks):
        raise Problem(f'{path}: must hold PEM certificates only (no key, no other block)')
    for label, der in blocks:
        ssl.DER_cert_to_PEM_cert(der)
        status, text = openssl('x509', '-inform', 'DER', '-noout', '-ext', 'basicConstraints', data=der)
        if status or b'CA:TRUE' not in text:
            raise Problem(f'{path}: every certificate must be a CA certificate (basicConstraints CA:TRUE)')


def same_key(key_path, cert_pem):
    status, from_key = openssl('pkey', '-in', key_path, '-pubout')
    status_cert, from_cert = openssl('x509', '-noout', '-pubkey', data=cert_pem)
    return status == 0 and status_cert == 0 and from_key == from_cert


def verifies(ca_path, cert_pem, *options):
    return openssl('verify', '-x509_strict', '-purpose', 'sslserver', '-CAfile', ca_path, *options,
                   data=cert_pem)[0] == 0


def kafka_names(namespace):
    result = subprocess.run(['sh', str(KAFKA_CERT), 'names', namespace], capture_output=True, text=True,
                            check=False, timeout=60)
    if result.returncode:
        raise Problem(f'kafka-cert.sh names failed: {result.stderr.strip()}')
    return result.stdout.split()


def check_keystore(path, ca_path, namespace):
    try:
        blocks = pem_blocks(path.read_bytes())
    except (ValueError, base64.binascii.Error):
        raise Problem(f'{path}: must hold PEM blocks only') from None
    labels = [label for label, _ in blocks]
    if len(labels) < 2 or labels[0] != 'PRIVATE KEY' or any(label != 'CERTIFICATE' for label in labels[1:]):
        raise Problem(f'{path}: must be an unencrypted PKCS#8 key (BEGIN PRIVATE KEY) followed by the certificate chain')
    leaf = ssl.DER_cert_to_PEM_cert(blocks[1][1]).encode()
    if not same_key(path, leaf):
        raise Problem(f'{path}: the key is not the first certificate\'s key')
    for name in kafka_names(namespace):
        if not verifies(ca_path, leaf, '-verify_hostname', name):
            raise Problem(f'{path}: the certificate does not verify against {ca_path} for {name}')


def check_gateway_pair(cert_path, key_path, ca_path, gateway_ip):
    try:
        cert_blocks, key_blocks = pem_blocks(cert_path.read_bytes()), pem_blocks(key_path.read_bytes())
    except (ValueError, base64.binascii.Error):
        raise Problem(f'{cert_path.parent}: tls.crt and tls.key must hold PEM blocks only') from None
    if not cert_blocks or any(label != 'CERTIFICATE' for label, _ in cert_blocks):
        raise Problem(f'{cert_path}: must hold PEM certificates only')
    if [label for label, _ in key_blocks] not in (['PRIVATE KEY'], ['EC PRIVATE KEY'], ['RSA PRIVATE KEY']):
        raise Problem(f'{key_path}: must hold one unencrypted private key')
    leaf = ssl.DER_cert_to_PEM_cert(cert_blocks[0][1]).encode()
    if not same_key(key_path, leaf):
        raise Problem(f'{key_path}: is not the key of {cert_path}')
    options = ('-verify_ip', gateway_ip) if gateway_ip else ()
    if not verifies(ca_path, leaf, *options):
        raise Problem(f'{cert_path}: does not verify against {ca_path}' + (f' for {gateway_ip}' if gateway_ip else ''))


def check_contents(root, wanted, namespace, gateway_ip=None, checkend=None):
    problems, logins, database = [], role_logins(), postgres_database()
    path = {(kind, name, key): root / folder_name(kind) / name / key for (kind, name), keys in wanted.items()
            for key in keys}

    def attempt(check, *args):
        try:
            check(*args)
        except Problem as problem:
            problems.append(str(problem))

    credentials = {}
    scopes = None
    for (kind, name, key), file in sorted(path.items()):
        if kind == 'ConfigMap':
            if key not in CA_KEYS:
                problems.append(f'{file}: no check for ConfigMap key {key}')
            else:
                attempt(check_ca_bundle, file)
        elif key == 'dsn':
            if name not in logins:
                problems.append(f'{file}: no database role is set from {name} (databaseRoles.logins)')
            else:
                attempt(check_dsn, file, logins[name], database, namespace)
        elif key == 'password':
            attempt(check_password, file)
        elif key == 'credential.json':
            try:
                credentials[name] = keystone._credential(str(file))['application_credential_id']
            except ValueError:
                problems.append(f'{file}: not a Keystone v3 application credential file '
                                '(auth_type, auth_url, application_credential_id, application_credential_secret)')
        elif key == 'module-scopes.json':
            try:
                scopes = keystone._module_scopes(str(file))
            except ValueError:
                problems.append(f'{file}: not a module scopes file (services/auth/README.md)')
        elif key == 'keystore.pem':
            attempt(check_keystore, file, path.get(('ConfigMap', KAFKA_CA, 'ca.pem'), root / 'missing'), namespace)
        elif key in TLS_KEYS:
            if key == 'tls.crt':
                attempt(check_gateway_pair, file, file.with_name('tls.key'),
                        path.get(('ConfigMap', GATEWAY_CA, 'ca.pem'), root / 'missing'), gateway_ip)
        elif key != 'service-identities.json':
            problems.append(f'{file}: no check for Secret key {key}')
        if checkend is not None and (key in CA_KEYS or key in ('keystore.pem', 'tls.crt')):
            attempt(check_lifetime, file, checkend)
    for (kind, name, key), file in path.items():
        if key == 'service-identities.json':
            if scopes is None:
                problems.append(f'{file}: needs a valid module-scopes.json to be checked')
            else:
                try:
                    keystone._service_identities(str(file), scopes)
                except ValueError:
                    problems.append(f'{file}: not a service identities file for these module scopes '
                                    '(services/auth/README.md)')
    shared = {}
    for name, credential_id in credentials.items():
        shared.setdefault(credential_id, []).append(name)
    for names in shared.values():
        if len(names) > 1:
            problems.append(f'Secrets {", ".join(sorted(names))} hold the same application credential; '
                            'each needs its own (services/auth/README.md)')
    return problems


# --- output -------------------------------------------------------------------------------

def kubectl_create(kind, name, keys, root, namespace):
    """The kubectl create arguments (no kubectl, no context): paths only, never a value."""
    folder = root / folder_name(kind) / name
    if kind == 'ConfigMap':
        return ['create', 'configmap', name, '-n', namespace, *(f'--from-file={k}={folder / k}' for k in keys)]
    if secret_type(name, keys) == 'kubernetes.io/tls':
        return ['create', 'secret', 'tls', name, '-n', namespace, f'--cert={folder / "tls.crt"}',
                f'--key={folder / "tls.key"}']
    return ['create', 'secret', 'generic', name, '-n', namespace, *(f'--from-file={k}={folder / k}' for k in keys)]


def skeleton(kind, name, keys, namespace):
    """The object with its keys and empty values."""
    doc = {'apiVersion': 'v1', 'kind': kind, 'metadata': {'name': name, 'namespace': namespace}}
    if kind == 'Secret':
        doc['type'] = secret_type(name, keys)
    doc['data'] = {key: '' for key in keys}
    return doc


def dry_run(wanted, root, namespace, out=None):
    out = out or sys.stdout
    for (kind, name), keys in wanted.items():
        command = ' '.join(['kubectl', '--context', '<CONTEXT>', *kubectl_create(kind, name, keys, root, namespace),
                            '--dry-run=client', '-o', 'json', '|', 'kubectl', '--context', '<CONTEXT>', 'apply',
                            '--server-side', '--field-manager', FIELD_MANAGER, '-n', namespace, '-f', '-'])
        out.write(f'---\n# {command}\n{json.dumps(skeleton(kind, name, keys, namespace), sort_keys=True)}\n')


def redact(text, root, wanted):
    """kubectl's error text without any input value (or its base64), line by line."""
    values = []
    for (kind, name), keys in wanted.items():
        for key in keys:
            data = (root / folder_name(kind) / name / key).read_bytes()
            values += [data, data.strip(), base64.b64encode(data)]
            values += [line.strip() for line in data.splitlines() if len(line.strip()) >= 8]
    values = [v for v in values if len(v) >= 8]
    lines = []
    for line in text.splitlines():
        lines.append(b'[a line holding an input value was removed]' if any(v in line for v in values) else line)
    return b'\n'.join(lines).decode(errors='replace')


def apply(wanted, root, namespace, context, kubectl):
    for (kind, name), keys in wanted.items():
        base = [kubectl, '--context', context]
        created = subprocess.run([*base, *kubectl_create(kind, name, keys, root, namespace), '--dry-run=client',
                                  '-o', 'json'], capture_output=True, check=False, timeout=120)
        if created.returncode:
            print(f'FAIL: kubectl create {kind} {name}: {redact(created.stderr, root, wanted)}', file=sys.stderr)
            return 1
        applied = subprocess.run([*base, 'apply', '--server-side', '--field-manager', FIELD_MANAGER, '-n', namespace,
                                  '-f', '-'], input=created.stdout, capture_output=True, check=False, timeout=120)
        message = redact(applied.stdout + applied.stderr, root, wanted).strip()
        if applied.returncode:
            print(f'FAIL: kubectl apply {kind} {name}: {message}', file=sys.stderr)
            return 1
        print(message or f'{kind.lower()}/{name} applied')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('input', nargs='?', type=Path, help='the private input folder')
    parser.add_argument('--namespace', default=NAMESPACE)
    parser.add_argument('--list', action='store_true', help='print the objects the chart needs and stop')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='check, then print the objects without values (default)')
    mode.add_argument('--apply', action='store_true', help='check, then create or update the objects')
    parser.add_argument('--context', help='kubectl context, required with --apply')
    parser.add_argument('--kubectl', default='kubectl')
    parser.add_argument('--gateway-ip', help='also check the gateway certificate for this address '
                        '(the floating IP); required with --apply')
    parser.add_argument('--valid-until', metavar='TIME',
                        help='the end of the run window (ISO 8601 with an offset); required with INPUT')
    args = parser.parse_args(argv)
    wanted = objects()
    if args.list:
        for (kind, name), keys in wanted.items():
            print(f'{kind} {name}: {", ".join(keys)}')
        return 0
    if args.input is None:
        parser.error('INPUT is required')
    if args.apply and not args.context:
        parser.error('--apply needs --context')
    if args.apply and not args.gateway_ip:
        parser.error('--apply needs --gateway-ip: the floating IP the gateway certificate must verify for')
    if args.gateway_ip is not None:
        try:
            ipaddress.ip_address(args.gateway_ip)
        except ValueError:
            parser.error('--gateway-ip must be a literal IPv4 or IPv6 address')
    if not args.valid_until:
        parser.error('--valid-until is required: the end of the run window, for example 2027-01-16T00:00:00Z')
    try:
        checkend = run_window_seconds(args.valid_until)
    except ValueError as error:
        parser.error(f'--valid-until {args.valid_until}: {error}')
    if not re.fullmatch(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', args.namespace):
        parser.error('invalid namespace')
    if not shutil.which('openssl'):
        print('FAIL: the OpenSSL 3 command line is required', file=sys.stderr)
        return 1
    if args.apply and not shutil.which(args.kubectl):
        print(f'FAIL: {args.kubectl} not found', file=sys.stderr)
        return 1
    root = Path(os.path.realpath(args.input))
    try:
        problems = layout(root, wanted)
        if not problems:
            problems = check_contents(root, wanted, args.namespace, args.gateway_ip, checkend)
    except Problem as problem:
        problems = [str(problem)]
    except (OSError, UnicodeError) as error:
        problems = [f'{getattr(error, "filename", None) or root}: cannot be read ({type(error).__name__})']
    if problems:
        print('FAIL: nothing was created\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    count = sum(len(keys) for keys in wanted.values())
    print(f'# checked {len(wanted)} objects, {count} files, namespace {args.namespace}', file=sys.stderr)
    if args.apply:
        return apply(wanted, root, args.namespace, args.context, args.kubectl)
    dry_run(wanted, root, args.namespace)
    return 0


if __name__ == '__main__':
    sys.exit(main())
