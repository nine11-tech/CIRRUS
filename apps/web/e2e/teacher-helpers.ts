import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { array, choice, object, text } from "../src/api/demo-contract.js";

const fixtures = new URL("../../../tests/fixtures/attendance/", import.meta.url);

export async function openRoster(page: Page) {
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

export async function fillScriptedReview(page: Page) {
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

export async function expectGoldenDownload(page: Page) {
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
  const actual = await readFile(downloadPath);
  const expected = await readFile(new URL("expected-reviewed.csv", fixtures));
  test.info().annotations.push({
    type: "downloaded-csv-sha256",
    description: createHash("sha256").update(actual).digest("hex"),
  });
  expect(actual.equals(expected), "Downloaded P/A CSV differs from the golden fixture").toBe(true);
}
