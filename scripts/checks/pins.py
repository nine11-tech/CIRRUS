"""S01-06 pin checks: version manifest rules and no floating versions in the repo.

Standard library only (Python 3.12+). Exit 0 = PASS, 1 = violations.
"""
import json
import re
import sys
from pathlib import Path
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_registry  # noqa: E402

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
# YAML is checked without a parser, so it fails closed. An `image`/`uses` key is
# found at the start of a line (block style, optionally a list item) or inside a
# flow mapping/sequence after "{", "[" or ","; it may be quoted and may have spaces
# before the colon. Its value must then be one plain reference on the same line.
# Anything else (value on the next line, block scalar, anchor, alias, tag, nested
# collection) is rejected rather than skipped.
KEY_PREFIX = r'(?:^[ \t]*(?:-[ \t]*)?|[{\[,][ \t]*)'
IMAGE_KEY = re.compile(KEY_PREFIX + r'(["\']?)image\1[ \t]*:', re.M)
USES_KEY = re.compile(KEY_PREFIX + r'(["\']?)uses\1[ \t]*:', re.M)
PLAIN_VALUE = re.compile(r'[ \t]*(["\']?)(?![&*!|>{\[%@`])((?:\$\{[^}\s]*\}|[^"\'\s#,}\]])+)\1'
                         r'(?=[ \t]*(?:$|#|[,}\]]))')
# Exact version only: no wildcard, range or "===" arbitrary equality.
REQUIREMENT = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==[0-9A-Za-z][0-9A-Za-z.+!-]*(?=\s|;|$)')
HASH_OPTION = re.compile(r'--hash[= ](\S+)')
SHA256 = re.compile(r'sha256:[0-9a-f]{64}')
ARG_LINE = re.compile(r'^\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)=["\']?([^"\'\s]+)', re.I | re.M)
VARIABLE = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)')
# Options that pull in more dependency input than the lock line itself.
INCLUDE_OPTION = re.compile(r'^(?:-[rce]|--requirement\b|--constraint\b|--editable\b)')
# S03-11: Kubernetes values and fixtures carry images too. Chart templates are Go templates, not
# YAML; their rendered output is checked by scripts/checks/k8s_render.py instead.
KUBERNETES = 'infrastructure/kubernetes'
# A "tbd" image may name a placeholder: tag with "placeholder" and an all-zero digest, so it can
# never be pulled by mistake. Only render fixtures may use it.
PLACEHOLDER_REF = re.compile(r'^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]*placeholder[A-Za-z0-9._+-]*'
                             r'@sha256:0{64}$')
# The release values template (S03-24) names the placeholders as the images still to fill in;
# scripts/checks/release_values.py refuses it until each is a pinned digest.
PLACEHOLDER_DIRS = ('infrastructure/kubernetes/fixtures/', 'infrastructure/kubernetes/values-release.example.yaml')


def yaml_values(key, text, rel):
    """Return (values, errors) for every `key`; unreadable values are errors."""
    values, errors = [], []
    for match in key.finditer(text):
        rest = text[match.end():].split('\n', 1)[0]
        value = PLAIN_VALUE.match(rest)
        if value:
            values.append(value.group(2))
        else:
            line = text.count('\n', 0, match.start()) + 1
            errors.append(f'{rel}:{line}: "{match.group(0).strip(" \t-{[,")}" must be followed by one '
                          'plain reference on the same line')
    return values, errors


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
        if 'placeholder' in entry:
            if group != 'images' or status != 'tbd':
                errors.append(f'{key}: only a "tbd" image may have a placeholder')
            elif not PLACEHOLDER_REF.match(str(entry['placeholder'])):
                errors.append(f'{key}: placeholder must be name:<tag with "placeholder">@sha256:<64 zeros>')
        if group == 'images':
            errors += release_image_errors(key, entry)
        if status == 'tbd':
            continue
        if group == 'images' and not IMAGE_REF.match(target):
            errors.append(f'{key}: image must be name:tag@sha256:<64 hex>')
        if group == 'ci' and not ACTION_REF.match(target):
            errors.append(f'{key}: action must be owner/repo@<40-hex commit>')
        if group == 'models' and not re.fullmatch(r'[\w.-]+/[\w.-]+@[0-9a-f]{40}', target):
            errors.append(f'{key}: model must be org/repo@<40-hex revision>')
    return errors


def release_image_errors(key, entry):
    """A pinned CIRRUS release image (target unless "tbd", current when it is a reference) must
    come from ghcr.io/nine11-tech (scripts/checks/release_registry.py). Placeholders are not
    checked here; an images.cirrus-<name> entry must also name its own image."""
    name = key.removeprefix('images.cirrus-') if key.startswith('images.cirrus-') else None
    expected = name if name in release_registry.RELEASE_IMAGES else None
    refs = [entry['target']] if entry.get('status') != 'tbd' else []
    refs += [entry['current']] if '@' in str(entry.get('current', '')) else []
    return [f'{key}: {problem}' for ref in refs for problem in release_registry.problems(ref, expected)]


def check_image_ref(rel, ref, pinned, placeholders=frozenset()):
    if not IMAGE_REF.match(ref) or FLOATING.search(ref.split('@')[0]):
        return [f'{rel}: image "{ref}" must be name:tag@sha256:<digest>']
    if ref in placeholders:
        if str(rel).startswith(PLACEHOLDER_DIRS):
            return []
        return [f'{rel}: placeholder image "{ref}" is allowed only in {", ".join(PLACEHOLDER_DIRS)}']
    if ref not in pinned:
        return [f'{rel}: image "{ref}" is not listed in {MANIFEST}']
    return []


