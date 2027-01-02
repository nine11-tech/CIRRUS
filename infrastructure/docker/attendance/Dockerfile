# S03 release image: the Attendance API and its finalization dispatcher (services/attendance).
#
# Build from the repository root (Dockerfile.dockerignore sends only what this image needs):
#   python3 -B scripts/checks/service_images.py --build --service attendance   (make service-images)
#
# Every input is pinned: the three base images by digest (infrastructure/versions.toml) and the
# Python packages by services/attendance/requirements.lock, Attendance's complete runtime lock
# (pip --require-hashes --no-deps, wheels only). It includes OpenCV: the upload path decodes
# photos with services/recognition/image_policy.py. No apt install: psycopg is pure Python and
# loads libpq, which the python base lacks, so libpq and the libraries it links that the python
# base lacks are copied from the pinned PostgreSQL image (both Debian trixie, same libssl3t64).
#
# The default command is the entry point on dev. The chart may add --factory and --mode
# (runtime_main in services/attendance/__main__.py); the image only has to hold the code.

FROM postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a AS libpq
RUN set -eu; dir="$(dirname "$(readlink -f /usr/lib/*-linux-gnu/libpq.so.5)")"; mkdir -p "/out$dir"; \
    for name in libpq.so.5 libgssapi_krb5.so.2 libkrb5.so.3 libk5crypto.so.3 libkrb5support.so.0 \
                libcom_err.so.2 libkeyutils.so.1 libldap.so.2 liblber.so.2 libsasl2.so.2; do \
      cp -L "$dir/$name" "/out$dir/$name"; \
    done

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS deps
ENV PYTHONDONTWRITEBYTECODE=1
COPY services/attendance/requirements.lock /locks/attendance.lock
RUN python3 -m pip install --require-hashes --no-deps --only-binary=:all: --no-compile --no-cache-dir --timeout=120 \
        --disable-pip-version-check --root-user-action=ignore --prefix=/install \
        -r /locks/attendance.lock \
    && PYTHONPATH=/install/lib/python3.12/site-packages python3 -m pip check --disable-pip-version-check

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY --from=libpq /out/ /
COPY --from=deps /install/ /usr/local/
# Register libpq (psycopg finds it through the loader cache), then drop pip and what a service
# never runs. The base keeps sh, rm and cat: the chart's credential-file init container needs them.
RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache \
    && rm -rf /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 /usr/local/bin/idle* \
              /usr/local/lib/python3.12/site-packages/pip /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
              /usr/local/lib/python3.12/ensurepip /usr/local/lib/python3.12/idlelib \
              /usr/local/lib/python3.12/tkinter /usr/local/lib/python3.12/test

# The repository layout the code expects (it finds contracts/ and the topic catalogue from its
# own path), root-owned and read-only to the service user.
WORKDIR /opt/cirrus
COPY --chmod=u=rwX,go=rX contracts/ contracts/
COPY --chmod=u=rwX,go=rX infrastructure/kafka/topics.json infrastructure/kafka/
COPY --chmod=u=rwX,go=rX infrastructure/swift/ infrastructure/swift/
COPY --chmod=u=rwX,go=rX scripts/checks/contracts.py scripts/checks/
COPY --chmod=u=rwX,go=rX scripts/kafka/events.py scripts/kafka/
COPY --chmod=u=rwX,go=rX scripts/kafka/retry.py scripts/kafka/
COPY --chmod=u=rwX,go=rX services/startup.py services/libpq_env.py services/kafka_tls.py services/retention.py services/
COPY --chmod=u=rwX,go=rX services/auth/ services/auth/
COPY --chmod=u=rwX,go=rX services/observability/ services/observability/
COPY --chmod=u=rwX,go=rX services/recognition/image_policy.py services/recognition/
COPY --chmod=u=rwX,go=rX services/attendance/ services/attendance/

# The chart's service user (serviceSecurity in charts/cirrus/values.yaml).
USER 10001:10001
# The chart's commands (--factory, #202) handle SIGTERM and SIGINT alike; the bare default command
# (main()) stops only on SIGINT as PID 1. SIGINT stops both cleanly (#208).
STOPSIGNAL SIGINT
EXPOSE 8080
CMD ["python3", "-B", "-m", "services.attendance"]
