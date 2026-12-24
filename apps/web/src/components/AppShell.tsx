import type { ReactNode } from "react";
import type { TeacherBackend } from "../api/teacher-api.js";
import { Icon } from "./Icon.js";
import { ThemeSwitcher } from "./ThemeSwitcher.js";

export function AppShell({ mode, children }: { mode: TeacherBackend["mode"]; children: ReactNode }) {
  return (
    <>
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <header className="site-header">
        <div className="page-width topbar">
          <div className="brand">
            <span className="brand-mark"><Icon name="cloud" /></span>
            <h1>CIRRUS</h1>
          </div>
          <div className="topbar-tools">
            <span className="environment"><span aria-hidden="true" />
              {mode === "demo" ? "Synthetic demo" : "Attendance"}</span>
            <ThemeSwitcher />
          </div>
        </div>
      </header>
      <main className="page-width main-content" id="main-content" tabIndex={-1}>
        {children}
      </main>
    </>
  );
}
