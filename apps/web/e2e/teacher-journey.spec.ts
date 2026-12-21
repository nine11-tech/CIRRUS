import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { array, choice, object, readReviewSubmission, readSavedReview, text } from "../src/api/demo-contract.js";

const fixtures = new URL("../../../tests/fixtures/attendance/", import.meta.url);

async function openRoster(page: Page) {
  await page.getByLabel("Teacher identity").selectOption("synthetic-reviewer");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Authorized module selection" })).toBeFocused();
  await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
  await page.getByRole("button", { name: "Load sessions" }).click();
  await page.getByLabel("Attendance session").selectOption("synthetic-session");
  await page.getByRole("button", { name: "Open official roster" }).click();
  await expect(page.getByRole("heading", { name: "Session and official roster" })).toBeFocused();
  await expect(page.getByRole("table", { name: "Official roster in snapshot order" }).getByRole("row")).toHaveCount(7);
}

async function runSample(page: Page, caseName: string) {
  await page.getByLabel("Synthetic sample", { exact: true }).selectOption(caseName);
  await page.getByRole("button", { name: "Submit synthetic sample" }).click();
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Advance demo processing" }).click();
  await expect(page.getByText("Processing", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Advance demo processing" }).click();
}

async function fillScriptedReview(page: Page) {
  const scripted = object(
    JSON.parse(await readFile(new URL("review-decisions.json", fixtures), "utf8")),
    "review fixture",
  );
  for (const { id, selection, reason } of array(scripted.resolutions, "resolutions", (value) => {
    const entry = object(value, "resolution");
    return {
      id: text(entry.detection_id, "detection_id"),
      selection: entry.student_id === null ? "excluded" : `student:${text(entry.student_id, "student_id")}`,
      reason: text(entry.reason, "reason"),
    };
  })) {
    await page.getByLabel(`Resolution for ${id}`).selectOption(selection);
    await page.getByLabel(`Reason for ${id}`, { exact: true }).fill(reason);
  }
  for (const { id, status, reason } of array(scripted.decisions, "decisions", (value) => {
    const entry = object(value, "decision");
    return {
      id: text(entry.student_id, "student_id"),
      status: choice(entry.status, "status", "P", "A"),
      reason: text(entry.reason, "reason"),
    };
  })) {
    await page.locator(`#decision-${id}-status`).selectOption(status);
    await page.locator(`#decision-${id}-reason`).fill(reason);
    if (status === "A") await page.locator(`#decision-${id}-confirm`).check();
  }
  const reason = text(scripted.reason, "reason");
  await page.getByLabel("Session review reason").fill(reason);
  return reason;
}

test("teacher reviews all official rows, confirms finalization, and downloads the golden CSV", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to main content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  await openRoster(page);
  await page.getByRole("button", { name: "Continue to sample" }).click();
  await page.getByText("Non-biometric attendance information", { exact: true }).click();
  await expect(page.getByText(/Use your institution’s approved non-biometric/)).toBeVisible();
  await runSample(page, "reviewed-example");
  await page.getByRole("button", { name: "Open human review" }).click();
  await expect(page.getByRole("heading", { name: "Human attendance review" })).toBeFocused();

  const reason = await fillScriptedReview(page);
  const confirmation = page.getByRole("checkbox").first();
  await confirmation.uncheck();
  await page.getByRole("button", { name: "Review final decisions" }).click();
  const summary = page.getByRole("alert", { name: "Complete the review" });
  await expect(summary).toBeFocused();
  await summary.getByRole("link", { name: /Confirm the absence/ }).click();
  await expect(confirmation).toBeFocused();
  await page.keyboard.press("Space");

  await page.getByRole("button", { name: "Review final decisions" }).click();
  await expect(page.getByText("4 Present (P) · 2 Absent (A)")).toBeVisible();
  const opener = page.getByRole("button", { name: "Finalize attendance", exact: true });
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();

  await page.getByRole("button", { name: "Back to review" }).click();
  await expect(page.getByLabel("Session review reason")).toHaveValue(reason);
  await expect(confirmation).toBeChecked();
  await page.getByRole("button", { name: "Review final decisions" }).click();
  await opener.click();
  const finalizationReason = dialog.getByLabel("Finalization reason");
  const confirm = dialog.getByRole("button", { name: "Confirm finalization" });
  await expect(finalizationReason).toHaveValue("");
  for (const blank of ["", "   "]) {
    await finalizationReason.fill(blank);
    await confirm.click();
    await expect(dialog.getByRole("alert")).toHaveText("Enter a finalization reason.");
    await expect(finalizationReason).toBeFocused();
  }
  const approval = "Synthetic teacher authorizes the reviewed roster for export";
  await finalizationReason.fill(approval);
  const finalizationRequest = page.waitForRequest((request) => request.url().endsWith("/finalize"));
  await confirm.click();
  expect((await finalizationRequest).postDataJSON()).toMatchObject({ reason: approval });
  await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeFocused();
  const table = page.getByRole("table", { name: "Finalized attendance in official roster order" });
  await expect(table.getByRole("rowheader")).toHaveText([
    "SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004",
  ]);
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download finalized attendance CSV" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("attendance.csv");
  const downloadPath = await download.path();
  if (!downloadPath) throw new Error("The browser download has no local file.");
  expect(await readFile(downloadPath)).toEqual(await readFile(new URL("expected-reviewed.csv", fixtures)));

  await page.getByRole("button", { name: "Reset demo" }).click();
  await expect(page.getByRole("heading", { name: "Teacher sign-in" })).toBeFocused();
});

test("a stale review cannot overwrite a newer review and can reload the current revision", async ({ page }) => {
  await page.goto("/");
  await openRoster(page);
  await page.getByRole("button", { name: "Continue to sample" }).click();
  await runSample(page, "reviewed-example");
  await page.getByRole("button", { name: "Open human review" }).click();
  await fillScriptedReview(page);

  const save = page.getByRole("button", { name: "Review final decisions" });
  const firstResponse = page.waitForResponse((response) =>
    response.url().endsWith("/review") && response.request().method() === "PUT",
  );
  await save.click();
  const response = await firstResponse;
  expect(response.ok()).toBe(true);
  const submitted = readReviewSubmission(response.request().postDataJSON());
  const saved = readSavedReview(object(await response.json(), "save response").data);
  await page.getByRole("button", { name: "Back to review" }).click();

  const newerReason = "A second synthetic teacher verified the review";
  const newerSave = await page.evaluate(async ({ submitted, revision, newerReason }) => {
    const auth = await fetch("/demo-api/auth/sign-in", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ identityId: "synthetic-review-only" }),
    });
    if (!auth.ok) throw new Error(`Could not sign in the second reviewer (${auth.status}).`);
    const { data: { handle } } = await auth.json() as { data: { handle: string } };
    const update = await fetch(`/demo-api/sessions/${submitted.sessionId}/review`, {
      method: "PUT",
      headers: { Authorization: `Bearer ${handle}`, "Content-Type": "application/json" },
      body: JSON.stringify({ ...submitted, expectedRevision: revision, reason: newerReason }),
    });
    return { status: update.status, result: await update.json() };
  }, { submitted, revision: saved.revision, newerReason });
  expect(newerSave).toMatchObject({
    status: 200, result: { ok: true, data: { revision: saved.revision + 1, review: { reason: newerReason } } },
  });

  const reason = page.getByLabel("Session review reason");
  const staleReason = "Unsaved local edit from the older revision";
  await reason.fill(staleReason);
  await save.click();
  const error = page.getByRole("alert");
  await expect(error).toContainText("The review has changed.");
  await expect(error).toBeFocused();
  await expect(reason).toHaveValue(staleReason);
  await error.getByRole("button", { name: "Open current review" }).click();
  await expect(reason).toHaveValue(newerReason);
  await save.click();
  await expect(page.getByRole("heading", { name: "Attendance finalization" })).toBeFocused();
});

