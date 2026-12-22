import { readFileSync } from "node:fs";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { setupServer } from "msw/node";
import { createDemoClient } from "../src/api/demo-client.js";
import type { FinalizeRequest, ReviewSubmission, SavedReview } from "../src/api/demo-contract.js";
import type { DemoApiResponse, HumanReviewDecision } from "../src/api/types.js";
import { createAttendanceState } from "../src/mocks/attendance-state.js";
import { createDemoHandlers } from "../src/mocks/handlers.js";

const origin = "http://127.0.0.1:5173";
const sessionId = "synthetic-session";
const server = setupServer();
let state: ReturnType<typeof createAttendanceState>;

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterAll(() => server.close());
beforeEach(() => {
  let issued = 0;
  state = createAttendanceState({ issueHandle: () => `http-test-${++issued}` });
  server.use(...createDemoHandlers(state, origin));
});
afterEach(() => server.resetHandlers());

function value<T>(response: DemoApiResponse<T>): T {
  if (!response.ok) {
    throw new Error(`${response.error.code}: ${response.error.message}`);
  }
  return response.data;
}

function client() {
  return createDemoClient((path, options) => {
    expect(path.startsWith("/demo-api/")).toBe(true);
    expect(options.credentials).toBe("omit");
    expect(options.redirect).toBe("error");
    return fetch(new URL(path, origin), options);
  });
}

async function reviewSubmission(api: ReturnType<typeof createDemoClient>): Promise<ReviewSubmission> {
  const job = value(await api.submitJob(sessionId, { caseName: "reviewed-example" }));
  expect(value(await api.readJob(sessionId, job.id)).phase).toBe("queued");
  expect(value(await api.advanceJob(sessionId, job.id)).phase).toBe("processing");
  expect(value(await api.advanceJob(sessionId, job.id)).phase).toBe("complete");
  const { result, flags, rows, revision } = value(await api.review(sessionId));
  const absent = new Set(["SYN-006", "SYN-004"]);
  const decisions = rows.map(({ student }): HumanReviewDecision =>
    absent.has(student.id)
      ? { studentId: student.id, status: "A", reason: "Synthetic roll call", confirmedIndividually: true }
      : { studentId: student.id, status: "P", reason: "Synthetic roll call" },
  );
  return {
    sessionId: result.sessionId,
    snapshotId: result.snapshotId,
    rosterVersion: result.rosterVersion,
    recognitionResultId: result.id,
    expectedRevision: revision,
    verification: "recognition_review",
    reason: "Synthetic review",
    decisions,
    resolutions: flags.map(({ detectionId }) => ({
      kind: "excluded", detectionId, reason: "Synthetic exclusion after review",
    })),
  };
}

function finalizationRequest(saved: SavedReview): FinalizeRequest {
  const { sessionId, snapshotId, rosterVersion, recognitionResultId } = saved.review;
  return {
    sessionId, snapshotId, rosterVersion, recognitionResultId, revision: saved.revision,
    reason: "Synthetic finalization approval",
  };
}

async function reviewedSession(api: ReturnType<typeof createDemoClient>): Promise<FinalizeRequest> {
  const input = await reviewSubmission(api);
  const saved = value(await api.saveReview(sessionId, input));
  expect(saved.review.reviewerId).toBe("synthetic-reviewer");
  return finalizationRequest(saved);
}

