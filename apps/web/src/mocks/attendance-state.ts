import {
  DecodeError, readFinalizeRequest, readReviewSubmission, text,
} from "../api/demo-contract.js";
import type { FinalizeRequest, RecognitionJob, SavedReview } from "../api/demo-contract.js";
import type { PhotoJob, PhotoReceipt } from "../api/photo-contract.js";
import type { CurrentOfficialRoster } from "../api/teacher-setup-contract.js";
import type {
  AttendanceSession, DemoOperation, Module, OperationGrant, Project, RecognitionResult,
  SimulatedIdentity,
} from "../api/types.js";
import {
  assembleFinalization, checkReview, checkReviewBinding, DemoFailure, makeReviewView,
  reconcileRecognition, sameReviewBinding, serializeAttendance, validateRecognition,
} from "./attendance-rules.js";
import { exampleOfficialRoster, loadSyntheticFixtures } from "./fixtures.js";
import type { StoredRecognitionCaseName } from "./fixtures.js";

interface StateOptions {
  readonly photoCase?: StoredRecognitionCaseName;
  readonly clock?: () => string;
  readonly issueHandle?: () => string;
  readonly currentRoster?: CurrentOfficialRoster | null;
}

const identities: readonly SimulatedIdentity[] = [
  { id: "synthetic-reviewer", displayName: "Synthetic teacher", demoRole: "teacher" },
  { id: "synthetic-review-only", displayName: "Synthetic teacher · review only", demoRole: "teacher" },
  { id: "synthetic-auditor", displayName: "Synthetic administrator", demoRole: "administrator" },
  { id: "synthetic-unassigned", displayName: "Synthetic teacher · unassigned", demoRole: "teacher" },
];

const rosterRead: readonly DemoOperation[] = ["module.read", "session.read", "roster.read"];
const reviewOnly: readonly DemoOperation[] = [...rosterRead, "recognition.read", "attendance.review"];
const teacherGrants: readonly DemoOperation[] = [
  ...reviewOnly, "recognition.submit", "attendance.upload", "attendance.finalize", "attendance.export",
];

