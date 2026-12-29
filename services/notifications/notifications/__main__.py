"""Run the notifications consumers.

    python3 -m notifications --bootstrap HOST:PORT --db PATH     local: SQLite, plaintext Kafka
    python3 -B -m services.notifications.notifications --from-environment     the deployed service

`--from-environment` builds the service from its settings only, and refuses to start when one is
missing or unsafe, before it reads a record:

- KAFKA_BOOTSTRAP_SERVERS: comma-separated host:port;
- CIRRUS_KAFKA_CA_FILE: required here, so the service never talks to Kafka in plaintext
  (services/kafka_tls.py checks the file and turns on TLS with host-name checking);
- CIRRUS_NOTIFICATIONS_DSN_FILE: the PostgreSQL DSN of the notifications_worker role, an
  owner-only (0400/0600), single-link regular file that is not a symlink. The connection is
  refused if its role is a superuser, can create roles or databases, can create objects in the
  notifications schema, or the schema is not migrated (postgres.check).

It needs no Keystone setting: it serves no HTTP API yet (the inbox API is S02-04), only the two
consumer groups.
"""
import argparse
import os
import re
import stat

from . import postgres, runner, store
from services import kafka_tls
from services.observability.config import from_environment

BOOTSTRAP = 'KAFKA_BOOTSTRAP_SERVERS'
DSN_FILE = 'CIRRUS_NOTIFICATIONS_DSN_FILE'
MAX_DSN_BYTES = 16 * 1024
HOST_PORT = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252}[A-Za-z0-9])?:[0-9]{1,5}')


class ConfigurationError(ValueError):
    """A setting is missing or unsafe; nothing was started."""


def required(environ, name):
    value = environ.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise ConfigurationError(f'{name} must be set')
    return value


def bootstrap_servers(environ):
    value = required(environ, BOOTSTRAP)
    servers = value.split(',')
    if not all(HOST_PORT.fullmatch(s) and 1 <= int(s.rsplit(':', 1)[1]) <= 65535 for s in servers):
        raise ConfigurationError(f'{BOOTSTRAP} must be comma-separated host:port')
    return value


def private_text_file(path):
    """The file's text, if the credential installer could have written it: see the module docstring."""
    if not os.path.isabs(path):
        raise ConfigurationError(f'{DSN_FILE} must be an absolute path')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ConfigurationError(f'{DSN_FILE} cannot be opened (missing, or a symlink)') from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1):
            raise ConfigurationError(f'{DSN_FILE} must be a regular file owned by the service user, '
                                     'mode 0400 or 0600, with one link')
        content = os.read(fd, MAX_DSN_BYTES + 1)
    finally:
        os.close(fd)
    if len(content) > MAX_DSN_BYTES:
        raise ConfigurationError(f'{DSN_FILE} is too large')
    try:
        text = content.decode('utf-8').strip()
    except UnicodeError:
        raise ConfigurationError(f'{DSN_FILE} is not UTF-8') from None
    if not text or '\n' in text:
        raise ConfigurationError(f'{DSN_FILE} must hold one DSN line')
    return text


def settings(environ):
    """(bootstrap, DSN) from the environment, all checked before any connection is made."""
    # libpq would complete the DSN from these (postgres.require_whole_dsn): names only, no values.
    names = postgres.libpq_variables(environ)
    if names:
        raise ConfigurationError(f'PostgreSQL environment variables are set ({", ".join(names)}): unset them; '
                                 f'{DSN_FILE} must hold the whole connection')
    bootstrap = bootstrap_servers(environ)
    required(environ, kafka_tls.CA_FILE_NAME)
    try:
        kafka_tls.client_settings(environ)
    except ValueError as error:
        raise ConfigurationError(str(error)) from None
    return bootstrap, private_text_file(required(environ, DSN_FILE))


def kafka_module():
    try:
        import confluent_kafka
    except ImportError:
        raise SystemExit('confluent-kafka is not installed: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    return confluent_kafka


def main(argv=None, environ=None, *, kafka=None, connect_postgres=store.connect_postgres, run=runner.run):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog='notifications', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--from-environment', action='store_true',
                      help='the deployed service: PostgreSQL and Kafka over TLS, from the settings above')
    mode.add_argument('--bootstrap', help='local: Kafka bootstrap server, for example localhost:9092')
    parser.add_argument('--db', help='local: SQLite database file (created if missing)')
    args = parser.parse_args(argv)
    telemetry = from_environment('notifications', environ)
    if args.from_environment:
        if args.db is not None:
            parser.error('--db is the local SQLite mode; --from-environment uses PostgreSQL')
        try:
            bootstrap, dsn = settings(environ)
        except ConfigurationError as error:
            raise SystemExit(f'FAIL: {error}')
        kafka = kafka or kafka_module()
        try:
            conn = connect_postgres(dsn)
        except postgres.MalformedDsn:
            raise SystemExit('FAIL: the file of CIRRUS_NOTIFICATIONS_DSN_FILE must hold a PostgreSQL DSN') from None
        except postgres.IncompleteDsn as error:
            raise SystemExit(f'FAIL: {DSN_FILE}: {error}') from None
    else:
        if args.db is None:
            parser.error('--bootstrap needs --db')
        bootstrap = args.bootstrap
        kafka = kafka or kafka_module()
        try:
            conn = store.connect(args.db)
        except store.IncompatibleDatabase as error:
            raise SystemExit(f'FAIL: {args.db}: {error}')
    try:
        run(kafka, bootstrap, conn, telemetry=telemetry)
    finally:
        conn.close()


if __name__ == '__main__':
    main()
