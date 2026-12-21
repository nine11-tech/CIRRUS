// Contract tests for the REST client (VITE_API_MODE=rest). Every request is
// routed to its OpenAPI v1 operation and checked against the contract's
// parameters and request schema; every response is that operation's own
// documented example, itself validated against the response schema.
import { describe, expect, it } from "vitest";
import { createRestClient, defaultRestConfig } from "../src/api/rest-client.js";
import type { RestClient } from "../src/api/rest-client.js";
import type { ReviewSubmission } from "../src/api/demo-contract.js";
import type { AttendanceSession, DemoApiResponse } from "../src/api/types.js";
import { example, operation, route, validateRequest, validateResponse } from "./openapi-fixture.js";

const token = "synthetic-keystone-token";
const keystone = `${defaultRestConfig.keystoneBase}/auth/tokens`;
const rosterOrder = ["SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004"];

interface Sent {
  readonly method: string;
  readonly path: string;
  readonly headers: Headers;
  readonly body: unknown;
  readonly init: RequestInit;
  readonly operationId?: string;
}

type Reply = { status: number; body: unknown; headers?: Record<string, string> };
type Override = (sent: Sent, fallback: () => Reply) => Reply;

function fixtureServer() {
  const sent: Sent[] = [];
  const overrides = new Map<string, Override>();
  const values = new Map<string, unknown>();

  const transport = async (path: string, init: RequestInit): Promise<Response> => {
    const method = init.method ?? "GET";
    const headers = new Headers(init.headers);
    const body = typeof init.body === "string" ? JSON.parse(init.body) : init.body ?? undefined;
    const prefix = path.startsWith("/gateway") ? "/gateway" : "";
    const canonical = path.slice(prefix.length);
    if (path === keystone || path === `/gateway${keystone}`) {
      sent.push({ method, path, headers, body, init });
      const reply = overrides.get("keystone")?.({ method, path, headers, body, init }, () => ({ status: 201, body: {} }))
        ?? (method === "DELETE" ? { status: 204, body: null } : { status: 201, body: {}, headers: { "X-Subject-Token": token } });
      return new Response(reply.body === null ? null : JSON.stringify(reply.body),
        { status: reply.status, headers: { "Content-Type": "application/json", ...reply.headers } });
    }
    const op = route(method, canonical);
    if (!op) throw new Error(`No contract operation for ${method} ${path}`);
    const id = op.definition.operationId as string;
    const record = { method, path, headers, body, init, operationId: id };
    sent.push(record);
    const problems = validateRequest(op, canonical, headers, body);
    if (headers.get("Authorization") !== `Bearer ${token}`) problems.push("missing bearer token");
    if (init.credentials !== "omit" || init.redirect !== "error") problems.push("unsafe fetch options");
    if (problems.length > 0) throw new Error(`${id} request violates the contract: ${problems.join("; ")}`);
    const fallback = (): Reply => {
      const { status, value } = example(id);
      return { status, body: values.has(id) ? values.get(id) : value };
    };
    const reply = overrides.get(id)?.(record, fallback) ?? fallback();
    const correlation = headers.get("X-Correlation-ID")!;
    if (reply.status < 300 && !values.has(id) && !overrides.has(id)) {
      // Defence in depth: the served example must itself satisfy the contract.
      expect(validateResponse(id, reply.status, reply.body)).toEqual([]);
    }
    const csv = typeof reply.body === "string";
    return new Response(csv ? (reply.body as string) : JSON.stringify(reply.body), {
      status: reply.status,
      headers: {
        "Content-Type": csv ? "text/csv; charset=utf-8" : "application/json",
        "X-Correlation-ID": correlation,
        ...(csv ? { "Cache-Control": "no-store" } : {}),
        ...reply.headers,
      },
    });
  };
  return { transport, sent, overrides, values };
}

function data<T>(result: DemoApiResponse<T>): T {
  if (!result.ok) throw new Error(`${result.error.code}: ${result.error.message}`);
  return result.data;
}

/** A schema-valid variant of an example (state fields the examples do not cover). */
function variant(id: string, patch: Record<string, unknown>): Record<string, unknown> {
  const value = { ...(example(id).value as Record<string, unknown>), ...patch };
  expect(validateResponse(id, 200, value)).toEqual([]);
  return value;
}

