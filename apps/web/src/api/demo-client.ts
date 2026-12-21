import {
  array, demoApiPrefix, DecodeError, object, readApiError, readAuditEntry, readFinalized,
  readIdentity, readJob, readModuleListing, readNull, readReviewView, readSavedReview,
  readSession, readSessionRoster, readSignIn,
} from "./demo-contract.js";
import type {
  CsvDownload, Decoder, FinalizeRequest, JobSubmission, ReviewSubmission,
} from "./demo-contract.js";
import {
  authMePath, currentRosterSuffix, isNotFoundError, readAuthorizedModules,
  readCurrentOfficialRoster, readScopedIdentity, studentsModulesPath,
} from "./teacher-setup-contract.js";
import type { DemoApiErrorCode, DemoApiResponse } from "./types.js";

type Transport = (path: string, options: RequestInit) => Promise<Response>;

function failure(code: DemoApiErrorCode, message: string): DemoApiResponse<never> {
  return { ok: false, error: { code, message } };
}

function unavailable(): DemoApiResponse<never> {
  return failure("unavailable", "The synthetic demo API is unavailable.");
}

function contentType(response: Response): string | undefined {
  return response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
}

async function decodeResponse<T>(response: Response, decode: Decoder<T>): Promise<DemoApiResponse<T>> {
  if (contentType(response) !== "application/json") {
    throw new DecodeError("Expected a demo JSON response.");
  }
  const envelope = object(await response.json(), "demo response");
  if (response.ok && envelope.ok === true) {
    return { ok: true, data: decode(envelope.data) };
  }
  if (!response.ok && envelope.ok === false) {
    return { ok: false, error: readApiError(envelope.error) };
  }
  throw new DecodeError("Response status and demo envelope disagree.");
}

export function createDemoClient(transport: Transport = (path, options) => fetch(path, options)) {
  let handle: string | null = null;

  function request(
    method: string, path: string, body?: object, correlation?: string, signal?: AbortSignal,
  ): Promise<Response> {
    const headers = new Headers();
    if (handle !== null) {
      headers.set("Authorization", `Bearer ${handle}`);
    }
    if (body !== undefined) {
      headers.set("Content-Type", "application/json");
    }
    if (correlation !== undefined) headers.set("X-Correlation-ID", correlation);
    return transport(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
      signal,
    });
  }

  async function json<T>(
    method: string, path: string, decode: Decoder<T>, body?: object,
  ): Promise<DemoApiResponse<T>> {
    try {
      return await decodeResponse(await request(method, `${demoApiPrefix}${path}`, body), decode);
    } catch {
      return unavailable();
    }
  }

  async function setupRead<T>(
    path: string, decode: Decoder<T>, signal?: AbortSignal,
  ): Promise<DemoApiResponse<T>> {
    const correlation = globalThis.crypto.randomUUID();
    let response: Response;
    try {
      response = await request("GET", path, undefined, correlation, signal);
    } catch {
      return unavailable();
    }

    // Apply auth failures even when a gateway cannot return the contract's JSON body.
    if (response.status === 401) return failure("unauthenticated", "Sign in again to continue.");
    if (response.status === 403) return failure("forbidden", "You do not have access to this resource.");
    if (response.status >= 500 || response.status === 429) return unavailable();

    try {
      if (contentType(response) !== "application/json" ||
          response.headers.get("X-Correlation-ID") !== correlation) {
        throw new DecodeError("Invalid API response headers.");
      }
      const body: unknown = await response.json();
      if (response.status === 200) return { ok: true, data: decode(body) };
      if (response.status === 404 && isNotFoundError(body, correlation)) {
        return failure("not_found", "The requested resource is unavailable.");
      }
    } catch {
      return failure("invalid_response", "The synthetic API returned an invalid response.");
    }
    return failure("invalid_response", "The synthetic API returned an unexpected response.");
  }

  function sessionPath(sessionId: string): string {
    return `/sessions/${encodeURIComponent(sessionId)}`;
  }

  function jobPath(sessionId: string, jobId: string): string {
    return `${sessionPath(sessionId)}/jobs/${encodeURIComponent(jobId)}`;
  }

  return {
    clearSession() {
      handle = null;
    },

    me: (signal?: AbortSignal) => setupRead(authMePath, readScopedIdentity, signal),
    authorizedModules: (scopedModuleIds: readonly string[], signal?: AbortSignal) =>
      setupRead(studentsModulesPath, (value) => readAuthorizedModules(value, scopedModuleIds), signal),
    currentOfficialRoster: (moduleId: string, signal?: AbortSignal) =>
      setupRead(
        `${studentsModulesPath}/${encodeURIComponent(moduleId)}${currentRosterSuffix}`,
        (value) => readCurrentOfficialRoster(value, moduleId),
        signal,
      ),

    identities: () => json("GET", "/identities", (value) => array(value, "identities", readIdentity)),

    async signIn(identityId: string) {
      const response = await json("POST", "/auth/sign-in", readSignIn, { identityId });
      if (!response.ok) {
        return response;
      }
      handle = response.data.handle;
      return { ok: true, data: response.data.identity } as const;
    },

    async signOut() {
      if (handle === null) return { ok: true, data: null } as const;
      const response = json("DELETE", "/auth/session", readNull);
      handle = null;
      return response;
    },

    modules: () => json("GET", "/modules", readModuleListing),

    sessions: (moduleId: string) =>
      json("GET", `/modules/${encodeURIComponent(moduleId)}/sessions`,
        (value) => array(value, "sessions", readSession)),

    roster: (sessionId: string) => json("GET", `${sessionPath(sessionId)}/roster`, (value) => {
      const context = readSessionRoster(value);
      if (context.session.sessionId !== sessionId) throw new DecodeError("Unexpected session.");
      return context;
    }),

    submitJob: (sessionId: string, body: JobSubmission) =>
      json("POST", `${sessionPath(sessionId)}/jobs`, readJob, body),

    readJob: (sessionId: string, jobId: string) =>
      json("GET", jobPath(sessionId, jobId), readJob),

    advanceJob: (sessionId: string, jobId: string) =>
      json("POST", `${jobPath(sessionId, jobId)}/advance`, readJob),

    review: (sessionId: string) => json("GET", `${sessionPath(sessionId)}/review`, readReviewView),

    saveReview: (sessionId: string, input: ReviewSubmission) =>
      json("PUT", `${sessionPath(sessionId)}/review`, readSavedReview, input),

    finalize: (sessionId: string, input: FinalizeRequest) =>
      json("POST", `${sessionPath(sessionId)}/finalize`, readFinalized, input),

    audit: (sessionId: string) =>
      json("GET", `${sessionPath(sessionId)}/audit`, (value) => array(value, "audit", readAuditEntry)),

    async exportCsv(sessionId: string): Promise<DemoApiResponse<CsvDownload>> {
      try {
        const response = await request("GET", `${demoApiPrefix}${sessionPath(sessionId)}/export.csv`);
        if (!response.ok) {
          return await decodeResponse(response, readNull).then((reply) =>
            reply.ok ? unavailable() : reply,
          );
        }
        if (contentType(response) !== "text/csv" ||
            response.headers.get("content-disposition") !== 'attachment; filename="attendance.csv"') {
          return unavailable();
        }
        return {
          ok: true,
          data: { filename: "attendance.csv", bytes: new Uint8Array(await response.arrayBuffer()) },
        };
      } catch {
        return unavailable();
      }
    },

    async reset() {
      const response = await json("POST", "/reset", readNull);
      if (response.ok) {
        handle = null;
      }
      return response;
    },
  };
}
