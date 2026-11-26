import type { RecognitionJob } from "../../api/demo-contract.js";

export function RecognitionStep({ job, busy, onAdvance, onReview, onRetry }: {
  job: RecognitionJob;
  busy: boolean;
  onAdvance: () => void;
  onReview: () => void;
  onRetry: () => void;
}) {
  if (job.phase !== "complete") {
    return (
      <>
        <p role="status">{job.phase === "queued" ? "Queued" : "Processing"}</p>
        <button type="button" disabled={busy} onClick={onAdvance}>Advance demo processing</button>
      </>
    );
  }

  const { result } = job;
  if (result.outcome !== "completed") {
    const failed = result.outcome === "failed";
    return (
      <>
        <p role="alert">
          {failed ? "Recognition failed." : "Recognition is incomplete."}
          {" "}Finalization and CSV export are blocked for this result.
        </p>
        <p>Result {result.id}</p>
        <button type="button" disabled={busy} onClick={onRetry}>Return to sample selection</button>
      </>
    );
  }

  return (
    <>
      <p role="status">
        {result.detections.length === 0
          ? "Completed with zero faces. Manual verification is required."
          : "Completed. The result is ready for human review."}
      </p>
      <p>Result {result.id}</p>
      <button type="button" disabled={busy} onClick={onReview}>Open human review</button>
    </>
  );
}
