"""New S01-01 tests: synthetic memory fixtures, not historical Step 13 evidence."""
import contextlib
import copy
from dataclasses import replace
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    's01_01_verifier', ROOT / 'scripts/checks/verify_s01_01_acceptance.py')
verifier = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = verifier
SPEC.loader.exec_module(verifier)


def fixture():
    owners = {f'R{n}': (f'Member{n}', f'synthetic-r{n}', f'Synthetic role {n}')
              for n in range(1, 6)}
    issue = {'id': 'S01-01', 'owner': 'R1', 'sprint': 1, 'priority': 'P0',
             'points': 2, 'support': [], 'deps': [],
             'accept': ['Five work packages, owners and meeting cadence are recorded',
                        'A decision log tracks open questions, risks and owners']}
    package_text = ''.join(
        f'### R{n} — Member{n} — Synthetic role {n}\n\n'
        f'Recorded owner: Member{n}, GitHub `synthetic-r{n}`.\n\n'
        '- Responsibility assignment: CONFIRMED by the reported unanimous team agreement. '
        'Detailed handoffs: PENDING CONFIRMATION; synthetic example only.\n\n'
        for n in range(1, 6))
    cadence = [('Frequency', 'Weekly'), ('Day', 'Sunday'), ('Time', '21:00–22:00'),
               ('Timezone', 'Africa/Casablanca'), ('Duration', '60 minutes'),
               ('Communication channel', 'Discord'), ('Meeting coordinator', 'R1 — Member1'),
               ('Decision-log maintainer', 'R1 — Member1')]
    log_rows = [
        ['S01-01-Q01', 'Original question: synthetic cadence?', 'R1 — coordinator',
         'RESOLVED — reported arrangement', 'Retain reported agreement.', 'Section 3'],
        ['S01-01-Q02', 'Original question: synthetic roles?', 'R1, R2, R3, R4, R5',
         'RESOLVED — responsibility agreement', 'Track handoffs separately.', 'Section 2'],
        ['S01-01-R01', 'Risk: synthetic capacity is unconfirmed.', 'Physical PC owner: TBD',
         'OPEN — RISK', 'Track capacity.', 'Section 4'],
        ['S01-01-Q03', 'Question: synthetic dates?', 'R1', 'OPEN — QUESTION',
         'Track dates.', 'Section 4'],
        ['S01-01-Q04', 'Question: synthetic placement?', 'Placement approval owner: TBD',
         'OPEN — QUESTION', 'Track placement.', 'Section 7'],
        ['S01-01-Q05', 'Question: synthetic handoffs?', 'Specific handoff approvers: Unassigned',
         'OPEN — QUESTION', 'Track handoffs.', 'Section 2'],
    ]
    def render(header, rows):
        return ('| ' + ' | '.join(header) + ' |\n| ' + ' | '.join(['---'] * len(header))
                + ' |\n' + ''.join('| ' + ' | '.join(row) + ' |\n' for row in rows))
    bodies = [
        '[fixture](fixture.md#target); [self](#1-purpose-and-scope).\n',
        'Evidence: direct report from the team coordinator. '
        'Meeting minutes and individual approval links: NOT PROVIDED.\n\n' + package_text,
        render(('Item', 'Arrangement and status'),
               [[key, value + ' — CONFIRMED'] for key, value in cadence]
               + [['Schedule approval', 'CONFIRMED — reported team agreement through WhatsApp']])
        + '\nEvidence source: team agreement communicated through WhatsApp, as reported directly '
        'by R1. This is a reported agreement, not an independently inspected WhatsApp transcript; '
        'no metadata supplied and none are inferred.\n',
        render(verifier.LOG_HEADER, log_rows),
        '**ILLUSTRATIVE TEMPLATE — NOT RUN.**\n\n'
        + render(('Case', 'Check or review procedure', 'Expected result', 'Observed result',
                  'Evidence reference'), [[f'EX-{n:02}', 'Synthetic example', 'Inspect',
                                          'NOT RUN', 'NOT RUN'] for n in range(1, 7)]),
        render(('Exact acceptance criterion', 'Documentary evidence', 'Current assessment'),
               [[criterion, 'Synthetic documentary input', 'Assessment separate']
                for criterion in issue['accept']]),
        'Synthetic questions remain open.\n\n### Proposed planning-document placement\n\n'
        'Synthetic planning documentation belongs in docs/sprints/.\n',
    ]
    report = ('# S01-01 — Synthetic report\n\n'
              'Owner: R1 — Member1, GitHub `synthetic-r1`.\n'
              'Sprint: 1. Priority: P0. Estimate: 2 points. Support roles: none. Dependencies: none.\n\n'
              + ''.join(f'## {n}. {title}\n\n{body}\n'
                        for n, (title, body) in enumerate(zip(verifier.SECTION_TITLES, bodies), 1)))
    return verifier.Inputs(report, report, [issue], copy.deepcopy([issue]), owners,
                           {'docs/sprints/fixture.md': '# Fixture\n\n## Target\n'},
                           {'historical_ref': 'a' * 40})


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()  # Every mutation starts from an independent valid document.

    def result(self, data, ident):
        return next(row for row in verifier.verify(data) if row['id'] == ident)

    def rejected(self, ident, reason, report):
        self.assertEqual(self.result(self.data, ident)['status'], 'PASS')
        self.assertEqual(self.result(replace(self.data, report=report), ident),
                         {'id': ident, 'status': 'FAIL', 'reason': reason})

    def assert_all_pass(self, data):
        self.assertEqual(verifier.verify(self.data),
                         [{'id': f'A{n:02}', 'status': 'PASS'} for n in range(1, 6)])
        self.assertEqual(verifier.verify(data), verifier.verify(self.data))

    def log_report(self, rows):
        log = verifier.sections(self.data.report)[4]
        start = log.index('| Unique ID |')
        end = log.index('\n\n', start)
        table = ('| ' + ' | '.join(verifier.LOG_HEADER) + ' |\n'
                 '| ' + ' | '.join(['---'] * len(verifier.LOG_HEADER)) + ' |\n'
                 + '\n'.join('| ' + ' | '.join(row) + ' |' for row in rows))
        return self.data.report.replace(log[start:end], table, 1)

    def log_rows(self):
        return verifier.table(verifier.sections(self.data.report)[4], verifier.LOG_HEADER)

    def test_positive_A01_through_A05(self):
        self.assert_all_pass(self.data)

    def report_with_r5_handoff(self, attribution):
        report = self.data.report
        package = verifier.packages(verifier.sections(report)[2])['R5']
        revised = package.replace(
            'Detailed handoffs: PENDING CONFIRMATION; synthetic example only.',
            attribution, 1)
        self.assertNotEqual(revised, package)
        return report.replace(package, revised, 1)

    def test_pending_handoff_accepted(self):
        report = self.report_with_r5_handoff('Detailed handoffs: PENDING CONFIRMATION.')
        self.assert_all_pass(replace(self.data, report=report))

    def test_confirmed_handoff_with_evidence_accepted(self):
        for target in ('https://example.invalid/review', 'fixture.md#target'):
            with self.subTest(target=target):
                report = self.report_with_r5_handoff(
                    f'Detailed handoffs: CONFIRMED by [Synthetic review]({target}).')
                self.assert_all_pass(replace(self.data, report=report))

    def test_bare_handoff_confirmation_rejected(self):
        report = self.report_with_r5_handoff('Detailed handoffs: CONFIRMED.')
        self.rejected('A01', 'package_attribution:R5', report)

    def test_empty_handoff_evidence_rejected(self):
        for evidence in ('[Synthetic review]()', '[Synthetic review]( )',
                         '[](https://example.invalid/review)',
                         '[ ](https://example.invalid/review)'):
            with self.subTest(evidence=evidence):
                report = self.report_with_r5_handoff(
                    f'Detailed handoffs: CONFIRMED by {evidence}.')
                self.rejected('A01', 'package_attribution:R5', report)

    def test_malformed_handoff_evidence_rejected(self):
        for evidence in ('[Synthetic review](https://)',
                         '[Synthetic review](https://:443)',
                         '[Synthetic review](https://example.invalid:bad)',
                         '[Synthetic review](https://example.invalid/review'):
            with self.subTest(evidence=evidence):
                report = self.report_with_r5_handoff(
                    f'Detailed handoffs: CONFIRMED by {evidence}.')
                self.rejected('A01', 'package_attribution:R5', report)

    def test_unrelated_link_does_not_supply_handoff_attribution(self):
        for status in ('Detailed handoffs: CONFIRMED.', 'Handoffs confirmed.'):
            with self.subTest(status=status):
                report = self.report_with_r5_handoff(
                    status + '\n\n[Unrelated reference](https://example.invalid/other).')
                self.rejected('A01', 'package_attribution:R5', report)

    def test_valid_question_and_risk_growth(self):
        rows = self.log_rows() + [
            ['S01-01-Q06', 'Question: synthetic follow-up?', 'R5',
             'OPEN — QUESTION', 'Review the fixture.', 'Synthetic evidence'],
            ['S01-01-R02', 'Risk: synthetic follow-up.', 'R2',
             'OPEN — RISK', 'Track the fixture.', 'Synthetic evidence'],
        ]
        self.assert_all_pass(replace(self.data, report=self.log_report(rows)))

    def test_valid_ownership_status_and_evidence_update(self):
        rows = self.log_rows()
        rows[3][2:] = ['R5', 'RESOLVED — synthetic decision',
                       'Retain the synthetic record.', 'Synthetic review reference']
        self.assert_all_pass(replace(self.data, report=self.log_report(rows)))

    def test_qualified_unknown_owners_remain_valid(self):
        for owner in ('Decision approver: TBD', 'Handoff approver: Unassigned',
                      'R1 coordinates; approval owner: TBD'):
            with self.subTest(owner=owner):
                rows = self.log_rows()
                rows[3][2] = owner
                self.assert_all_pass(replace(self.data, report=self.log_report(rows)))

    def test_empty_log_is_rejected(self):
        self.rejected('A02', 'log:empty', self.log_report([]))

    def test_malformed_log_id_is_rejected(self):
        rows = self.log_rows()
        rows[0][0] = 'S01-01-INVALID'
        self.rejected('A02', 'log:id_format', self.log_report(rows))

    def test_missing_required_log_fields_are_rejected(self):
        for column in (1, 3, 4, 5):
            with self.subTest(column=verifier.LOG_HEADER[column]):
                rows = self.log_rows()
                rows[0][column] = ' '
                self.rejected('A02', 'log:empty_field:S01-01-Q01', self.log_report(rows))

    def test_bare_unknown_markers_are_rejected(self):
        for owner in ('TBD', 'Unassigned', 'R1; TBD'):
            with self.subTest(owner=owner):
                rows = self.log_rows()
                rows[0][2] = owner
                self.rejected('A02', 'log:unqualified_owner:S01-01-Q01', self.log_report(rows))

    def test_invalid_question_status_is_rejected(self):
        rows = self.log_rows()
        rows[0][3] = 'DONE'
        self.rejected('A02', 'log:question_category:S01-01-Q01', self.log_report(rows))

    def test_malformed_new_rows_are_rejected(self):
        valid = ['S01-01-Q06', 'Question: synthetic follow-up?', 'R5',
                 'OPEN — QUESTION', 'Review fixture.', 'Synthetic evidence']
        for column, value, reason in (
                (0, 'S01-01-Q01', 'log:duplicate_id'),
                (0, 'invalid', 'log:id_format'),
                (2, '', 'log:empty_owner:S01-01-Q06'),
                (2, 'TBD', 'log:unqualified_owner:S01-01-Q06'),
                (3, 'DONE', 'log:question_category:S01-01-Q06'),
                (5, '', 'log:empty_field:S01-01-Q06')):
            with self.subTest(column=column, value=value):
                row = list(valid)
                row[column] = value
                self.rejected('A02', reason, self.log_report(self.log_rows() + [row]))

    def test_N01_missing_role(self):
        package = verifier.packages(verifier.sections(self.data.report)[2])['R5']
        self.rejected('A01', 'packages:expected_R1_through_R5_once',
                      self.data.report.replace(package, '', 1))

    def test_N02_missing_package_owner(self):
        self.rejected('A01', 'package_owner:R5', self.data.report.replace(
            'Recorded owner: Member5, GitHub `synthetic-r5`.\n', '', 1))

    def test_N03_missing_cadence(self):
        self.rejected('A01', 'cadence:required_fields', self.data.report.replace(
            '| Day | Sunday — CONFIRMED |\n', '', 1))

    def test_N04_missing_reported_attribution(self):
        self.rejected('A01', 'cadence:reported_evidence_attribution', self.data.report.replace(
            'team agreement communicated through WhatsApp, as reported directly by R1',
            'agreement statement without an attributed source', 1))

    def test_N05_empty_log_owner(self):
        self.rejected('A02', 'log:empty_owner:S01-01-Q01', self.data.report.replace(
            '| R1 — coordinator |', '|  |', 1))

    def test_N06_unqualified_unknown(self):
        self.rejected('A02', 'log:unqualified_owner:S01-01-Q01', self.data.report.replace(
            '| R1 — coordinator |', '| unknown |', 1))

    def test_N07_duplicate_log_id(self):
        self.rejected('A02', 'log:duplicate_id', self.data.report.replace(
            '| S01-01-Q02 |', '| S01-01-Q01 |', 1))

    def test_malformed_log_columns(self):
        self.rejected('A02', 'table:columns', self.data.report.replace(
            '| Track handoffs. | Section 2 |', '| Track handoffs. |', 1))

    def test_duplicate_sections(self):
        self.rejected('A01', 'sections:expected_1_through_7_once',
                      self.data.report + '\n## 3. Meeting cadence\n')

    def test_false_authentication_claim(self):
        self.rejected('A01', 'cadence:unsupported_proof_claim', self.data.report.replace(
            '## 4. Decision and risk log',
            'Proof of agreement: independently authenticated.\n\n## 4. Decision and risk log', 1))

    def test_risk_cannot_be_reclassified_as_question(self):
        self.rejected('A02', 'log:risk_category:S01-01-R01',
                      self.data.report.replace('OPEN — RISK', 'OPEN — QUESTION', 1))

    def test_changed_acceptance_criterion(self):
        self.rejected('A03', 'criteria:exact_text', self.data.report.replace(
            self.data.backlog[0]['accept'][0], 'Unexpected synthetic criterion', 1))

    def test_dependency_metadata_cannot_drift(self):
        self.rejected('A03', 'metadata:sprint_priority_support_dependencies',
                      self.data.report.replace('Dependencies: none.', 'Dependencies: S01-01.', 1))

    def test_backlog_must_equal_roadmap(self):
        changed = copy.deepcopy(self.data.backlog)
        changed[0]['points'] = 3
        self.assertEqual(self.result(replace(self.data, backlog=changed), 'A03')['reason'],
                         'canonical:backlog_roadmap_mismatch')

    def test_illustrative_sample_cannot_become_execution(self):
        self.rejected('A04', 'sample:historical_bytes',
                      self.data.report.replace('| NOT RUN | NOT RUN |', '| PASS | NOT RUN |', 1))

    def test_sample_not_run_rule_applies_even_with_explicit_alternative_baseline(self):
        changed = self.data.report.replace('| NOT RUN | NOT RUN |', '| PASS | NOT RUN |', 1)
        self.assertEqual(self.result(replace(self.data, report=changed,
                                            historical_report=changed), 'A04')['reason'],
                         'sample:not_run')

    def test_local_fragment_is_checked(self):
        resources = dict(self.data.resources, **{'docs/sprints/fixture.md': '# Missing anchor\n'})
        self.assertEqual(self.result(replace(self.data, resources=resources), 'A05')['reason'],
                         'links:missing_fragment:docs/sprints/fixture.md')

    def test_local_target_is_checked(self):
        self.assertEqual(self.result(replace(self.data, resources={}), 'A05')['reason'],
                         'links:missing_target:docs/sprints/fixture.md')

    def test_historical_link_removal_is_checked(self):
        self.rejected('A05', 'links:historical_target_removed',
                      self.data.report.replace('[fixture](fixture.md#target)', 'Removed link', 1))

    def test_new_valid_links_are_allowed(self):
        report = self.data.report + '\n[additional](fixture.md#target)\n'
        self.assertEqual(self.result(replace(self.data, report=report), 'A05')['status'], 'PASS')

    def test_unknown_roadmap_id_is_rejected(self):
        self.rejected('A05', 'links:unknown_roadmap_id',
                      self.data.report + '\nUnexpected reference S99-99.\n')

    def test_escaping_link_is_rejected(self):
        self.rejected('A05', 'links:outside_repository',
                      self.data.report + '\n[escape](../../../outside.md)\n')

    def test_markdown_and_explicit_html_anchors(self):
        text = '# Heading\n# Heading\n<a id="explicit"></a>\n```md\n# Example\n```\n'
        self.assertEqual(verifier.anchors(text), {'heading', 'heading-1', 'explicit'})

    def test_package_summary_growth_is_allowed(self):
        report = self.data.report.replace('synthetic example only.',
                                          'synthetic example only; additional deliverable.', 1)
        self.assert_all_pass(replace(self.data, report=report))

    def test_owners_are_parsed_without_executing_publisher(self):
        source = "raise RuntimeError('MUST NOT EXECUTE')\nOWNERS = " + repr(self.data.owners)
        self.assertEqual(verifier.parse_owners(source), self.data.owners)

    def test_executable_owner_mapping_is_rejected(self):
        with self.assertRaisesRegex(verifier.InputError, '^publisher:malformed_literal_OWNERS$'):
            verifier.parse_owners("OWNERS = dict()")

    def test_malformed_backlog_is_rejected(self):
        with self.assertRaisesRegex(verifier.InputError, '^canonical:malformed_issue$'):
            verifier.validate_backlog([{'id': 'S01-01'}])

    def test_deterministic_results_and_no_fixture_mutation(self):
        before = copy.deepcopy(self.data)
        self.assertEqual(verifier.verify(self.data), verifier.verify(self.data))
        self.assertEqual(self.data, before)

    def invoke(self, data=None, error=None):
        output = io.StringIO()
        with patch.object(verifier, 'load_inputs', return_value=data, side_effect=error):
            with contextlib.redirect_stdout(output):
                code = verifier.main([])
        return code, json.loads(output.getvalue())

    def test_cli_success(self):
        code, output = self.invoke(self.data)
        self.assertEqual(code, 0)
        self.assertEqual(output['report_sha256'], verifier.digest(self.data.report))
        self.assertEqual(output['status'], 'PASS')

    def test_cli_output_is_deterministic(self):
        self.assertEqual(self.invoke(self.data), self.invoke(self.data))

    def test_cli_rejects_current_local_edit(self):
        data = replace(self.data, report=self.data.report.replace(
            '| R1 — coordinator |', '| unknown |', 1))
        code, output = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertEqual(output['status'], 'FAIL')
        self.assertEqual(output['report_sha256'], verifier.digest(data.report))

    def test_cli_incomplete_inputs_never_pass(self):
        code, output = self.invoke(error=verifier.InputError('file:missing_or_escaping:synthetic.md'))
        self.assertEqual(code, 2)
        self.assertEqual(output['status'], 'ERROR')
        self.assertEqual(output['checks'], [])

    def test_invalid_utf8_is_an_incomplete_scan_without_payload(self):
        error = UnicodeDecodeError('utf-8', bytes([255]), 0, 1, 'synthetic input')
        code, output = self.invoke(error=error)
        self.assertEqual(code, 2)
        self.assertEqual(output['reason'], 'input:invalid_utf8')

    def test_reader_rejects_missing_file(self):
        reader = verifier.Reader.__new__(verifier.Reader)
        reader.root = ROOT
        with patch.object(Path, 'is_file', return_value=False):
            with self.assertRaisesRegex(verifier.InputError,
                                        '^file:missing_or_escaping:synthetic-missing.md$'):
                reader.file('synthetic-missing.md')

    def test_unavailable_reference_is_explicit(self):
        reader = verifier.Reader.__new__(verifier.Reader)
        reader.root, reader.env = ROOT, {}
        response = subprocess.CompletedProcess(['git'], 128, b'', b'synthetic diagnostic')
        with patch.object(verifier.subprocess, 'run', return_value=response):
            with self.assertRaisesRegex(verifier.InputError, '^git:failed_rev-parse$'):
                reader.revision('missing-reference')

    def load_current(self, data):
        # Exercise the real loader and checks with in-memory filesystem/Git adapters.
        current = {verifier.REPORT: data.report,
                   'roadmap.html': '<script id="issue-data">'
                   + json.dumps(data.roadmap) + '</script>',
                   'docs/sprints/backlog.json': json.dumps(data.backlog),
                   'scripts/issues/publish.py': 'OWNERS = ' + repr(data.owners),
                   **data.resources}
        with patch.object(verifier, 'Reader') as factory:
            reader = factory.return_value
            reader.revision.return_value = 'a' * 40
            reader.file.side_effect = current.__getitem__
            reader.git.return_value = data.historical_report
            loaded = verifier.load_inputs(ROOT, 'historical')
        reader.revision.assert_called_once_with('historical')
        reader.git.assert_called_once_with('cat-file', 'blob', 'a' * 40 + ':' + verifier.REPORT)
        self.assertEqual(loaded.references, {'historical_ref': 'a' * 40})
        return loaded

    def test_loader_uses_working_tree_report(self):
        rows = self.log_rows()
        rows[3][4] = 'Updated synthetic follow-up.'
        data = replace(self.data, report=self.log_report(rows))
        loaded = self.load_current(data)
        self.assertEqual(loaded.report, data.report)
        self.assertNotEqual(loaded.report, loaded.historical_report)
        self.assert_all_pass(loaded)

    def test_shared_file_maintenance_without_historical_comparison(self):
        report = self.data.report + ('\n[build](../../Makefile) '
                                    '[validator](../../scripts/checks/validate.py) '
                                    '[architecture](../architecture/overview.md#current)\n')
        for revision in ('initial', 'maintained'):
            with self.subTest(revision=revision):
                resources = dict(self.data.resources)
                resources.update({'Makefile': '# Synthetic ' + revision + '\n',
                                  'scripts/checks/validate.py': '# Synthetic ' + revision + '\n',
                                  'docs/architecture/overview.md': '# Current\n' + revision})
                loaded = self.load_current(replace(self.data, report=report, resources=resources))
                self.assert_all_pass(loaded)
                for path, text in resources.items():
                    self.assertEqual(loaded.resources[path], text)

    def test_loader_requires_historical_reference(self):
        with patch.object(verifier, 'Reader') as factory:
            reader = factory.return_value
            reader.revision.side_effect = verifier.InputError('git:failed_rev-parse')
            with self.assertRaisesRegex(verifier.InputError, '^git:failed_rev-parse$'):
                verifier.load_inputs(ROOT, 'missing')
        reader.git.assert_not_called()

    def test_loader_requires_historical_report_blob(self):
        with patch.object(verifier, 'Reader') as factory:
            reader = factory.return_value
            reader.revision.return_value = 'a' * 40
            reader.git.side_effect = verifier.InputError('git:failed_cat-file')
            with self.assertRaisesRegex(verifier.InputError, '^git:failed_cat-file$'):
                verifier.load_inputs(ROOT, 'historical')


if __name__ == '__main__':
    unittest.main()