async function signedIn(server = fixtureServer()) {
  const api = createRestClient(defaultRestConfig, server.transport);
  data(await api.signInWithPassword({ username: "synthetic-teacher", password: "synthetic-only", projectId: "synthetic-project" }));
  return { api, server };
}

const review = (): ReviewSubmission => ({
  sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
  recognitionResultId: "synthetic-result", expectedRevision: 2, verification: "recognition_review",
  reason: "Synthetic complete review",
  resolutions: [
    { kind: "assigned", detectionId: "face-known", studentId: "SYN-001", reason: "Synthetic match" },
    { kind: "excluded", detectionId: "face-duplicate", reason: "Synthetic duplicate" },
    { kind: "excluded", detectionId: "face-unknown", reason: "Synthetic unknown" },
    { kind: "assigned", detectionId: "face-ambiguous", studentId: "SYN-005", reason: "Synthetic choice" },
  ],
  decisions: rosterOrder.map((studentId) => ["SYN-006", "SYN-004"].includes(studentId)
    ? { studentId, status: "A" as const, reason: "Synthetic absence", confirmedIndividually: true as const }
    : { studentId, status: "P" as const, reason: "Synthetic presence" }),
});

async function reviewedSession(api: RestClient) {
  const roster = data(await api.roster("synthetic-session"));
  const view = data(await api.review("synthetic-session", "synthetic-result"));
  const saved = data(await api.saveReview("synthetic-session", review()));
  return { roster, view, saved };
}

