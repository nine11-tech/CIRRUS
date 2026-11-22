"""S01-09 opt-in integration checks: own temporary cluster, never a supplied DSN.

Requires local PostgreSQL server/client tools and a non-root Unix user. No Docker,
downloads, service discovery, existing socket, user database or external network.
"""
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


class TemporaryPostgres:
    def __init__(self):
        self.path = None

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
        self.path = Path(tempfile.mkdtemp(prefix='cirrus-s01-09-'))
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
            self.command('psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f', str(ROOT / 'database/apply.sql'))
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def command(self, name, *args, input=None):
        return subprocess.run([self.bins[name], *args], env=self.env, input=input,
                              text=True, capture_output=True, check=True, timeout=60).stdout

    def sql(self, sql):
        return self.command('psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', input=sql)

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
         '-p', 'test_postgresql_schema.py', '-v'], cwd=ROOT, env=env))
