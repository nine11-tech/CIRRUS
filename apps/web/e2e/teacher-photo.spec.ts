/// <reference lib="dom" />

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { expectGoldenDownload, fillScriptedReview, openRoster } from "./teacher-helpers.js";

const uploadPath = "/api/v1/attendance/sessions/synthetic-session/photos";
const jobsPath = "/api/v1/recognition/jobs";
const image = {
  name: "synthetic-classroom.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNQc8r4DwADMgHQlepH/gAAAABJRU5ErkJggg==", "base64"),
};

type Fault = "pass" | "network" | "lost" | "503" | "malformed" | "hold" | "empty" | "failed" | "incomplete" | "timeout"
  | "404" | "409" | "422";
type Phase = "upload" | "discover" | "poll";

declare global {
  interface Window {
    photoRequests: { phase: Phase; path: string; key: string | null; correlation: string | null; photoId: string | null;
      file?: { name: string; type: string; bytes: number[] } }[];
    releasePhotoRequest?: () => void;
  }
}

async function inject(page: Page, plan: Partial<Record<Phase, Fault[]>>) {
  await page.addInitScript(({ plan, uploadPath, jobsPath }) => {
    const original = window.fetch.bind(window);
    window.photoRequests = [];
    window.fetch = async (input, init) => {
      const url = typeof input === "string" ? new URL(input, window.location.href) : null;
      const path = url?.pathname ?? "";
      const phase = path === uploadPath && init?.method === "POST" ? "upload"
        : path === jobsPath ? "discover"
        : path.startsWith(jobsPath + "/") ? "poll" : null;
      if (!phase) return original(input, init);
      const headers = new Headers(init?.headers);
      const correlation = headers.get("X-Correlation-ID");
      const filePart = init?.body instanceof FormData ? init.body.get("file") : null;
      const file = filePart instanceof File
        ? { name: filePart.name, type: filePart.type, bytes: Array.from(new Uint8Array(await filePart.arrayBuffer())) }
        : undefined;
      window.photoRequests.push({
        phase, path, key: headers.get("Idempotency-Key"), correlation, file,
        photoId: url?.searchParams.get("photo_id") ?? null,
      });
      const fault = plan[phase]?.shift();
      if (fault === "network") throw new TypeError("Synthetic network outage before delivery.");
      if (fault === "timeout") {
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener("abort", () => reject(init.signal?.reason), { once: true });
        });
      }
      const responseHeaders = { "X-Correlation-ID": correlation ?? "" };
      if (fault === "404" || fault === "409" || fault === "422" || fault === "503") {
        const code = { 404: "not_found", 409: "conflict", 422: "validation_error", 503: "dependency_unavailable" }[fault];
        return Response.json({ code, correlation_id: correlation }, { status: Number(fault), headers: responseHeaders });
      }
      if (fault === "hold") await new Promise<void>((resolve) => { window.releasePhotoRequest = resolve; });
      if (fault === "empty") return Response.json({ items: [] }, { headers: responseHeaders });
      const reply = await original(input, init);
      if (fault === "lost") {
        if (reply.status !== 201) throw new Error(`Expected a stored receipt before loss, got ${reply.status}.`);
        throw new TypeError("Synthetic loss of a successful upload response.");
      }
      if (fault === "malformed") {
        return Response.json({ state: "stored" }, { status: reply.status, headers: responseHeaders });
      }
      if (fault === "failed" || fault === "incomplete") {
        return Response.json({ ...await reply.json(), status: fault, result_id: "synthetic-terminal-result" },
          { status: reply.status, headers: responseHeaders });
      }
      return reply;
    };
  }, { plan, uploadPath, jobsPath });
}

async function openPhotoPicker(page: Page) {
  await page.goto("/");
  await openRoster(page);
  await page.getByRole("button", { name: "Choose a classroom photo" }).click();
  await expect(page.getByRole("heading", { name: "Classroom photo upload" })).toBeFocused();
}

async function requestLog(page: Page, phase: Phase) {
  return page.evaluate((selected) => window.photoRequests.filter((entry) => entry.phase === selected), phase);
}

const completed = "Completed. The result is ready for human review.";

