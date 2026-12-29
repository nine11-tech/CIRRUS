import { http } from "msw";
import { DecodeError, demoApiPrefix, object, text } from "../api/demo-contract.js";
import { photoSessionsPath, recognitionJobsPath } from "../api/photo-contract.js";
import type { DemoApiErrorCode } from "../api/types.js";
import { authMePath, currentRosterSuffix, isContractId, studentsModulesPath } from "../api/teacher-setup-contract.js";
import { DemoFailure } from "./attendance-rules.js";
import type { AttendanceState } from "./attendance-state.js";
import { readPhotoUpload, requiredId } from "./photo-upload.js";

export function isDemoPath(path: string): boolean {
  return isContractPath(path) || path === demoApiPrefix || path.startsWith(`${demoApiPrefix}/`);
}

function isContractPath(path: string): boolean {
  return ["/api/v1/auth", "/api/v1/students", "/api/v1/attendance", "/api/v1/recognition"].some((prefix) => path === prefix || path.startsWith(prefix + "/"));
}

async function contractReply(request: Request, operation: (correlation: string) => object | Promise<object>, status = 200) {
  const supplied = request.headers.get("X-Correlation-ID") ?? "";
  const valid = isContractId(supplied);
  const correlation = valid ? supplied : globalThis.crypto.randomUUID();
  const headers = new Headers({ "X-Correlation-ID": correlation, "Cache-Control": "no-store" });
  try {
    if (!valid) throw new DecodeError("Invalid correlation identifier.");
    return Response.json(await operation(correlation), { status, headers });
  } catch (reason) {
    const status = reason instanceof DemoFailure ? reason.status : reason instanceof DecodeError ? 400 : 503;
    const codes: Record<number, string> = {
      400: "validation_error", 401: "unauthenticated", 403: "forbidden", 404: "not_found",
      409: "conflict", 412: "precondition_failed", 422: "validation_error", 503: "dependency_unavailable",
    };
    if (status === 401) headers.set("WWW-Authenticate", "Bearer");
    return Response.json({ code: codes[status], correlation_id: correlation }, { status, headers });
  }
}

