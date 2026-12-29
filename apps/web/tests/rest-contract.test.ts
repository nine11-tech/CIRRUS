// Contract tests for the REST client (VITE_API_MODE=rest). Every request is
// routed to its OpenAPI v1 operation and checked against the contract's
// parameters and request schema; every response is that operation's own
// documented example, itself validated against the response schema.
import { describe, expect, it, vi } from "vitest";
import { exportFilename, readExportCsv } from "../src/api/rest-contract.js";
import { initialDraft, reviewSubmission } from "../src/features/attendance/replay-state.js";
import { createRestClient } from "../src/api/rest-client.js";
import { defaultRestConfig } from "../src/api/rest-config.js";
import type { RestClient } from "../src/api/rest-client.js";
import type { ReviewSubmission } from "../src/api/demo-contract.js";
import type { AttendanceSession, DemoApiResponse } from "../src/api/types.js";
import { example, operation, route, validateRequest, validateResponse } from "./openapi-fixture.js";

const token = crypto.randomUUID();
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
  overrides.set("getCurrentAttendanceReview", ({ headers }) => {
    const session = values.get("getAttendanceSession") as { state: string; revision: number } | undefined;
    if (session?.state === "finalized") {
      const complete = example("getCurrentAttendanceReview", "resume-complete-unfinalized-review").value as object;
      return { status: 200, body: { ...complete, state: "finalized", revision: session.revision, current_revision: session.revision } };
    }
    return {
      status: 404, body: { code: "not_found", correlation_id: headers.get("X-Correlation-ID") },
    };
  });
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

  it("replays a lost session creation with the original body after the roster changed", async () => {
    const { server } = await signedIn();
    // Attendance semantics: a committed key replays the same body and refuses a different one.
    const receipts = new Map<string, string>();
    let loseNext = true;
    const api = createRestClient(defaultRestConfig, async (path, init) => {
      const response = await server.transport(path, init);
      if (init.method === "POST" && path.endsWith("/sessions") && response.status === 201 && loseNext) {
        loseNext = false;
        throw new TypeError("response lost after commit");
      }
      return response;
    });
    data(await api.signInWithPassword({ username: "synthetic-teacher", password: "synthetic-only", projectId: "synthetic-project" }));
    server.overrides.set("createAttendanceSession", ({ headers, body }, fallback) => {
      const key = headers.get("Idempotency-Key")!;
      const text = JSON.stringify(body);
      if (receipts.has(key) && receipts.get(key) !== text) {
        return { status: 409, body: { code: "conflict", correlation_id: headers.get("X-Correlation-ID") } };
      }
      receipts.set(key, text);
      const { snapshot_id, roster_version } = body as { snapshot_id: string; roster_version: number };
      return { status: 201, body: { ...(fallback().body as object), snapshot_id, roster_version } };
    });
    const lost = await api.createSession("synthetic-module", "synthetic-attempt");
    expect(lost.ok || lost.error.code).toBe("unavailable");

    // The administration publishes a new official roster between the two tries.
    server.values.set("getCurrentOfficialRoster", variant("getCurrentOfficialRoster",
      { snapshot_id: "synthetic-roster-2", roster_version: 2 }));
    const replayed = data(await api.createSession("synthetic-module", "synthetic-attempt"));
    expect(replayed).toMatchObject({ snapshotId: "synthetic-roster", rosterVersion: 1 });
    const operations = (id: string) => server.sent.filter(({ operationId }) => operationId === id);
    const [first, retry] = operations("createAttendanceSession");
    expect(retry.init.body).toBe(first.init.body);
    expect(retry.headers.get("Idempotency-Key")).toBe(first.headers.get("Idempotency-Key"));
    expect(operations("getCurrentOfficialRoster")).toHaveLength(1);

    // A new action by the teacher has its own key and binds the new roster.
    expect(data(await api.createSession("synthetic-module"))).toMatchObject({ snapshotId: "synthetic-roster-2", rosterVersion: 2 });
    const fresh = operations("createAttendanceSession")[2];
    expect(fresh.headers.get("Idempotency-Key")).not.toBe("synthetic-attempt");
    expect(operations("getCurrentOfficialRoster")).toHaveLength(2);
  });

  it("reads the roster again when the first try failed before a body was sent", async () => {
    const { api, server } = await signedIn();
    server.overrides.set("getCurrentOfficialRoster", ({ headers }) => ({
      status: 503, body: { code: "dependency_unavailable", correlation_id: headers.get("X-Correlation-ID") },
    }));
    expect((await api.createSession("synthetic-module", "synthetic-attempt")).ok).toBe(false);
    expect(server.sent.some(({ operationId }) => operationId === "createAttendanceSession")).toBe(false);
    server.overrides.delete("getCurrentOfficialRoster");
    data(await api.createSession("synthetic-module", "synthetic-attempt"));
  });

  it("refuses to reuse a session key for another module", async () => {
    const { api, server } = await signedIn();
    data(await api.createSession("synthetic-module", "synthetic-attempt"));
    const sent = server.sent.length;
    const reused = await api.createSession("synthetic-other-module", "synthetic-attempt");
    expect(reused.ok || reused.error.code).toBe("invalid_input");
    expect(server.sent).toHaveLength(sent);
  });

  it("reports setup failures without demo wording", async () => {
    const { api, server } = await signedIn();
    for (const [status, message] of [[503, "The CIRRUS API is unavailable. Try again."],
      [418, "The CIRRUS API returned an unexpected response."]] as const) {
      server.overrides.set("getRosterSnapshot", ({ headers }) => ({
        status, body: { code: "synthetic", correlation_id: headers.get("X-Correlation-ID") },
      }));
      const result = await api.roster("synthetic-session");
      expect(result.ok || result.error.message).toBe(message);
    }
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
      "getAttendanceReconciliation", "getCurrentAttendanceReview", "saveAttendanceReviewDraft", "reviewAttendance", "finalizeAttendance", "exportAttendance",
      "discoverPhotoRecognitionJob", "getRecognitionJob", "getRecognitionResult"]) {
      expect(operation(id).definition.operationId).toBe(id);
    }
  });
});

