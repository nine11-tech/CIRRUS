/// <reference lib="dom" />

import { createHash } from "node:crypto";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { fillScriptedReview, openRoster } from "./teacher-helpers.js";

const evidence = process.env.CIRRUS_UI_EVIDENCE_DIR;
const themes = ["light", "dark"] as const;
const viewports = [
  { name: "desktop", width: 1440, height: 1000 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "mobile", width: 320, height: 740 },
] as const;
const classroomImage = {
  name: "synthetic-classroom.png",
  mimeType: "image/png",
  buffer: Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNQc8r4DwADMgHQlepH/gAAAABJRU5ErkJggg==",
    "base64",
  ),
};

function button(page: Page, name: string) {
  return page.getByRole("button", { name, exact: true });
}

function heading(page: Page, name: string) {
  return page.getByRole("heading", { name, exact: true });
}

async function expectNoOverflow(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(page.viewportSize()?.width);
}

async function expectPaletteContrast(page: Page) {
  const pairs = await page.evaluate(() => {
    const style = getComputedStyle(document.documentElement);
    const textPairs = [
      ["ink", "canvas"], ["ink", "surface"], ["muted", "surface"], ["muted", "surface-soft"],
      ["accent-ink", "accent"], ["accent-ink", "accent-hover"], ["tint-ink", "tint"],
      ["accent-secondary-ink", "accent-secondary"], ["danger-ink", "danger-surface"],
      ["card-primary-ink", "card-primary-start"], ["card-primary-ink", "card-primary-end"],
      ["accent-secondary-ink", "card-secondary-start"], ["accent-secondary-ink", "card-secondary-end"],
      ["contrast-ink", "contrast"], ["contrast-ink", "feature-end"], ["accent", "feature-end"],
    ];
    const interfacePairs = [
      ["control-border", "surface"], ["control-border", "surface-soft"],
      ["focus", "canvas"], ["focus", "surface"], ["focus", "surface-soft"], ["focus", "tint"],
      ["focus", "danger-surface"], ["danger-border", "surface"], ["danger-border", "surface-soft"],
    ];
    function luminance(token: string) {
      const hex = style.getPropertyValue(`--${token}`).trim().slice(1);
      if (!/^([a-f0-9]{3}|[a-f0-9]{6})$/i.test(hex)) throw new Error(`Unexpected color token ${token}`);
      const weights = [0.2126, 0.7152, 0.0722];
      return (hex.length === 3 ? [...hex].map((digit) => digit.repeat(2)) : hex.match(/../g)!)
        .reduce((sum, channel, index) => {
          const srgb = parseInt(channel, 16) / 255;
          return sum + weights[index] * (srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4);
        }, 0);
    }
    return [textPairs, interfacePairs].flatMap((group, index) => group.map(([foreground, background]) => {
      const colors = [luminance(foreground), luminance(background)];
      return {
        foreground, background, ratio: (Math.max(...colors) + 0.05) / (Math.min(...colors) + 0.05),
        minimum: index === 0 ? 4.5 : 3,
      };
    }));
  });
  for (const { foreground, background, ratio, minimum } of pairs) {
    expect(ratio, `${foreground} against ${background}`).toBeGreaterThanOrEqual(minimum);
  }
  await test.info().attach("palette-contrast", {
    contentType: "application/json",
    body: JSON.stringify(pairs, null, 2),
  });
}

