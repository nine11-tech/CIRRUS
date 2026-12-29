import type { TeacherBackend } from "./api/teacher-api.js";
import { AppShell } from "./components/AppShell";
import { TeacherReplay } from "./features/attendance/TeacherReplay.js";

export function App({ startup, onRetry, mode = "demo", createBackend }: {
  startup: "loading" | "ready" | "failed";
  onRetry: () => void;
  mode?: TeacherBackend["mode"];
  createBackend: () => TeacherBackend;
}) {
  return (
    <AppShell>
      {mode === "demo" ? (
        <section className="demo-notice" aria-labelledby="demo-title">
          <h2 id="demo-title">Synthetic attendance demo</h2>
          <p>Replay teacher attendance using the approved synthetic roster and recognition scenarios.</p>
        </section>
      ) : (
        <section className="demo-notice" aria-labelledby="demo-title">
          <h2 id="demo-title">Teacher attendance</h2>
          <p>Authorized use only. Recognition only proposes attendance; you review every student before finalizing.</p>
        </section>
      )}
      {startup === "loading" && <p role="status">Starting the synthetic demo API…</p>}
      {startup === "failed" && (
        <div className="demo-panel">
          <p role="alert">The synthetic demo API could not start.</p>
          <button type="button" onClick={onRetry}>Retry starting the demo</button>
        </div>
      )}
      {startup === "ready" && <TeacherReplay createBackend={createBackend} />}
    </AppShell>
  );
}