describe("REST saved work", () => {
  const id = "synthetic-session";
  const partial = {
    ...review(), decisions: [{ studentId: "SYN-003", status: "P" as const, reason: "Synthetic human presence confirmation" }],
    resolutions: [], reason: "Synthetic partial review",
  };
  const current = "getCurrentAttendanceReview";
  const put = "saveAttendanceReviewDraft";

  async function reopen(complete = false) {
    const { server, api } = await signedIn();
    server.values.set("getAttendanceSession", variant("getAttendanceSession", {
      state: complete ? "reviewed" : "review_required", revision: 3,
    }));
    server.values.set("getAttendanceReconciliation", variant("getAttendanceReconciliation", { revision: 3 }));
    server.overrides.delete(current);
    if (complete) server.values.set(current, example(current, "resume-complete-unfinalized-review").value);
    return { api, server };
  }

  it("saves only reasoned entries, resumes them in a fresh client and requires more work before submission", async () => {
    const first = await signedIn();
    const view = data(await first.api.review(id, "synthetic-result"));
    expect(view.savedReview).toBeNull();
    const blank = initialDraft(view);
    const draft = { ...blank, reason: partial.reason, decisions: { ...blank.decisions,
      "SYN-003": { status: "P" as const, reason: partial.decisions[0].reason, confirmed: false },
    } };
    expect(reviewSubmission(view, draft, true)).toEqual({ ok: true, input: partial });
    expect(reviewSubmission(view, { ...draft, decisions: { ...draft.decisions,
      "SYN-003": { status: "A", reason: "Absent", confirmed: false },
    } }, true).ok).toBe(false);
    const saved = data(await first.api.saveDraft(id, partial));
    expect(first.server.sent.at(-1)?.method).toBe("PUT");
    expect(saved.revision).toBe(3);
    const { api } = await reopen();
    const resumed = data(await api.review(id));
    expect(initialDraft(resumed)).toEqual(draft);
    expect(reviewSubmission(resumed, draft).ok).toBe(false);
    expect(reviewSubmission(resumed, draft, true)).toEqual({ ok: true, input: { ...partial, expectedRevision: 3 } });
    expect((await api.finalize(id, { ...partial, revision: 3, reviewId: saved.reviewId })).ok).toBe(false);
  });

  it("resumes the complete receipt without requesting a new reconciliation and refuses another review ID", async () => {
    const { api, server } = await reopen(true);
    const view = data(await api.review(id));
    expect(server.sent.some((s) => s.operationId === "getAttendanceReconciliation")).toBe(false);
    const input = { ...review(), revision: 3, reviewId: view.savedReview?.reviewId };
    expect((await api.finalize(id, { ...input, reviewId: "older" })).ok).toBe(false);
    expect((await api.finalize(id, { ...input, revision: 2 })).ok).toBe(false);
    expect(data(await api.finalize(id, input)).rows).toHaveLength(6);
    expect(server.sent.filter((s) => s.operationId === "finalizeAttendance")).toHaveLength(1);
  });

  it.each([
    [401, "unauthenticated", "unauthenticated"], [403, "forbidden", "forbidden"],
    [404, "not_found", "not_found"], [412, "precondition_failed", "stale_review"],
    [409, "conflict", "stale_review"], [0, "", "unavailable"],
  ] as const)("keeps draft input and retry key after %i", async (status, code, expected) => {
    const { server, api } = await signedIn();
    server.overrides.set(put, ({ headers }) => {
      if (!status) throw new TypeError("offline");
      return { status, body: { code, correlation_id: headers.get("X-Correlation-ID") } };
    });
    const before = structuredClone(partial);
    const result = await api.saveDraft(id, partial);
    expect(result.ok || result.error.code).toBe(expected);
    expect(partial).toEqual(before);
    server.overrides.delete(put);
    if (status === 401) data(await api.signInWithPassword({ username: "u", password: "p", projectId: "synthetic-project" }));
    data(await api.saveDraft(id, partial));
    const keys = server.sent.filter((s) => s.operationId === put).map((s) => s.headers.get("Idempotency-Key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
  });

  it.each([{ session_id: "foreign" }, { recognition_result_id: "other" }, { current_revision: 4 },
    { snapshot_id: "other" }, { state: "stale" }, { decisions: [{ student_id: "other", status: "P", reason: "x" }] },
  ])("does not rebind mismatched saved work %j", async (patch) => {
    const { api, server } = await reopen();
    server.values.set(current, variant(current, patch));
    expect((await api.review(id)).ok).toBe(false);
  });

  it("warns about a stale draft and starts the current revision without rebinding its entries", async () => {
    const { api, server } = await reopen();
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "review_required", revision: 4 }));
    server.values.set("getAttendanceReconciliation", variant("getAttendanceReconciliation", { revision: 4 }));
    server.values.set(current, example(current, "resume-stale-review").value);
    const view = data(await api.review(id));
    expect(view).toMatchObject({ savedState: "stale", revision: 4, savedReview: null });
    expect(initialDraft(view).decisions["SYN-003"].status).toBe("");
  });

  it.each([401, 403, 503])("never treats a failed review read (%i) as an empty review", async (status) => {
    const { api, server } = await reopen();
    server.overrides.set(current, () => ({ status, body: {} }));
    expect((await api.review(id)).ok).toBe(false);
  });

  it("rejects a draft receipt for another result", async () => {
    const { api, server } = await signedIn();
    server.values.set(put, variant(put, { recognition_result_id: "other" }));
    expect((await api.saveDraft(id, partial)).ok).toBe(false);
  });

  it("rejects a path instead of a session ID before making a request", async () => {
    const { api, server } = await signedIn();
    expect((await api.roster("..")).ok).toBe(false);
    expect(server.sent).toHaveLength(1);
  });

  it("uses the server filename on a reopened finalized session", async () => {
    const { api, server } = await signedIn();
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    server.overrides.set("exportAttendance", (_, fallback) => ({
      ...fallback(), headers: { "Content-Disposition": 'attachment; filename="Class 3.csv"' },
    }));
    expect(data(await api.exportCsv(id)).filename).toBe("Class 3.csv");
  });

  it.each([null, "attachment", 'attachment; filename="../x.csv"', "attachment; filename=bad.exe",
    "attachment; filename*=UTF-8''%zz.csv", "attachment; filename=CON.csv", "attachment; filename=x\u202ey.csv",
  ])("uses a safe fallback for %s", (header) => {
    expect(exportFilename(header)).toBe("attendance.csv");
  });

  it("prefers the encoded UTF-8 filename", () => {
    expect(exportFilename("attachment; filename=x.csv; filename*=UTF-8''S%C3%A9ance.csv")).toBe("Séance.csv");
  });
});

