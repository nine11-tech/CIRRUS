"""S03-13: vendor the KEDA ScaledObject schema and kafka scaler keys for the offline checks.

    python3 scripts/kubernetes/vendor_keda.py CRD_JSON SCALERS_JSON SCHEMA_OUT PARAMS_OUT

Run it through scripts/kubernetes/vendor_keda.sh, which downloads and hash-checks the inputs.
"""
import json
import sys

VERSION = '2.21.1'
CRDS_SHA256 = 'a4da97cdcb2ed132de343221aea13e505f0e5151e063840b0eca775cd4e17cfb'
SCALERS_SHA256 = '8d8f13ec3c5d23adbc2165ddd11702fab93cf9c95802095af01d02bf447c4cfd'
CREDENTIAL_WORDS = ('password', 'secret', 'token')


def strict(node):
    """additionalProperties false wherever properties are listed, as openapi2jsonschema --strict."""
    if isinstance(node, dict):
        if node.get('type') == 'object' and 'properties' in node and 'additionalProperties' not in node:
            node['additionalProperties'] = False
        for value in node.values():
            strict(value)
    elif isinstance(node, list):
        for value in node:
            strict(value)


def schema(crd):
    found = crd['spec']['versions'][0]['schema']['openAPIV3Schema']
    strict(found)
    found['properties']['metadata'] = {'type': 'object'}  # checked by the API server, not the CRD
    return {
        '$comment': f'S03-13: openAPIV3Schema of scaledobjects.keda.sh v1alpha1 from KEDA v{VERSION} '
                    f'keda-{VERSION}-crds.yaml (sha256 {CRDS_SHA256}), with additionalProperties false '
                    'on every object that lists properties, as kubeconform openapi2jsonschema --strict '
                    'does. Regenerate with scripts/kubernetes/vendor_keda.sh.',
        '$schema': 'http://json-schema.org/draft-04/schema#',
        **found,
    }


def kafka_parameters(scalers):
    kafka = next(s for s in scalers['scalers'] if s['type'] == 'kafka')
    keep = ('name', 'metadataVariableReadable', 'envVariableReadable')
    return {
        '$comment': f'S03-13: trigger metadata keys of the KEDA kafka scaler from scalers-schema-{VERSION}'
                    f'.json (sha256 {SCALERS_SHA256}), kafka entry only. Credential parameters, read '
                    'from a TriggerAuthentication, are left out on purpose.',
        'kedaVersion': scalers['kedaVersion'],
        'type': 'kafka',
        'parameters': [{k: p[k] for k in keep if k in p} for p in kafka['parameters']
                       if (p.get('metadataVariableReadable') or p.get('envVariableReadable'))
                       and not any(w in p['name'].lower() for w in CREDENTIAL_WORDS)],
    }


def main(crd_path, scalers_path, schema_out, params_out):
    with open(crd_path, encoding='utf-8') as source:
        crd = json.load(source)
    with open(scalers_path, encoding='utf-8') as source:
        scalers = json.load(source)
    for path, data in ((schema_out, schema(crd)), (params_out, kafka_parameters(scalers))):
        with open(path, 'w', encoding='utf-8') as out:
            json.dump(data, out, indent=1)
            out.write('\n')
        print(f'wrote {path}')


if __name__ == '__main__':
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
