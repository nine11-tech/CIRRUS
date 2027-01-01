"""S01-09 opt-in integration checks: own temporary cluster, never a supplied DSN.

Requires local PostgreSQL server/client tools and a non-root Unix user. No Docker,
downloads, service discovery, existing socket, user database or external network.
"""
import os
from pathlib import Path
import queue
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import threading
import uuid

ROOT = Path(__file__).resolve().parents[2]


class PostgresError(RuntimeError):
    def __init__(self, sqlstate, output):
        self.sqlstate = sqlstate
        super().__init__(f'PostgreSQL SQLSTATE {sqlstate}: {output}')


class PostgresSession:
    """One persistent psql connection; markers coordinate real transactions."""
    def __init__(self, executable, env):
        self.process = subprocess.Popen(
            [executable, '-X', '-qAt', '-v', 'ON_ERROR_STOP=0'], env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
        self.lines = queue.Queue()
        self.pending = None
        def read_output():
            for line in self.process.stdout:
                self.lines.put(line.rstrip('\n'))
            self.lines.put(None)
        self.reader = threading.Thread(target=read_output, daemon=True)
        self.reader.start()
        try:
            self.execute("SET lock_timeout = '5s';")
            self.execute("SET statement_timeout = '10s';")
            self.pid = int(self.execute('SELECT pg_backend_pid();'))
        except BaseException:
            self.close()
            raise

    def send(self, statement):
        if self.pending is not None:
            raise RuntimeError('A statement is already pending on this connection')
        self.pending = 'cirrus_sync_' + uuid.uuid4().hex
        self.process.stdin.write(statement + '\n\\echo ' + self.pending + ' :SQLSTATE\n')
        self.process.stdin.flush()

    def receive(self):
        if self.pending is None:
            raise RuntimeError('No pending statement')
        marker, output = self.pending, []
        try:
            while True:
                try:
                    line = self.lines.get(timeout=15)
                except queue.Empty as error:
                    raise RuntimeError('Timed out waiting for psql coordination marker') from error
                if line is None:
                    raise RuntimeError('psql connection closed before coordination marker: ' + '\n'.join(output))
                if line.startswith(marker + ' '):
                    sqlstate = line[len(marker) + 1:]
                    if not re.fullmatch('[0-9A-Z]{5}', sqlstate):
                        raise RuntimeError('Invalid SQLSTATE marker: ' + line)
                    if sqlstate != '00000':
                        raise PostgresError(sqlstate, '\n'.join(output))
                    return '\n'.join(output)
                output.append(line)
        finally:
            self.pending = None

    def execute(self, statement):
        # Each call is one statement: a later success must not hide an earlier error.
        self.send(statement)
        return self.receive()

    def close(self):
        try:
            if self.process.poll() is None:
                self.process.stdin.write('\\q\n')
                self.process.stdin.flush()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
        except (BrokenPipeError, OSError):
            self.process.kill()
            self.process.wait(timeout=5)
        finally:
            self.process.stdin.close()
            self.reader.join(timeout=5)
            self.process.stdout.close()


class TemporaryPostgres:
    def __init__(self, tempdir=None):
        self.path = None
        self.tempdir = tempdir

    def __enter__(self):
        if os.name != 'posix' or os.geteuid() == 0:
            raise RuntimeError('BLOCKED: use a non-root Linux/WSL user for isolated PostgreSQL tests')
        config = shutil.which('pg_config')
        bindir = Path(subprocess.check_output([config, '--bindir'], text=True).strip()) if config else None
        self.bins = {}
        for name in ('initdb', 'pg_ctl', 'psql'):
            candidate = bindir / name if bindir else None
            found = str(candidate) if candidate and candidate.is_file() else shutil.which(name)
            if not found:
                raise RuntimeError(f'BLOCKED: PostgreSQL server/client tool missing: {name}')
            self.bins[name] = found
        # Runtime files only; unique private directory, not a pre-existing cluster.
        self.path = Path(tempfile.mkdtemp(prefix='cirrus-s01-09-', dir=self.tempdir))
        self.data = self.path / 'data'
        self.socket = self.path / 'socket'
        self.socket.mkdir(mode=0o700)
        # Ignore ambient connection/service/password settings. Never connect to a
        # user-selected database or execute ~/.psqlrc. Trust is private Unix only.
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('PG')}
        self.env.update(PGHOST=str(self.socket), PGPORT='5432', PGUSER='cirrus_test',
                        PGDATABASE='postgres', PGCONNECT_TIMEOUT='5', PGTZ='UTC',
                        PGPASSFILE=str(self.path / 'unused-passfile'))
        try:
            self.command('initdb', '-D', str(self.data), '--username=cirrus_test',
                         '--auth-local=trust', '--auth-host=reject', '--encoding=UTF8', '--no-locale')
            # No TCP listener; a unique private Unix socket prevents collisions.
            self.command('pg_ctl', '-D', str(self.data), '-l', str(self.path / 'server.log'),
                         '-o', shlex.join(['-F', '-h', '', '-k', str(self.socket), '-p', '5432']),
                         '-w', '-t', '20', 'start')
            self.sql('CREATE DATABASE cirrus_schema_test;')
            self.env['PGDATABASE'] = 'cirrus_schema_test'
            # subprocess uses the isolated cluster environment, never an ambient DSN.
            self.migrate()
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def command(self, name, *args, input=None):
        return subprocess.run([self.bins[name], *args], env=self.env, input=input,
                              text=True, capture_output=True, check=True, timeout=60).stdout

    def sql(self, sql):
        return self.command('psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', input=sql)

    def migrate(self):
        # Use the approved runner in a child with the cluster's private PGHOST.
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'database/migrate.py'),
                                 'apply', '--database', 'cirrus_schema_test'],
                                env=self.env, text=True, capture_output=True, timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr)

    def session(self):
        return PostgresSession(self.bins['psql'], self.env)

    def __exit__(self, exc_type, exc_value, traceback):
        if self.path is not None:
            try:
                # pg_ctl inspects ONLY the directory created by this object.
                # Also handles a start command that timed out after spawning.
                if (self.data / 'postmaster.pid').exists():
                    self.command('pg_ctl', '-D', str(self.data), '-m', 'immediate', '-w', '-t', '20', 'stop')
            finally:
                # Never remove files if the server is still running.
                if not (self.data / 'postmaster.pid').exists():
                    shutil.rmtree(self.path)
        return False


if __name__ == '__main__':
    env = dict(os.environ, CIRRUS_POSTGRES_TESTS='1')
    raise SystemExit(subprocess.call(
        [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests',
         '-p', 'test_postgresql*.py', '-v'], cwd=ROOT, env=env))
