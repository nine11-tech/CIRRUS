"""Requested-reviewer gate follows the PR head and cannot be bypassed by removal."""
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

from scripts.checks import reviewer_approvals
from scripts.checks.reviewer_approvals import decision


HEAD = "a" * 40


def request(login, *, kind="User"):
    return {"event": "review_requested", "requested_reviewer": {"login": login, "type": kind}}


def review(login, state="APPROVED", commit=HEAD):
    return {"user": {"login": login}, "state": state, "commit_id": commit}


class ReviewerApprovalTests(unittest.TestCase):
    def test_one_requested_reviewer_is_enough_after_current_head_approval(self):
        self.assertTrue(decision(HEAD, "author", [request("peer")], [review("peer")])[0])

    def test_two_requested_reviewers_both_must_approve(self):
        timeline = [request("peer1"), request("peer2")]
        self.assertFalse(decision(HEAD, "author", timeline, [review("peer1")])[0])
        self.assertTrue(decision(HEAD, "author", timeline, [review("peer1"), review("peer2")])[0])

    def test_old_head_or_later_change_request_does_not_count(self):
        timeline = [request("peer")]
        self.assertFalse(decision(HEAD, "author", timeline, [review("peer", commit="b" * 40)])[0])
        self.assertFalse(decision(HEAD, "author", timeline,
                                  [review("peer"), review("peer", "CHANGES_REQUESTED")])[0])
        self.assertTrue(decision(HEAD, "author", timeline,
                                 [review("peer", "CHANGES_REQUESTED"), review("peer")])[0])

    def test_removed_request_still_requires_review_and_other_approval_cannot_substitute(self):
        timeline = [request("peer"), {"event": "review_request_removed",
                                      "requested_reviewer": {"login": "peer", "type": "User"}}]
        self.assertFalse(decision(HEAD, "author", timeline, [review("someone_else")])[0])

    def test_no_human_request_or_team_only_request_fails_closed(self):
        self.assertFalse(decision(HEAD, "author", [], [review("peer")])[0])
        self.assertFalse(decision(HEAD, "author", [request("bot", kind="Bot")], [review("bot")])[0])
        self.assertFalse(decision(HEAD, "author", [{"event": "review_requested",
                                                   "requested_team": {"slug": "backend"}}], [])[0])

    def test_team_request_blocks_even_with_an_approved_individual(self):
        timeline = [request("peer"), {"event": "review_requested", "requested_team": {"slug": "backend"}}]
        self.assertFalse(decision(HEAD, "author", timeline, [review("peer")])[0])

    def test_dismissed_review_does_not_restore_previous_approval(self):
        reviews = [review("peer"), review("peer", "DISMISSED")]
        self.assertFalse(decision(HEAD, "author", [request("peer")], reviews)[0])

    def test_pagination_includes_review_requests_after_first_page(self):
        first = "https://api.github.com/example?page=1"
        second = "https://api.github.com/example?page=2"
        with patch.object(reviewer_approvals, "api", side_effect=[
                ([request("first")], f'<{second}>; rel="next"'), ([request("second")], "")]) as fetch:
            timeline = reviewer_approvals.pages(first, "placeholder")
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(decision(HEAD, "author", timeline, [review("first")])[0])
        self.assertTrue(decision(HEAD, "author", timeline, [review("first"), review("second")])[0])

    def run_main(self, pages_results, *, draft=False, head=HEAD, argv=(), api_effect=None):
        event = {"pull_request": {"number": 42, "head": {"sha": head}, "draft": draft,
                                  "user": {"login": "author"}}}
        post = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as source:
                json.dump(event, source)
                source.flush()
                environment = {"GITHUB_EVENT_PATH": source.name, "GITHUB_REPOSITORY": "team/project",
                               "GH_TOKEN": "synthetic-token"}
                with patch.dict(os.environ, environment), patch.object(
                        reviewer_approvals, "pages", side_effect=pages_results) as fetch, patch.object(
                        reviewer_approvals, "api", side_effect=api_effect) as post:
                    result = reviewer_approvals.main(list(argv))
        finally:
            self.posted = [(call.args[0], call.args[2]) for call in post.call_args_list] if post else []
        return result, fetch, self.posted

    def states(self, statuses):
        return [payload["state"] for _, payload in statuses]

    def test_cli_publishes_pending_then_one_verdict_on_current_head(self):
        for reviews, expected_state in (([], "failure"), ([review("peer")], "success")):
            with self.subTest(expected_state=expected_state):
                result, fetch, statuses = self.run_main([[request("peer")], reviews] * 2)
                self.assertEqual(result, 0)
                self.assertIn("/issues/42/timeline", fetch.call_args_list[0].args[0])
                self.assertIn("/pulls/42/reviews", fetch.call_args_list[1].args[0])
                self.assertEqual(self.states(statuses), ["pending", expected_state])
                for url, payload in statuses:
                    self.assertTrue(url.endswith("/repos/team/project/statuses/" + HEAD))
                    self.assertEqual(payload["context"], "requested-reviewer-approvals")

    def test_later_approval_replaces_a_verdict_read_before_it(self):
        # First read misses the approval; the confirming re-read sees it.
        result, fetch, statuses = self.run_main(
            [[request("peer")], [], [request("peer")], [review("peer")], [request("peer")], [review("peer")]])
        self.assertEqual(result, 0)
        self.assertEqual(self.states(statuses), ["pending", "failure", "success"])
        self.assertEqual(fetch.call_count, 6)

    def test_reviews_that_never_settle_stop_after_bounded_rounds(self):
        flapping = []
        for index in range(reviewer_approvals.MAX_ROUNDS):
            flapping += [[request("peer")], [review("peer")] if index % 2 else []]
        result, _, statuses = self.run_main(flapping)
        self.assertEqual(result, 0)
        self.assertEqual(len(statuses), reviewer_approvals.MAX_ROUNDS + 1)

    def test_crash_after_pending_publishes_error_not_the_old_verdict(self):
        with self.assertRaises(OSError):
            self.run_main(OSError("API unavailable"))
        self.assertEqual(self.states(self.posted), ["pending", "error"])

    def test_check_only_reports_by_exit_code_and_publishes_nothing(self):
        for reviews, expected in (([], 1), ([review("peer")], 0)):
            with self.subTest(expected=expected):
                result, _, statuses = self.run_main([[request("peer")], reviews], argv=["--check-only"])
                self.assertEqual(result, expected)
                self.assertEqual(statuses, [])

    def test_draft_publishes_pending_without_reading_reviews(self):
        result, fetch, statuses = self.run_main([], draft=True)
        self.assertEqual(result, 0)
        self.assertEqual(fetch.call_count, 0)
        self.assertEqual(self.states(statuses), ["pending"])

    def test_invalid_head_sha_is_rejected_before_any_request(self):
        # pages has no results queued, so any request would raise StopIteration instead.
        with self.assertRaises(ValueError):
            self.run_main([], head="../x")
        self.assertEqual(self.posted, [])


