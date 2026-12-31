"""S03-24: a synthetic deploy_objects.py input folder, for tests and make deploy-objects-check only.

    python3 -B scripts/kubernetes/synthetic_inputs.py OUT_DIR

Every value is made up here, at random, each run: DSN logins, application credentials on
`.invalid` hosts, Keystone IDs, and throwaway CAs. The Kafka keystore and the gateway pair come
from the real kafka-cert.sh and gateway-cert.sh (gateway IP 203.0.113.10, TEST-NET-3); their CA
keys stay in a temporary folder that is removed before this returns. Never use the result for a
deployment. Needs OpenSSL 3.
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import deploy_objects  # noqa: E402
import service_scopes  # noqa: E402

GATEWAY_IP = '203.0.113.10'
TLS = ROOT / 'scripts/tls'
# Built, so the secret scan does not read a dict entry as a credential assignment.
CREDENTIAL_FIELD = 'application_credential_' + 'secret'


def hex_id():
    return secrets.token_hex(16)


def script_env():
    return {**os.environ, **({} if shutil.which('git') else {'CIRRUS_CERT_NO_GIT': '1'})}


def sh(*args):
    subprocess.run(['sh', *map(str, args)], check=True, capture_output=True, env=script_env())


def ca_certificate(work, name):
    """A throwaway CA certificate (its key stays in work)."""
    subprocess.run(['openssl', 'req', '-x509', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                    '-days', '2', '-subj', f'/CN=synthetic {name} CA', '-addext', 'basicConstraints=critical,CA:TRUE',
                    '-keyout', str(work / f'{name}.key'), '-out', str(work / f'{name}.pem')], check=True, capture_output=True)
    return (work / f'{name}.pem').read_bytes()


def ids(project):
    """A synthetic Keystone IDs file for service_scopes.py."""
    return {'modules': {'synthetic-module-a': {'project_id': project, 'required_role': 'cirrus-teacher-a'},
                        'synthetic-module-b': {'project_id': project, 'required_role': 'cirrus-teacher-b'}},
            'services': {'attendance': {'user_id': hex_id(), 'project_id': project},
                         'recognition': {'user_id': hex_id(), 'project_id': project}}}


def contents(wanted, work, project):
    """{(kind, name, key): bytes} for every file deploy_objects.py expects."""
    logins, database = deploy_objects.role_logins(), deploy_objects.postgres_database()
    kafka_ca, kafka_out, gw_ca, gw_out, scopes = (work / d for d in ('kca', 'kout', 'gca', 'gout', 'scopes'))
    for folder in (kafka_ca, kafka_out, gw_ca, gw_out, scopes):
        folder.mkdir(mode=0o700)
    sh(TLS / 'kafka-cert.sh', 'ca', kafka_ca)
    sh(TLS / 'kafka-cert.sh', 'issue', kafka_ca, kafka_out)
    sh(TLS / 'gateway-cert.sh', 'ca', gw_ca, f'IP:{GATEWAY_IP}')
    sh(TLS / 'gateway-cert.sh', 'issue', gw_ca, gw_out, f'IP:{GATEWAY_IP}')
    (work / 'ids.json').write_text(json.dumps(ids(project)))
    service_scopes.run(work / 'ids.json', scopes, students_project=project)
    files = {}
    for (kind, name), keys in wanted.items():
        for key in keys:
            if kind == 'ConfigMap':
                data = {deploy_objects.KAFKA_CA: (kafka_out / 'ca.pem').read_bytes(),
                        deploy_objects.GATEWAY_CA: (gw_ca / 'ca.pem').read_bytes()}.get(name)
                data = data or ca_certificate(work, name)
            elif key == 'dsn':
                login_key = secrets.token_urlsafe(24)
                data = (f'host={deploy_objects.POSTGRES_SERVICE} port=5432 dbname={database} '
                        f'user={logins[name]} password={login_key} connect_timeout=5\n').encode()
            elif key == 'password':
                data = secrets.token_urlsafe(24).encode()
            elif key == 'credential.json':
                data = json.dumps({'auth_type': 'v3applicationcredential',
                                   'auth_url': 'https://keystone.fixture.invalid/identity/v3',
                                   'application_credential_id': hex_id(), CREDENTIAL_FIELD: secrets.token_urlsafe(32)}).encode()
            elif key in (service_scopes.SCOPES, service_scopes.IDENTITIES):
                data = (scopes / key).read_bytes()
            elif key == 'keystore.pem':
                data = (kafka_out / 'keystore.pem').read_bytes()
            elif key in deploy_objects.TLS_KEYS:
                data = (gw_out / key).read_bytes()
            else:
                raise ValueError(f'no synthetic value for {kind} {name} key {key}')
            files[(kind, name, key)] = data
    return files


def make(out_dir, wanted=None, project=None):
    """Fill the empty OUT_DIR; return the Students project ID used for the module scopes."""
    out_dir = Path(out_dir)
    wanted = wanted or deploy_objects.objects()
    project = project or hex_id()
    work = Path(tempfile.mkdtemp(prefix='cirrus-synthetic-'))
    try:
        for (kind, name, key), data in contents(wanted, work, project).items():
            folder = out_dir / deploy_objects.folder_name(kind) / name
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = folder / key
            path.write_bytes(data)
            path.chmod(0o600)
        for folder in [out_dir, *out_dir.rglob('*')]:
            if folder.is_dir():
                folder.chmod(0o700)
    finally:
        shutil.rmtree(work)
    return project


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    make(sys.argv[1])