describe("REST client contract (OpenAPI v1 examples)", () => {
  it("signs in with a Keystone v3 password token and sends it only as a bearer to CIRRUS", async () => {
    const { api, server } = await signedIn();
    const identity = data(await api.me());
    expect(identity).toEqual({
      subjectId: "synthetic-reviewer", projectId: "synthetic-project", roles: ["teacher"], moduleIds: ["synthetic-module"],
    });
    const [login, me] = server.sent;
    expect(login.path).toBe(keystone);
    expect(login.headers.get("Authorization")).toBeNull();
    expect(login.body).toEqual({ auth: {
      identity: { methods: ["password"], password: { user: {
        name: "synthetic-teacher", domain: { name: "Default" }, password: "synthetic-only",
      } } },
      scope: { project: { id: "synthetic-project" } },
    } });
    expect(me.operationId).toBe("getCurrentIdentity");

    data(await api.signOut());
    const revoke = server.sent.at(-1)!;
    expect([revoke.method, revoke.headers.get("X-Subject-Token")]).toEqual(["DELETE", token]);
    expect((await api.me()).ok).toBe(false);
  });

  it("rejects a failed Keystone sign-in and a response without a subject token", async () => {
    const server = fixtureServer();
    const api = createRestClient(defaultRestConfig, server.transport);
    server.overrides.set("keystone", () => ({ status: 401, body: { error: { code: 401 } } }));
    const denied = await api.signInWithPassword({ username: "u", password: "wrong", projectId: "synthetic-project" });
    expect(denied.ok || denied.error.code).toBe("unauthenticated");
    server.overrides.set("keystone", () => ({ status: 201, body: {} }));
    const tokenless = await api.signInWithPassword({ username: "u", password: "p", projectId: "synthetic-project" });
    expect(tokenless.ok || tokenless.error.code).toBe("invalid_input");
  });

  it("creates a session bound to the current official roster and reads its snapshot", async () => {
    const { api, server } = await signedIn();
    const created = data(await api.createSession("synthetic-module"));
    expect(created).toMatchObject({ sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1, state: "draft" });
    const create = server.sent.find(({ operationId }) => operationId === "createAttendanceSession")!;
    expect(create.body).toEqual({ module_id: "synthetic-module", snapshot_id: "synthetic-roster", roster_version: 1 });
    expect(create.headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);

    expect(data(await api.sessions("synthetic-module")).map(({ sessionId }: AttendanceSession) => sessionId))
      .toEqual(["synthetic-session"]);
    const { roster } = data(await api.roster("synthetic-session"));
    expect(roster.students.map(({ id }) => id)).toEqual(rosterOrder);
    expect(server.sent.map(({ operationId }) => operationId)).toContain("getRosterSnapshot");
  });

  it("uploads and polls through the canonical photo and recognition operations", async () => {
    const { api, server } = await signedIn();
    const { session } = data(await api.roster("synthetic-session"));
    const signal = new AbortController().signal;
    const file = new File([new Uint8Array([0xff, 0xd8, 0xff])], "synthetic.jpg", { type: "image/jpeg" });
    const photo = data(await api.uploadPhoto("synthetic-session", file, "synthetic-key", "synthetic-correlation", signal));
    expect(photo.photo_id).toBe("synthetic-photo");
    server.overrides.set("discoverPhotoRecognitionJob", () => ({ status: 200, body: example("discoverPhotoRecognitionJob", "job-discovered").value }));
    const job = data(await api.discoverPhotoJob(photo, session, signal))!;
    server.overrides.set("getRecognitionJob", () => ({ status: 200, body: example("getRecognitionJob", "job-completed").value }));
    expect(data(await api.readPhotoJob(photo, session, job.job_id, signal))).toMatchObject({ status: "completed", result_id: "synthetic-result" });
    const upload = server.sent.find(({ operationId }) => operationId === "storeSessionPhoto")!;
    expect(upload.body).toBeInstanceOf(FormData);
    expect(upload.headers.get("Idempotency-Key")).toBe("synthetic-key");
  });

  it("reconciles, reviews, finalizes and exports the contract CSV in official order", async () => {
    const { api, server } = await signedIn();
    const { view, saved } = await reviewedSession(api);
    expect(view.revision).toBe(2);
    expect(view.rows.filter(({ attendance }) => attendance.kind === "proposed_presence").map(({ student }) => student.id))
      .toEqual(["SYN-001"]);
    expect(Object.fromEntries(view.flags.map(({ detectionId, reasons }) => [detectionId, reasons]))).toEqual({
      "face-known": ["duplicate_identity"], "face-duplicate": ["duplicate_identity"],
      "face-unknown": ["uncertain_identity"], "face-ambiguous": ["uncertain_identity"],
    });
    const reconcile = server.sent.find(({ operationId }) => operationId === "reconcileAttendance")!;
    expect(reconcile.body).toEqual({ recognition_result_id: "synthetic-result", expected_revision: 1 });
    const recorded = server.sent.find(({ operationId }) => operationId === "reviewAttendance")!;
    expect(recorded.body).toMatchObject({
      expected_revision: 2, recognition_result_id: "synthetic-result",
      resolutions: expect.arrayContaining([{ detection_id: "face-duplicate", student_id: null, reason: "Synthetic duplicate" }]),
    });
    expect(recorded.body).not.toHaveProperty("no_faces_reason");
    expect(saved).toMatchObject({ reviewId: "synthetic-review", revision: 3 });

    const finalized = data(await api.finalize("synthetic-session", {
      sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
      recognitionResultId: "synthetic-result", revision: saved.revision, reason: "Synthetic finalization",
      reviewId: saved.reviewId,
    }));
    expect(server.sent.at(-1)!.body).toEqual({ review_id: "synthetic-review", expected_revision: 3, reason: "Synthetic finalization" });
    expect(finalized.rows.map(({ student, status }) => `${student.id}:${status}`))
      .toEqual(["SYN-003:P", "SYN-001:P", "SYN-006:A", "SYN-002:P", "SYN-005:P", "SYN-004:A"]);

    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    const csv = data(await api.exportCsv("synthetic-session"));
    expect(new TextDecoder().decode(csv.bytes)).toBe(example("exportAttendance").value);
  });

  it("retries one logical finalization with the same Idempotency-Key after a lost response", async () => {
    const { api, server } = await signedIn();
    const { saved } = await reviewedSession(api);
    let calls = 0;
    server.overrides.set("finalizeAttendance", (_sent, fallback) =>
      ++calls === 1 ? { status: 503, body: { code: "dependency_unavailable", correlation_id: _sent.headers.get("X-Correlation-ID") } } : fallback());
    const input = {
      sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
      recognitionResultId: "synthetic-result", revision: saved.revision, reason: "Synthetic finalization",
      reviewId: saved.reviewId,
    };
    const lost = await api.finalize("synthetic-session", input);
    expect(lost.ok || lost.error.code).toBe("unavailable");
    data(await api.finalize("synthetic-session", input));
    const keys = server.sent.filter(({ operationId }) => operationId === "finalizeAttendance")
      .map(({ headers }) => headers.get("Idempotency-Key"));
    expect(keys).toHaveLength(2);
    expect(keys[1]).toBe(keys[0]);

    // A different action (another reason) is a new key; sign-out forgets every key.
    await api.finalize("synthetic-session", { ...input, reason: "Another synthetic reason" });
    data(await api.signOut());
    data(await api.signInWithPassword({ username: "u", password: "p", projectId: "synthetic-project" }));
    data(await api.roster("synthetic-session"));
    data(await api.review("synthetic-session", "synthetic-result"));
    data(await api.saveReview("synthetic-session", review()));
    await api.finalize("synthetic-session", input);
    const all = server.sent.filter(({ operationId }) => operationId === "finalizeAttendance")
      .map(({ headers }) => headers.get("Idempotency-Key"));
    expect(new Set(all).size).toBe(3);
  });

  it("reuses the review key on retry and issues a new one when the review changes", async () => {
    const { api, server } = await signedIn();
    data(await api.roster("synthetic-session"));
    data(await api.review("synthetic-session", "synthetic-result"));
    let calls = 0;
    server.overrides.set("reviewAttendance", (sent, fallback) =>
      ++calls === 1 ? { status: 503, body: { code: "dependency_unavailable", correlation_id: sent.headers.get("X-Correlation-ID") } } : fallback());
    expect((await api.saveReview("synthetic-session", review())).ok).toBe(false);
    data(await api.saveReview("synthetic-session", review()));
    data(await api.saveReview("synthetic-session", { ...review(), reason: "Synthetic revised review" }));
    const [first, retry, changed] = server.sent.filter(({ operationId }) => operationId === "reviewAttendance")
      .map(({ headers }) => headers.get("Idempotency-Key"));
    expect(retry).toBe(first);
    expect(changed).not.toBe(first);
  });

  it("uses the caller's key for session creation so only a retry can replay it", async () => {
    const { api, server } = await signedIn();
    data(await api.createSession("synthetic-module", "synthetic-attempt"));
    data(await api.createSession("synthetic-module", "synthetic-attempt"));
    data(await api.createSession("synthetic-module"));
    data(await api.createSession("synthetic-module"));
    const keys = server.sent.filter(({ operationId }) => operationId === "createAttendanceSession")
      .map(({ headers }) => headers.get("Idempotency-Key"));
    expect(keys.slice(0, 2)).toEqual(["synthetic-attempt", "synthetic-attempt"]);
    expect(new Set(keys.slice(2)).size).toBe(2);
    expect(keys[2]).not.toBe("synthetic-attempt");
  });

  it("maps a stale review revision to stale_review", async () => {
    const { api, server } = await signedIn();
    data(await api.roster("synthetic-session"));
    data(await api.review("synthetic-session", "synthetic-result"));
    server.overrides.set("reviewAttendance", ({ headers }) => ({
      status: 409, body: { code: "conflict", correlation_id: headers.get("X-Correlation-ID") },
    }));
    const stale = await api.saveReview("synthetic-session", review());
    expect(stale.ok || stale.error.code).toBe("stale_review");
  });

  it("requires a recorded review before finalizing", async () => {
    const { api, server } = await signedIn();
    const result = await api.finalize("synthetic-session", {
      sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
      recognitionResultId: "synthetic-result", revision: 3, reason: "Synthetic finalization",
    });
    expect(result.ok || result.error.code).toBe("review_required");
    expect(server.sent.some(({ operationId }) => operationId === "finalizeAttendance")).toBe(false);
  });

  it("clears the token on 401 and stops sending it", async () => {
    const { api, server } = await signedIn();
    server.overrides.set("getAttendanceSession", ({ headers }) => ({
      status: 401, body: { code: "unauthenticated", correlation_id: headers.get("X-Correlation-ID") },
    }));
    const denied = await api.roster("synthetic-session");
    expect(denied.ok || denied.error.code).toBe("unauthenticated");
    server.overrides.delete("getAttendanceSession");
    const unsigned = await api.roster("synthetic-session");
    expect(unsigned.ok).toBe(false);
    expect(server.sent.at(-1)!.headers.get("Authorization")).toBeNull();
  });

  it("rejects responses that echo another correlation ID", async () => {
    const { api, server } = await signedIn();
    server.overrides.set("getAttendanceSession", (_sent, fallback) => ({ ...fallback(), headers: { "X-Correlation-ID": "other" } }));
    const result = await api.roster("synthetic-session");
    expect(result.ok || result.error.code).toBe("invalid_response");
  });

  it("rejects a reconciliation bound to another session or a result inconsistent with its outcome", async () => {
    const { api, server } = await signedIn();
    data(await api.roster("synthetic-session"));
    server.overrides.set("getAttendanceReconciliation", (_sent, fallback) => {
      const reply = fallback();
      return { ...reply, body: { ...(reply.body as object), session_id: "synthetic-other" } };
    });
    const foreign = await api.review("synthetic-session", "synthetic-result");
    expect(foreign.ok || foreign.error.code).toBe("invalid_response");

    server.overrides.delete("getAttendanceReconciliation");
    const failed = example("getRecognitionResult", "result-failed").value as Record<string, unknown>;
    const inconsistent = { ...failed, detections: [{ detection_id: "face-known", assessment: "reliable", candidates: ["SYN-001"] }] };
    expect(validateResponse("getRecognitionResult", 200, inconsistent)).not.toEqual([]);
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "review_required", revision: 2 }));
    server.overrides.set("getRecognitionResult", () => ({ status: 200, body: inconsistent }));
    const result = await api.review("synthetic-session");
    expect(result.ok || result.error.code).toBe("invalid_response");
  });

  it("rejects an export that is not finalized, not no-store or not in roster order", async () => {
    const { api, server } = await signedIn();
    const draft = await api.exportCsv("synthetic-session");
    expect(draft.ok || draft.error.code).toBe("not_finalized");
    expect(server.sent.some(({ operationId }) => operationId === "exportAttendance")).toBe(false);

    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    server.overrides.set("exportAttendance", (_sent, fallback) => ({ ...fallback(), headers: { "Cache-Control": "private" } }));
    const cached = await api.exportCsv("synthetic-session");
    expect(cached.ok || cached.error.code).toBe("invalid_response");

    const [header, ...rows] = (example("exportAttendance").value as string).trimEnd().split("\n");
    server.overrides.set("exportAttendance", () => ({ status: 200, body: [header, ...rows.reverse()].join("\n") + "\n" }));
    const reordered = await api.exportCsv("synthetic-session");
    expect(reordered.ok || reordered.error.code).toBe("invalid_response");
  });

  it("rebases every service call onto a configured API base", async () => {
    const server = fixtureServer();
    const api = createRestClient({ ...defaultRestConfig, apiBase: "/gateway/api/v1", keystoneBase: "/gateway/identity/v3" }, server.transport);
    data(await api.signInWithPassword({ username: "u", password: "p", projectId: "synthetic-project" }));
    data(await api.me());
    data(await api.roster("synthetic-session"));
    expect(server.sent.map(({ path }) => path)).toEqual([
      "/gateway/identity/v3/auth/tokens", "/gateway/api/v1/auth/me",
      "/gateway/api/v1/attendance/sessions/synthetic-session", "/gateway/api/v1/students/rosters/synthetic-roster",
    ]);
  });

  it("uses only operations that exist in the v1 contracts", () => {
    for (const id of ["getCurrentIdentity", "listModules", "getCurrentOfficialRoster", "getRosterSnapshot",
      "createAttendanceSession", "getAttendanceSession", "storeSessionPhoto", "reconcileAttendance",
      "getAttendanceReconciliation", "reviewAttendance", "finalizeAttendance", "exportAttendance",
      "discoverPhotoRecognitionJob", "getRecognitionJob", "getRecognitionResult"]) {
      expect(operation(id).definition.operationId).toBe(id);
    }
  });
});
