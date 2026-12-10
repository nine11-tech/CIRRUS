"""S03-02: synthetic identity review from recognition evidence to audited P/A export."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from attendance_adapter import AcceptanceError, AttendanceAdapter, SyntheticExportAuthorizer


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attendance"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class ManualReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.authority = SyntheticExportAuthorizer()
        self.credential = self.authority.issue(
            "synthetic-reviewer", {"synthetic-module": {"attendance.export"}})
        self.session = AttendanceAdapter(fixture("official-roster.json"),
                                         export_authorizer=self.authority)
        self.result = fixture("recognition-cases.json")["reviewed-example"]
        self.review = fixture("review-decisions.json")
        self.session.receive(self.result)

    def assert_no_final_absence(self):
        self.assertIsNone(self.session.final_rows)
        self.assertEqual(self.session.audit, [])
        self.assertNotIn("A", [row["status"] for row in self.session.draft()["rows"]])
        with self.assertRaisesRegex(AcceptanceError, "unreviewed or unfinalized"):
            self.session.export_csv(credential=self.credential)

    def test_unknown_and_duplicate_faces_require_resolution_before_absence(self):
        flags = self.session.draft()["flags"]
        self.assertIn("uncertain_identity", flags["face-unknown"])
        self.assertIn("duplicate_identity", flags["face-known"])
        self.assertIn("duplicate_identity", flags["face-duplicate"])
        self.assert_no_final_absence()

        review = deepcopy(self.review)
        review["resolutions"] = [r for r in review["resolutions"]
                                 if r["detection_id"] != "face-unknown"]
        with self.assertRaisesRegex(AcceptanceError, "Unresolved recognition flags"):
            self.session.finalize(review, authorized=True)
        self.assert_no_final_absence()

    def test_verified_overrides_are_audited_and_export_has_one_row_per_student(self):
        self.session.finalize(self.review, authorized=True)
        resolutions = [r for r in self.session.audit if r["what"] == "identity_resolution"]
        by_face = {r["subject"]: r for r in resolutions}
        self.assertEqual(by_face["face-unknown"]["after"], "SYN-002")
        self.assertEqual(by_face["face-duplicate"]["after"], "SYN-001")
        self.assertEqual(by_face["face-ambiguous"]["after"], "SYN-005")
        for resolution in resolutions:
            self.assertEqual((resolution["who"], resolution["when"]),
                             (self.review["reviewer_id"], self.review["reviewed_at"]))
            self.assertTrue(resolution["why"].strip())
        decisions = [r for r in self.session.audit if r["what"] == "attendance_decision"]
        self.assertEqual(len(decisions), 6)
        self.assertEqual({r["subject"] for r in decisions if r["after"] == "A"},
                         {"SYN-004", "SYN-006"})
        self.assertTrue(all(r["who"] == self.review["reviewer_id"] and r["why"].strip()
                            for r in decisions))
        expected = (FIXTURES / "expected-reviewed.csv").read_text(encoding="utf-8")
        self.assertEqual(self.session.export_csv(credential=self.credential), expected)
        self.assertEqual(len(self.session.final_rows), len(self.session.ids))

    def test_absence_cannot_be_inferred_from_missing_or_uncertain_face(self):
        for case in ("incomplete", "failed"):
            with self.subTest(case=case):
                session = AttendanceAdapter(fixture("official-roster.json"),
                                            export_authorizer=self.authority)
                session.receive(fixture("recognition-cases.json")[case])
                with self.assertRaisesRegex(AcceptanceError, "Recognition must be complete"):
                    session.finalize(self.review, authorized=True)
                self.assertIsNone(session.final_rows)
                self.assertEqual(session.audit, [])

        review = deepcopy(self.review)
        review["decisions"] = [d for d in review["decisions"]
                               if d["student_id"] != "SYN-006"]
        with self.assertRaisesRegex(AcceptanceError, "Explicit decision required"):
            self.session.finalize(review, authorized=True)
        self.assert_no_final_absence()

    def test_unauthorized_override_cannot_write_audit_or_finalize(self):
        with self.assertRaisesRegex(AcceptanceError, "Unauthorized reviewer"):
            self.session.finalize(self.review, authorized=False)
        self.assert_no_final_absence()


if __name__ == "__main__":
    unittest.main()
