"""Read-only S01-01 documentary checks; a new reconstruction, not Step 13 replay."""
import argparse
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit

REPORT = 'docs/sprints/S01-01-scope-and-work-packages.md'
HISTORICAL_REF = 'ee660c14139c1f1669185f1076354ffb02f9c65a'
SCOPE_REF = '8f955af5d34a68ad5e7a06f64de9144dab56d642'
PROTECTED = (
    'roadmap.html', 'docs/sprints/backlog.json', 'scripts/issues/publish.py',
    'AGENTS.md', 'CONTRIBUTING.md', 'Makefile', 'scripts/checks/validate.py',
    'docs/decisions/0001-foundation.md', 'docs/decisions/0002-local-cloud.md',
    'docs/architecture/overview.md', 'docs/source/requirements.txt',
    'docs/sprints/README.md', 'docs/sprints/S01-07-foundation-acceptance.md',
    'scripts/checks/audit_clean_clone.py', 'tests/test_clean_clone_audit.py',
)
SECTION_TITLES = (
    'Purpose and scope', 'Five individual work packages', 'Meeting cadence',
    'Decision and risk log', 'Sample local acceptance report',
    'Acceptance criteria assessment', 'Outstanding confirmations',
)
LOG_HEADER = ('Unique ID', 'Question, decision or risk', 'Responsible owner',
              'Status', 'Next action', 'Evidence/reference')
LINK = re.compile(r'\[[^\]\n]+\]\(([^)\n]+)\)')
MAX_INPUT = 8 * 1024 * 1024


class InputError(Exception):
    """An input could not be read safely; verification is incomplete."""


class CheckFailure(Exception):
    """A stable, contextual reason for rejecting documentary input."""


def require(condition, reason):
    if not condition:
        raise CheckFailure(reason)


@dataclass
class Inputs:
    report: str
    historical_report: str
    scope_report: str
    backlog: list
    roadmap: list
    owners: dict
    resources: dict
    protected_current: dict
    protected_reference: dict
    references: dict


def sections(text):
    matches = list(re.finditer(r'^## (\d+)\. (.+)$', text, re.M))
    require([m.group(1) for m in matches] == [str(n) for n in range(1, 8)],
            'sections:expected_1_through_7_once')
    require(tuple(m.group(2) for m in matches) == SECTION_TITLES, 'sections:titles')
    return {int(m.group(1)): text[m.start():matches[i + 1].start()
                                if i + 1 < len(matches) else len(text)]
            for i, m in enumerate(matches)}


def table(text, header):
    """Parse one contextual pipe table, rejecting malformed or duplicate tables."""
    blocks = re.findall(r'(?:^\|.*\|[ \t]*\n?)+', text, re.M)
    found = []
    for block in blocks:
        rows = [[cell.strip() for cell in re.split(r'(?<!\\)\|', line.strip())[1:-1]]
                for line in block.splitlines()]
        if rows and tuple(rows[0]) == tuple(header):
            require(len(rows) >= 2 and all(re.fullmatch(r':?-{3,}:?', c)
                                          for c in rows[1]), 'table:separator')
            require(all(len(row) == len(header) for row in rows), 'table:columns')
            found.append(rows[2:])
    require(len(found) == 1, 'table:missing_or_duplicate:' + header[0])
    return found[0]


def packages(text):
    matches = list(re.finditer(r'^### (R\d+) — (.+)$', text, re.M))
    require([m.group(1) for m in matches] == ['R1', 'R2', 'R3', 'R4', 'R5'],
            'packages:expected_R1_through_R5_once')
    return {m.group(1): text[m.start():matches[i + 1].start()
                            if i + 1 < len(matches) else len(text)]
            for i, m in enumerate(matches)}