function writeRequest(handle: string, route: "review" | "finalize", input: object) {
  return fetch(`${origin}/demo-api/sessions/${sessionId}/${route}`, {
    method: route === "review" ? "PUT" : "POST",
    headers: { Authorization: `Bearer ${handle}`, "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

describe("typed same-origin demo API", () => {
  it("signs in, scopes data, finalizes a review, and downloads the exact golden bytes", async () => {
    const api = client();
    expect(value(await api.identities()).map(({ id }) => id)).toContain("synthetic-reviewer");
    expect(value(await api.signIn("synthetic-reviewer")).demoRole).toBe("teacher");
    expect(value(await api.modules()).modules.map(({ id }) => id)).toEqual(["synthetic-module"]);
    expect(value(await api.sessions("synthetic-module"))[0].sessionId).toBe(sessionId);
    expect(value(await api.roster(sessionId)).roster.students).toHaveLength(6);
    expect(await api.exportCsv(sessionId)).toMatchObject({ ok: false, error: { code: "not_finalized" } });
    const confirmation = await reviewedSession(api);
    expect(value(await api.finalize(sessionId, confirmation)).rows).toHaveLength(6);

    const csv = value(await api.exportCsv(sessionId));
    expect(csv.filename).toBe("attendance.csv");
    const golden = readFileSync(new URL("../../../tests/fixtures/attendance/expected-reviewed.csv", import.meta.url));
    expect(Buffer.from(csv.bytes)).toEqual(golden);
    expect(await api.audit(sessionId)).toMatchObject({ ok: false, error: { code: "forbidden" } });
    const auditor = client();
    value(await auditor.signIn("synthetic-auditor"));
    const audit = value(await auditor.audit(sessionId));
    expect(audit[0]).toMatchObject({ what: "human_review", why: "Synthetic review" });
    expect(audit.at(-1)).toMatchObject({ what: "session_finalized", why: confirmation.reason });
  });

  it("rejects premature HTTP export before a review, after saving and after rejected finalization", async () => {
    const api = client();
    value(await api.signIn("synthetic-reviewer"));
    const handle = state.signIn("synthetic-reviewer").handle;
    const download = () => fetch(`${origin}/demo-api/sessions/${sessionId}/export.csv`, {
      headers: { Authorization: `Bearer ${handle}` },
    });
    async function expectPrematureExport() {
      const response = await download();
      expect(response.status).toBe(409);
      expect(response.headers.get("Content-Type")).toContain("application/json");
      expect(response.headers.get("Cache-Control")).toBe("no-store");
      expect(response.headers.has("Content-Disposition")).toBe(false);
      expect(await response.json()).toMatchObject({ ok: false, error: { code: "not_finalized" } });
    }

    await expectPrematureExport();
    const confirmation = await reviewedSession(api);
    await expectPrematureExport();
    const rejected = await writeRequest(handle, "finalize", { ...confirmation, revision: confirmation.revision + 1 });
    expect(rejected.status).toBe(409);
    expect(await rejected.json()).toMatchObject({ ok: false, error: { code: "stale_review" } });
    await expectPrematureExport();

    const roster = value(await api.roster(sessionId)).roster;
    const finalized = value(await api.finalize(sessionId, confirmation));
    expect(finalized.rows.map(({ student }) => student.id)).toEqual(roster.students.map(({ id }) => id));
    const response = await download();
    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Disposition")).toBe('attachment; filename="attendance.csv"');
    const golden = readFileSync(new URL("../../../tests/fixtures/attendance/expected-reviewed.csv", import.meta.url));
    expect(Buffer.from(await response.arrayBuffer())).toEqual(golden);
  });

  it("rejects missing and blank finalization reasons before changing attendance or audit", async () => {
    const api = client();
    value(await api.signIn("synthetic-reviewer"));
    const confirmation = await reviewedSession(api);
    const before = value(await api.review(sessionId));
    const handle = state.signIn("synthetic-reviewer").handle;
    const auditor = client();
    value(await auditor.signIn("synthetic-auditor"));

    for (const reason of [undefined, "", " \t\n"]) {
      const response = await writeRequest(handle, "finalize", { ...confirmation, reason });
      expect(response.status).toBe(400);
      expect(await response.json()).toMatchObject({
        ok: false, error: { code: "invalid_input", message: expect.stringContaining("finalization.reason") },
      });
      expect(value(await api.review(sessionId))).toEqual(before);
      expect(value(await api.roster(sessionId)).session.state).toBe("review_required");
      expect(value(await auditor.audit(sessionId))).toEqual([]);
      expect(await api.exportCsv(sessionId)).toMatchObject({ ok: false, error: { code: "not_finalized" } });
    }
    value(await api.finalize(sessionId, confirmation));
    expect(value(await auditor.audit(sessionId)).at(-1)?.why).toBe(confirmation.reason);
  });

  it("requires an expected revision and rejects stale submissions and updates with HTTP 412", async () => {
    const api = client();
    value(await api.signIn("synthetic-reviewer"));
    const input = await reviewSubmission(api);
    const handle = state.signIn("synthetic-review-only").handle;
    const auditor = client();
    value(await auditor.signIn("synthetic-auditor"));
    const before = value(await api.review(sessionId));

    for (const expectedRevision of [undefined, 0, 1.5, "2"]) {
      const response = await writeRequest(handle, "review", { ...input, expectedRevision });
      expect(response.status).toBe(400);
      expect(await response.json()).toMatchObject({
        ok: false, error: { code: "invalid_input", message: expect.stringContaining("expectedRevision") },
      });
      expect(value(await api.review(sessionId))).toEqual(before);
      expect(value(await auditor.audit(sessionId))).toEqual([]);
    }

    const saved = value(await api.saveReview(sessionId, input));
    expect(saved.revision).toBe(input.expectedRevision + 1);
    const staleSubmission = await writeRequest(handle, "review", { ...input, reason: "Stale initial submission" });
    expect(staleSubmission.status).toBe(412);
    expect(await staleSubmission.json()).toMatchObject({ ok: false, error: { code: "stale_review" } });
    expect(value(await api.review(sessionId)).savedReview).toEqual(saved);
    expect(value(await auditor.audit(sessionId))).toEqual([]);

    const update = { ...input, expectedRevision: saved.revision };
    const [first, second] = await Promise.all([
      writeRequest(handle, "review", { ...update, reason: "First concurrent edit" }),
      writeRequest(handle, "review", { ...update, reason: "Second concurrent edit" }),
    ]);
    expect([first.status, second.status].sort()).toEqual([200, 412]);
    const winner = first.ok ? first : second;
    const loser = first.ok ? second : first;
    expect(await loser.json()).toMatchObject({ ok: false, error: { code: "stale_review" } });
    const current = value(await api.review(sessionId));
    expect(current.revision).toBe(saved.revision + 1);
    expect(await winner.json()).toEqual({ ok: true, data: current.savedReview });
    expect(value(await auditor.audit(sessionId))).toEqual([]);

    if (!current.savedReview) throw new Error("The winning review was not retained.");
    value(await api.finalize(sessionId, finalizationRequest(current.savedReview)));
    expect(value(await auditor.audit(sessionId))[0]?.why)
      .toBe(first.ok ? "First concurrent edit" : "Second concurrent edit");
  });

  it("checks export authentication and grants on every request, including after finalization", async () => {
    const teacher = client();
    expect(await teacher.exportCsv(sessionId)).toMatchObject({
      ok: false, error: { code: "unauthenticated" },
    });
    value(await teacher.signIn("synthetic-reviewer"));
    value(await teacher.finalize(sessionId, await reviewedSession(teacher)));
    const limited = client();
    value(await limited.signIn("synthetic-review-only"));
    expect(value(await limited.review(sessionId)).rows).toHaveLength(6);
    expect(await limited.exportCsv(sessionId)).toMatchObject({ ok: false, error: { code: "forbidden" } });

    const unassigned = client();
    value(await unassigned.signIn("synthetic-unassigned"));
    expect(value(await unassigned.modules()).modules).toEqual([]);
    expect(await unassigned.roster(sessionId)).toMatchObject({ ok: false, error: { code: "forbidden" } });
    expect(await teacher.sessions("synthetic-other-module")).toMatchObject({
      ok: false, error: { code: "forbidden" },
    });

    const staleHandle = state.signIn("synthetic-reviewer").handle;
    state.signOut(staleHandle);
    const denied = await fetch(`${origin}/demo-api/sessions/${sessionId}/export.csv`, {
      headers: {
        Authorization: `Bearer ${staleHandle}`,
        "X-Demo-Role": "administrator",
        "X-Demo-Module": "synthetic-module",
      },
    });
    expect(denied.status).toBe(401);
    expect(denied.headers.get("Content-Type")).toContain("application/json");
    expect(denied.headers.has("Content-Disposition")).toBe(false);
  });

  it("rejects malformed and unmatched requests locally, including a demo path on another origin", async () => {
    const malformed = await fetch(`${origin}/demo-api/auth/sign-in`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{",
    });
    expect(malformed.status).toBe(400);
    expect(await malformed.json()).toMatchObject({ ok: false, error: { code: "invalid_input" } });
    for (const target of [origin, "https://demo.invalid"]) {
      const missing = await fetch(`${target}/demo-api/unknown`);
      expect(missing.status).toBe(404);
      expect(await missing.json()).toMatchObject({ ok: false, error: { code: "unavailable" } });
    }
  });

  it("treats malformed response data as unavailable and clears authorization on reset", async () => {
    const invalid = createDemoClient(async () => Response.json({ ok: true, data: { modules: 7 } }));
    expect(await invalid.modules()).toMatchObject({ ok: false, error: { code: "unavailable" } });
    const api = client();
    value(await api.signIn("synthetic-reviewer"));
    value(await api.reset());
    expect(await api.modules()).toMatchObject({ ok: false, error: { code: "unauthenticated" } });
  });
});
