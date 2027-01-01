/// <reference lib="dom" />

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SignInLayout, Workspace } from "../src/components/Workspace.js";
import { ModuleStep } from "../src/features/attendance/TeacherSetup.js";

const notice = "Authorized use only. Recognition only proposes attendance; you review every student before finalizing.";
const modes = ["demo", "rest"] as const;

describe("authorized-use and human-review notice", () => {
  it.each(modes)("appears before and after sign-in only in REST mode (%s)", (mode) => {
    const signIn = renderToStaticMarkup(createElement(SignInLayout, { mode, children: null }));
    const workspace = renderToStaticMarkup(createElement(Workspace, { mode, stage: "modules", children: null }));
    expect(signIn.includes(notice)).toBe(mode === "rest");
    expect(workspace.includes(notice)).toBe(mode === "rest");
  });
});

describe("dashboard session count", () => {
  it.each(modes)("appears only in demo mode (%s)", (mode) => {
    const ignore = () => undefined;
    const html = renderToStaticMarkup(createElement(ModuleStep, {
      screen: {
        step: "modules",
        listing: [{ id: "synthetic-module", name: "Synthetic module" }],
        selectedModuleId: "synthetic-module",
        selection: {
          moduleId: "synthetic-module",
          sessions: [{
            sessionId: "synthetic-session", moduleId: "synthetic-module", state: "draft",
            snapshotId: "synthetic-roster", rosterVersion: 1,
          }],
        },
      },
      busy: false,
      onCurrentRoster: ignore,
      onSelectModule: ignore,
      onModule: ignore,
      onSession: ignore,
      ...(mode === "rest" ? { onCreateSession: ignore } : {}),
    }));
    expect(html.includes("<strong>1</strong><span>in selected module</span>")).toBe(mode === "demo");
    expect(html.includes("Start a session here, or open one by its ID.")).toBe(mode === "rest");
  });
});
