import { DecodeError, readRecognition } from "../api/demo-contract.js";
import type { FlagReason, ReviewContent, ReviewView } from "../api/demo-contract.js";
import type {
  AuditEntry, DemoApiError, FinalizedAttendance, HumanReview, OfficialRosterSnapshot,
  RecognitionResult, ReviewBinding, SessionBinding,
} from "../api/types.js";

export class DemoFailure extends Error {
  constructor(readonly code: DemoApiError["code"], message: string, readonly status: number) {
    super(message);
  }
}

export function sameBinding(left: SessionBinding, right: SessionBinding): boolean {
  return left.sessionId === right.sessionId &&
    left.snapshotId === right.snapshotId &&
    left.rosterVersion === right.rosterVersion;
}

export function sameReviewBinding(left: ReviewBinding, right: ReviewBinding): boolean {
  return sameBinding(left, right) && left.recognitionResultId === right.recognitionResultId;
}

export function validateRecognition(input: unknown, session: SessionBinding): RecognitionResult {
  const result = readRecognition(input);
  if (!sameBinding(result, session)) {
    throw new DecodeError("Recognition result does not match the trusted session and snapshot.");
  }
  if (new Set(result.detections.map(({ id }) => id)).size !== result.detections.length) {
    throw new DecodeError("Recognition detection IDs must be unique within a result.");
  }
  return result;
}

type Reconciliation = Pick<ReviewView, "result" | "flags" | "rows">;

export function reconcileRecognition(
  roster: OfficialRosterSnapshot,
  result: RecognitionResult,
): Reconciliation {
  const studentIds = new Set(roster.students.map(({ id }) => id));
  const candidateCounts = new Map<string, number>();
  const proposed = new Set<string>();
  const flags = [];
  for (const detection of result.detections) {
    const [candidate] = detection.candidateStudentIds;
    if (detection.candidateStudentIds.length === 1) {
      candidateCounts.set(candidate, (candidateCounts.get(candidate) ?? 0) + 1);
    }
  }
  for (const detection of result.detections) {
    const candidates = detection.candidateStudentIds;
    const [candidate] = candidates;
    const reasons: FlagReason[] = [];
    if (detection.assessment !== "reliable" || candidates.length !== 1) {
      reasons.push("uncertain_identity");
    }
    if (candidates.some((id) => !studentIds.has(id))) {
      reasons.push("outside_roster");
    }
    if (candidates.length === 1 && (candidateCounts.get(candidate) ?? 0) > 1) {
      reasons.push("duplicate_identity");
    }
    if (reasons.length > 0) {
      flags.push({ detectionId: detection.id, reasons });
    }
    if (detection.assessment === "reliable" && candidates.length === 1 && studentIds.has(candidate)) {
      proposed.add(candidate);
    }
  }
  return {
    result,
    flags,
    rows: roster.students.map((student) => ({
      student, attendance: { kind: proposed.has(student.id) ? "proposed_presence" : "undecided" },
    })),
  };
}

export function makeReviewView(
  reconciliation: Reconciliation,
  revision: number,
  savedReview: ReviewView["savedReview"],
): ReviewView {
  const decisions = new Map(savedReview?.review.decisions.map((decision) => [decision.studentId, decision] as const));
  return {
    ...reconciliation,
    revision,
    savedReview,
    rows: reconciliation.rows.map((row) => {
      const decision = decisions.get(row.student.id);
      return decision ? { student: row.student, attendance: { kind: "human_decision", decision } } : row;
    }),
  };
}

export function checkReviewBinding(
  result: RecognitionResult,
  review: ReviewBinding,
): void {
  if (result.outcome !== "completed") {
    throw new DemoFailure("review_required", "Recognition must be complete before review.", 409);
  }
  if (!sameBinding(result, review) || result.id !== review.recognitionResultId) {
    throw new DemoFailure("stale_review", "Review belongs to a different recognition result.", 409);
  }
}

