# S03-24 teacher-web: the REST build of apps/web, served as static files.
#
# Build from the repository root (Dockerfile.dockerignore sends only the apps/web sources):
#   python3 -B scripts/checks/web_image.py --build        (make web-image)
#
# Every input is pinned: both base images by digest (infrastructure/versions.toml), npm by
# SHA-256, and the dependencies by apps/web/package-lock.json (npm ci, integrity hashes).
#
# The builder runs on the build machine's platform: dist/ is plain JavaScript, CSS and HTML,
# the same for every CPU, so only the runtime stage is per platform. It has no RUN step, so
# a multi-architecture build needs no emulation.

FROM --platform=$BUILDPLATFORM node:24.21.0-trixie-slim@sha256:173f125896c3b47ddf056734c7ea789d04595a6a08769a8f78e0df642781fb66 AS build

# npm 12.2.0, the version apps/web/package.json pins (Node 24.21.0 ships an older npm).
# Same tarball and SHA-256 as apps/web/README.md.
ADD --checksum=sha256:6666b48816b39b86c3febac7b51a4ee4de6c5ca589c382ad8004b6b113f86677 \
    https://registry.npmjs.org/npm/-/npm-12.2.0.tgz /opt/npm-12.2.0.tgz
RUN mkdir /opt/npm \
    && tar -xzf /opt/npm-12.2.0.tgz -C /opt/npm --strip-components=1 \
    && rm /opt/npm-12.2.0.tgz \
    && ln -sf /opt/npm/bin/npm-cli.js /usr/local/bin/npm \
    && test "$(npm --version)" = 12.2.0 \
    && mkdir -p /src/apps/web && chown -R node:node /src

USER node
WORKDIR /src/apps/web
COPY --chown=node:node apps/web/package.json apps/web/package-lock.json ./
# No install scripts run (package.json allowScripts is empty as well).
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY --chown=node:node apps/web/ ./

# These values end up in the JavaScript every browser downloads: never put a secret in them.
# vite.config.ts reads VITE_API_MODE from the environment; without it the build silently falls
# back to the MSW demo. It is fixed here, not a build argument.
ARG VITE_API_BASE=/api/v1
ARG VITE_KEYSTONE_BASE=/identity/v3
ARG VITE_KEYSTONE_USER_DOMAIN=Default
# Optional Keystone project ID for the teacher's scoped token. No value is committed.
ARG VITE_KEYSTONE_PROJECT_ID=
ENV VITE_API_MODE=rest \
    VITE_API_BASE=$VITE_API_BASE \
    VITE_KEYSTONE_BASE=$VITE_KEYSTONE_BASE \
    VITE_KEYSTONE_USER_DOMAIN=$VITE_KEYSTONE_USER_DOMAIN \
    VITE_KEYSTONE_PROJECT_ID=$VITE_KEYSTONE_PROJECT_ID
# Stop here if the output is a demo build. scripts/checks/web_image.py checks the image again.
RUN npm run build \
    && test -f dist/index.html \
    && test -z "$(find dist -iname 'mockServiceWorker*')" \
    && ! grep -rlF -e mockServiceWorker -e '[MSW]' -e INTEGRITY_CHECK_REQUEST dist \
    && grep -rqF /auth/tokens dist/assets

FROM nginxinc/nginx-unprivileged:1.30.6-alpine-slim@sha256:5d8bb9437d74a600ec5dbf90c035451c724dc33eac8d3a71078f6f8612c345f6

# Replace the image's configuration: the image's entrypoint scripts would edit files under
# /etc/nginx, which the read-only root filesystem forbids, so nginx starts directly.
COPY infrastructure/docker/teacher-web/nginx.conf /etc/nginx/nginx.conf
COPY infrastructure/docker/teacher-web/security-headers.conf /etc/nginx/cirrus/security-headers.conf
# A folder of its own: the base image's /usr/share/nginx/html holds nginx's sample pages.
COPY --from=build --chown=0:0 /src/apps/web/dist/ /usr/share/cirrus/teacher-web/

# The chart's service user (serviceSecurity in charts/cirrus/values.yaml). Files stay owned by
# root and world-readable: the server cannot change what it serves.
USER 10001:10001
EXPOSE 8080
STOPSIGNAL SIGQUIT
ENTRYPOINT ["nginx", "-g", "daemon off;"]
