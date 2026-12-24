"""The deployed adapter: the notifications schema in PostgreSQL (database/migrations/notifications).

The handlers and the store keep one set of SQL for both adapters: `?` placeholders, unqualified
table names and `INSERT ... ON CONFLICT DO NOTHING`, which SQLite and PostgreSQL both accept.
`Connection` gives a psycopg connection the few sqlite3 methods they use:

- `execute(sql, params)`: `?` becomes `%s`; a row reads by name or position, and `dict(row)` works;
- `executemany(sql, rows)`;
- `transaction()`: one transaction that first takes a transaction-level advisory lock. Every
  write transaction of this service takes the same lock, so writers are serialized as SQLite's
  `BEGIN IMMEDIATE` serializes them: two consumers handling the same event at once still see
  each other's receipt instead of failing on its key.

The session runs with `search_path` set to the notifications schema only, so a table name
cannot resolve to another schema, and with `lock_timeout` equal to the SQLite busy timeout: a
lock not granted in that time raises an error the runner retries (`transient`).

A lost connection is not transient here: the service stops without committing the record's
offset, and the restarted pod reads the record again (the receipt makes that a no-op).
"""
from contextlib import contextmanager
import os

SCHEMA = 'notifications'
# The receipts, request and inbox keys still decide; the lock only orders the writers.
WRITE_LOCK = 0x4E54464E  # "NTFN"
# SQLSTATEs that can go away by themselves: lock_timeout, serialization failure, deadlock.
TRANSIENT_STATES = frozenset({'55P03', '40001', '40P01'})
TABLES = ('receipts', 'requests', 'inbox', 'outbox', 'quarantine', 'dead_letters')
# The deployed login (database/roles/notifications_worker.sql) and exactly its rights. Startup
# refuses any other identity, and these rights, more or fewer, before it consumes anything.
LOGIN = 'notifications_worker'
RIGHTS = {
    'receipts': frozenset({'SELECT', 'INSERT'}),
    'requests': frozenset({'SELECT', 'INSERT', 'UPDATE (status)'}),
    'inbox': frozenset({'SELECT', 'INSERT'}),
    'outbox': frozenset({'SELECT', 'INSERT', 'UPDATE (published_at)'}),
    'quarantine': frozenset({'INSERT'}),
    'dead_letters': frozenset({'SELECT', 'INSERT', 'UPDATE (sent_at)'}),
}
# Table privileges, then column privileges the table-level ones do not already cover.
RIGHTS_SQL = """
SELECT p AS granted FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p
 WHERE has_table_privilege(%(table)s::regclass, p)
UNION ALL
SELECT p || ' (' || a.attname || ')' FROM pg_attribute a, unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p
 WHERE a.attrelid = %(table)s::regclass AND a.attnum > 0 AND NOT a.attisdropped
   AND has_column_privilege(a.attrelid, a.attnum, p) AND NOT has_table_privilege(a.attrelid, p)
"""


class Row(dict):
    """A row as sqlite3.Row reads it: by column name, or by position (`fetchone()[0]`)."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def row_factory(cursor):
    names = [column.name for column in cursor.description or ()]
    return lambda values: Row(zip(names, values))


class Connection:
    """A psycopg connection in autocommit mode, used through the sqlite3-shaped methods above."""

    def __init__(self, raw):
        self.raw = raw

    @staticmethod
    def translate(sql):
        if '%' in sql:  # psycopg would read it as a placeholder; this service's SQL never has one.
            raise ValueError('notifications SQL must not contain %')
        return sql.replace('?', '%s')

    def execute(self, sql, params=()):
        return self.raw.execute(self.translate(sql), tuple(params))

    def executemany(self, sql, rows):
        with self.raw.cursor() as cursor:
            cursor.executemany(self.translate(sql), [tuple(row) for row in rows])

    @contextmanager
    def transaction(self):
        with self.raw.transaction():
            self.raw.execute('SELECT pg_advisory_xact_lock(%s)', (WRITE_LOCK,))
            yield self

    def close(self):
        self.raw.close()


class UnsafeDatabase(RuntimeError):
    """The connection works, but this service must not run with it."""


class MalformedDsn(ValueError):
    """The DSN does not parse. The message never quotes it: psycopg's own error can."""


class IncompleteDsn(ValueError):
    """The DSN leaves a field for libpq to fill in from elsewhere. Messages name keys and
    variables, never values."""


# libpq fills any field the DSN leaves out from its PG* variables, ~/.pgpass (PGPASSFILE) and the
# service file (PGSERVICE, PGSERVICEFILE). The service's DSN must be the whole connection.
REQUIRED_KEYS = ('host', 'dbname', 'user', 'password')
FORBIDDEN_KEYS = ('service', 'passfile')


