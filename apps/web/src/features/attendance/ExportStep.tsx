import { Feedback } from "../../components/Feedback.js";
import { Icon } from "../../components/Icon.js";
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
      <div className="export-notice"><Icon name="lock" />Finalized attendance is read-only.</div>
      <p className="metadata">{attendance.sessionId} · Snapshot {attendance.snapshotId} v{attendance.rosterVersion}</p>
      <div className="table-frame">
        <table className="demo-table export-table">
          <caption>Finalized attendance in official roster order</caption>
          <thead>
            <tr><th scope="col">Student ID</th><th scope="col">Official name</th><th scope="col">Final status</th></tr>
          </thead>
          <tbody>
            {attendance.rows.map(({ student, status }) => (
              <tr key={student.id}>
                <th scope="row">{student.id}</th><td>{student.name}</td>
                <td><span className={`attendance-chip attendance-${status.toLowerCase()}`}>
                  {status === "P" ? "Present (P)" : "Absent (A)"}
                </span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {downloadStarted && <Feedback tone="success">CSV download started.</Feedback>}
      <div className="demo-actions">
        <button type="button" disabled={busy} onClick={onDownload}><Icon name="download" />Download finalized attendance CSV</button>
        <button type="button" className="demo-secondary" disabled={busy} onClick={onModules}>Return to modules</button>
      </div>
    </>
  );
}