export function createAttendanceState({
  photoCase = "reviewed-example",
  clock = () => "2026-01-01T10:00:00Z",
  issueHandle = () => globalThis.crypto.randomUUID(),
  currentRoster,
}: StateOptions = {}) {
  let fixtures = loadSyntheticFixtures();
  const project: Project = { id: "synthetic-project", name: "Synthetic project" };
  const module: Module = { id: fixtures.roster.moduleId, projectId: project.id, name: "Synthetic module" };

  const otherProjectModule: Module = {
    id: "synthetic-cross-project-module", projectId: "synthetic-other-project", name: "Synthetic cross-project module",
  };
  const modules = [module, otherProjectModule];

  function grantsFor(
    subjectId: string, operations: readonly DemoOperation[], target = module,
  ): OperationGrant[] {
    return operations.map((operation) => ({
      subjectId, projectId: target.projectId, moduleId: target.id, operation,
    }));
  }

  const grants = [
    ...grantsFor("synthetic-reviewer", teacherGrants),
    ...grantsFor("synthetic-reviewer", rosterRead, otherProjectModule),
    ...grantsFor("synthetic-review-only", reviewOnly),
    ...grantsFor("synthetic-auditor", [...rosterRead, "audit.read"]),
  ];

  const handles = new Map<string, SimulatedIdentity>();
  const issuedHandles = new Set<string>();
  const published = new Map<string, RecognitionResult>();
  let reconciliation: ReturnType<typeof reconcileRecognition> | null = null;
  let review: SavedReview | null = null;
  let finalized: (ReturnType<typeof assembleFinalization> & {
    readonly confirmation: FinalizeRequest;
  }) | null = null;
  let job: { readonly status: RecognitionJob; readonly source: RecognitionResult } | null = null;
  const photos = new Map<string, {
    receipt: PhotoReceipt;
    job: PhotoJob | null;
    fingerprint: string;
    discovered: boolean;
  }>();
  const uploads = new Map<string, string>();
  let activePhotoId: string | null = null;
  let nextPhoto = 0;
  let nextJob = 0;
  let revision = 1;

  function actor(handle: string | null): SimulatedIdentity {
    const identity = handle === null ? undefined : handles.get(handle);
    if (!identity) {
      throw new DemoFailure("unauthenticated", "Sign in with a current demo identity.", 401);
    }
    return identity;
  }

  function hasGrant(identity: SimulatedIdentity, operation: DemoOperation, target: Module): boolean {
    return target.projectId === project.id && grants.some((grant) =>
      grant.subjectId === identity.id && grant.projectId === target.projectId &&
      grant.moduleId === target.id && grant.operation === operation,
    );
  }

  function forbidden(): never {
    throw new DemoFailure("forbidden", "The requested operation is outside your demo permissions.", 403);
  }

  function requireSession(handle: string | null, sessionId: string, operation: DemoOperation) {
    const identity = actor(handle);
    const { session, roster } = fixtures;
    if (sessionId !== session.sessionId || session.moduleId !== roster.moduleId ||
        session.snapshotId !== roster.id || session.rosterVersion !== roster.version ||
        !hasGrant(identity, operation, module)) {
      forbidden();
    }
    return identity;
  }

  function requireOpenSession() {
    if (finalized) {
      throw new DemoFailure("invalid_input", "Finalized attendance is read-only.", 409);
    }
  }

  function sessionSummary(): AttendanceSession {
    return {
      ...fixtures.session,
      state: finalized ? "finalized" : reconciliation?.result.outcome === "completed" ? "review_required" : "draft",
    };
  }

  function recognitionPending(): boolean {
    const photo = activePhotoId === null ? undefined : photos.get(activePhotoId);
    return (job !== null && job.status.phase !== "complete") || (photo !== undefined && !photo.job?.result_id);
  }

  function currentReconciliation() {
    if (!reconciliation) {
      throw new DemoFailure("review_required", "Recognition has not produced a result.", 409);
    }
    return reconciliation;
  }

  function currentJob(jobId: string) {
    if (!job || job.status.id !== jobId) {
      throw new DemoFailure("invalid_input", "The requested recognition job is unavailable.", 404);
    }
    return job;
  }

  // The application can submit only an existing fixture case. This boundary
  // also lets local tests exercise malformed or replacement results.
  function receiveRecognition(input: unknown): void {
    const next = validateRecognition(input, fixtures.session);
    const previous = published.get(next.id);
    if (previous) {
      if (JSON.stringify(next) !== JSON.stringify(previous)) {
        throw new DecodeError("Recognition event ID was reused with different content.");
      }
      return;
    }
    requireOpenSession();
    reconciliation = reconcileRecognition(fixtures.roster, next);
    published.set(next.id, next);
    review = null;
    revision++;
  }

  return {
    identities: () => structuredClone(identities),

    signIn(identityId: string) {
      const identity = identities.find(({ id }) => id === identityId);
      if (!identity) {
        throw new DecodeError("Select a predefined synthetic identity.");
      }
      const handle = text(issueHandle(), "demo handle");
      if (issuedHandles.has(handle)) {
        throw new DemoFailure("unavailable", "Could not issue a fresh demo session.", 503);
      }
      issuedHandles.add(handle);
      handles.set(handle, identity);
      return { identity: { ...identity }, handle };
    },

    signOut(handle: string | null) {
      actor(handle);
      if (handle !== null) {
        handles.delete(handle);
      }
      return null;
    },

    scopedIdentity(handle: string | null) {
      const identity = actor(handle);
      return {
        subject_id: identity.id,
        project_id: project.id,
        roles: [identity.demoRole === "administrator" ? "admin" : "teacher"],
        module_ids: modules.filter((target) => grants.some((grant) =>
          grant.subjectId === identity.id && grant.projectId === project.id &&
          grant.moduleId === target.id && target.projectId === project.id,
        )).map(({ id }) => id),
      };
    },

    authorizedModules(handle: string | null) {
      const identity = actor(handle);
      return { items: modules.filter((target) => hasGrant(identity, "module.read", target))
        .map(({ id, name }) => ({ module_id: id, module_name: name })) };
    },

    currentOfficialRoster(handle: string | null, moduleId: string) {
      const identity = actor(handle);
      const target = modules.find(({ id }) => id === moduleId);
      if (!target || !hasGrant(identity, "roster.read", target)) forbidden();

      const roster = currentRoster === undefined ? exampleOfficialRoster(fixtures.roster) : currentRoster;
      if (!roster || roster.moduleId !== target.id) {
        throw new DemoFailure("not_found", "The current roster is unavailable.", 404);
      }
      return {
        module_id: roster.moduleId,
        snapshot_id: roster.id,
        roster_version: roster.version,
        source_id: roster.sourceId,
        captured_at: roster.capturedAt,
        students: roster.students.map(({ id, name }) => ({ student_id: id, student_name: name })),
        official: true,
        current: true,
      };
    },

    modules(handle: string | null) {
      const identity = actor(handle);
      return hasGrant(identity, "module.read", module)
        ? { projects: [{ ...project }], modules: [{ ...module }] }
        : { projects: [], modules: [] };
    },

    sessions(handle: string | null, moduleId: string) {
      const identity = actor(handle);
      if (moduleId !== module.id || !hasGrant(identity, "session.read", module)) {
        forbidden();
      }
      return [sessionSummary()];
    },

    roster(handle: string | null, sessionId: string) {
      requireSession(handle, sessionId, "session.read");
      requireSession(handle, sessionId, "roster.read");
      return { session: sessionSummary(), roster: structuredClone(fixtures.roster) };
    },

    authorizePhotoUpload(handle: string | null, sessionId: string) {
      requireSession(handle, sessionId, "attendance.upload");
    },

    storePhoto(handle: string | null, sessionId: string, key: string, correlation: string, fingerprint: string) {
      const identity = requireSession(handle, sessionId, "attendance.upload");
      const scopedKey = `${identity.id}:${sessionId}:${key}`;
      const priorId = uploads.get(scopedKey);
      const prior = priorId === undefined ? undefined : photos.get(priorId);
      if (prior) {
        if (prior.fingerprint !== fingerprint) {
          throw new DemoFailure("invalid_input", "The upload key is already in use.", 409);
        }
        return prior.receipt;
      }
      requireOpenSession();
      if (recognitionPending()) {
        throw new DemoFailure("invalid_input", "A recognition job is already pending.", 409);
      }
      if (photos.size >= 1000) throw new DemoFailure("invalid_input", "The session photo limit has been reached.", 409);
      const photoId = `demo-photo-${++nextPhoto}`;
      const receipt: PhotoReceipt = { photo_id: photoId, session_id: sessionId, state: "stored", correlation_id: correlation };
      photos.set(photoId, { receipt, fingerprint, discovered: false, job: null });
      uploads.set(scopedKey, photoId);
      activePhotoId = photoId;
      return receipt;
    },

    listPhotos(handle: string | null, sessionId: string) {
      requireSession(handle, sessionId, "session.read");
      const { snapshotId, rosterVersion } = fixtures.session;
      return { items: Array.from(photos.values(), ({ receipt }) => ({
        ...receipt, snapshot_id: snapshotId, roster_version: rosterVersion,
      })) };
    },

    discoverPhotoJob(handle: string | null, sessionId: string, photoId: string) {
      const photo = photos.get(photoId);
      requireSession(handle, photo?.receipt.session_id ?? fixtures.session.sessionId, "recognition.read");
      if (!photo || photo.receipt.session_id !== sessionId) {
        throw new DemoFailure("not_found", "Photo unavailable.", 404);
      }
      // Drive eventual visibility deterministically inside the local mock.
      if (!photo.discovered) {
        photo.discovered = true;
        return { items: [] };
      }
      photo.job ??= {
        job_id: `demo-job-${++nextJob}`, session_id: sessionId, photo_id: photoId,
        snapshot_id: fixtures.session.snapshotId, roster_version: fixtures.session.rosterVersion,
        correlation_id: photo.receipt.correlation_id, status: "queued", result_id: null,
      };
      return { items: [photo.job] };
    },

    readPhotoJob(handle: string | null, jobId: string) {
      actor(handle);
      const photo = Array.from(photos.values()).find(({ job }) => job?.job_id === jobId);
      if (!photo?.job) throw new DemoFailure("not_found", "Job unavailable.", 404);
      requireSession(handle, photo.receipt.session_id, "recognition.read");
      if (photo.job.status === "queued") {
        photo.job = { ...photo.job, status: "running" };
      } else if (photo.job.status === "running") {
        const scenario = fixtures.recognitionCases.find(({ name }) => name === photoCase);
        if (!scenario) throw new Error("Missing photo recognition fixture.");
        const result = { ...scenario.result, id: `${jobId}-result` };
        receiveRecognition(result);
        photo.job = { ...photo.job, status: result.outcome, result_id: result.id };
      }
      return photo.job;
    },

    submitJob(handle: string | null, sessionId: string, caseName: string): RecognitionJob {
      requireSession(handle, sessionId, "recognition.submit");
      requireOpenSession();
      if (recognitionPending()) {
        throw new DemoFailure("invalid_input", "A recognition job is already pending.", 409);
      }
      const scenario = fixtures.recognitionCases.find(({ name }) => name === caseName);
      if (!scenario) {
        throw new DecodeError("Choose one of the stored recognition cases.");
      }
      const jobId = `demo-job-${++nextJob}`;
      job = {
        status: { id: jobId, phase: "queued" },
        source: { ...scenario.result, id: `${jobId}-result` },
      };
      return structuredClone(job.status);
    },

    readJob(handle: string | null, sessionId: string, jobId: string): RecognitionJob {
      requireSession(handle, sessionId, "recognition.read");
      return structuredClone(currentJob(jobId).status);
    },

    advanceJob(handle: string | null, sessionId: string, jobId: string): RecognitionJob {
      requireSession(handle, sessionId, "recognition.submit");
      const active = currentJob(jobId);
      if (active.status.phase === "complete") {
        return structuredClone(active.status);
      }
      requireOpenSession();
      if (active.status.phase === "queued") {
        job = { ...active, status: { id: jobId, phase: "processing" } };
      } else {
        receiveRecognition(active.source);
        job = { ...active, status: { id: jobId, phase: "complete", result: active.source } };
      }
      return structuredClone(job.status);
    },

    review(handle: string | null, sessionId: string) {
      requireSession(handle, sessionId, "attendance.review");
      return structuredClone(makeReviewView(currentReconciliation(), revision, review));
    },

    saveReview(handle: string | null, sessionId: string, input: unknown): SavedReview {
      const identity = requireSession(handle, sessionId, "attendance.review");
      requireOpenSession();
      if (recognitionPending()) {
        throw new DemoFailure("review_required", "Wait until the pending recognition job completes.", 409);
      }
      const { expectedRevision, ...submission } = readReviewSubmission(input);
      const current = currentReconciliation();
      checkReviewBinding(current.result, submission);
      if (expectedRevision !== revision) {
        throw new DemoFailure("stale_review", "The review has changed. Open the current review before saving.", 412);
      }
      checkReview(current, submission);
      const reviewedAt = text(clock(), "reviewedAt");
      review = { revision: ++revision, review: { ...submission, reviewerId: identity.id, reviewedAt } };
      return structuredClone(review);
    },

    finalize(handle: string | null, sessionId: string, input: unknown) {
      const identity = requireSession(handle, sessionId, "attendance.finalize");
      const confirmation = readFinalizeRequest(input);
      if (finalized) {
        if (!sameReviewBinding(confirmation, finalized.confirmation) ||
            confirmation.revision !== finalized.confirmation.revision) {
          throw new DemoFailure("stale_review", "The confirmation does not match the finalized review.", 409);
        }
        if (confirmation.reason !== finalized.confirmation.reason) {
          throw new DemoFailure("invalid_input", "The recorded finalization reason is read-only.", 409);
        }
        return structuredClone(finalized.attendance);
      }
      if (recognitionPending()) {
        throw new DemoFailure("review_required", "Wait until the pending recognition job completes.", 409);
      }
      if (!review) {
        const result = reconciliation?.result;
        if (result && (!sameReviewBinding(confirmation, {
          ...fixtures.session, recognitionResultId: result.id,
        }))) {
          throw new DemoFailure("stale_review", "Recognition changed. Review the current result.", 409);
        }
        throw new DemoFailure("review_required", "A complete human review is required.", 409);
      }
      if (!sameReviewBinding(confirmation, review.review) || confirmation.revision !== review.revision) {
        throw new DemoFailure("stale_review", "The confirmation does not match the saved review.", 409);
      }

      const current = currentReconciliation();
      checkReviewBinding(current.result, review.review);
      checkReview(current, review.review);
      const next = assembleFinalization(
        current, review.review, identity.id, text(clock(), "finalizedAt"), confirmation.reason,
      );
      finalized = { ...next, confirmation };
      return structuredClone(finalized.attendance);
    },

    audit(handle: string | null, sessionId: string) {
      requireSession(handle, sessionId, "audit.read");
      return structuredClone(finalized?.audit ?? []);
    },

    exportCsv(handle: string | null, sessionId: string): string {
      requireSession(handle, sessionId, "attendance.export");
      if (!finalized) {
        throw new DemoFailure("not_finalized", "Finalize the reviewed attendance before exporting.", 409);
      }
      return serializeAttendance(finalized.attendance);
    },

    reset(handle: string | null) {
      const identity = requireSession(handle, fixtures.session.sessionId, "attendance.review");
      if (!hasGrant(identity, "recognition.submit", module)) {
        forbidden();
      }
      fixtures = loadSyntheticFixtures();
      handles.clear();
      published.clear();
      reconciliation = null;
      review = null;
      finalized = null;
      job = null;
      photos.clear();
      uploads.clear();
      activePhotoId = null;
      nextPhoto = 0;
      nextJob = 0;
      revision = 1;
      return null;
    },

    receiveRecognition,
  };
}

export type AttendanceState = ReturnType<typeof createAttendanceState>;
