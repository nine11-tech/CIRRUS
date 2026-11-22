# S01-06 reproducibility sample

A minimal image used to prove that a container rebuilt from pinned inputs gives the
same digest. It is **not** the notifications service (S02-13).

Inputs: the digest-pinned Python base image from [versions.toml](../../versions.toml)
and `app.py`. No package installs, so nothing in the build depends on the network
beyond pulling the pinned base image.

```sh
make sample-repro
```

The [build script](../../../scripts/build/reproducible-sample.sh) builds
`linux/amd64` and `linux/arm64` twice without cache, using the BuildKit image pinned in
the manifest and a fixed `SOURCE_DATE_EPOCH` (2026-11-22T00:00:00Z), so the digest
does not depend on commit dates. It fails if the two digests differ, then runs the image once on the local
architecture. Output goes to the ignored `.local/s01-06/`.

Recorded results: [S01-06 evidence](../../../docs/evidence/sprint-1/S01-06.md).
