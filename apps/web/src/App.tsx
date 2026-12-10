import { AppShell } from "./components/AppShell.js";
import { Feedback } from "./components/Feedback.js";
import { SignInLayout } from "./components/Workspace.js";
import { TeacherReplay } from "./features/attendance/TeacherReplay.js";

export function App({ startup, onRetry }: {
  startup: "loading" | "ready" | "failed";
  onRetry: () => void;
}) {
  return (
    <AppShell>
      {startup === "ready" ? <TeacherReplay /> : (
        <SignInLayout>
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