test("rejects a WebP selection without uploading it", async ({ page }) => {
  await inject(page, {});
  await openPhotoPicker(page);
  const picker = page.getByLabel("Classroom photo", { exact: true });
  await expect(picker).toHaveAttribute("accept", "image/jpeg,image/png");
  await picker.setInputFiles({
    name: "synthetic.webp", mimeType: "image/webp", buffer: Buffer.from("RIFF\x04\x00\x00\x00WEBP"),
  });
  await expect(page.getByRole("alert")).toHaveText("Choose a valid JPEG or PNG image up to 10 MiB.");
  const upload = page.getByRole("button", { name: "Upload photo" });
  await expect(upload).toBeDisabled();
  await upload.evaluate((button: HTMLButtonElement) => button.form!.requestSubmit());
  expect(await requestLog(page, "upload")).toHaveLength(0);
});

test("uploads selected bytes once, shows the receipt and asynchronous progress, and opens bound review", async ({ page }) => {
  await inject(page, { upload: ["hold"] });
  await openPhotoPicker(page);
  const upload = page.getByRole("button", { name: "Upload photo" });
  await expect(upload).toBeDisabled();
  const picker = page.getByLabel("Classroom photo", { exact: true });
  await picker.setInputFiles({ ...image, mimeType: "text/plain" });
  await expect(page.getByRole("alert")).toContainText("Choose a valid JPEG or PNG image");
  await expect(upload).toBeDisabled();
  await picker.setInputFiles(image);
  // Dispatch a second submit synchronously, before React removes the form.
  await upload.evaluate((button: HTMLButtonElement) => {
    const form = button.form!;
    form.requestSubmit();
    form.requestSubmit();
  });
  await expect.poll(() => requestLog(page, "upload").then((log) => log.length)).toBe(1);
  await expect(page.getByText("Uploading the photo…")).toBeVisible();
  await expect(upload).toHaveCount(0);
  expect(await requestLog(page, "discover")).toEqual([]);
  await page.evaluate(() => window.releasePhotoRequest?.());
  await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
  await expect(page.getByText("Processing", { exact: true })).toBeVisible();
  await expect(page.getByText(completed)).toBeVisible();
  const uploads = await requestLog(page, "upload");
  expect(uploads).toEqual([expect.objectContaining({
    key: expect.any(String), correlation: expect.any(String),
    file: { name: image.name, type: image.mimeType, bytes: [...image.buffer] },
  })]);
  await page.getByRole("button", { name: "Open human review" }).click();
  await expect(page.getByText("Result demo-job-1-result · Snapshot synthetic-roster v1")).toBeVisible();
});

for (const [field, replacement] of [
  ["id", "another-result"],
  ["snapshotId", "another-snapshot"],
  ["rosterVersion", 2],
] as const) {
  test(`refuses a completed photo review with mismatched ${field}`, async ({ page }) => {
    await page.addInitScript(({ field, replacement }) => {
      const original = window.fetch.bind(window);
      let overrideNextReview = true;
      window.fetch = async (input, init) => {
        const response = await original(input, init);
        if (overrideNextReview && response.ok && input === "/demo-api/sessions/synthetic-session/review" &&
            init?.method === "GET") {
          overrideNextReview = false;
          const payload = await response.json();
          payload.data.result[field] = replacement;
          return Response.json(payload, { status: response.status, headers: response.headers });
        }
        return response;
      };
    }, { field, replacement });

    await openPhotoPicker(page);
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await page.getByRole("button", { name: "Upload photo" }).click();
    await expect(page.getByText(completed)).toBeVisible();
    const openReview = page.getByRole("button", { name: "Open human review" });
    const review = page.getByRole("heading", { name: "Human attendance review" });
    await openReview.click();
    await expect(page.getByRole("alert")).toContainText("The completed photo result is no longer current.");
    await expect(review).toHaveCount(0);
    await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();

    await openReview.click();
    await expect(review).toBeFocused();
    await expect(page.getByText("Result demo-job-1-result · Snapshot synthetic-roster v1")).toBeVisible();
  });
}

