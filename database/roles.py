#!/usr/bin/env python3
"""S03-11 service login roles: one role per database/roles/<role>.sql, its grants in that file.

    python3 -B database/roles.py apply --database cirrus --login ROLE=DSN_FILE [--login ...]
    python3 -B database/roles.py check

`apply` runs after database/migrate.py, as the bootstrap user, with the same libpq settings
(PGHOST, PGUSER, PGPASSWORD...). Each --login names the DSN file the service itself reads, so
one Secret holds the role's password: the role is the DSN's user, and the role's password is
set to the DSN's password. The password reaches PostgreSQL only as a SCRAM-SHA-256 verifier
computed here, on psql's stdin, never on a command line or in plain text.

Every role is rebuilt in one transaction: LOGIN with no other attribute, no role membership
in either direction, every privilege on the application schemas revoked, then exactly the
grants in its file. A grant removed from a file is therefore revoked on the next run.
NOINHERIT alone would not be enough: a login that is a member of another role can still
SET ROLE to it, and a role that is a member of the login can act as it, so every membership
the role holds, and every membership in it, is revoked (from whichever grantor), and the run
fails if one remains. The catalogue grants no memberships. A role the catalogue does not list
is never altered (it only loses a membership in or of a catalogue role), and a --login set
that differs from the catalogue fails before anything runs.

`check` validates the catalogue offline (names, and that each file holds only GRANT ... ON
statements for its own role: object privileges, never a role membership).
"""
import argparse
import base64
import hashlib
import hmac
from pathlib import Path
import os
import re
import secrets
import stat
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
ROLES = ROOT / 'roles'
# Application schemas the runner revokes on before granting: one per migrations folder.
SCHEMAS = tuple(sorted(p.name for p in (ROOT / 'migrations').iterdir() if p.is_dir()))
ROLE_NAME = re.compile(r'^[a-z][a-z0-9_]{0,62}$')
DATABASE_NAME = re.compile(r'^[a-z][a-z0-9_]{0,62}$')
# The repository's login-key shape (tests/integration/checkpoint1_postgres.py): URL-safe, so
# SASLprep leaves it unchanged and the verifier computed here is the one PostgreSQL expects.
LOGIN_KEY_SHAPE = re.compile(r'^[A-Za-z0-9_-]{16,128}$')
SCRAM_ITERATIONS = 4096
GRANT = re.compile(r'^GRANT\s[^;]*\sTO\s+([a-z][a-z0-9_]*)\s*;$', re.S)
# An object privilege names its object: "GRANT <role> TO <role>;" (a membership) has no ON.
GRANT_ON = re.compile(r'^GRANT\s.*?\sON\s', re.S | re.I)


class RoleError(ValueError):
    pass


def catalogue(folder=ROLES):
    """{role: grant SQL} from <folder>/<role>.sql, checked: GRANT statements to that role only."""
    roles = {}
    for path in sorted(Path(folder).glob('*.sql')):
        role = path.stem
        if not ROLE_NAME.fullmatch(role):
            raise RoleError(f'{path.name}: role names are lower-case identifiers')
        if role in SCHEMAS:
            raise RoleError(f'{path.name}: a role must not share a schema name')
        text = path.read_text(encoding='utf-8')
        statements = [s.strip() + ';' for s in strip_comments(text).split(';') if s.strip()]
        if not statements:
            raise RoleError(f'{path.name}: no grants')
        for statement in statements:
            match = GRANT.fullmatch(statement)
            if not match or match.group(1) != role:
                raise RoleError(f'{path.name}: only "GRANT ... TO {role};" statements are allowed: '
                                f'{statement[:80]!r}')
            if not GRANT_ON.match(statement):
                raise RoleError(f'{path.name}: only object privileges ("GRANT ... ON ..."), '
                                f'never a role membership: {statement[:80]!r}')
            if re.search(r'\b(WITH\s+GRANT\s+OPTION|ALL\s+PRIVILEGES|ALL\s+TABLES|SCHEMA\s+public)\b',
                         statement, re.I):
                raise RoleError(f'{path.name}: grant options, ALL and the public schema are not allowed')
        roles[role] = '\n'.join(statements)
    if not roles:
        raise RoleError(f'{folder}: no roles')
    return roles


def strip_comments(text):
    return '\n'.join(line.split('--', 1)[0] for line in text.splitlines())


def read_private(path):
    """The DSN file as the credential installer writes it: a regular file, owner-only."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        raise RoleError(f'{path}: cannot open ({error.strerror})') from None
    with os.fdopen(fd, encoding='utf-8') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise RoleError(f'{path}: must be a regular file readable by its owner only')
        text = handle.read().strip()
    if not text or '\n' in text:
        raise RoleError(f'{path}: must hold one DSN line')
    return text


def dsn_login(dsn):
    """(user, password) from a libpq URI or key=value connection string."""
    if dsn.startswith(('postgresql://', 'postgres://')):
        parts = urlsplit(dsn)
        user, password = unquote(parts.username or ''), unquote(parts.password or '')
    else:
        fields = conninfo_fields(dsn)
        user, password = fields.get('user', ''), fields.get('password', '')
    if not user or not password:
        raise RoleError('the DSN must name a user and a password')
    return user, password


def conninfo_fields(text):
    """libpq key=value parsing: values may be single-quoted, with \\ escapes."""
    fields, i = {}, 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i == len(text):
            break
        match = re.match(r'([a-z_]+)\s*=\s*', text[i:])
        if not match:
            raise RoleError('the DSN is not a key=value connection string')
        key, i = match.group(1), i + match.end()
        value = []
        if i < len(text) and text[i] == "'":
            i += 1
            while i < len(text) and text[i] != "'":
                if text[i] == '\\' and i + 1 < len(text):
                    i += 1
                value.append(text[i])
                i += 1
            if i == len(text):
                raise RoleError('the DSN has an unterminated quoted value')
            i += 1
        else:
            while i < len(text) and not text[i].isspace():
                if text[i] == '\\' and i + 1 < len(text):
                    i += 1
                value.append(text[i])
                i += 1
        fields[key] = ''.join(value)
    return fields


def scram_verifier(password, salt=None, iterations=SCRAM_ITERATIONS):
    """PostgreSQL's SCRAM-SHA-256 verifier (RFC 5802/7677), as pg_authid stores it."""
    if not LOGIN_KEY_SHAPE.fullmatch(password):
        raise RoleError('database passwords must be 16-128 URL-safe characters')
    salt = salt if salt is not None else secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('ascii'), salt, iterations)
    client_key = hmac.new(salted, b'Client Key', hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b'Server Key', hashlib.sha256).digest()
    return (f'SCRAM-SHA-256${iterations}:{b64(salt)}'
            f'${b64(stored_key)}:{b64(server_key)}')


