# S03-11 migrations image: database/migrate.py and database/roles.py with the psql client.
# Built and checked from the repository root, reproducibly, with the pinned BuildKit
# (Dockerfile.dockerignore sends only what the two Jobs run):
#   python3 -B scripts/checks/service_images.py --build --rebuild --also migrations
#
# No package installs: the base is the pinned PostgreSQL image (psql 18, the server's version),
# and the Python 3.12 interpreter is copied from the pinned python image. Both are Debian
# trixie, so the interpreter's libraries (libc, libm, libcrypto, zlib) are already in the base.
# The interpreter finds libpython through its own relative path (../lib), so no ldconfig.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS python

FROM postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a

COPY --from=python /usr/local/bin/python3.12 /usr/local/bin/python3.12
COPY --from=python /usr/local/lib/libpython3.12.so.1.0 /usr/local/lib/libpython3.12.so.1.0
COPY --from=python /usr/local/lib/python3.12 /usr/local/lib/python3.12
RUN ln -s python3.12 /usr/local/bin/python3 \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip* /usr/local/lib/python3.12/ensurepip \
              /usr/local/lib/python3.12/idlelib /usr/local/lib/python3.12/tkinter \
              /usr/local/lib/python3.12/test

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# Only what the two Jobs run, root-owned and read-only to the Jobs' user. migrate.py and roles.py
# find their SQL next to themselves. (database/rollback/ is not here: the chart runs apply only.)
WORKDIR /opt/cirrus
COPY --chmod=u=rwX,go=rX database/migrate.py database/roles.py database/
COPY --chmod=u=rwX,go=rX database/migrations/ database/migrations/
COPY --chmod=u=rwX,go=rX database/roles/ database/roles/
# The chart's Job user (serviceSecurity in charts/cirrus/values.yaml).
USER 10001:10001
# Not the PostgreSQL server entrypoint: this image runs one-shot commands.
ENTRYPOINT []
CMD ["python3", "-B", "database/migrate.py", "--help"]
