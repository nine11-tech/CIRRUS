import type { TeacherBackend } from "./api/teacher-api.js";
import { AppShell } from "./components/AppShell.js";
import { Feedback } from "./components/Feedback.js";
import { SignInLayout } from "./components/Workspace.js";
import { TeacherReplay } from "./features/attendance/TeacherReplay.js";

export function App({ startup, onRetry, mode = "demo", createBackend }: {
  startup: "loading" | "ready" | "failed";
  onRetry: () => void;
  mode?: TeacherBackend["mode"];
  createBackend: () => TeacherBackend;
}) {
  return (
    <AppShell mode={mode}>
      {startup === "ready" ? <TeacherReplay createBackend={createBackend} /> : (
        <SignInLayout mode={mode}>
          <section className="demo-panel signin-panel" aria-labelledby="startup-title">
            <h2 id="startup-title">Teacher sign-in</h2>
            {startup === "loading" ? <Feedback tone="loading">Starting the synthetic demo API…</Feedback> : (
              <>
                <Feedback tone="error">The synthetic demo API could not start.</Feedback>
                <button type="button" onClick={onRetry}>Retry starting the demo</button>
              </>
            )}
          </section>
        </SignInLayout>
      )}
    </AppShell>
  );
}