def resolve(ref, args):
    """Substitute Dockerfile ARG defaults; None if any variable has no default."""
    unresolved = []

    def value(match):
        name = match.group(1) or match.group(2)
        if name not in args:
            unresolved.append(name)
            return ''
        return args[name]
    result = VARIABLE.sub(value, ref)
    return None if unresolved or '$' in result else result


def pinned_images(manifest):
    return {e['target'] for e in manifest.get('images', {}).values() if isinstance(e, dict)}


def placeholder_images(manifest):
    return {e['placeholder'] for e in manifest.get('images', {}).values()
            if isinstance(e, dict) and e.get('status') == 'tbd' and 'placeholder' in e}


def kubernetes_values(root):
    """Helm values files anywhere, and every YAML file under infrastructure/kubernetes except
    chart templates."""
    found = set(files(root, ['values*.yaml', 'values*.yml']))
    base = root / KUBERNETES
    if base.is_dir():
        found |= {p for p in files(base, ['*.yaml', '*.yml']) if 'templates' not in p.relative_to(base).parts}
    return sorted(found)


def check_images(root, manifest):
    errors = []
    pinned, placeholders = pinned_images(manifest), placeholder_images(manifest)
    sources = [(p, FROM_LINE) for p in files(root, ['Dockerfile', 'Dockerfile.*', '*.Dockerfile'])]
    sources += [(p, IMAGE_KEY) for p in files(root, ['compose*.yml', 'compose*.yaml',
                                                    'docker-compose*.yml', 'docker-compose*.yaml'])]
    sources += [(p, IMAGE_KEY) for p in kubernetes_values(root)]
    for path, pattern in sources:
        stages = set()
        text = path.read_text(encoding='utf-8')
        rel = path.relative_to(root)
        for match in re.finditer(r'^\s*FROM\s+.*\s+AS\s+(\S+)', text, re.I | re.M):
            stages.add(match.group(1).lower())
        # FROM only sees global ARGs (declared before the first FROM); stage-local
        # ARGs never change a base image. Compose variables come from the
        # environment at run time, so they cannot be checked and are rejected.
        args = {}
        if pattern is FROM_LINE:
            first = FROM_LINE.search(text)
            args = dict(ARG_LINE.findall(text[:first.start()] if first else text))
        if pattern is FROM_LINE:
            found = FROM_LINE.findall(text)
        else:
            found, problems = yaml_values(pattern, text, rel)
            errors += problems
        for raw in found:
            ref = resolve(raw, args)
            if ref is None:
                errors.append(f'{rel}: image "{raw}" uses a variable without a pinned default')
                continue
            if ref.lower() in stages or ref.lower() == 'scratch':
                continue
            errors += check_image_ref(rel.as_posix(), ref, pinned, placeholders)
    return errors


def check_actions(root, manifest):
    errors = []
    pinned = pinned_images(manifest)
    for path in files(root, ['*.yml', '*.yaml']):
        rel = path.relative_to(root)
        if rel.parts[:2] != ('.github', 'workflows'):
            continue
        found, problems = yaml_values(USES_KEY, path.read_text(encoding='utf-8'), rel)
        errors += problems
        for ref in found:
            if ref.startswith('./'):
                continue
            if ref.startswith('docker://'):
                errors += check_image_ref(rel, ref.removeprefix('docker://'), pinned)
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
            if not line:
                continue
            if INCLUDE_OPTION.match(line):
                errors.append(f'{rel}: "{line.split()[0]}" includes unchecked dependency '
                              'input; list every requirement in the lock')
                continue
            if line.startswith('-'):
                continue  # Installer options such as --only-binary carry no dependency.
            name = line.split()[0]
            hashes = HASH_OPTION.findall(line)
            if not REQUIREMENT.match(line):
                errors.append(f'{rel}: "{name}" must be pinned to one exact version with ==')
            elif not hashes:
                errors.append(f'{rel}: "{name}" has no --hash')
            elif not all(SHA256.fullmatch(h) for h in hashes):
                errors.append(f'{rel}: "{name}" has a hash that is not sha256:<64 hex>')
    for key, _, entry in entries({'locks': manifest.get('locks', {})}):
        if entry.get('status') == 'approved' and not (root / entry.get('target', '')).is_file():
            errors.append(f'{key}: approved lock file {entry.get("target")} is missing')
    return errors


def check_models(root, manifest):
    """If R4's model lock exists, every manifest model must be in it at the same revision."""
    lock = root / 'services/recognition/experiments/models.lock.json'
    if not lock.is_file():
        return []
    errors = []
    locked = {m['id']: f"{m['repository']}@{m['revision']}" for m in json.loads(lock.read_text())['models']}
    for name, entry in manifest.get('models', {}).items():
        if not isinstance(entry, dict) or entry.get('status') == 'tbd':
            continue
        if name not in locked:
            errors.append(f'models.{name}: missing from {lock.relative_to(root)}')
        elif locked[name] != entry.get('target'):
            errors.append(f'models.{name}: differs from {lock.relative_to(root)}')
    return errors


def check(root=ROOT):
    root = Path(root)
    path = root / MANIFEST
    try:
        manifest = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        return [f'{MANIFEST}: cannot read ({type(error).__name__})']
    return (check_manifest(manifest) + check_images(root, manifest) + check_actions(root, manifest)
            + check_python_locks(root, manifest) + check_models(root, manifest))


if __name__ == '__main__':
    problems = check()
    local, refused = release_registry.local_registry()
    problems += refused
    if local:
        print(f'NOTE: {release_registry.OPT_IN}={local}: CIRRUS release images may also come from this local '
              'registry (dry run only; never for a real release)')
    print('\n'.join(problems) if problems else
          'PASS: version manifest, digest-pinned images, SHA-pinned actions, hashed locks')
    sys.exit(1 if problems else 0)
