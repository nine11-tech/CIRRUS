# teacher-web image (S03-24)

The teacher UI for the release: the REST build of [apps/web](../../../apps/web/README.md)
(`VITE_API_MODE=rest`), served as static files by nginx. The chart runs it as
`services.teacher-web` ([values.yaml](../../kubernetes/charts/cirrus/values.yaml)) and the
gateway routes `/` to it ([ingressroutes.yaml](../../kubernetes/gateway/ingressroutes.yaml),
`cirrus-teacher-web`), next to `/api/v1` and `/identity/v3` on the same origin.

```bash
make web-image      # local or test build: linux/amd64 + linux/arm64 with the pinned BuildKit, then check both
make web-image-release VITE_KEYSTONE_PROJECT_ID=<Keystone project ID>    # release build
python3 -B scripts/checks/web_image.py --image <ref> [--platform linux/arm64] [--project-id <id>]   # check an image
python3 -B scripts/checks/web_image.py --dist apps/web/dist [--project-id <id>]                    # check a dist/ folder
```

`make web-image` needs Docker only and downloads the base images, npm and the npm packages
of the lockfile. `make validate` runs the offline part (`make web-image-config`).

| File | What |
| --- | --- |
| [Dockerfile](Dockerfile) | Two stages: Node builder (`npm ci`, `npm run build` with `VITE_API_MODE=rest`), nginx runtime |
| [Dockerfile.dockerignore](Dockerfile.dockerignore) | Build context from the repository root: the `apps/web` sources and the server config only |
| [nginx.conf](nginx.conf) | Static server on 8080: `/`, `/index.html`, `/assets/`, `/healthz`; GET and HEAD only; everything else 404 |
| [security-headers.conf](security-headers.conf) | Content-Security-Policy and the other response headers, on every response |
| [web_image.py](../../../scripts/checks/web_image.py) | The checks and the build driver, with [tests](../../../tests/test_web_image.py) |

## Inputs, all pinned

- **Builder:** `images.node` in [versions.toml](../../versions.toml), Node 24.21.0 as
  `apps/web/package.json` requires, by digest. It runs on the build machine's platform
  (`--platform=$BUILDPLATFORM`): `dist/` is the same JavaScript, CSS and HTML for every CPU.
- **npm 12.2.0** from the registry tarball, checked against its SHA-256 by `ADD --checksum`
  (the same value as `apps/web/README.md`). Node 24.21.0 ships an older npm.
- **Dependencies:** `npm ci --ignore-scripts` from `apps/web/package-lock.json` (integrity
  hashes), no install scripts.
- **Runtime:** `images.nginx-unprivileged`, nginx 1.30.6 stable, Alpine slim variant (no njs),
  multi-architecture index digest. The runtime stage has no `RUN`, `ADD`, `ARG` or `ENV`: it
  copies the two config files and `dist/`, so each platform image is the base plus the same
  files, and building arm64 on an amd64 host needs no emulation.
- **Build time:** a fixed `SOURCE_DATE_EPOCH` (2026-11-22T00:00:00Z) and
  `rewrite-timestamp=true`, as for the S01-06 sample.

## Build settings

These end up in the JavaScript every browser downloads. **Never put a secret in them.**

| Setting | How | Default |
| --- | --- | --- |
| `VITE_API_MODE` | `ENV` in the builder, fixed to `rest`; not a build argument | `rest` |
| `VITE_API_BASE` | build argument | `/api/v1` (same origin) |
| `VITE_KEYSTONE_BASE` | build argument | `/identity/v3` (same origin) |
| `VITE_KEYSTONE_USER_DOMAIN` | build argument | `Default` |
| `VITE_KEYSTONE_PROJECT_ID` | build argument; `make web-image VITE_KEYSTONE_PROJECT_ID=<id>`; required for a release | empty; no value is committed |

`vite.config.ts` reads `VITE_API_MODE` from the process environment. Without it the build
silently produces the MSW demo, which is why it is an `ENV` line and why the result is
checked twice. The REST entry also refuses any API base that is not on the page's origin.

To set another build argument, pass `--opt build-arg:NAME=value` to the `buildctl` call in
`web_image.py` (or `--build-arg` to `docker buildx build -f infrastructure/docker/teacher-web/Dockerfile .`).
`make web-image` uses the defaults for the bases and the user domain.

### The Keystone project

The teacher's Keystone token is scoped to one project, the one CIRRUS's grants belong to.
The image fixes that project at build time, so each deployment's project needs its own build:

