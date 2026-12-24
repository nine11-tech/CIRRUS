# Release and rollback (S04-01)

A CIRRUS release is **one service, one Git commit and one image digest**. Rolling back puts the
previous release's digest back. The script is
[scripts/release/release.py](../../scripts/release/release.py). It records releases in a history
file and deploys to a **stub target**. No cluster runs CIRRUS yet, so nothing here touches k3s.

```bash
make release-rehearsal       # throwaway registry + sample image: release, release, rollback, refusals
python3 -m unittest tests.test_release -v      # the same rules offline, with a fake registry

python3 scripts/release/release.py release  --service notifications --image <name>:<tag>@sha256:<digest>
python3 scripts/release/release.py rollback --service notifications
python3 scripts/release/release.py history  [--service notifications]
```

By default the history goes in `.local/s04-01/state/releases.jsonl` and the stub target in
`.local/s04-01/target/deployed.json`. Both paths are Git-ignored. Use `--state` and `--target` to
choose other folders. `--repo` names the checkout the image was built from.

## Overlapping commands

`release` and `rollback` take an exclusive lock on `<state>/release.lock` (`flock`) from the drift
check to the history append. A second command on the same state folder waits, then reads the
state the first one left, so each record names the release it actually replaced and rollback
keeps working. Registry verification for a release runs before the lock. The kernel releases the
lock if the holder dies. The lock covers one state folder on one machine. Two machines sharing a
target need a shared lock (in a cluster: the Helm release's own lock), which is not written.

## What a release checks

A release is refused, and nothing changes, unless all of these hold:

1. The service is one of auth, students, attendance, notifications or recognition.
2. The image is `name:tag@sha256:<64 hex>`, the chart's pattern. A tag alone, `latest` and the
   all-zero placeholder digest are refused. So is a registry host with a port
   (`localhost:5000/...`): the chart's pattern has no port, so that release could not be
   rendered. Use a registry on its default port.
3. The Git tree is clean. A changed or untracked file means HEAD is not what was built.
4. The registry serves that digest, and the bytes it returns hash to it. This holds for the
   index, each platform manifest and each config.
5. Every platform image carries the label `org.opencontainers.image.revision` equal to HEAD. A
   CI build must set it, for example `docker build --label org.opencontainers.image.revision=$(git rev-parse HEAD)`.
6. The target still runs what the last release says. If someone changed it by hand, fix that first.
7. The image is not already the deployed release.

The target is updated first, then read back. Only then is a line appended to `releases.jsonl`,
holding `service`, `commit`, `image`, `digest` and `previous` (the release it replaced).
`values-release.json` next to it is the Helm values overlay for
[the chart](../../infrastructure/kubernetes/charts/cirrus), with each service's released image.

## Rollback

`rollback` follows `previous` from the current release. It checks that the target still runs
the current release. It checks again that the registry serves the previous digest with its
recorded commit. Then it deploys that digest and appends a `rollback` line with `restores` and
`replaces`. History is never rewritten. A second rollback goes one more release back, and
rolling back past the first release is refused.

## The rehearsal

[scripts/release/rehearse.py](../../scripts/release/rehearse.py) clones HEAD into a temporary
folder. It starts `images.registry` from [versions.toml](../../infrastructure/versions.toml)
(digest-pinned) on `127.0.0.1:80`, so references carry no port and match the chart pattern. It
builds the S01-06 sample image with the commit label and pushes it. Then it releases commit A,
makes commit B in the clone, releases B and rolls back. After each step the deployed reference is
pulled by digest and run with no network. The chart is rendered with the pinned helm, and
`cirrus-notifications` must use exactly that reference. The rehearsal ends with the refusals.
It removes only what it created: the clone, the registry container named
`cirrus-s04-01-registry-<pid>` and the sample tags. Port 80 on 127.0.0.1 must be free.

## Not yet

- A real target. A `helm upgrade --install` target for the k3s cluster needs the cluster
  (Sprint 3 and 4 deployment work) and is not written. The stub has the same two operations
  (`apply`, `deployed`).
- Registry authentication. ghcr.io needs a pull grant. The script only reads anonymously.
- Built service images. Every `images.cirrus-*` is still `tbd`, so the rehearsal uses the S01-06
  sample image.
