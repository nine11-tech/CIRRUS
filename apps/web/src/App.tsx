import { AppShell } from "./components/AppShell";
import { TeacherReplay } from "./features/attendance/TeacherReplay.js";

export function App({ startup, onRetry }: {
  startup: "loading" | "ready" | "failed";
  onRetry: () => void;
}) {
  return (
    <AppShell>
      <section className="demo-notice" aria-labelledby="demo-title">
        <h2 id="demo-title">Synthetic attendance demo</h2>
        <p>Replay teacher attendance using the approved synthetic roster and recognition scenarios.</p>
      </section>
      {startup === "loading" && <p role="status">Starting the synthetic demo API…</p>}
      {startup === "failed" && (
        <div className="demo-panel">
          <p role="alert">The synthetic demo API could not start.</p>
          <button type="button" onClick={onRetry}>Retry starting the demo</button>
        </div>
      )}
      {startup === "ready" && <TeacherReplay />}
    </AppShell>
  );
}
