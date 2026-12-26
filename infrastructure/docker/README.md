# infrastructure/docker

Container build recipes. Each one pins its base images by digest in
[versions.toml](../versions.toml) and builds for linux/amd64 and linux/arm64.

| Folder | What | Build |
| --- | --- | --- |
| [teacher-web](teacher-web/README.md) | S03-24 teacher UI: the REST build of `apps/web`, served by nginx | `make web-image`; release: `make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>` |
| [reproducibility-sample](reproducibility-sample/README.md) | S01-06 sample that proves a rebuild gives the same digest; not a service | `make sample-repro` |
| [migrations](migrations/README.md) | S03-11 migrations and database-roles Jobs | `docker buildx build -f infrastructure/docker/migrations/Dockerfile .` |
| `auth`, `students`, `attendance`, `notifications`, `recognition` | S03 release images of the five services; see [Service images](#service-images) | `make service-images` |

No deployment is implied by a recipe here.

## Service images

One folder per image, each with a `Dockerfile` and a `Dockerfile.dockerignore`. Build from the
repository root:

```bash
make service-images-config   # the recipe rules, offline; part of make validate
make service-images          # build linux/amd64 and linux/arm64, rebuild without cache, check every image
python3 -B scripts/checks/service_images.py --build --service students --platform linux/amd64   # one image
python3 -B scripts/checks/service_images.py --image <ref> --service <name> [--platform <p>]    # check an image
```

`make service-images` needs Docker only: it runs the pinned BuildKit (`images.buildkit`) in a
throwaway container, like `make web-image`. It downloads the base images and the packages of the
locks, nothing else. The images are tagged `cirrus-<name>:local-<arch>` in the local Docker.

| Image | Default command | Packages from | libpq | Port |
| --- | --- | --- | --- | --- |
| `cirrus-auth` | `python3 -B -m services.auth` | `tests/contracts/requirements.lock` | no | 8080 |
| `cirrus-students` | `python3 -B -m services.students` | contract tools, `services/students/requirements.lock` | yes | 8080 |
| `cirrus-attendance` | `python3 -B -m services.attendance` | `services/attendance/requirements.lock` (its complete runtime lock, with OpenCV for photo checks) | yes | 8080 |
| `cirrus-notifications` | `python3 -B -m services.notifications.notifications --from-environment` (the chart's command) | contract tools, Kafka client, `services/notifications/requirements.lock` | yes | none |
| `cirrus-recognition` | `python3 -B -m services.recognition.consumer` (the worker); the chart runs the read API with `python3 -B -m services.recognition` | `services/attendance/requirements.lock` and `services/recognition/experiments/requirements.lock` (as `services/recognition/HTTP.md` says) | yes | none (the read API: 8080, from the chart) |

What every recipe does, and `scripts/checks/service_images.py --config` enforces:

- **Pinned inputs.** The bases are `images.python` (and `images.postgres`, only as the source of
  libpq) by digest. Packages come only from the service's hash-locked files: `pip install
  --require-hashes --no-deps --only-binary=:all:`, then `pip check` (`--timeout=120`: an arm64 build
  under emulation reads large wheels slower than pip's 15 s default). No apt, no ADD, no other
  download. pip, ensurepip, idlelib, tkinter and the test package are removed from the final image.
- **libpq without apt.** psycopg is pure Python and loads libpq, which the python base lacks.
  The `libpq` stage copies `libpq.so.5` and the nine libraries it links that the python base
  lacks (Kerberos, LDAP, SASL, keyutils, com_err) from the pinned PostgreSQL image. Both are
  Debian trixie with the same `libssl3t64`, and `ldconfig` registers them.
- **Exactly the files the service needs.** The dockerignore starts with `*` and sends back the
  service's own package, the repository modules its imports reach (every import, function-local
  ones included), the data those modules read (`contracts/`, `infrastructure/kafka/topics.json`,
  the recognition model lock) and its locks. The check computes that set from the code and
  fails if the dockerignore sends one file more or one less. The files keep the repository
  layout under `/opt/cirrus`, the working directory, owned by root and read-only to the service.
- **No model weights.** The recognition image has `models.lock.json` and `feasibility.py`, not the
  models: the worker reads them from the chart's read-only model volume and checks them against
  the lock. No credential, photograph, embedding or weight file can be sent (`FORBIDDEN`).
- **The chart's runtime.** `USER 10001:10001`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`,
  no ENTRYPOINT (the chart sets `command` for a second entry point), and `sh`, `rm` and `cat`
  for the chart's credential-file init container.
- **The stop signal its processes honour.** As PID 1, a process ignores SIGTERM unless it installs
  a handler. Auth and Students (`services/startup.py`) handle SIGTERM. Notifications, the
  Recognition worker and its read API stop only on SIGINT (KeyboardInterrupt), and so does
  Attendance's bare default command (`main()`); its chart commands (`--factory`, #202) handle both.
  So the Attendance, Notifications and Recognition images declare `STOPSIGNAL SIGINT`. `docker stop` sends it, and
  so does containerd's CRI on the cluster: containerd v2.2.10-k3s1 (bundled with k3s
  v1.35.10+k3s1) records the image's `StopSignal` when it creates a container and sends it on
  `StopContainer`, the kubelet's stop, before the grace-period kill.

`--image` (and so `make service-images`) then runs each image with no network, a read-only root,
no capabilities and uid 10001: the init container's copy command, a probe that checks the user,
the files under `/opt/cirrus`, the installed distributions against the locks, every module's
import, libpq through psycopg, OpenCV decoding a synthetic frame and the Kafka client, and finally
the default command (and the read API's) with no settings, which must refuse with the service's
own message and never with a missing module. Then it starts each long-running process (the
Attendance HTTP server and finalizer, Notifications' consumer, the Recognition worker and read API)
with synthetic settings and the fakes in `scripts/checks/service_stop_fakes.py` (no peer, no model
weights), and stops it with a plain `docker stop -t 10`: it must exit by itself within the 10 s
with 0 or 130, never be killed (137). Auth and Students need Keystone (and Students PostgreSQL) to
reach their loop, so their stop is not part of this check. `make service-images` also rebuilds
each image without cache and compares the digests.

A passing `make service-images` (all five services, both platforms, with the rebuild) writes
`.local/service-images/build.json`: the commit, whether the tree was clean before and after, and
each archive's SHA-256 and digests. Not covered here: arm64 on a real arm64 CPU (the build checks
arm64 under emulation only).

### Publishing

`make publish-service-images COMMIT=<full HEAD>` (`scripts/build/publish_service_images.py`)
pushes the archives that `make service-images` checked, byte for byte, to
`ghcr.io/nine11-tech/cirrus-<service>`. It speaks the registry HTTP API itself, so the
pushed index is the checked one: no rebuild at push time and no extra tool to pin (a copy tool
such as skopeo would be one more pinned image; `buildx --push` would rebuild). Before any network
use it refuses unless `COMMIT` is HEAD, the tree is clean, `build.json` names that commit, a
clean build, both platforms and the rebuild, and every archive and blob hashes as recorded. It
then pushes each image (tag `git-<12 hex>`), reads the index back by tag and by digest, and only
when all five match writes `target`, `current` and `status = "candidate"` into
`infrastructure/versions.toml`, drops the placeholders, puts the references into the render
fixture and runs `scripts/checks/pins.py`. `make release-service-images COMMIT=<HEAD>` does the
source check, the build and the publish in one command.

Credentials come from `CIRRUS_REGISTRY_USER` and `CIRRUS_REGISTRY_PASSWORD` in the environment
(a GitHub token with `write:packages`), or from `docker login` state; never an argument, never
printed. Running it in the tool container, pass the names only (`-e CIRRUS_REGISTRY_USER -e
CIRRUS_REGISTRY_PASSWORD`), so the values stay out of the command line.

`--local-registry --registry localhost/nine11-tech` is the dry run: plain HTTP to a loopback
registry (the pinned `images.registry`, run on port 80 because the pin rule allows no registry
port in a reference). `--verify` reads every pinned digest back without credentials, which only
passes once the packages are public.