describe("R1 audit deadlines and logout", () => {
  it("bounds sign-in, setup reads, lifecycle calls and revocation", async () => {
    const { api, server } = await signedIn();
    data(await api.me());
    data(await api.roster("synthetic-session"));
    data(await api.signOut());
    expect(server.sent.every(({ init }) => init.signal instanceof AbortSignal)).toBe(true);
  });

  it.each([401, 503, 200, "network"])("clears local access but warns on DELETE %s", async (status) => {
    const { api, server } = await signedIn();
    server.overrides.set("keystone", () => {
      if (status === "network") throw new TypeError("offline");
      return { status: Number(status), body: null };
    });
    const result = await api.signOut();
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.error.message).toMatch(/locally.*revocation/i);
    await api.me();
    expect(server.sent.at(-1)!.headers.has("Authorization")).toBe(false);
  });

  it("keeps upload and finalize keys on deadline retries", async () => {
    const { api, server } = await signedIn();
    const { saved } = await reviewedSession(api);
    const file = new File(["synthetic"], "sample.jpg", { type: "image/jpeg" });
    const upload = () => api.uploadPhoto("synthetic-session", file, "attempt-key", "synthetic-correlation", new AbortController().signal);
    const finalize = () => api.finalize("synthetic-session", {
      sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
      recognitionResultId: "synthetic-result", revision: saved.revision, reviewId: saved.reviewId, reason: "Synthetic finalization",
    });
    for (const [id, send] of [["storeSessionPhoto", upload], ["finalizeAttendance", finalize]] as const) {
      const clock = vi.spyOn(AbortSignal, "timeout").mockImplementation(() => AbortSignal.abort(new DOMException("deadline", "TimeoutError")));
      try {
        server.overrides.set(id, ({ init }, fallback) => {
          init.signal?.throwIfAborted();
          return fallback();
        });
        const result = await send();
        expect(result.ok || result.error.code).toBe("unavailable");
      } finally {
        clock.mockRestore();
        server.overrides.delete(id);
      }
      expect((await send()).ok).toBe(true);
      const keys = server.sent.filter((s) => s.operationId === id).map((s) => s.headers.get("Idempotency-Key"));
      expect(keys).toHaveLength(2);
      expect(keys[0]).toBeTruthy();
      expect(keys[1]).toBe(keys[0]);
    }
  });
});

