"""Rehearse the chart README's model fill Job in local Linux containers. Python 3.12+, stdlib.

    python3 scripts/checks/model_fill_rehearsal.py --image <local recognition image>

No cluster, no network, no model weights. The Job's command, user, group, memory limit, mount
path and read-only root come from the README manifest (infrastructure/kubernetes/README.md),
so the rehearsal runs what an operator would apply. What stands in for the cluster:

  - the claim is a Docker volume, group 10001 and setgid, as the kubelet prepares a volume for
    fsGroup 10001;
  - the upstream files are synthetic random bytes with the pinned sizes, listed in a synthetic
    models.lock.json; this branch's feasibility.py, unchanged, is mounted over the image's;
  - Hugging Face is replaced by a sitecustomize shim that serves those bytes for the exact
    pinned URLs (repository, revision, file) and refuses any other URL.

Checks: the fill fills the volume as the Job's user; a rerun only verifies (the shim refuses
every download); a corrupt download fails the Job and leaves no file behind; the worker's
read-only mount verifies the files the way the worker does at startup and cannot write them.
It does not prove the real download, the release image, k3s, fsGroup or local-path. Exit 0 = PASS.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import uuid

ROOT = Path(__file__).resolve().parents[2]
README = 'infrastructure/kubernetes/README.md'
EXPERIMENTS = 'services/recognition/experiments'
MODEL_CACHE = '/var/cache/cirrus-models'  # values.yaml CIRRUS_RECOGNITION_MODEL_CACHE
WORKDIR = '/opt/cirrus'                    # the image's working directory (infrastructure/docker/recognition)
TIMEOUT = 600

SHIM = r'''"""Rehearsal only: serve synthetic upstream files for the pinned URLs, refuse the rest."""
import json, os, urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_lock = json.load(open(os.path.join(_HERE, 'served.json')))


class _Served:
    """The file, streamed in the reader's chunks (never whole in memory: the Job has 128 MiB);
    with REHEARSAL_CORRUPT naming it, its first byte is flipped."""

    def __init__(self, path, corrupt):
        self._file, self._corrupt = open(path, 'rb'), corrupt

    def read(self, size=-1):
        chunk = self._file.read(size)
        if self._corrupt and chunk:
            chunk, self._corrupt = bytes([chunk[0] ^ 1]) + chunk[1:], False
        return chunk

    def close(self):
        self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
        return False


def _urlopen(url, timeout=None):
    if os.environ.get('REHEARSAL_SERVE') == 'none':
        raise OSError('rehearsal: download refused')
    if url not in _lock:
        raise OSError(f'rehearsal: unexpected URL {url}')
    return _Served(os.path.join(_HERE, 'upstream', _lock[url]), os.environ.get('REHEARSAL_CORRUPT') == _lock[url])


urllib.request.urlopen = _urlopen
'''


def fill_job(readme_text):
    """The fill Job's settings from the README manifest: command, user, memory, mount, root."""
    block = re.search(r"kind: Job\nmetadata: \{name: cirrus-recognition-models-fill\}\n(.*?)\nEOF\n",
                      readme_text, re.S)
    if not block:
        raise ValueError('README has no cirrus-recognition-models-fill Job')
    text = block.group(1)

    def one(pattern):
        found = re.findall(pattern, text)
        if len(found) != 1:
            raise ValueError(f'README fill Job: expected one match of {pattern!r}, found {len(found)}')
        return found[0]
    return {
        'command': json.loads(one(r'command: (\[.*\]),\n')),
        'user': int(one(r'runAsUser: (\d+)')),
        'group': int(one(r'runAsGroup: (\d+)')),
        'fs_group': int(one(r'fsGroup: (\d+)')),
        'memory': one(r'limits: \{cpu: \w+, memory: (\d+Mi)\}'),
        'mount': one(r'volumeMounts: \[\{name: models, mountPath: (/[\w/-]+)\}\]'),
        'read_only_root': one(r'readOnlyRootFilesystem: (\w+)') == 'true',
    }