for (const { theme, viewport } of themes.flatMap((theme) => viewports.map((viewport) => ({ theme, viewport })))) {
  test(`the complete teacher workflow and golden download in ${theme} theme on ${viewport.name}`, async ({ page }) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.emulateMedia({ colorScheme: theme });
    const capture = async (screen: string) => {
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expectNoOverflow(page);
      if (evidence) {
        await page.screenshot({
          path: join(evidence, "screenshots", theme, viewport.name, `${screen}.png`),
          fullPage: true,
          animations: "disabled",
        });
      }
    };

    // Hold the poll in this test so the real fixture's processing state can be inspected.
    await page.addInitScript(() => {
      const original = window.fetch.bind(window);
      let polls = 0;
      window.fetch = async (input, init) => {
        if (typeof input === "string" && new URL(input, location.href).pathname.startsWith("/api/v1/recognition/jobs/")
            && ++polls === 2) {
          await new Promise<void>((resolve) => {
            document.addEventListener("cirrus-test-release-poll", () => resolve(), { once: true });
          });
        }
        return original(input, init);
      };
    });
    await page.goto("/");
    await expect(page.getByLabel("Teacher identity")).toBeVisible();
    if (viewport.name === "desktop") await expectPaletteContrast(page);
    await page.keyboard.press("Tab");
    const skip = page.getByRole("link", { name: "Skip to main content" });
    await expect(skip).toBeFocused();
    await expect(skip).toHaveCSS("outline-style", "solid");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("main")).toBeFocused();
    await capture("01-sign-in");
    await page.getByLabel("Teacher identity").selectOption("synthetic-reviewer");
    await button(page, "Sign in").click();
    const module = page.getByLabel("Module", { exact: true });
    await expect(module).toBeEnabled();
    await capture("02-dashboard");
    await module.selectOption("synthetic-module");
    await button(page, "View current official roster").click();
    await expect(page.getByRole("table", { name: "Official roster in snapshot order" })).toBeVisible();
    await capture("03-current-roster");
    await button(page, "Back to modules").click();
    await button(page, "Load sessions").click();
    const session = page.getByLabel("Attendance session");
    await expect(session).toBeEnabled();
    await capture("04-sessions");
    await session.selectOption("synthetic-session");
    await button(page, "Open official roster").click();
    await expect(heading(page, "Session and official roster")).toBeFocused();
    await capture("05-session-roster");

    await button(page, "Continue to sample").click();
    await expect(heading(page, "Synthetic sample submission")).toBeFocused();
    await capture("06-sample-selection");
    await button(page, "Back to roster").click();
    await button(page, "Choose a classroom photo").click();
    const picker = page.getByLabel("Classroom photo", { exact: true });
    await expect(picker).toBeVisible();
    await capture("07-photo-upload");
    await picker.setInputFiles({ name: "unsupported.txt", mimeType: "text/plain", buffer: Buffer.from("synthetic") });
    await expect(page.getByRole("alert")).toHaveText("Choose a supported, nonempty image up to 10 MiB.");
    await expect(button(page, "Upload photo")).toBeDisabled();
    await capture("08-upload-error");
    await picker.setInputFiles(classroomImage);
    await button(page, "Upload photo").click();
    await expect(page.getByText("Processing", { exact: true })).toBeVisible();
    await capture("09-recognition-processing");
    await expect.poll(() => page.evaluate(() => {
      document.dispatchEvent(new Event("cirrus-test-release-poll"));
      return document.body.textContent?.includes("The result is ready for human review.");
    })).toBe(true);
    await capture("10-recognition-complete");
    await button(page, "Open human review").click();
    await expect(heading(page, "Human attendance review")).toBeFocused();
    await capture("11-detection-review");
    await page.getByRole("link", { name: "Attendance decisions" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("group", { name: "Individual attendance decisions" })).toBeFocused();
    await button(page, "Review final decisions").click();
    const issues = page.getByRole("alert", { name: "Complete the review" });
    await expect(issues).toBeFocused();
    await capture("12-review-error");
    const initialIssues = await issues.getByRole("link").count();
    const missingReason = issues.getByRole("link", { name: /^Give a reason for detection/ }).first();
    await missingReason.focus();
    const href = await missingReason.getAttribute("href");
    if (!href) throw new Error("Review error is missing its field target");
    const field = page.locator(href);
    await page.keyboard.press("Enter");
    await expect(field).toBeFocused();
    await expect(field).toHaveAccessibleDescription(/^Give a reason for detection/);
    await field.fill("   ");
    await expect(issues.getByRole("link")).toHaveCount(initialIssues);
    await field.fill("Synthetic detection reason");
    await expect(field).toBeFocused();
    await expect(field).not.toHaveAttribute("aria-invalid", "true");
    await expect(issues.getByRole("link")).toHaveCount(initialIssues - 1);

    await fillScriptedReview(page);
    await expect(issues).toHaveCount(0);
    const firstAbsence = page.getByRole("checkbox").first();
    const confirmId = await firstAbsence.getAttribute("id");
    if (!confirmId) throw new Error("An absence confirmation is missing its ID");
    const confirmation = page.locator(`[id="${confirmId}"]`);
    const decision = page.locator(`[id="${confirmId.replace(/-confirm$/, "-status")}"]`);
    await confirmation.focus();
    await page.keyboard.press("Space");
    await expect(issues.getByRole("link")).toHaveCount(1);
    await expect(confirmation).toHaveAccessibleDescription(/^Confirm the absence for/);
    await decision.selectOption("P");
    await expect(confirmation).toHaveCount(0);
    await expect(issues).toHaveCount(0);
    await decision.selectOption("A");
    await expect(issues.getByRole("link")).toHaveCount(1);
    await confirmation.focus();
    await page.keyboard.press("Space");
    await expect(issues).toHaveCount(0);
    await capture("13-attendance-correction");
    await button(page, "Review final decisions").click();
    await expect(heading(page, "Attendance finalization")).toBeFocused();
    await capture("14-finalization");
    await button(page, "Finalize attendance").click();
    const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
    await capture("15-finalization-dialog");
    const finalizationReason = dialog.getByLabel("Finalization reason");
    const confirmFinalization = dialog.getByRole("button", { name: "Confirm finalization" });
    await confirmFinalization.focus();
    await page.keyboard.press("Enter");
    await expect(finalizationReason).toBeFocused();
    await expect(finalizationReason).toHaveAccessibleDescription("Enter a finalization reason.");
    await finalizationReason.fill("   ");
    await expect(dialog.getByRole("alert")).toBeVisible();
    await finalizationReason.fill("Synthetic teacher approves the reviewed attendance");
    await expect(dialog.getByRole("alert")).toHaveCount(0);
    await confirmFinalization.focus();
    await page.keyboard.press("Enter");

    await expect(heading(page, "Authorized CSV export")).toBeFocused();
    await capture("16-csv-export");
    const downloadPromise = page.waitForEvent("download");
    await button(page, "Download finalized attendance CSV").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toBe("attendance.csv");
    const bytes = await readFile(await download.path());
    const golden = await readFile(new URL("../../../tests/fixtures/attendance/expected-reviewed.csv", import.meta.url));
    expect(bytes.equals(golden)).toBe(true);
    expect(bytes.length).toBe(235);
    expect(createHash("sha256").update(bytes).digest("hex")).toBe(
      "ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4",
    );
    const statuses = bytes.toString("utf8").trimEnd().split("\n").slice(1).map((row) => row.split(",").at(-1));
    expect(statuses.filter((status) => status === "P")).toHaveLength(4);
    expect(statuses.filter((status) => status === "A")).toHaveLength(2);
    if (evidence) {
      await mkdir(join(evidence, "csv"), { recursive: true });
      await download.saveAs(join(evidence, "csv", `attendance-${theme}-${viewport.name}.csv`));
    }
    await expect(page.getByRole("status")).toHaveText("CSV download started.");
    await capture("17-export-success");
  });
}

