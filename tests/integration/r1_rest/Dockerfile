# Local image for the R1 REST harness only (--attendance-image). It is not a service image.
# It holds Python and the locked dependencies; the runner mounts the checkout read-only.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

# psycopg loads the system libpq. Debian picks its version, so rebuilds are not bit-identical.
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 && rm -rf /var/lib/apt/lists/*

COPY services/attendance/requirements.lock /locks/attendance.lock
COPY tests/contracts/requirements.lock /locks/contracts.lock
RUN python -m pip install --no-cache-dir --require-hashes -r /locks/attendance.lock -r /locks/contracts.lock \
    && python -c "import confluent_kafka, cv2, jsonschema, numpy, psycopg"

USER 65534:65534
