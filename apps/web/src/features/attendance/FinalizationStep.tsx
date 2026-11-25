import { useRef } from "react";
import type { SavedReview } from "../../api/demo-contract.js";

export function FinalizationStep({ saved, busy, onBack, onConfirm }: {
  saved: SavedReview;
  busy: boolean;
  onBack: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const { review } = saved;
  const present = review.decisions.filter(({ status }) => status === "P").length;
  const absent = review.decisions.length - present;

  return (
    <>
      <p>{review.sessionId} · {review.snapshotId} v{review.rosterVersion} · {review.recognitionResultId}</p>
      <p><strong>{present} Present (P) · {absent} Absent (A)</strong></p>
      <div className="demo-actions">
        <button type="button" ref={opener} disabled={busy} onClick={() => {
          dialog.current?.showModal();
          cancel.current?.focus();
        }}>Finalize attendance</button>
        <button type="button" className="demo-secondary" disabled={busy} onClick={onBack}>Back to review</button>
      </div>
      <dialog ref={dialog} aria-labelledby="finalization-dialog-title"
        aria-describedby="finalization-dialog-description" onClose={() => opener.current?.focus()}>
        <h3 id="finalization-dialog-title">Confirm attendance finalization</h3>
        <p id="finalization-dialog-description">Finalization makes the reviewed attendance read-only.</p>
        <div className="demo-actions">
          <button ref={cancel} type="button" className="demo-secondary" onClick={() => dialog.current?.close()}>Cancel</button>
          <button type="button" disabled={busy} onClick={() => {
            dialog.current?.close();
            onConfirm();
          }}>Confirm finalization</button>
        </div>
      </dialog>
    </>
  );
}
