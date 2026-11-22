"""Executable S01-02 examples; see tests/acceptance/S01-02-attendance.feature."""
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import unittest

from attendance_adapter import (AcceptanceError, AttendanceAdapter,
                                SyntheticExportAuthorizer, assert_expected_csv)


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attendance"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class AttendanceAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.roster = fixture("official-roster.json")
        self.cases = fixture("recognition-cases.json")
        self.review = fixture("review-decisions.json")
        self.authorizer = SyntheticExportAuthorizer()
        self.exporter = self.authorizer.issue(
            "synthetic-reviewer", {"synthetic-module": {"attendance.export"}})
        self.adapter = AttendanceAdapter(self.roster, export_authorizer=self.authorizer)
        self.adapter.receive(self.cases["reviewed-example"])

    def assert_rejected(self, review, message, *, authorized=True, adapter=None):
        adapter = adapter or self.adapter
        with self.assertRaisesRegex(AcceptanceError, message):
            adapter.finalize(review, authorized=authorized)
        self.assertEqual(adapter.audit, [])
        self.assertIsNone(adapter.final_rows)
        with self.assertRaisesRegex(AcceptanceError, "Cannot export an unreviewed or unfinalized"):
            adapter.export_csv(credential=self.exporter)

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
        actual = self.adapter.export_csv(credential=self.exporter)
        expected = (FIXTURES / "expected-reviewed.csv").read_text(encoding="utf-8")
        assert_expected_csv(actual, expected)
        rows = list(csv.DictReader(io.StringIO(actual)))
        self.assertEqual([r["student_id"] for r in rows], self.adapter.ids)
        self.assertEqual(len({r["student_id"] for r in rows}), 6)
        self.assertEqual({r["status"] for r in rows}, {"P", "A"})

    def test_csv_comparison_rejects_wrong_status_order_missing_and_duplicate_rows(self):
        self.adapter.finalize(self.review, authorized=True)
        actual = self.adapter.export_csv(credential=self.exporter)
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
            adapter = AttendanceAdapter(self.roster, export_authorizer=self.authorizer)
            if name:
                adapter.receive(self.cases[name])
            with self.subTest(case=name):
                self.assert_rejected(self.review, "Recognition must be complete", adapter=adapter)

    def test_no_face_result_needs_explicit_manual_verification(self):
        adapter = AttendanceAdapter(self.roster, export_authorizer=self.authorizer)
        adapter.receive(self.cases["no-faces"])
        self.assert_rejected(None, "Human review required", adapter=adapter)
        review = deepcopy(self.review)
        review["recognition_event_id"] = self.cases["no-faces"]["event_id"]
        review["resolutions"] = []
        self.assert_rejected(review, "No-face result requires", adapter=adapter)
        review["no_faces_reason"] = "Every student's attendance verified by synthetic manual roll call"
        adapter.finalize(review, authorized=True)
        self.assertIn(",A\n", adapter.export_csv(credential=self.exporter))
        verification = next(row for row in adapter.audit if row["what"] == "no_faces_manual_verification")
        self.assertEqual(verification["why"], review["no_faces_reason"])

    def test_low_confidence_and_outside_roster_need_resolution(self):
        for name in ("low-confidence", "outside-roster"):
            adapter = AttendanceAdapter(self.roster, export_authorizer=self.authorizer)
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
                self.assertNotIn("SYN-999", adapter.export_csv(credential=self.exporter))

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
        before = (self.adapter.export_csv(credential=self.exporter), deepcopy(self.adapter.audit))
        self.adapter.receive(self.cases["reviewed-example"])
        self.assertEqual((self.adapter.export_csv(credential=self.exporter), self.adapter.audit), before)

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
        before = (self.adapter.export_csv(credential=self.exporter), deepcopy(self.adapter.audit))
        review = deepcopy(self.review)
        review["decisions"][0]["status"] = "A"
        with self.assertRaisesRegex(AcceptanceError, "separate correction workflow"):
            self.adapter.finalize(review, authorized=True)
        changed = deepcopy(self.cases["reviewed-example"])
        changed["event_id"] = "synthetic-late-result"
        with self.assertRaisesRegex(AcceptanceError, "separate correction workflow"):
            self.adapter.receive(changed)
        self.assertEqual((self.adapter.export_csv(credential=self.exporter), self.adapter.audit), before)

    def assert_export_denied(self, adapter, credential, message):
        before = deepcopy((adapter.result, adapter.events, adapter.audit, adapter.final_rows))
        with self.assertRaisesRegex(AcceptanceError, message):
            adapter.export_csv(credential=credential)
        self.assertEqual((adapter.result, adapter.events, adapter.audit, adapter.final_rows), before)

    def assert_result_rejected(self, result, message):
        adapter = AttendanceAdapter(self.roster, export_authorizer=self.authorizer)
        incoming = deepcopy(result)
        with self.assertRaisesRegex(AcceptanceError, message):
            adapter.receive(result)
        self.assertEqual(result, incoming)
        self.assertIsNone(adapter.result)
        self.assertEqual(adapter.events, {})
        self.assertTrue(all(row["status"] is None for row in adapter.draft()["rows"]))
        # Even an otherwise valid human review cannot finalize malformed input.
        self.assert_rejected(self.review, "Recognition must be complete", adapter=adapter)

    def test_export_denies_same_actor_for_another_module(self):
        self.adapter.finalize(self.review, authorized=True)
        expected = (FIXTURES / "expected-reviewed.csv").read_text(encoding="utf-8")
        self.assertEqual(self.adapter.export_csv(credential=self.exporter), expected)

        other_roster = deepcopy(self.roster)
        other_roster.update(module_id="synthetic-other-module", snapshot_id="synthetic-other-roster")
        other = AttendanceAdapter(other_roster, "synthetic-other-session", export_authorizer=self.authorizer)
        result = deepcopy(self.cases["reviewed-example"])
        result.update(session_id="synthetic-other-session", snapshot_id="synthetic-other-roster")
        other.receive(result)
        review = deepcopy(self.review)
        review.update(session_id="synthetic-other-session", snapshot_id="synthetic-other-roster",
                      reviewer_id="synthetic-other-reviewer")
        other.finalize(review, authorized=True)
        # A later caller-side change cannot replace the copied trusted module.
        other_roster["module_id"] = "synthetic-module"
        self.assert_export_denied(other, self.exporter, "module-scoped permission denied")
        allowed = self.authorizer.issue(
            "synthetic-other-reviewer", {"synthetic-other-module": {"attendance.export"}})
        self.assertEqual(other.export_csv(credential=allowed), expected)

    def test_export_denies_unauthenticated_actor(self):
        self.adapter.finalize(self.review, authorized=True)
        self.assert_export_denied(self.adapter, None, "unauthenticated actor")
        with self.assertRaisesRegex(AcceptanceError, "unauthenticated actor"):
            self.adapter.export_csv()  # No default authorization for legacy callers.

    def test_export_denies_insufficient_permission(self):
        self.adapter.finalize(self.review, authorized=True)
        reviewer_only = self.authorizer.issue(
            "synthetic-reviewer", {"synthetic-module": {"attendance.review"}})
        self.assert_export_denied(self.adapter, reviewer_only, "module-scoped permission denied")

    def test_authorized_actor_cannot_export_unfinalized_session(self):
        self.assert_export_denied(self.adapter, self.exporter, "Cannot export an unreviewed or unfinalized")

    def test_export_rejects_spoofed_identity_role_and_module(self):
        self.adapter.finalize(self.review, authorized=True)
        forged = {"actor_id": "synthetic-reviewer", "role": "admin",
                  "module_id": "synthetic-module", "permissions": ["attendance.export"]}
        for credential in (forged, object(), "synthetic-reviewer", True):
            with self.subTest(credential_type=type(credential).__name__):
                self.assert_export_denied(self.adapter, credential, "unauthenticated actor")
        for field, value in (("module_id", "synthetic-module"), ("role", "admin"),
                             ("actor_id", "synthetic-reviewer")):
            with self.subTest(field=field), self.assertRaises(TypeError):
                self.adapter.export_csv(credential=self.exporter, **{field: value})

    def test_export_rechecks_authentication_on_every_read(self):
        self.adapter.finalize(self.review, authorized=True)
        self.assertTrue(self.adapter.export_csv(credential=self.exporter))
        self.authorizer.revoke(self.exporter)
        self.assert_export_denied(self.adapter, self.exporter, "unauthenticated actor")

    def test_export_without_authorization_adapter_is_denied(self):
        adapter = AttendanceAdapter(self.roster)
        adapter.receive(self.cases["reviewed-example"])
        adapter.finalize(self.review, authorized=True)
        self.assert_export_denied(adapter, self.exporter, "authorization adapter required")

    def test_snapshot_requires_a_trusted_module_binding(self):
        for module in (None, "", " "):
            roster = deepcopy(self.roster)
            roster["module_id"] = module
            with self.subTest(module=module), self.assertRaisesRegex(AcceptanceError, "module ID"):
                AttendanceAdapter(roster, export_authorizer=self.authorizer)
        roster = deepcopy(self.roster)
        roster.pop("module_id")
        with self.assertRaisesRegex(AcceptanceError, "module ID"):
            AttendanceAdapter(roster, export_authorizer=self.authorizer)

    def test_duplicate_detection_ids_are_rejected_without_deduplication(self):
        for identical in (True, False):
            result = deepcopy(self.cases["reviewed-example"])
            duplicate = deepcopy(result["detections"][0])
            if not identical:
                duplicate["candidates"] = ["SYN-002"]
            result["detections"].append(duplicate)
            with self.subTest(identical=identical):
                self.assert_result_rejected(result, "Duplicate detection IDs")

    def test_invalid_detection_identifiers_are_rejected(self):
        for value in (None, "", " ", 7, True, [], {}):
            result = deepcopy(self.cases["reviewed-example"])
            result["detections"][0]["detection_id"] = value
            with self.subTest(value=value):
                self.assert_result_rejected(result, "Invalid detection ID")
        result = deepcopy(self.cases["reviewed-example"])
        result["detections"][0].pop("detection_id")
        self.assert_result_rejected(result, "Invalid detection ID")

    def test_invalid_recognition_outcomes_are_rejected(self):
        for value in ("success", "unknown", "Completed", "", " ", None, 1, 1.5, True, [], {}):
            result = deepcopy(self.cases["reviewed-example"])
            result["outcome"] = value
            with self.subTest(value=value):
                self.assert_result_rejected(result, "Invalid recognition outcome")
        result = deepcopy(self.cases["reviewed-example"])
        result.pop("outcome")
        self.assert_result_rejected(result, "Invalid recognition outcome")

    def test_invalid_assessment_values_are_rejected(self):
        for value in ("known", "duplicate", "missing", "failed", "Reliable", "low-confidence",
                      "", " ", None, 1, 1.5, True, [], {}):
            result = deepcopy(self.cases["reviewed-example"])
            result["detections"][0]["assessment"] = value
            with self.subTest(value=value):
                self.assert_result_rejected(result, "Invalid recognition assessment")
        result = deepcopy(self.cases["reviewed-example"])
        result["detections"][0].pop("assessment")
        self.assert_result_rejected(result, "Invalid recognition assessment")

    def test_malformed_detection_collections_and_candidates_are_rejected(self):
        for value in (None, {}, "", [None], [7], [[]]):
            result = deepcopy(self.cases["reviewed-example"])
            result["detections"] = value
            with self.subTest(detections=value):
                self.assert_result_rejected(result, "Invalid recognition detections")
        result = deepcopy(self.cases["reviewed-example"])
        result.pop("detections")
        self.assert_result_rejected(result, "Invalid recognition detections")
        for value in (None, {}, "SYN-001", 1, [None], [7]):
            result = deepcopy(self.cases["reviewed-example"])
            result["detections"][0]["candidates"] = value
            with self.subTest(candidates=value):
                self.assert_result_rejected(result, "Invalid recognition candidates")
        result = deepcopy(self.cases["reviewed-example"])
        result["detections"][0].pop("candidates")
        self.assert_result_rejected(result, "Invalid recognition candidates")

    def test_malformed_result_cannot_replace_current_recognition(self):
        for malformed in ("duplicate", "outcome", "assessment"):
            result = deepcopy(self.cases["reviewed-example"])
            result["event_id"] = "synthetic-invalid-result"
            if malformed == "duplicate":
                result["detections"].append(deepcopy(result["detections"][0]))
                message = "Duplicate detection IDs"
            elif malformed == "outcome":
                result["outcome"] = []
                message = "Invalid recognition outcome"
            else:
                result["detections"][0]["assessment"] = {}
                message = "Invalid recognition assessment"
            before = deepcopy((self.adapter.result, self.adapter.events, self.adapter.audit, self.adapter.final_rows))
            with self.subTest(malformed=malformed):
                with self.assertRaisesRegex(AcceptanceError, message):
                    self.adapter.receive(result)
                self.assertEqual((self.adapter.result, self.adapter.events, self.adapter.audit, self.adapter.final_rows), before)
                review = deepcopy(self.review)
                review["recognition_event_id"] = result["event_id"]
                self.assert_rejected(review, "different recognition result")
        # The previous VALID result remains usable; the invalid one was never accepted.
        self.adapter.finalize(self.review, authorized=True)
        self.assertEqual(self.adapter.export_csv(credential=self.exporter),
                         (FIXTURES / "expected-reviewed.csv").read_text(encoding="utf-8"))
