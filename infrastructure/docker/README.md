# infrastructure/docker

Container build recipes. Each one pins its base images by digest in
[versions.toml](../versions.toml) and builds for linux/amd64 and linux/arm64.

| Folder | What | Build |
| --- | --- | --- |
| [teacher-web](teacher-web/README.md) | S03-24 teacher UI: the REST build of `apps/web`, served by nginx | `make web-image`; release: `make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>` |
| [reproducibility-sample](reproducibility-sample/README.md) | S01-06 sample that proves a rebuild gives the same digest; not a service | `make sample-repro` |
| [migrations](migrations/README.md) | S03-11 migrations and database-roles Jobs | `make service-images ALSO=migrations` |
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

**The revision label.** Every image carries `org.opencontainers.image.revision`, the full commit
it was built from. `scripts/release/release.py` (S04-01, #193, not on `dev` yet) refuses
an image without it, or with another commit. The builder sets the label (`buildctl --opt
label:...`), not the recipes, so an image built some other way has no label and cannot be
released. The build context is the working tree, so `make service-images` refuses a checkout with
any change or untracked file. It labels with `HEAD` and checks the label in every platform
config of the OCI index and of each loaded image. `--image REF --revision <commit>` checks a
published image against a commit. The digests therefore change with every commit, even one that
changes no file in the image; a rebuild of the same commit gives the same digests.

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

The new `versions.toml` and fixture are computed before the first request, from the recorded
digests. An entry already pinned to another digest, or a placeholder the fixture does not name,
is refused with nothing pushed. After the readback both files are written together: each goes to
a temporary file, and if the second rename fails the first file gets its old text back, so the
pins are never half written. When `scripts/checks/release_values.py` offers `--pin-images`
(S03-24, #209), the publish then runs it, so the release values template names the new pins too.
Without it, the publish prints `make release-values-pin` as the next step. Registry error text is
redacted before it is shortened, so a credential cut at the limit still does not show.

Credentials come from `CIRRUS_REGISTRY_USER` and `CIRRUS_REGISTRY_PASSWORD` in the environment
(a GitHub token with `write:packages`), or from `docker login` state; never an argument, never
printed. They, the Authorization header and every blob go only to the registry's own origin
(`https://ghcr.io`: the same scheme, host and port). An upload `Location` anywhere else (another
host or port, `http://` on the HTTPS registry, a user name in the URL) is refused before
anything is sent to it. A bearer challenge's token realm must be on that origin too (GHCR's is
`https://ghcr.io/token`), or named exactly with `--token-url`; any other realm is refused
before the credentials leave. Plain HTTP is used only with `--local-registry`, to a loopback
host. Running it in the tool container, pass the names only (`-e CIRRUS_REGISTRY_USER -e
CIRRUS_REGISTRY_PASSWORD`), so the values stay out of the command line.

`--local-registry --registry localhost/nine11-tech` is the dry run: plain HTTP to a loopback
registry (the pinned `images.registry`, run on port 80 because the pin rule allows no registry
port in a reference). `--verify` reads every pinned digest back without credentials, asking the
token service for a `pull`-only scope (GHCR refuses an anonymous `pull,push` token even for a
public package; only publishing asks for `push`). It fetches manifests, never layers, and only
passes once the packages are public: a refused token or manifest read is a FAIL, exit 1. The dry run's own `make pins` step refuses its localhost
pins unless `CIRRUS_LOCAL_RELEASE_REGISTRY=localhost/nine11-tech` is exported for that shell: a
release pins the CIRRUS images only to `ghcr.io/nine11-tech`
([release images](../kubernetes/README.md#why-it-is-built-this-way), `scripts/checks/release_registry.py`).

#### The migrations and teacher-web images (opt-in)

`make k8s-render --release` needs every image of the chart pinned, so the chart's Job image
(`cirrus-migrations`, also run by `cirrus-database-roles`) and `cirrus-teacher-web` must be
published too. They are opt-in, `ALSO="migrations teacher-web"` (either or both), so the five
can be published without them:

- `make service-images ALSO=migrations` also builds the migrations image
  ([migrations/](migrations/README.md)) with the same BuildKit, rebuilds it without cache, checks
  it and records it in the same `build.json` (under `also`).
- The teacher-web image fixes the Keystone project ID in its JavaScript at build time, so it is a
  build-day input: `VITE_KEYSTONE_PROJECT_ID=<id>` (32 lowercase hex). `make web-image-release`
  refuses to start without it, rebuilds without cache and, when everything passes, writes
  `.local/teacher-web/build.json` with the commit, the clean-tree flag and the project ID built in.
- `make release-service-images COMMIT=<HEAD> ALSO="migrations teacher-web"
  VITE_KEYSTONE_PROJECT_ID=<id>` runs the source check, both builds and one publish of all seven.
  The publish refuses (nothing pushed) unless both records name the commit and a clean tree, the
  archives hash as recorded, and `VITE_KEYSTONE_PROJECT_ID` equals the recorded project ID. The
  value is not a secret (every browser sees it) but is never committed; it reaches the scripts
  through the environment.

Including them changes nothing in the five service images: each image is its own build, archive,
repository and digest.
