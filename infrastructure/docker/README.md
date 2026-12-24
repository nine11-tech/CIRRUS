# infrastructure/docker

Container build recipes. Each one pins its base images by digest in
[versions.toml](../versions.toml) and builds for linux/amd64 and linux/arm64.

| Folder | What | Build |
| --- | --- | --- |
| [teacher-web](teacher-web/README.md) | S03-24 teacher UI: the REST build of `apps/web`, served by nginx | `make web-image`; release: `make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>` |
| [reproducibility-sample](reproducibility-sample/README.md) | S01-06 sample that proves a rebuild gives the same digest; not a service | `make sample-repro` |

The five application services have no image recipe yet (`images.cirrus-*` are `tbd` in the
manifest). No deployment is implied by a recipe here.
