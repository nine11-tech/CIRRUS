import type {
  RecognitionJob, ReviewSubmission, ReviewView, SavedReview, SessionRoster,
} from "../../api/demo-contract.js";
import type {
  AttendanceSession, AttendanceStatus, DemoApiError, DemoApiResponse, DetectionResolution,
  FinalizedAttendance, HumanReviewDecision, Student,
} from "../../api/types.js";
import type { PhotoJob, PhotoReceipt } from "../../api/photo-contract.js";
import type { CurrentOfficialRoster } from "../../api/teacher-setup-contract.js";
import type { StoredRecognitionCaseName } from "../../mocks/fixtures.js";

export interface ModuleScreen {
  step: "modules";
  listing: readonly { id: string; name: string }[] | null;
  selectedModuleId?: string;
  selection?: { moduleId: string; sessions: readonly AttendanceSession[] };
}

export interface PhotoScreen {
  step: "photo";
  context: SessionRoster;
  file: File | null;
  attempt?: { key: string; correlation: string };
  photo?: PhotoReceipt;
  job?: PhotoJob;
}

export type ReplayScreen =
  | { step: "sign-in" }
  | ModuleScreen
  | { step: "current-roster"; previous: ModuleScreen; roster: CurrentOfficialRoster | null }
  | { step: "roster"; context: SessionRoster }
  | { step: "sample"; context: SessionRoster; caseName?: StoredRecognitionCaseName }
  | { step: "recognition"; context: SessionRoster; caseName: StoredRecognitionCaseName; job: RecognitionJob }
  | PhotoScreen
  | { step: "review"; view: ReviewView; draft: ReviewDraft; draftSaved?: boolean }
  | { step: "finalization"; view: ReviewView; draft: ReviewDraft; saved: SavedReview }
  | { step: "export"; attendance: FinalizedAttendance };

export class ReplayRequestError extends Error {
  constructor(readonly apiError: DemoApiError) {
    super(apiError.message);
  }
}

export function responseData<T>(response: DemoApiResponse<T>): T {
  if (!response.ok) {
    throw new ReplayRequestError(response.error);
  }
  return response.data;
}

export interface DetectionDraft {
  readonly selection: string;
  readonly reason: string;
}

export interface DecisionDraft {
  readonly status: "" | AttendanceStatus;
  readonly reason: string;
  readonly confirmed: boolean;
}

export interface ReviewDraft {
  readonly reason: string;
  readonly zeroFacesReason: string;
  readonly resolutions: Readonly<Record<string, DetectionDraft>>;
  readonly decisions: Readonly<Record<string, DecisionDraft>>;
}

export interface ReviewIssue {
  readonly field: string;
  readonly message: string;
}

export function assignment(studentId: string): string {
  return `student:${studentId}`;
}

export function resolutionField(detectionId: string, field: "selection" | "reason"): string {
  return `resolution-${detectionId}-${field}`;
}

export function decisionField(studentId: string, field: "status" | "reason" | "confirm"): string {
  return `decision-${studentId}-${field}`;
}

export function initialDraft(view: ReviewView): ReviewDraft {
  const saved = view.savedReview?.review;
  const resolutions = Object.fromEntries(view.flags.map(({ detectionId }): [string, DetectionDraft] => {
    const match = saved?.resolutions.find((resolution) => resolution.detectionId === detectionId);
    const selection = !match ? "" : match.kind === "excluded" ? "excluded" : assignment(match.studentId);
    return [detectionId, { selection, reason: match?.reason ?? "" }];
  }));
  const decisions = Object.fromEntries(view.rows.map(({ student }): [string, DecisionDraft] => {
    const match = saved?.decisions.find((decision) => decision.studentId === student.id);
    return [student.id, {
      status: match?.status ?? "",
      reason: match?.reason ?? "",
      confirmed: match?.status === "A" && match.confirmedIndividually,
    }];
  }));
  return { reason: saved?.reason ?? "", zeroFacesReason: saved?.zeroFacesReason ?? "", resolutions, decisions };
}

function collectResolution(
  id: string, draft: DetectionDraft, students: readonly Student[], issues: ReviewIssue[],
): DetectionResolution | undefined {
  const student = students.find(({ id }) => assignment(id) === draft.selection);
  if (draft.selection !== "excluded" && !student) {
    issues.push({ field: resolutionField(id, "selection"), message: `Resolve detection ${id}.` });
  }
  if (!draft.reason.trim()) {
    issues.push({ field: resolutionField(id, "reason"), message: `Give a reason for detection ${id}.` });
  }
  if (!draft.reason.trim()) return undefined;
  if (student) return { kind: "assigned", detectionId: id, studentId: student.id, reason: draft.reason };
  if (draft.selection === "excluded") return { kind: "excluded", detectionId: id, reason: draft.reason };
}

function collectDecision(student: Student, draft: DecisionDraft, issues: ReviewIssue[]): HumanReviewDecision | undefined {
  const { id, name } = student;
  if (!draft.status) issues.push({ field: decisionField(id, "status"), message: `Choose a decision for ${name}.` });
  if (!draft.reason.trim()) issues.push({ field: decisionField(id, "reason"), message: `Give a reason for ${name}.` });
  if (draft.status === "A" && !draft.confirmed) {
    issues.push({ field: decisionField(id, "confirm"), message: `Confirm the absence for ${name}.` });
  }
  if (!draft.reason.trim()) return undefined;
  if (draft.status === "P") return { studentId: id, status: "P", reason: draft.reason };
  if (draft.status === "A" && draft.confirmed) {
    return { studentId: id, status: "A", reason: draft.reason, confirmedIndividually: true };
  }
}

export function reviewSubmission(
  view: ReviewView,
  draft: ReviewDraft,
  partial = false,
): { ok: true; input: ReviewSubmission } | { ok: false; issues: readonly ReviewIssue[] } {
  const issues: ReviewIssue[] = [];
  const result = view.result;
  const zeroFaces = result.detections.length === 0;
  const students = view.rows.map(({ student }) => student);
  if (zeroFaces && !draft.zeroFacesReason.trim() && !partial) {
    issues.push({ field: "zero-faces-reason", message: "Enter the session’s manual verification reason." });
  }
  const resolutions = view.flags.flatMap(({ detectionId }) => {
    const entry = draft.resolutions[detectionId];
    if (partial && !entry.selection && !entry.reason) return [];
    const resolution = collectResolution(detectionId, draft.resolutions[detectionId], students, issues);
    return resolution ? [resolution] : [];
  });
  const decisions = students.flatMap((student) => {
    const entry = draft.decisions[student.id];
    if (partial && !entry.status && !entry.reason) return [];
    const decision = collectDecision(student, draft.decisions[student.id], issues);
    return decision ? [decision] : [];
  });
  if (!draft.reason.trim()) issues.push({ field: "review-reason", message: "Enter a session review reason." });
  if (issues.length > 0) return { ok: false, issues };

  const details = {
    sessionId: result.sessionId,
    snapshotId: result.snapshotId,
    rosterVersion: result.rosterVersion,
    recognitionResultId: result.id,
    expectedRevision: view.revision,
    reason: draft.reason,
    resolutions,
    decisions,
  };
  return {
    ok: true,
    input: zeroFaces && draft.zeroFacesReason.trim()
      ? { ...details, verification: "manual_no_faces", zeroFacesReason: draft.zeroFacesReason }
      : { ...details, verification: "recognition_review" },
  };
}