def check_a01(data):
    sec = sections(data.report)
    for role, body in packages(sec[2]).items():
        owner = re.findall(r'^Recorded owner: (.+), GitHub `([^`]+)`\.$', body, re.M)
        require(len(owner) == 1 and owner[0] == tuple(data.owners[role][:2]),
                'package_owner:' + role)
        require('Responsibility assignment: CONFIRMED by the reported unanimous team agreement.'
                in body and 'Detailed handoffs: PENDING CONFIRMATION' in body,
                'package_attribution:' + role)
    require('Evidence: direct report from the team coordinator.' in sec[2]
            and 'Meeting minutes and individual approval links: NOT PROVIDED.' in sec[2],
            'responsibility_provenance')
    rows = table(sec[3], ('Item', 'Arrangement and status'))
    required = {'Frequency', 'Day', 'Time', 'Timezone', 'Duration', 'Communication channel',
                'Meeting coordinator', 'Decision-log maintainer', 'Schedule approval'}
    require(len(rows) == len(required) and {r[0] for r in rows} == required,
            'cadence:required_fields')
    require(all(value.strip() and 'CONFIRMED' in value
                and not re.search(r'\b(?:TBD|PROPOSED|PENDING)\b', value)
                for _, value in rows), 'cadence:confirmation_fields')
    require(all(value.split(' — ')[0].strip() not in {'', 'CONFIRMED'}
                for key, value in rows if key != 'Schedule approval'), 'cadence:values')
    evidence = re.findall(r'^Evidence source: (.+)$', sec[3], re.M)
    require(len(evidence) == 1
            and 'team agreement communicated through WhatsApp, as reported directly by R1'
            in evidence[0], 'cadence:reported_evidence_attribution')
    require('not an independently inspected WhatsApp transcript' in evidence[0]
            and 'none are inferred' in evidence[0], 'cadence:authenticity_limit')
    require(not re.search(r'(?mi)^.*\b(?:proof of agreement|independently authenticated|'
                          r'independently verified agreement)\b', sec[3]),
            'cadence:unsupported_proof_claim')


def check_a02(data):
    rows = table(sections(data.report)[4], LOG_HEADER)
    require(bool(rows), 'log:empty')
    ids = [row[0] for row in rows]
    require(all(re.fullmatch(r'S01-01-[QR]\d+', item) for item in ids), 'log:id_format')
    require(len(set(ids)) == len(ids), 'log:duplicate_id')
    for ident, question, owner, status, action, evidence in rows:
        require(bool(owner), 'log:empty_owner:' + ident)
        require(all((question, status, action, evidence)), 'log:empty_field:' + ident)
        qualified = re.search(r'[^;:]+:\s*(?:TBD|Unassigned)\b', owner)
        require(not re.search(r'\bunknown\b', owner, re.I)
                and (re.search(r'\bR[1-5]\b', owner) or qualified),
                'log:unqualified_owner:' + ident)
        for unknown in re.finditer(r'\b(?:TBD|Unassigned)\b', owner):
            require(re.search(r'[^;:]+:\s*$', owner[:unknown.start()]),
                    'log:unqualified_owner:' + ident)
        if ident.startswith('S01-01-R'):
            require(question.startswith('Risk:') and status.startswith('OPEN — RISK'),
                    'log:risk_category:' + ident)
        else:
            require(question.startswith(('Question:', 'Original question:'))
                    and (status.startswith('OPEN — QUESTION')
                         or status.startswith('RESOLVED —')), 'log:question_category:' + ident)


def check_a03(data):
    require(data.backlog == data.roadmap, 'canonical:backlog_roadmap_mismatch')
    issue = next(item for item in data.backlog if item['id'] == 'S01-01')
    require(len(issue['accept']) == 2, 'canonical:two_criteria')
    rows = table(sections(data.report)[6],
                 ('Exact acceptance criterion', 'Documentary evidence', 'Current assessment'))
    require([row[0] for row in rows] == issue['accept'], 'criteria:exact_text')
    owner = re.findall(r'^Owner: (R\d+) — (.+), GitHub `([^`]+)`\.$', data.report, re.M)
    require(len(owner) == 1 and owner[0][0] == issue['owner']
            and owner[0][1:] == tuple(data.owners[issue['owner']][:2]), 'metadata:owner')
    expected = (f"Sprint: {issue['sprint']}. Priority: {issue['priority']}. "
                f"Estimate: {issue['points']} points. Support roles: "
                f"{', '.join(issue['support']) or 'none'}. Dependencies: "
                f"{', '.join(issue['deps']) or 'none'}.")
    require(expected in data.report.splitlines(), 'metadata:sprint_priority_support_dependencies')