describe("R1 audit CSV", () => {
  it.each(["Another student", "Example,extra", "=1+1", '"unterminated'])("rejects substituted cells %s", async (name) => {
    const { api, server } = await signedIn();
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    server.values.set("exportAttendance", (example("exportAttendance").value as string).replace("Synthetic Student Gamma", name));
    const result = await api.exportCsv("synthetic-session");
    expect(result.ok || result.error.code).toBe("invalid_response");
  });

  it("checks decisions again when reopening a finalized session", async () => {
    const { api, server } = await signedIn();
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    server.values.set("exportAttendance", (example("exportAttendance").value as string).replace(",P\n", ",A\n"));
    expect((await api.exportCsv("synthetic-session")).ok).toBe(false);
  });

  it("rejects a flipped final mark even with the correct name and ID", async () => {
    const { api, server } = await signedIn();
    const { saved } = await reviewedSession(api);
    data(await api.finalize("synthetic-session", {
      sessionId: "synthetic-session", snapshotId: "synthetic-roster", rosterVersion: 1,
      recognitionResultId: "synthetic-result", revision: saved.revision, reviewId: saved.reviewId, reason: "Synthetic finalization",
    }));
    server.values.set("getAttendanceSession", variant("getAttendanceSession", { state: "finalized", revision: 4 }));
    server.values.set("exportAttendance", (example("exportAttendance").value as string).replace(",P\n", ",A\n"));
    expect((await api.exportCsv("synthetic-session")).ok).toBe(false);
  });
});

