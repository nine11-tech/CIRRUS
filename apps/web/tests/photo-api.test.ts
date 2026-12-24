/// <reference lib="dom" />
/// <reference lib="dom.iterable" />

import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { createDemoClient } from "../src/api/demo-client.js";
import { photosPath, readPhotoJob, readPhotoReceipt, recognitionJobsPath } from "../src/api/photo-contract.js";
import type { PhotoJob, PhotoReceipt } from "../src/api/photo-contract.js";
import type { DemoApiResponse } from "../src/api/types.js";
import { createAttendanceState } from "../src/mocks/attendance-state.js";
import { loadSyntheticFixtures } from "../src/mocks/fixtures.js";
import { createDemoHandlers } from "../src/mocks/handlers.js";

const origin = "http://127.0.0.1:5173";
const sessionId = "synthetic-session";
const photos = photosPath(sessionId);
const server = setupServer();
const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNQc8r4DwADMgHQlepH/gAAAABJRU5ErkJggg==", "base64");
const signal = new AbortController().signal;

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function value<T>(response: DemoApiResponse<T>): T {
  if (!response.ok) throw new Error(response.error.message);
  return response.data;
}

function photo(content = png, media = "image/png", name = "synthetic.png") {
  return new File([new Uint8Array(content)], name, { type: media });
}

function setup(options?: Parameters<typeof createAttendanceState>[0]) {
  const state = createAttendanceState(options);
  server.use(...createDemoHandlers(state, origin));
  return state;
}

function request(path: string, handle: string, correlation: string, body?: FormData, key?: string) {
  const headers = new Headers({ Authorization: `Bearer ${handle}`, "X-Correlation-ID": correlation });
  if (key !== undefined) headers.set("Idempotency-Key", key);
  return fetch(new URL(path, origin), { method: body ? "POST" : "GET", body, headers });
}

function multipart(file = photo()) {
  const form = new FormData();
  form.set("file", file);
  return form;
}

describe("S03-03 photo response binding", () => {
  const { session } = loadSyntheticFixtures();
  const receipt: PhotoReceipt = {
    photo_id: "demo-photo-1", session_id: sessionId, correlation_id: "upload", state: "stored",
  };
  const job: PhotoJob = {
    job_id: "demo-job-1", session_id: sessionId, photo_id: receipt.photo_id,
    snapshot_id: session.snapshotId, roster_version: session.rosterVersion,
    correlation_id: receipt.correlation_id, status: "queued", result_id: null,
  };

  it("rejects a receipt correlation ID mismatch", () => {
    expect(readPhotoReceipt(receipt, sessionId, "upload")).toEqual(receipt);
    expect(() => readPhotoReceipt({ ...receipt, correlation_id: "another-upload" }, sessionId, "upload"))
      .toThrow("Unexpected photo receipt.");
  });

  it.each([
    ["snapshot ID mismatch", { snapshot_id: "another-snapshot" }],
    ["roster version mismatch", { roster_version: session.rosterVersion + 1 }],
    ["unexpected polled job ID", { job_id: "another-job" }],
  ] as const)("rejects a job with %s", (_label, change) => {
    expect(readPhotoJob(job, receipt, session, job.job_id)).toEqual(job);
    expect(() => readPhotoJob({ ...job, ...change }, receipt, session, job.job_id))
      .toThrow("Recognition job does not match the stored photo and roster.");
  });

  it.each(["queued", "running"] as const)("rejects a non-null result ID while %s", (status) => {
    expect(readPhotoJob({ ...job, status }, receipt, session, job.job_id).result_id).toBeNull();
    expect(() => readPhotoJob({ ...job, status, result_id: "premature-result" }, receipt, session, job.job_id))
      .toThrow("Pending job has a result.");
  });

  it.each([
    ["missing", {}],
    ["mismatched", { "X-Correlation-ID": "another-request" }],
  ] as const)("rejects a %s X-Correlation-ID photo response header", async (_label, headers) => {
    const upload = (responseHeaders: HeadersInit) => {
      const api = createDemoClient(async () => Response.json(receipt, { status: 201, headers: responseHeaders }));
      return api.uploadPhoto(sessionId, photo(), "key", receipt.correlation_id, signal);
    };
    expect(await upload({ "X-Correlation-ID": receipt.correlation_id })).toEqual({ ok: true, data: receipt });
    expect(await upload(headers)).toMatchObject({ ok: false, error: { code: "invalid_response" } });
  });
});

