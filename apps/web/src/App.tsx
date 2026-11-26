import { AppShell } from "./components/AppShell";
import { TeacherReplay } from "./features/attendance/TeacherReplay.js";

export function App({ workerUnavailable }: { workerUnavailable: boolean }) {
  return (
    <AppShell>
      <section className="demo-notice" aria-labelledby="demo-title">
        <h2 id="demo-title">Synthetic attendance demo</h2>
        <p>Replay teacher attendance using the approved synthetic roster and recognition scenarios.</p>
        {workerUnavailable && (
          <p role="alert">The synthetic demo API could not start.</p>
        )}
      </section>
      {!workerUnavailable && <TeacherReplay />}
    </AppShell>
  );
}
