/// <reference lib="dom" />

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import type { SessionRoster } from "../src/api/demo-contract.js";
import type { AttendanceSession, DemoApiResponse } from "../src/api/types.js";

const signInHeading = "Teacher sign-in";
const modulesHeading = "Authorized module selection";
const rosterHeading = "Current official roster";
const rosterButton = "View current official roster";
const rosterCaption = "Official roster in snapshot order";
const modulePath = "/api/v1/students/modules";
const rosterPath = modulePath + "/synthetic-module/rosters/current";
const identityPath = "/demo-api/identities";
const sessionsPath = "/demo-api/modules/synthetic-module/sessions";
const sessionRosterPath = "/demo-api/sessions/synthetic-session/roster";
const moduleLabel = "Module";
const sessionLabel = "Attendance session";

type Fault = "pass" | "empty" | "hold" | "hold-503" | "network" | "out-of-scope" | "updated-sessions"
  | "wrong-session-module" | "wrong-session-roster-module" | 401 | 403 | 404 | 503;

declare global {
  interface Window {
    setupRequests: string[];
    releaseSetupRead?: () => void;
    heldSetupReadDelivered?: boolean;
  }
}

// Inject only the selected failures. Other requests run through the actual MSW worker.
async function inject(page: Page, plan: Record<string, readonly Fault[]>) {
  await page.addInitScript((responses) => {
    const original = window.fetch.bind(window);
    const faults = new Map(Object.entries(responses).map(([path, choices]) => [path, [...choices]]));
    window.setupRequests = [];
    window.fetch = async (input, init) => {
      const path = typeof input === "string" ? new URL(input, window.location.href).pathname : "";
      if (path) window.setupRequests.push(path);
      const fault = faults.get(path)?.shift();
      if (fault === undefined || fault === "pass") return original(input, init);
      if (fault === "network") throw new TypeError("synthetic network failure");

      const correlation = new Headers(init?.headers).get("X-Correlation-ID") ?? "";
      const headers = { "X-Correlation-ID": correlation };
      function failure(status: 401 | 403 | 404 | 503) {
        const codes = { 401: "unauthenticated", 403: "forbidden", 404: "not_found", 503: "dependency_unavailable" };
        if (path.startsWith("/demo-api/")) {
          const code = status === 503 ? "unavailable" : status === 404 ? "invalid_input" : codes[status];
          return Response.json({ ok: false, error: { code, message: "Synthetic test failure." } }, { status });
        }
        return Response.json({ code: codes[status], correlation_id: correlation }, { status, headers });
      }
      if (fault === "hold" || fault === "hold-503") {
        const response = fault === "hold" ? await original(input, init) : failure(503);
        window.heldSetupReadDelivered = false;
        await new Promise<void>((resolve) => { window.releaseSetupRead = resolve; });
        // Intentionally deliver a response even if its AbortSignal has been cancelled.
        window.heldSetupReadDelivered = true;
        return response;
      }
      if (fault === "empty") {
        return path === "/demo-api/identities"
          ? Response.json({ ok: true, data: [] })
          : Response.json({ items: [] }, { headers });
      }
      if (fault === "out-of-scope") {
        return Response.json({ items: [
          { module_id: "synthetic-module", module_name: "Synthetic module" },
          { module_id: "synthetic-cross-project-module", module_name: "Synthetic cross-project module" },
        ] }, { headers });
      }
      if (fault === "updated-sessions") {
        return Response.json({ ok: true, data: [{
          sessionId: "synthetic-reloaded-session", moduleId: "synthetic-module",
          snapshotId: "synthetic-roster", rosterVersion: 1, state: "draft",
        }] });
      }
      if (fault === "wrong-session-module") {
        const response = await original(input, init);
        const reply: DemoApiResponse<AttendanceSession[]> = await response.json();
        if (!reply.ok) return Response.json(reply, { status: response.status });
        return Response.json({ ...reply, data: reply.data.map((session) => ({
          ...session, moduleId: "synthetic-cross-project-module",
        })) });
      }
      if (fault === "wrong-session-roster-module") {
        const response = await original(input, init);
        const reply: DemoApiResponse<SessionRoster> = await response.json();
        if (!reply.ok) return Response.json(reply, { status: response.status });
        // Preserve the session ID and the session-to-roster binding to isolate the selected-module check.
        const moduleId = "synthetic-cross-project-module";
        return Response.json({ ...reply, data: {
          session: { ...reply.data.session, moduleId },
          roster: { ...reply.data.roster, moduleId },
        } });
      }
      return failure(fault);
    };
  }, plan);
}

