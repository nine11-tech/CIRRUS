"""S01-02 in-memory acceptance adapter, not an attendance service or API contract.

Authorization and recognition assessments are supplied by synthetic tests. No IAM,
inference, persistence, Kafka envelopes or post-finalization correction workflow.
"""
from collections import Counter
from copy import deepcopy
import csv
import io


class AcceptanceError(ValueError):
    pass


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


class SyntheticExportAuthorizer:
    """Test-harness authority only: opaque in-memory handles, no real IAM.

    Only trusted test setup calls issue(); request data cannot assert an identity,
    role or permission. A production caller must use Keystone-backed validation.
    """
    def __init__(self):
        self._sessions = {}

    def issue(self, subject_id, permissions_by_module):
        if not has_text(subject_id):
            raise AcceptanceError("Synthetic authenticated subject required")
        credential = object()
        self._sessions[credential] = (subject_id, deepcopy(permissions_by_module))
        return credential

    def revoke(self, credential):
        self._sessions.pop(credential, None)

    def require_export(self, credential, module_id):
        if type(credential) is not object or credential not in self._sessions:
            raise AcceptanceError("Cannot export: unauthenticated actor")
        _, permissions = self._sessions[credential]
        if "attendance.export" not in permissions.get(module_id, ()):
            raise AcceptanceError("Cannot export: module-scoped permission denied")