def synthetic_lock(lock, seed=b'cirrus-rehearsal'):
    """(lock, {filename: bytes}): the selected files replaced by random bytes of the pinned sizes."""
    lock = json.loads(json.dumps(lock))
    files = {}
    for model in lock['models']:
        if model['id'] not in lock['selected']:
            continue
        for name, size_key, sha_key in ((model['filename'], 'size_bytes', 'sha256'),
                                        (model['id'] + '.LICENSE', 'license_size_bytes', 'license_sha256')):
            data = synthetic_bytes(seed + name.encode(), model[size_key])
            files[name] = data
            model[sha_key] = hashlib.sha256(data).hexdigest()
    return lock, files


def synthetic_bytes(seed, size):
    out, block = bytearray(), hashlib.sha256(seed).digest()
    while len(out) < size:
        block = hashlib.sha256(block).digest()
        out += block * 1024
    return bytes(out[:size])


def served_urls(lock):
    """{pinned URL: file name}, as feasibility.artifacts builds them."""
    urls = {}
    for model in lock['models']:
        if model['id'] in lock['selected']:
            base = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/"
            urls[base + model['filename']] = model['filename']
            urls[base + 'LICENSE'] = model['id'] + '.LICENSE'
    return urls


def tar_bytes(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.uid, info.gid = len(data), 0o444, 0, 0
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def docker(*args, stdin=None, check=True):
    result = subprocess.run(['docker', *args], input=stdin, capture_output=True, timeout=TIMEOUT)
    if check and result.returncode:
        raise RuntimeError(f'docker {" ".join(args[:3])}... failed: {result.stderr.decode()[-1500:]}')
    return result


def run(root, image):
    job = fill_job((root / README).read_text(encoding='utf-8'))
    lock, files = synthetic_lock(json.loads((root / EXPERIMENTS / 'models.lock.json').read_text()))
    overlay = {'feasibility.py': (root / EXPERIMENTS / 'feasibility.py').read_bytes(),
               'models.lock.json': json.dumps(lock, indent=2).encode()}
    shim = {'sitecustomize.py': SHIM.encode(), 'served.json': json.dumps(served_urls(lock)).encode(),
            **{f'upstream/{name}': data for name, data in files.items()}}
    tag = uuid.uuid4().hex[:8]
    volumes = {kind: f'cirrus-rehearsal-{kind}-{tag}' for kind in ('overlay', 'shim', 'claim', 'claim2')}
    results = []
    memory = job['memory'].removesuffix('Mi') + 'm'
    user = f"{job['user']}:{job['group']}"

    def contained(*args, env=()):
        flags = ['run', '--rm', '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                 '--memory', memory, '--memory-swap', memory, '--user', user, '--group-add', str(job['fs_group']),
                 '-w', WORKDIR, '-v', f"{volumes['shim']}:/rehearsal:ro",
                 '-v', f"{volumes['overlay']}:{WORKDIR}/{EXPERIMENTS}:ro",
                 '-e', 'PYTHONPATH=/rehearsal',
                 '--read-only']  # and no --tmpfs: no writable /tmp, as in the pod
        for item in env:
            flags += ['-e', item]
        return docker(*flags, *args, check=False)

    def check(label, ok, detail=''):
        results.append((label, ok))
        print(f"  {'ok  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail and not ok else ''}")

    try:
        for volume in volumes.values():
            docker('volume', 'create', volume)
        for kind, entries in (('overlay', overlay), ('shim', shim)):
            docker('run', '--rm', '-i', '--network', 'none', '-v', f"{volumes[kind]}:/t", '--user', '0',
                   '--entrypoint', 'tar', image, '-x', '-C', '/t', stdin=tar_bytes(entries))
        for claim in ('claim', 'claim2'):  # what the kubelet does for fsGroup: group, setgid, g+rwx
            docker('run', '--rm', '--network', 'none', '-v', f'{volumes[claim]}:/c', '--user', '0',
                   '--entrypoint', 'sh', image, '-c', f"chown 0:{job['fs_group']} /c && chmod 2775 /c")
        claim_mount = ['-v', f"{volumes['claim']}:{job['mount']}"]

        check('README Job runs with a read-only root', job['read_only_root'])
        filled = contained(*claim_mount, '--entrypoint', job['command'][0], image, *job['command'][1:])
        check('fill Job command succeeds under the Job limits', filled.returncode == 0,
              filled.stderr.decode()[-800:])
        listing = docker('run', '--rm', '--network', 'none', '-v', f"{volumes['claim']}:/c:ro", '--entrypoint',
                         'sh', image, '-c', 'cd /c && stat -c "%n %u %s %a" * && sha256sum *', check=False)
        text = listing.stdout.decode()
        expected = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in files.items()}
        stats = dict((line.split()[0], line.split()[1:]) for line in text.splitlines()
                     if len(line.split()) == 4)
        sums = {line.split()[1]: line.split()[0] for line in text.splitlines() if len(line.split()) == 2}
        check('claim holds exactly the four pinned files, owned by the Job user',
              set(stats) == set(expected) and all(stats[n][0] == str(job['user']) for n in stats), text)
        check('each filled file has the pinned size and SHA-256',
              all(stats.get(n, [None, None])[1] == str(size) and sums.get(n) == sha
                  for n, (size, sha) in expected.items()))

        rerun = contained(*claim_mount, '--entrypoint', job['command'][0], image, *job['command'][1:],
                          env=['REHEARSAL_SERVE=none'])
        check('a rerun only verifies (every download refused)', rerun.returncode == 0,
              rerun.stderr.decode()[-800:])

        victim = lock['models'][[m['id'] for m in lock['models']].index(lock['selected'][0])]['filename']
        bad = contained('-v', f"{volumes['claim2']}:{job['mount']}", '--entrypoint', job['command'][0], image,
                        *job['command'][1:], env=[f'REHEARSAL_CORRUPT={victim}'])
        left = docker('run', '--rm', '--network', 'none', '-v', f"{volumes['claim2']}:/c:ro", '--entrypoint',
                      'sh', image, '-c', 'ls -A /c', check=False).stdout.decode().split()
        check('a corrupt download fails the Job', bad.returncode != 0 and b'Missing or corrupt' in bad.stderr,
              bad.stderr.decode()[-800:])
        check('and leaves neither that file nor a partial one', not any(n.startswith(victim) for n in left),
              ' '.join(left))

        verify = ("import sys; sys.path.insert(0, 'services/recognition/experiments'); import feasibility; "
                  f"feasibility.artifacts(cache='{MODEL_CACHE}'); open('{MODEL_CACHE}/probe', 'w')")
        worker = contained('-v', f"{volumes['claim']}:{MODEL_CACHE}:ro", '--entrypoint', 'python3', image,
                           '-B', '-c', verify, env=['REHEARSAL_SERVE=none'])
        err = worker.stderr.decode()
        check('the worker\'s read-only mount verifies all files, then refuses a write',
              worker.returncode != 0 and 'Read-only file system' in err and 'corrupt' not in err, err[-800:])
    finally:
        for volume in volumes.values():
            docker('volume', 'rm', '-f', volume, check=False)
    return all(ok for _, ok in results)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--image', required=True,
                        help=f'a local recognition image with the repository in {WORKDIR} (never pulled here)')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if docker('image', 'inspect', args.image, check=False).returncode:
        print(f'FAIL: image {args.image} is not local; this rehearsal never pulls')
        return 1
    print(f'model fill rehearsal with {args.image} (no network, synthetic files):')
    ok = run(args.root.resolve(), args.image)
    print('PASS: model fill Job rehearsal' if ok else 'FAIL: model fill Job rehearsal')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