async function signIn(page: Page) {
  await page.getByLabel("Teacher identity").selectOption("synthetic-reviewer");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: modulesHeading })).toBeFocused();
}

async function openRoster(page: Page) {
  await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
  await page.getByRole("button", { name: rosterButton, exact: true }).click();
}

async function loadSessions(page: Page) {
  await page.getByLabel(moduleLabel, { exact: true }).selectOption("synthetic-module");
  await page.getByRole("button", { name: "Load sessions", exact: true }).click();
  await page.getByLabel(sessionLabel, { exact: true }).selectOption("synthetic-session");
}

test("keyboard setup shows verified identity and ordered roster provenance at phone width", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 750 });
  await page.goto("/");
  const teacher = page.getByLabel("Teacher identity");
  await teacher.focus();
  await page.keyboard.press("ArrowDown");
  await expect(teacher).toHaveValue("synthetic-reviewer");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: modulesHeading })).toBeFocused();
  await expect(page.getByText("Teacher synthetic-reviewer · Project synthetic-project")).toBeVisible();
  const module = page.getByLabel("Module", { exact: true });
  await module.focus();
  await page.keyboard.press("ArrowDown");
  await expect(module).toHaveValue("synthetic-module");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: rosterButton })).toBeFocused();
  await page.keyboard.press("Enter");

  await expect(page.getByRole("heading", { name: rosterHeading })).toBeFocused();
  await expect(page.getByText(/Snapshot synthetic-roster v1 · 6 students/)).toBeVisible();
  await expect(page.getByText(/Source synthetic-administration/)).toBeVisible();
  await expect(page.locator("time")).toHaveAttribute("datetime", "2026-01-01T09:00:00Z");
  const table = page.getByRole("table", { name: rosterCaption });
  await expect(table.getByRole("columnheader")).toHaveText(["Student ID", "Official name"]);
  await expect(table.getByRole("rowheader")).toHaveText([
    "SYN-003", "SYN-001", "SYN-006", "SYN-002", "SYN-005", "SYN-004",
  ]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await page.getByRole("button", { name: "Back to modules" }).click();
  await expect(page.getByRole("heading", { name: modulesHeading })).toBeFocused();
  await expect(module).toHaveValue("synthetic-module");
  await expect(page.getByRole("button", { name: "Load sessions" })).toBeEnabled();
});

test("reports an empty teacher list", async ({ page }) => {
  // StrictMode may run the identity-list effect twice.
  await inject(page, { [identityPath]: ["empty", "empty"] });
  await page.goto("/");
  await expect(page.getByRole("status")).toHaveText("No synthetic teacher identities are available.");
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toHaveCount(0);
});

test("reports an empty Students module list", async ({ page }) => {
  await inject(page, { [modulePath]: ["empty"] });
  await page.goto("/");
  await signIn(page);
  await expect(page.getByRole("status")).toHaveText("No modules are assigned to this synthetic identity.");
  await expect(page.getByLabel("Module", { exact: true })).toHaveCount(0);
});

for (const status of [401, 403, 404] as const) {
  test("recovers from roster HTTP " + status + " without showing prior student rows", async ({ page }) => {
    await inject(page, { [rosterPath]: ["hold", status] });
    await page.goto("/");
    await signIn(page);
    await openRoster(page);
    await page.waitForFunction(() => Boolean(window.releaseSetupRead));
    await page.evaluate(() => window.releaseSetupRead?.());
    await expect(page.getByRole("table", { name: rosterCaption })).toBeVisible();
    await page.getByRole("button", { name: "Back to modules" }).click();
    await openRoster(page);

    const alert = page.getByRole("alert");
    await expect(alert).toBeFocused();
    await expect(page.getByRole("table", { name: rosterCaption })).toHaveCount(0);
    if (status === 401) {
      await expect(alert).toContainText("Sign in again");
      await expect(page.getByRole("heading", { name: signInHeading })).toBeVisible();
      await expect(page.getByText("Teacher synthetic-reviewer · Project synthetic-project")).toHaveCount(0);
      await signIn(page);
    } else if (status === 403) {
      await expect(alert).toContainText("does not have access");
      await expect(page.getByRole("heading", { name: modulesHeading })).toBeVisible();
      await expect(page.getByLabel(moduleLabel, { exact: true })).toHaveValue("");
    } else {
      await expect(alert).toContainText("No current official roster");
      await page.getByRole("button", { name: "Back to modules" }).click();
      await expect(page.getByRole("heading", { name: modulesHeading })).toBeFocused();
    }
  });
}

