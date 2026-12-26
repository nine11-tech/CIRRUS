/// <reference lib="dom" />
// S04-07 deployment mode: the real teacher path through the deployed REST UI.
// Started only by scripts/run-acceptance.mjs --mode deployment. No route interception, no MSW and no
// fixture data: every value comes from the runner's checked inputs. The outcome file holds stage names
// and statuses only. The runner compares the downloaded bytes itself.
import { readFileSync } from "node:fs";
import { readFile, writeFile } from "node:fs/promises";
import { extname, join } from "node:path";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

type Resolution = { student_id: string | null; reason: string };
type Plan = {
  credentials: string;
  photo: string;
  photoType: string;
  output: string;
  review: {
    module_id: string;
    reason: string;
    finalization_reason: string;
    decisions: { student_id: string; status: "P" | "A"; reason: string }[];
    resolutions?: (Resolution & { detection_id: string })[];
    default_resolution?: Resolution;
  };
};
type Stage = { stage: string; status: "pass" | "fail" | "blocked"; reason?: string };
// Counts only: detection and candidate identifiers never leave the browser process.
type Recognition = { detections: number; matched: number; unknown: number; uncertain: number; flagged: number;
  resolvedByPlan: number; resolvedByDefault: number };
type Detection = { assessment: string; candidates: unknown[] };

class StageFailure extends Error {
  constructor(readonly reason: string) {
    super(reason);
  }
}

const tokens = "/identity/v3/auth/tokens";
const recognitionResults = "/api/v1/recognition/results/";
// Per-stage step timeouts. The test timeout exceeds their sum, so sign-out always gets its own budget.
const budgets = JSON.parse(readFileSync(new URL("./stage-budgets.json", import.meta.url), "utf8")) as
  { stages: Record<string, number>; testTimeoutMs: number };
const byId = (page: Page, id: string) => page.locator(`[id="${id}"]`);