for (const fault of ["network", "lost", "503", "malformed", "timeout"] as const) {
  test(`retains file, key and correlation when upload encounters ${fault}`, async ({ page }) => {
    // The upload deadline is 60 s, longer than every other request; the stalled case waits it out.
    const deadline = fault === "timeout" ? 70_000 : 8000;
    test.setTimeout(deadline + 30_000);
    await inject(page, { upload: [fault] });
    await openPhotoPicker(page);
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await page.getByRole("button", { name: "Upload photo" }).click();
    const alert = page.getByRole("alert");
    const retry = alert.getByRole("button", { name: "Retry", exact: true });
    await expect(retry).toBeVisible({ timeout: deadline });
    await expect(page.getByText(`Selected photo: ${image.name}`)).toBeVisible();
    expect(await requestLog(page, "discover")).toEqual([]);
    await retry.click();
    await expect(page.getByText(completed)).toBeVisible();
    await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
    await expect(page.getByText("Result demo-job-1-result")).toBeVisible();
    const uploads = await requestLog(page, "upload");
    expect(uploads).toHaveLength(2);
    expect(uploads[1]).toEqual(uploads[0]);
    expect(new Set((await requestLog(page, "poll")).map(({ path }) => path))).toEqual(
      new Set([`${jobsPath}/demo-job-1`]),
    );
  });
}

test("retries discovery and job polling over the stored photo without uploading again", async ({ page }) => {
  await inject(page, { discover: ["network"], poll: ["503"] });
  await openPhotoPicker(page);
  await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
  await page.getByRole("button", { name: "Upload photo" }).click();
  const retry = page.getByRole("button", { name: "Retry", exact: true });
  await expect(retry).toBeVisible();
  await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
  expect(await requestLog(page, "poll")).toHaveLength(0);
  await retry.click();
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
  await expect(retry).toBeVisible();
  const discoveries = await requestLog(page, "discover");
  const polls = await requestLog(page, "poll");
  expect(discoveries).toHaveLength(3);
  expect(polls).toHaveLength(1);
  await retry.click();
  await expect(page.getByText(completed)).toBeVisible();
  expect(await requestLog(page, "upload")).toHaveLength(1);
  expect(await requestLog(page, "discover")).toEqual(discoveries);
  expect((await requestLog(page, "poll")).map(({ path }) => path)).toEqual(Array(3).fill(polls[0].path));
});

test("bounds pending discovery and lets the teacher resume it", async ({ page }) => {
  await inject(page, { discover: Array<Fault>(8).fill("empty") });
  await openPhotoPicker(page);
  await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
  await page.getByRole("button", { name: "Upload photo" }).click();
  await expect(page.getByText("Recognition is still pending. Retry to check the stored photo.")).toBeVisible({ timeout: 10000 });
  expect(await requestLog(page, "discover")).toHaveLength(8);
  expect(await requestLog(page, "poll")).toHaveLength(0);
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByText(completed)).toBeVisible();
  expect(await requestLog(page, "upload")).toHaveLength(1);
});

