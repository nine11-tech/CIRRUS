#!/usr/bin/env bash
# S01-06: build the sample image twice from pinned inputs, without cache, and compare
# the multi-architecture digests. Then run it once on the local architecture.
# Requires Docker with buildx. Output goes to the ignored .local/ directory.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

CONTEXT=infrastructure/docker/reproducibility-sample
OUT="${OUT:-.local/s01-06}"
PLATFORMS="${PLATFORMS:-linux/amd64,linux/arm64}"

# The BuildKit image is itself pinned in the version manifest.
BUILDKIT="$(python3 -c 'import tomllib; print(tomllib.load(open("infrastructure/versions.toml", "rb"))["images"]["buildkit"]["target"])')"

# Fixed build time (2026-11-22T00:00:00Z). A constant, not a commit date, so the
# digest does not change when history is rebased or squash-merged.
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1795305600}"
export SOURCE_DATE_EPOCH

# Use a throwaway builder created here from the pinned BuildKit digest. Never reuse
# or remove an existing builder: it may run another image, or belong to someone else.
BUILDER="cirrus-s01-06-$$-$RANDOM"
if docker buildx inspect "$BUILDER" >/dev/null 2>&1; then
  echo "FAIL: builder $BUILDER already exists; refusing to touch it" >&2
  exit 1
fi
docker buildx create --name "$BUILDER" --driver docker-container \
  --driver-opt "image=$BUILDKIT" >/dev/null
trap 'docker buildx rm "$BUILDER" >/dev/null 2>&1 || true' EXIT
docker buildx inspect --bootstrap "$BUILDER" >/dev/null
running="$(docker inspect --format '{{.Config.Image}}' "buildx_buildkit_${BUILDER}0")"
if [ "$running" != "$BUILDKIT" ]; then
  echo "FAIL: builder runs $running, expected $BUILDKIT" >&2
  exit 1
fi

mkdir -p "$OUT"
digests=()
for run in 1 2; do
  docker buildx build --builder "$BUILDER" --no-cache --pull \
    --platform "$PLATFORMS" \
    --build-arg SOURCE_DATE_EPOCH \
    --provenance=false --sbom=false \
    --output "type=oci,dest=$OUT/run$run.tar,rewrite-timestamp=true" \
    "$CONTEXT"
  digest="$(tar -xOf "$OUT/run$run.tar" index.json \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["manifests"][0]["digest"])')"
  digests+=("$digest")
  echo "run $run digest: $digest"
done

echo "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH"
echo "buildkit=$BUILDKIT"
echo "platforms=$PLATFORMS"

if [ "${digests[0]}" != "${digests[1]}" ]; then
  echo "FAIL: rebuild produced a different digest" >&2
  exit 1
fi
echo "PASS: identical digest ${digests[0]}"

# Smoke test on the local architecture.
docker buildx build --builder "$BUILDER" --load --tag cirrus/s01-06-sample:local \
  --build-arg SOURCE_DATE_EPOCH --provenance=false --sbom=false "$CONTEXT" >/dev/null 2>&1
docker run --rm cirrus/s01-06-sample:local
