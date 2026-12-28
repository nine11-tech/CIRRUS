# S03 release image: the Auth API (services/auth).
#
# Build from the repository root (Dockerfile.dockerignore sends only what this image needs):
#   python3 -B scripts/checks/service_images.py --build --service auth   (make service-images)
#
# Every input is pinned: the python base by digest (infrastructure/versions.toml) and the
# Python packages by the hash-locked contract-tools lock (pip --require-hashes --no-deps,
# wheels only). Auth uses no database, so it needs no libpq.

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS deps
ENV PYTHONDONTWRITEBYTECODE=1
COPY tests/contracts/requirements.lock /locks/contracts.lock
RUN python3 -m pip install --require-hashes --no-deps --only-binary=:all: --no-compile --no-cache-dir --timeout=120 \
        --disable-pip-version-check --root-user-action=ignore --prefix=/install \
        -r /locks/contracts.lock \
    && PYTHONPATH=/install/lib/python3.12/site-packages python3 -m pip check --disable-pip-version-check

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY --from=deps /install/ /usr/local/
# Drop pip and what a service never runs. The base keeps sh, rm and cat: the chart's
# credential-file init container runs in the service image.
RUN rm -rf /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 /usr/local/bin/idle* \
           /usr/local/lib/python3.12/site-packages/pip /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
           /usr/local/lib/python3.12/ensurepip /usr/local/lib/python3.12/idlelib \
           /usr/local/lib/python3.12/tkinter /usr/local/lib/python3.12/test

# The repository layout the code expects (it finds contracts/ from its own path), root-owned and
# read-only to the service user.
WORKDIR /opt/cirrus
COPY --chmod=u=rwX,go=rX contracts/ contracts/
COPY --chmod=u=rwX,go=rX scripts/checks/contracts.py scripts/checks/
COPY --chmod=u=rwX,go=rX services/startup.py services/
COPY --chmod=u=rwX,go=rX services/observability/ services/observability/
COPY --chmod=u=rwX,go=rX services/auth/ services/auth/

# The chart's service user (serviceSecurity in charts/cirrus/values.yaml).
USER 10001:10001
EXPOSE 8080
CMD ["python3", "-B", "-m", "services.auth"]
