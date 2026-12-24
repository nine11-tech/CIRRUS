// Decoders for the Attendance and Recognition v1 OpenAPI contracts
// (contracts/http/v1/*.openapi.json). Responses are bound to the session,
// snapshot and result the client asked for; anything else is rejected.
import type { SavedReview } from "./demo-contract.js";
import { array, choice, DecodeError, text } from "./demo-contract.js";
import { exactFields, readContractId, readContractTimestamp } from "./teacher-setup-contract.js";
import type { Assessment, AttendanceSession, HumanReviewDecision, RecognitionResult, Student } from "./types.js";

export const attendanceSessionsPath = "/api/v1/attendance/sessions";
export const recognitionResultsPath = "/api/v1/recognition/results";
export const rosterSnapshotsPath = "/api/v1/students/rosters";

export interface RestSession extends AttendanceSession {
  readonly revision: number;
}

export interface Reconciliation {
  readonly sessionId: string;
  readonly snapshotId: string;
  readonly rosterVersion: number;
  readonly recognitionResultId: string;
  readonly revision: number;
  readonly rows: readonly { readonly studentId: string; readonly proposed: "P" | null }[];
  readonly flaggedDetectionIds: readonly string[];
}

export interface ReviewReceipt {
  readonly reviewId: string;
  readonly sessionId: string;
  readonly reviewerId: string;
  readonly reviewedAt: string;
  readonly revision: number;
}

export interface Finalization {
  readonly finalizationId: string;
  readonly sessionId: string;
  readonly moduleId: string;
  readonly snapshotId: string;
  readonly rosterVersion: number;
  readonly reviewId: string;
  readonly finalizedBy: string;
  readonly finalizedAt: string;
}

function revision(value: unknown, field = "revision"): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1) {
    throw new DecodeError(`Invalid ${field}.`);
  }
  return value;
}

function ids(value: unknown, field: string, min = 0, max = 1000): readonly string[] {
  if (!Array.isArray(value) || value.length < min || value.length > max) {
    throw new DecodeError(`Invalid length for ${field}.`);
  }
  const result = value.map((entry) => readContractId(entry, field));
  if (new Set(result).size !== result.length) throw new DecodeError(`Duplicate ${field}.`);
  return result;
}

function timestamp(value: unknown, field: string): string {
  try {
    return readContractTimestamp(value);
  } catch {
    throw new DecodeError(`Invalid ${field}.`);
  }
}

export function readAttendanceSession(
  value: unknown, expected: { sessionId?: string; moduleId?: string; snapshotId?: string; rosterVersion?: number },
): RestSession {
  const data = exactFields(value, "attendance session", "session_id", "module_id", "snapshot_id",
    "roster_version", "state", "revision");
  const session: RestSession = {
    sessionId: readContractId(data.session_id, "session_id"),
    moduleId: readContractId(data.module_id, "module_id"),
    snapshotId: readContractId(data.snapshot_id, "snapshot_id"),
    rosterVersion: revision(data.roster_version, "roster_version"),
    state: choice(data.state, "state", "draft", "review_required", "reviewed", "finalized"),
    revision: revision(data.revision),
  };
  for (const key of ["sessionId", "moduleId", "snapshotId", "rosterVersion"] as const) {
    if (expected[key] !== undefined && expected[key] !== session[key]) {
      throw new DecodeError(`Unexpected attendance session ${key}.`);
    }
  }
  return session;
}

