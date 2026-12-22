import { expect, it } from "vitest";
import { evidenceRoute } from "../e2e/rest/evidence.js";

it("records route templates without IDs or query parameters", () => {
  expect(evidenceRoute("/api/v1/attendance/sessions/private-id/export")).toBe("/api/v1/attendance/sessions/{id}/export");
  expect(evidenceRoute("/api/v1/recognition/jobs/private-id?photo_id=private-photo")).toBe("/api/v1/recognition/jobs/{id}");
  expect(evidenceRoute("/api/v1/students/modules/private-module/rosters/current"))
    .toBe("/api/v1/students/modules/{id}/rosters/current");
  expect(evidenceRoute("/identity/v3/auth/tokens")).toBe("/identity/v3/auth/tokens");
});

it("never keeps a segment that is not a known route word", () => {
  expect(evidenceRoute("/api/v1/unknown/SYN-001")).toBe("other");
  expect(evidenceRoute("/api/v1/attendance/sessions/export")).toBe("/api/v1/attendance/sessions/export");
  expect(evidenceRoute("/api/v1/attendance/sessions/synthetic-teacher")).toBe("/api/v1/attendance/sessions/{id}");
  expect(evidenceRoute("/elsewhere/private-id")).toBe("other");
});
