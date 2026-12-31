import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { setupServer } from "msw/node";
import { createDemoClient } from "../src/api/demo-client.js";
import { object } from "../src/api/demo-contract.js";
import { authMePath, isTeacherOnly, studentsModulesPath } from "../src/api/teacher-setup-contract.js";
import type { DemoApiResponse } from "../src/api/types.js";
import { createAttendanceState } from "../src/mocks/attendance-state.js";
import { exampleOfficialRoster, loadSyntheticFixtures } from "../src/mocks/fixtures.js";
import { createDemoHandlers } from "../src/mocks/handlers.js";

const origin = "http://127.0.0.1:5173";
const moduleId = "synthetic-module";
const rosterPath = studentsModulesPath + "/" + moduleId + "/rosters/current";
const rosterIds = ["SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004"];
const server = setupServer();

function fixtures(options?: Parameters<typeof createAttendanceState>[0]) {
  let issued = 0;
  server.resetHandlers(...createDemoHandlers(createAttendanceState({
    issueHandle: () => "setup-test-" + ++issued,
    ...options,
  }), origin));
}

type Transport = NonNullable<Parameters<typeof createDemoClient>[0]>;
const request: Transport = (path, options) => fetch(new URL(path, origin), options);

function value<T>(result: DemoApiResponse<T>): T {
  if (!result.ok) throw new Error(result.error.message);
  return result.data;
}

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterAll(() => server.close());
beforeEach(() => fixtures());
afterEach(() => server.resetHandlers());