for (const status of ["failed", "incomplete"] as const) {
  test(`shows terminal ${status} and keeps review and export unavailable`, async ({ page }) => {
    await inject(page, { poll: ["pass", status] });
    await openPhotoPicker(page);
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await page.getByRole("button", { name: "Upload photo" }).click();
    await expect(page.getByRole("alert")).toContainText(status);
    await expect(page.getByRole("button", { name: "Open human review" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Download finalized attendance CSV" })).toHaveCount(0);
    const chooseAnother = page.getByRole("button", { name: "Choose another photo" });
    await chooseAnother.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByLabel("Classroom photo", { exact: true })).toBeFocused();
    const upload = page.getByRole("button", { name: "Upload photo" });
    await expect(upload).toBeDisabled();
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await upload.click();
    await expect(page.getByText("Photo received: demo-photo-2")).toBeVisible();
    await expect(page.getByText(completed)).toBeVisible();
    const uploads = await requestLog(page, "upload");
    expect(uploads).toHaveLength(2);
    expect(uploads[0].key).not.toBe(uploads[1].key);
  });
}

for (const phase of ["discover", "poll"] as const) {
  test(`HTTP 404 during ${phase} resumes discovery for the acknowledged photo`, async ({ page }) => {
    await inject(page, { [phase]: ["404"] });
    await openPhotoPicker(page);
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await page.getByRole("button", { name: "Upload photo" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toContainText("Recognition could not find the stored photo or its job.");
    await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
    await expect(page.getByRole("button", { name: "Choose another photo" })).toHaveCount(0);

    const readsBeforeRetry = (await requestLog(page, "discover")).length;
    const retryRequests = await page.evaluate(() => window.photoRequests.length);
    await alert.getByRole("button", { name: "Retry", exact: true }).click();
    await expect(page.getByText(completed)).toBeVisible();
    expect((await page.evaluate(() => window.photoRequests))[retryRequests]).toMatchObject({
      phase: "discover", photoId: "demo-photo-1", key: null,
    });
    const discovery = await requestLog(page, "discover");
    expect(discovery.length).toBeGreaterThan(readsBeforeRetry);
    expect(new Set(discovery.map(({ photoId }) => photoId))).toEqual(new Set(["demo-photo-1"]));
    expect(await requestLog(page, "upload")).toHaveLength(1);
  });
}

for (const fault of ["409", "422"] as const) {
  test(`status HTTP ${fault} preserves the receipt and retries the known job`, async ({ page }) => {
    await inject(page, { poll: [fault] });
    await openPhotoPicker(page);
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
    await page.getByRole("button", { name: "Upload photo" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toContainText(fault === "409" ? "Recognition reported a conflict" : "Recognition could not validate the status request");
    await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
    await expect(page.getByText(`Selected photo: ${image.name}`)).toBeVisible();
    await expect(page.getByRole("button", { name: "Choose another photo" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Upload photo" })).toHaveCount(0);

    const discovery = await requestLog(page, "discover");
    const failedPoll = (await requestLog(page, "poll"))[0];
    await alert.getByRole("button", { name: "Retry", exact: true }).click();
    await expect(page.getByText(completed)).toBeVisible();
    expect(await requestLog(page, "discover")).toEqual(discovery);
    expect((await requestLog(page, "poll")).slice(1)).toEqual([
      expect.objectContaining({ path: failedPoll.path, key: null }),
      expect.objectContaining({ path: failedPoll.path, key: null }),
    ]);
    expect(await requestLog(page, "upload")).toHaveLength(1);
  });
}

test("an upload validation error before receipt allows a valid replacement file", async ({ page }) => {
  await inject(page, {});
  await openPhotoPicker(page);
  const picker = page.getByLabel("Classroom photo", { exact: true });
  const upload = page.getByRole("button", { name: "Upload photo" });
  await picker.setInputFiles({ ...image, buffer: Buffer.from("invalid synthetic PNG") });
  await upload.click();
  await expect(page.getByRole("alert")).toContainText("Choose a valid JPEG or PNG image");
  await expect(page.getByText(/Photo received/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Retry", exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: "Choose another photo" }).click();
  await picker.setInputFiles(image);
  await upload.click();
  await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
  await expect(page.getByText(completed)).toBeVisible();
  const uploads = await requestLog(page, "upload");
  expect(uploads).toHaveLength(2);
  expect(uploads[0].key).not.toBe(uploads[1].key);
});

async function alterNextExport(page: Page) {
  await page.evaluate(() => {
    const fetchExport = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await fetchExport(input, init);
      if (typeof input !== "string" || new URL(input, location.href).pathname !==
        "/demo-api/sessions/synthetic-session/export.csv" || !response.ok) return response;
      window.fetch = fetchExport;
      const bytes = new Uint8Array(await response.arrayBuffer());
      // Flip a single ASCII P/A field and leave every other byte intact.
      const statusIndex = bytes.findIndex((byte, index) =>
        byte === 65 && bytes[index - 1] === 44 && bytes[index + 1] === 10);
      if (statusIndex < 0) throw new Error("Expected an absent row in the synthetic CSV");
      bytes[statusIndex] = 80;
      return new Response(bytes, { status: response.status, headers: response.headers });
    };
  });
}

test("classroom photo progresses through human review and finalization to the exact golden CSV",
  { tag: "@s04-07" }, async ({ page }) => {
  await openPhotoPicker(page);
  await page.getByLabel("Classroom photo", { exact: true }).setInputFiles(image);
  await page.getByRole("button", { name: "Upload photo" }).click();
  await expect(page.getByText("Photo received: demo-photo-1")).toBeVisible();
  await expect(page.getByText(completed)).toBeVisible();
  await page.getByRole("button", { name: "Open human review" }).click();
  await expect(page.getByText("Result demo-job-1-result · Snapshot synthetic-roster v1")).toBeVisible();

  await fillScriptedReview(page);
  await page.getByRole("button", { name: "Review final decisions" }).click();
  await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();
  await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
  await dialog.getByLabel("Finalization reason").fill("Synthetic teacher approves the classroom photo review");
  await dialog.getByRole("button", { name: "Confirm finalization" }).click();
  await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeFocused();
  if (process.env.CIRRUS_ACCEPTANCE_FLIP_PA === "1") await alterNextExport(page);
  await expectGoldenDownload(page);
});