test("deployment teacher path", { tag: "@s04-07-deployment" }, async ({ page }) => {
  test.setTimeout(budgets.testTimeoutMs);
  const plan = JSON.parse(await readFile(process.env.CIRRUS_DEPLOY_PLAN!, "utf8")) as Plan;
  const credentials = JSON.parse(await readFile(plan.credentials, "utf8")) as
    { username: string; password: string; project_id: string };
  const { review } = plan;
  const ids = review.decisions.map(({ student_id: id }) => id);
  const stages: Stage[] = [];
  let loginStatus: number | null = null;
  let recognition: Recognition | null = null;
  let result: Promise<Detection[] | null> | null = null;
  let firstError: unknown = null;
  // True once Keystone issued a token, so sign-out is attempted even after a later stage fails.
  let signedIn = false;
  page.on("response", (response) => {
    if (response.request().method() === "POST" && new URL(response.url()).pathname === tokens) {
      loginStatus = response.status();
    }
    // The recognition result the UI read: the last 200 response for a result of this session.
    if (response.request().method() === "GET" && response.status() === 200
      && new URL(response.url()).pathname.startsWith(recognitionResults)) {
      result = response.json().then((body) => Array.isArray(body?.detections) ? body.detections as Detection[] : null,
        () => null);
    }
  });

  async function stage(name: string, body: () => Promise<void>, always = false) {
    if (firstError !== null && !always) {
      stages.push({ stage: name, status: "blocked" });
      return;
    }
    try {
      await test.step(name, body, { timeout: budgets.stages[name] });
      stages.push({ stage: name, status: "pass" });
    } catch (error) {
      // The first failure stays the test's error; a later sign-out failure is only recorded.
      if (firstError === null) firstError = error;
      stages.push({ stage: name, status: "fail", ...(error instanceof StageFailure ? { reason: error.reason } : {}) });
    }
  }

  try {
    await stage("sign_in", async () => {
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible({ timeout: 30_000 });
      if (await page.evaluate(async () => Boolean(navigator.serviceWorker?.controller)
        || (await navigator.serviceWorker?.getRegistrations() ?? []).length > 0)) {
        throw new StageFailure("service_worker_active");
      }
      // The demo build signs in by choosing a synthetic identity; the REST build asks Keystone.
      if (await page.getByLabel("Teacher identity").count() > 0 || await page.getByLabel("Password").count() === 0) {
        throw new StageFailure("demo_build_detected");
      }
      await page.getByLabel("Username").fill(credentials.username);
      await page.getByLabel("Password").fill(credentials.password);
      await page.getByLabel("Project ID").fill(credentials.project_id);
      const answered = page.waitForResponse((response) =>
        response.request().method() === "POST" && new URL(response.url()).pathname === tokens);
      await page.getByRole("button", { name: "Sign in", exact: true }).click();
      const status = (await answered).status();
      signedIn = status === 201;
      if (status === 401 || status === 403) throw new StageFailure("login_refused");
      await expect(page.getByRole("heading", { name: "Authorized module selection" })).toBeVisible({ timeout: 30_000 });
    });

    await stage("roster", async () => {
      await page.getByLabel("Module", { exact: true }).selectOption(review.module_id);
      await page.getByRole("button", { name: "View current official roster" }).click();
      await expect(page.getByRole("heading", { name: "Current official roster" })).toBeVisible();
      await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("rowheader"))
        .toHaveText(ids);
      await page.getByRole("button", { name: "Back to modules" }).click();
    });

    await stage("session", async () => {
      await page.getByLabel("Module", { exact: true }).selectOption(review.module_id);
      const created = page.waitForResponse((response) => response.request().method() === "POST"
        && new URL(response.url()).pathname.endsWith("/attendance/sessions"));
      await page.getByRole("button", { name: "Start a new attendance session" }).click();
      expect((await created).status()).toBe(201);
      await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
      await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("rowheader"))
        .toHaveText(ids);
    });

    await stage("upload", async () => {
      await page.getByRole("button", { name: "Choose a classroom photo" }).click();
      await page.getByLabel("Classroom photo", { exact: true }).setInputFiles({
        name: `synthetic-classroom${extname(plan.photo).toLowerCase() || ".png"}`,
        mimeType: plan.photoType,
        buffer: await readFile(plan.photo),
      });
      await page.getByRole("button", { name: "Upload photo" }).click();
      await expect(page.getByText(/^Photo received: /)).toBeVisible({ timeout: 70_000 });
    });

    await stage("recognition", async () => {
      await expect(page.getByRole("button", { name: "Open human review" })).toBeVisible({ timeout: 120_000 });
    });

    await stage("review", async () => {
      await page.getByRole("button", { name: "Open human review" }).click();
      await expect(page.getByRole("heading", { name: "Human attendance review" })).toBeVisible();
      const detections = result ? await result : null;
      const labels = await page.locator("label").filter({ hasText: /^Resolution for / }).allTextContents();
      let resolvedByPlan = 0;
      let resolvedByDefault = 0;
      for (const detection of labels.map((label) => label.slice("Resolution for ".length))) {
        const planned = review.resolutions?.find(({ detection_id: id }) => id === detection);
        const entry = planned ?? review.default_resolution;
        if (!entry) throw new StageFailure("review_plan_incomplete");
        // default_resolution may only exclude; the runner also rejects any other plan.
        if (!planned && entry.student_id !== null) throw new StageFailure("review_plan_incomplete");
        if (planned) resolvedByPlan += 1;
        else resolvedByDefault += 1;
        await page.getByLabel(`Resolution for ${detection}`, { exact: true })
          .selectOption(entry.student_id === null ? "excluded" : `student:${entry.student_id}`);
        await page.getByLabel(`Reason for ${detection}`, { exact: true }).fill(entry.reason);
      }
      for (const { student_id: id, status, reason } of review.decisions) {
        await byId(page, `decision-${id}-status`).selectOption(status);
        await byId(page, `decision-${id}-reason`).fill(reason);
        if (status === "A") await byId(page, `decision-${id}-confirm`).check();
      }
      await page.getByLabel("Session review reason").fill(review.reason);
      if (detections) {
        const matched = detections.filter(({ assessment, candidates }) =>
          assessment === "reliable" && candidates.length === 1).length;
        const unknown = detections.filter(({ assessment }) => assessment === "unknown").length;
        recognition = { detections: detections.length, matched, unknown,
          uncertain: detections.length - matched - unknown, flagged: labels.length, resolvedByPlan, resolvedByDefault };
      }
    });

    await stage("submit_review", async () => {
      const present = review.decisions.filter(({ status }) => status === "P").length;
      await page.getByRole("button", { name: "Review final decisions" }).click();
      await expect(page.getByText(`${present} Present (P) · ${ids.length - present} Absent (A)`))
        .toBeVisible({ timeout: 70_000 });
    });

    await stage("finalize", async () => {
      await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
      await dialog.getByLabel("Finalization reason").fill(review.finalization_reason);
      await dialog.getByRole("button", { name: "Confirm finalization" }).click();
      await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeVisible({ timeout: 70_000 });
    });

    await stage("download", async () => {
      await expect(page.getByRole("table", { name: "Finalized attendance in official roster order" })
        .getByRole("rowheader")).toHaveText(ids);
      const exported = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/export"));
      const download = page.waitForEvent("download");
      await page.getByRole("button", { name: "Download finalized attendance CSV" }).click();
      const response = await exported;
      expect(response.status()).toBe(200);
      expect(new URL(response.url()).origin).toBe(new URL(page.url()).origin);
      await (await download).saveAs(join(plan.output, "downloaded.csv"));
    });

    if (!signedIn) stages.push({ stage: "sign_out", status: "blocked" });
    else await stage("sign_out", async () => {
      // Close an open modal dialog left by a failed stage so the header's Sign out button can be used.
      if (await page.locator("dialog[open]").count() > 0) await page.keyboard.press("Escape");
      const revoked = page.waitForResponse((response) =>
        response.request().method() === "DELETE" && new URL(response.url()).pathname === tokens);
      await page.getByRole("button", { name: "Sign out" }).click();
      expect((await revoked).status()).toBe(204);
      await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
      await expect(page.getByRole("alert")).toHaveCount(0);
    }, true);
  } finally {
    await writeFile(join(plan.output, "outcome.json"), JSON.stringify({ stages, loginStatus, recognition }, null, 1),
      { mode: 0o600 });
  }
  if (firstError !== null) throw firstError;
});
