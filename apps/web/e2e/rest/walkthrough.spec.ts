/// <reference lib="dom" />
// R1 REST walkthrough (VITE_API_MODE=rest build) against tests/integration/r1_rest/r1_stack.py.
// Repeats the README teacher walkthrough with a real photo upload instead of a stored sample
// and records each stage as pass / fail / blocked in R1_REPORT (JSON).
import { writeFile } from "node:fs/promises";
import { crc32, deflateSync } from "node:zlib";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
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

type Outcome = { stage: string; status: "pass" | "fail" | "blocked"; detail?: string };

test("R1 REST walkthrough", async ({ page }) => {
  const outcomes: Outcome[] = [];
  const requests: string[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/identity/")) {
      requests.push(`${response.request().method()} ${url.pathname} ${response.status()}`);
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
    } catch (error) {
      failed = true;
      const alert = await page.getByRole("alert").first().textContent({ timeout: 500 }).catch(() => null);
      outcomes.push({ stage: name, status: "fail", detail: [String(error).split("\n")[0], alert && `UI: ${alert}`]
        .filter(Boolean).join(" | ") });
    }
  }

  await stage("1 sign-in (Keystone v3 password -> Auth /me)", async () => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
    await page.getByLabel("Username").fill(env("R1_USERNAME"));
    await page.getByLabel("Password").fill(env("R1_PASSWORD"));
    await page.getByLabel("Project ID").fill(env("R1_PROJECT_ID"));
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Authorized module selection" })).toBeVisible();
    await expect(page.getByText(`Teacher synthetic-teacher · Project ${env("R1_PROJECT_ID")}`)).toBeVisible();
  });

  await stage("2 modules and current official roster (Students)", async () => {
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await page.getByRole("button", { name: "View current official roster" }).click();
    await expect(page.getByRole("heading", { name: "Current official roster" })).toBeVisible();
    await expect(page.getByText(/· 6 students$/)).toBeVisible();
    await expect(page.getByText("Source synthetic-administration", { exact: false })).toBeVisible();
    await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("rowheader"))
      .toHaveText(["SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004"]);
    await page.getByRole("button", { name: "Back to modules" }).click();
  });

  await stage("3 session create and bound snapshot (Attendance + Students)", async () => {
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    await page.getByRole("button", { name: "Start a new attendance session" }).click();
    await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeVisible();
    await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("row")).toHaveCount(7);
    await expect(page.getByRole("button", { name: "Continue to sample" })).toHaveCount(0);
  });

  await stage("4 photo upload (Attendance -> Swift)", async () => {
    await page.getByRole("button", { name: "Choose a classroom photo" }).click();
    await page.getByLabel("Classroom photo", { exact: true }).setInputFiles({
      name: "synthetic-classroom.png", mimeType: "image/png", buffer: syntheticPng(),
    });
    await page.getByRole("button", { name: "Upload photo" }).click();
    await expect(page.getByText(/^Photo received: /)).toBeVisible({ timeout: 15_000 });
  });

  await stage("5 recognition poll (Recognition v1 jobs)", async () => {
    await expect(page.getByRole("button", { name: "Open human review" })).toBeVisible({ timeout: 30_000 });
  });

  await stage("6 reconcile and human review (Attendance + Recognition result)", async () => {
    await page.getByRole("button", { name: "Open human review" }).click();
    await expect(page.getByRole("heading", { name: "Human attendance review" })).toBeVisible();
    await fillScriptedReview(page);
    await page.getByRole("button", { name: "Review final decisions" }).click();
    await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();
  });

  await stage("7 finalize (Attendance reviews + finalizations)", async () => {
    await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
    await dialog.getByLabel("Finalization reason").fill("Synthetic teacher authorizes the reviewed roster for export");
    await dialog.getByRole("button", { name: "Confirm finalization" }).click();
    await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeVisible();
  });

  await stage("8 export CSV matches golden (Attendance GET /export)", async () => {
    await expectGoldenDownload(page);
  });

  await stage("9 sign-out revokes the browser token", async () => {
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  });

  const report = process.env.R1_REPORT;
  if (report) await writeFile(report, JSON.stringify({ outcomes, requests }, null, 1));
  expect(outcomes.filter(({ status }) => status !== "pass")).toEqual([]);
});
