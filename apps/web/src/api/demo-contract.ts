import type { StoredRecognitionCaseName } from "../mocks/fixtures.js";
import type {
  Assessment,
  AttendanceDraft,
  AttendanceSession,
  AuditEntry,
  DemoApiError,
  DemoRole,
  Detection,
  DetectionResolution,
  FinalizedAttendance,
  HumanReview,
  HumanReviewDecision,
  Module,
  OfficialRosterSnapshot,
  Project,
  RecognitionOutcome,
  RecognitionResult,
  ReviewBinding,
  SessionBinding,
  SimulatedIdentity,
  Student,
} from "./types.js";

export const demoApiPrefix = "/demo-api";

export interface SignInResult {
  readonly identity: SimulatedIdentity;
  readonly handle: string;
}

export interface ModuleListing {
  readonly projects: readonly Project[];
  readonly modules: readonly Module[];
}

export interface SessionRoster {
  readonly session: AttendanceSession;
  readonly roster: OfficialRosterSnapshot;
}

export type RecognitionJob = { readonly id: string } & (
  | { readonly phase: "queued" | "processing" }
  | { readonly phase: "complete"; readonly result: RecognitionResult }
);

export type ReviewContent = ReviewBinding & {
  readonly reason: string;
  readonly resolutions: readonly DetectionResolution[];
  readonly decisions: readonly HumanReviewDecision[];
} & (
  | { readonly verification: "recognition_review" }
  | { readonly verification: "manual_no_faces"; readonly zeroFacesReason: string }
);

export type ReviewSubmission = ReviewContent & { readonly expectedRevision: number };

export interface SavedReview {
  readonly revision: number;
  readonly review: HumanReview;
  /** Attendance v1 review_id; set only by the REST client, required to finalize. */
  readonly reviewId?: string;
}

export interface FinalizeRequest extends ReviewBinding {
  readonly revision: number;
  readonly reason: string;
  /** Attendance v1 review_id from the recorded review; REST mode only. */
  readonly reviewId?: string;
}

export type FlagReason = "uncertain_identity" | "duplicate_identity" | "outside_roster";

export interface ReviewView {
  readonly result: RecognitionResult;
  readonly revision: number;
  readonly flags: readonly {
    readonly detectionId: string;
    readonly reasons: readonly FlagReason[];
  }[];
  readonly rows: readonly {
    readonly student: Student;
    readonly attendance: AttendanceDraft;
  }[];
  readonly savedReview: SavedReview | null;
  /** REST only. Stale entries are never copied into the editable review. */
  readonly savedState?: "draft" | "reviewed" | "stale";
}

export interface CsvDownload {
  readonly filename: string;
  readonly bytes: Uint8Array;
}

export interface JobSubmission {
  readonly caseName: StoredRecognitionCaseName;
}

export type Decoder<T> = (value: unknown) => T;

export class DecodeError extends Error {}

export function object(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new DecodeError(`${field} must be an object.`);
  }
  return value as Record<string, unknown>;
}

export function text(value: unknown, field: string): string {
  if (typeof value !== "string" || value.trim() === "") {
    throw new DecodeError(`${field} must be a non-blank string.`);
  }
  return value;
}

export function choice<const T extends string>(
  value: unknown,
  field: string,
  ...allowed: readonly T[]
): T {
  const match = allowed.find((candidate) => candidate === value);
  if (match === undefined) {
    throw new DecodeError(`${field} must be one of ${allowed.join(", ")}.`);
  }
  return match;
}

export function array<T>(
  value: unknown,
  field: string,
  decode: (entry: unknown, index: number) => T,
): T[] {
  if (!Array.isArray(value)) {
    throw new DecodeError(`${field} must be an array.`);
  }
  return Array.from(value, decode);
}

function positiveInteger(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value <= 0) {
    throw new DecodeError(`${field} must be a positive safe integer.`);
  }
  return value;
}

function binding(item: Record<string, unknown>): SessionBinding {
  return {
    sessionId: text(item.sessionId, "sessionId"),
    snapshotId: text(item.snapshotId, "snapshotId"),
    rosterVersion: positiveInteger(item.rosterVersion, "rosterVersion"),
  };
}

function reviewBinding(item: Record<string, unknown>): ReviewBinding {
  return {
    ...binding(item),
    recognitionResultId: text(item.recognitionResultId, "recognitionResultId"),
  };
}

export function readIdentity(value: unknown): SimulatedIdentity {
  const item = object(value, "identity");
  const demoRole: DemoRole = choice(item.demoRole, "demoRole", "teacher", "administrator");
  return {
    id: text(item.id, "identity.id"),
    displayName: text(item.displayName, "displayName"),
    demoRole,
  };
}

