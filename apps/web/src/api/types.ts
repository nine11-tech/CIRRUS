// Local S01-12 demo models. Production contracts are defined separately.

export type DemoRole = "teacher" | "administrator";

export interface SimulatedIdentity {
  readonly id: string;
  readonly displayName: string;
  readonly demoRole: DemoRole;
}

export type DemoOperation =
  | "module.read"
  | "session.read"
  | "roster.read"
  | "recognition.submit"
  | "recognition.read"
  | "attendance.upload"
  | "attendance.review"
  | "attendance.finalize"
  | "attendance.export"
  | "audit.read";

export interface OperationGrant {
  readonly subjectId: string;
  readonly projectId: string;
  readonly moduleId: string;
  readonly operation: DemoOperation;
}

export interface Project {
  readonly id: string;
  readonly name: string;
}

export interface Module {
  readonly id: string;
  readonly projectId: string;
  readonly name: string;
}

export interface Student {
  readonly id: string;
  readonly name: string;
}

export interface OfficialRosterSnapshot {
  readonly id: string;
  readonly version: number;
  readonly moduleId: string;
  readonly students: readonly Student[];
}

export interface SessionBinding {
  readonly sessionId: string;
  readonly snapshotId: string;
  readonly rosterVersion: number;
}

// "reviewed" exists only in the Attendance v1 REST contract; the demo never returns it.
export type AttendanceSessionState = "draft" | "review_required" | "reviewed" | "finalized";

export interface AttendanceSession extends SessionBinding {
  readonly moduleId: string;
  readonly state: AttendanceSessionState;
}

export type RecognitionOutcome = "completed" | "incomplete" | "failed";
export type Assessment = "reliable" | "unknown" | "ambiguous" | "low_confidence";

export interface Detection {
  readonly id: string;
  readonly assessment: Assessment;
  readonly candidateStudentIds: readonly string[];
}

export interface RecognitionResult extends SessionBinding {
  readonly id: string;
  readonly outcome: RecognitionOutcome;
  readonly detections: readonly Detection[];
}

interface ResolutionDetails {
  readonly detectionId: string;
  readonly reason: string;
}

export type DetectionResolution = ResolutionDetails & (
  | { readonly kind: "assigned"; readonly studentId: string }
  | { readonly kind: "excluded"; readonly studentId?: never }
);

export type AttendanceStatus = "P" | "A";

interface DecisionDetails {
  readonly studentId: string;
  readonly reason: string;
}

export type HumanReviewDecision = DecisionDetails & (
  | { readonly status: "P" }
  | { readonly status: "A"; readonly confirmedIndividually: true }
);

export type AttendanceDraft =
  | { readonly kind: "undecided" }
  | { readonly kind: "proposed_presence" }
  | { readonly kind: "human_decision"; readonly decision: HumanReviewDecision };

export interface ReviewBinding extends SessionBinding {
  readonly recognitionResultId: string;
}

interface ReviewDetails extends ReviewBinding {
  readonly reviewerId: string;
  readonly reviewedAt: string;
  readonly reason: string;
  readonly resolutions: readonly DetectionResolution[];
  readonly decisions: readonly HumanReviewDecision[];
}

export type HumanReview = ReviewDetails & (
  | { readonly verification: "recognition_review"; readonly zeroFacesReason?: never }
  | { readonly verification: "manual_no_faces"; readonly zeroFacesReason: string }
);

interface AuditDetails {
  readonly who: string;
  readonly when: string;
  readonly subject: string;
  readonly why: string;
}

export type AuditEntry = AuditDetails & (
  | {
      readonly what: "human_review";
      readonly before: "review_required";
      readonly after: "review_recorded";
    }
  | {
      readonly what: "identity_resolution";
      readonly before: readonly string[];
      readonly after: string | null;
    }
  | {
      readonly what: "attendance_decision";
      readonly before: AttendanceStatus | null;
      readonly after: AttendanceStatus;
    }
  | {
      readonly what: "no_faces_manual_verification";
      readonly before: "no_faces";
      readonly after: "manually_verified";
    }
  | {
      readonly what: "session_finalized";
      readonly before: "review_required";
      readonly after: "finalized";
    }
);

export interface FinalizedAttendanceRow {
  readonly student: Student;
  readonly status: AttendanceStatus;
}

export interface FinalizedAttendance extends ReviewBinding {
  readonly finalizedAt: string;
  readonly rows: readonly FinalizedAttendanceRow[];
}

export type DemoApiErrorCode =
  | "unauthenticated"
  | "forbidden"
  | "invalid_input"
  | "not_found"
  | "invalid_response"
  | "review_required"
  | "stale_review"
  | "not_finalized"
  | "unavailable";

export interface DemoApiError {
  readonly code: DemoApiErrorCode;
  readonly message: string;
  readonly fieldErrors?: Readonly<Record<string, string>>;
}

export type DemoApiResponse<T> =
  | { readonly ok: true; readonly data: T }
  | { readonly ok: false; readonly error: DemoApiError };
