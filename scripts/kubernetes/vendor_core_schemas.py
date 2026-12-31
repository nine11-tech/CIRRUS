"""S03-24: vendor the core v1 Secret and ConfigMap schemas for kubeconform, from the pinned k3s.

    python3 -I -B scripts/kubernetes/vendor_core_schemas.py OPENAPI_V2_JSON OUT_DIR

OPENAPI_V2_JSON is the API server's own /openapi/v2 document from the k3s image pinned in
infrastructure/versions.toml (images.k3s), started locally with no workload:

    docker run -d --privileged rancher/k3s:<pinned> server --disable=traefik,metrics-server,\\
        local-storage,coredns,servicelb --disable-network-policy --disable-cloud-controller \\
        --disable-helm-controller
    docker exec <id> kubectl get --raw /openapi/v2 > openapi-v2.json; docker rm -f <id>

Each schema is the definition with every $ref inlined and descriptions dropped, and
additionalProperties false on each object that lists properties (as kubeconform's
openapi2jsonschema --strict does). Nothing is downloaded. make deploy-objects-check validates
deploy_objects.py's dry run against them (tests/fixtures/kubernetes/schemas).
"""
import hashlib
import json
from pathlib import Path
import sys

KINDS = {'secret_v1.json': 'io.k8s.api.core.v1.Secret', 'configmap_v1.json': 'io.k8s.api.core.v1.ConfigMap'}
PREFIX = '#/definitions/'


def inline(node, definitions):
    if isinstance(node, dict):
        if '$ref' in node:
            return inline(definitions[node['$ref'][len(PREFIX):]], definitions)
        out = {k: inline(v, definitions) for k, v in node.items() if k != 'description'}
        if out.get('type') == 'object' and 'properties' in out and 'additionalProperties' not in out:
            out['additionalProperties'] = False
        return out
    if isinstance(node, list):
        return [inline(v, definitions) for v in node]
    return node


def main(source, out_dir):
    raw = Path(source).read_bytes()
    document = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    version = document['info']['version']
    for filename, name in KINDS.items():
        schema = {
            '$comment': f'S03-24: {name} from the /openapi/v2 document (sha256 {digest}) of the pinned k3s '
                        f'(Kubernetes {version}), $ref inlined, descriptions dropped, additionalProperties '
                        'false on objects that list properties. Regenerate with '
                        'scripts/kubernetes/vendor_core_schemas.py.',
            '$schema': 'http://json-schema.org/draft-04/schema#',
            **inline(document['definitions'][name], document['definitions']),
        }
        (Path(out_dir) / filename).write_text(json.dumps(schema, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(*sys.argv[1:]))