export function readSignIn(value: unknown): SignInResult {
  const item = object(value, "sign-in");
  return { identity: readIdentity(item.identity), handle: text(item.handle, "handle") };
}

function readProject(value: unknown): Project {
  const item = object(value, "project");
  return { id: text(item.id, "project.id"), name: text(item.name, "project.name") };
}

function readModule(value: unknown): Module {
  const item = object(value, "module");
  return { ...readProject(item), projectId: text(item.projectId, "projectId") };
}

export function readModuleListing(value: unknown): ModuleListing {
  const item = object(value, "module listing");
  return {
    projects: array(item.projects, "projects", readProject),
    modules: array(item.modules, "modules", readModule),
  };
}

export function readSession(value: unknown): AttendanceSession {
  const item = object(value, "session");
  return {
    ...binding(item),
    moduleId: text(item.moduleId, "moduleId"),
    state: choice(item.state, "state", "draft", "review_required", "finalized"),
  };
}

function readStudent(value: unknown): Student {
  const item = object(value, "student");
  return { id: text(item.id, "student.id"), name: text(item.name, "student.name") };
}

function readRoster(value: unknown): OfficialRosterSnapshot {
  const item = object(value, "roster");
  return {
    id: text(item.id, "roster.id"),
    version: positiveInteger(item.version, "roster.version"),
    moduleId: text(item.moduleId, "moduleId"),
    students: array(item.students, "roster.students", readStudent),
  };
}

export function readSessionRoster(value: unknown): SessionRoster {
  const item = object(value, "session roster");
  const session = readSession(item.session);
  const roster = readRoster(item.roster);
  if (session.moduleId !== roster.moduleId || session.snapshotId !== roster.id ||
      session.rosterVersion !== roster.version || roster.students.length === 0 ||
      new Set(roster.students.map(({ id }) => id)).size !== roster.students.length) {
    throw new DecodeError("The official roster does not match the attendance session.");
  }
  return { session, roster };
}

function readDetection(value: unknown): Detection {
  const item = object(value, "detection");
  const assessment: Assessment = choice(
    item.assessment, "assessment", "reliable", "unknown", "ambiguous", "low_confidence",
  );
  return {
    id: text(item.id, "detection.id"),
    assessment,
    candidateStudentIds: array(item.candidateStudentIds, "candidateStudentIds", (id) => text(id, "candidate ID")),
  };
}

export function readRecognition(value: unknown): RecognitionResult {
  const item = object(value, "recognition result");
  const outcome: RecognitionOutcome = choice(item.outcome, "outcome", "completed", "incomplete", "failed");
  return {
    ...binding(item),
    id: text(item.id, "result.id"),
    outcome,
    detections: array(item.detections, "detections", readDetection),
  };
}

export function readJob(value: unknown): RecognitionJob {
  const item = object(value, "job");
  const id = text(item.id, "job.id");
  const phase = choice(item.phase, "job.phase", "queued", "processing", "complete");
  return phase === "complete" ? { id, phase, result: readRecognition(item.result) } : { id, phase };
}

function readResolution(value: unknown): DetectionResolution {
  const item = object(value, "resolution");
  if (Object.keys(item).some((key) => !["detectionId", "kind", "reason", "studentId"].includes(key))) {
    throw new DecodeError("A detection resolution uses the recognition result of its review.");
  }
  const details = { detectionId: text(item.detectionId, "detectionId"), reason: text(item.reason, "reason") };
  const kind = choice(item.kind, "resolution.kind", "assigned", "excluded");
  if (kind === "assigned") {
    return { ...details, kind, studentId: text(item.studentId, "studentId") };
  }
  if (Object.hasOwn(item, "studentId")) {
    throw new DecodeError("An excluded detection cannot name a student.");
  }
  return { ...details, kind };
}

function readDecision(value: unknown): HumanReviewDecision {
  const item = object(value, "decision");
  const details = { studentId: text(item.studentId, "studentId"), reason: text(item.reason, "reason") };
  const status = choice(item.status, "status", "P", "A");
  if (status === "A") {
    if (item.confirmedIndividually !== true) {
      throw new DecodeError("Each absence must be confirmed individually.");
    }
    return { ...details, status, confirmedIndividually: true };
  }
  return { ...details, status };
}

function readReviewContent(item: Record<string, unknown>): ReviewContent {
  const details = {
    ...reviewBinding(item),
    reason: text(item.reason, "review.reason"),
    resolutions: array(item.resolutions, "resolutions", readResolution),
    decisions: array(item.decisions, "decisions", readDecision),
  };
  const verification = choice(
    item.verification, "verification", "recognition_review", "manual_no_faces",
  );
  if (verification === "manual_no_faces") {
    return { ...details, verification, zeroFacesReason: text(item.zeroFacesReason, "zeroFacesReason") };
  }
  if (Object.hasOwn(item, "zeroFacesReason")) {
    throw new DecodeError("Only a zero-face review can include a manual verification reason.");
  }
  return { ...details, verification };
}

