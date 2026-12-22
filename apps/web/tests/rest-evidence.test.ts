import { expect, it } from "vitest";
import { evidenceRoute } from "../e2e/rest/evidence.js";

it("keeps only allowlisted service names in response and probe evidence", () => {
  expect(evidenceRoute("/api/v1/attendance/sessions/private-id/export")).toBe("attendance");
  expect(evidenceRoute("/api/v1/recognition/jobs/private-id?photo_id=private-photo")).toBe("recognition");
  expect(evidenceRoute("/identity/v3/auth/tokens")).toBe("identity");
  expect(evidenceRoute("/api/v1/unknown/private-id")).toBe("other");
});
