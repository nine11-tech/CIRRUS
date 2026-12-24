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

SCHEMA = 'notifications'
# The receipts, request and inbox keys still decide; the lock only orders the writers.
WRITE_LOCK = 0x4E54464E  # "NTFN"
# SQLSTATEs that can go away by themselves: lock_timeout, serialization failure, deadlock.
TRANSIENT_STATES = frozenset({'55P03', '40001', '40P01'})
TABLES = ('receipts', 'requests', 'inbox', 'outbox', 'quarantine', 'dead_letters')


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


def connect(dsn, *, lock_timeout_seconds, connect_timeout=5):
    """Open the service's connection and check it before anything is read from Kafka."""
    import psycopg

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
    """Refuse a role that could do more than the notifications_worker grants, and a database
    the notifications migration has not reached."""
    role = raw.execute('SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb '
                       'FROM pg_roles WHERE rolname = current_user').fetchone()
    if role is None or role['rolsuper'] or role['rolbypassrls'] or role['rolcreaterole'] or role['rolcreatedb']:
        raise UnsafeDatabase('the database role must be the notifications service login, '
                             'not a superuser or a role that can create roles or databases')
    if any(raw.execute('SELECT to_regclass(%s) IS NULL AS missing', (f'{SCHEMA}.{table}',)).fetchone()['missing']
           for table in TABLES):
        raise UnsafeDatabase('the notifications schema is missing: run database/migrate.py apply first')
    # The schema's owner has CREATE too: a service that can change its own tables is refused.
    if raw.execute("SELECT has_schema_privilege(%s, 'CREATE') AS can", (SCHEMA,)).fetchone()['can']:
        raise UnsafeDatabase('the database role can create objects in the notifications schema; '
                             'use the service login (database/roles/notifications_worker.sql)')


def transient(error):
    return getattr(error, 'sqlstate', None) in TRANSIENT_STATES
