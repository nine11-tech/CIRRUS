import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { array, choice, object, text } from "../src/api/demo-contract.js";
import type { FinalizeRequest, ReviewSubmission, SavedReview } from "../src/api/demo-contract.js";
import type { DetectionResolution, HumanReviewDecision, RecognitionResult } from "../src/api/types.js";
import { serializeAttendance } from "../src/mocks/attendance-rules.js";
import { createAttendanceState } from "../src/mocks/attendance-state.js";
import type { AttendanceState } from "../src/mocks/attendance-state.js";
import { loadSyntheticFixtures } from "../src/mocks/fixtures.js";
import type { StoredRecognitionCaseName } from "../src/mocks/fixtures.js";

const sessionId = "synthetic-session";
const { recognitionCases } = loadSyntheticFixtures();
const testFixtures = new URL("../../../tests/fixtures/attendance/", import.meta.url);
const golden = readFileSync(new URL("expected-reviewed.csv", testFixtures));

function setup() {
  let handleId = 0;
  const state = createAttendanceState({ issueHandle: () => `test-handle-${++handleId}` });
  const teacher = state.signIn("synthetic-reviewer").handle;
  const auditor = state.signIn("synthetic-auditor").handle;
  return { state, teacher, auditor };
}

function fixture(name: StoredRecognitionCaseName): RecognitionResult {
  const entry = recognitionCases.find((entry) => entry.name === name);
  if (!entry) {
    throw new Error(`Test fixture ${name} is missing.`);
  }
  return entry.result;
}

function scriptedReview(expectedRevision: number): ReviewSubmission {
  const raw = object(
    JSON.parse(readFileSync(new URL("review-decisions.json", testFixtures), "utf8")),
    "scripted review",
  );
  const result = fixture("reviewed-example");
  const resolutions = array(raw.resolutions, "resolutions", (value): DetectionResolution => {
    const item = object(value, "resolution");
    const detectionId = text(item.detection_id, "detection_id");
    const reason = text(item.reason, "reason");
    return item.student_id === null
      ? { kind: "excluded", detectionId, reason }
      : { kind: "assigned", detectionId, reason, studentId: text(item.student_id, "student_id") };
  });
  const decisions = array(raw.decisions, "decisions", (value): HumanReviewDecision => {
    const item = object(value, "decision");
    const studentId = text(item.student_id, "student_id");
    const reason = text(item.reason, "reason");
    const status = choice(item.status, "status", "P", "A");
    return status === "A" ? { studentId, reason, status, confirmedIndividually: true }
      : { studentId, reason, status };
  });
  expect([raw.session_id, raw.snapshot_id, raw.roster_version, raw.recognition_event_id])
    .toEqual([result.sessionId, result.snapshotId, result.rosterVersion, result.id]);
  return {
    sessionId: result.sessionId,
    snapshotId: result.snapshotId,
    rosterVersion: result.rosterVersion,
    recognitionResultId: result.id,
    expectedRevision,
    verification: "recognition_review",
    reason: text(raw.reason, "reason"),
    resolutions,
    decisions,
  };
}

function confirmation(saved: SavedReview): FinalizeRequest {
  const { sessionId, snapshotId, rosterVersion, recognitionResultId } = saved.review;
  return {
    sessionId, snapshotId, rosterVersion, recognitionResultId, revision: saved.revision,
    reason: "Synthetic approval to finalize attendance",
  };
}

function completeJob(state: AttendanceState, teacher: string, caseName: StoredRecognitionCaseName) {
  const { id } = state.submitJob(teacher, sessionId, caseName);
  expect(state.advanceJob(teacher, sessionId, id).phase).toBe("processing");
  const job = state.advanceJob(teacher, sessionId, id);
  if (job.phase !== "complete") throw new Error(`Job ${id} did not complete.`);
  return job;
}

