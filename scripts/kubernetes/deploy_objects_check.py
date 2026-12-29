"""S03-24: deploy_objects.py against the rendered chart, kubeconform and (with --k3s) a local k3s.

    python3 -B scripts/kubernetes/deploy_objects_check.py [--k3s]      (make deploy-objects-check)

Needs Docker and the pinned images in infrastructure/versions.toml; no network.

1. The chart is rendered with the fixture (k8s_render.py's pinned helm). Every Secret and
   ConfigMap a rendered pod mounts or reads (volumes, projected volumes, secretKeyRef,
   configMapKeyRef), with its keys, must equal deploy_objects.objects() without the gateway's
   own objects; the gateway's and the KEDA TriggerAuthentication's must be in it too.
2. synthetic_inputs.py fills a folder (made-up values, real kafka-cert.sh and gateway-cert.sh
   output) and deploy_objects.py checks it and prints its dry run: the pinned kubeconform
   validates that output, strict, against the core v1 schemas vendored from the pinned k3s
   (tests/fixtures/kubernetes/schemas). No value is in the dry run.
3. With --k3s, the pinned k3s starts in a privileged container with nothing deployed, and
   deploy_objects.py --apply runs twice against it (create, then update after one DSN changes)
   with that k3s's own kubectl. Every object must then hold exactly the input files (compared
   by SHA-256 inside the k3s container; the values never come back here), and no argv of any
   kubectl call holds a value. The container is removed at the end.
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
import time
import tomllib
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
sys.path.insert(0, str(HERE))
import deploy_objects  # noqa: E402
import k8s_render  # noqa: E402
import synthetic_inputs  # noqa: E402

SCHEMAS = 'tests/fixtures/kubernetes/schemas'
TRIGGER_AUTH = ROOT / 'infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml'
LABEL = f'cirrus.deploy-objects-check={uuid.uuid4().hex[:10]}'
# A run window that the synthetic certificates (2 days for the CA files, 7 for Kafka and the gateway) outlast.
VALID_UNTIL = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()


def image(name):
    return tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))['images'][name]['target']


def rendered_references(docs):
    """{(kind, name): {keys}} that the rendered workloads read."""
    found = {}

    def add(kind, name, keys):
        found.setdefault((kind, name), set()).update(keys)

    for _, _, spec in k8s_render.workloads(docs):
        for volume in spec.get('volumes') or []:
            sources = [volume] + [s for s in (volume.get('projected') or {}).get('sources') or []]
            for source in sources:
                if source.get('secret'):
                    s = source['secret']
                    add('Secret', s.get('secretName') or s.get('name'), [i['key'] for i in s.get('items') or []] or ['*'])
                if source.get('configMap'):
                    c = source['configMap']
                    add('ConfigMap', c.get('name'), [i['key'] for i in c.get('items') or []] or ['*'])
        for container in k8s_render.containers(spec):
            for entry in container.get('env') or []:
                ref = entry.get('valueFrom') or {}
                if ref.get('secretKeyRef'):
                    add('Secret', ref['secretKeyRef']['name'], [ref['secretKeyRef']['key']])
                if ref.get('configMapKeyRef'):
                    add('ConfigMap', ref['configMapKeyRef']['name'], [ref['configMapKeyRef']['key']])
            for source in container.get('envFrom') or []:
                for kind, field in (('Secret', 'secretRef'), ('ConfigMap', 'configMapRef')):
                    if source.get(field):
                        add(kind, source[field]['name'], ['*'])
    # Objects the chart renders itself (the topic Job's script ConfigMap) are not inputs.
    rendered = {(doc.get('kind'), doc.get('metadata', {}).get('name')) for doc in docs}
    return {ref: keys for ref, keys in found.items() if ref not in rendered}


def check_chart(docs):
    wanted = deploy_objects.objects()
    gateway = deploy_objects.gateway_references()
    chart = {ref: sorted(keys) for ref, keys in rendered_references(docs).items()}
    without_gateway = {ref: keys for ref, keys in wanted.items()
                       if ref not in gateway or ref in chart}
    problems = []
    if chart != without_gateway:
        problems.append(f'the rendered chart reads {chart}, deploy_objects.objects() lists {without_gateway}')
    for ref, keys in gateway.items():
        if not set(keys) <= set(wanted.get(ref, [])):
            problems.append(f'the gateway reads {ref} {sorted(keys)}, not listed')
    text = TRIGGER_AUTH.read_text(encoding='utf-8')
    for name, key in re.findall(r'"name":\s*"([a-z0-9-]+)",\s*"key":\s*"([A-Za-z0-9._-]+)"', text):
        if key not in wanted.get(('ConfigMap', name), []):
            problems.append(f'the TriggerAuthentication reads ConfigMap {name} key {key}, not listed')
    print(f'case=chart expected=equal got={"different" if problems else "equal"} objects={len(wanted)}', flush=True)
    return problems


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, check=False, timeout=600, **kwargs)


def kubeconform(dry_run_path, work):
    """The pinned kubeconform on the dry run: strict, offline, vendored schemas."""
    shutil.copytree(ROOT / SCHEMAS, work / 'schemas')
    for path in [work / 'schemas', *(work / 'schemas').iterdir()]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    shutil.copy(dry_run_path, work / 'dry-run.yaml')
    (work / 'dry-run.yaml').chmod(0o644)
    result = run(['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                  '--security-opt', 'no-new-privileges', '--label', LABEL, '-v', f'{work}:/src:ro', '-w', '/src',
                  image('kubeconform'), '-strict', '-summary', '-schema-location',
                  '/src/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json', 'dry-run.yaml'])
    output = (result.stdout + result.stderr).decode(errors='replace').strip()
    print(f'case=kubeconform expected=valid got={"invalid" if result.returncode else "valid"} detail="{output}"',
          flush=True)
    match = re.search(r'Summary: (\d+) resources? found', output)
    count = int(match[1]) if match else 0
    problems = [f'kubeconform (exit {result.returncode}): {output}'] if result.returncode else []
    if count != len(deploy_objects.objects()):
        problems.append(f'kubeconform saw {count} objects, expected {len(deploy_objects.objects())}')
    return problems


def dry_run(inputs):
    result = run([sys.executable, '-B', str(HERE / 'deploy_objects.py'), str(inputs), '--valid-until', VALID_UNTIL])
    if result.returncode:
        return None, [f'deploy_objects.py refused the synthetic inputs: {result.stderr.decode(errors="replace")}']
    return result.stdout, []


def leaks(text, inputs):
    """Input values (or their base64) found in text."""
    import base64
    found = []
    for path in inputs.rglob('*'):
        if path.is_file():
            data = path.read_bytes().strip()
            for line in [data, base64.b64encode(data), *(x.strip() for x in data.splitlines())]:
                if len(line) >= 12 and line in text and b'-----' not in line:
                    found.append(str(path.relative_to(inputs)))
    return sorted(set(found))


# --- --k3s --------------------------------------------------------------------------------

def k3s_apply(inputs, work):
    """deploy_objects.py --apply twice against a local, empty, pinned k3s."""
    problems, container = [], None
    try:
        result = run(['docker', 'run', '-d', '--privileged', '--label', LABEL, image('k3s'), 'server',
                      '--disable=traefik,metrics-server,local-storage,coredns,servicelb', '--disable-network-policy',
                      '--disable-cloud-controller', '--disable-helm-controller'])
        if result.returncode:
            return [f'k3s did not start: {result.stderr.decode(errors="replace")}']
        container = result.stdout.decode().strip()
        for _ in range(60):
            if run(['docker', 'exec', container, 'kubectl', 'get', '--raw', '/readyz']).returncode == 0:
                break
            time.sleep(3)
        run(['docker', 'exec', container, 'kubectl', 'create', 'namespace', 'cirrus'])
        # A kubectl here that runs k3s's own kubectl in the container, logging its argv.
        argv_log = work / 'kubectl-argv.log'
        wrapper = work / 'kubectl'
        wrapper.write_text('#!/bin/sh\n'
                           f'printf "%s\\n" "$*" >> "{argv_log}"\n'
                           # Paths are on this host: the files go to the container on stdin, as a tar.
                           f'exec python3 -B "{HERE / "deploy_objects_check.py"}" --kubectl-shim "{container}" "$@"\n')
        wrapper.chmod(0o700)
        for attempt in ('create', 'update'):
            if attempt == 'update':
                dsn = next(inputs.glob('secret/cirrus-students-db/dsn'))
                text = dsn.read_text()
                dsn.write_text(re.sub(r'password=\S+', 'password=' + secrets.token_urlsafe(24), text))
            result = run([sys.executable, '-B', str(HERE / 'deploy_objects.py'), str(inputs), '--valid-until', VALID_UNTIL,
                          '--gateway-ip', synthetic_inputs.GATEWAY_IP, '--apply',
                          '--context', 'default', '--kubectl', str(wrapper)])
            output = (result.stdout + result.stderr)
            ok = result.returncode == 0
            print(f'case=k3s-apply/{attempt} expected=ok got={"ok" if ok else "fail"} '
                  f'detail="{output.decode(errors="replace").strip().splitlines()[-1] if output else ""}"', flush=True)
            if not ok:
                problems.append(f'--apply ({attempt}) failed: {output.decode(errors="replace")[-2000:]}')
                return problems
            leaked = leaks(output, inputs)
            if leaked:
                problems.append(f'--apply printed input values of {leaked}')
        leaked = leaks(argv_log.read_bytes(), inputs)
        if leaked:
            problems.append(f'kubectl argv held input values of {leaked}')
        problems += compare_cluster(container, inputs)
        return problems
    finally:
        if container:
            run(['docker', 'rm', '-f', '-v', container])  # -v: and its anonymous volumes


def compare_cluster(container, inputs):
    """SHA-256 of every key in the cluster (computed in the container) against the inputs."""
    wanted = deploy_objects.objects()
    expected = {}
    for (kind, name), keys in wanted.items():
        for key in keys:
            data = (inputs / deploy_objects.folder_name(kind) / name / key).read_bytes()
            expected[f'{kind}/{name}/{key}'] = hashlib.sha256(data).hexdigest()
    script = ('set -eu; for kind in secret configmap; do kubectl -n cirrus get "$kind" -o json; done')
    result = run(['docker', 'exec', container, 'sh', '-c', script])
    if result.returncode:
        return [f'kubectl get failed: {result.stderr.decode(errors="replace")}']
    import base64
    seen = {}
    decoder = json.JSONDecoder()
    text, index = result.stdout.decode(), 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        document, index = decoder.raw_decode(text, index)
        for item in document['items']:
            kind, name = item['kind'], item['metadata']['name']
            if (kind, name) not in wanted:
                continue
            if 'kubectl.kubernetes.io/last-applied-configuration' in (item['metadata'].get('annotations') or {}):
                seen[f'{kind}/{name}/last-applied-annotation'] = 'present'
            for key, value in (item.get('data') or {}).items():
                raw = base64.b64decode(value) if kind == 'Secret' else value.encode()
                seen[f'{kind}/{name}/{key}'] = hashlib.sha256(raw).hexdigest()
            if kind == 'Secret' and item.get('type') != deploy_objects.secret_type(name, wanted[(kind, name)]):
                seen[f'{kind}/{name}/type'] = item.get('type')
    same = seen == expected
    print(f'case=k3s-contents expected=equal got={"equal" if same else "different"} keys={len(seen)}', flush=True)
    if same:
        return []
    differ = sorted(k for k in set(seen) | set(expected) if seen.get(k) != expected.get(k))
    return [f'the cluster objects differ from the inputs at {differ}']


def kubectl_shim(container, args):
    """Run `kubectl ARGS` in the k3s container. --from-file/--cert/--key paths are on this host:
    the files are sent on stdin as a tar and the paths rewritten; stdin otherwise passes through."""
    import io
    import tarfile
    args = [a for a in args]
    if args[:2] == ['--context', 'default']:
        args = args[2:]
    files, rewritten = {}, []
    for arg in args:
        match = re.fullmatch(r'(--from-file=[^=]+=|--cert=|--key=)(/.+)', arg)
        if match:
            target = f'/tmp/in/{len(files)}'
            files[target] = Path(match[2]).read_bytes()
            rewritten.append(match[1] + target)
        else:
            rewritten.append(arg)
    if not files:
        result = subprocess.run(['docker', 'exec', '-i', container, 'kubectl', *rewritten], stdin=sys.stdin.buffer,
                                check=False)
        return result.returncode
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        for target, data in files.items():
            info = tarfile.TarInfo(target.lstrip('/'))
            info.size, info.mode = len(data), 0o600
            tar.addfile(info, io.BytesIO(data))
    quoted = ' '.join("'" + a.replace("'", "'\\''") + "'" for a in rewritten)
    script = f'set -eu; rm -rf /tmp/in; tar -xf - -C /; kubectl {quoted}; rm -rf /tmp/in'
    result = subprocess.run(['docker', 'exec', '-i', container, 'sh', '-c', script], input=buffer.getvalue(),
                            check=False)
    return result.returncode


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['--kubectl-shim']:
        return kubectl_shim(argv[1], argv[2:])
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--k3s', action='store_true', help='also --apply to a local pinned k3s (privileged container)')
    args = parser.parse_args(argv)
    status, out, err = k8s_render.helm(ROOT)
    if status:
        print(f'FAIL: helm (exit {status}): {err.strip()[-1000:]}', file=sys.stderr)
        return 1
    problems = check_chart(k8s_render.parse_converted(out))
    work = Path(tempfile.mkdtemp(prefix='cirrus-deploy-objects-'))
    try:
        inputs = work / 'inputs'
        inputs.mkdir(mode=0o700)
        synthetic_inputs.make(inputs)
        output, found = dry_run(inputs)
        problems += found
        if output is not None:
            leaked = leaks(output, inputs)
            print(f'case=dry-run-values expected=none got={",".join(leaked) or "none"}', flush=True)
            if leaked:
                problems.append(f'the dry run prints values of {leaked}')
            (work / 'out').mkdir()
            (work / 'out' / 'dry-run.yaml').write_bytes(output)
            problems += kubeconform(work / 'out' / 'dry-run.yaml', work / 'kubeconform')
        if args.k3s and not problems:
            problems += k3s_apply(inputs, work)
    finally:
        shutil.rmtree(work)
    if problems:
        print('FAIL:\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    print('PASS: deploy_objects.py lists what the chart reads; its dry run is kubeconform-valid and holds no value'
          + ('; --apply created and updated every object on k3s' if args.k3s else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
