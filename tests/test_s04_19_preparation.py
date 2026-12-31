"""Synthetic checks for the S04-19 evidence mapping and existing release gate."""
import json

import test_release_acceptance as release_tests

ROOT = release_tests.gate.ROOT
POLICY = json.loads(release_tests.gate.POLICY.read_bytes())
CHECKLIST = json.loads((ROOT / "tests/e2e/S04-19-evidence-map.json").read_bytes())


class RecordingRecoveryTests(release_tests.ReportTestCase):
    def test_cross_reference_covers_policy_and_uses_existing_evidence_fields(self):
        backlog = json.loads((ROOT / "docs/sprints/backlog.json").read_bytes())
        issue = next(item for item in backlog if item["id"] == "S04-19")
        for actual, expected in (
            (CHECKLIST["issue"], issue["id"]),
            (CHECKLIST["owner"], issue["owner"]),
            (CHECKLIST["dependencies"], issue["deps"]),
        ):
            self.assertEqual(actual, expected)
        self.assertEqual(CHECKLIST["release_policy"], "config/release-checklist.json")
        for criterion, policy in zip(CHECKLIST["criteria"], POLICY["dependencies"]["S04-19"], strict=True):
            self.assertEqual(criterion["criterion"], policy["criterion"])
            self.assertEqual(list(criterion["checks"]), policy["checks"])
            for check_id, row in criterion["checks"].items():
                self.assertIn(f"issues.S04-19.{check_id}", row["report_fields"])
                for field in row["report_fields"]:
                    value = self.report
                    for key in field.split("."):
                        value = value[key]
                for key in ("owner", "evidence", "verification"):
                    self.assertTrue(row[key].strip())

        brief = CHECKLIST["brief_requirements"]
        self.assertEqual({key: row["brief_lines"] for key, row in brief.items()}, POLICY["brief_requirements"])
        for key, row in brief.items():
            self.assertEqual(row["report_field"], f"deployments[].brief_observations.{key}")
            for name in ("owner", "evidence", "verification"):
                self.assertTrue(row[name].strip())

    def test_rehearsal_requires_portable_text_and_final_architecture_requires_review(self):
        runbook = (ROOT / "tests/e2e/S04-19-recording-recovery.md").read_text(encoding="utf-8")
        inputs = runbook.split("## Inputs and responsibilities", 1)[1].split("## Timed sequence", 1)[0]
        for text in ("tracked in PR #166", "528495ec67f38d4522e2150df037e9845d8ff848", "`docs/demo/ten-minute-script.md`", "`docs/guides/enseignant.md`",
                     "403c81c1404edc8188728caf77e478d13b99820b76e6886bcdfba9180d77bcc8",
                     "3dce33ff8798612bf89c14dca9d750bc869ddecb8b93e6b1ab6a9ff7c258084d",
                     "portability gate closes when PR #166 merges", "uses those exact revisions",
                     "8948b828f0cb44a2cc11a92f42bb23c8acfc3a99ff5e7f429f140f6eacdbeb03",
                     "synthetic rehearsal material only"):
            self.assertIn(text, inputs)
        for text in ("local-only, untracked", "portability gate remains open"):
            self.assertNotIn(text, inputs)
        self.assertIn("Final observed architecture remains blocked", inputs)
        self.assertIn("separately reviewed renderer or transformation", inputs)
        self.assertIn("R2 presents slide 4", inputs)
        for text in ("`apps/web/scripts/deployment-acceptance.mjs`", "It still requires real runtime provenance",
                     "This is not proven"):
            self.assertIn(text, inputs)
        self.assertNotIn("until an authorized live adapter", runbook)
        self.assertTrue((ROOT / "apps/web/scripts/deployment-acceptance.mjs").is_file())
        brief = CHECKLIST["brief_requirements"]
        self.assertEqual(brief["technical-documentation"]["owner"], "R3")
        self.assertEqual(brief["architecture-diagram"]["owner"], "R1")

    def test_fixture_passes_but_cannot_qualify_live(self):
        self.write_report()
        self.assert_verdict(self.run_cli(), 0, "CHECKLIST TEST PASS")
        self.assert_verdict(self.run_cli("live"), 1, "mode requires designated-host evidence")

    def test_missing_recording_or_restore_artifact_blocks_qualification(self):
        for field in ("recording_artifact", "restore_artifact"):
            with self.subTest(field=field):
                self.report = release_tests.fixture()
                ident = self.report["demo"][field]
                del self.report["artifacts"][ident]
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, f"missing artifact {ident}")

    def test_each_missing_s04_19_check_blocks_qualification(self):
        for criterion in CHECKLIST["criteria"]:
            for check_id in criterion["checks"]:
                with self.subTest(check_id=check_id):
                    self.report = release_tests.fixture()
                    del self.report["issues"]["S04-19"][check_id]
                    self.write_report()
                    self.assert_verdict(self.run_cli(), 1, f"| S04-19 / {check_id} | BLOCKED | missing mandatory check |")

    def test_wrong_restore_provenance_blocks_qualification(self):
        for key, value, reason in (
            ("commit", "a" * 40, "final evidence commit differs from the candidate"),
            ("host_id", "other-host", "artifact is bound to a different host"),
            ("scope", "other-run", "belongs to a different issue or run"),
            ("origin", "designated-host", "artifact origin conflicts with validation mode"),
        ):
            with self.subTest(key=key):
                self.report = release_tests.fixture()
                ident = self.report["demo"]["restore_artifact"]
                self.report["artifacts"][ident][key] = value
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, reason)

    def test_video_duration_boundaries(self):
        for duration in (0, -1, True, "600", 600.001):
            with self.subTest(duration=duration):
                self.report["demo"]["duration_seconds"] = duration
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, "video")
        self.report["demo"]["duration_seconds"] = 600
        self.write_report()
        self.assert_verdict(self.run_cli(), 0, "CHECKLIST TEST PASS")

    def test_unverified_or_failed_recovery_blocks_qualification(self):
        ident = "backup-snapshot-restored-working-demo"
        for status in ("unknown", "skip", "fail"):
            with self.subTest(status=status):
                self.report["issues"]["S04-19"][ident]["status"] = status
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, "check status must be pass")