def b64(raw):
    return base64.b64encode(raw).decode('ascii')


def literal(value):
    if '\x00' in value:
        raise RoleError('invalid SQL literal')
    return "'" + value.replace("'", "''") + "'"


def membership_sql(role):
    """Revoke every membership `role` holds and every membership in `role`, then fail if any
    remains. Each is revoked GRANTED BY its own grantor: since PostgreSQL 16 a membership can
    be granted several times by different grantors, and a plain REVOKE removes only one."""
    name = literal(role)
    where = f'member.rolname = {name} OR granted.rolname = {name}'
    joins = ('FROM pg_auth_members a JOIN pg_roles granted ON granted.oid = a.roleid '
             'JOIN pg_roles member ON member.oid = a.member '
             'JOIN pg_roles grantor ON grantor.oid = a.grantor')
    return f"""DO $members$
DECLARE m record;
BEGIN
    FOR m IN SELECT granted.rolname AS granted, member.rolname AS member, grantor.rolname AS grantor
             {joins} WHERE {where}
    LOOP
        EXECUTE format('REVOKE %I FROM %I GRANTED BY %I', m.granted, m.member, m.grantor);
    END LOOP;
    IF EXISTS (SELECT 1 {joins} WHERE {where}) THEN
        RAISE EXCEPTION 'role % still has a role membership', {name};
    END IF;
END $members$;"""


def role_sql(database, role, grants, verifier):
    """One role, rebuilt: attributes, password, no memberships, no privileges, then its grants."""
    revoke = '\n'.join(
        f'REVOKE ALL ON SCHEMA {schema} FROM {role};\n'
        f'REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role};\n'
        f'REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {role};\n'
        f'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {schema} FROM {role};'
        for schema in SCHEMAS)
    return f"""DO $roles$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {literal(role)}) THEN
        CREATE ROLE {role};
    END IF;
END $roles$;
ALTER ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION
    NOBYPASSRLS CONNECTION LIMIT 20 PASSWORD {literal(verifier)};
{membership_sql(role)}
REVOKE ALL ON SCHEMA public FROM {role};
{revoke}
GRANT CONNECT ON DATABASE {database} TO {role};
{grants}
"""


def plan(database, logins, roles):
    """The whole transaction. logins: {role: DSN file}."""
    if not DATABASE_NAME.fullmatch(database):
        raise RoleError('--database must be a lower-case identifier')
    missing, extra = sorted(set(roles) - set(logins)), sorted(set(logins) - set(roles))
    if missing or extra:
        raise RoleError(f'--login must cover the catalogue exactly (missing {missing}, unknown {extra})')
    parts = [f'REVOKE ALL ON DATABASE {database} FROM PUBLIC;']
    for role in sorted(roles):
        user, password = dsn_login(read_private(logins[role]))
        if user != role:
            raise RoleError(f'{logins[role]}: the DSN user is {user!r}, expected {role!r}')
        parts.append(role_sql(database, role, roles[role], scram_verifier(password)))
    return '\n'.join(parts)


def apply(database, logins, psql='psql', folder=ROLES):
    sql = plan(database, logins, catalogue(folder))
    result = subprocess.run([psql, '-X', '-qAt', '-1', '-v', 'ON_ERROR_STOP=1', '--dbname', database],
                            input=sql, text=True, capture_output=True, timeout=120)
    if result.returncode:
        # psql echoes the failing statement only with ECHO set; the verifier is not a password,
        # but print the error line alone anyway.
        raise RoleError((result.stderr.strip().splitlines() or ['psql failed'])[0])
    return sorted(logins)


def parse_logins(values):
    logins = {}
    for value in values:
        role, sep, path = value.partition('=')
        if not sep or not ROLE_NAME.fullmatch(role) or not path or role in logins:
            raise RoleError(f'--login {value!r}: expected ROLE=DSN_FILE, once per role')
        logins[role] = path
    return logins


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('apply')
    run.add_argument('--database', required=True)
    run.add_argument('--login', action='append', default=[], metavar='ROLE=DSN_FILE')
    sub.add_parser('check')
    args = parser.parse_args(argv)
    try:
        if args.command == 'check':
            names = sorted(catalogue())
            print(f'PASS: database roles {", ".join(names)}')
            return 0
        done = apply(args.database, parse_logins(args.login))
        print(f'roles applied: {", ".join(done)}')
        return 0
    except (RoleError, OSError, subprocess.TimeoutExpired) as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