class AttendanceAdapter:
    def __init__(self, roster, session_id="synthetic-session", *, export_authorizer=None):
        self.roster = deepcopy(roster)
        self.session_id = session_id
        # Bound from a trusted fixture snapshot, never an export/request parameter.
        self._module_id = self.roster.get("module_id")
        if not has_text(self._module_id):
            raise AcceptanceError("Roster requires a module ID")
        self._export_authorizer = export_authorizer
        self.ids = [row["student_id"] for row in self.roster["students"]]
        if not self.ids or len(self.ids) != len(set(self.ids)):
            raise AcceptanceError("Roster must contain unique students")
        self.result = None
        self.events = {}
        self.audit = []
        self.final_rows = None

    def _bound_to_session(self, value):
        if (value["session_id"] != self.session_id
                or value["snapshot_id"] != self.roster["snapshot_id"]
                or value["roster_version"] != self.roster["version"]):
            raise AcceptanceError("Session or roster snapshot mismatch")

    def receive(self, result):
        self._bound_to_session(result)
        event_id = result["event_id"]
        if event_id in self.events:
            if self.events[event_id] != result:
                raise AcceptanceError("Event ID reused with different content")
            return  # Exact replay has no business effect, even after finalization.
        if self.final_rows is not None:
            raise AcceptanceError("Finalized session requires a separate correction workflow")
        outcome = result.get("outcome")
        if not isinstance(outcome, str) or outcome not in {"completed", "incomplete", "failed"}:
            raise AcceptanceError("Invalid recognition outcome")
        detections = result.get("detections")
        if not isinstance(detections, list) or any(not isinstance(d, dict) for d in detections):
            raise AcceptanceError("Invalid recognition detections")
        detection_ids = [d.get("detection_id") for d in detections]
        if not all(has_text(ident) for ident in detection_ids):
            raise AcceptanceError("Invalid detection ID")
        if len(detection_ids) != len(set(detection_ids)):
            raise AcceptanceError("Duplicate detection IDs")
        if any(not isinstance(d.get("assessment"), str)
               or d["assessment"] not in {"reliable", "unknown", "ambiguous", "low_confidence"}
               for d in detections):
            raise AcceptanceError("Invalid recognition assessment")
        if any(not isinstance(d.get("candidates"), list)
               or not all(has_text(candidate) for candidate in d["candidates"])
               for d in detections):
            raise AcceptanceError("Invalid recognition candidates")
        self.result = deepcopy(result)
        self.events[event_id] = deepcopy(result)

    def draft(self):
        detections = self.result["detections"] if self.result else []
        single_ids = [d["candidates"][0] for d in detections if len(d["candidates"]) == 1]
        counts = Counter(single_ids)
        flags = {}
        proposed = set()
        for detection in detections:
            candidates = detection["candidates"]
            reasons = []
            if detection["assessment"] != "reliable" or len(candidates) != 1:
                reasons.append("uncertain_identity")
            if any(candidate not in self.ids for candidate in candidates):
                reasons.append("outside_roster")
            if len(candidates) == 1 and counts[candidates[0]] > 1:
                reasons.append("duplicate_identity")
            if reasons:
                flags[detection["detection_id"]] = reasons
            if (detection["assessment"] == "reliable" and len(candidates) == 1
                    and candidates[0] in self.ids):
                proposed.add(candidates[0])
        return {
            "rows": [dict(row, status="P" if row["student_id"] in proposed else None)
                     for row in self.roster["students"]],
            "flags": flags,
            "review_required": True,
        }

    def finalize(self, review, *, authorized):
        # The boolean is a local permission adapter, never a client-side IAM policy.
        if not authorized:
            raise AcceptanceError("Unauthorized reviewer")
        if self.final_rows is not None:
            raise AcceptanceError("Finalized session requires a separate correction workflow")
        if self.result is None or self.result["outcome"] != "completed":
            raise AcceptanceError("Recognition must be complete before this V1 review")
        if not review:
            raise AcceptanceError("Human review required")
        self._bound_to_session(review)
        if review["recognition_event_id"] != self.result["event_id"]:
            raise AcceptanceError("Review refers to a different recognition result")
        for field in ("reviewer_id", "reviewed_at", "reason"):
            if not has_text(review.get(field)):
                raise AcceptanceError("Review requires who, when and why")
        decisions = review["decisions"]
        decision_ids = [d["student_id"] for d in decisions]
        if len(decision_ids) != len(self.ids) or set(decision_ids) != set(self.ids):
            raise AcceptanceError("Explicit decision required exactly once for every roster student")
        if any(d["status"] not in {"P", "A"} or not has_text(d.get("reason"))
               for d in decisions):
            raise AcceptanceError("Each P/A decision requires a reason")
        resolutions = review["resolutions"]
        resolution_ids = [r["detection_id"] for r in resolutions]
        if len(resolution_ids) != len(set(resolution_ids)):
            raise AcceptanceError("Duplicate resolutions")
        detections = {d["detection_id"]: d for d in self.result["detections"]}
        if set(resolution_ids) - set(detections):
            raise AcceptanceError("Resolution refers to an unknown detection")
        if set(self.draft()["flags"]) - set(resolution_ids):
            raise AcceptanceError("Unresolved recognition flags")
        for resolution in resolutions:
            # null means explicitly excluded (for example, a visitor outside the roster).
            if ((resolution["student_id"] is not None and resolution["student_id"] not in self.ids)
                    or not has_text(resolution.get("reason"))):
                raise AcceptanceError("Resolution requires a roster identity or explicit exclusion and reason")
        if not detections and not has_text(review.get("no_faces_reason")):
            raise AcceptanceError("No-face result requires explicit manual verification")
        draft = {row["student_id"]: row["status"] for row in self.draft()["rows"]}
        common = {"who": review["reviewer_id"], "when": review["reviewed_at"]}
        audit = [dict(common, what="identity_resolution", subject=r["detection_id"],
                      before=detections[r["detection_id"]]["candidates"],
                      after=r["student_id"], why=r["reason"]) for r in resolutions]
        audit.extend(dict(common, what="attendance_decision", subject=d["student_id"],
                          before=draft[d["student_id"]], after=d["status"], why=d["reason"])
                     for d in decisions)
        if not detections:
            audit.append(dict(common, what="no_faces_manual_verification", subject=self.session_id,
                              before="no_faces", after="manually_verified", why=review["no_faces_reason"]))
        audit.append(dict(common, what="session_finalized", subject=self.session_id,
                          before="review_required", after="finalized", why=review["reason"]))
        statuses = {d["student_id"]: d["status"] for d in decisions}
        rows = [dict(row, status=statuses[row["student_id"]]) for row in self.roster["students"]]
        # Commit the local example only after every validation succeeds.
        self.audit = deepcopy(audit)
        self.final_rows = rows

    def export_csv(self, *, credential=None):
        # Check access on EVERY read, before testing state or constructing CSV.
        if self._export_authorizer is None:
            raise AcceptanceError("Cannot export: authorization adapter required")
        self._export_authorizer.require_export(credential, self._module_id)
        if self.final_rows is None:
            raise AcceptanceError("Cannot export an unreviewed or unfinalized session")
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=["student_id", "student_name", "status"],
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(self.final_rows)
        return output.getvalue()


def assert_expected_csv(actual, expected):
    """Reject any row, order, column, status or serialization difference."""
    if actual != expected:
        raise AcceptanceError("Reviewed CSV differs from expected CSV")