# The variables libpq reads: every name in the PostgreSQL 18 docs (libpq-envars.html, 32.15),
# plus PGOAUTHCAFILE, which libpq 19's PQconndefaults() reports. Other PG* names (PGDATA,
# PG_MAJOR, PG_VERSION in the postgres image) mean nothing to libpq and are allowed.
# tests/test_notifications_main.py fails if the installed libpq reports a variable not listed.
LIBPQ_VARIABLES = frozenset({
    # Connection parameters.
    'PGHOST', 'PGSSLNEGOTIATION', 'PGHOSTADDR', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD',
    'PGPASSFILE', 'PGREQUIREAUTH', 'PGCHANNELBINDING', 'PGSERVICE', 'PGSERVICEFILE', 'PGOPTIONS',
    'PGAPPNAME', 'PGSSLMODE', 'PGREQUIRESSL', 'PGSSLCOMPRESSION', 'PGSSLCERT', 'PGSSLKEY',
    'PGSSLCERTMODE', 'PGSSLROOTCERT', 'PGSSLCRL', 'PGSSLCRLDIR', 'PGSSLSNI', 'PGREQUIREPEER',
    'PGSSLMINPROTOCOLVERSION', 'PGSSLMAXPROTOCOLVERSION', 'PGGSSENCMODE', 'PGKRBSRVNAME', 'PGGSSLIB',
    'PGGSSDELEGATION', 'PGCONNECT_TIMEOUT', 'PGCLIENTENCODING', 'PGTARGETSESSIONATTRS',
    'PGLOADBALANCEHOSTS', 'PGMINPROTOCOLVERSION', 'PGMAXPROTOCOLVERSION', 'PGOAUTHCAFILE',
    # Session defaults, and libpq's own files.
    'PGDATESTYLE', 'PGTZ', 'PGGEQO', 'PGSYSCONFDIR', 'PGLOCALEDIR',
})


def libpq_variables(environ):
    """The libpq variables set, by name: libpq reads them for whatever the DSN leaves out."""
    return sorted(name for name in environ if name in LIBPQ_VARIABLES)


def require_whole_dsn(params, environ):
    names = libpq_variables(environ)
    if names:
        raise IncompleteDsn(f'PostgreSQL environment variables are set ({", ".join(names)}): unset them; '
                            'the DSN file must hold the whole connection')
    missing = [key for key in REQUIRED_KEYS if not params.get(key)]
    if missing:
        raise IncompleteDsn(f'the DSN must name {", ".join(missing)} itself')
    given = [key for key in FORBIDDEN_KEYS if key in params]
    if given:
        raise IncompleteDsn(f'the DSN must not name {", ".join(given)}: no file may complete it')


def connect(dsn, *, lock_timeout_seconds, connect_timeout=5):
    """Open the service's connection and check it before anything is read from Kafka."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    try:
        params = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        # from None: neither this message nor a chained traceback carries any part of the DSN.
        raise MalformedDsn('the PostgreSQL DSN does not parse (its text is not shown)') from None
    # The process environment is what libpq reads. With the password given, libpq never opens
    # a password file; with no service named and no libpq variable, it never reads a service file.
    require_whole_dsn(params, os.environ)

    raw = psycopg.connect(dsn, autocommit=True, row_factory=row_factory, connect_timeout=connect_timeout)
    try:
        raw.execute(f'SET search_path TO {SCHEMA}')
        raw.execute(f"SET lock_timeout = '{int(lock_timeout_seconds)}s'")
        check(raw)
    except BaseException:
        raw.close()
        raise
    return Connection(raw)


def check(raw):
    """Refuse any identity but notifications_worker, a role that could do more or less than its
    grants, and a database the notifications migration has not reached."""
    role = raw.execute('SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb '
                       'FROM pg_roles WHERE rolname = current_user').fetchone()
    if role is None or role['rolsuper'] or role['rolbypassrls'] or role['rolcreaterole'] or role['rolcreatedb']:
        raise UnsafeDatabase('the database role must be the notifications service login, '
                             'not a superuser or a role that can create roles or databases')
    # session_user too: a session that logged in as another role (a superuser, say) and switched
    # with SET ROLE could switch back.
    who = raw.execute('SELECT session_user AS session, current_user AS current').fetchone()
    if (who['session'], who['current']) != (LOGIN, LOGIN):
        raise UnsafeDatabase(f'the database login must be {LOGIN} (database/roles/{LOGIN}.sql), not '
                             f"{who['session']!r} acting as {who['current']!r}")
    if any(raw.execute('SELECT to_regclass(%s) IS NULL AS missing', (f'{SCHEMA}.{table}',)).fetchone()['missing']
           for table in TABLES):
        raise UnsafeDatabase('the notifications schema is missing: run database/migrate.py apply first')
    for table in TABLES:
        given = {row['granted'] for row in raw.execute(RIGHTS_SQL, {'table': f'{SCHEMA}.{table}'}).fetchall()}
        if given != RIGHTS[table]:
            raise UnsafeDatabase(f'{LOGIN} rights on {SCHEMA}.{table} are {sorted(given)}, expected '
                                 f'{sorted(RIGHTS[table])}: apply database/roles/{LOGIN}.sql')
    # The schema's owner has CREATE too: a service that can change its own tables is refused.
    if raw.execute("SELECT has_schema_privilege(%s, 'CREATE') AS can", (SCHEMA,)).fetchone()['can']:
        raise UnsafeDatabase('the database role can create objects in the notifications schema; '
                             'use the service login (database/roles/notifications_worker.sql)')


def transient(error):
    return getattr(error, 'sqlstate', None) in TRANSIENT_STATES
