"""The environment variables libpq reads. A service that takes its DSN from one file refuses them.

Source: https://www.postgresql.org/docs/18/libpq-envars.html and libpq-oauth.html. Other PG names,
such as PGDATA, PG_MAJOR and PG_VERSION of the postgres image, are not read by libpq.
"""

LIBPQ_VARIABLES = frozenset({
    # Defaults of connection parameters.
    'PGAPPNAME', 'PGCHANNELBINDING', 'PGCLIENTENCODING', 'PGCONNECT_TIMEOUT', 'PGDATABASE', 'PGGSSDELEGATION',
    'PGGSSENCMODE', 'PGGSSLIB', 'PGHOST', 'PGHOSTADDR', 'PGKRBSRVNAME', 'PGLOADBALANCEHOSTS',
    'PGMAXPROTOCOLVERSION', 'PGMINPROTOCOLVERSION', 'PGOAUTHCAFILE', 'PGOPTIONS', 'PGPASSFILE', 'PGPASSWORD',
    'PGPORT', 'PGREQUIREAUTH', 'PGREQUIREPEER', 'PGSERVICE', 'PGSSLCERT', 'PGSSLCERTMODE', 'PGSSLCOMPRESSION',
    'PGSSLCRL', 'PGSSLCRLDIR', 'PGSSLKEY', 'PGSSLMAXPROTOCOLVERSION', 'PGSSLMINPROTOCOLVERSION', 'PGSSLMODE',
    'PGSSLNEGOTIATION', 'PGSSLROOTCERT', 'PGSSLSNI', 'PGTARGETSESSIONATTRS', 'PGUSER',
    # Read outside that table: files, session defaults, the old form of PGSSLMODE and OAuth debugging.
    'PGSERVICEFILE', 'PGSYSCONFDIR', 'PGLOCALEDIR', 'PGDATESTYLE', 'PGTZ', 'PGGEQO', 'PGREQUIRESSL', 'PGOAUTHDEBUG',
})


def set_variables(environment):
    """The sorted names of the libpq variables set in this environment, also empty ones. Never a value."""
    return sorted(LIBPQ_VARIABLES.intersection(environment))
