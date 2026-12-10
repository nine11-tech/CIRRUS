import { Feedback } from "../../components/Feedback.js";
import { Icon } from "../../components/Icon.js";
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
          <div className="file-area">
            <span className="icon-tile"><Icon name="image" /></span>
            <label htmlFor="classroom-photo">Classroom photo</label>
            <input ref={picker} id="classroom-photo" type="file" accept={photoMediaTypes.join(",")}
              aria-describedby="photo-format" onChange={(event) => onSelect(event.currentTarget.files?.[0] ?? null)} />
            <p id="photo-format">JPEG, PNG or WebP, up to 10 MiB.</p>
          </div>
          {file && !validFile && <Feedback tone="error">Choose a supported, nonempty image up to 10 MiB.</Feedback>}
          <div className="demo-actions"><button type="submit" disabled={busy || !validFile}>Upload photo</button></div>
        </form>
      )}
      {attempt && file && <p>Selected photo: {file.name}</p>}
      {photo && <p>Photo received: {photo.photo_id}</p>}
      {photo && !job && <Feedback tone="loading">Waiting for recognition job…</Feedback>}
      {job?.status === "queued" && <Feedback tone="loading">Queued</Feedback>}
      {job?.status === "running" && <Feedback tone="loading">Processing</Feedback>}
      {job?.status === "completed" && resultId && (
        <>
          <Feedback tone="success">Completed. The result is ready for human review.</Feedback>
          <button type="button" disabled={busy} onClick={() => onReview(job)}>Open human review</button>
        </>
      )}
      {job?.status === "failed" && <Feedback tone="error">Recognition failed. Choose another photo.</Feedback>}
      {job?.status === "incomplete" && <Feedback tone="error">Recognition is incomplete. Choose another photo.</Feedback>}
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
