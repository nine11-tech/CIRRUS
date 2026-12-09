"""Check the S04-18 evidence cross-reference against the existing release gate."""
import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from scripts.checks import release_acceptance as gate


ROOT = gate.ROOT
MAP_PATH = ROOT / "tests/e2e/S04-18-evidence-map.json"
RUNBOOK_PATH = ROOT / "tests/e2e/S04-18-acceptance-runbook.md"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def report_values(report, field):
    """Resolve a documentation path over every run for paths containing []."""
    values = [report]
    for part in field.split("."):
        if part.endswith("[]"):
            values = [item for value in values for item in value[part[:-2]]]
        else:
            values = [value[part] for value in values]
    return values


class RunbookTests(unittest.TestCase):
    def setUp(self):
        self.mapping = read_json(MAP_PATH)
        self.policy = gate.load_policy(gate.POLICY.read_bytes())
        self.report = read_json(ROOT / self.mapping["report_example"])

    def test_map_covers_canonical_issue_and_existing_report_fields(self):
        backlog = {issue["id"]: issue for issue in read_json(ROOT / "docs/sprints/backlog.json")}
        issue_id = self.mapping["issue"]
        issue = backlog[issue_id]
        self.assertEqual((issue_id, self.mapping["github_issue"]), ("S04-18", 79))
        self.assertEqual(ROOT / self.mapping["release_policy"], gate.POLICY)
        self.assertEqual(self.mapping["dependencies"], issue["deps"])
        criteria = self.mapping["criteria"]
        self.assertEqual(
            [{key: row[key] for key in ("criterion", "checks")} for row in criteria],
            self.policy["dependencies"][issue_id],
        )
        self.assertEqual(
            {key: row["brief_lines"] for key, row in self.mapping["brief_requirements"].items()},
            self.policy["brief_requirements"],
        )
        functional = self.mapping["mandatory_functional_tests"]
        self.assertEqual(list(functional), self.policy["mandatory_functional_tests"])
        for row in [*criteria, *self.mapping["brief_requirements"].values(), *functional.values()]:
            with self.subTest(row=row):
                self.assertIn(row["owner"], {"R1", "R2", "R3", "R4", "R5"})
                self.assertTrue(row["verification"].strip())
                self.assertTrue(row["blocking_dependencies"])
                self.assertLessEqual(set(row["blocking_dependencies"]), backlog.keys())
                self.assertTrue(row["report_fields"])
                for field in row["report_fields"]:
                    self.assertTrue(report_values(self.report, field))
        for key, row in self.mapping["brief_requirements"].items():
            self.assertIn(f"deployments[].brief_observations.{key}", row["report_fields"])
        for key, row in functional.items():
            self.assertIn(f"deployments[].functional_tests.{key}", row["report_fields"])

    def test_runbook_local_links_and_two_run_checklist(self):
        text = RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn(MAP_PATH.name, text)
        self.assertIn("| Owner and gate | A | B |", text)
        self.assertEqual(text.count("| ☐ | ☐ |"), 10)
        for target in re.findall(r"\]\(([^()]+)\)", text):
            path = target.split("#", 1)[0]
            if path and not path.startswith("https://"):
                with self.subTest(link=target):
                    self.assertTrue((RUNBOOK_PATH.parent / path).is_file())
        self.assertTrue((ROOT / self.mapping["brief_source"]).is_file())

    def test_observability_ownership_matches_backlog(self):
        canonical = read_json(ROOT / "docs/sprints/backlog.json")
        issue = next(row for row in canonical if row["id"] == "S03-14")
        observation = self.mapping["brief_requirements"]["observability"]
        self.assertEqual(observation["owner"], issue["owner"])
        self.assertEqual(observation["support"], issue["support"])
        self.assertIn(issue["id"], observation["blocking_dependencies"])
        owners = f'{issue["owner"]} with {"/".join(issue["support"])}'
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn(f'| {issue["id"]} | {owners} |', runbook)
        self.assertIn(f"{owners} records the S03-14", runbook)

    def test_capture_restore_and_qualification_follow_clean_run_order(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        deployment, later = runbook.split("## Post-run completion", 1)
        post_run, qualification = later.split("## Final combined release qualification", 1)
        self.assertLess(deployment.index("| 9. Per-run capture |"), deployment.index("| 10. Teardown |"))
        self.assertIn("Before B, verify A's cleanup", deployment)
        self.assertIn("before removing workloads or data", deployment.lower())
        self.assertIn("separate disposable restore context after both clean deployments", post_run)
        self.assertIn("Never use the backup or restored state to seed B", post_run)
        self.assertIn("Any missing required evidence", qualification)

        brief = self.mapping["brief_requirements"]
        post_run_issues = {
            key: row["post_run_dependencies"] for key, row in brief.items()
            if "post_run_dependencies" in row
        }
        self.assertEqual(post_run_issues, {
            "architecture-diagram": ["S04-17"],
            "team-and-defense-deliverables": ["S04-12", "S04-19"],
        })
        for key, dependencies in post_run_issues.items():
            self.assertLessEqual(set(dependencies), set(brief[key]["blocking_dependencies"]))
            self.assertTrue(set(dependencies).isdisjoint(self.mapping["dependencies"]))
        self.assertLessEqual(
            {"demo.recording_artifact", "demo.restore_artifact"},
            set(brief["team-and-defense-deliverables"]["report_fields"]),
        )

    def test_preliminary_fixture_rejects_each_blocking_condition(self):
        cases = (
            ("mandatory evidence", ("deployments", 0, "collector_artifact"),
             "missing-artifact", "missing artifact missing-artifact"),
            ("duplicate installation", ("deployments", 1, "installation_id"),
             self.report["deployments"][0]["installation_id"], "installation ID was reused"),
            ("runtime provenance", ("deployments", 1, "runtime", "commit"),
             "d" * 40, "observed commit, host, CPU, model or image digests differ"),
            ("CSV mismatch", ("deployments", 1, "export_sha256"),
             "0" * 64, "deployment P/A export differs from the golden CSV"),
            ("unavailable performance", ("deployments", 1, "performance"),
             None, "performance observations must be an object"),
            ("pending architecture diagram",
             ("deployments", 0, "brief_observations", "architecture-diagram", "status"),
             "pending", "brief requirement architecture-diagram has no accepted observation"),
            ("pending defense deliverables",
             ("deployments", 1, "brief_observations", "team-and-defense-deliverables", "status"),
             "pending", "brief requirement team-and-defense-deliverables has no accepted observation"),
            ("missing demo recording", ("demo", "recording_artifact"),
             "missing-recording", "missing artifact missing-recording"),
            ("missing snapshot restore", ("demo", "restore_artifact"),
             "missing-restore", "missing artifact missing-restore"),
        )
        with tempfile.TemporaryDirectory() as folder:
            report_path = Path(folder) / "report.json"
            command = [sys.executable, str(ROOT / "scripts/checks/release_acceptance.py"),
                       "--mode", "fixture", "--report", str(report_path)]
            for label, path, value, expected in cases:
                with self.subTest(case=label):
                    report = copy.deepcopy(self.report)
                    parent = report
                    for part in path[:-1]:
                        parent = parent[part]
                    parent[path[-1]] = value
                    report_path.write_text(json.dumps(report), encoding="utf-8")
                    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(expected, result.stdout)
                    self.assertNotIn("CHECKLIST TEST PASS", result.stdout)
