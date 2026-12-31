# LaTeX and the tools that make the PDF and PowerPoint files. The folder itself is mounted on /docs.
# Pinned: the base image by digest, the Debian packages by snapshot date, the Python packages by hash.
FROM python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN rm -rf /etc/apt/sources.list /etc/apt/sources.list.d/* \
    && echo "deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20261215T000000Z trixie main" > /etc/apt/sources.list \
    && apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install --yes --no-install-recommends --allow-downgrades \
        texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-pictures \
        texlive-fonts-recommended tex-gyre lmodern poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check --require-hashes -r /tmp/requirements.lock
ENV HOME=/tmp
USER 65534:65534
WORKDIR /docs
CMD ["python", "-B", "build.py"]