describe("contract-shaped teacher setup reads", () => {
  it("validates Auth and Students responses and sends the required headers", async () => {
    const correlations: string[] = [];
    const paths: string[] = [];
    const api = createDemoClient(async (path, options) => {
      const response = await request(path, options);
      if (path.startsWith("/api/v1/")) {
        const headers = new Headers(options.headers);
        const correlation = headers.get("X-Correlation-ID");
        if (!correlation) throw new Error("Missing correlation ID");
        expect(headers.get("Authorization")).toBe("Bearer setup-test-1");
        expect(response.headers.get("X-Correlation-ID")).toBe(correlation);
        expect(options.credentials).toBe("omit");
        expect(options.cache).toBe("no-store");
        correlations.push(correlation);
        paths.push(path);
      }
      return response;
    });
    value(await api.signIn("synthetic-reviewer"));
    const identity = value(await api.me());
    expect(identity).toEqual({
      subjectId: "synthetic-reviewer", projectId: "synthetic-project",
      roles: ["teacher"], moduleIds: [moduleId],
    });
    expect(value(await api.authorizedModules(identity.moduleIds)).map(({ id }) => id)).toEqual([moduleId]);
    const roster = value(await api.currentOfficialRoster(moduleId));
    expect(roster).toMatchObject({
      id: "synthetic-roster", moduleId, version: 1,
      sourceId: "synthetic-administration", capturedAt: "2026-01-01T09:00:00Z",
    });
    expect(roster.students.map(({ id }) => id)).toEqual(rosterIds);
    expect(paths).toEqual([authMePath, studentsModulesPath, rosterPath]);
    expect(new Set(correlations).size).toBe(3);
  });

  it("distinguishes an expired handle, denied scope and an authorized empty list", async () => {
    const api = createDemoClient(request);
    expect(await api.me()).toMatchObject({ ok: false, error: { code: "unauthenticated" } });
    value(await api.signIn("synthetic-reviewer"));
    for (const id of ["synthetic-cross-project-module", "synthetic-unknown-module"]) {
      expect(await api.currentOfficialRoster(id)).toMatchObject({ ok: false, error: { code: "forbidden" } });
    }
    expect((await request("/demo-api/reset", {
      method: "POST", headers: { Authorization: "Bearer setup-test-1" },
    })).ok).toBe(true);
    expect(await api.me()).toMatchObject({ ok: false, error: { code: "unauthenticated" } });
    value(await api.signIn("synthetic-unassigned"));
    const identity = value(await api.me());
    expect(value(await api.authorizedModules(identity.moduleIds))).toEqual([]);
    expect(await api.currentOfficialRoster(moduleId)).toMatchObject({ ok: false, error: { code: "forbidden" } });
  });

  it.each([
    { items: [], accepted: true },
    { items: [{ module_id: "synthetic-cross-project-module", module_name: "Synthetic cross-project module" }], accepted: false },
  ])("checks Students visibility against the verified module scope (%j)", async ({ items, accepted }) => {
    const api = createDemoClient(async (path, options) => {
      if (path !== studentsModulesPath) return request(path, options);
      const response = await request(path, options);
      // An assigned module can be absent when the caller lacks the Students action grant.
      const actual = object(await response.json(), "authorized modules");
      const listed = accepted ? items : [...actual.items as unknown[], ...items];
      return Response.json({ items: listed }, { headers: response.headers });
    });
    value(await api.signIn("synthetic-reviewer"));
    const identity = value(await api.me());
    const result = await api.authorizedModules(identity.moduleIds);
    if (accepted) {
      expect(value(result)).toEqual([]);
    } else {
      expect(result).toMatchObject({ ok: false, error: { code: "invalid_response" } });
    }
  });

  it("returns a missing roster only for an authorized lookup", async () => {
    fixtures({ currentRoster: null });
    const api = createDemoClient(request);
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.currentOfficialRoster(moduleId)).toMatchObject({ ok: false, error: { code: "not_found" } });
    expect(await api.currentOfficialRoster("synthetic-cross-project-module"))
      .toMatchObject({ ok: false, error: { code: "forbidden" } });
  });

  it("rejects a successful roster response with a mismatched correlation header", async () => {
    const api = createDemoClient(async (path, options) => {
      const response = await request(path, options);
      if (path !== rosterPath || response.status !== 200) return response;
      const headers = new Headers(response.headers);
      headers.set("X-Correlation-ID", "synthetic-unrelated-correlation");
      return new Response(response.body, { status: response.status, headers });
    });
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.currentOfficialRoster(moduleId)).toMatchObject({ ok: false, error: { code: "invalid_response" } });
  });

  it("rejects a roster 404 with a mismatched error-body correlation ID", async () => {
    fixtures({ currentRoster: null });
    const api = createDemoClient(async (path, options) => {
      const response = await request(path, options);
      if (path !== rosterPath || response.status !== 404) return response;
      const body = object(await response.json(), "missing roster error");
      return Response.json({ ...body, correlation_id: "synthetic-unrelated-correlation" }, {
        status: response.status, headers: response.headers,
      });
    });
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.currentOfficialRoster(moduleId)).toMatchObject({ ok: false, error: { code: "invalid_response" } });
  });

  it("uses the published roster independently of the attendance session", async () => {
    const current = exampleOfficialRoster(loadSyntheticFixtures().roster);
    fixtures({ currentRoster: { ...current, id: "synthetic-roster-v2", version: 2, students: current.students.slice(1) } });
    const api = createDemoClient(request);
    value(await api.signIn("synthetic-reviewer"));
    expect(value(await api.currentOfficialRoster(moduleId))).toMatchObject({ id: "synthetic-roster-v2", version: 2 });
    const { session, roster } = value(await api.roster("synthetic-session"));
    expect(session).toMatchObject({ snapshotId: "synthetic-roster", rosterVersion: 1 });
    expect(roster.students.map(({ id }) => id)).toEqual(rosterIds);
  });

  it.each([
    { module_id: "synthetic-cross-project-module" }, { official: false }, { current: false },
    { students: [] }, { students: [
      { student_id: "SYN-001", student_name: "Synthetic Student Alpha" },
      { student_id: "SYN-001", student_name: "Synthetic Student Alpha duplicate" },
    ] },
    { source_id: undefined }, { captured_at: "2026-02-30T09:00:00Z" }, { roster_version: 0 },
  ])("rejects an invalid official roster response (%j)", async (change) => {
    const api = createDemoClient(async (path, options) => {
      const response = await request(path, options);
      if (path !== rosterPath) return response;
      return Response.json({ ...object(await response.json(), "current roster"), ...change }, { headers: response.headers });
    });
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.currentOfficialRoster(moduleId)).toMatchObject({ ok: false, error: { code: "invalid_response" } });
  });

  it("rejects a session roster with a mismatched snapshot version", async () => {
    const api = createDemoClient(async (path, options) => {
      const response = await request(path, options);
      if (!path.endsWith("/synthetic-session/roster")) return response;
      const envelope = object(await response.json(), "demo response");
      const data = object(envelope.data, "session roster");
      const roster = object(data.roster, "roster");
      roster.version = 2;
      return Response.json(envelope);
    });
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.roster("synthetic-session")).toMatchObject({ ok: false });
  });

  it("accepts recovery after network and dependency failures without exposing the response text", async () => {
    let attempts = 0;
    const api = createDemoClient(async (path, options) => {
      if (path === rosterPath) {
        attempts++;
        if (attempts === 1) throw new TypeError("synthetic network failure");
        if (attempts === 2) return new Response("synthetic internal detail", { status: 503 });
      }
      return request(path, options);
    });
    value(await api.signIn("synthetic-reviewer"));
    for (let attempt = 0; attempt < 2; attempt++) {
      expect(await api.currentOfficialRoster(moduleId)).toEqual({
        ok: false, error: { code: "unavailable", message: "The synthetic demo API is unavailable." },
      });
    }
    expect(value(await api.currentOfficialRoster(moduleId)).students).toHaveLength(6);
  });
});

describe("R1 audit privileged identity exclusion (A22)", () => {
  const identity = (roles: ("teacher" | "admin" | "worker")[]) =>
    ({ subjectId: "synthetic-teacher", projectId: "synthetic-project", roles, moduleIds: [moduleId] });

  it("accepts only a teacher-only identity", () => {
    expect(isTeacherOnly(identity(["teacher"]))).toBe(true);
    for (const roles of [["teacher", "admin"], ["admin", "teacher"], ["teacher", "worker"], ["admin"], ["worker"], []] as const) {
      expect(isTeacherOnly(identity([...roles]))).toBe(false);
    }
  });
});