for (const theme of themes) {
  test(`stored sample recognition fails safely in ${theme} theme`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.emulateMedia({ colorScheme: theme });
    await page.goto("/");
    await openRoster(page);
    await button(page, "Continue to sample").click();
    await page.getByLabel("Synthetic sample", { exact: true }).selectOption("failed");
    await button(page, "Submit synthetic sample").click();
    await expect(page.getByText("Queued", { exact: true })).toBeVisible();
    if (evidence) await page.screenshot({ path: join(evidence, "screenshots", theme, "21-sample-recognition.png") });
    await button(page, "Advance demo processing").click();
    await expect(page.getByText("Processing", { exact: true })).toBeVisible();
    await button(page, "Advance demo processing").click();
    await expect(page.getByRole("alert")).toContainText("Recognition failed.");
    await expect(button(page, "Open human review")).toHaveCount(0);
    if (evidence) await page.screenshot({ path: join(evidence, "screenshots", theme, "22-recognition-failed.png") });
  });

  test(`teacher identity loading and empty states in ${theme} theme`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.emulateMedia({ colorScheme: theme });
    await page.addInitScript(() => {
      const original = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        if (typeof input !== "string" || !input.endsWith("/demo-api/identities")) return original(input, init);
        await new Promise<void>((resolve) => {
          document.addEventListener("cirrus-test-release-identities", () => resolve(), { once: true });
        });
        return Response.json({ ok: true, data: [] });
      };
    });
    await page.goto("/");
    await expect(page.getByRole("status")).toHaveText("Loading synthetic identities…");
    if (evidence) await page.screenshot({ path: join(evidence, "screenshots", theme, "19-loading.png"), animations: "disabled" });
    await page.evaluate(() => document.dispatchEvent(new Event("cirrus-test-release-identities")));
    await expect(page.getByRole("status")).toHaveText("No synthetic teacher identities are available.");
    await expect(button(page, "Sign in")).toHaveCount(0);
    if (evidence) await page.screenshot({ path: join(evidence, "screenshots", theme, "20-empty.png") });
  });
}

test("theme follows system changes until explicitly selected and persists across reloads", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");
  const root = page.locator("html");
  await expect(root).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root).toHaveAttribute("data-theme", "light");

  await button(page, "Switch to dark theme").focus();
  await page.keyboard.press("Enter");
  await expect(root).toHaveAttribute("data-theme", "dark");
  await expect(button(page, "Switch to light theme")).toBeFocused();
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "dark");

  await button(page, "Switch to light theme").click();
  await page.emulateMedia({ colorScheme: "dark" });
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "light");
});
