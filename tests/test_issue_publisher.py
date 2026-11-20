"""Synthetic GitHub responses; these tests never publish real issues."""
import contextlib
import copy
import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('publisher', ROOT / 'scripts/issues/publish.py')
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)
ISSUES = json.loads((ROOT / 'docs/sprints/backlog.json').read_text())


def existing(issue, number):
    return {
        'number': number,
        'title': f"[{issue['id']}] {issue['title']}",
        'html_url': f'https://example.invalid/issues/{number}',
        'assignees': [{'login': publisher.OWNERS[issue['owner']][1].upper()}],
    }


class PublisherTests(unittest.TestCase):
    def setUp(self):
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        assignees = patch.object(publisher, 'check_assignees')
        self.assignees = assignees.start()
        self.addCleanup(assignees.stop)

    def test_preview_is_offline_and_lists_all_assignments(self):
        with patch.object(publisher, 'gh') as gh, contextlib.redirect_stdout(io.StringIO()) as output:
            publisher.main([])
        gh.assert_not_called()
        for issue in ISSUES:
            self.assertIn(f"[{issue['id']}] {issue['title']} -> @{publisher.OWNERS[issue['owner']][1]}",
                          output.getvalue())

    def test_body_preserves_canonical_fields(self):
        for issue in ISSUES:
            with self.subTest(issue=issue['id']):
                rendered = publisher.body(issue)
                for value in [issue['desc'], issue['id'], issue['owner'],
                              *issue['accept'], *issue['deps'], *issue['tags']]:
                    self.assertIn(value, rendered)
                self.assertIn(f"Support roles: {', '.join(issue['support']) or 'None'}", rendered)
                self.assertIn(f"Priority: {issue['priority']}", rendered)
                self.assertIn(f"Estimated points: {issue['points']}", rendered)

    def test_existing_paginated_issues_are_not_created_again(self):
        records = [existing(issue, n) for n, issue in enumerate(ISSUES, 1)]
        pull_request = dict(records[0], pull_request={})
        with patch.object(publisher, 'gh', return_value=json.dumps(
                [[pull_request, *records[:40]], records[40:]])) as gh:
            publisher.main(['--publish'])
        gh.assert_called_once()
        self.assertIn('--paginate', gh.call_args.args)
        self.assertIn('state=all', gh.call_args.args[-1])

    def test_duplicate_ids_abort_before_any_mutation(self):
        records = [existing(ISSUES[0], 1), existing(ISSUES[0], 2)]
        with patch.object(publisher, 'gh', return_value=json.dumps([records])) as gh:
            with self.assertRaisesRegex(ValueError, 'Duplicate GitHub roadmap ID'):
                publisher.main(['--publish'])
        gh.assert_called_once()

    def test_create_missing_issue_with_exact_body_and_add_all_to_project(self):
        records = [existing(issue, n) for n, issue in enumerate(ISSUES[1:], 2)]
        created_bodies = []

        def fake_gh(*args):
            if args[0] == 'api':
                return json.dumps([records])
            if args[:2] == ('issue', 'create'):
                created_bodies.append(Path(args[args.index('--body-file') + 1]).read_text())
                self.assertEqual(args[args.index('--assignee') + 1],
                                 publisher.OWNERS[ISSUES[0]['owner']][1])
                return 'https://example.invalid/issues/1'
            self.assertEqual(args[:3], ('project', 'item-add', '7'))
            return ''

        with patch.object(publisher, 'gh', side_effect=fake_gh) as gh:
            publisher.main(['--publish', '--project-number', '7'])
        self.assertEqual(created_bodies, [publisher.body(ISSUES[0])])
        self.assertEqual(sum(call.args[:2] == ('project', 'item-add') for call in gh.call_args_list), 81)

    def test_existing_issue_gets_missing_assignee_without_body_rewrite(self):
        records = [existing(issue, n) for n, issue in enumerate(ISSUES, 1)]
        records[0]['assignees'] = []
        with patch.object(publisher, 'gh', side_effect=[json.dumps([records]), '']) as gh:
            publisher.main(['--publish'])
        self.assertEqual(gh.call_args.args, (
            'issue', 'edit', '1', '--repo', publisher.REPOSITORY,
            '--add-assignee', publisher.OWNERS[ISSUES[0]['owner']][1]))

    def test_github_failure_stops_publication(self):
        with patch.object(publisher, 'gh', side_effect=RuntimeError('not authenticated')) as gh:
            with self.assertRaisesRegex(RuntimeError, 'not authenticated'):
                publisher.main(['--publish'])
        gh.assert_called_once()

    def test_unavailable_assignee_aborts_before_any_mutation(self):
        with patch.object(publisher, 'gh', return_value='[[]]') as gh:
            self.assignees.side_effect = ValueError('Unavailable GitHub assignees')
            with self.assertRaisesRegex(ValueError, 'Unavailable GitHub assignees'):
                publisher.main(['--publish'])
        gh.assert_called_once()

    def test_canonical_mismatch_aborts_without_github(self):
        modified = copy.deepcopy(ISSUES)
        modified[0]['title'] = 'Unexpected scope change'
        original_read = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == ROOT / 'docs/sprints/backlog.json':
                return json.dumps(modified)
            return original_read(path, *args, **kwargs)

        with patch.object(Path, 'read_text', read_text), patch.object(publisher, 'gh') as gh:
            with self.assertRaisesRegex(ValueError, 'Backlog differs'):
                publisher.main(['--publish'])
        gh.assert_not_called()


class AssigneeTests(unittest.TestCase):
    def test_all_roles_assignable_across_pages(self):
        people = [{'login': person[1].upper()} for person in publisher.OWNERS.values()]
        with patch.object(publisher, 'gh', return_value=json.dumps([people[:2], people[2:]])) as gh:
            publisher.check_assignees(ISSUES)
        self.assertIn('--paginate', gh.call_args.args)

    def test_missing_role_reports_account_without_mutating_github(self):
        people = [{'login': person[1]} for role, person in publisher.OWNERS.items() if role != 'R1']
        with patch.object(publisher, 'gh', return_value=json.dumps([people])) as gh:
            with self.assertRaisesRegex(ValueError, 'ChAoUiv04sh'):
                publisher.check_assignees(ISSUES)
        gh.assert_called_once()


if __name__ == '__main__':
    unittest.main()
