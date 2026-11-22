"""S01-06 pin checks: version manifest rules and no floating versions in the repo.

Standard library only (Python 3.12+). Exit 0 = PASS, 1 = violations.
"""
import json
import re
import sys
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = 'infrastructure/versions.toml'
STATUSES = {'approved', 'candidate', 'tbd'}
OWNERS = {'R1', 'R2', 'R3', 'R4', 'R5'}
FIELDS = ('current', 'target', 'evidence', 'owner', 'status')
SKIP_DIRS = {'.git', '.local', '.venv', 'node_modules', '__pycache__'}
IMAGE_REF = re.compile(r'^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]+@sha256:[0-9a-f]{64}$')
ACTION_REF = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$')
EVIDENCE = re.compile(r'#\d+|S0[1-4]-\d{2}')
FLOATING = re.compile(r'(^|[^a-z])latest([^a-z]|$)', re.I)
FROM_LINE = re.compile(r'^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)', re.I | re.M)
IMAGE_LINE = re.compile(r'^\s*image:\s*["\']?([^"\'\s#]+)', re.M)
USES_LINE = re.compile(r'^\s*(?:-\s*)?uses:\s*["\']?([^"\'\s#]+)', re.M)
REQUIREMENT = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==\S+')


def files(root, patterns):
    for pattern in patterns:
        for path in sorted(root.rglob(pattern)):
            if path.is_file() and not SKIP_DIRS.intersection(path.relative_to(root).parts):
                yield path


def entries(manifest):
    for group, items in manifest.items():
        if isinstance(items, dict):
            for name, entry in items.items():
                yield f'{group}.{name}', group, entry


def check_manifest(manifest):
    errors = []
    if manifest.get('schema_version') != 1:
        errors.append('manifest: schema_version must be 1')
    for key, group, entry in entries(manifest):
        if not isinstance(entry, dict):
            errors.append(f'{key}: must be a table')
            continue
        missing = [f for f in FIELDS if not str(entry.get(f, '')).strip()]
        if missing:
            errors.append(f'{key}: missing {", ".join(missing)}')
            continue
        target, status = entry['target'], entry['status']
        if status not in STATUSES:
            errors.append(f'{key}: status must be one of {sorted(STATUSES)}')
        if entry['owner'] not in OWNERS:
            errors.append(f'{key}: owner must be R1..R5')
        if not EVIDENCE.search(entry['evidence']):
            errors.append(f'{key}: evidence must cite an issue (#N) or roadmap ID')
        if FLOATING.search(target):
            errors.append(f'{key}: floating "latest" is not allowed')
        if (target == 'TBD') != (status == 'tbd'):
            errors.append(f'{key}: target "TBD" and status "tbd" go together')
        if status == 'tbd':
            continue
        if group == 'images' and not IMAGE_REF.match(target):
            errors.append(f'{key}: image must be name:tag@sha256:<64 hex>')
        if group == 'ci' and not ACTION_REF.match(target):
            errors.append(f'{key}: action must be owner/repo@<40-hex commit>')
        if group == 'models' and not re.fullmatch(r'[\w.-]+/[\w.-]+@[0-9a-f]{40}', target):
            errors.append(f'{key}: model must be org/repo@<40-hex revision>')
    return errors


def check_images(root, manifest):
    errors = []
    pinned = {e['target'] for e in manifest.get('images', {}).values() if isinstance(e, dict)}
    sources = [(p, FROM_LINE) for p in files(root, ['Dockerfile', 'Dockerfile.*', '*.Dockerfile'])]
    sources += [(p, IMAGE_LINE) for p in files(root, ['compose*.yml', 'compose*.yaml',
                                                    'docker-compose*.yml', 'docker-compose*.yaml'])]
    for path, pattern in sources:
        stages = set()
        text = path.read_text(encoding='utf-8')
        for match in re.finditer(r'^\s*FROM\s+.*\s+AS\s+(\S+)', text, re.I | re.M):
            stages.add(match.group(1).lower())
        for ref in pattern.findall(text):
            if ref.lower() in stages or ref.lower() == 'scratch' or ref.startswith('$'):
                continue
            rel = path.relative_to(root)
            if not IMAGE_REF.match(ref) or FLOATING.search(ref.split('@')[0]):
                errors.append(f'{rel}: image "{ref}" must be name:tag@sha256:<digest>')
            elif ref not in pinned:
                errors.append(f'{rel}: image "{ref}" is not listed in {MANIFEST}')
    return errors


def check_actions(root):
    errors = []
    for path in files(root, ['*.yml', '*.yaml']):
        rel = path.relative_to(root)
        if rel.parts[:2] != ('.github', 'workflows'):
            continue
        for ref in USES_LINE.findall(path.read_text(encoding='utf-8')):
            if ref.startswith(('./', 'docker://')):
                continue
            if not ACTION_REF.match(ref):
                errors.append(f'{rel}: action "{ref}" must be pinned to a full commit SHA')
    return errors


def check_python_locks(root, manifest):
    errors = []
    for path in files(root, ['requirements*.lock', '*.lock.txt']):
        rel = path.relative_to(root)
        text = path.read_text(encoding='utf-8')
        logical = re.sub(r'\\\n', ' ', text)
        for line in logical.splitlines():
            line = line.split('#', 1)[0].strip()
            if not line or line.startswith('-'):
                continue
            if not REQUIREMENT.match(line):
                errors.append(f'{rel}: "{line.split()[0]}" must be pinned with ==')
            elif '--hash=sha256:' not in line:
                errors.append(f'{rel}: "{line.split()[0]}" has no --hash')
    for key, _, entry in entries({'locks': manifest.get('locks', {})}):
        if entry.get('status') == 'approved' and not (root / entry.get('target', '')).is_file():
            errors.append(f'{key}: approved lock file {entry.get("target")} is missing')
    return errors


def check_models(root, manifest):
    """If R4's model lock exists, its revisions must match the manifest."""
    lock = root / 'services/recognition/experiments/models.lock.json'
    if not lock.is_file():
        return []
    errors = []
    locked = {m['id']: f"{m['repository']}@{m['revision']}" for m in json.loads(lock.read_text())['models']}
    for name, entry in manifest.get('models', {}).items():
        if name in locked and locked[name] != entry.get('target'):
            errors.append(f'models.{name}: differs from {lock.relative_to(root)}')
    return errors


def check(root=ROOT):
    root = Path(root)
    path = root / MANIFEST
    try:
        manifest = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        return [f'{MANIFEST}: cannot read ({type(error).__name__})']
    return (check_manifest(manifest) + check_images(root, manifest) + check_actions(root)
            + check_python_locks(root, manifest) + check_models(root, manifest))


if __name__ == '__main__':
    problems = check()
    print('\n'.join(problems) if problems else
          'PASS: version manifest, digest-pinned images, SHA-pinned actions, hashed locks')
    sys.exit(1 if problems else 0)
