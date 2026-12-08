import { useEffect, useRef } from "react";
import { maxPhotoBytes, photoMediaTypes } from "../../api/photo-contract.js";
import type { PhotoJob } from "../../api/photo-contract.js";
import type { PhotoScreen } from "./replay-state.js";

export function PhotoStep({ screen, busy, canReselect, onSelect, onUpload, onReview, onReselect, onBack }: {
  screen: PhotoScreen;
  busy: boolean;
  canReselect: boolean;
  onSelect: (file: File | null) => void;
  onUpload: (file: File) => void;
  onReview: (job: PhotoJob) => void;
  onReselect: () => void;
  onBack: () => void;
}) {
  const { file, attempt, photo, job } = screen;
  const picker = useRef<HTMLInputElement>(null);
  const restorePickerFocus = useRef(false);

  useEffect(() => {
    if (!attempt && restorePickerFocus.current) {
      restorePickerFocus.current = false;
      picker.current?.focus();
    }
  }, [attempt]);

  const validFile = file && file.size > 0 && file.size <= maxPhotoBytes && photoMediaTypes.includes(file.type);
  const resultId = job?.result_id;
  const terminal = resultId != null;

  return (
    <>
      {!attempt && (
        <form className="demo-form" onSubmit={(event) => {
          event.preventDefault();
          if (file && validFile) onUpload(file);
        }}>
          <p>Use a synthetic image for this mock workflow.</p>
          <label htmlFor="classroom-photo">Classroom photo</label>
          <input ref={picker} id="classroom-photo" type="file" accept={photoMediaTypes.join(",")}
            onChange={(event) => onSelect(event.currentTarget.files?.[0] ?? null)} />
          <p>JPEG, PNG or WebP, up to 10 MiB.</p>
          {file && !validFile && <p role="alert">Choose a supported, nonempty image up to 10 MiB.</p>}
          <button type="submit" disabled={busy || !validFile}>Upload photo</button>
        </form>
      )}
      {attempt && file && <p>Selected photo: {file.name}</p>}
      {photo && <p>Photo received: {photo.photo_id}</p>}
      {photo && !job && <p role="status">Waiting for recognition job…</p>}
      {job?.status === "queued" && <p role="status">Queued</p>}
      {job?.status === "running" && <p role="status">Processing</p>}
      {job?.status === "completed" && resultId && (
        <>
          <p role="status">Completed. The result is ready for human review.</p>
          <button type="button" disabled={busy} onClick={() => onReview(job)}>Open human review</button>
        </>
      )}
      {job?.status === "failed" && <p role="alert">Recognition failed. Choose another photo.</p>}
      {job?.status === "incomplete" && <p role="alert">Recognition is incomplete. Choose another photo.</p>}
      {resultId && <p>Result {resultId}</p>}
      <div className="demo-actions">
        {(terminal || canReselect) && <button type="button" className="demo-secondary" disabled={busy}
          onClick={() => {
            restorePickerFocus.current = true;
            onReselect();
          }}>Choose another photo</button>}
        {(!attempt || terminal || canReselect) && <button type="button" className="demo-secondary" disabled={busy}
          onClick={onBack}>Back to roster</button>}
      </div>
    </>
  );
}
