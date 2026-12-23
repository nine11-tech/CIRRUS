// REST client for the deployed /api/v1 services (build with VITE_API_MODE=rest).
// Contracts: contracts/http/v1/{auth,students,attendance,recognition}.openapi.json.
import { DecodeError } from "./demo-contract.js";
import type {
  CsvDownload, Decoder, FinalizeRequest, FlagReason, ReviewSubmission, ReviewView, SavedReview, SessionRoster,
} from "./demo-contract.js";
import { contentType, createCanonicalCore, failure, requestDeadlineMs, uploadDeadlineMs } from "./canonical-client.js";
import type { CoreMessages, Transport } from "./canonical-client.js";
import { defaultRestConfig } from "./rest-config.js";
import {
  attendanceSessionsPath, exportFilename, readCurrentReview, readAttendanceSession, readExportCsv, readFinalization, readKeystoneToken,
  readReconciliation, readRecognitionResult, readReviewReceipt, recognitionResultsPath, rosterSnapshotsPath,
} from "./rest-contract.js";
import type { RestSession } from "./rest-contract.js";
import { isContractId, readSnapshot } from "./teacher-setup-contract.js";
import type {
  AttendanceSession, DemoApiErrorCode, DemoApiResponse, FinalizedAttendance, HumanReview,
  OfficialRosterSnapshot, RecognitionResult,
} from "./types.js";

export interface RestConfig {
  /** Base for every CIRRUS service; the contracts' servers are /api/v1/<service>. */
  readonly apiBase: string;
  /** Keystone identity v3 base, reverse-proxied on the same origin. */
  readonly keystoneBase: string;
  readonly userDomain: string;
}

export interface KeystonePassword {
  readonly username: string;
  readonly password: string;
  readonly projectId: string;
}

const canonicalBase = "/api/v1";

const restMessages: CoreMessages = {
  unavailable: "The CIRRUS API is unavailable. Try again.",
  invalid: "The CIRRUS API returned an invalid response.",
  unexpected: "The CIRRUS API returned an unexpected response.",
};

const timedOut = (error: unknown) =>
  error instanceof DOMException && ["TimeoutError", "AbortError"].includes(error.name);

function lost(error: unknown): DemoApiResponse<never> {
  return failure("unavailable", timedOut(error)
    ? "The attendance request timed out. Try again."
    : "The attendance service could not be reached. Try again.");
}

class CallFailure extends Error {
  constructor(readonly response: DemoApiResponse<never>) {
    super("REST call failed");
  }
}

function unwrap<T>(response: DemoApiResponse<T>): T {
  if (!response.ok) throw new CallFailure(response);
  return response.data;
}

interface Call<T> {
  readonly method: "GET" | "POST" | "PUT";
  readonly path: string;
  readonly status: number;
  readonly decode: Decoder<T>;
  readonly body?: object;
  readonly mutation?: boolean;
  /** Caller-owned key for one logical action whose body may legitimately repeat (createSession). */
  readonly idempotencyKey?: string;
  /** Pass the raw Response to decode (non-JSON success bodies such as text/csv). */
  readonly raw?: boolean;
  /** Error code reported for 409/412 (stale revision or state). */
  readonly conflict?: DemoApiErrorCode;
  /** Message for a 409 conflict when the generic stale-revision text would mislead. */
  readonly conflictMessage?: string;
}

function reviewBody(input: ReviewSubmission) {
  return {
    expected_revision: input.expectedRevision,
    snapshot_id: input.snapshotId,
    roster_version: input.rosterVersion,
    recognition_result_id: input.recognitionResultId,
    decisions: input.decisions.map(({ studentId, status, reason }) => ({ student_id: studentId, status, reason })),
    resolutions: input.resolutions.map((resolution) => ({
      detection_id: resolution.detectionId,
      student_id: resolution.kind === "assigned" ? resolution.studentId : null,
      reason: resolution.reason,
    })),
    ...(input.verification === "manual_no_faces" ? { no_faces_reason: input.zeroFacesReason } : {}),
    reason: input.reason,
  };
}

