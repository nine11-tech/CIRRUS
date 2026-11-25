import { readFileSync } from "node:fs";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { setupServer } from "msw/node";
import { createDemoClient } from "../src/api/demo-client.js";
import type { FinalizeRequest, ReviewSubmission } from "../src/api/demo-contract.js";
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

async function reviewedSession(api: ReturnType<typeof createDemoClient>): Promise<FinalizeRequest> {
  const job = value(await api.submitJob(sessionId, { caseName: "reviewed-example" }));
  expect(value(await api.readJob(sessionId, job.id)).phase).toBe("queued");
  expect(value(await api.advanceJob(sessionId, job.id)).phase).toBe("processing");
  expect(value(await api.advanceJob(sessionId, job.id)).phase).toBe("complete");
  const { result, flags, rows } = value(await api.review(sessionId));
  const absent = new Set(["SYN-006", "SYN-004"]);
  const decisions = rows.map(({ student }): HumanReviewDecision =>
    absent.has(student.id)
      ? { studentId: student.id, status: "A", reason: "Synthetic roll call", confirmedIndividually: true }
      : { studentId: student.id, status: "P", reason: "Synthetic roll call" },
  );
  const input: ReviewSubmission = {
    sessionId: result.sessionId,
    snapshotId: result.snapshotId,
    rosterVersion: result.rosterVersion,
    recognitionResultId: result.id,
    verification: "recognition_review",
    reason: "Synthetic review",
    decisions,
    resolutions: flags.map(({ detectionId }) => ({
      kind: "excluded", detectionId, reason: "Synthetic exclusion after review",
    })),
  };
  const saved = value(await api.saveReview(sessionId, input));
  expect(saved.review.reviewerId).toBe("synthetic-reviewer");
  return {
    sessionId,
    snapshotId: result.snapshotId,
    rosterVersion: result.rosterVersion,
    recognitionResultId: result.id,
    revision: saved.revision,
  };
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
    expect(value(await auditor.audit(sessionId)).at(-1)?.what).toBe("session_finalized");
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