class ReviewerApprovalPullFileTests(unittest.TestCase):
    def test_review_publisher_pull_file_is_used_instead_of_the_event(self):
        pull = {"number": 7, "head": {"sha": HEAD}, "draft": False, "user": {"login": "author"}}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as source:
            json.dump(pull, source)
            source.flush()
            with patch.dict(os.environ, {"REVIEWER_GATE_PULL_PATH": source.name}):
                self.assertEqual(reviewer_approvals.load_pull_request()["number"], 7)


def workflow(name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, ".github", "workflows", name), encoding="utf-8") as source:
        return source.read()


class ReviewerApprovalWorkflowTests(unittest.TestCase):
    """Only trusted base-context workflows may hold statuses: write."""

    def setUp(self):
        self.legacy = workflow("reviewer-approvals.yml")
        self.pr_events = workflow("reviewer-approvals-trusted.yml")
        self.relay = workflow("reviewer-review-relay.yml")
        self.review_events = workflow("reviewer-approvals-review.yml")

    def test_legacy_advisory_job_is_read_only_and_reports_by_exit_code(self):
        self.assertRegex(self.legacy, r"(?m)^  pull_request:")
        self.assertNotIn("statuses:", self.legacy)
        self.assertIn("reviewer_approvals.py --check-only", self.legacy)
        self.assertRegex(self.legacy, r"(?m)^  reviewer-approval-gate:")
        self.assertNotIn("head.ref", self.legacy)

    def test_pr_event_publisher_runs_from_the_default_branch_without_pr_code(self):
        self.assertRegex(self.pr_events, r"(?m)^  pull_request_target:")
        self.assertNotRegex(self.pr_events, r"(?m)^  pull_request:")
        self.assertIn("statuses: write", self.pr_events)
        self.assertEqual(re.findall(r"(?m)^\s+ref: (.*)$", self.pr_events),
                         ["${{ github.event.pull_request.base.sha }}"])
        self.assertNotIn("head.ref", self.pr_events)
        self.assertNotIn("--check-only", self.pr_events)

    def test_relay_triggered_by_pr_code_holds_no_permissions(self):
        self.assertIn("pull_request_review:", self.relay)
        self.assertRegex(self.relay, r"(?m)^permissions: \{\}$")
        self.assertNotIn("actions/checkout", self.relay)
        self.assertNotIn("secrets.", self.relay)

    def test_review_publisher_is_a_workflow_run_that_checks_out_the_pr_base(self):
        self.assertIn("workflow_run:", self.review_events)
        self.assertIn("workflows: [Reviewer approval review relay]", self.review_events)
        self.assertIn("statuses: write", self.review_events)
        self.assertIn("ref: ${{ matrix.pull.base_sha }}", self.review_events)
        self.assertIn('select(.head.sha == \\"$HEAD_SHA\\"', self.review_events)

    def test_status_context_differs_from_the_legacy_check_name(self):
        self.assertNotEqual(reviewer_approvals.CONTEXT, "reviewer-approval-gate")
        for text in (self.pr_events, self.review_events):
            self.assertNotRegex(text, r"(?m)^  reviewer-approval-gate:")
            self.assertIn("report-reviewer-approvals:", text)
        self.assertIn("-f state=error -f context=requested-reviewer-approvals", self.pr_events)
        self.assertIn("if [ ! -f scripts/checks/reviewer_approvals.py ]", self.pr_events)


if __name__ == "__main__":
    unittest.main()
