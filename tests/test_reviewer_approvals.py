"""Requested-reviewer gate follows the PR head and cannot be bypassed by removal."""
import json
import os
import re
import shutil
import stat
import subprocess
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


def job_text(text, job):
    """Return the body of one job: from its key to the next two-space key."""
    match = re.search(rf"(?ms)^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text)
    if not match:
        raise AssertionError(f"job {job} not found")
    return match.group(1)


def step_texts(job):
    """Split a job body into its steps (each starts with '      - ')."""
    return re.split(r"(?m)^      - ", job)[1:]


def run_script(step):
    """Return the dedented body of a step's `run: |` block."""
    match = re.search(r"(?ms)^\s+run: \|\n(.*)", step)
    if not match:
        raise AssertionError("step has no run block")
    lines = []
    for line in match.group(1).splitlines():
        if line.strip() and not line.startswith("          "):
            break
        lines.append(line[10:])
    return "\n".join(lines).rstrip("\n") + "\n"


BASH = shutil.which("bash")


def run_with_failing_gh(script, shell_flags):
    """Run a step script with a `gh` that fails; return (exit code, GITHUB_OUTPUT text)."""
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = os.path.join(tmp, "bin")
        os.mkdir(bin_dir)
        stubs = {
            "gh": "#!/bin/sh\necho 'HTTP 502: Bad Gateway' >&2\nexit 1\n",
            # What `jq -cs .` prints for the empty input a failed API call leaves.
            "jq": "#!/bin/sh\ncat > /dev/null\necho '[]'\n",
        }
        for name, body in stubs.items():
            path = os.path.join(bin_dir, name)
            with open(path, "w", encoding="utf-8") as stub:
                stub.write(body)
            os.chmod(path, stat.S_IRWXU)
        output = os.path.join(tmp, "output")
        open(output, "w", encoding="utf-8").close()
        script_path = os.path.join(tmp, "step.sh")
        with open(script_path, "w", encoding="utf-8") as source:
            source.write(script)
        env = {"PATH": bin_dir + os.pathsep + "/usr/bin:/bin", "HEAD_SHA": HEAD,
               "GITHUB_REPOSITORY": "example/repo", "GITHUB_OUTPUT": output,
               "GH_TOKEN": "placeholder"}
        result = subprocess.run([BASH, *shell_flags, script_path], env=env,
                                capture_output=True, text=True, timeout=20, check=False)
        with open(output, encoding="utf-8") as source:
            return result.returncode, source.read()


class ReviewPublisherFailureTests(unittest.TestCase):
    """A failure in the review publisher must never leave an old success status."""

    def setUp(self):
        self.text = workflow("reviewer-approvals-review.yml")
        self.find_steps = step_texts(job_text(self.text, "find-reviewed-pull-requests"))
        self.report_steps = step_texts(job_text(self.text, "report-reviewer-approvals"))

    def test_every_run_block_uses_bash_with_pipefail(self):
        self.assertRegex(self.text, r"(?m)^defaults:\n  run:\n(?:    #.*\n)*    shell: bash$")
        scripts = [run_script(step) for step in self.find_steps + self.report_steps
                   if re.search(r"(?m)^\s+run: \|$", step)]
        self.assertEqual(len(scripts), 5)
        for script in scripts:
            self.assertTrue(script.startswith("set -euo pipefail\n"), script)

    def test_pending_is_published_before_anything_that_can_fail(self):
        steps = self.report_steps
        self.assertEqual(len(steps), 4)
        self.assertIn("-f state=pending -f context=requested-reviewer-approvals", steps[0])
        self.assertNotIn("if:", steps[0])
        self.assertIn("actions/checkout@", steps[1])
        self.assertIn('gh api "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER"', steps[2])
        self.assertIn("reviewer_approvals.py", steps[2])
        self.assertIn("if: failure()", steps[3])
        self.assertIn("-f state=error -f context=requested-reviewer-approvals", steps[3])

    def test_a_failed_lookup_publishes_an_error_on_the_reviewed_commit(self):
        self.assertEqual(len(self.find_steps), 2)
        self.assertIn("id: find", self.find_steps[0])
        self.assertIn("if: failure()", self.find_steps[1])
        self.assertIn('statuses/$HEAD_SHA"', self.find_steps[1])
        self.assertIn("-f state=error -f context=requested-reviewer-approvals", self.find_steps[1])

    def test_missing_script_on_the_base_fails_so_the_error_step_runs(self):
        self.assertRegex(self.report_steps[2], r'is missing on the PR base"\n\s+exit 1\n')

    @unittest.skipUnless(BASH, "bash is required")
    def test_failed_api_call_fails_the_lookup_instead_of_reporting_no_pulls(self):
        # `shell: bash` on GitHub runners is `bash --noprofile --norc -eo pipefail {0}`.
        code, outputs = run_with_failing_gh(run_script(self.find_steps[0]),
                                            ["--noprofile", "--norc", "-eo", "pipefail"])
        self.assertNotEqual(code, 0)
        self.assertNotIn("pulls=", outputs)

    @unittest.skipUnless(BASH, "bash is required")
    def test_failed_api_call_fails_even_under_the_old_default_shell(self):
        # The old implicit shell was `bash -e {0}`; the script's own pipefail still holds.
        code, outputs = run_with_failing_gh(run_script(self.find_steps[0]), ["-e"])
        self.assertNotEqual(code, 0)
        self.assertNotIn("pulls=", outputs)

    @unittest.skipUnless(BASH, "bash is required")
    def test_without_pipefail_the_failure_is_hidden_as_no_pulls(self):
        # Negative control for the bug guarded above: without pipefail the failed
        # call becomes `pulls=[]`, the publish job is skipped, an old status stays.
        script = run_script(self.find_steps[0]).replace("set -euo pipefail\n", "", 1)
        code, outputs = run_with_failing_gh(script, ["-e"])
        self.assertEqual(code, 0)
        self.assertIn("pulls=[]", outputs)


class TrustedPublisherFailureTests(unittest.TestCase):
    """The pull_request_target publisher also replaces old verdicts before it can fail."""

    def setUp(self):
        self.text = workflow("reviewer-approvals-trusted.yml")
        self.steps = step_texts(job_text(self.text, "report-reviewer-approvals"))

    def test_every_run_block_uses_bash_with_pipefail(self):
        self.assertRegex(self.text, r"(?m)^defaults:\n  run:\n(?:    #.*\n)*    shell: bash$")
        scripts = [run_script(step) for step in self.steps if re.search(r"(?m)^\s+run: \|$", step)]
        self.assertEqual(len(scripts), 3)
        for script in scripts:
            self.assertTrue(script.startswith("set -euo pipefail\n"), script)

    def test_pending_is_published_on_the_pr_head_before_anything_that_can_fail(self):
        self.assertEqual(len(self.steps), 4)
        self.assertIn("-f state=pending -f context=requested-reviewer-approvals", self.steps[0])
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", self.steps[0])
        self.assertNotIn("if:", self.steps[0])
        self.assertIn("actions/checkout@", self.steps[1])
        self.assertIn("python3 -B scripts/checks/reviewer_approvals.py", self.steps[2])
        self.assertIn("if: failure()", self.steps[3])
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", self.steps[3])
        self.assertIn("-f state=error -f context=requested-reviewer-approvals", self.steps[3])

    def test_missing_script_on_the_base_fails_so_the_error_step_runs(self):
        self.assertRegex(self.steps[2], r'is missing on \$BASE_REF; see CONTRIBUTING.md"\n\s+exit 1\n')

    @unittest.skipUnless(BASH, "bash is required")
    def test_missing_script_step_exits_nonzero_when_run(self):
        script = run_script(self.steps[2])
        with tempfile.TemporaryDirectory() as tmp:
            script_path = os.path.join(tmp, "step.sh")
            with open(script_path, "w", encoding="utf-8") as source:
                source.write(script)
            result = subprocess.run(
                [BASH, "--noprofile", "--norc", "-eo", "pipefail", script_path], cwd=tmp,
                env={"PATH": "/usr/bin:/bin", "BASE_REF": "dev"},
                capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("reviewer_approvals.py is missing on dev", result.stdout)

    @unittest.skipUnless(BASH, "bash is required")
    def test_status_steps_refuse_an_invalid_head_sha(self):
        for step in (self.steps[0], self.steps[3]):
            with self.subTest(step=step.splitlines()[0]), tempfile.TemporaryDirectory() as tmp:
                script_path = os.path.join(tmp, "step.sh")
                with open(script_path, "w", encoding="utf-8") as source:
                    source.write(run_script(step))
                # An empty PATH dir: reaching `gh` would fail with 127, not 1.
                result = subprocess.run(
                    [BASH, "--noprofile", "--norc", "-eo", "pipefail", script_path], cwd=tmp,
                    env={"PATH": tmp, "HEAD_SHA": "main; echo injected"},
                    capture_output=True, text=True, timeout=20, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid head SHA", result.stdout)
                self.assertNotIn("injected", result.stdout)


if __name__ == "__main__":
    unittest.main()
