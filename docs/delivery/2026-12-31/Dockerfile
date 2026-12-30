# Tools to build the report and the slides. The folder itself is mounted on /docs.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN apt-get update \
    && apt-get install --yes --no-install-recommends graphviz fontconfig fonts-liberation libpango-1.0-0 libpangoft2-1.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check --require-hashes -r /tmp/requirements.lock
ENV HOME=/tmp
USER 65534:65534
WORKDIR /docs
CMD ["python", "-B", "construire.py"]
