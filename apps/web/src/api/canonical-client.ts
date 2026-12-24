// Shared /api/v1 request core used by both the demo (MSW) and REST builds.
// Paths are the canonical OpenAPI paths; a REST transport may rebase them.
import { DecodeError, object } from "./demo-contract.js";
import type { Decoder } from "./demo-contract.js";
import {
  authMePath, currentRosterSuffix, isNotFoundError, readAuthorizedModules,
  readCurrentOfficialRoster, readScopedIdentity, studentsModulesPath,
} from "./teacher-setup-contract.js";
import { discoverPhotoJob, invalidPhotoMessage, photosPath, readPhotoJob, readPhotoReceipt, recognitionJobsPath } from "./photo-contract.js";
import type { PhotoReceipt } from "./photo-contract.js";
import type { AttendanceSession, DemoApiErrorCode, DemoApiResponse } from "./types.js";

export type Transport = (path: string, options: RequestInit) => Promise<Response>;

/** Client deadlines (ms). The upload carries the photo body; job reads are short polls. */
export const requestDeadlineMs = 15_000;
export const uploadDeadlineMs = 60_000;
const jobReadDeadlineMs = 5_000;

export function failure(code: DemoApiErrorCode, message: string): DemoApiResponse<never> {
  return { ok: false, error: { code, message } };
}

export function contentType(response: Response): string | undefined {
  return response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
}

/** Setup-read errors. The demo and REST builds each supply their own wording. */
export interface CoreMessages {
  readonly unavailable: string;
  readonly invalid: string;
  readonly unexpected: string;
}

export interface RequestOptions {
  readonly body?: object;
  readonly correlation?: string;
  readonly signal?: AbortSignal;
  readonly idempotencyKey?: string;
}

export function createCanonicalCore(transport: Transport, bearer: () => string | null, messages: CoreMessages) {
  const unavailable = () => failure("unavailable", messages.unavailable);

  function request(method: string, path: string, options: RequestOptions = {}): Promise<Response> {
    const { body, correlation, signal, idempotencyKey } = options;
    const headers = new Headers();
    const handle = bearer();
    if (handle !== null) {
      headers.set("Authorization", `Bearer ${handle}`);
    }
    if (body !== undefined && !(body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
    }
    if (correlation !== undefined) headers.set("X-Correlation-ID", correlation);
    if (idempotencyKey !== undefined) headers.set("Idempotency-Key", idempotencyKey);
    return transport(path, {
      method,
      headers,
      body: body instanceof FormData ? body : JSON.stringify(body),
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
      signal,
    });
  }

  async function setupRead<T>(
    path: string, decode: Decoder<T>, signal?: AbortSignal,
  ): Promise<DemoApiResponse<T>> {
    const correlation = globalThis.crypto.randomUUID();
    let response: Response;
    try {
      response = await request("GET", path, { correlation, signal });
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
      return failure("invalid_response", messages.invalid);
    }
    return failure("invalid_response", messages.unexpected);
  }

  async function photoRequest<T>(
    path: string, status: number, decode: Decoder<T>, signal: AbortSignal,
    upload?: { form: FormData; key: string; correlation: string },
  ): Promise<DemoApiResponse<T>> {
    const correlation = upload?.correlation ?? globalThis.crypto.randomUUID();
    const deadline = AbortSignal.any([signal, AbortSignal.timeout(upload ? uploadDeadlineMs : jobReadDeadlineMs)]);
    try {
      const response = await request(upload ? "POST" : "GET", path, {
        body: upload?.form, correlation, signal: deadline, idempotencyKey: upload?.key,
      });
      if (response.status === 401) return failure("unauthenticated", "Sign in again to continue.");
      if (response.status === 403) return failure("forbidden", "You do not have access to this photo operation.");
      if (!upload && response.status === 404) {
        return failure("not_found", "Recognition could not find the stored photo or its job. Retry to check again.");
      }
      if (response.status >= 500 || response.status === 429) {
        return failure("unavailable", "The photo API is unavailable. Try again.");
      }
      if (contentType(response) !== "application/json" ||
          response.headers.get("X-Correlation-ID") !== correlation) {
        throw new DecodeError("Invalid photo API response headers.");
      }
      const body: unknown = await response.json();
      if (response.status === status) return { ok: true, data: decode(body) };
      if (response.status === 404 && isNotFoundError(body, correlation)) {
        return failure("not_found", "The photo or recognition job is unavailable.");
      }
      const error = object(body, "photo API error");
      if (error.correlation_id === correlation) {
        if ([400, 422].includes(response.status) && error.code === "validation_error") {
          return failure("invalid_input", upload
            ? invalidPhotoMessage
            : "Recognition could not validate the status request for this stored photo. Retry to check again.");
        }
        if (response.status === 409 && error.code === "conflict") {
          return upload
            ? failure("invalid_input", "The upload conflicts with the current photo or session.")
            : failure("unavailable", "Recognition reported a conflict for this stored photo. Retry to check again.");
        }
        if (!upload && response.status === 412 && error.code === "precondition_failed") {
          return failure("unavailable", "Recognition status is out of date for this stored photo. Retry to check again.");
        }
      }
      throw new DecodeError("Unexpected photo API response.");
    } catch (reason) {
      if (reason instanceof DecodeError || reason instanceof SyntaxError) {
        return failure("invalid_response", "The photo API returned an invalid response. Try again.");
      }
      return failure("unavailable", "The photo API could not be reached. Try again.");
    }
  }

  return {
    request,
    setupRead,
    methods: {
      me: (signal?: AbortSignal) => setupRead(authMePath, readScopedIdentity, signal),
      authorizedModules: (scopedModuleIds: readonly string[], signal?: AbortSignal) =>
        setupRead(studentsModulesPath, (value) => readAuthorizedModules(value, scopedModuleIds), signal),
      currentOfficialRoster: (moduleId: string, signal?: AbortSignal) =>
        setupRead(
          `${studentsModulesPath}/${encodeURIComponent(moduleId)}${currentRosterSuffix}`,
          (value) => readCurrentOfficialRoster(value, moduleId),
          signal,
        ),

      uploadPhoto(sessionId: string, file: File, key: string, correlation: string, signal: AbortSignal) {
        const form = new FormData();
        form.set("file", file);
        return photoRequest(photosPath(sessionId), 201, (value) => readPhotoReceipt(value, sessionId, correlation),
          signal, { form, key, correlation });
      },

      discoverPhotoJob(photo: PhotoReceipt, session: AttendanceSession, signal: AbortSignal) {
        const query = new URLSearchParams({ session_id: photo.session_id, photo_id: photo.photo_id });
        return photoRequest(`${recognitionJobsPath}?${query}`, 200,
          (value) => discoverPhotoJob(value, photo, session), signal);
      },

      readPhotoJob(photo: PhotoReceipt, session: AttendanceSession, jobId: string, signal: AbortSignal) {
        return photoRequest(`${recognitionJobsPath}/${encodeURIComponent(jobId)}`, 200,
          (value) => readPhotoJob(value, photo, session, jobId), signal);
      },
    },
  };
}
