"""Preview and publish canonical roadmap issues with GitHub CLI.

Run from any directory. Preview is the default and never contacts GitHub.
"""
import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = 'nine11-tech/CIRRUS'
OWNERS = {
    'R1': ('Abderrahman (Chaoui)', 'ChAoUiv04sh', 'Product / Frontend'),
    'R2': ('Khalid', 'khalidfaqir', 'OpenStack / Terraform'),
    'R3': ('Hamza', 'mizolah123', 'Backend / PostgreSQL'),
    'R4': ('Anass', 'nine11-tech', 'Recognition / Privacy'),
    'R5': ('Ismail', 'oubellaismail', 'Kafka / Platform'),
}
AREAS = {
    'R1': 'apps/web/ and tests/e2e/',
    'R2': 'infrastructure/ and docs/operations/',
    'R3': 'services/auth/, services/students/, services/attendance/ and database migrations',
    'R4': 'services/recognition/ and evaluation fixtures',
    'R5': 'services/notifications/, infrastructure/kubernetes/ and CI workflows',
}


def gh(*args):
    result = subprocess.run(['gh', *args], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def body(issue):
    display, _, team = OWNERS[issue['owner']]
    dependencies = ', '.join(issue['deps']) or 'None'
    criteria = '\n'.join(f'- [ ] {item}' for item in issue['accept'])
    return (
        f"## Description\n{issue['desc']}\n\n"
        f"## Backlog fields\n"
        f"ID: {issue['id']}\n"
        f"Sprint: S{issue['sprint']}\n"
        f"Team: {team}\n"
        f"Owner (CSV display name): {display}\n"
        f"Owner role: {issue['owner']}\n"
        f"Support roles: {', '.join(issue['support']) or 'None'}\n"
        f"Priority: {issue['priority']}\n"
        f"Estimated points: {issue['points']}\n"
        f"Dependencies: {dependencies}\n"
        f"Tags: {', '.join(issue['tags'])}\n"
        f"Deliverable: {AREAS[issue['owner']]} — {issue['title']} and test evidence\n"
        f"Initial status: To Do\n\n"
        f"## Acceptance criteria\n{criteria}\n"
    )


def check_assignees(issues):
    pages = json.loads(gh('api', '--paginate', '--slurp',
                         f'repos/{REPOSITORY}/assignees?per_page=100'))
    available = {person['login'].lower() for page in pages for person in page}
    required = {OWNERS[issue['owner']][1] for issue in issues}
    missing = sorted(login for login in required if login.lower() not in available)
    if missing:
        raise ValueError('Unavailable GitHub assignees: ' + ', '.join(missing)
                         + '. Resolve repository access before publishing; no issues were changed.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true', help='Create missing issues on GitHub')
    parser.add_argument('--project-number', type=int, help='Add created and existing issues to this user project')
    args = parser.parse_args(argv)
    if args.project_number is not None and args.project_number < 1:
        parser.error('--project-number must be positive')
    issues = json.loads((ROOT / 'docs/sprints/backlog.json').read_text())
    if len(issues) != 81 or len({item['id'] for item in issues}) != 81:
        raise ValueError('Expected 81 unique roadmap issues')
    html = (ROOT / 'roadmap.html').read_text()
    canonical = re.search(r'<script[^>]*id="issue-data"[^>]*>(.*?)</script>', html, re.S)
    if canonical is None or issues != json.loads(canonical.group(1)):
        raise ValueError('Backlog differs from canonical roadmap')
    if not args.publish:
        for item in issues:
            print(f"[{item['id']}] {item['title']} -> @{OWNERS[item['owner']][1]}")
        print(f'Previewed {len(issues)} issues. Use --publish after GitHub authentication.')
        return

    pages = json.loads(gh('api', '--paginate', '--slurp',
                         f'repos/{REPOSITORY}/issues?state=all&per_page=100'))
    existing = [item for page in pages for item in page if 'pull_request' not in item]
    existing_by_id = {}
    for existing_issue in existing:
        match = re.match(r'^\[(S\d\d-\d\d)\]', existing_issue['title'])
        if match:
            if match.group(1) in existing_by_id:
                raise ValueError(f'Duplicate GitHub roadmap ID: {match.group(1)}')
            existing_by_id[match.group(1)] = existing_issue
    check_assignees(issues)
    for item in issues:
        title = f"[{item['id']}] {item['title']}"
        if item['id'] in existing_by_id:
            found = existing_by_id[item['id']]
            url = found['html_url']
            print(f"Existing [{item['id']}] #{found['number']}: {url}")
            if found['title'] != title:
                print(f'  Review title and content manually: {found["title"]}')
            assignee = OWNERS[item['owner']][1]
            if assignee.lower() not in {person['login'].lower() for person in found['assignees']}:
                gh('issue', 'edit', str(found['number']), '--repo', REPOSITORY,
                   '--add-assignee', assignee)
                print(f'  Assigned @{assignee}')
        else:
            with tempfile.TemporaryDirectory(prefix='cirrus-issue-') as temp:
                body_path = Path(temp) / 'body.md'
                body_path.write_text(body(item), encoding='utf-8')
                url = gh('issue', 'create', '--repo', REPOSITORY, '--title', title,
                         '--body-file', str(body_path), '--assignee', OWNERS[item['owner']][1])
            print(f'Created {title}: {url}')
        if args.project_number:
            try:
                gh('project', 'item-add', str(args.project_number), '--owner', 'nine11-tech', '--url', url)
            except RuntimeError as error:
                if 'already' not in str(error).lower():
                    raise


if __name__ == '__main__':
    main()