def check_a04(data):
    sample = sections(data.report)[5]
    require(sample == sections(data.historical_report)[5], 'sample:historical_bytes')
    rows = table(sample, ('Case', 'Check or review procedure', 'Expected result',
                          'Observed result', 'Evidence reference'))
    require([row[0] for row in rows] == [f'EX-{n:02}' for n in range(1, 7)], 'sample:six_cases')
    require(all(row[3:] == ['NOT RUN', 'NOT RUN'] for row in rows), 'sample:not_run')


def local_link(target):
    """Resolve a report-relative URL lexically; never follow a URL or execute it."""
    url = urlsplit(target)
    if url.scheme in {'http', 'https'} and url.netloc:
        return None
    require(not url.scheme and not url.netloc and not url.query, 'links:unsupported_url')
    path = unquote(url.path)
    require(not path.startswith('/') and '\\' not in path, 'links:outside_repository')
    parts = list(PurePosixPath(REPORT).parent.parts) if path else []
    for part in PurePosixPath(path or REPORT).parts:
        if part == '..':
            require(bool(parts), 'links:outside_repository')
            parts.pop()
        elif part != '.':
            parts.append(part)
    return '/'.join(parts), unquote(url.fragment)


class ExplicitAnchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        self.ids.update(value for key, value in attrs
                        if value and (key == 'id' or (tag == 'a' and key == 'name')))


def anchors(text):
    parser = ExplicitAnchors()
    parser.feed(text)
    counts = Counter()
    result = set(parser.ids)
    # Fenced examples do not create document headings.
    plain = re.sub(r'(?ms)^```[^\n]*\n.*?^```[^\n]*$', '', text)
    for title in re.findall(r'^#{1,6}\s+(.+?)(?:\s+#+)?\s*$', plain, re.M):
        title = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', title)
        slug = re.sub(r'[^\w\- ]', '', title.lower()).replace(' ', '-')
        result.add(slug + (f'-{counts[slug]}' if counts[slug] else ''))
        counts[slug] += 1
    return result


def check_a05(data):
    targets = LINK.findall(data.report)
    require(not (Counter(LINK.findall(data.historical_report)) - Counter(targets)),
            'links:historical_target_removed')
    for target in targets:
        local = local_link(target)
        if local is not None:
            path, fragment = local
            require(path == REPORT or path in data.resources, 'links:missing_target:' + path)
            if fragment:
                content = data.report if path == REPORT else data.resources[path]
                require(fragment in anchors(content), 'links:missing_fragment:' + path)
    ids = {item['id'] for item in data.backlog}
    require(set(re.findall(r'\bS\d\d-\d\d\b', data.report)) <= ids,
            'links:unknown_roadmap_id')


def check_a06(data):
    current, original = sections(data.report), sections(data.scope_report)
    require(packages(current[2]) == packages(original[2]), 'boundaries:package_bodies')
    require(current[3] == original[3], 'boundaries:meeting_provenance')
    require(current[4] == original[4], 'boundaries:decision_log')
    placement = '### Proposed planning-document placement\n'
    require(placement in current[7] and placement in original[7]
            and current[7].split(placement, 1)[1] == original[7].split(placement, 1)[1],
            'boundaries:placement_rationale')
    require(set(data.protected_current) == set(PROTECTED)
            and set(data.protected_reference) == set(PROTECTED)
            and data.protected_current == data.protected_reference,
            'boundaries:protected_files_changed')


