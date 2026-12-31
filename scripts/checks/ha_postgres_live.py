#!/usr/bin/env python3
"""S03-23 (#60): the HA chart's rendered PostgreSQL scripts, run against the pinned PostgreSQL image.

    python3 -B scripts/checks/ha_postgres_live.py        (make ha-postgres-live)

Needs Docker and the pinned image (versions.toml images.postgres) already on disk: it never pulls.
It renders the chart with the HA overlay (k8s_render, the pinned helm image) and takes from that
render the members' server arguments and environment, pg_hba.conf, the install-secret-files,
writer-guard and clone-standby scripts, the readiness probes, and the replication login Job's
script, environment and SQL. It runs them on throwaway containers, volumes and a private network,
with a throwaway CA and generated passwords, as the chart's paths and users lay them out:

  existing  x1 data: the x1 render's server initialises a cluster and keeps a row; the same volume
            restarts with the HA writer's arguments (initdb does not run again, so there is no
            replication login); the login Job provisions it, runs again unchanged, then rotates
            its password; the standby clones the writer over verify-full and streams the row.
  fresh     an empty volume started as the HA writer, the login Job, then the standby clone.
  tls       pg_hba refuses plaintext; verify-full against another CA is refused; the Attendance
            finalizer's own connector (services/attendance/runtime_factory.py) logs in as a
            restricted role over verify-full with the members' CA, and is refused with another CA.
  roles     each readiness probe passes only on its own side; the writer-guard refuses a standby's
            data; after the writer is stopped (fenced) and the standby promoted, the render with
            the standby declared the writer passes the new writer and the old member's clone
            refuses the former writer's data.
  rotation  with the standby streaming, the login Job sets a new password: the standby's next
            reconnect is refused and it stops streaming; restarted (README), it streams again.
  review    #212's case: after the promotion and a write on the new writer, both members start
            again with the default values: the former writer starts as the writer on its old data
            (without that write) and the promoted member is refused, so the pod scripts cannot
            tell. The chart's cirrus.postgresWriterChange (k8s_render, the pinned helm image) then
            refuses those values against a live Service that selects the promoted member.

This is not Kubernetes: no StatefulSet, Service, Helm hook or k3s is involved, and nothing here is
evidence of a failover on a real host.
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import k8s_render as k8s  # noqa: E402

RUN = f'cirrus-ha-live-{secrets.token_hex(4)}'
SOURCES = '/run/cirrus/secret-sources'
FIXED = '/cirrus-live'
WRITER, STANDBY = 'cirrus-postgres', 'cirrus-postgres-standby'


class Failure(Exception):
    pass


def docker(*args, check=True, input=None, timeout=180):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, input=input, timeout=timeout)
    if check and result.returncode:
        raise Failure(f'docker {args[0]} failed: {(result.stderr or result.stdout).strip()[-600:]}')
    return result


def openssl(*args, cwd):
    subprocess.run(['openssl', *args], cwd=cwd, check=True, capture_output=True, timeout=60)


def make_ca(folder, name):
    """A throwaway CA and a server certificate for cirrus-postgres signed by it."""
    folder.mkdir()
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', f'/CN={name}',
            '-keyout', 'ca.key', '-out', 'ca.pem', cwd=folder)
    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=cirrus-postgres',
            '-keyout', 'server.key', '-out', 'server.csr', cwd=folder)
    (folder / 'san.cnf').write_text('subjectAltName=DNS:cirrus-postgres,DNS:cirrus-postgres.cirrus.svc.cluster.local\n')
    openssl('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-CAcreateserial',
            '-days', '1', '-extfile', 'san.cnf', '-out', 'server.crt', cwd=folder)
    return folder


def script_of(container):
    command = (container.get('command') or []) + (container.get('args') or [])
    if command[:2] != ['sh', '-c']:
        raise Failure(f'{container.get("name")}: expected sh -c, got {command[:2]}')
    return command[2]


def env_of(container, overrides):
    """Plain values from the render, and the given values for the secretKeyRefs."""
    env = {}
    for item in container.get('env') or []:
        if 'value' in item:
            env[item['name']] = item['value']
        elif item['name'] in overrides:
            env[item['name']] = overrides[item['name']]
        else:
            raise Failure(f'{container.get("name")}: no value for {item["name"]}')
    return env


class Render:
    """The parts of one HA render this check runs."""

    def __init__(self, change=None):
        self.docs = k8s.rendered(ROOT, override=k8s.ha_overlay(ROOT, change))
        self.x1 = None

    def pod(self, name):
        return k8s.pod_spec(next(d for d in self.docs if d['kind'] in k8s.WORKLOADS and d['metadata']['name'] == name))

    def container(self, name, container, init=False):
        items = self.pod(name).get('initContainers' if init else 'containers') or []
        found = next((c for c in items if c['name'] == container), None)
        if found is None:
            raise Failure(f'{name}: no {"init " if init else ""}container {container}')
        return found

    def config(self, key):
        doc = next(d for d in self.docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'cirrus-postgres-ha')
        return doc['data'][key]


class Live:
    def __init__(self, work, image, ca, other_ca):
        self.work, self.image, self.ca, self.other_ca = work, image, ca, other_ca
        self.superuser = secrets.token_urlsafe(24)
        self.replication = secrets.token_urlsafe(24)
        self.containers, self.volumes = [], []
        self.network = RUN
        docker('network', 'create', '--internal', self.network)

    def cleanup(self):
        for name in self.containers:
            docker('rm', '-f', name, check=False)
        for name in self.volumes:
            docker('volume', 'rm', '-f', name, check=False)
        docker('network', 'rm', self.network, check=False)

    def volume(self, label):
        name = f'{RUN}-{label}'
        docker('volume', 'create', name)
        self.volumes.append(name)
        return name

    def stage(self, label, files):
        """A folder to copy to / in a container: {absolute path: text}."""
        folder = self.work / label
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        for path, text in files.items():
            target = folder / path.lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        return folder

    def secret_sources(self, files, password):
        """The Secret volumes install-secret-files reads, as the chart mounts them."""
        values = {'POSTGRES_TLS_KEY': (self.ca / 'server.key').read_text(),
                  'POSTGRES_TLS_CERT': (self.ca / 'server.crt').read_text(),
                  'POSTGRES_REPLICATION_PASSWORD': password}
        return {f'{SOURCES}/{env.lower()}/value': values[env] for env in files}

    def start(self, label, files, wrapper, env, volume=None, alias=None, attach=False):
        """docker create, copy the staged files in, then start; the wrapper runs as root."""
        name = f'{RUN}-{label}'
        args = ['create', '--name', name, '--pull', 'never', '--network', self.network, '--memory', '512m',
                '--entrypoint', 'sh']
        if alias:
            args += ['--network-alias', alias]
        if volume:
            args += ['-v', f'{volume}:/var/lib/postgresql']
        for key, value in env.items():
            args += ['-e', f'{key}={value}']
        docker(*args, self.image, '-c', wrapper)
        self.containers.append(name)
        docker('cp', f'{self.stage(label, files)}/.', f'{name}:/')
        if attach:
            result = docker('start', '-a', name, check=False, timeout=300)
            docker('rm', '-f', name, check=False)
            self.containers.remove(name)
            return result
        docker('start', name)
        return name

    def wait_ready(self, name, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if docker('exec', name, 'pg_isready', '-q', '-h', '127.0.0.1', check=False).returncode == 0:
                return
            state = docker('inspect', '-f', '{{.State.Running}}', name, check=False).stdout.strip()
            if state != 'true':
                raise Failure(f'{name} stopped: {docker("logs", name, check=False).stderr.strip()[-1500:]}')
            time.sleep(1)
        raise Failure(f'{name} not accepting connections after {timeout} s: '
                      f'{docker("logs", name, check=False).stderr.strip()[-1500:]}')

    def psql(self, name, sql, user):
        result = docker('exec', '-u', 'postgres', name, 'psql', '-X', '-At', '-v', 'ON_ERROR_STOP=1',
                        '-h', '/var/run/postgresql', '-U', user, '-d', DATABASE, '-c', sql, check=False)
        if result.returncode:
            raise Failure(f'{name}: {sql[:60]!r} failed: {result.stderr.strip()[-400:]}')
        return result.stdout.strip()

    def probe(self, name, render, member):
        command = render.container(member, 'postgres')['readinessProbe']['exec']['command']
        return docker('exec', '-u', 'postgres', name, *command, check=False).returncode == 0

    # --- the chart's containers ----------------------------------------------------------

    def member(self, render, member, volume, label, password=None):
        """A member as postgres-ha.yaml renders it: install-secret-files, its guard or clone, then
        the server with its arguments. Returns the container name (running), or the failed guard's
        result when the guard refuses."""
        pod = render.pod(member)
        install = render.container(member, 'install-secret-files', init=True)
        guards = [c for c in pod['initContainers'] if c['name'] in ('writer-guard', 'clone-standby')]
        server = render.container(member, 'postgres')
        files = self.secret_sources(['POSTGRES_TLS_KEY', 'POSTGRES_TLS_CERT', 'POSTGRES_REPLICATION_PASSWORD'],
                                    password or self.replication)
        files[f'{k8s.POSTGRES_CA_DIR}/ca.pem'] = (self.ca / 'ca.pem').read_text()
        files['/etc/cirrus/postgres/pg_hba.conf'] = render.config('pg_hba.conf')
        files[f'{FIXED}/install.sh'] = script_of(install)
        files[f'{FIXED}/guard.sh'] = script_of(guards[0])
        guard_env = env_of(guards[0], {})
        env = env_of(server, {'POSTGRES_PASSWORD': self.superuser})
        exports = ''.join(f'export {k}={shell_quote(v)}; ' for k, v in guard_env.items())
        args = ' '.join(shell_quote(a) for a in server['args'])
        wrapper = (
            'set -e; chown -R postgres:postgres /run/cirrus /etc/cirrus /var/lib/postgresql; '
            f'chmod 0400 {SOURCES}/*/value; chmod 0700 /run/cirrus/secrets 2>/dev/null || true; '
            f'gosu postgres sh {FIXED}/install.sh; '
            f'( {exports} gosu postgres sh {FIXED}/guard.sh ) || exit 3; '
            f'exec docker-entrypoint.sh {args}')
        files['/run/cirrus/secrets/.keep'] = ''
        alias = 'cirrus-postgres' if member == render_writer(render) else None
        name = self.start(label, files, wrapper, env, volume=volume, alias=alias)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = json.loads(docker('inspect', name).stdout)[0]['State']
            if not state['Running']:
                logs = docker('logs', name, check=False)
                return {'exit': state['ExitCode'], 'log': (logs.stdout + logs.stderr).strip()}
            if docker('exec', name, 'pg_isready', '-q', '-h', '127.0.0.1', check=False).returncode == 0:
                return name
            time.sleep(1)
        raise Failure(f'{label}: not up after 120 s: {docker("logs", name, check=False).stderr.strip()[-1500:]}')

    def x1(self, render, volume):
        """The x1 cirrus-postgres as postgres.yaml renders it (the image's defaults, no TLS)."""
        server = k8s.pod_spec(k8s.statefulset(render.x1, WRITER))['containers'][0]
        env = env_of(server, {'POSTGRES_PASSWORD': self.superuser})
        args = ' '.join(shell_quote(a) for a in (server.get('args') or ['postgres']))
        name = self.start('x1', {}, f'exec docker-entrypoint.sh {args}', env, volume=volume, alias='cirrus-postgres')
        self.wait_ready(name)
        return name

    def login_job(self, render, label, password=None):
        """cirrus-postgres-replication-login: install-secret-files, then its script, as the chart runs it."""
        install = render.container(k8s.REPLICATION_LOGIN_JOB, 'install-secret-files', init=True)
        login = render.container(k8s.REPLICATION_LOGIN_JOB, 'login')
        files = self.secret_sources(['POSTGRES_REPLICATION_PASSWORD'], password or self.replication)
        files[f'{k8s.POSTGRES_CA_DIR}/ca.pem'] = (self.ca / 'ca.pem').read_text()
        files['/etc/cirrus/postgres-ha/replication-login.sql'] = render.config('replication-login.sql')
        files[f'{FIXED}/install.sh'] = script_of(install)
        files[f'{FIXED}/login.sh'] = script_of(login)
        files['/run/cirrus/secrets/.keep'] = ''
        env = env_of(login, {'PGPASSWORD': self.superuser})
        wrapper = (f'set -e; chown -R postgres:postgres /run/cirrus /etc/cirrus; chmod 0400 {SOURCES}/*/value; '
                   f'gosu postgres sh {FIXED}/install.sh; exec gosu postgres sh {FIXED}/login.sh')
        return self.start(label, files, wrapper, env, attach=True)

    def client(self, label, conninfo, sql, ca=None, password=None):
        """psql from another container on the network: (exit, output)."""
        files = {'/tmp/ca.pem': ((ca or self.ca) / 'ca.pem').read_text()}
        env = {'PGPASSWORD': password} if password else {}
        wrapper = f'exec gosu postgres psql -X -At -v ON_ERROR_STOP=1 {shell_quote(conninfo)} -c {shell_quote(sql)}'
        result = self.start(label, files, wrapper, env, attach=True)
        return result.returncode, (result.stdout + result.stderr).strip()


DATABASE = 'cirrus'


def render_writer(render):
    return next(name for name in k8s.POSTGRES_MEMBERS
                if render.container(name, 'postgres') and
                any(c['name'] == 'writer-guard' for c in render.pod(name).get('initContainers') or []))


def shell_quote(value):
    return "'" + str(value).replace("'", "'\\''") + "'"


def expect(results, label, ok, detail=''):
    results.append((label, bool(ok), detail))
    print(f'  {"PASS" if ok else "FAIL"}: {label}' + (f' ({detail})' if detail and not ok else ''))


def replication_conninfo(user, ca_path='/tmp/ca.pem', sslmode='verify-full'):
    return (f'host=cirrus-postgres port=5432 user={user} dbname=replication replication=true '
            f'sslmode={sslmode} sslrootcert={ca_path} connect_timeout=10')


def finalizer_login(live, writer_ip, ca, password):
    """services.attendance.runtime_factory._database, in a clean process (no PG* settings)."""
    dsn_file = live.work / 'finalizer.dsn'
    dsn_file.write_text(f'host=cirrus-postgres hostaddr={writer_ip} port=5432 dbname={DATABASE} '
                        f'user=attendance_finalizer password={password} sslmode=verify-full '
                        f'sslrootcert={ca / "ca.pem"}\n')
    dsn_file.chmod(0o600)
    code = ('from services.attendance import runtime_factory as f\n'
            'db = f._database("CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE", "attendance_finalizer")()\n'
            'row = db.execute("SELECT current_user AS u, ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()\n'
            'print(row["u"], row["ssl"])\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
    env['CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE'] = str(dsn_file)
    result = subprocess.run([sys.executable, '-B', '-c', code], cwd=ROOT, env=env, capture_output=True, text=True,
                            timeout=60)
    return result.returncode, (result.stdout + result.stderr).strip()


def run(results):
    manifest = k8s.load_manifest(ROOT)
    image = manifest['images']['postgres']['target']
    if docker('image', 'inspect', image, check=False).returncode:
        raise Failure(f'{image} is not on disk; this check never pulls (load it first)')
    render = Render()
    render.x1 = k8s.rendered(ROOT)
    promoted = Render({'ha': {'postgres': {'writer': STANDBY, 'fenced': [WRITER]}}})
    user = k8s.conninfo(k8s.conf_settings(render.container(WRITER, 'postgres')['args']).get('primary_conninfo'))['user']
    owner = render.container(WRITER, 'postgres')
    bootstrap = next(e['value'] for e in owner['env'] if e['name'] == 'POSTGRES_USER')
    work = Path(tempfile.mkdtemp(prefix='cirrus-ha-live-'))
    ca, other = make_ca(work / 'ca', 'cirrus-live-ca'), make_ca(work / 'other-ca', 'cirrus-other-ca')
    live = Live(work, image, ca, other)
    global DATABASE
    DATABASE = next(e['value'] for e in owner['env'] if e['name'] == 'POSTGRES_DB')
    try:
        print('existing (x1) data:')
        data = live.volume('x1-data')
        x1 = live.x1(render, data)
        live.psql(x1, "CREATE TABLE live_check (note text); INSERT INTO live_check VALUES ('from-x1')", bootstrap)
        docker('rm', '-f', x1)
        live.containers.remove(x1)
        writer = live.member(render, WRITER, data, 'writer')
        expect(results, 'the HA writer starts on the x1 data (no initdb, row kept)', isinstance(writer, str)
               and live.psql(writer, 'SELECT note FROM live_check', bootstrap) == 'from-x1',
               '' if isinstance(writer, str) else writer.get('log', '')[-400:])
        if not isinstance(writer, str):
            raise Failure('the writer did not start')
        expect(results, 'x1 data has no replication login before the Job',
               live.psql(writer, f"SELECT count(*) FROM pg_roles WHERE rolname = '{user}'", bootstrap) == '0')
        for attempt in ('first', 'second'):
            job = live.login_job(render, f'login-{attempt}')
            expect(results, f'the login Job provisions the login on x1 data ({attempt} run)', job.returncode == 0,
                   (job.stdout + job.stderr)[-400:])
        attributes = live.psql(writer, f"SELECT rolreplication, rolsuper, rolinherit, rolcanlogin FROM pg_roles "
                                       f"WHERE rolname = '{user}'", bootstrap)
        expect(results, 'the login is LOGIN REPLICATION, not a superuser, NOINHERIT', attributes == 't|f|f|t', attributes)
        stored = live.psql(writer, f"SELECT rolpassword LIKE 'SCRAM-SHA-256$%' FROM pg_authid WHERE rolname = '{user}'",
                           bootstrap)
        expect(results, 'PostgreSQL stores only a SCRAM verifier for it', stored == 't', stored)
        code, out = live.client('ident', replication_conninfo(user), 'IDENTIFY_SYSTEM', password=live.replication)
        expect(results, 'the login replicates over verify-full', code == 0, out[-300:])
        code, out = live.client('plain', replication_conninfo(user, sslmode='disable'), 'IDENTIFY_SYSTEM',
                                password=live.replication)
        expect(results, 'pg_hba refuses the login without TLS', code != 0 and 'no encryption' in out, out[-300:])
        code, out = live.client('other-ca', replication_conninfo(user), 'IDENTIFY_SYSTEM', ca=other,
                                password=live.replication)
        expect(results, 'verify-full against another CA is refused', code != 0 and 'certificate' in out, out[-300:])
        rotated = secrets.token_urlsafe(24)
        job = live.login_job(render, 'login-rotated', password=rotated)
        old = live.client('old-pw', replication_conninfo(user), 'IDENTIFY_SYSTEM', password=live.replication)
        new = live.client('new-pw', replication_conninfo(user), 'IDENTIFY_SYSTEM', password=rotated)
        expect(results, 'a rerun with a rotated Secret rotates the password', job.returncode == 0 and old[0] != 0
               and new[0] == 0, f'{job.returncode} {old[1][-200:]} {new[1][-200:]}')
        live.replication = rotated
        live.psql(writer, 'CREATE ROLE live_super SUPERUSER', bootstrap)
        refused = live.login_job(Render({'ha': {'postgres': {'replicationUser': 'live_super'}}}), 'login-super')
        expect(results, 'the login Job refuses a superuser (and leaves it one)', refused.returncode != 0
               and 'is a superuser' in refused.stdout + refused.stderr
               and live.psql(writer, "SELECT rolsuper FROM pg_roles WHERE rolname = 'live_super'", bootstrap) == 't',
               (refused.stdout + refused.stderr)[-300:])

        standby_data = live.volume('standby-data')
        standby = live.member(render, STANDBY, standby_data, 'standby')
        expect(results, 'the standby clones the writer over verify-full and starts', isinstance(standby, str),
               '' if isinstance(standby, str) else standby.get('log', '')[-600:])
        if not isinstance(standby, str):
            raise Failure('the standby did not start')
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not live.probe(standby, render, STANDBY):
            time.sleep(1)
        expect(results, 'the standby streams the x1 row',
               live.psql(standby, 'SELECT note FROM live_check', bootstrap) == 'from-x1')
        expect(results, 'readiness: the writer is ready as the writer, not as a standby',
               live.probe(writer, render, WRITER) and not live.probe(writer, render, STANDBY))
        expect(results, 'readiness: the standby is ready as a standby, not as the writer',
               live.probe(standby, render, STANDBY) and not live.probe(standby, render, WRITER))
        wal = live.psql(writer, "SELECT ssl FROM pg_stat_replication r JOIN pg_stat_ssl s USING (pid)", bootstrap)
        expect(results, 'the replication link is TLS', wal == 't', wal)

        print('a password rotation with the standby running (#212 review):')
        rotated = secrets.token_urlsafe(24)
        job = live.login_job(render, 'login-rotate-running', password=rotated)
        live.psql(writer, 'SELECT pg_terminate_backend(pid) FROM pg_stat_replication', bootstrap)
        deadline = time.monotonic() + 30
        logs = ''
        while time.monotonic() < deadline:
            time.sleep(2)
            out = docker('logs', standby, check=False)
            logs = out.stdout + out.stderr
            if 'password authentication failed' in logs and not live.probe(standby, render, STANDBY):
                break
        expect(results, 'after a rotation the running standby keeps its old passfile: its next reconnect is '
                        'refused and it stops streaming', job.returncode == 0 and 'password authentication failed'
               in logs and not live.probe(standby, render, STANDBY), (job.stdout + job.stderr + logs)[-400:])
        live.replication = rotated
        docker('rm', '-f', standby)
        live.containers.remove(standby)
        standby = live.member(render, STANDBY, standby_data, 'standby-restarted')
        deadline = time.monotonic() + 60
        while isinstance(standby, str) and time.monotonic() < deadline and not live.probe(standby, render, STANDBY):
            time.sleep(1)
        expect(results, 'restarting the standby (README) installs the new password: it streams again on its data',
               isinstance(standby, str) and live.probe(standby, render, STANDBY),
               '' if isinstance(standby, str) else standby.get('log', '')[-400:])
        if not isinstance(standby, str):
            raise Failure('the restarted standby did not start')

        print('the Attendance finalizer over TLS:')
        finalizer_pw = secrets.token_urlsafe(24)
        live.psql(writer, f"CREATE ROLE attendance_finalizer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                          f"NOREPLICATION PASSWORD '{finalizer_pw}'", bootstrap)
        docker('network', 'connect', 'bridge', writer)
        ip = json.loads(docker('inspect', writer).stdout)[0]['NetworkSettings']['Networks']['bridge']['IPAddress']
        code, out = finalizer_login(live, ip, ca, finalizer_pw)
        expect(results, "the finalizer's connector logs in as attendance_finalizer over verify-full",
               code == 0 and out == 'attendance_finalizer True', out[-400:])
        code, out = finalizer_login(live, ip, other, finalizer_pw)
        expect(results, "the finalizer's connector refuses another CA", code != 0 and 'certificate' in out, out[-400:])
        docker('network', 'disconnect', 'bridge', writer)

        print('fence and promote (manual, as the runbook):')
        refused = live.member(render, WRITER, standby_data, 'writer-on-standby-data')
        expect(results, "the writer-guard refuses a standby's data (not promoted)", isinstance(refused, dict)
               and refused['exit'] == 3 and 'promote it first' in refused['log'], str(refused)[-400:])
        docker('stop', writer)
        live.psql(standby, 'SELECT pg_promote(wait => true)', bootstrap)
        expect(results, 'after the writer is fenced the promoted standby takes writes',
               live.psql(standby, 'SELECT NOT pg_is_in_recovery()', bootstrap) == 't'
               and live.probe(standby, promoted, STANDBY) and not live.probe(standby, promoted, WRITER))
        rebuilt = live.member(promoted, WRITER, data, 'former-writer')
        expect(results, "the former writer's clone refuses its own data (no second writer)",
               isinstance(rebuilt, dict) and rebuilt['exit'] == 3 and 'former writer' in rebuilt['log'],
               str(rebuilt)[-400:])

        print('the review case: values that lose the promoted writer (#212 review):')
        live.psql(standby, "INSERT INTO live_check VALUES ('after-failover')", bootstrap)
        docker('stop', standby)
        stale = live.member(render, WRITER, data, 'stale-writer')
        notes = live.psql(stale, "SELECT string_agg(note, ',' ORDER BY note) FROM live_check", bootstrap) \
            if isinstance(stale, str) else None
        expect(results, 'the pod scripts alone cannot tell: with the default values the former writer starts '
                        'as the writer on its old data, without the write made after the failover',
               isinstance(stale, str) and notes == 'from-x1' and live.probe(stale, render, WRITER),
               str(notes if isinstance(stale, str) else stale)[-400:])
        if isinstance(stale, str):
            docker('stop', stale)
        refused = live.member(render, STANDBY, standby_data, 'promoted-refused')
        expect(results, '... and the promoted member, which holds that write, is refused as a former writer',
               isinstance(refused, dict) and refused['exit'] == 3 and 'former writer' in refused['log'],
               str(refused)[-400:])
        verdicts = k8s.writer_change_verdicts(ROOT, [(k8s.live_writer_service(STANDBY), WRITER, ''),
                                                     (k8s.live_writer_service(STANDBY), STANDBY, '')])
        expect(results, 'so the render refuses those values while the live Service selects the promoted member, '
                        'and accepts the values that keep it',
               verdicts[0].startswith('refused ') and f'but these values declare {WRITER}. ' in verdicts[0]
               and verdicts[1] == 'ok', ' | '.join(verdicts)[-600:])

        print('fresh data:')
        docker('rm', '-f', standby)
        live.containers.remove(standby)
        docker('rm', '-f', writer)
        live.containers.remove(writer)
        live.replication = secrets.token_urlsafe(24)
        fresh = live.member(render, WRITER, live.volume('fresh-data'), 'fresh-writer')
        expect(results, 'the HA writer initialises an empty claim', isinstance(fresh, str),
               '' if isinstance(fresh, str) else fresh.get('log', '')[-400:])
        if not isinstance(fresh, str):
            raise Failure('the fresh writer did not start')
        job = live.login_job(render, 'fresh-login')
        expect(results, 'the login Job provisions the login on fresh data', job.returncode == 0,
               (job.stdout + job.stderr)[-400:])
        clone = live.member(render, STANDBY, live.volume('fresh-standby'), 'fresh-standby')
        expect(results, 'the standby clones the fresh writer', isinstance(clone, str),
               '' if isinstance(clone, str) else clone.get('log', '')[-400:])
    finally:
        live.cleanup()
        shutil.rmtree(work, ignore_errors=True)


def main():
    results = []
    try:
        run(results)
    except (Failure, subprocess.SubprocessError, OSError, ValueError, KeyError, StopIteration) as error:
        results.append(('setup', False, str(error)))
        print(f'  FAIL: {error}')
    failed = [label for label, ok, _ in results if not ok]
    print(f'FAIL: {len(failed)} of {len(results)}' if failed else
          f'PASS: {len(results)} HA PostgreSQL behaviours against the pinned image')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
