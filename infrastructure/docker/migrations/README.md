# Migrations image (S03-11)

The image the chart's `cirrus-migrations` and `cirrus-database-roles` Jobs run
(`images.cirrus-migrations` in [versions.toml](../../versions.toml)). It holds:

- the psql client from the pinned PostgreSQL image (same major version as the server);
- the Python 3.12 interpreter from the pinned python image, standard library only;
- `database/migrate.py`, `database/roles.py`, `database/migrations/` and `database/roles/`
  under `/opt/cirrus`.

There are no package installs, so the build has no network step beyond pulling the two
digest-pinned images. `Dockerfile.dockerignore` sends only those files, and they are copied
root-owned and read-only to the Jobs' user (10001). The release build runs with the five service
images, with the pinned BuildKit, `SOURCE_DATE_EPOCH` and a no-cache rebuild that must give the
same digest:

```bash
make service-images ALSO=migrations     # service_images.py --build --rebuild --also migrations
```

`service_images.py --config` (part of `make validate`) checks the recipe: the two pinned bases,
no package manager or download, the interpreter files, uid 10001, `/opt/cirrus`, `ENTRYPOINT []`,
and that the context is exactly the Jobs' files. In a git checkout it also refuses a file git
ignores in that context (a local `.sql` or dump): the build context is the working tree, and the
clean-tree check before the build does not list ignored files. The image check runs each platform with no
network, a read-only root and no capabilities: the credential-file copy, the user, psql 18 and
Python 3.12, the files under `/opt/cirrus` (none writable), and both `--help` commands. It then
renders the chart's two Jobs from the fixture and runs their commands, init container included,
against the pinned PostgreSQL with synthetic random passwords, twice (they are post-upgrade
hooks); every role must then sign in with its DSN's password and a wrong password must fail.

The publish step pushes it with `ALSO=migrations` (see [the images README](../README.md),
"Publishing"). Until it is pushed and its digest recorded, `versions.toml` lists only a
placeholder and `make k8s-render --release` rejects it. Verify the pushed image on each target
CPU before recording its digest: linux/arm64 has been checked only under emulation.