CHECKS = (check_a01, check_a02, check_a03, check_a04, check_a05, check_a06)


def verify(data):
    results = []
    for number, check in enumerate(CHECKS, 1):
        result = {'id': f'A{number:02}', 'status': 'PASS'}
        try:
            check(data)
        except CheckFailure as error:
            result.update(status='FAIL', reason=str(error))
        except (KeyError, TypeError, ValueError, IndexError):
            result.update(status='FAIL', reason='input:malformed_check_data')
        results.append(result)
    return results


def parse_owners(source):
    """Read only a literal assignment; never import or execute the publisher."""
    try:
        nodes = [node.value for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and len(node.targets) == 1
                 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'OWNERS']
        if len(nodes) != 1:
            raise ValueError
        owners = ast.literal_eval(nodes[0])
        if not isinstance(owners, dict) or set(owners) != {f'R{n}' for n in range(1, 6)}:
            raise ValueError
        if not all(isinstance(row, (tuple, list)) and len(row) == 3
                   and all(isinstance(value, str) and value for value in row)
                   for row in owners.values()):
            raise ValueError
        return owners
    except (SyntaxError, ValueError, TypeError, RecursionError):
        raise InputError('publisher:malformed_literal_OWNERS') from None


def validate_backlog(items):
    required = {'id', 'accept', 'owner', 'support', 'deps', 'sprint', 'priority', 'points'}
    if not isinstance(items, list) or not items:
        raise InputError('canonical:expected_issue_list')
    for item in items:
        if not isinstance(item, dict) or not required <= item.keys():
            raise InputError('canonical:malformed_issue')
        if not isinstance(item['id'], str) or not re.fullmatch(r'S\d\d-\d\d', item['id']):
            raise InputError('canonical:malformed_id')
        if not isinstance(item['owner'], str) or item['owner'] not in {f'R{n}' for n in range(1, 6)}:
            raise InputError('canonical:malformed_owner')
        for key in ('accept', 'support', 'deps'):
            if not isinstance(item[key], list) or not all(isinstance(x, str) for x in item[key]):
                raise InputError('canonical:malformed_' + key)
        if not item['accept'] or any(not value for value in item['accept']):
            raise InputError('canonical:empty_criteria')
        if any(role not in {f'R{n}' for n in range(1, 6)} for role in item['support']):
            raise InputError('canonical:malformed_support')
        if (type(item['sprint']) is not int or item['sprint'] < 1
                or type(item['points']) is not int or item['points'] < 1
                or not isinstance(item['priority'], str) or not item['priority']):
            raise InputError('canonical:malformed_metadata')
    ids = [item['id'] for item in items]
    if len(set(ids)) != len(ids) or 'S01-01' not in ids:
        raise InputError('canonical:duplicate_or_missing_S01_01')
    if any(dep not in ids for item in items for dep in item['deps']):
        raise InputError('canonical:unknown_dependency')


class Reader:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1')
        if Path(self.git('rev-parse', '--show-toplevel').strip()).resolve() != self.root:
            raise InputError('repo:expected_repository_root')

    def git(self, *args):
        try:
            result = subprocess.run(['git', '-c', 'core.fsmonitor=false', *args],
                                    cwd=self.root, env=self.env, capture_output=True,
                                    timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise InputError('git:unavailable_or_timeout') from None
        if result.returncode:
            raise InputError('git:failed_' + args[0])
        if len(result.stdout) > MAX_INPUT:
            raise InputError('git:input_too_large')
        return result.stdout.decode('utf-8')

    def revision(self, ref):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]*', ref):
            raise InputError('git:invalid_reference')
        oid = self.git('rev-parse', '--verify', '--end-of-options', ref + '^{commit}').strip()
        if not re.fullmatch(r'[0-9a-f]{40}', oid):
            raise InputError('git:invalid_commit')
        return oid

    def file(self, path):
        target = self.root / path
        try:
            if not target.resolve().is_relative_to(self.root) or not target.is_file():
                raise InputError('file:missing_or_escaping:' + path)
            with target.open('rb') as stream:
                content = stream.read(MAX_INPUT + 1)
            if len(content) > MAX_INPUT:
                raise InputError('file:input_too_large:' + path)
            return content.decode('utf-8')
        except (OSError, RuntimeError):
            raise InputError('file:unreadable:' + path) from None


