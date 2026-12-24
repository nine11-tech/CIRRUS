import { useEffect, useRef, useState } from "react";
import type { FlagReason, ReviewSubmission, ReviewView } from "../../api/demo-contract.js";
import {
  assignment, decisionField, resolutionField, reviewSubmission,
} from "./replay-state.js";
import type { DecisionDraft, DetectionDraft, ReviewDraft, ReviewIssue } from "./replay-state.js";

const flagLabels: Record<FlagReason, string> = {
  uncertain_identity: "Uncertain identity",
  duplicate_identity: "Duplicate identity",
  outside_roster: "Candidate outside the official roster",
};

export function ReviewStep({ view, draft, busy, onDraft, onSave, onSaveDraft }: {
  view: ReviewView;
  draft: ReviewDraft;
  busy: boolean;
  onDraft: (draft: ReviewDraft) => void;
  onSaveDraft?: (input: ReviewSubmission) => void;
  onSave: (input: ReviewSubmission) => void;
}) {
  const [issues, setIssues] = useState<readonly ReviewIssue[]>([]);
  const summary = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (issues.length > 0) summary.current?.focus();
  }, [issues]);

  const invalid = (id: string) => issues.some(({ field }) => field === id) || undefined;
  const updateDecision = (id: string, patch: Partial<DecisionDraft>) => {
    onDraft({ ...draft, decisions: {
      ...draft.decisions, [id]: { ...draft.decisions[id], ...patch },
    } });
  };
  const updateResolution = (id: string, patch: Partial<DetectionDraft>) => {
    onDraft({ ...draft, resolutions: {
      ...draft.resolutions, [id]: { ...draft.resolutions[id], ...patch },
    } });
  };

  return (
    <form className="demo-form demo-review" noValidate onSubmit={(event) => {
      event.preventDefault();
      if (busy) return;
      const partial = (event.nativeEvent as SubmitEvent).submitter?.id === "save-draft";
      const prepared = reviewSubmission(view, draft, partial);
      if (!prepared.ok) {
        setIssues(prepared.issues);
        return;
      }
      setIssues([]);
      if (partial && onSaveDraft) onSaveDraft(prepared.input);
      else onSave(prepared.input);
    }}>
      <p>Result {view.result.id} · Snapshot {view.result.snapshotId} v{view.result.rosterVersion}</p>
      {issues.length > 0 && (
        <div className="demo-error" role="alert" tabIndex={-1} ref={summary} aria-labelledby="review-errors">
          <h3 id="review-errors">Complete the review</h3>
          <ul>
            {issues.map(({ field, message }) => (
              <li key={field}><a href={`#${field}`} onClick={(event) => {
                event.preventDefault();
                document.getElementById(field)?.focus();
              }}>{message}</a></li>
            ))}
          </ul>
        </div>
      )}
      <fieldset className="demo-review-section" disabled={busy}>
        <legend>Detection flags</legend>
        {view.result.detections.length === 0 && (
          <>
            <p>No faces were detected. Verify this session manually and record a decision for every student.</p>
            <label htmlFor="zero-faces-reason">Manual verification reason</label>
            <textarea id="zero-faces-reason" rows={2} required aria-invalid={invalid("zero-faces-reason")}
              value={draft.zeroFacesReason}
              onChange={(event) => onDraft({ ...draft, zeroFacesReason: event.target.value })} />
          </>
        )}
        {view.result.detections.length > 0 && view.flags.length === 0 && <p>No detections are flagged.</p>}
        <div className="demo-review-grid">
          {view.flags.map(({ detectionId, reasons }) => {
            const detection = view.result.detections.find(({ id }) => id === detectionId);
            const entry = draft.resolutions[detectionId];
            const selectionId = resolutionField(detectionId, "selection");
            const reasonId = resolutionField(detectionId, "reason");
            return (
              <fieldset key={detectionId} className="demo-review-card">
                <legend>{detectionId}</legend>
                <p>{reasons.map((reason) => flagLabels[reason]).join(" · ")}</p>
                <p>Candidates: {detection?.candidateStudentIds.join(", ") || "None"}</p>
                <label htmlFor={selectionId}>Resolution for {detectionId}</label>
                <select id={selectionId} required aria-invalid={invalid(selectionId)} value={entry.selection}
                  onChange={(event) => updateResolution(detectionId, { selection: event.target.value })}>
                  <option value="">Choose a resolution</option>
                  <option value="excluded">Exclude detection</option>
                  {view.rows.map(({ student }) => (
                    <option key={student.id} value={assignment(student.id)}>
                      Assign {student.name} ({student.id})
                    </option>
                  ))}
                </select>
                <label htmlFor={reasonId}>Reason for {detectionId}</label>
                <input id={reasonId} required aria-invalid={invalid(reasonId)} value={entry.reason}
                  onChange={(event) => updateResolution(detectionId, { reason: event.target.value })} />
              </fieldset>
            );
          })}
        </div>
      </fieldset>
      <fieldset className="demo-review-section" disabled={busy}>
        <legend>Individual attendance decisions</legend>
        <p>Choose Present or Absent for every student. Confirm each absence separately.</p>
        <div className="demo-review-grid">
          {view.rows.map(({ student, attendance }) => {
            const { id, name } = student;
            const entry = draft.decisions[id];
            const statusId = decisionField(id, "status");
            const reasonId = decisionField(id, "reason");
            const confirmId = decisionField(id, "confirm");
            return (
              <fieldset key={id} className="demo-review-card">
                <legend>{name}</legend>
                <p>{id} · {attendance.kind === "proposed_presence" ? "Proposed P, awaiting human decision"
                  : attendance.kind === "human_decision" ? "Saved human decision" : "Undecided"}</p>
                <label htmlFor={statusId}>Decision for {name}</label>
                <select id={statusId} required aria-invalid={invalid(statusId)} value={entry.status}
                  onChange={(event) => {
                    const status = event.target.value;
                    updateDecision(id, { status: status === "P" || status === "A" ? status : "", confirmed: false });
                  }}>
                  <option value="">Choose a decision</option>
                  <option value="P">Present (P)</option>
                  <option value="A">Absent (A)</option>
                </select>
                <label htmlFor={reasonId}>Attendance reason for {name}</label>
                <input id={reasonId} required aria-invalid={invalid(reasonId)} value={entry.reason}
                  onChange={(event) => updateDecision(id, { reason: event.target.value, confirmed: false })} />
                {entry.status === "A" && (
                  <label className="demo-check" htmlFor={confirmId}>
                    <input id={confirmId} type="checkbox" required checked={entry.confirmed}
                      aria-invalid={invalid(confirmId)}
                      onChange={(event) => updateDecision(id, { confirmed: event.target.checked })} />
                    Confirm absence for {name}
                  </label>
                )}
              </fieldset>
            );
          })}
        </div>
      </fieldset>
      <label htmlFor="review-reason">Session review reason</label>
      <textarea id="review-reason" rows={2} required disabled={busy} aria-invalid={invalid("review-reason")}
        value={draft.reason} onChange={(event) => onDraft({ ...draft, reason: event.target.value })} />
      {onSaveDraft && <p>To save a draft, give a session reason and finish each entry you started.
        You can leave other entries blank.</p>}
      <div className="demo-actions">
        <button disabled={busy}>Review final decisions</button>
        {onSaveDraft && <button id="save-draft" disabled={busy}>Save draft</button>}
      </div>
    </form>
  );
}
