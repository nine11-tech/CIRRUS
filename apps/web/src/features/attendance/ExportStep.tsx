import type { FinalizedAttendance } from "../../api/types.js";

export function ExportStep({ attendance, busy, downloadStarted, onDownload, onModules }: {
  attendance: FinalizedAttendance;
  busy: boolean;
  downloadStarted: boolean;
  onDownload: () => void;
  onModules: () => void;
}) {
  return (
    <>
      <p>Finalized attendance is read-only. {attendance.sessionId} · Snapshot {attendance.snapshotId} v{attendance.rosterVersion}</p>
      <table className="demo-table">
        <caption>Finalized attendance in official roster order</caption>
        <thead>
          <tr><th scope="col">Student ID</th><th scope="col">Official name</th><th scope="col">Final status</th></tr>
        </thead>
        <tbody>
          {attendance.rows.map(({ student, status }) => (
            <tr key={student.id}>
              <th scope="row">{student.id}</th><td>{student.name}</td>
              <td>{status === "P" ? "Present (P)" : "Absent (A)"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {downloadStarted && <p role="status">CSV download started.</p>}
      <div className="demo-actions">
        <button type="button" disabled={busy} onClick={onDownload}>Download finalized attendance CSV</button>
        <button type="button" className="demo-secondary" disabled={busy} onClick={onModules}>Return to modules</button>
      </div>
    </>
  );
}