export function checkReview(
  { result, flags, rows }: Reconciliation,
  review: ReviewContent,
): void {
  if ((result.detections.length === 0) !== (review.verification === "manual_no_faces")) {
    throw new DecodeError("A completed zero-face result requires manual verification of the session.");
  }
  const students = new Set(rows.map(({ student }) => student.id));
  const decisions = new Set(review.decisions.map(({ studentId }) => studentId));
  if (review.decisions.length !== students.size || decisions.size !== students.size ||
      [...decisions].some((id) => !students.has(id))) {
    throw new DecodeError("Exactly one explicit decision is required for each official student.");
  }
  const flagged = new Set(flags.map(({ detectionId }) => detectionId));
  const resolutions = new Set(review.resolutions.map(({ detectionId }) => detectionId));
  if (resolutions.size !== review.resolutions.length) {
    throw new DecodeError("Detection resolutions must be unique.");
  }
  for (const resolution of review.resolutions) {
    if (!flagged.has(resolution.detectionId)) {
      throw new DecodeError("Resolutions must reference a flagged detection on the current recognition result.");
    }
    if (resolution.kind === "assigned" && !students.has(resolution.studentId)) {
      throw new DecodeError("A detection assignment must reference a student in the official roster.");
    }
  }
  if (resolutions.size !== flagged.size) {
    throw new DecodeError("Every flagged detection must be resolved.");
  }
}

export function assembleFinalization(
  { result, rows: proposedRows }: Reconciliation,
  review: HumanReview,
  finalizerId: string,
  finalizedAt: string,
  reason: string,
): { readonly attendance: FinalizedAttendance; readonly audit: readonly AuditEntry[] } {
  const { sessionId, snapshotId, rosterVersion, recognitionResultId } = review;
  const decisions = new Map(review.decisions.map((decision) => [decision.studentId, decision]));
  const detections = new Map(result.detections.map((detection) => [detection.id, detection]));
  const reviewer = { who: review.reviewerId, when: review.reviewedAt };
  const audit: AuditEntry[] = [{
    ...reviewer, subject: sessionId, why: review.reason, what: "human_review",
    before: "review_required", after: "review_recorded",
  }];
  for (const resolution of review.resolutions) {
    const detection = detections.get(resolution.detectionId);
    if (!detection) {
      throw new DecodeError("Cannot audit an unknown detection.");
    }
    audit.push({
      ...reviewer, subject: detection.id, why: resolution.reason, what: "identity_resolution",
      before: detection.candidateStudentIds,
      after: resolution.kind === "assigned" ? resolution.studentId : null,
    });
  }
  const rows = proposedRows.map(({ student, attendance }) => {
    const decision = decisions.get(student.id);
    if (!decision) {
      throw new DecodeError("Cannot finalize a student without a decision.");
    }
    audit.push({
      ...reviewer, subject: student.id, why: decision.reason, what: "attendance_decision",
      before: attendance.kind === "proposed_presence" ? "P" : null, after: decision.status,
    });
    return { student, status: decision.status };
  });
  if (review.verification === "manual_no_faces") {
    audit.push({
      ...reviewer, subject: sessionId, why: review.zeroFacesReason, what: "no_faces_manual_verification",
      before: "no_faces", after: "manually_verified",
    });
  }
  audit.push({
    who: finalizerId, when: finalizedAt, subject: sessionId, why: reason,
    what: "session_finalized", before: "review_required", after: "finalized",
  });
  return {
    attendance: { sessionId, snapshotId, rosterVersion, recognitionResultId, finalizedAt, rows },
    audit,
  };
}

function csvField(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

export function serializeAttendance(attendance: FinalizedAttendance): string {
  const rows = attendance.rows.map(({ student, status }) =>
    [student.id, student.name, status].map(csvField).join(","),
  );
  return ["student_id,student_name,status", ...rows, ""].join("\n");
}