function error(code: DemoApiErrorCode, message: string, status: number): Response {
  return Response.json(
    { ok: false, error: { code, message } },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function handle(request: Request): string | null {
  return /^Bearer ([^\s]+)$/i.exec(request.headers.get("authorization") ?? "")?.[1] ?? null;
}

async function body(request: Request): Promise<unknown> {
  if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") {
    throw new DecodeError("Expected an application/json demo request.");
  }
  try {
    return await request.json();
  } catch {
    throw new DecodeError("The demo request contains malformed JSON.");
  }
}

interface DemoRequest {
  readonly request: Request;
  readonly params: Record<string, unknown>;
}

function respond(operation: (data: DemoRequest) => unknown) {
  return async (data: DemoRequest): Promise<Response> => {
    try {
      const result = await operation(data);
      return result instanceof Response ? result : Response.json(
        { ok: true, data: result },
        { headers: { "Cache-Control": "no-store" } },
      );
    } catch (reason) {
      if (reason instanceof DemoFailure) {
        return error(reason.code, reason.message, reason.status);
      }
      if (reason instanceof DecodeError) {
        return error("invalid_input", reason.message, 400);
      }
      return error("unavailable", "The synthetic demo operation is unavailable.", 503);
    }
  };
}

export function createDemoHandlers(state: AttendanceState, origin: string) {
  const path = (suffix: string) => new URL(`${demoApiPrefix}${suffix}`, origin).href;
  const sessionId = (params: DemoRequest["params"]) => text(params.sessionId, "sessionId");
  const jobId = (params: DemoRequest["params"]) => text(params.jobId, "jobId");

  const contractPath = (suffix: string) => new URL(suffix, origin).href;

  return [
    http.get(contractPath(authMePath), ({ request }) =>
      contractReply(request, () => state.scopedIdentity(handle(request))),
    ),
    http.get(contractPath(studentsModulesPath), ({ request }) =>
      contractReply(request, () => state.authorizedModules(handle(request))),
    ),
    http.get(contractPath(studentsModulesPath + "/:moduleId" + currentRosterSuffix), ({ request, params }) =>
      contractReply(request, () => {
        const moduleId = text(params.moduleId, "moduleId");
        if (!isContractId(moduleId)) throw new DecodeError("Invalid module ID.");
        return state.currentOfficialRoster(handle(request), moduleId);
      }),
    ),
    http.post(contractPath(photoSessionsPath + "/:sessionId/photos"), ({ request, params }) =>
      contractReply(request, async (correlation) => {
        const session = requiredId(sessionId(params));
        state.authorizePhotoUpload(handle(request), session);
        const { key, fingerprint } = await readPhotoUpload(request, correlation);
        return state.storePhoto(handle(request), session, key, correlation, fingerprint);
      }, 201),
    ),
    http.get(contractPath(photoSessionsPath + "/:sessionId/photos"), ({ request, params }) =>
      contractReply(request, () => state.listPhotos(handle(request), requiredId(sessionId(params)))),
    ),
    http.get(contractPath(recognitionJobsPath), ({ request }) =>
      contractReply(request, () => {
        const query = new URL(request.url).searchParams;
        if (query.getAll("session_id").length !== 1 || query.getAll("photo_id").length !== 1) {
          throw new DecodeError("Expected one session and one photo identifier.");
        }
        return state.discoverPhotoJob(handle(request), requiredId(query.get("session_id")), requiredId(query.get("photo_id")));
      }),
    ),
    http.get(contractPath(recognitionJobsPath + "/:jobId"), ({ request, params }) =>
      contractReply(request, () => state.readPhotoJob(handle(request), requiredId(jobId(params)))),
    ),
    http.get(path("/identities"), respond(() => state.identities())),
    http.post(path("/auth/sign-in"), respond(async ({ request }) => {
      const input = object(await body(request), "sign-in");
      return state.signIn(text(input.identityId, "identityId"));
    })),
    http.delete(path("/auth/session"), respond(({ request }) => state.signOut(handle(request)))),
    http.get(path("/modules"), respond(({ request }) => state.modules(handle(request)))),
    http.get(path("/modules/:moduleId/sessions"), respond(({ request, params }) =>
      state.sessions(handle(request), text(params.moduleId, "moduleId")),
    )),
    http.get(path("/sessions/:sessionId/roster"), respond(({ request, params }) =>
      state.roster(handle(request), sessionId(params)),
    )),
    http.post(path("/sessions/:sessionId/jobs"), respond(async ({ request, params }) => {
      const input = object(await body(request), "job submission");
      return state.submitJob(handle(request), sessionId(params), text(input.caseName, "caseName"));
    })),
    http.get(path("/sessions/:sessionId/jobs/:jobId"), respond(({ request, params }) =>
      state.readJob(handle(request), sessionId(params), jobId(params)),
    )),
    http.post(path("/sessions/:sessionId/jobs/:jobId/advance"), respond(({ request, params }) =>
      state.advanceJob(handle(request), sessionId(params), jobId(params)),
    )),
    http.get(path("/sessions/:sessionId/review"), respond(({ request, params }) =>
      state.review(handle(request), sessionId(params)),
    )),
    http.put(path("/sessions/:sessionId/review"), respond(async ({ request, params }) =>
      state.saveReview(handle(request), sessionId(params), await body(request)),
    )),
    http.post(path("/sessions/:sessionId/finalize"), respond(async ({ request, params }) =>
      state.finalize(handle(request), sessionId(params), await body(request)),
    )),
    http.get(path("/sessions/:sessionId/audit"), respond(({ request, params }) =>
      state.audit(handle(request), sessionId(params)),
    )),
    http.get(path("/sessions/:sessionId/export.csv"), respond(({ request, params }) => {
      const csv = state.exportCsv(handle(request), sessionId(params));
      return new Response(csv, {
        headers: {
          "Cache-Control": "no-store",
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition": 'attachment; filename="attendance.csv"',
        },
      });
    })),
    http.post(path("/reset"), respond(({ request }) => state.reset(handle(request)))),
    http.all(
      ({ request }) => isDemoPath(new URL(request.url).pathname),
      ({ request }) => isContractPath(new URL(request.url).pathname)
        ? contractReply(request, () => { throw new DemoFailure("not_found", "Resource unavailable.", 404); })
        : error("unavailable", "No synthetic handler matches this demo request.", 404),
    ),
  ];
}
