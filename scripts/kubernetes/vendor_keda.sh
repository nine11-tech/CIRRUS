#!/usr/bin/env bash
# S03-13: regenerate the vendored KEDA schema files from the pinned release, in containers.
# Downloads keda-<v>-crds.yaml and scalers-schema-<v>.json, checks their SHA-256 against
# scripts/kubernetes/vendor_keda.py, converts the CRD with the pinned yq image, and writes
# tests/fixtures/autoscaling/{schemas/keda.sh/scaledobject_v1alpha1.json,kafka-scaler-parameters.json}.
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
pin() {
  python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["images"][sys.argv[2]]["target"])' \
    "$root/infrastructure/versions.toml" "$1"
}
python_image="$(pin python)"
yq_image="$(pin yq)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
name="cirrus-s0313-vendor-$$"

docker run --rm --name "$name-fetch" -v "$work":/out -v "$root/scripts/kubernetes":/tool:ro \
  "$python_image" python3 -I -c '
import hashlib, sys, urllib.request
sys.path.insert(0, "/tool")
import vendor_keda as v
base = f"https://github.com/kedacore/keda/releases/download/v{v.VERSION}/"
for name, digest in ((f"keda-{v.VERSION}-crds.yaml", v.CRDS_SHA256),
                     (f"scalers-schema-{v.VERSION}.json", v.SCALERS_SHA256)):
    data = urllib.request.urlopen(base + name, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f"{name}: SHA-256 mismatch")
    open(f"/out/{name}", "wb").write(data)
    print(f"{name}: SHA-256 OK")
'

version="$(sed -n "s/^VERSION = '\(.*\)'/\1/p" "$root/scripts/kubernetes/vendor_keda.py")"
docker run --rm --name "$name-yq" --network none -v "$work":/w -w /w "$yq_image" \
  -o=json 'select(.metadata.name == "scaledobjects.keda.sh")' "keda-$version-crds.yaml" > "$work/crd.json"

out=tests/fixtures/autoscaling
docker run --rm --name "$name-write" --network none -v "$work":/w:ro -v "$root":/src -w /src \
  "$python_image" python3 -I scripts/kubernetes/vendor_keda.py /w/crd.json "/w/scalers-schema-$version.json" \
  "$out/schemas/keda.sh/scaledobject_v1alpha1.json" "$out/kafka-scaler-parameters.json"
