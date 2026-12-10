import { DecodeError } from "../api/demo-contract.js";
import { maxPhotoBytes, photoMediaTypes } from "../api/photo-contract.js";
import { isContractId } from "../api/teacher-setup-contract.js";
import { DemoFailure } from "./attendance-rules.js";

export function requiredId(value: string | null): string {
  if (value === null || !isContractId(value)) throw new DecodeError("Expected a contract identifier.");
  return value;
}

function matchesMedia(bytes: Uint8Array, media: string): boolean {
  function startsWith(signature: readonly number[], offset = 0) {
    return signature.every((byte, index) => bytes[offset + index] === byte);
  }
  switch (media) {
    case "image/jpeg": return startsWith([0xff, 0xd8, 0xff]);
    case "image/png": return startsWith([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    case "image/webp": return startsWith([0x52, 0x49, 0x46, 0x46]) && startsWith([0x57, 0x45, 0x42, 0x50], 8);
    default: return false;
  }
}

export async function readPhotoUpload(request: Request, correlation: string) {
  const key = requiredId(request.headers.get("Idempotency-Key"));
  if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "multipart/form-data") {
    throw new DecodeError("Expected a multipart photo.");
  }

  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    throw new DecodeError("Malformed multipart photo.");
  }
  const file = form.get("file");
  const correlations = form.getAll("correlation_id");
  if (Array.from(form.keys()).some((name) => name !== "file" && name !== "correlation_id") ||
      form.getAll("file").length !== 1 || !(file instanceof File) ||
      correlations.length > 1 || (correlations.length === 1 && correlations[0] !== correlation)) {
    throw new DecodeError("Invalid photo fields.");
  }

  const invalidMedia = () => new DemoFailure("invalid_input", "Invalid photo media or size.", 422);
  if (file.size < 1 || file.size > maxPhotoBytes || !photoMediaTypes.includes(file.type)) throw invalidMedia();
  const bytes = await file.arrayBuffer();
  if (!matchesMedia(new Uint8Array(bytes), file.type)) throw invalidMedia();
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  return { key, fingerprint: `${file.type}:${hex}` };
}
