# S01-06 reproducibility sample. This is NOT the notifications service.
# Every input is pinned: the base image by digest (see infrastructure/versions.toml)
# and the only other input is app.py from this directory. No package installs,
# so the build has no network-dependent steps.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY app.py /app/app.py

USER 65534:65534
CMD ["python", "/app/app.py"]