export function readReconciliation(value: unknown, session: AttendanceSession): Reconciliation {
  const data = exactFields(value, "reconciliation", "session_id", "snapshot_id", "roster_version",
    "recognition_result_id", "revision", "review_required", "rows", "flagged_detection_ids");
  if (data.session_id !== session.sessionId || data.snapshot_id !== session.snapshotId ||
      data.roster_version !== session.rosterVersion || data.review_required !== true) {
    throw new DecodeError("Reconciliation does not match the session's bound roster.");
  }
  if (!Array.isArray(data.rows) || data.rows.length < 1 || data.rows.length > 1000) {
    throw new DecodeError("Invalid reconciliation rows.");
  }
  const rows = data.rows.map((entry) => {
    const row = exactFields(entry, "reconciliation row", "student_id", "proposed_status");
    if (row.proposed_status !== "P" && row.proposed_status !== null) {
      throw new DecodeError("Invalid proposed_status.");
    }
    const proposed: "P" | null = row.proposed_status === "P" ? "P" : null;
    return { studentId: readContractId(row.student_id, "student_id"), proposed };
  });
  if (new Set(rows.map(({ studentId }) => studentId)).size !== rows.length) {
    throw new DecodeError("Duplicate reconciliation student.");
  }
  return {
    sessionId: session.sessionId,
    snapshotId: session.snapshotId,
    rosterVersion: session.rosterVersion,
    recognitionResultId: readContractId(data.recognition_result_id, "recognition_result_id"),
    revision: revision(data.revision),
    rows,
    flaggedDetectionIds: ids(data.flagged_detection_ids, "flagged_detection_ids"),
  };
}

const candidateLimits: Record<Assessment, readonly [number, number]> = {
  reliable: [1, 1], unknown: [0, 0], ambiguous: [2, 1000], low_confidence: [1, 1000],
};

export function readRecognitionResult(
  value: unknown, expected: { resultId: string; sessionId: string; snapshotId: string; rosterVersion: number },
): RecognitionResult {
  const data = exactFields(value, "recognition result", "result_id", "job_id", "session_id",
    "snapshot_id", "roster_version", "outcome", "detections", "photo_id", "correlation_id",
    ...(value !== null && typeof value === "object" && Object.hasOwn(value, "error_code") ? ["error_code"] : []));
  if (data.result_id !== expected.resultId || data.session_id !== expected.sessionId ||
      data.snapshot_id !== expected.snapshotId || data.roster_version !== expected.rosterVersion) {
    throw new DecodeError("Recognition result does not match the session's bound roster.");
  }
  readContractId(data.job_id, "job_id");
  readContractId(data.photo_id, "photo_id");
  readContractId(data.correlation_id, "correlation_id");
  const outcome = choice(data.outcome, "outcome", "completed", "incomplete", "failed");
  const hasError = Object.hasOwn(data, "error_code");
  if (hasError) choice(data.error_code, "error_code", "object_unavailable", "invalid_image", "inference_failed");
  // failed requires error_code, completed forbids it, incomplete may carry one.
  if ((outcome === "failed" && !hasError) || (outcome === "completed" && hasError)) {
    throw new DecodeError("Recognition error_code is inconsistent with its outcome.");
  }
  if (!Array.isArray(data.detections) || data.detections.length > 1000 ||
      (outcome === "failed" && data.detections.length > 0)) {
    throw new DecodeError("Invalid recognition detections.");
  }
  const detections = data.detections.map((entry) => {
    const detection = exactFields(entry, "detection", "detection_id", "assessment", "candidates");
    const assessment = choice(detection.assessment, "assessment", "reliable", "unknown", "ambiguous", "low_confidence");
    const [min, max] = candidateLimits[assessment];
    return {
      id: readContractId(detection.detection_id, "detection_id"),
      assessment,
      candidateStudentIds: ids(detection.candidates, "candidates", min, max),
    };
  });
  if (new Set(detections.map(({ id }) => id)).size !== detections.length) {
    throw new DecodeError("Duplicate detection_id.");
  }
  return {
    id: expected.resultId,
    sessionId: expected.sessionId,
    snapshotId: expected.snapshotId,
    rosterVersion: expected.rosterVersion,
    outcome,
    detections,
  };
}

export function readReviewReceipt(value: unknown, sessionId: string): ReviewReceipt {
  const data = exactFields(value, "review", "review_id", "session_id", "reviewer_id", "reviewed_at",
    "revision", "state");
  if (data.session_id !== sessionId || data.state !== "reviewed") {
    throw new DecodeError("Unexpected review receipt.");
  }
  return {
    reviewId: readContractId(data.review_id, "review_id"),
    sessionId,
    reviewerId: readContractId(data.reviewer_id, "reviewer_id"),
    reviewedAt: timestamp(data.reviewed_at, "reviewed_at"),
    revision: revision(data.revision),
  };
}

