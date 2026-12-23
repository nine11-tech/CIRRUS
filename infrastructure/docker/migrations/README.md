# Migrations image (S03-11)

The image the chart's `cirrus-migrations` and `cirrus-database-roles` Jobs run
(`images.cirrus-migrations` in [versions.toml](../../versions.toml)). It holds:

- the psql client from the pinned PostgreSQL image (same major version as the server);
- the Python 3.12 interpreter from the pinned python image, standard library only;
- `database/migrate.py`, `database/roles.py`, `database/migrations/` and `database/roles/`
  under `/opt/cirrus`.

There are no package installs, so the build has no network step beyond pulling the two
digest-pinned images. Build from the repository root:

```bash
docker buildx build --platform linux/amd64,linux/arm64 -f infrastructure/docker/migrations/Dockerfile -t <registry>/cirrus-migrations:<version> .
```

Until a release build is pushed and its digest recorded, `versions.toml` lists only a
placeholder and `make k8s-render --release` rejects it. Verify the pushed image on each target
CPU before recording its digest. So far the image has been built and run on linux/amd64 (an
Intel x86_64 host), and on linux/arm64 only under QEMU emulation on that host (see the chart
README, "Release Jobs").