describe("S03-03 canonical photo mock", () => {
  it("returns one receipt and one asynchronous job for concurrent copies of the same upload", async () => {
    const state = setup();
    const handle = state.signIn("synthetic-reviewer").handle;
    const send = (correlation: string, file = photo(), key = "same-key") =>
      request(photos, handle, correlation, multipart(file), key);
    const concurrent = await Promise.all([send("upload-first"), send("upload-second")]);
    expect(concurrent.map(({ status }) => status)).toEqual([201, 201]);
    expect(concurrent.map((reply) => reply.headers.get("X-Correlation-ID"))).toEqual(["upload-first", "upload-second"]);
    const [receipt, replay] = await Promise.all(concurrent.map((reply) => reply.json()));
    expect(replay).toEqual(receipt);
    expect(receipt).toEqual({
      photo_id: "demo-photo-1", session_id: sessionId, state: "stored",
      correlation_id: expect.stringMatching(/^upload-(first|second)$/),
    });
    expect(await (await send("renamed-replay", photo(png, "image/png", "renamed.png"))).json()).toEqual(receipt);

    const changed = Buffer.concat([png, Buffer.from([1])]);
    const conflict = await send("changed", photo(changed));
    expect(conflict.status).toBe(409);
    expect(await conflict.json()).toEqual({ code: "conflict", correlation_id: "changed" });
    expect((await send("another", photo(), "different-key")).status).toBe(409);

    const listing = await request(photos, handle, "list");
    expect(await listing.json()).toEqual({
      items: [{ ...receipt, snapshot_id: "synthetic-roster", roster_version: 1 }],
    });
    const jobPath = `${recognitionJobsPath}/demo-job-1`;
    expect((await request(jobPath, handle, "before-discovery")).status).toBe(404);
    const discovery = `${recognitionJobsPath}?session_id=${sessionId}&photo_id=${receipt.photo_id}`;
    expect(await (await request(discovery, handle, "discover-1")).json()).toEqual({ items: [] });
    const found = await request(discovery, handle, "discover-2");
    expect(found.headers.get("X-Correlation-ID")).toBe("discover-2");
    const queued = {
      session_id: sessionId, photo_id: receipt.photo_id, job_id: "demo-job-1",
      snapshot_id: "synthetic-roster", roster_version: 1, correlation_id: receipt.correlation_id,
      status: "queued", result_id: null,
    };
    expect(await found.json()).toEqual({ items: [queued] });
    expect(await (await request(jobPath, handle, "status-1")).json()).toEqual({ ...queued, status: "running" });
    const terminal = { ...queued, status: "completed", result_id: "demo-job-1-result" };
    expect(await (await request(jobPath, handle, "status-2")).json()).toEqual(terminal);
    expect(await (await request(discovery, handle, "discover-3")).json()).toEqual({ items: [terminal] });
    expect(await (await send("again")).json()).toEqual(receipt);
  });

  it("rejects bad multipart, mismatched correlation, invalid media and denied identities before storing anything", async () => {
    const state = setup();
    const teacher = state.signIn("synthetic-reviewer").handle;
    const readOnly = state.signIn("synthetic-review-only").handle;
    const missingFile = new FormData();
    const duplicateFile = multipart();
    duplicateFile.append("file", photo());
    const mismatched = multipart();
    mismatched.set("correlation_id", "other");
    const extraField = multipart();
    extraField.set("unexpected", "extra");

    for (const [form, key, status] of [
      [missingFile, "key", 400],
      [duplicateFile, "key", 400],
      [mismatched, "key", 400],
      [extraField, "key", 400],
      [multipart(), undefined, 400],
      [multipart(photo(Buffer.from("not image bytes"))), "key", 422],
      [multipart(photo(png, "text/plain")), "key", 422],
      [multipart(photo(Buffer.alloc(0))), "key", 422],
    ] as const) {
      const reply = await request(photos, teacher, "upload-validation", form, key);
      expect(reply.status).toBe(status);
      expect(await reply.json()).toEqual({ code: "validation_error", correlation_id: "upload-validation" });
    }
    expect((await request(photos, readOnly, "denied", multipart(), "key")).status).toBe(403);
    expect((await request(photos, "revoked", "denied", multipart(), "key")).status).toBe(401);
    expect(await (await request(photos, teacher, "list")).json()).toEqual({ items: [] });
  });

  it.each([
    ["image/webp", "synthetic.webp", Buffer.from("RIFF\x04\x00\x00\x00WEBP")],
    ["image/gif", "synthetic.gif", Buffer.from("GIF89a")],
  ] as const)("rejects %s with HTTP 422 and a teacher-facing error", async (type, name, bytes) => {
    const state = setup();
    const teacher = state.signIn("synthetic-reviewer").handle;
    const file = photo(bytes, type, name);
    const reply = await request(photos, teacher, "unsupported", multipart(file), "key");
    expect(reply.status).toBe(422);
    expect(await reply.json()).toEqual({ code: "validation_error", correlation_id: "unsupported" });

    const api = createDemoClient((path, options) => fetch(new URL(path, origin), options));
    value(await api.signIn("synthetic-reviewer"));
    expect(await api.uploadPhoto(sessionId, file, "another-key", "upload", signal)).toMatchObject({
      ok: false, error: { code: "invalid_input", message: "Choose a valid JPEG or PNG image up to 10 MiB." },
    });
  });

  it("accepts a JPEG signature with the matching media type", async () => {
    const teacher = setup().signIn("synthetic-reviewer").handle;
    const jpeg = photo(Buffer.from([0xff, 0xd8, 0xff, 0xe0]), "image/jpeg", "synthetic.jpg");
    expect((await request(photos, teacher, "jpeg", multipart(jpeg), "key")).status).toBe(201);
  });

  it("rejects an oversized upload with a valid PNG signature", async () => {
    const state = setup();
    const teacher = state.signIn("synthetic-reviewer").handle;
    const limit = 10 * 1024 * 1024;
    const oversized = Buffer.concat([png, Buffer.alloc(limit + 1 - png.length)]);
    const reply = await request(photos, teacher, "oversized", multipart(photo(oversized)), "key");
    expect(reply.status).toBe(422);
    expect(await reply.json()).toEqual({ code: "validation_error", correlation_id: "oversized" });
    expect(await (await request(photos, teacher, "list")).json()).toEqual({ items: [] });

    // The same PNG prefix and media type pass at the exact byte limit.
    const atLimit = oversized.subarray(0, limit);
    expect((await request(photos, teacher, "at-limit", multipart(photo(atLimit)), "key")).status).toBe(201);
  });

  it("rejects discovery for a photo from another session without progressing the job", async () => {
    const state = setup();
    const teacher = state.signIn("synthetic-reviewer").handle;
    const unassigned = state.signIn("synthetic-unassigned").handle;
    const upload = await request(photos, teacher, "upload", multipart(), "key");
    expect(upload.status).toBe(201);
    const { photo_id: photoId } = await upload.json();
    const discovery = (session: string) => `${recognitionJobsPath}?session_id=${session}&photo_id=${photoId}`;

    const wrongSession = await request(discovery("another-session"), teacher, "wrong-session");
    expect(wrongSession.status).toBe(404);
    expect(await wrongSession.json()).toEqual({ code: "not_found", correlation_id: "wrong-session" });
    expect((await request(discovery(sessionId), unassigned, "denied")).status).toBe(403);
    expect((await request(discovery(sessionId), "revoked", "unauthenticated")).status).toBe(401);
    expect(await (await request(discovery(sessionId), teacher, "first-read")).json()).toEqual({ items: [] });
    expect(await (await request(discovery(sessionId), teacher, "second-read")).json()).toEqual({
      items: [expect.objectContaining({ session_id: sessionId, photo_id: photoId, status: "queued" })],
    });
  });

  it.each(["reviewed-example", "failed", "incomplete"] as const)(
    "decodes the %s job and binds it to the persisted review result",
    async (photoCase) => {
      setup({ photoCase });
      const api = createDemoClient((path, options) => fetch(new URL(path, origin), options));
      value(await api.signIn("synthetic-reviewer"));
      const { session } = value(await api.roster(sessionId));
      const receipt = value(await api.uploadPhoto(sessionId, photo(), "key", "upload", signal));
      expect(value(await api.discoverPhotoJob(receipt, session, signal))).toBeNull();
      const job = value(await api.discoverPhotoJob(receipt, session, signal));
      if (!job) throw new Error("The stored photo has no discovered job.");
      expect(job.status).toBe("queued");
      expect(value(await api.readPhotoJob(receipt, session, job.job_id, signal)).status).toBe("running");
      const terminal = value(await api.readPhotoJob(receipt, session, job.job_id, signal));
      const outcome = photoCase === "reviewed-example" ? "completed" : photoCase;
      expect(terminal.status).toBe(outcome);
      expect(value(await api.review(sessionId)).result).toMatchObject({ id: terminal.result_id, outcome });
      expect(value(await api.readPhotoJob(receipt, session, job.job_id, signal))).toEqual(terminal);
      expect(await api.readPhotoJob({ ...receipt, photo_id: "another-photo" }, session, job.job_id, signal))
        .toMatchObject({ ok: false, error: { code: "invalid_response" } });
    },
  );
});