def load_inputs(root, historical_ref, scope_ref):
    reader = Reader(root)
    historical, scope = reader.revision(historical_ref), reader.revision(scope_ref)
    current = {path: reader.file(path) for path in (REPORT, *PROTECTED)}
    historical_report = reader.git('cat-file', 'blob', historical + ':' + REPORT)
    scope_report = reader.git('cat-file', 'blob', scope + ':' + REPORT)
    protected_reference = {path: reader.git('cat-file', 'blob', scope + ':' + path)
                           for path in PROTECTED}
    try:
        backlog = json.loads(current['docs/sprints/backlog.json'])
        match = re.search(r'<script[^>]*id="issue-data"[^>]*>(.*?)</script>',
                          current['roadmap.html'], re.S)
        if not match:
            raise InputError('canonical:missing_roadmap_data')
        roadmap = json.loads(match.group(1))
    except json.JSONDecodeError:
        raise InputError('canonical:invalid_json') from None
    validate_backlog(backlog)
    validate_backlog(roadmap)
    resources = dict(current)
    for target in LINK.findall(current[REPORT]):
        try:
            local = local_link(target)
        except (CheckFailure, ValueError):
            continue  # A05 reports the invalid URL as FAIL, never PASS.
        if local and local[0] not in resources:
            resources[local[0]] = reader.file(local[0])
    return Inputs(current[REPORT], historical_report, scope_report, backlog, roadmap,
                  parse_owners(current['scripts/issues/publish.py']), resources,
                  {path: current[path] for path in PROTECTED}, protected_reference,
                  {'historical_ref': historical, 'scope_ref': scope})


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2],
                        help='repository root; always reads its CURRENT working-tree report')
    parser.add_argument('--historical-ref', default=HISTORICAL_REF,
                        help='fixed Section 5/link-preservation baseline (default: %(default)s)')
    parser.add_argument('--scope-ref', default=SCOPE_REF,
                        help='fixed pre-correction boundary baseline (default: %(default)s)')
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 12):
            raise InputError('Python 3.12+ required')
        data = load_inputs(args.repo, args.historical_ref, args.scope_ref)
        results = verify(data)
        output = {
            'status': 'FAIL' if any(r['status'] != 'PASS' for r in results) else 'PASS',
            'checks': results, 'references': data.references,
            'report_sha256': digest(data.report),
            'input_sha256': {path: digest(text) for path, text in sorted(data.resources.items())},
            'historical_report_sha256': digest(data.historical_report),
            'scope_report_sha256': digest(data.scope_report),
            'verifier_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'limits': ['New mechanical verification, not Step 13 replay.',
                       'No authentication of agreements, messages, authorization or peer approval.',
                       'External links are preserved but not contacted; local inline links and '
                       'ATX-heading/explicit HTML anchors are checked.',
                       'A06 protects the listed canonical/governance/S01-07 paths against scope_ref; '
                       'it is not a general repository security or authorization audit.'],
        }
    except UnicodeError:
        output = {'status': 'ERROR', 'reason': 'input:invalid_utf8', 'checks': [],
                  'limits': ['Incomplete verification; no PASS is claimed.']}
    except InputError as error:
        output = {'status': 'ERROR', 'reason': str(error), 'checks': [],
                  'limits': ['Incomplete verification; no PASS is claimed.']}
    print(json.dumps(output, sort_keys=True, indent=2))
    return {'PASS': 0, 'FAIL': 1, 'ERROR': 2}[output['status']]


if __name__ == '__main__':
    raise SystemExit(main())