export function readReviewSubmission(value: unknown): ReviewSubmission {
  const item = object(value, "review submission");
  return {
    ...readReviewContent(item),
    expectedRevision: positiveInteger(item.expectedRevision, "expectedRevision"),
  };
}

export function readSavedReview(value: unknown): SavedReview {
  const item = object(value, "saved review");
  const rawReview = object(item.review, "review");
  const review: HumanReview = {
    ...readReviewContent(rawReview),
    reviewerId: text(rawReview.reviewerId, "reviewerId"),
    reviewedAt: text(rawReview.reviewedAt, "reviewedAt"),
  };
  return { revision: positiveInteger(item.revision, "revision"), review };
}

export function readFinalizeRequest(value: unknown): FinalizeRequest {
  const item = object(value, "confirmation");
  return {
    ...reviewBinding(item),
    revision: positiveInteger(item.revision, "revision"),
    reason: text(item.reason, "finalization.reason"),
  };
}

function readDraft(value: unknown): AttendanceDraft {
  const item = object(value, "attendance draft");
  const kind = choice(item.kind, "kind", "undecided", "proposed_presence", "human_decision");
  return kind === "human_decision" ? { kind, decision: readDecision(item.decision) } : { kind };
}

export function readReviewView(value: unknown): ReviewView {
  const item = object(value, "review view");
  return {
    result: readRecognition(item.result),
    revision: positiveInteger(item.revision, "revision"),
    flags: array(item.flags, "flags", (flag) => {
      const raw = object(flag, "flag");
      return {
        detectionId: text(raw.detectionId, "detectionId"),
        reasons: array(raw.reasons, "flag reasons", (reason) =>
          choice(reason, "flag reason", "uncertain_identity", "duplicate_identity", "outside_roster"),
        ),
      };
    }),
    rows: array(item.rows, "rows", (row) => {
      const raw = object(row, "row");
      return { student: readStudent(raw.student), attendance: readDraft(raw.attendance) };
    }),
    savedReview: item.savedReview === null ? null : readSavedReview(item.savedReview),
  };
}

export function readFinalized(value: unknown): FinalizedAttendance {
  const item = object(value, "finalized attendance");
  return {
    ...reviewBinding(item),
    finalizedAt: text(item.finalizedAt, "finalizedAt"),
    rows: array(item.rows, "rows", (row) => {
      const raw = object(row, "row");
      return { student: readStudent(raw.student), status: choice(raw.status, "status", "P", "A") };
    }),
  };
}

export function readAuditEntry(value: unknown): AuditEntry {
  const item = object(value, "audit entry");
  const who = text(item.who, "who");
  const when = text(item.when, "when");
  const subject = text(item.subject, "subject");
  const why = text(item.why, "why");
  const details = { who, when, subject, why };
  const what = choice(
    item.what, "what", "human_review", "identity_resolution", "attendance_decision",
    "no_faces_manual_verification", "session_finalized",
  );
  switch (what) {
    case "human_review":
      return {
        ...details, what,
        before: choice(item.before, "before", "review_required"),
        after: choice(item.after, "after", "review_recorded"),
      };
    case "identity_resolution":
      return {
        ...details, what,
        before: array(item.before, "before", (id) => text(id, "candidate ID")),
        after: item.after === null ? null : text(item.after, "after"),
      };
    case "attendance_decision":
      return {
        ...details, what,
        before: item.before === null ? null : choice(item.before, "before", "P", "A"),
        after: choice(item.after, "after", "P", "A"),
      };
    case "no_faces_manual_verification":
      return {
        ...details, what,
        before: choice(item.before, "before", "no_faces"),
        after: choice(item.after, "after", "manually_verified"),
      };
    case "session_finalized":
      return {
        ...details, what,
        before: choice(item.before, "before", "review_required"),
        after: choice(item.after, "after", "finalized"),
      };
  }
}

export function readApiError(value: unknown): DemoApiError {
  const item = object(value, "API error");
  const code = choice(
    item.code, "error code", "unauthenticated", "forbidden", "invalid_input",
    "review_required", "stale_review", "not_finalized", "unavailable",
  );
  const message = text(item.message, "message");
  if (item.fieldErrors === undefined) {
    return { code, message };
  }
  const fieldErrors = Object.fromEntries(
    Object.entries(object(item.fieldErrors, "fieldErrors"))
      .map(([key, entry]) => [key, text(entry, key)] as const),
  );
  return { code, message, fieldErrors };
}

export function readNull(value: unknown): null {
  if (value !== null) {
    throw new DecodeError("Expected an empty operation result.");
  }
  return value;
}
