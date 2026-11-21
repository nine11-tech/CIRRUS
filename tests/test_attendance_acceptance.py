"""Executable S01-02 examples; see tests/acceptance/S01-02-attendance.feature."""
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import unittest

from attendance_adapter import AcceptanceError, AttendanceAdapter, assert_expected_csv


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attendance"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class AttendanceAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.roster = fixture("official-roster.json")
        self.cases = fixture("recognition-cases.json")
        self.review = fixture("review-decisions.json")
        self.adapter = AttendanceAdapter(self.roster)
        self.adapter.receive(self.cases["reviewed-example"])

    def assert_rejected(self, review, message, *, authorized=True, adapter=None):
        adapter = adapter or self.adapter
        with self.assertRaisesRegex(AcceptanceError, message):
            adapter.finalize(review, authorized=authorized)
        self.assertEqual(adapter.audit, [])
        self.assertIsNone(adapter.final_rows)
        with self.assertRaisesRegex(AcceptanceError, "Cannot export"):
            adapter.export_csv()

    def test_known_face_proposes_p_but_missing_students_have_no_a(self):
        draft = self.adapter.draft()
        statuses = {r["student_id"]: r["status"] for r in draft["rows"]}
        self.assertEqual(statuses["SYN-001"], "P")
        self.assertIsNone(statuses["SYN-003"])
        self.assertIsNone(statuses["SYN-006"])
        self.assertNotIn("A", statuses.values())
        self.assertTrue(draft["review_required"])

    def test_unknown_ambiguous_and_both_duplicate_detections_are_flagged(self):
        flags = self.adapter.draft()["flags"]
        self.assertIn("uncertain_identity", flags["face-unknown"])
        self.assertIn("uncertain_identity", flags["face-ambiguous"])
        for face in ("face-known", "face-duplicate"):
            self.assertIn("duplicate_identity", flags[face])
        self.assertEqual(len(self.adapter.draft()["rows"]), 6)

    def test_unreviewed_finalization_and_export_are_rejected(self):
        self.assert_rejected(None, "Human review required")

    def test_reviewed_export_matches_golden_csv_in_roster_order(self):
        # Review input order must not replace the official snapshot order.
        self.review["decisions"].reverse()
        self.adapter.finalize(self.review, authorized=True)
        actual = self.adapter.export_csv()
        expected = (FIXTURES / "expected-reviewed.csv").read_text(encoding="utf-8")
        assert_expected_csv(actual, expected)
        rows = list(csv.DictReader(io.StringIO(actual)))
        self.assertEqual([r["student_id"] for r in rows], self.adapter.ids)
        self.assertEqual(len({r["student_id"] for r in rows}), 6)
        self.assertEqual({r["status"] for r in rows}, {"P", "A"})

    def test_csv_comparison_rejects_wrong_status_order_missing_and_duplicate_rows(self):
        self.adapter.finalize(self.review, authorized=True)
        actual = self.adapter.export_csv()
        lines = actual.splitlines(keepends=True)
        variants = [actual.replace(",A\n", ",P\n", 1), "".join(lines[:-1]),
                    "".join(lines + [lines[1]]),
                    "".join([lines[0], lines[2], lines[1]] + lines[3:])]
        for invalid in variants:
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(AcceptanceError, "differs"):
                    assert_expected_csv(actual, invalid)

    def test_each_absence_requires_its_own_explicit_decision(self):
        for student_id in ("SYN-004", "SYN-006"):
            review = deepcopy(self.review)
            review["decisions"] = [d for d in review["decisions"] if d["student_id"] != student_id]
            with self.subTest(student_id=student_id):
                self.assert_rejected(review, "Explicit decision required")

    def test_duplicate_extra_and_invalid_attendance_decisions_are_rejected(self):
        for field, value in (("student_id", "SYN-001"), ("student_id", "SYN-999"),
                             ("status", "UNKNOWN"), ("reason", " ")):
            review = deepcopy(self.review)
            review["decisions"][0][field] = value
            with self.subTest(field=field, value=value):
                self.assert_rejected(review, "Explicit decision|Each P/A")

    def test_unresolved_flags_block_finalization(self):
        for resolution in self.review["resolutions"]:
            review = deepcopy(self.review)
            review["resolutions"] = [r for r in review["resolutions"]
                                     if r["detection_id"] != resolution["detection_id"]]
            with self.subTest(face=resolution["detection_id"]):
                self.assert_rejected(review, "Unresolved recognition flags")

    def test_invalid_identity_resolutions_are_rejected(self):
        for field, value in (("student_id", "SYN-999"), ("reason", " "),
                             ("detection_id", "nonexistent-face")):
            review = deepcopy(self.review)
            review["resolutions"][0][field] = value
            with self.subTest(field=field):
                self.assert_rejected(review, "Resolution")
        review = deepcopy(self.review)
        review["resolutions"].append(deepcopy(review["resolutions"][0]))
        self.assert_rejected(review, "Duplicate resolutions")

    def test_failed_incomplete_and_absent_results_cannot_finalize(self):
        for name in ("failed", "incomplete", None):
            adapter = AttendanceAdapter(self.roster)
            if name:
                adapter.receive(self.cases[name])
            with self.subTest(case=name):
                self.assert_rejected(self.review, "Recognition must be complete", adapter=adapter)

    def test_no_face_result_needs_explicit_manual_verification(self):
        adapter = AttendanceAdapter(self.roster)
        adapter.receive(self.cases["no-faces"])
        self.assert_rejected(None, "Human review required", adapter=adapter)
        review = deepcopy(self.review)
        review["recognition_event_id"] = self.cases["no-faces"]["event_id"]
        review["resolutions"] = []
        self.assert_rejected(review, "No-face result requires", adapter=adapter)
        review["no_faces_reason"] = "Every student's attendance verified by synthetic manual roll call"
        adapter.finalize(review, authorized=True)
        self.assertIn(",A\n", adapter.export_csv())
        verification = next(row for row in adapter.audit if row["what"] == "no_faces_manual_verification")
        self.assertEqual(verification["why"], review["no_faces_reason"])

    def test_low_confidence_and_outside_roster_need_resolution(self):
        for name in ("low-confidence", "outside-roster"):
            adapter = AttendanceAdapter(self.roster)
            result = self.cases[name]
            adapter.receive(result)
            self.assertEqual(set(adapter.draft()["flags"]), {result["detections"][0]["detection_id"]})
            self.assertTrue(all(row["status"] is None for row in adapter.draft()["rows"]))
            review = deepcopy(self.review)
            review["recognition_event_id"] = result["event_id"]
            review["resolutions"] = []
            with self.subTest(case=name):
                self.assert_rejected(review, "Unresolved recognition flags", adapter=adapter)
                review["resolutions"] = [{"detection_id": result["detections"][0]["detection_id"],
                                          "student_id": None, "reason": "Explicitly excluded after review"}]
                adapter.finalize(review, authorized=True)
                self.assertNotIn("SYN-999", adapter.export_csv())

    def test_unauthorized_review_cannot_change_attendance(self):
        self.assert_rejected(self.review, "Unauthorized reviewer", authorized=False)

    def test_review_requires_who_when_what_and_why(self):
        for field in ("reviewer_id", "reviewed_at", "reason"):
            for value in (" ", None):
                review = deepcopy(self.review)
                review[field] = value
                with self.subTest(field=field, value=value):
                    self.assert_rejected(review, "who, when and why")

    def test_human_can_override_proposed_presence_with_audited_absence(self):
        decision = next(d for d in self.review["decisions"] if d["student_id"] == "SYN-001")
        decision.update(status="A", reason="Synthetic false match verified; absence explicitly confirmed")
        self.adapter.finalize(self.review, authorized=True)
        correction = next(r for r in self.adapter.audit if r["subject"] == "SYN-001")
        self.assertEqual((correction["before"], correction["after"]), ("P", "A"))
        self.assertEqual(correction["why"], decision["reason"])

    def test_corrections_and_absences_have_audit_before_after_and_reason(self):
        self.adapter.finalize(self.review, authorized=True)
        audit = self.adapter.audit
        self.assertEqual(len(audit), len(self.review["resolutions"]) + 6 + 1)
        for row in audit:
            self.assertEqual(set(row), {"who", "when", "what", "subject", "before", "after", "why"})
            self.assertEqual(row["who"], self.review["reviewer_id"])
            self.assertEqual(row["when"], self.review["reviewed_at"])
            self.assertTrue(row["why"].strip())
        correction = next(r for r in audit if r["subject"] == "SYN-003")
        self.assertIsNone(correction["before"])
        self.assertEqual(correction["after"], "P")
        self.assertEqual(sum(r["what"] == "attendance_decision" and r["after"] == "A" for r in audit), 2)

    def test_replayed_event_has_no_duplicate_business_effect(self):
        before = deepcopy(self.adapter.draft())
        self.adapter.receive(self.cases["reviewed-example"])
        self.assertEqual(self.adapter.draft(), before)
        self.assertEqual(len(self.adapter.events), 1)
        self.adapter.finalize(self.review, authorized=True)
        before = (self.adapter.export_csv(), deepcopy(self.adapter.audit))
        self.adapter.receive(self.cases["reviewed-example"])
        self.assertEqual((self.adapter.export_csv(), self.adapter.audit), before)

    def test_conflicting_event_id_is_rejected_without_change(self):
        changed = deepcopy(self.cases["reviewed-example"])
        changed["detections"] = []
        with self.assertRaisesRegex(AcceptanceError, "Event ID reused"):
            self.adapter.receive(changed)
        self.assertEqual(self.adapter.result, self.cases["reviewed-example"])

    def test_session_snapshot_and_result_must_match_review(self):
        for field, value in (("session_id", "other-session"), ("snapshot_id", "other-roster"),
                             ("roster_version", 2), ("recognition_event_id", "stale-result")):
            review = deepcopy(self.review)
            review[field] = value
            with self.subTest(field=field):
                self.assert_rejected(review, "mismatch|different recognition result")

    def test_wrong_session_or_roster_result_is_rejected(self):
        for field, value in (("session_id", "other-session"), ("snapshot_id", "other-roster"),
                             ("roster_version", 2)):
            changed = deepcopy(self.cases["reviewed-example"])
            changed[field] = value
            with self.subTest(field=field):
                with self.assertRaisesRegex(AcceptanceError, "mismatch"):
                    self.adapter.receive(changed)
                self.assertEqual(len(self.adapter.events), 1)

    def test_snapshot_is_copied_and_roster_duplicates_rejected(self):
        self.roster["students"].reverse()
        self.roster["version"] = 2
        self.adapter.finalize(self.review, authorized=True)
        self.assertEqual(self.adapter.final_rows[0]["student_id"], "SYN-003")
        self.roster["students"].append(self.roster["students"][0])
        with self.assertRaisesRegex(AcceptanceError, "unique students"):
            AttendanceAdapter(self.roster)

    def test_new_result_invalidates_old_review(self):
        changed = deepcopy(self.cases["reviewed-example"])
        changed["event_id"] = "synthetic-new-result"
        self.adapter.receive(changed)
        self.assert_rejected(self.review, "different recognition result")

    def test_finalized_session_rejects_review_changes_and_late_results(self):
        self.adapter.finalize(self.review, authorized=True)
        before = (self.adapter.export_csv(), deepcopy(self.adapter.audit))
        review = deepcopy(self.review)
        review["decisions"][0]["status"] = "A"
        with self.assertRaisesRegex(AcceptanceError, "separate correction workflow"):
            self.adapter.finalize(review, authorized=True)
        changed = deepcopy(self.cases["reviewed-example"])
        changed["event_id"] = "synthetic-late-result"
        with self.assertRaisesRegex(AcceptanceError, "separate correction workflow"):
            self.adapter.receive(changed)
        self.assertEqual((self.adapter.export_csv(), self.adapter.audit), before)
