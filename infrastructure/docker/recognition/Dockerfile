# S03 release image: the Recognition worker and its read API (services/recognition).
#
# Build from the repository root (Dockerfile.dockerignore sends only what this image needs):
#   python3 -B scripts/checks/service_images.py --build --service recognition   (make service-images)
#
# One image, two entry points: the default command is the Kafka worker
# (services.recognition.consumer); the chart runs the read API with
# command: python3 -B -m services.recognition.
#
# Every input is pinned: the three base images by digest (infrastructure/versions.toml) and the
# Python packages by the two locks services/recognition/HTTP.md names: Attendance's complete
# runtime lock (psycopg, contract tools, Kafka client, OpenCV, NumPy) and the recognition
# experiments lock (the OpenCV and NumPy pins the worker checks at startup). pip
# --require-hashes --no-deps, wheels only. No apt install: libpq and the libraries it links that
# the python base lacks are copied from the pinned PostgreSQL image (both Debian trixie, same
# libssl3t64).
#
# No model weights: the worker loads them from the read-only volume in
# CIRRUS_RECOGNITION_MODEL_CACHE and checks them against models.lock.json, which is in the image.
# The chart README's fill Job runs this image's feasibility.py to download them into that claim.

FROM postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a AS libpq
RUN set -eu; dir="$(dirname "$(readlink -f /usr/lib/*-linux-gnu/libpq.so.5)")"; mkdir -p "/out$dir"; \
    for name in libpq.so.5 libgssapi_krb5.so.2 libkrb5.so.3 libk5crypto.so.3 libkrb5support.so.0 \
                libcom_err.so.2 libkeyutils.so.1 libldap.so.2 liblber.so.2 libsasl2.so.2; do \
      cp -L "$dir/$name" "/out$dir/$name"; \
    done

FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS deps
ENV PYTHONDONTWRITEBYTECODE=1
COPY services/attendance/requirements.lock /locks/attendance.lock
COPY services/recognition/experiments/requirements.lock /locks/recognition-experiments.lock
RUN python3 -m pip install --require-hashes --no-deps --only-binary=:all: --no-compile --no-cache-dir --timeout=120 \
        --disable-pip-version-check --root-user-action=ignore --prefix=/install \
        -r /locks/attendance.lock -r /locks/recognition-experiments.lock \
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

# The repository layout the code expects (contracts/, the topic catalogue and the model lock are
# found from the code's own path; the fill Job imports services/recognition/experiments from the
# working directory), root-owned and read-only to the service user.
WORKDIR /opt/cirrus
COPY --chmod=u=rwX,go=rX contracts/ contracts/
COPY --chmod=u=rwX,go=rX infrastructure/kafka/topics.json infrastructure/kafka/
COPY --chmod=u=rwX,go=rX infrastructure/swift/ infrastructure/swift/
COPY --chmod=u=rwX,go=rX scripts/checks/contracts.py scripts/checks/
COPY --chmod=u=rwX,go=rX scripts/kafka/events.py scripts/kafka/retry.py scripts/kafka/
COPY --chmod=u=rwX,go=rX services/kafka_tls.py services/
COPY --chmod=u=rwX,go=rX services/auth/ services/auth/
COPY --chmod=u=rwX,go=rX services/observability/ services/observability/
COPY --chmod=u=rwX,go=rX services/recognition/ services/recognition/

# The chart's service user (serviceSecurity in charts/cirrus/values.yaml).
USER 10001:10001
# As PID 1 the service ignores SIGTERM (it installs no handler); it stops cleanly on SIGINT
# (KeyboardInterrupt). docker stop and containerd's CRI send the image's stop signal (#208).
STOPSIGNAL SIGINT
CMD ["python3", "-B", "-m", "services.recognition.consumer"]
