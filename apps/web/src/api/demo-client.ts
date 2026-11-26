import {
  array, demoApiPrefix, DecodeError, object, readApiError, readAuditEntry, readFinalized,
  readIdentity, readJob, readModuleListing, readNull, readReviewView, readSavedReview,
  readSession, readSessionRoster, readSignIn,
} from "./demo-contract.js";
import type {
  CsvDownload, Decoder, FinalizeRequest, JobSubmission, ReviewSubmission,
} from "./demo-contract.js";
import type { DemoApiResponse } from "./types.js";

type Transport = (path: string, options: RequestInit) => Promise<Response>;

function unavailable(): DemoApiResponse<never> {
  return { ok: false, error: { code: "unavailable", message: "The synthetic demo API is unavailable." } };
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

  function request(method: string, path: string, body?: object): Promise<Response> {
    const headers = new Headers();
    if (handle !== null) {
      headers.set("Authorization", `Bearer ${handle}`);
    }
    if (body !== undefined) {
      headers.set("Content-Type", "application/json");
    }
    return transport(`${demoApiPrefix}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
    });
  }

  async function json<T>(
    method: string, path: string, decode: Decoder<T>, body?: object,
  ): Promise<DemoApiResponse<T>> {
    try {
      return await decodeResponse(await request(method, path, body), decode);
    } catch {
      return unavailable();
    }
  }

  function sessionPath(sessionId: string): string {
    return `/sessions/${encodeURIComponent(sessionId)}`;
  }

  function jobPath(sessionId: string, jobId: string): string {
    return `${sessionPath(sessionId)}/jobs/${encodeURIComponent(jobId)}`;
  }

  return {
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
      const response = await json("DELETE", "/auth/session", readNull);
      handle = null;
      return response;
    },

    modules: () => json("GET", "/modules", readModuleListing),

    sessions: (moduleId: string) =>
      json("GET", `/modules/${encodeURIComponent(moduleId)}/sessions`,
        (value) => array(value, "sessions", readSession)),

    roster: (sessionId: string) => json("GET", `${sessionPath(sessionId)}/roster`, readSessionRoster),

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
        const response = await request("GET", `${sessionPath(sessionId)}/export.csv`);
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
