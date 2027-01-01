import { useEffect, useRef, useState } from "react";
import type { FlagReason, ReviewSubmission, ReviewView } from "../../api/demo-contract.js";
import {
  assignment, decisionField, resolutionField, reviewSubmission,
} from "./replay-state.js";
import type { DecisionDraft, DetectionDraft, ReviewDraft } from "./replay-state.js";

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
  // The last invalid submission; its issues are rechecked as the teacher edits.
  const [failedSubmission, setFailedSubmission] = useState<{ partial: boolean } | null>(null);
  const summary = useRef<HTMLDivElement>(null);
  const validation = failedSubmission ? reviewSubmission(view, draft, failedSubmission.partial) : null;
  const issues = validation?.ok === false ? validation.issues : [];

  // Move focus on an invalid submission, and leave it on the edited field as errors clear.
  useEffect(() => {
    if (failedSubmission) summary.current?.focus();
  }, [failedSubmission]);

  function validationProps(id: string) {
    const invalid = issues.some(({ field }) => field === id);
    return invalid ? { "aria-invalid": true, "aria-describedby": `${id}-issue` } : {};
  }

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
        setFailedSubmission({ partial });
        return;
      }
      setFailedSubmission(null);
      if (partial && onSaveDraft) onSaveDraft(prepared.input);
      else onSave(prepared.input);
    }}>
      <div className="review-overview">
        <p className="metadata">Result {view.result.id} · Snapshot {view.result.snapshotId} v{view.result.rosterVersion}</p>
        <nav className="review-links" aria-label="Review sections">
          <a href="#review-decisions">Attendance decisions</a>
          <a href="#review-reason">Session reason</a>
        </nav>
      </div>
      {issues.length > 0 && (
        <div className="demo-error review-errors" role="alert" tabIndex={-1} ref={summary} aria-labelledby="review-errors">
          <div className="review-error-heading">
            <h3 id="review-errors">Complete the review</h3>
            <span>{issues.length} {issues.length === 1 ? "error" : "errors"} remaining</span>
          </div>
          <ul>
            {issues.map(({ field, message }) => (
              <li key={field} id={`${field}-issue`}><a href={`#${field}`} onClick={(event) => {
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
          <div className="review-manual">
            <p>No faces were detected. Verify this session manually and record a decision for every student.</p>
            <label htmlFor="zero-faces-reason">Manual verification reason</label>
            <textarea id="zero-faces-reason" rows={2} required {...validationProps("zero-faces-reason")}
              value={draft.zeroFacesReason}
              onChange={(event) => onDraft({ ...draft, zeroFacesReason: event.target.value })} />
          </div>
        )}
        {view.result.detections.length > 0 && view.flags.length === 0 && <p>No detections are flagged.</p>}
        <div className="review-entries">
          {view.flags.map(({ detectionId, reasons }) => {
            const detection = view.result.detections.find(({ id }) => id === detectionId);
            const entry = draft.resolutions[detectionId];
            const selectionId = resolutionField(detectionId, "selection");
            const reasonId = resolutionField(detectionId, "reason");
            return (
              <div role="group" aria-labelledby={`${selectionId}-title`} key={detectionId} className="review-entry">
                <div className="review-subject">
                  <h3 id={`${selectionId}-title`}>{detectionId}</h3>
                  <p>{reasons.map((reason) => flagLabels[reason]).join(" · ")}</p>
                  <p>Candidates: {detection?.candidateStudentIds.join(", ") || "None"}</p>
                </div>
                <div className="review-control">
                  <label htmlFor={selectionId}>Resolution<span className="visually-hidden"> for {detectionId}</span></label>
                  <select id={selectionId} required {...validationProps(selectionId)} value={entry.selection}
                    onChange={(event) => updateResolution(detectionId, { selection: event.target.value })}>
                    <option value="">Choose a resolution</option>
                    <option value="excluded">Exclude detection</option>
                    {view.rows.map(({ student }) => (
                      <option key={student.id} value={assignment(student.id)}>
                        Assign {student.name} ({student.id})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="review-control">
                  <label htmlFor={reasonId}>Reason<span className="visually-hidden"> for {detectionId}</span></label>
                  <input id={reasonId} required {...validationProps(reasonId)} value={entry.reason}
                    onChange={(event) => updateResolution(detectionId, { reason: event.target.value })} />
                </div>
              </div>
            );
          })}
        </div>
      </fieldset>
      <fieldset className="demo-review-section" id="review-decisions" tabIndex={-1} disabled={busy}>
        <legend>Individual attendance decisions</legend>
        <p>Choose Present or Absent for every student. Confirm each absence separately.</p>
        <div className="review-entries">
          {view.rows.map(({ student, attendance }) => {
            const { id, name } = student;
            const entry = draft.decisions[id];
            const statusId = decisionField(id, "status");
            const reasonId = decisionField(id, "reason");
            const confirmId = decisionField(id, "confirm");
            return (
              <div role="group" aria-labelledby={`${statusId}-title`} key={id} className="review-entry">
                <div className="review-subject">
                  <h3 id={`${statusId}-title`}>{name}</h3>
                  <p>{id} · {attendance.kind === "proposed_presence" ? "Proposed P, awaiting human decision"
                    : attendance.kind === "human_decision" ? "Saved human decision" : "Undecided"}</p>
                </div>
                <div className="review-control">
                  <label htmlFor={statusId}>Decision<span className="visually-hidden"> for {name}</span></label>
                  <select id={statusId} required {...validationProps(statusId)} value={entry.status}
                    onChange={(event) => {
                      const status = event.target.value;
                      updateDecision(id, { status: status === "P" || status === "A" ? status : "", confirmed: false });
                    }}>
                    <option value="">Choose a decision</option>
                    <option value="P">Present (P)</option>
                    <option value="A">Absent (A)</option>
                  </select>
                </div>
                <div className="review-control">
                  <label htmlFor={reasonId}>Attendance reason<span className="visually-hidden"> for {name}</span></label>
                  <input id={reasonId} required {...validationProps(reasonId)} value={entry.reason}
                    onChange={(event) => updateDecision(id, { reason: event.target.value, confirmed: false })} />
                  {entry.status === "A" && (
                    <label className="demo-check" htmlFor={confirmId}>
                      <input id={confirmId} type="checkbox" required checked={entry.confirmed}
                        {...validationProps(confirmId)}
                        onChange={(event) => updateDecision(id, { confirmed: event.target.checked })} />
                      <span>Confirm absence<span className="visually-hidden"> for {name}</span></span>
                    </label>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </fieldset>
      <div className="form-card demo-form review-submit">
        <label htmlFor="review-reason">Session review reason</label>
        <textarea id="review-reason" rows={2} required disabled={busy} {...validationProps("review-reason")}
          value={draft.reason} onChange={(event) => onDraft({ ...draft, reason: event.target.value })} />
        {onSaveDraft && <p>To save a draft, give a session reason and finish each entry you started.
          You can leave other entries blank.</p>}
        <div className="demo-actions">
          <button disabled={busy}>Review final decisions</button>
          {onSaveDraft && <button id="save-draft" className="demo-secondary" disabled={busy}>Save draft</button>}
        </div>
      </div>
    </form>
  );
}
