/// <reference lib="dom" />
// R1 REST walkthrough (VITE_API_MODE=rest build) against tests/integration/r1_rest/r1_stack.py.
// Repeats the README teacher walkthrough with a real photo upload instead of a stored sample
// and records each stage as pass / fail / blocked in R1_REPORT (JSON).
import { readFile, writeFile } from "node:fs/promises";
import { crc32, deflateSync } from "node:zlib";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { evidenceRoute } from "./evidence.js";
import { expectGoldenDownload, fillScriptedReview } from "../teacher-helpers.js";

const env = (name: string) => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required`);
  return value;
};

/** A small valid PNG with no faces (same construction as checkpoint1.synthetic_png). */
function syntheticPng(): Buffer {
  const chunk = (type: string, data: Buffer) => {
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const length = Buffer.alloc(4);
    length.writeUInt32BE(data.length);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(body));
    return Buffer.concat([length, body, crc]);
  };
  const width = 32, height = 32;
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  const rows = Buffer.concat(Array.from({ length: height }, (_, y) =>
    Buffer.from([0, ...Array.from({ length: width }, (_, x) => [x * 7 % 256, y * 5 % 256, 128]).flat()])));
  return Buffer.concat([Buffer.from("\x89PNG\r\n\x1a\n", "latin1"), chunk("IHDR", header),
    chunk("IDAT", deflateSync(rows)), chunk("IEND", Buffer.alloc(0))]);
}

type Outcome = { stage: string; status: "pass" | "fail" | "blocked" };

async function signIn(page: Page, resuming = false) {
  if (page.url() === "about:blank") await page.goto("/");
  await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  await page.getByLabel("Username").fill(env("R1_USERNAME"));
  await page.getByLabel("Password").fill(env("R1_PASSWORD"));
  await page.getByLabel("Project ID").fill(env("R1_PROJECT_ID"));
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  if (resuming) return;
  await expect(page.getByRole("heading", { name: "Authorized module selection" })).toBeVisible();
  await expect(page.getByText(`Teacher synthetic-teacher · Project ${env("R1_PROJECT_ID")}`)).toBeVisible();
}

async function createSession(page: Page) {
  await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
  const created = page.waitForResponse((r) => r.url().endsWith("/attendance/sessions") && r.status() === 201);
  await page.getByRole("button", { name: "Start a new attendance session" }).click();
  const sessionId = (await (await created).json()).session_id;
  await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("row")).toHaveCount(7);
  await expect(page.getByRole("button", { name: "Continue to sample" })).toHaveCount(0);
  return sessionId as string;
}

/** Attendance v1 has no session listing: the card must never look like a total. */
async function expectNoSessionCount(page: Page) {
  const card = page.locator(".dashboard-card", { has: page.getByRole("heading", { name: "Attendance sessions" }) });
  await expect(card).toContainText("Start a session here, or open one by its ID.");
  await expect(card).not.toContainText(/\d|in selected module/);
}

async function upload(page: Page) {
  await page.getByRole("button", { name: "Choose a classroom photo" }).click();
  await page.getByLabel("Classroom photo", { exact: true }).setInputFiles({
    name: "synthetic-classroom.png", mimeType: "image/png", buffer: syntheticPng(),
  });
  await page.getByRole("button", { name: "Upload photo" }).click();
  await expect(page.getByText(/^Photo received: /)).toBeVisible({ timeout: 15_000 });
}

test("R1 REST walkthrough", async ({ page }) => {
  const outcomes: Outcome[] = [];
  const requests: string[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/identity/")) {
      requests.push(`${response.request().method()} ${evidenceRoute(url.pathname)} ${response.status()}`);
    }
  });
  let failed = false;
  async function stage(name: string, body: (page: Page) => Promise<void>) {
    if (failed) {
      outcomes.push({ stage: name, status: "blocked" });
      return;
    }
    try {
      await test.step(name, () => body(page));
      outcomes.push({ stage: name, status: "pass" });
    } catch {
      failed = true;
      outcomes.push({ stage: name, status: "fail" });
    }
  }

  let sessionId = "";
  let reason = "";
  let firstExport: Buffer | undefined;
  async function reopen() {
    await page.reload();
    await signIn(page);
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await page.getByLabel("Existing session ID").fill(sessionId);
    await page.getByRole("button", { name: "Open session", exact: true }).click();
  }

  await stage("1 sign-in (Keystone v3 password -> Auth /me)", signIn);

  await stage("2 modules and current official roster (Students)", async () => {
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await page.getByRole("button", { name: "View current official roster" }).click();
    await expect(page.getByRole("heading", { name: "Current official roster" })).toBeVisible();
    await expect(page.getByText(/· 6 students$/)).toBeVisible();
    await expect(page.getByText("Source synthetic-administration", { exact: false })).toBeVisible();
    await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("rowheader"))
      .toHaveText(["SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004"]);
    await page.getByRole("button", { name: "Back to modules" }).click();
    await expectNoSessionCount(page);
    await page.getByRole("button", { name: "Load sessions" }).click();
    await expect(page.getByText("No attendance sessions are available for this module.")).toBeVisible();
    await expectNoSessionCount(page);
  });

  await stage("3 session create and bound snapshot (Attendance + Students)", async () => {
    sessionId = await createSession(page);
  });

  await stage("4 photo upload (Attendance -> Swift)", async () => {
    await upload(page);
  });

  await stage("5 recognition poll (Recognition v1 jobs)", async () => {
    await expect(page.getByRole("button", { name: "Open human review" })).toBeVisible({ timeout: 30_000 });
  });

  await stage("6 reconcile and human review (Attendance + Recognition result)", async () => {
    await page.getByRole("button", { name: "Open human review" }).click();
    await expect(page.getByRole("heading", { name: "Human attendance review" })).toBeVisible();
    reason = await fillScriptedReview(page);
    // Leave one student undecided to exercise partial persistence.
    await page.locator("#decision-SYN-003-status").selectOption("");
    await page.locator("#decision-SYN-003-reason").clear();
    await page.getByRole("button", { name: "Save draft" }).click();
    await expect(page.getByText("Draft saved.", { exact: true })).toBeVisible();
  });

  await stage("7 reload, reopen draft by ID and submit complete review", async () => {
    await reopen();
    await expect(page.getByLabel("Session review reason")).toHaveValue(reason);
    await expect(page.locator("#decision-SYN-003-status")).toHaveValue("");
    await expect(page.locator("#decision-SYN-006-confirm")).toBeChecked();
    await page.locator("#decision-SYN-003-status").selectOption("P");
    await page.locator("#decision-SYN-003-reason").fill("Synthetic teacher confirms presence");
    await page.getByRole("button", { name: "Review final decisions" }).click();
    await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();
  });

  await stage("8 reopen saved complete review and finalize", async () => {
    const resultRead = page.waitForResponse((r) => new URL(r.url()).pathname.startsWith("/api/v1/recognition/results/"));
    await reopen();
    await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();
    // Direct probes with the reopened teacher session. Never put headers in the report.
    const response = await resultRead;
    const result = await response.json();
    const authorization = await response.request().headerValue("authorization");
    if (!authorization) throw new Error("Missing teacher authorization");
    const probe = async (path: string) => {
      const reply = await page.request.get(path, {
        headers: { authorization, "X-Correlation-ID": crypto.randomUUID() }, maxRedirects: 0,
      });
      requests.push(`PROBE GET ${evidenceRoute(path)} ${reply.status()}`);
      return reply;
    };
    const job = await probe(`/api/v1/recognition/jobs/${encodeURIComponent(result.job_id)}`);
    expect(job.status()).toBe(200);
    expect(await job.json()).toMatchObject({
      session_id: sessionId, job_id: result.job_id, result_id: result.result_id,
      photo_id: result.photo_id, correlation_id: result.correlation_id, status: "completed",
    });
    const denied = await probe(`/api/v1/attendance/sessions/${encodeURIComponent(sessionId)}/export`);
    expect(denied.status()).toBe(409);
    expect(denied.headers()["content-type"]).toContain("application/json");
    await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
    await dialog.getByLabel("Finalization reason").fill("Synthetic teacher authorizes the reviewed roster for export");
    await dialog.getByRole("button", { name: "Confirm finalization" }).click();
    await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeVisible();
  });

  await stage("9 export CSV matches golden (Attendance GET /export)", async () => {
    const exported = page.waitForResponse((r) => r.url().endsWith("/export"));
    const downloaded = page.waitForEvent("download");
    await expectGoldenDownload(page);
    firstExport = await readFile(await (await downloaded).path());
    const response = await exported;
    expect(new URL(response.url()).origin).toBe(new URL(page.url()).origin);
    expect(await response.headerValue("content-disposition")).toBe('attachment; filename="attendance.csv"');
  });

  await stage("10 reopen finalized session by ID and export the same CSV", async () => {
    // This tab now knows one session; the dashboard still shows no count.
    await page.getByRole("button", { name: "Return to modules" }).click();
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await page.getByRole("button", { name: "Load sessions" }).click();
    await expect(page.getByLabel("Attendance session", { exact: true })).toBeVisible();
    await expectNoSessionCount(page);
    await reopen();
    await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
    await expect(page.getByText("Attendance is already finalized for this session.")).toBeVisible();
    const downloaded = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download finalized attendance CSV" }).click();
    const download = await downloaded;
    expect(download.suggestedFilename()).toBe("attendance.csv");
    if (!firstExport?.length) throw new Error("The first export is missing");
    expect((await readFile(await download.path())).equals(firstExport), "Reopened export differs from the first").toBe(true);
  });

  await stage("11 sign-out requests revocation (Keystone stand-in)", async () => {
    const revoked = page.waitForResponse((response) =>
      response.request().method() === "DELETE" && new URL(response.url()).pathname === "/identity/v3/auth/tokens");
    await page.getByRole("button", { name: "Sign out" }).click();
    expect((await revoked).status()).toBe(204);
    await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  });

  const report = process.env.R1_REPORT;
  if (report) await writeFile(report, JSON.stringify({ outcomes, requests }, null, 1));
  expect(outcomes.filter(({ status }) => status !== "pass")).toEqual([]);
});

// Separate fault injection. These responses do not count toward the rehearsal stages.
test("draft edits survive failed saves, conflict cancellation and reauthentication", async ({ page }) => {
  await signIn(page);
  await createSession(page);
  await upload(page);
  await page.getByRole("button", { name: "Open human review" }).click({ timeout: 30_000 });
  const reason = await fillScriptedReview(page);
  const save = page.getByRole("button", { name: "Save draft" });
  for (const [status, code] of [[0, ""], [403, "forbidden"], [404, "not_found"],
    [412, "precondition_failed"], [401, "unauthenticated"]] as const) {
    await page.route("**/review-draft", async (route) => {
      if (!status) return route.abort();
      const correlation = await route.request().headerValue("x-correlation-id");
      await route.fulfill({ status, headers: { "X-Correlation-ID": correlation! },
        json: { code, correlation_id: correlation } });
    }, { times: 1 });
    await save.click();
    await expect(page.getByRole("alert")).toBeVisible();
    if (status === 412) {
      page.once("dialog", (dialog) => dialog.dismiss());
      await page.getByRole("button", { name: "Open current review" }).click();
    }
    if (status === 401) await signIn(page, true);
    await expect(page.getByLabel("Session review reason")).toHaveValue(reason);
    await expect(page.locator("#decision-SYN-006-confirm")).toBeChecked();
  }
  await save.click();
  await expect(page.getByText("Draft saved.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
});


test("logout warns when the server cannot confirm revocation", async ({ page }) => {
  await signIn(page);
  await page.route("**/identity/v3/auth/tokens", (route) => route.fulfill({ status: 503 }));
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("Signed out locally. Server token revocation could not be confirmed.");
});

test("review and finalize timeouts free the UI and Retry reuses the Idempotency-Key", async ({ page }) => {
  test.setTimeout(180_000);
  const keys = new Map<string, string[]>();
  page.on("request", async (request) => {
    const action = /\/(reviews|finalizations)$/.exec(new URL(request.url()).pathname)?.[1];
    if (request.method() !== "POST" || !action) return;
    keys.set(action, [...keys.get(action) ?? [], (await request.headerValue("idempotency-key")) ?? ""]);
  });
  // Hold one request without answering so the client deadline, not the stub, ends it.
  const stall = (glob: string) => page.route(glob, () => undefined, { times: 1 });
  await signIn(page);
  await createSession(page);
  await upload(page);
  await page.getByRole("button", { name: "Open human review" }).click({ timeout: 30_000 });
  await fillScriptedReview(page);
  await stall("**/reviews");
  await page.getByRole("button", { name: "Review final decisions" }).click();
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("timed out", { timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Review final decisions" })).toBeEnabled();
  await alert.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();

  await stall("**/finalizations");
  await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
  await dialog.getByLabel("Finalization reason").fill("Synthetic teacher authorizes the reviewed roster for export");
  await dialog.getByRole("button", { name: "Confirm finalization" }).click();
  await expect(alert).toContainText("timed out", { timeout: 30_000 });
  await alert.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeVisible();
  for (const action of ["reviews", "finalizations"]) {
    const sent = keys.get(action) ?? [];
    expect(sent).toHaveLength(2);
    expect(sent[0]).toMatch(/^[0-9a-f-]{36}$/);
    expect(sent[1]).toBe(sent[0]);
  }
  await page.getByRole("button", { name: "Sign out" }).click();
});

test("a lost session creation is replayed with the original body after a roster change", async ({ page }) => {
  const sent: { key: string | null; body: string | null }[] = [];
  page.on("request", async (request) => {
    if (request.method() !== "POST" || !request.url().endsWith("/attendance/sessions")) return;
    sent.push({ body: request.postData(), key: await request.headerValue("idempotency-key") });
  });
  await signIn(page);
  await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
  // Attendance commits the session, but its answer never reaches the page.
  let committed = "";
  await page.route("**/attendance/sessions", async (route) => {
    const response = await route.fetch();
    expect(response.status()).toBe(201);
    committed = (await response.json()).session_id;
    await route.abort();
  }, { times: 1 });
  await page.getByRole("button", { name: "Start a new attendance session" }).click();
  const alert = page.getByRole("alert");
  await expect(alert.getByRole("button", { name: "Retry" })).toBeVisible();

  // From now on the page would see a newer official roster (simulated answer).
  let rosterReads = 0;
  await page.route("**/rosters/current", async (route) => {
    rosterReads++;
    const response = await route.fetch();
    const roster = await response.json();
    await route.fulfill({ response, json: { ...roster, snapshot_id: "synthetic-newer", roster_version: roster.roster_version + 1 } });
  });
  const replay = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/attendance/sessions"));
  await alert.getByRole("button", { name: "Retry" }).click();
  const answer = await replay;
  expect(answer.status()).toBe(201);
  expect((await answer.json()).session_id).toBe(committed);
  await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
  expect(rosterReads).toBe(0);
  expect(sent).toHaveLength(2);
  expect(sent[0].key).toMatch(/^[0-9a-f-]{36}$/);
  expect(sent[1]).toEqual(sent[0]);
  await page.getByRole("button", { name: "Sign out" }).click();
});

test("a token whose identity carries a privileged role is revoked before any teacher read", async ({ page }) => {
  const reads: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/api/v1/students/") || path.startsWith("/api/v1/attendance/")) reads.push(path);
  });
  await page.route("**/api/v1/auth/me", async (route) => {
    const correlation = await route.request().headerValue("x-correlation-id");
    await route.fulfill({ status: 200, headers: { "X-Correlation-ID": correlation! }, json: {
      subject_id: "synthetic-teacher", project_id: env("R1_PROJECT_ID"), roles: ["teacher", "admin"], module_ids: ["synthetic-module"],
    } });
  });
  await page.goto("/");
  await page.getByLabel("Username").fill(env("R1_USERNAME"));
  await page.getByLabel("Password").fill(env("R1_PASSWORD"));
  await page.getByLabel("Project ID").fill(env("R1_PROJECT_ID"));
  const revoked = page.waitForRequest((request) =>
    request.method() === "DELETE" && new URL(request.url()).pathname === "/identity/v3/auth/tokens");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await revoked;
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  expect(reads).toEqual([]);
});

test("a late result for a replaced photo is refused and the teacher continues with the newer photo", async ({ page, context, request }) => {
  test.setTimeout(180_000);
  // Broker stand-in control (r1_worker): hold delivery so photo A's result arrives after photo B is stored.
  const broker = env("R1_BROKER_URL");
  const control = async (action: "hold" | "release") =>
    expect((await request.post(`${broker}/control/${action}`)).status()).toBe(204);
  const pending = (tab: Page) =>
    expect(tab.getByRole("alert")).toContainText("Recognition is still pending", { timeout: 30_000 });
  await signIn(page);
  const sessionId = await createSession(page);
  const second = await context.newPage();
  await control("hold");
  try {
    await upload(page);
    const photoA = (await page.getByText(/^Photo received: /).textContent())!.replace("Photo received: ", "");
    await pending(page);

    await signIn(second);
    await second.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await second.getByLabel("Existing session ID").fill(sessionId);
    await second.getByRole("button", { name: "Open session", exact: true }).click();
    await expect(second.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
    await upload(second);
    const photoB = (await second.getByText(/^Photo received: /).textContent())!.replace("Photo received: ", "");
    expect(photoB).not.toBe(photoA);
    await pending(second);
  } finally {
    await control("release");
  }

  // Photo A's result is now late: A is no longer the session's selected photo.
  await page.getByRole("alert").getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("button", { name: "Open human review" })).toBeVisible({ timeout: 30_000 });
  const refused = page.waitForResponse((r) => r.url().endsWith("/reconciliations"));
  await page.getByRole("button", { name: "Open human review" }).click();
  expect((await refused).status()).toBe(409);
  await expect(page.getByRole("alert")).toContainText("This photo result can no longer be used. If a newer photo " +
    "was uploaded, continue with that one where it was uploaded, or choose another photo here. Otherwise, reopen " +
    "the session from the module list.");
  await expect(page.getByRole("heading", { name: "Human attendance review" })).toHaveCount(0);
  // The actions the message names exist on this screen.
  await expect(page.getByRole("button", { name: "Choose another photo" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "Back to roster" })).toBeEnabled();

  await second.getByRole("alert").getByRole("button", { name: "Retry" }).click();
  await expect(second.getByRole("button", { name: "Open human review" })).toBeVisible({ timeout: 30_000 });
  const accepted = second.waitForResponse((r) => r.url().endsWith("/reconciliations"));
  await second.getByRole("button", { name: "Open human review" }).click();
  expect((await accepted).status()).toBe(200);
  await expect(second.getByRole("heading", { name: "Human attendance review" })).toBeVisible();
  await fillScriptedReview(second);
  await second.getByRole("button", { name: "Save draft" }).click();
  await expect(second.getByText("Draft saved.", { exact: true })).toBeVisible();
  await second.getByRole("button", { name: "Sign out" }).click();

  // The first tab reopens the session from the module list and reaches B's saved review.
  await page.getByRole("button", { name: "Back to roster" }).click();
  await page.getByRole("button", { name: "Back to modules" }).click();
  await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
  await page.getByLabel("Existing session ID").fill(sessionId);
  await page.getByRole("button", { name: "Open session", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Human attendance review" })).toBeVisible();
  await expect(page.locator("#decision-SYN-006-confirm")).toBeChecked();
  await page.getByRole("button", { name: "Sign out" }).click();
});