| Build | Command | `VITE_KEYSTONE_PROJECT_ID` |
| --- | --- | --- |
| Local or test | `make web-image [VITE_KEYSTONE_PROJECT_ID=<id>]` | optional; when empty the sign-in form asks for it. The local images are tagged `cirrus-teacher-web:local-<arch>` |
| Release | `make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>` | required; the images are tagged `cirrus-teacher-web:release-<arch>`. It also rebuilds without cache and, when everything passes, writes `.local/teacher-web/build.json` (commit, clean tree, the project ID, the archive's SHA-256 and digests) |

- The value must be the shape Keystone gives project IDs: 32 lowercase hex digits
  (`openstack project show -f value -c id <project>`). A release build stops before anything
  is built when it is empty or has another shape. Any build stops on a value with the wrong
  shape.
- The make variable reaches `web_image.py` through the environment, never through a shell
  command line. The script passes it to `buildctl` as `--opt build-arg:VITE_KEYSTONE_PROJECT_ID=<id>`.
- Whenever a value is given, the image check also requires the built JavaScript to contain
  it. An image built without the ID, or for another project, fails.
- The DevStack project ID is supplied at release time by whoever provisions the project. It
  is not a secret, but every browser can see it, and it belongs to one deployment. Do not
  commit it.
- Publishing (`make release-service-images ... ALSO=teacher-web VITE_KEYSTONE_PROJECT_ID=<id>`,
  see [the images README](../README.md), "Publishing") pushes only the archive that record
  vouches for, and only when the given project ID is the one recorded.

## No mocks, no demo

1. The build context leaves out `apps/web/public` (where `mockServiceWorker.js` lives), every
   `.env` file and the demo fixtures under `tests/`.
2. The builder stops if `dist/` has a `mockServiceWorker*` file, contains an MSW marker
   (`mockServiceWorker`, `[MSW]`, `INTEGRITY_CHECK_REQUEST`), or lacks the REST client's
   Keystone call (`/auth/tokens`).
3. `web_image.py` checks the files copied out of the built image again: only `index.html`
   and `assets/<file>` (the layout the gateway routes), no MSW file or marker, no source map,
   no inline script, every reference in `index.html` present, and the REST marker present. A
   demo build fails this check.

## Image and server rules

- Runs as `10001:10001`, the chart's `serviceSecurity` user; the served files stay owned by
  root and are read-only to it.
- Read-only root filesystem: the pid file and nginx's temp folders are under `/tmp` (an
  `emptyDir` in the chart). nginx starts directly (`ENTRYPOINT ["nginx", "-g", "daemon off;"]`),
  without the base image's entrypoint scripts, which would try to edit `/etc/nginx`.
- Port 8080, plain HTTP inside the cluster; TLS ends at the gateway.
- `GET` and `HEAD` only on the files (403 otherwise); every other path 404, including
  `/mockServiceWorker.js`; no directory listing, no symlinks, `server_tokens off`, request
  bodies over 1 KiB refused.
- `index.html` is served with `Cache-Control: no-cache`; `/assets/` files, whose names
  change with their content, as `immutable` for a year.
- Headers on every response: a Content-Security-Policy that loads and connects to its own
  origin only, allows no inline script, no service worker (`worker-src 'none'`), no framing
  and no native form submission (`form-action 'none'`), plus `nosniff`, `no-referrer`,
  `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy` and a `Permissions-Policy` that turns
  off the camera, microphone and location.
- No build setting is left in the image's environment.

`web_image.py --image` checks the image configuration, then starts the image read-only,
without capabilities, as 10001:10001 with a 64 MiB memory limit, on a Docker network with no
outside access, and probes it from the pinned Python image: the page and each asset it
references (status, type, cache and security headers), `/healthz`, 404 on
`/mockServiceWorker.js`, `/.env`, source and API paths, and 403 or 405 on `POST`, `PUT`,
`DELETE`, `PATCH` and `OPTIONS`.

## Multi-architecture

`make web-image` starts a throwaway buildkitd from `images.buildkit` and calls its own
`buildctl`, so neither `docker buildx` nor a builder on the host is needed (the CI image has
no buildx). buildkitd runs privileged, as `docker buildx`'s docker-container driver runs it.
The build writes the OCI index for `linux/amd64` and `linux/arm64` to
`.local/teacher-web/image.tar`, then loads each platform from the same build, checks that
the loaded image is the one in the index, and runs the image check on it. On an amd64 host
the arm64 image runs under emulation: that shows the image starts and serves, not that it
was tested on an arm64 CPU. The designated host for the release is x86_64 (#89).

## Not yet

- Publishing: `images.cirrus-teacher-web` stays `tbd` with a placeholder until the release
  images are built with `make web-image-release`, pushed and pinned.
- A browser test of the built image against the real services: the R1 REST harness
  ([tests/integration/r1_rest](../../../tests/integration/r1_rest/README.md)) serves `dist/`
  with its own server.
- The release checklist's `required_image_workloads` does not list teacher-web yet.
