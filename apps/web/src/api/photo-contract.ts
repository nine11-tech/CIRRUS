import { DecodeError, choice, object } from "./demo-contract.js";
import { isContractId } from "./teacher-setup-contract.js";
import type { AttendanceSession } from "./types.js";

export const photoSessionsPath = "/api/v1/attendance/sessions";
export const photosPath = (sessionId: string) =>
  `${photoSessionsPath}/${encodeURIComponent(sessionId)}/photos`;
export const recognitionJobsPath = "/api/v1/recognition/jobs";

export const photoMediaTypes = ["image/jpeg", "image/png"];
export const invalidPhotoMessage = "Choose a valid JPEG or PNG image up to 10 MiB.";
export const maxPhotoBytes = 10 * 1024 * 1024;

export interface PhotoReceipt {
  photo_id: string;
  session_id: string;
  correlation_id: string;
  state: "stored";
}

export interface PhotoJob {
  job_id: string;
  session_id: string;
  photo_id: string;
  snapshot_id: string;
  roster_version: number;
  correlation_id: string;
  status: "queued" | "running" | "completed" | "failed" | "incomplete";
  result_id: string | null;
}

function contractId(value: unknown): string {
  if (typeof value !== "string" || !isContractId(value)) throw new DecodeError("Invalid photo or job identifier.");
  return value;
}

export function readPhotoReceipt(value: unknown, sessionId: string, correlation: string): PhotoReceipt {
  const data = object(value, "photo receipt");
  if (Object.keys(data).length !== 4 || data.session_id !== sessionId ||
      data.correlation_id !== correlation || data.state !== "stored") {
    throw new DecodeError("Unexpected photo receipt.");
  }
  return { photo_id: contractId(data.photo_id), session_id: sessionId, correlation_id: correlation, state: "stored" };
}

export function readPhotoJob(
  value: unknown, photo: PhotoReceipt, session: AttendanceSession, jobId?: string,
): PhotoJob {
  const data = object(value, "recognition job");
  const id = contractId(data.job_id);
  if (Object.keys(data).length !== 8 || data.session_id !== photo.session_id ||
      data.photo_id !== photo.photo_id || data.correlation_id !== photo.correlation_id ||
      data.snapshot_id !== session.snapshotId || data.roster_version !== session.rosterVersion ||
      (jobId !== undefined && id !== jobId)) {
    throw new DecodeError("Recognition job does not match the stored photo and roster.");
  }
  const status = choice(data.status, "job status", "queued", "running", "completed", "failed", "incomplete");
  const pending = status === "queued" || status === "running";
  if (pending && data.result_id !== null) throw new DecodeError("Pending job has a result.");
  return {
    job_id: id, session_id: photo.session_id, photo_id: photo.photo_id, correlation_id: photo.correlation_id,
    snapshot_id: session.snapshotId, roster_version: session.rosterVersion, status,
    result_id: pending ? null : contractId(data.result_id),
  };
}

export function discoverPhotoJob(value: unknown, photo: PhotoReceipt, session: AttendanceSession): PhotoJob | null {
  const data = object(value, "job discovery");
  if (Object.keys(data).length !== 1 || !Array.isArray(data.items) || data.items.length > 1) {
    throw new DecodeError("Unexpected recognition job listing.");
  }
  return data.items.length === 0 ? null : readPhotoJob(data.items[0], photo, session);
}
