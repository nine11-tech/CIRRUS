import { Icon } from "../../components/Icon.js";
import { useRef, useState } from "react";
import type { SavedReview } from "../../api/demo-contract.js";

export function FinalizationStep({ saved, busy, onBack, onConfirm }: {
  saved: SavedReview;
  busy: boolean;
  onBack: () => void;
  onConfirm: (reason: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const reasonField = useRef<HTMLTextAreaElement>(null);
  const [reason, setReason] = useState("");
  const [missingReason, setMissingReason] = useState(false);
  const { review } = saved;
  const present = review.decisions.filter(({ status }) => status === "P").length;
  const absent = review.decisions.length - present;

  return (
    <>
      <p className="metadata">{review.sessionId} · {review.snapshotId} v{review.rosterVersion} · {review.recognitionResultId}</p>
      <p className="decision-totals"><Icon name="review" /><strong>{present} Present (P) · {absent} Absent (A)</strong></p>
      <div className="demo-actions">
        <button type="button" ref={opener} disabled={busy} onClick={() => {
          setMissingReason(false);
          dialog.current?.showModal();
          cancel.current?.focus();
        }}><Icon name="lock" />Finalize attendance</button>
        <button type="button" className="demo-secondary" disabled={busy} onClick={onBack}>Back to review</button>
      </div>
      <dialog ref={dialog} aria-labelledby="finalization-dialog-title"
        aria-describedby="finalization-dialog-description" onClose={() => opener.current?.focus()}>
        <h3 id="finalization-dialog-title">Confirm attendance finalization</h3>
        <p id="finalization-dialog-description">Finalization makes the reviewed attendance read-only.</p>
        <form className="demo-form" noValidate onSubmit={(event) => {
          event.preventDefault();
          if (busy) return;
          if (!reason.trim()) {
            setMissingReason(true);
            reasonField.current?.focus();
            return;
          }
          dialog.current?.close();
          onConfirm(reason);
        }}>
          <label htmlFor="finalization-reason">Finalization reason</label>
          <textarea id="finalization-reason" ref={reasonField} rows={2} required value={reason}
            aria-invalid={missingReason} aria-describedby={missingReason ? "finalization-reason-error" : undefined}
            onChange={(event) => {
              setReason(event.target.value);
              setMissingReason(false);
            }} />
          {missingReason && <p id="finalization-reason-error" className="demo-error" role="alert">
            Enter a finalization reason.
          </p>}
          <div className="demo-actions">
            <button ref={cancel} type="button" className="demo-secondary" onClick={() => dialog.current?.close()}>Cancel</button>
            <button type="submit" disabled={busy}>Confirm finalization</button>
          </div>
        </form>
      </dialog>
    </>
  );
}