describe("synthetic attendance state", () => {
  it("uses explicit, deterministic job steps and leaves missing students undecided", () => {
    const { state, teacher } = setup();
    const job = state.submitJob(teacher, sessionId, "reviewed-example");
    expect(job).toEqual({ id: "demo-job-1", phase: "queued" });
    expect(state.readJob(teacher, sessionId, job.id)).toEqual(job);
    expect(() => state.submitJob(teacher, sessionId, "no-faces")).toThrow(/already pending/);
    expect(state.advanceJob(teacher, sessionId, job.id).phase).toBe("processing");
    expect(state.advanceJob(teacher, sessionId, job.id)).toEqual({
      id: job.id, phase: "complete", result: { ...fixture("reviewed-example"), id: "demo-job-1-result" },
    });
    const view = state.review(teacher, sessionId);
    expect(view.rows.filter(({ attendance }) => attendance.kind === "proposed_presence")
      .map(({ student }) => student.id)).toEqual(["SYN-001"]);
    expect(view.rows.filter(({ attendance }) => attendance.kind === "undecided")).toHaveLength(5);
    expect(view.flags).toEqual([
      { detectionId: "face-known", reasons: ["duplicate_identity"] },
      { detectionId: "face-duplicate", reasons: ["duplicate_identity"] },
      { detectionId: "face-unknown", reasons: ["uncertain_identity"] },
      { detectionId: "face-ambiguous", reasons: ["uncertain_identity"] },
    ]);
  });

  it("reviews and finalizes the current result after a completed, failed, and successful retry sequence", () => {
    const { state, teacher } = setup();
    const first = completeJob(state, teacher, "reviewed-example");
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const previousInput = { ...input, recognitionResultId: first.result.id };
    const previous = state.saveReview(teacher, sessionId, previousInput);

    const failed = completeJob(state, teacher, "failed");
    expect(failed.result.outcome).toBe("failed");
    expect(state.review(teacher, sessionId)).toMatchObject({ result: failed.result, savedReview: null });

    const retry = completeJob(state, teacher, "reviewed-example");
    expect(state.readJob(teacher, sessionId, retry.id)).toEqual(retry);
    const view = state.review(teacher, sessionId);
    expect(view.result).toEqual(retry.result);
    expect(view.savedReview).toBeNull();
    expect(new Set([first.result.id, failed.result.id, retry.result.id]).size).toBe(3);
    expect(() => state.saveReview(teacher, sessionId, previousInput)).toThrow(/different recognition result/);
    expect(() => state.finalize(teacher, sessionId, confirmation(previous))).toThrow(/Recognition changed/);

    const saved = state.saveReview(teacher, sessionId, {
      ...input, recognitionResultId: view.result.id, expectedRevision: view.revision,
    });
    expect(saved.review.recognitionResultId).toBe(retry.result.id);
    expect(state.review(teacher, sessionId).savedReview).toEqual(saved);
    expect(state.finalize(teacher, sessionId, confirmation(saved)).recognitionResultId).toBe(retry.result.id);
  });

  it("invalidates reviews for new jobs of the same case and preserves them on repeated delivery", () => {
    const { state, teacher } = setup();
    const first = completeJob(state, teacher, "reviewed-example");
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const previous = state.saveReview(teacher, sessionId, { ...input, recognitionResultId: first.result.id });
    expect(state.advanceJob(teacher, sessionId, first.id)).toEqual(first);
    state.receiveRecognition(first.result);
    expect(state.review(teacher, sessionId).savedReview).toEqual(previous);

    const next = completeJob(state, teacher, "reviewed-example");
    expect(next.result.id).not.toBe(first.result.id);
    expect(state.review(teacher, sessionId)).toMatchObject({ result: next.result, savedReview: null });
    const saved = state.saveReview(teacher, sessionId, {
      ...input, recognitionResultId: next.result.id, expectedRevision: state.review(teacher, sessionId).revision,
    });
    state.receiveRecognition(first.result);
    state.receiveRecognition(next.result);
    expect(state.advanceJob(teacher, sessionId, next.id)).toEqual(next);
    expect(state.review(teacher, sessionId)).toMatchObject({ result: next.result, savedReview: saved });
  });

  it("rejects saving a valid review while a photo job is pending", () => {
    const { state, teacher } = setup();
    state.receiveRecognition(fixture("reviewed-example"));
    const before = state.review(teacher, sessionId);
    const input = scriptedReview(before.revision);
    const receipt = state.storePhoto(teacher, sessionId, "key", "upload", "synthetic-fingerprint");

    const expectSaveRejected = () => {
      expect(() => state.saveReview(teacher, sessionId, input))
        .toThrow(expect.objectContaining({ code: "review_required", status: 409 }));
      expect(state.review(teacher, sessionId)).toEqual(before);
    };

    expectSaveRejected();
    expect(state.discoverPhotoJob(teacher, sessionId, receipt.photo_id).items).toEqual([]);
    const [job] = state.discoverPhotoJob(teacher, sessionId, receipt.photo_id).items;
    expect(job.status).toBe("queued");
    expectSaveRejected();
    expect(state.readPhotoJob(teacher, job.job_id).status).toBe("running");
    expectSaveRejected();

    const completed = state.readPhotoJob(teacher, job.job_id);
    expect(completed.status).toBe("completed");
    const current = state.review(teacher, sessionId);
    expect(current.result.id).toBe(completed.result_id);
    expect(state.saveReview(teacher, sessionId, {
      ...input, recognitionResultId: current.result.id, expectedRevision: current.revision,
    }).review.recognitionResultId).toBe(completed.result_id);
  });

  it("finalizes the exact saved review, audits it atomically, and exports the golden bytes", () => {
    const { state, teacher, auditor } = setup();
    state.receiveRecognition(fixture("reviewed-example"));
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const saved = state.saveReview(teacher, sessionId, {
      ...input, decisions: [...input.decisions].reverse(),
    });
    expect(saved.review.reviewerId).toBe("synthetic-reviewer");
    expect(saved.review.reviewedAt).toBe("2026-01-01T10:00:00Z");
    expect(state.review(teacher, sessionId).savedReview).toEqual(saved);
    expect(state.audit(auditor, sessionId)).toEqual([]);
    expect(() => state.exportCsv(teacher, sessionId)).toThrow(/before exporting/);

    const receipt = confirmation(saved);
    const final = state.finalize(teacher, sessionId, receipt);
    expect(final.rows.map(({ student, status }) => [student.id, status])).toEqual([
      ["SYN-003", "P"], ["SYN-001", "P"], ["SYN-006", "A"],
      ["SYN-002", "P"], ["SYN-005", "P"], ["SYN-004", "A"],
    ]);
    expect(Buffer.from(state.exportCsv(teacher, sessionId), "utf8")).toEqual(golden);
    const audit = state.audit(auditor, sessionId);
    expect(audit).toHaveLength(12);
    expect(audit.filter((event) => event.what === "identity_resolution")).toHaveLength(4);
    expect(audit.filter((event) => event.what === "attendance_decision" && event.after === "A"))
      .toHaveLength(2);
    expect(audit[0]).toMatchObject({
      who: "synthetic-reviewer", when: "2026-01-01T10:00:00Z", subject: sessionId,
      what: "human_review", before: "review_required", after: "review_recorded", why: input.reason,
    });
    expect(audit.at(-1)).toMatchObject({
      who: "synthetic-reviewer", when: "2026-01-01T10:00:00Z", subject: sessionId,
      what: "session_finalized", before: "review_required", after: "finalized", why: receipt.reason,
    });
    expect(state.finalize(teacher, sessionId, receipt)).toEqual(final);
    expect(() => state.finalize(teacher, sessionId, { ...receipt, reason: "Changed reason" }))
      .toThrow(/reason is read-only/);
    expect(() => state.saveReview(teacher, sessionId, input)).toThrow(/read-only/);
    state.receiveRecognition(fixture("reviewed-example"));
    expect(() => state.receiveRecognition(fixture("low-confidence"))).toThrow(/read-only/);
    expect(state.audit(auditor, sessionId)).toEqual(audit);
    expect(Buffer.from(state.exportCsv(teacher, sessionId), "utf8")).toEqual(golden);
  });

  it("audits a corrected proposal and writes standard CSV escaping", () => {
    const { state, teacher, auditor } = setup();
    state.receiveRecognition(fixture("reviewed-example"));
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const correction = "Synthetic attendance correction";
    const decisions = input.decisions.map((decision): HumanReviewDecision =>
      decision.studentId === "SYN-001"
        ? { studentId: decision.studentId, status: "A", reason: correction, confirmedIndividually: true }
        : decision,
    );
    const saved = state.saveReview(teacher, sessionId, { ...input, decisions });
    const result = state.finalize(teacher, sessionId, confirmation(saved));
    expect(state.audit(auditor, sessionId)).toContainEqual({
      who: "synthetic-reviewer", when: "2026-01-01T10:00:00Z", what: "attendance_decision",
      subject: "SYN-001", before: "P", after: "A", why: correction,
    });
    expect(serializeAttendance({
      ...result, rows: [{ student: { id: "SYN-003", name: 'Synthetic, "quoted"\nname' }, status: "P" }],
    })).toBe('student_id,student_name,status\nSYN-003,"Synthetic, ""quoted""\nname",P\n');
  });

  it.each(["failed", "incomplete"] as const)("blocks review and finalization for %s", (name) => {
    const { state, teacher, auditor } = setup();
    const result = fixture(name);
    state.receiveRecognition(result);
    const input = { ...scriptedReview(state.review(teacher, sessionId).revision), recognitionResultId: result.id };
    expect(() => state.saveReview(teacher, sessionId, input)).toThrow(/must be complete/);
    expect(() => state.finalize(teacher, sessionId, {
      ...input, revision: 1, reason: "Synthetic finalization",
    })).toThrow(/human review/);
    expect(state.audit(auditor, sessionId)).toEqual([]);
    expect(() => state.exportCsv(teacher, sessionId)).toThrow(/before exporting/);
  });

  it("requires manual verification for a completed zero-face result", () => {
    const { state, teacher, auditor } = setup();
    const result = fixture("no-faces");
    state.receiveRecognition(result);
    const input = {
      ...scriptedReview(state.review(teacher, sessionId).revision), recognitionResultId: result.id, resolutions: [],
    };
    expect(state.review(teacher, sessionId).rows.every(({ attendance }) =>
      attendance.kind === "undecided")).toBe(true);
    expect(() => state.saveReview(teacher, sessionId, input)).toThrow(/manual verification/);
    expect(() => state.saveReview(teacher, sessionId, {
      ...input, verification: "manual_no_faces", zeroFacesReason: " ",
    })).toThrow(/zeroFacesReason/);
    const saved = state.saveReview(teacher, sessionId, {
      ...input, verification: "manual_no_faces", zeroFacesReason: "Synthetic manual roll call",
    });
    state.finalize(teacher, sessionId, confirmation(saved));
    expect(state.audit(auditor, sessionId)).toContainEqual({
      who: "synthetic-reviewer", when: "2026-01-01T10:00:00Z", subject: sessionId,
      what: "no_faces_manual_verification", before: "no_faces", after: "manually_verified",
      why: "Synthetic manual roll call",
    });
  });

  it.each(["low-confidence", "outside-roster"] as const)("requires resolution for %s", (name) => {
    const { state, teacher } = setup();
    const result = fixture(name);
    state.receiveRecognition(result);
    const view = state.review(teacher, sessionId);
    expect(view.rows.every(({ attendance }) => attendance.kind === "undecided")).toBe(true);
    expect(view.flags.map(({ reasons }) => reasons)).toEqual([
      [name === "low-confidence" ? "uncertain_identity" : "outside_roster"],
    ]);
    const input = { ...scriptedReview(view.revision), recognitionResultId: result.id, resolutions: [] };
    expect(() => state.saveReview(teacher, sessionId, input)).toThrow(/flagged detection/);
    const saved = state.saveReview(teacher, sessionId, {
      ...input,
      resolutions: [{ kind: "excluded", detectionId: result.detections[0].id, reason: "Synthetic exclusion" }],
    });
    expect(state.finalize(teacher, sessionId, confirmation(saved)).rows).toHaveLength(6);
  });

  it("accepts exactly the current result's flagged detections and keeps manual decisions independent", () => {
    const { state, teacher, auditor } = setup();
    const other = fixture("low-confidence");
    state.receiveRecognition(other);
    const result = fixture("reviewed-example");
    const unflagged = {
      id: "synthetic-unflagged", assessment: "reliable" as const, candidateStudentIds: ["SYN-006"],
    };
    state.receiveRecognition({ ...result, detections: [...result.detections, unflagged] });
    const view = state.review(teacher, sessionId);
    const input = scriptedReview(view.revision);
    const saved = state.saveReview(teacher, sessionId, input);
    const current = state.review(teacher, sessionId);
    const update = { ...input, expectedRevision: current.revision };
    expect(view.flags.map(({ detectionId }) => detectionId)).toEqual(input.resolutions.map(({ detectionId }) =>
      detectionId));
    expect(view.rows.find(({ student }) => student.id === "SYN-006")?.attendance.kind).toBe("proposed_presence");
    for (const [resolutions, message] of [
      [input.resolutions.slice(1), /Every flagged detection/],
      [[...input.resolutions, input.resolutions[0]], /must be unique/],
      [[...input.resolutions, { ...input.resolutions[0], detectionId: unflagged.id }], /on the current/],
      [[...input.resolutions.slice(1), { ...input.resolutions[0], detectionId: other.detections[0].id }], /on the current/],
      [[...input.resolutions.slice(1), { ...input.resolutions[0], recognitionResultId: other.id }], /result of its review/],
    ] as const) {
      expect(() => state.saveReview(teacher, sessionId, { ...update, resolutions })).toThrow(message);
      expect(state.review(teacher, sessionId)).toEqual(current);
      expect(state.audit(auditor, sessionId)).toEqual([]);
    }
    const final = state.finalize(teacher, sessionId, confirmation(saved));
    expect(final.rows.find(({ student }) => student.id === "SYN-006")?.status).toBe("A");
    const audit = state.audit(auditor, sessionId);
    expect(audit).toContainEqual(expect.objectContaining({
      what: "attendance_decision", subject: "SYN-006", before: "P", after: "A",
    }));
    expect(audit.filter(({ what }) => what === "identity_resolution").map(({ subject }) => subject))
      .toEqual(input.resolutions.map(({ detectionId }) => detectionId));
  });

  it("rejects unconfirmed absences, invalid roster assignments, and incomplete review without audit mutations", () => {
    const { state, teacher, auditor } = setup();
    state.receiveRecognition(fixture("reviewed-example"));
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const attempts = [
      { ...input, decisions: input.decisions.slice(0, -1) },
      { ...input, decisions: input.decisions.map((item) =>
        item.status === "A" ? { ...item, confirmedIndividually: false } : item) },
      { ...input, decisions: [{ ...input.decisions[0], reason: " " }, ...input.decisions.slice(1)] },
      { ...input, resolutions: input.resolutions.slice(0, -1) },
      { ...input, resolutions: [
        { ...input.resolutions[0], kind: "assigned", studentId: "SYN-999" }, ...input.resolutions.slice(1),
      ] },
    ];
    for (const attempt of attempts) {
      expect(() => state.saveReview(teacher, sessionId, attempt)).toThrow();
      expect(state.review(teacher, sessionId).savedReview).toBeNull();
      expect(state.audit(auditor, sessionId)).toEqual([]);
    }
    expect(() => state.exportCsv(teacher, sessionId)).toThrow(/before exporting/);
  });

  it("preserves current state on malformed intake and invalidates old confirmations on replacement", () => {
    const { state, teacher, auditor } = setup();
    const result = fixture("reviewed-example");
    state.receiveRecognition(result);
    const input = scriptedReview(state.review(teacher, sessionId).revision);
    const original = state.saveReview(teacher, sessionId, input);
    state.receiveRecognition(result);
    expect(state.review(teacher, sessionId).savedReview).toEqual(original);
    expect(() => state.receiveRecognition({ ...result, detections: [] })).toThrow(/reused/);
    expect(() => state.receiveRecognition({ ...result, id: "synthetic-invalid-result", detections: [
      result.detections[0], result.detections[0],
    ] })).toThrow(/unique/);
    expect(() => state.receiveRecognition({ ...result, id: "synthetic-invalid-result", snapshotId: "wrong" }))
      .toThrow(/trusted session/);
    expect(state.review(teacher, sessionId).savedReview).toEqual(original);

    const revised = state.saveReview(teacher, sessionId, {
      ...input, expectedRevision: original.revision, reason: "Revised reason",
    });
    expect(() => state.finalize(teacher, sessionId, confirmation(original))).toThrow(/saved review/);
    state.receiveRecognition({ ...result, id: "synthetic-new-result" });
    expect(state.review(teacher, sessionId)).toMatchObject({ savedReview: null, revision: revised.revision + 1 });
    expect(() => state.finalize(teacher, sessionId, confirmation(revised))).toThrow(/Recognition changed/);
    expect(state.audit(auditor, sessionId)).toEqual([]);
  });

  it("resets state and revokes previous handles without reissuing them", () => {
    const { state, teacher, auditor } = setup();
    state.receiveRecognition(fixture("reviewed-example"));
    const saved = state.saveReview(teacher, sessionId, scriptedReview(state.review(teacher, sessionId).revision));
    state.finalize(teacher, sessionId, confirmation(saved));
    expect(state.reset(teacher)).toBeNull();
    expect(() => state.exportCsv(teacher, sessionId)).toThrow(/Sign in/);
    expect(() => state.audit(auditor, sessionId)).toThrow(/Sign in/);
    const fresh = state.signIn("synthetic-reviewer").handle;
    expect(fresh).not.toBe(teacher);
    expect(state.roster(fresh, sessionId).session.state).toBe("draft");
    expect(state.submitJob(fresh, sessionId, "reviewed-example").id).toBe("demo-job-1");
  });
});