it("preserves quoted names and the server's formula escaping byte for byte", () => {
  const csv = 'student_id,student_name,status\nS1,"O""Neil, Pat",P\nS2,\'=Example,P\n';
  const students = [{ id: "S1", name: 'O"Neil, Pat' }, { id: "S2", name: "=Example" }];
  const decisions = students.map(({ id }) => ({ studentId: id, status: "P" as const, reason: "Checked" }));
  expect(readExportCsv(csv, students, decisions)).toBe(csv);
  expect(() => readExportCsv(csv.replace("'=", "="), students, decisions)).toThrow();
});

describe("R1 audit upload deadline", () => {
  it("gives photo upload a longer deadline than other requests and job polls", async () => {
    const { api } = await signedIn();
    const { session } = data(await api.roster("synthetic-session"));
    const timeout = vi.spyOn(AbortSignal, "timeout");
    const effective = async (send: () => Promise<unknown>) => {
      timeout.mockClear();
      await send();
      return Math.min(...timeout.mock.calls.map(([ms]) => ms));
    };
    try {
      const signal = new AbortController().signal;
      const file = new File(["synthetic"], "sample.jpg", { type: "image/jpeg" });
      const read = await effective(() => api.me());
      const upload = await effective(() => api.uploadPhoto("synthetic-session", file, "synthetic-key", "synthetic-correlation", signal));
      const photo = data(await api.uploadPhoto("synthetic-session", file, "synthetic-key", "synthetic-correlation", signal));
      const poll = await effective(() => api.discoverPhotoJob(photo, session, signal));
      expect(read).toBe(15_000);
      expect(upload).toBe(60_000);
      expect(poll).toBe(5_000);
    } finally {
      timeout.mockRestore();
    }
  });
});

describe("R1 audit CSV parsing", () => {
  const students = [{ id: "S1", name: 'O"Neil, Pat' }, { id: "S2", name: "=Example" }, { id: "S3", name: "Line\rBreak" }];
  const decisions = [
    { studentId: "S1", status: "P" as const, reason: "Checked" },
    { studentId: "S2", status: "A" as const, reason: "Checked", confirmedIndividually: true as const },
    { studentId: "S3", status: "P" as const, reason: "Checked" },
  ];
  const header = "student_id,student_name,status\n";
  const minimal = header + 'S1,"O""Neil, Pat",P\nS2,\'=Example,A\n"S3","Line\rBreak","P"\n';

  it("accepts the server encoding and any standard escaping of the same rows, unchanged", () => {
    expect(readExportCsv(minimal, students, decisions)).toBe(minimal);
    const quoted = header + '"S1","O""Neil, Pat","P"\n"S2","\'=Example","A"\n"S3","Line\rBreak","P"\n';
    expect(readExportCsv(quoted, students, decisions)).toBe(quoted);
  });

  it.each([
    ["an extra field", minimal.replace("S1,\"O\"\"Neil, Pat\",P", "S1,\"O\"\"Neil, Pat\",P,x")],
    ["a missing field", minimal.replace("S2,'=Example,A", "S2,A")],
    ["an extra student", minimal + "S4,Extra,P\n"],
    ["a missing student", minimal.replace("S2,'=Example,A\n", "")],
    ["a duplicate student", minimal.replace("S2,'=Example,A\n", "S2,'=Example,A\nS2,'=Example,A\n")],
    ["a reordered roster", header + "S2,'=Example,A\nS1,\"O\"\"Neil, Pat\",P\n\"S3\",\"Line\rBreak\",\"P\"\n"],
    ["a changed decision", minimal.replace("'=Example,A", "'=Example,P")],
    ["a changed name", minimal.replace("'=Example", "Other")],
    ["an unescaped formula", minimal.replace("'=Example", "=Example")],
    ["an unterminated quote", minimal.replace('"S3","Line', '"S3,"Line')],
    ["a changed header", minimal.replace("student_name", "name")],
    ["a missing final newline", minimal.slice(0, -1)],
  ])("rejects %s", (_case, body) => {
    expect(() => readExportCsv(body, students, decisions)).toThrow();
  });

  it("rejects decisions that do not cover the roster exactly once", () => {
    expect(() => readExportCsv(minimal, students, decisions.slice(1))).toThrow();
    expect(() => readExportCsv(minimal, students, [...decisions, { ...decisions[0], status: "A", confirmedIndividually: true }])).toThrow();
  });
});