function flagReasons(result: RecognitionResult, rosterIds: ReadonlySet<string>) {
  const counts = new Map<string, number>();
  for (const { candidateStudentIds: [candidate], candidateStudentIds } of result.detections) {
    if (candidateStudentIds.length === 1) counts.set(candidate, (counts.get(candidate) ?? 0) + 1);
  }
  return new Map(result.detections.map((detection): [string, FlagReason[]] => {
    const candidates = detection.candidateStudentIds;
    const reasons: FlagReason[] = [];
    if (detection.assessment !== "reliable" || candidates.length !== 1) reasons.push("uncertain_identity");
    if (candidates.some((id) => !rosterIds.has(id))) reasons.push("outside_roster");
    if (candidates.length === 1 && (counts.get(candidates[0]) ?? 0) > 1) reasons.push("duplicate_identity");
    return [detection.id, reasons.length ? reasons : ["uncertain_identity"]];
  }));
}

export function createRestClient(
  config: RestConfig = defaultRestConfig,
  send: Transport = (path, options) => fetch(path, options),
) {
  // Bound every REST fetch, including Keystone and response body reads. Preserve
  // caller cancellation; the photo upload gets the longer deadline, job polls a shorter one.
  const transport: Transport = (path, options) => {
    const deadline = AbortSignal.timeout(options.body instanceof FormData ? uploadDeadlineMs : requestDeadlineMs);
    const signal = options.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
    return send(path, { ...options, signal });
  };
  let bearer: string | null = null;
  // The contract has no session listing: remember sessions this tab created or opened.
  const knownSessions = new Map<string, string>();
  const snapshots = new Map<string, OfficialRosterSnapshot>();
  const reviewed = new Map<string, SavedReview>();
  // One Idempotency-Key per logical mutation: a retry or re-click with the same operation and
  // body reuses it, so a lost response is replayed by the service instead of rejected as stale.
  const mutationKeys = new Map<string, string>();
  // createSession attempts by caller key. The body is fixed by the first roster read: a retry
  // after a lost response must be identical, or Attendance refuses the key with 409.
  const sessionAttempts = new Map<string, { readonly module_id: string; readonly snapshot_id: string; readonly roster_version: number }>();

  function keyFor(spec: Call<unknown>): string | undefined {
    if (!spec.mutation) return undefined;
    if (spec.idempotencyKey !== undefined) return spec.idempotencyKey;
    const action = `${spec.method} ${spec.path} ${JSON.stringify(spec.body ?? null)}`;
    let key = mutationKeys.get(action);
    if (key === undefined) {
      key = globalThis.crypto.randomUUID();
      mutationKeys.set(action, key);
    }
    return key;
  }

  const rebased: Transport = (path, options) => transport(
    path.startsWith(`${canonicalBase}/`) ? config.apiBase + path.slice(canonicalBase.length) : path, options,
  );
  const { request, setupRead, methods } = createCanonicalCore(rebased, () => bearer, restMessages);

  async function call<T>(spec: Call<T>, signal?: AbortSignal): Promise<DemoApiResponse<T>> {
    const correlation = globalThis.crypto.randomUUID();
    let response: Response;
    try {
      response = await request(spec.method, spec.path, {
        body: spec.body, correlation, signal,
        idempotencyKey: keyFor(spec),
      });
    } catch (error) {
      return lost(error);
    }
    if (response.status === 401) {
      bearer = null;
      return failure("unauthenticated", "Sign in again to continue.");
    }
    if (response.status === 403) return failure("forbidden", "You do not have access to this attendance operation.");
    if (response.status >= 500 || response.status === 429) {
      return failure("unavailable", "The attendance service is unavailable. Try again.");
    }
    try {
      if (response.headers.get("X-Correlation-ID") !== correlation) {
        throw new DecodeError("Correlation mismatch.");
      }
      if (response.status === spec.status) {
        if (spec.raw) return { ok: true, data: spec.decode(response) };
        if (contentType(response) !== "application/json") throw new DecodeError("Expected JSON.");
        return { ok: true, data: spec.decode(await response.json()) };
      }
      if (contentType(response) !== "application/json") throw new DecodeError("Expected a JSON error.");
      const error: unknown = await response.json();
      const code = typeof error === "object" && error !== null && "correlation_id" in error &&
        error.correlation_id === correlation && "code" in error ? error.code : undefined;
      if (response.status === 404 && code === "not_found") {
        return failure("not_found", "The attendance record is unavailable.");
      }
      if ((response.status === 409 && code === "conflict") ||
          (response.status === 412 && code === "precondition_failed")) {
        return failure(spec.conflict ?? "invalid_input", (response.status === 409 && spec.conflictMessage) ||
          "The session changed since it was loaded. Open the current review to continue.");
      }
      if ((response.status === 400 || response.status === 422) && code === "validation_error") {
        return failure("invalid_input", "The attendance service rejected this request.");
      }
    } catch (error) {
      if (timedOut(error)) return lost(error);
      return failure("invalid_response", "The attendance service returned an invalid response.");
    }
    return failure("invalid_response", "The attendance service returned an unexpected response.");
  }

  const sessionPath = (sessionId: string) => `${attendanceSessionsPath}/${encodeURIComponent(sessionId)}`;

  async function session(sessionId: string, expected: Parameters<typeof readAttendanceSession>[1] = {}) {
    if (!isContractId(sessionId)) throw new CallFailure(failure("invalid_input", "Invalid session ID."));
    const result = unwrap(await call({
      method: "GET", path: sessionPath(sessionId), status: 200,
      decode: (value) => readAttendanceSession(value, { ...expected, sessionId }),
    }));
    knownSessions.set(result.sessionId, result.moduleId);
    return result;
  }

  async function snapshot(current: AttendanceSession): Promise<OfficialRosterSnapshot> {
    const cached = snapshots.get(current.snapshotId);
    if (cached) return cached;
    // getRosterSnapshot through the setup read, so 401/403/404 match the current-roster screen.
    const roster = unwrap(await setupRead(`${rosterSnapshotsPath}/${encodeURIComponent(current.snapshotId)}`,
      (value): OfficialRosterSnapshot => {
        const read = readSnapshot(value, current.moduleId);
        if (read.id !== current.snapshotId || read.version !== current.rosterVersion) {
          throw new DecodeError("Roster snapshot does not match the session binding.");
        }
        return { id: read.id, version: read.version, moduleId: read.moduleId, students: read.students };
      }));
    snapshots.set(roster.id, roster);
    return roster;
  }

  async function guarded<T>(action: () => Promise<T>): Promise<DemoApiResponse<T>> {
    try {
      return { ok: true, data: await action() };
    } catch (reason) {
      if (reason instanceof CallFailure) return reason.response;
      if (reason instanceof DecodeError) {
        return failure("invalid_response", "The attendance service returned inconsistent data.");
      }
      return failure("unavailable", "The attendance service could not be reached. Try again.");
    }
  }

  function clearReviewState() {
    knownSessions.clear();
    mutationKeys.clear();
    sessionAttempts.clear();
    snapshots.clear();
    reviewed.clear();
  }

  return {
    mode: "rest" as const,
    clearReviewState,

    clearSession() {
      bearer = null;
      clearReviewState();
    },

    async signInWithPassword({ username, password, projectId }: KeystonePassword): Promise<DemoApiResponse<null>> {
      bearer = null;
      let response: Response;
      try {
        response = await transport(`${config.keystoneBase}/auth/tokens`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auth: {
            identity: { methods: ["password"], password: { user: {
              name: username, domain: { name: config.userDomain }, password,
            } } },
            scope: { project: { id: projectId } },
          } }),
          credentials: "omit", redirect: "error", cache: "no-store",
        });
      } catch {
        return failure("unavailable", "Keystone could not be reached. Try again.");
      }
      if (response.status === 401) return failure("unauthenticated", "Keystone did not accept these credentials.");
      if (response.status >= 500 || response.status === 429) {
        return failure("unavailable", "Keystone is unavailable. Try again.");
      }
      try {
        bearer = readKeystoneToken(response);
        return { ok: true, data: null };
      } catch {
        return failure("invalid_input", "Keystone did not issue a project-scoped token for these credentials.");
      }
    },

    async signOut(): Promise<DemoApiResponse<null>> {
      const current = bearer;
      bearer = null;
      clearReviewState();
      if (current === null) return { ok: true, data: null };
      try {
        const response = await transport(`${config.keystoneBase}/auth/tokens`, {
          method: "DELETE", headers: { "X-Auth-Token": current, "X-Subject-Token": current },
          credentials: "omit", redirect: "error", cache: "no-store",
        });
        if (response.status === 204) return { ok: true, data: null };
      } catch {
        // A timeout or lost response cannot confirm server-side revocation.
      }
      return failure("unavailable", "Signed out locally. Server token revocation could not be confirmed. The token may remain valid until it expires.");
    },

    me: methods.me,
    authorizedModules: methods.authorizedModules,
    currentOfficialRoster: methods.currentOfficialRoster,
    uploadPhoto: methods.uploadPhoto,
    discoverPhotoJob: methods.discoverPhotoJob,
    readPhotoJob: methods.readPhotoJob,

    /**
     * createAttendanceSession bound to the module's current official roster. One key is one
     * attempt: repeating it resends the same body without reading the roster again. A new
     * choice, or the latest roster, needs a new key.
     */
    createSession: (moduleId: string, idempotencyKey: string = globalThis.crypto.randomUUID()) => guarded(async () => {
      let body = sessionAttempts.get(idempotencyKey);
      if (body === undefined) {
        const roster = unwrap(await methods.currentOfficialRoster(moduleId));
        // A concurrent call with this key may have fixed the body first.
        body = sessionAttempts.get(idempotencyKey) ??
          { module_id: moduleId, snapshot_id: roster.id, roster_version: roster.version };
        sessionAttempts.set(idempotencyKey, body);
      }
      if (body.module_id !== moduleId) {
        throw new CallFailure(failure("invalid_input", "This request belongs to another module. Start a new session."));
      }
      const { snapshot_id: snapshotId, roster_version: rosterVersion } = body;
      const created = unwrap(await call({
        method: "POST", path: attendanceSessionsPath, status: 201, mutation: true, idempotencyKey,
        body,
        decode: (value) => readAttendanceSession(value, { moduleId, snapshotId, rosterVersion }),
      }));
      knownSessions.set(created.sessionId, moduleId);
      return created;
    }),

    sessions: (moduleId: string) => guarded(async () => {
      const ids = [...knownSessions].filter(([, module]) => module === moduleId).map(([id]) => id);
      const result: RestSession[] = [];
      for (const id of ids) result.push(await session(id, { moduleId }));
      return result;
    }),

    roster: (sessionId: string) => guarded(async (): Promise<SessionRoster> => {
      const current = await session(sessionId);
      return { session: current, roster: await snapshot(current) };
    }),

    /** Reconcile once with the completed result, then build the human review view. */
    review: (sessionId: string, resultId?: string) => guarded(async (): Promise<ReviewView> => {
      let current = await session(sessionId);
      if (current.state === "draft") {
        if (resultId === undefined) throw new CallFailure(failure("invalid_input", "Upload a classroom photo first."));
        current = unwrap(await call({
          method: "POST", path: `${sessionPath(sessionId)}/reconciliations`, status: 200, mutation: true,
          body: { recognition_result_id: resultId, expected_revision: current.revision },
          conflict: "stale_review",
          // Attendance returns 409 when the result's photo is no longer selected, and for other conflicts.
          // This tab cannot select a photo stored elsewhere; it can choose another or reopen the session.
          conflictMessage: "This photo result can no longer be used. If a newer photo was uploaded, continue " +
            "with that one where it was uploaded, or choose another photo here. Otherwise, reopen the session " +
            "from the module list.",
          decode: (value) => readAttendanceSession(value, current),
        }));
      }
      const bound = current;
      if (bound.state === "finalized" || bound.state === "draft") {
        throw new CallFailure(failure("invalid_input", "This session is unavailable for review."));
      }
      const complete = bound.state === "reviewed";
      const response = await call({
        method: "GET", path: `${sessionPath(sessionId)}/review`, status: 200,
        decode: (value) => {
          const stale = !complete && value && typeof value === "object" && "state" in value && value.state === "stale";
          const state = complete ? "reviewed" : stale ? "stale" : "draft";
          return { state, saved: readCurrentReview(value, bound, state) } as const;
        },
      });
      // Only this operation defines 404 as no saved work.
      const latest = !response.ok && response.error.code === "not_found" && !complete
        ? null : unwrap(response);
      const savedReview = latest?.state === "stale" ? null : latest?.saved ?? null;
      const saved = savedReview?.review;
      // Attendance only serves reconciliation while review_required. A complete review
      // already contains one resolution for every recorded flag.
      const reconciliation = complete ? null : unwrap(await call({
        method: "GET", path: `${sessionPath(sessionId)}/reconciliation`, status: 200,
        conflict: "stale_review", decode: (value) => readReconciliation(value, bound),
      }));
      const recognitionResultId = reconciliation?.recognitionResultId ?? saved?.recognitionResultId;
      if (!recognitionResultId || (resultId !== undefined && recognitionResultId !== resultId) ||
          (saved && saved.recognitionResultId !== recognitionResultId) ||
          (reconciliation && reconciliation.revision !== bound.revision)) {
        throw new CallFailure(failure("stale_review", "The completed photo result is no longer current."));
      }
      const result = unwrap(await call({
        method: "GET", status: 200,
        path: `${recognitionResultsPath}/${encodeURIComponent(recognitionResultId)}`,
        decode: (value) => readRecognitionResult(value, { ...bound, resultId: recognitionResultId }),
      }));
      const roster = await snapshot(bound);
      const proposed = new Map(reconciliation?.rows.map(({ studentId, proposed: status }) => [studentId, status]));
      if (reconciliation && (proposed.size !== roster.students.length || roster.students.some(({ id }) => !proposed.has(id)))) {
        throw new DecodeError("Reconciliation rows do not match the official roster.");
      }
      const detectionIds = new Set(result.detections.map(({ id }) => id));
      const flagged = reconciliation?.flaggedDetectionIds ?? saved?.resolutions.map((r) => r.detectionId) ?? [];
      const students = new Set(roster.students.map(({ id }) => id));
      if (result.outcome !== "completed" || flagged.some((id) => !detectionIds.has(id)) ||
          saved?.decisions.some((d) => !students.has(d.studentId)) ||
          saved?.resolutions.some((r) => !flagged.includes(r.detectionId) ||
            (r.kind === "assigned" && !students.has(r.studentId))) ||
          (complete && saved?.decisions.length !== students.size) ||
          (saved?.zeroFacesReason && detectionIds.size > 0)) {
        throw new DecodeError("Review does not match the roster and recognition result.");
      }
      if (complete && savedReview) reviewed.set(sessionId, savedReview);
      else reviewed.delete(sessionId);
      const reasons = flagReasons(result, students);
      return {
        result, revision: bound.revision,
        flags: flagged.map((detectionId) => ({ detectionId, reasons: reasons.get(detectionId)! })),
        rows: roster.students.map((student) => ({
          student,
          attendance: proposed.get(student.id) === "P" ? { kind: "proposed_presence" } : { kind: "undecided" },
        })),
        savedReview, savedState: latest?.state,
      };
    }),

    saveDraft: (sessionId: string, input: ReviewSubmission) => guarded(async () => {
      const saved = unwrap(await call({
        method: "PUT", path: `${sessionPath(sessionId)}/review-draft`, status: 200, mutation: true,
        conflict: "stale_review", body: reviewBody(input),
        decode: (value) => readCurrentReview(value, { ...input, sessionId, revision: input.expectedRevision + 1 }, "draft"),
      }));
      if (saved.review.recognitionResultId !== input.recognitionResultId) throw new DecodeError("Unexpected result.");
      reviewed.delete(sessionId);
      return saved;
    }),

    /** reviewAttendance: records the complete human review (state "reviewed"). */
    saveReview: (sessionId: string, input: ReviewSubmission) => guarded(async (): Promise<SavedReview> => {
      const receipt = unwrap(await call({
        method: "POST", path: `${sessionPath(sessionId)}/reviews`, status: 201, mutation: true,
        conflict: "stale_review",
        body: reviewBody(input),
        decode: (value) => readReviewReceipt(value, sessionId),
      }));
      if (receipt.revision !== input.expectedRevision + 1) throw new DecodeError("Unexpected review revision.");
      const { expectedRevision: _expected, ...content } = input;
      const review = { ...content, reviewerId: receipt.reviewerId, reviewedAt: receipt.reviewedAt } as HumanReview;
      const saved = { revision: receipt.revision, review, reviewId: receipt.reviewId };
      reviewed.set(sessionId, saved);
      return saved;
    }),

    /** finalizeAttendance with the recorded review_id. */
    finalize: (sessionId: string, input: FinalizeRequest) => guarded(async (): Promise<FinalizedAttendance> => {
      const saved = reviewed.get(sessionId);
      const review = saved?.review;
      if (!review || !input.reviewId || saved?.reviewId !== input.reviewId || saved.revision !== input.revision ||
          input.sessionId !== sessionId || review.snapshotId !== input.snapshotId ||
          review.rosterVersion !== input.rosterVersion || review.recognitionResultId !== input.recognitionResultId) {
        throw new CallFailure(failure("review_required", "Record the human review before finalizing."));
      }
      const finalization = unwrap(await call({
        method: "POST", path: `${sessionPath(sessionId)}/finalizations`, status: 201, mutation: true,
        conflict: "stale_review",
        body: { review_id: input.reviewId, expected_revision: input.revision, reason: input.reason },
        decode: (value) => readFinalization(value, { ...input, reviewId: input.reviewId }),
      }));
      const roster = snapshots.get(input.snapshotId);
      if (!roster) throw new DecodeError("The bound roster snapshot is not loaded.");
      const status = new Map(review.decisions.map(({ studentId, status: value }) => [studentId, value]));
      return {
        sessionId, snapshotId: input.snapshotId, rosterVersion: input.rosterVersion,
        recognitionResultId: input.recognitionResultId, finalizedAt: finalization.finalizedAt,
        rows: roster.students.map((student) => {
          const value = status.get(student.id);
          if (value === undefined) throw new DecodeError("Finalized review is missing a student.");
          return { student, status: value };
        }),
      };
    }),

    /** exportAttendance (text/csv, no-store). */
    exportCsv: (sessionId: string) => guarded(async (): Promise<CsvDownload> => {
      const current = await session(sessionId);
      if (current.state !== "finalized") {
        throw new CallFailure(failure("not_finalized", "Attendance must be finalized before export."));
      }
      const roster = await snapshot(current);
      const response = unwrap(await call({
        method: "GET", path: `${sessionPath(sessionId)}/export`, status: 200, raw: true,
        decode: (value) => value as Response,
      }));
      if (contentType(response) !== "text/csv" || response.headers.get("Cache-Control") !== "no-store") {
        throw new DecodeError("Unexpected export headers.");
      }
      const csv = await response.text();
      const final = unwrap(await call({
        method: "GET", path: `${sessionPath(sessionId)}/review`, status: 200,
        decode: (value) => readCurrentReview(value, current, "finalized"),
      }));
      const body = readExportCsv(csv, roster.students, final.review.decisions);
      return { filename: exportFilename(response.headers.get("Content-Disposition")), bytes: new TextEncoder().encode(body) };
    }),
  };
}

export type RestClient = ReturnType<typeof createRestClient>;
