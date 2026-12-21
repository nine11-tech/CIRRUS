#!/bin/sh
# S01-14 data smoke: connect to PostgreSQL and print only values that are the same on
# every fresh stack (no timestamps, OIDs or random IDs).
set -eu
PGPASSWORD="$(cat /run/secrets/postgres-password)"
export PGPASSWORD
exec psql -h postgres -U cirrus -d cirrus -X -q -A -t -v ON_ERROR_STOP=1 -f /smoke/data.sql