export function readFinalization(
  value: unknown, expected: { sessionId: string; snapshotId: string; rosterVersion: number; reviewId?: string },
): Finalization {
  const data = exactFields(value, "finalization", "finalization_id", "session_id", "module_id",
    "snapshot_id", "roster_version", "review_id", "finalized_by", "finalized_at", "export_version", "state");
  if (data.session_id !== expected.sessionId || data.snapshot_id !== expected.snapshotId ||
      data.roster_version !== expected.rosterVersion || data.export_version !== 1 ||
      data.state !== "finalized" || (expected.reviewId !== undefined && data.review_id !== expected.reviewId)) {
    throw new DecodeError("Finalization does not match the reviewed session.");
  }
  return {
    finalizationId: readContractId(data.finalization_id, "finalization_id"),
    sessionId: expected.sessionId,
    moduleId: readContractId(data.module_id, "module_id"),
    snapshotId: expected.snapshotId,
    rosterVersion: expected.rosterVersion,
    reviewId: readContractId(data.review_id, "review_id"),
    finalizedBy: readContractId(data.finalized_by, "finalized_by"),
    finalizedAt: timestamp(data.finalized_at, "finalized_at"),
  };
}

const exportHeader = ["student_id", "student_name", "status"];

/** RFC 4180 records with LF line ends; a CR is data and only appears inside quotes. */
function parseCsv(body: string): string[][] {
  if (!body.endsWith("\n")) throw new DecodeError("Attendance export must end with a newline.");
  const records: string[][] = [];
  let record: string[] = [];
  let index = 0;
  while (index < body.length) {
    let cell = "";
    if (body[index] === '"') {
      index++;
      for (;;) {
        const quote = body.indexOf('"', index);
        if (quote < 0) throw new DecodeError("Unterminated quoted CSV field.");
        cell += body.slice(index, quote);
        index = quote + 1;
        if (body[index] !== '"') break;
        cell += '"';
        index++;
      }
    } else {
      const stop = body.slice(index).search(/[,\n]/);
      cell = body.slice(index, index + stop);
      if (/["\r]/.test(cell)) throw new DecodeError("Unquoted CSV field contains a quote or CR.");
      index += stop;
    }
    record.push(cell);
    if (body[index] === "\n") {
      records.push(record);
      record = [];
    } else if (body[index] !== ",") {
      throw new DecodeError("Unexpected text after a quoted CSV field.");
    }
    index++;
  }
  return records;
}

// Attendance prefixes ' to cells a spreadsheet would run as a formula; any other change is rejected.
const formulaLike = (value: string) => /^[\t\r\n]/.test(value) || /^[=+\-@＝＋－＠]/.test(value.trimStart());

/** Parse the export and require exactly the finalized rows: every official student once, in snapshot order. */
export function readExportCsv(body: string, students: readonly Student[], decisions: readonly HumanReviewDecision[]): string {
  const marks = new Map(decisions.map(({ studentId, status }) => [studentId, status]));
  if (marks.size !== decisions.length || marks.size !== students.length || students.some(({ id }) => !marks.has(id))) {
    throw new DecodeError("Final decisions do not cover the official roster exactly once.");
  }
  const [header, ...rows] = parseCsv(body);
  if (header?.join("\n") !== exportHeader.join("\n")) throw new DecodeError("Unexpected attendance export header.");
  if (rows.length !== students.length) throw new DecodeError("Attendance export has extra or missing students.");
  const seen = new Set<string>();
  rows.forEach((row, position) => {
    const [id, name, status] = row;
    const student = students[position];
    if (row.length !== exportHeader.length) throw new DecodeError("Attendance export row has extra or missing fields.");
    if (seen.has(id)) throw new DecodeError("Attendance export repeats a student.");
    seen.add(id);
    if (id !== student.id) throw new DecodeError("Attendance export differs from the official roster order.");
    if (name !== (formulaLike(student.name) ? "'" + student.name : student.name)) {
      throw new DecodeError("Attendance export changes an official name.");
    }
    if (status !== marks.get(id)) throw new DecodeError("Attendance export changes a final decision.");
  });
  return body;
}

/** Keystone v3 issues the token in a header; the body is not used by the browser. */
export function readKeystoneToken(response: Response): string {
  const token = response.headers.get("X-Subject-Token");
  if (response.status !== 201 || token === null || !/^[A-Za-z0-9._~+/=-]{1,8192}$/.test(token)) {
    throw new DecodeError("Keystone did not issue a token.");
  }
  return token;
}

function reason(value: unknown) {
  const result = text(value, "reason");
  if (Array.from(result).length > 200) throw new DecodeError("Invalid review reason.");
  return result;
}

export function readCurrentReview(value: unknown, session: Pick<RestSession,
  "sessionId" | "snapshotId" | "rosterVersion" | "revision">, state: "draft" | "reviewed" | "stale" | "finalized"): SavedReview {
  const manual = !!value && typeof value === "object" && Object.hasOwn(value, "no_faces_reason");
  const data = exactFields(value, "saved review", "review_id", "session_id", "snapshot_id", "roster_version",
    "recognition_result_id", "revision", "current_revision", "state", "reviewer_id", "saved_at",
    "decisions", "resolutions", "reason", ...(manual ? ["no_faces_reason"] : []));
  const savedRevision = revision(data.revision);
  if (data.session_id !== session.sessionId || data.snapshot_id !== session.snapshotId ||
      data.roster_version !== session.rosterVersion || data.state !== state ||
      (state === "stale" ? savedRevision >= session.revision : savedRevision !== session.revision) ||
      data.current_revision !== session.revision) {
    throw new DecodeError("Review does not match this session revision.");
  }
  const decisions = array(data.decisions, "decisions", (entry) => {
    const item = exactFields(entry, "decision", "student_id", "status", "reason");
    const fields = { studentId: readContractId(item.student_id, "student_id"), reason: reason(item.reason) };
    const status = choice(item.status, "status", "P", "A");
    return status === "A" ? { ...fields, status, confirmedIndividually: true as const } : { ...fields, status };
  });
  const resolutions = array(data.resolutions, "resolutions", (entry) => {
    const item = exactFields(entry, "resolution", "detection_id", "student_id", "reason");
    const fields = { detectionId: readContractId(item.detection_id, "detection_id"), reason: reason(item.reason) };
    return item.student_id === null ? { ...fields, kind: "excluded" as const }
      : { ...fields, kind: "assigned" as const, studentId: readContractId(item.student_id, "student_id") };
  });
  ids(decisions.map((d) => d.studentId), "student_id", state === "reviewed" ? 1 : 0);
  ids(resolutions.map((r) => r.detectionId), "detection_id");
  return {
    reviewId: readContractId(data.review_id, "review_id"), revision: savedRevision,
    review: {
      sessionId: session.sessionId, snapshotId: session.snapshotId, rosterVersion: session.rosterVersion,
      recognitionResultId: readContractId(data.recognition_result_id, "recognition_result_id"),
      reviewerId: readContractId(data.reviewer_id, "reviewer_id"), reviewedAt: timestamp(data.saved_at, "saved_at"),
      decisions, resolutions, reason: reason(data.reason),
      ...(manual ? { verification: "manual_no_faces", zeroFacesReason: reason(data.no_faces_reason) }
        : { verification: "recognition_review" }),
    },
  };
}

export function exportFilename(header: string | null): string {
  const fallback = "attendance.csv";
  if (!header) return fallback;
  const extended = /;\s*filename\*\s*=\s*UTF-8'[^']*'([^;]+)/i.exec(header);
  const plain = /;\s*filename\s*=\s*(?:"([^"]*)"|([^;"]+))\s*(?:;|$)/i.exec(header);
  try {
    const name = (extended ? decodeURIComponent(extended[1]) : plain?.[1] ?? plain?.[2] ?? "").trim();
    if (!/^[\p{L}\p{N}_-][\p{L}\p{N} _.-]{0,119}\.csv$/iu.test(name) ||
        /^(con|prn|aux|nul|com\d|lpt\d)\s*\./i.test(name)) return fallback;
    return name;
  } catch {
    return fallback;
  }
}
