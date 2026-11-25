"""Validate implemented foundation only; no external dependencies."""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def excluded_path(path):
    relative = path.relative_to(ROOT)
    return relative.is_relative_to('apps/web/node_modules') or bool(
        {'.git', '.local', '.venv'}.intersection(relative.parts)
    )


def validate():
    errors = []
    html = (ROOT / 'roadmap.html').read_text()
    original = json.loads(re.search(r'<script[^>]*id="issue-data"[^>]*>(.*?)</script>', html, re.S).group(1))
    data = json.loads((ROOT / 'docs/sprints/backlog.json').read_text())
    if data != original:
        errors.append('Backlog differs from canonical roadmap')
    ids = {i['id'] for i in data}
    if len(ids) != 81 or len(data) != 81:
        errors.append('Expected 81 unique issues')
    for issue in data:
        if any(dep not in ids for dep in issue['deps']):
            errors.append('Unknown dependency: ' + issue['id'])
    for path in ROOT.rglob('*.md'):
        if excluded_path(path):
            continue
        for target in re.findall(r'\[[^\]]*\]\(([^)]+)\)', path.read_text()):
            if '://' not in target and not target.startswith('#'):
                if not (path.parent / target.split('#')[0]).exists():
                    errors.append(f'{path.relative_to(ROOT)}: broken link {target}')
    for path in ROOT.rglob('*.sh'):
        if excluded_path(path):
            continue
        if subprocess.run(['bash', '-n', str(path)], check=False).returncode:
            errors.append('Invalid shell: ' + str(path))
    config = dict(line.split('=', 1) for line in (ROOT / '.env.example').read_text().splitlines()
                  if line and not line.startswith('#'))
    if config.get('CIRRUS_DATA_MODE') != 'synthetic' or config.get('CIRRUS_REVIEW_REQUIRED') != 'true':
        errors.append('Unsafe foundation defaults')
    return errors


if __name__ == '__main__':
    errors = validate()
    print('\n'.join(errors) if errors else 'PASS: roadmap fidelity, dependencies, Markdown links, shell syntax, environment defaults')
    raise SystemExit(bool(errors))
