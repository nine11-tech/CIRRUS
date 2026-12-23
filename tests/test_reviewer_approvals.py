"""Requested-reviewer gate follows the PR head and cannot be bypassed by removal."""
import json
import os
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

    def run_main(self, pages_results, *, draft=False, head=HEAD):
        event = {"pull_request": {"number": 42, "head": {"sha": head}, "draft": draft,
                                  "user": {"login": "author"}}}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as source:
            json.dump(event, source)
            source.flush()
            environment = {"GITHUB_EVENT_PATH": source.name, "GITHUB_REPOSITORY": "team/project",
                           "GH_TOKEN": "synthetic-token"}
            with patch.dict(os.environ, environment), patch.object(
                    reviewer_approvals, "pages", side_effect=pages_results) as fetch, patch.object(
                    reviewer_approvals, "api") as post:
                result = reviewer_approvals.main()
        statuses = [(call.args[0], call.args[2]) for call in post.call_args_list]
        return result, fetch, statuses

    def test_cli_publishes_one_status_on_current_head_and_exits_zero(self):
        for reviews, expected_state in (([], "failure"), ([review("peer")], "success")):
            with self.subTest(expected_state=expected_state):
                result, fetch, statuses = self.run_main([[request("peer")], reviews] * 2)
                self.assertEqual(result, 0)
                self.assertIn("/issues/42/timeline", fetch.call_args_list[0].args[0])
                self.assertIn("/pulls/42/reviews", fetch.call_args_list[1].args[0])
                self.assertEqual(len(statuses), 1)
                url, payload = statuses[0]
                self.assertTrue(url.endswith("/repos/team/project/statuses/" + HEAD))
                self.assertEqual(payload["context"], "reviewer-approval-gate")
                self.assertEqual(payload["state"], expected_state)

    def test_later_approval_replaces_a_verdict_read_before_it(self):
        # First read misses the approval; the confirming re-read sees it.
        result, fetch, statuses = self.run_main(
            [[request("peer")], [], [request("peer")], [review("peer")], [request("peer")], [review("peer")]])
        self.assertEqual(result, 0)
        self.assertEqual([payload["state"] for _, payload in statuses], ["failure", "success"])
        self.assertEqual(fetch.call_count, 6)

    def test_reviews_that_never_settle_stop_after_bounded_rounds(self):
        flapping = []
        for index in range(reviewer_approvals.MAX_ROUNDS):
            flapping += [[request("peer")], [review("peer")] if index % 2 else []]
        result, _, statuses = self.run_main(flapping)
        self.assertEqual(result, 0)
        self.assertEqual(len(statuses), reviewer_approvals.MAX_ROUNDS)

    def test_draft_publishes_pending_without_reading_reviews(self):
        result, fetch, statuses = self.run_main([], draft=True)
        self.assertEqual(result, 0)
        self.assertEqual(fetch.call_count, 0)
        self.assertEqual([payload["state"] for _, payload in statuses], ["pending"])

    def test_invalid_head_sha_is_rejected_before_any_request(self):
        # pages has no results queued, so any request would raise StopIteration instead.
        with self.assertRaises(ValueError):
            self.run_main([], head="../x")


class ReviewerApprovalWorkflowTests(unittest.TestCase):
    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".github", "workflows", "reviewer-approvals.yml"), encoding="utf-8") as source:
            self.workflow = source.read()

    def test_workflow_can_publish_statuses_and_has_no_branch_name_exemption(self):
        self.assertIn("statuses: write", self.workflow)
        self.assertNotIn("promote/reviewer-gate-dev", self.workflow)
        self.assertNotIn("head.ref", self.workflow)

    def test_job_name_differs_from_the_status_context(self):
        self.assertNotRegex(self.workflow, r"(?m)^  reviewer-approval-gate:")
        self.assertIn("report-reviewer-approvals:", self.workflow)

    def test_missing_base_script_publishes_an_error_status(self):
        self.assertIn("if [ ! -f scripts/checks/reviewer_approvals.py ]", self.workflow)
        self.assertIn("-f state=error -f context=reviewer-approval-gate", self.workflow)


if __name__ == "__main__":
    unittest.main()