test("rejects a Students listing containing a module outside the verified identity scope", async ({ page }) => {
  await inject(page, { [modulePath]: ["out-of-scope"] });
  await page.goto("/");
  await page.getByLabel("Teacher identity").selectOption("synthetic-reviewer");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();

  const alert = page.getByRole("alert");
  await expect(alert).toHaveText("The synthetic API returned an invalid response.");
  await expect(alert).toBeFocused();
  await expect(page.getByText("Teacher synthetic-reviewer · Project synthetic-project")).toBeVisible();
  await expect(page.getByLabel(moduleLabel, { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: rosterButton })).toHaveCount(0);
});

test("a 403 on reloading sessions clears the previous module and session selections", async ({ page }) => {
  await inject(page, { [sessionsPath]: ["pass", 403] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  const reload = page.getByRole("button", { name: "Load sessions", exact: true });
  await reload.click();

  const alert = page.getByRole("alert");
  await expect(alert).toContainText("does not have access");
  await expect(alert).toBeFocused();
  await expect(alert.getByRole("button", { name: "Retry" })).toHaveCount(0);
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
  const module = page.getByLabel(moduleLabel, { exact: true });
  await expect(module).toHaveValue("");
  await expect(reload).toBeDisabled();
  await module.selectOption("synthetic-module");
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
});

test("a session reload clears its old selection while pending and retries a 503 with fresh results", async ({ page }) => {
  await inject(page, { [sessionsPath]: ["pass", "hold-503", "updated-sessions"] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: "Load sessions", exact: true }).click();

  const session = page.getByLabel(sessionLabel, { exact: true });
  await expect(page.getByRole("status")).toHaveText("Loading attendance sessions…");
  await expect(session).toHaveCount(0);
  await page.waitForFunction(() => Boolean(window.releaseSetupRead));
  await page.evaluate(() => window.releaseSetupRead?.());

  const alert = page.getByRole("alert");
  await expect(alert).toContainText("unavailable");
  await expect(session).toHaveCount(0);
  await alert.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(session.getByRole("option")).toHaveText(["Choose an attendance session", "synthetic-reloaded-session"]);
  await expect(session).toHaveValue("");
  await expect(page.getByRole("button", { name: "Open official roster", exact: true })).toBeDisabled();
});

test("a denied current roster returns to permitted modules without restoring loaded sessions", async ({ page }) => {
  await inject(page, { [rosterPath]: [403] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: rosterButton, exact: true }).click();

  await expect(page.getByRole("heading", { name: modulesHeading })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("does not have access");
  await expect(page.getByRole("table", { name: rosterCaption })).toHaveCount(0);
  const module = page.getByLabel(moduleLabel, { exact: true });
  await expect(module).toHaveValue("");
  await module.selectOption("synthetic-module");
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);

  // Rediscovery after reselecting the module can succeed without restoring the old sessions.
  await page.getByRole("button", { name: rosterButton, exact: true }).click();
  await expect(page.getByRole("table", { name: rosterCaption })).toBeVisible();
  await page.getByRole("button", { name: "Back to modules", exact: true }).click();
  await expect(module).toHaveValue("synthetic-module");
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
});

test("a denied session roster clears its session metadata and offers no retry for the denial", async ({ page }) => {
  await inject(page, { [sessionRosterPath]: [403] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: "Open official roster", exact: true }).click();

  const alert = page.getByRole("alert");
  await expect(alert).toContainText("does not have access");
  await expect(alert.getByRole("button", { name: "Retry" })).toHaveCount(0);
  await expect(page.getByRole("table", { name: rosterCaption })).toHaveCount(0);
  await expect(page.getByLabel(moduleLabel, { exact: true })).toHaveValue("");
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
});

test("rejects a session from another module and prevents selection", async ({ page }) => {
  await inject(page, { [sessionsPath]: ["pass", "wrong-session-module"] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: "Load sessions", exact: true }).click();

  await expect(page.getByRole("alert")).toHaveText("The synthetic API returned an invalid response.");
  await expect(page.getByLabel(moduleLabel, { exact: true })).toHaveValue("synthetic-module");
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open official roster", exact: true })).toHaveCount(0);
});

test("rejects a session roster from another module and prevents progression to recognition", async ({ page }) => {
  await inject(page, { [sessionRosterPath]: ["wrong-session-roster-module"] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: "Open official roster", exact: true }).click();

  await expect(page.getByRole("alert")).toHaveText("The synthetic API returned an invalid response.");
  await expect(page.getByRole("heading", { name: modulesHeading })).toBeVisible();
  await expect(page.getByRole("table", { name: rosterCaption })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Continue to sample", exact: true })).toHaveCount(0);
});

test("changing the module selection discards a failed session roster retry", async ({ page }) => {
  await inject(page, { [sessionRosterPath]: [503] });
  await page.goto("/");
  await signIn(page);
  await loadSessions(page);
  await page.getByRole("button", { name: "Open official roster", exact: true }).click();

  const retry = page.getByRole("button", { name: "Retry", exact: true });
  await expect(retry).toBeVisible();
  await expect(page.getByLabel(sessionLabel, { exact: true })).toHaveCount(0);
  await page.getByLabel(moduleLabel, { exact: true }).selectOption("");
  await expect(retry).toHaveCount(0);
  await loadSessions(page);
  await page.getByRole("button", { name: "Open official roster", exact: true }).click();
  await expect(page.getByRole("table", { name: rosterCaption })).toBeVisible();
});

test("retries network and server failures and keeps the selection", async ({ page }) => {
  await inject(page, { [rosterPath]: ["network", 503] });
  await page.goto("/");
  await signIn(page);
  await openRoster(page);
  const alert = page.getByRole("alert");
  for (const attempts of [1, 2]) {
    await expect(alert).toContainText("unavailable");
    await expect(alert).toBeFocused();
    expect(await page.evaluate((path) => window.setupRequests.filter((request) => request === path).length, rosterPath))
      .toBe(attempts);
    await alert.getByRole("button", { name: "Retry", exact: true }).click();
  }
  await expect(page.getByRole("table", { name: rosterCaption })).toBeVisible();
  await page.getByRole("button", { name: "Back to modules" }).click();
  await expect(page.getByLabel("Module", { exact: true })).toHaveValue("synthetic-module");
});

for (const action of ["Back to modules", "Sign out", "session expiry"]) {
  test("ignores an in-flight roster response after " + action, async ({ page }) => {
    await inject(page, { [rosterPath]: action === "session expiry" ? ["hold", 401] : ["hold"] });
    await page.goto("/");
    await signIn(page);
    await page.getByLabel("Module", { exact: true }).selectOption("synthetic-module");
    const button = page.getByRole("button", { name: rosterButton, exact: true });
    await button.evaluate((control: HTMLButtonElement) => {
      control.click();
      control.click();
    });
    await expect(page.getByRole("status")).toHaveText("Loading the current official roster…");
    await page.waitForFunction(() => Boolean(window.releaseSetupRead));
    expect(await page.evaluate((path) => window.setupRequests.filter((request) => request === path).length, rosterPath))
      .toBe(1);
    const back = action === "session expiry" ? "Back to modules" : action;
    await page.getByRole("button", { name: back, exact: true }).click();
    if (action === "session expiry") {
      await openRoster(page);
      await expect(page.getByRole("alert")).toContainText("Sign in again");
    }
    await page.evaluate(() => window.releaseSetupRead?.());
    await page.waitForFunction(() => window.heldSetupReadDelivered);
    if (action === "session expiry") {
      await expect(page.getByRole("heading", { name: signInHeading })).toBeVisible();
      await expect(page.getByRole("alert")).toBeFocused();
    } else {
      await expect(page.getByRole("heading", {
        name: action === "Sign out" ? signInHeading : modulesHeading,
      })).toBeFocused();
    }
    await expect(page.getByRole("table", { name: rosterCaption })).toHaveCount(0);
  });
}

test("offers recovery if the mock API cannot start", async ({ page }) => {
  await page.addInitScript(() => {
    const secure = window.isSecureContext;
    let firstRead = true;
    Object.defineProperty(window, "isSecureContext", {
      get() {
        if (!firstRead) return secure;
        firstRead = false;
        return false;
      },
    });
  });
  await page.goto("/");
  await expect(page.getByRole("alert")).toHaveText("The synthetic demo API could not start.");
  await page.getByRole("button", { name: "Retry starting the demo" }).click();
  await expect(page.getByLabel("Teacher identity")).toBeVisible();
});