test("recovers from failed and incomplete recognition and offers manual review at phone width", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await openRoster(page);
  await page.getByRole("button", { name: "Continue to sample" }).click();

  await runSample(page, "failed");
  await expect(page.getByRole("alert")).toContainText("Recognition failed.");
  await expect(page.getByRole("button", { name: "Open human review" })).toHaveCount(0);
  await page.getByRole("button", { name: "Return to sample selection" }).click();
  await expect(page.getByLabel("Synthetic sample", { exact: true })).toHaveValue("failed");

  await runSample(page, "incomplete");
  await expect(page.getByRole("alert")).toContainText("Recognition is incomplete.");
  await page.getByRole("button", { name: "Return to sample selection" }).click();
  await runSample(page, "no-faces");
  await page.getByRole("button", { name: "Open human review" }).click();
  await expect(page.getByLabel("Manual verification reason")).toBeVisible();
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await page.getByRole("button", { name: "Review final decisions" }).click();
  await expect(page.getByRole("alert", { name: "Complete the review" }))
    .toContainText("Enter the session’s manual verification reason.");
  expect(await page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
    .toBe(true);
});

test("a successful retry after failed recognition opens, saves, and finalizes the retried result", async ({ page }) => {
  await page.goto("/");
  await openRoster(page);
  const continueToSample = page.getByRole("button", { name: "Continue to sample" });
  const openReview = page.getByRole("button", { name: "Open human review" });
  const saveReview = page.getByRole("button", { name: "Review final decisions" });
  const resultLabel = page.getByText(/^Result \S+$/);

  await continueToSample.click();
  await runSample(page, "reviewed-example");
  const firstLabel = await resultLabel.innerText();
  await openReview.click();
  await fillScriptedReview(page);
  await saveReview.click();
  await expect(page.getByRole("heading", { name: "Attendance finalization" })).toBeFocused();

  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await openRoster(page);
  await continueToSample.click();
  await runSample(page, "failed");
  await expect(page.getByRole("alert")).toContainText("Recognition failed.");
  const failedLabel = await resultLabel.innerText();
  await page.getByRole("button", { name: "Return to sample selection" }).click();
  await runSample(page, "reviewed-example");
  const retryLabel = await resultLabel.innerText();

  await openReview.click();
  await expect(page.getByText(`${retryLabel} · Snapshot synthetic-roster v1`, { exact: true })).toBeVisible();
  expect(new Set([firstLabel, failedLabel, retryLabel]).size).toBe(3);
  await expect(page.getByLabel("Session review reason")).toHaveValue("");
  await fillScriptedReview(page);
  await saveReview.click();
  const retryId = retryLabel.slice("Result ".length);
  await expect(page.getByText(
    `synthetic-session · synthetic-roster v1 · ${retryId}`, { exact: true },
  )).toBeVisible();

  await page.getByRole("button", { name: "Finalize attendance", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm attendance finalization" });
  await dialog.getByLabel("Finalization reason").fill("Synthetic teacher approves the successful retry");
  await dialog.getByRole("button", { name: "Confirm finalization" }).click();
  await expect(page.getByRole("heading", { name: "Authorized CSV export" })).toBeFocused();
  await expect(page.getByRole("table", { name: "Finalized attendance in official roster order" })
    .getByRole("row")).toHaveCount(7);
});

test("an unassigned teacher can recover by signing out and selecting a permitted identity", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Teacher identity").selectOption("synthetic-unassigned");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByText("No modules are assigned to this synthetic identity.")).toBeVisible();
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await openRoster(page);
});
