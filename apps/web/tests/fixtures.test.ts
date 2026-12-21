import { describe, expect, it } from "vitest";
import rosterJson from "../../../tests/fixtures/attendance/official-roster.json" with { type: "json" };
import recognitionJson from "../../../tests/fixtures/attendance/recognition-cases.json" with { type: "json" };
import {
  loadSyntheticFixtures,
  parseSyntheticFixtures,
} from "../src/mocks/fixtures.js";
import type { StoredRecognitionCaseName } from "../src/mocks/fixtures.js";

function readCase(name: StoredRecognitionCaseName) {
  const match = loadSyntheticFixtures().recognitionCases.find(
    (entry) => entry.name === name,
  );
  if (!match) {
    throw new Error(`Fixture case ${name} is missing.`);
  }
  return match.result;
}

function withMixedResult(changes: Record<string, unknown>) {
  return {
    ...recognitionJson,
    "reviewed-example": { ...recognitionJson["reviewed-example"], ...changes },
  };
}

describe("stored synthetic attendance fixtures", () => {
  it("preserves the trusted binding and six rows in official order", () => {
    const { roster, session } = loadSyntheticFixtures();
    expect({ id: roster.id, moduleId: roster.moduleId, version: roster.version }).toEqual({
      id: "synthetic-roster",
      moduleId: "synthetic-module",
      version: 1,
    });
    expect(session).toEqual({
      sessionId: "synthetic-session",
      snapshotId: "synthetic-roster",
      rosterVersion: 1,
      moduleId: "synthetic-module",
      state: "draft",
    });
    expect(roster.students.map(({ id, name }) => [id, name])).toEqual([
      ["SYN-003", "Synthetic Student Gamma"],
      ["SYN-001", "Synthetic Student Alpha"],
      ["SYN-006", "Synthetic Student Zeta"],
      ["SYN-002", "Synthetic Student Beta"],
      ["SYN-005", "Synthetic Student Epsilon"],
      ["SYN-004", "Synthetic Student Delta"],
    ]);
  });

  it("loads all six cases with their exact IDs, outcomes, and detection counts", () => {
    const { recognitionCases } = loadSyntheticFixtures();
    expect(recognitionCases.map(({ name, result }) => [
      name, result.id, result.outcome, result.detections.length,
    ])).toEqual([
      ["reviewed-example", "synthetic-result-1", "completed", 4],
      ["failed", "synthetic-failed", "failed", 0],
      ["incomplete", "synthetic-incomplete", "incomplete", 1],
      ["no-faces", "synthetic-no-faces", "completed", 0],
      ["low-confidence", "synthetic-low-confidence", "completed", 1],
      ["outside-roster", "synthetic-outside-roster", "completed", 1],
    ]);
    for (const { result } of recognitionCases) {
      expect(result).toMatchObject({
        sessionId: "synthetic-session",
        snapshotId: "synthetic-roster",
        rosterVersion: 1,
      });
    }
  });

  it("preserves detections that later require reconciliation", () => {
    const details = (name: StoredRecognitionCaseName) =>
      readCase(name).detections.map(({ id, assessment, candidateStudentIds }) => [
        id, assessment, candidateStudentIds,
      ]);

    expect(details("reviewed-example")).toEqual([
      ["face-known", "reliable", ["SYN-001"]],
      ["face-duplicate", "reliable", ["SYN-001"]],
      ["face-unknown", "unknown", []],
      ["face-ambiguous", "ambiguous", ["SYN-004", "SYN-005"]],
    ]);
    expect(details("incomplete")).toEqual([
      ["face-partial", "reliable", ["SYN-001"]],
    ]);
    expect(details("low-confidence")).toEqual([
      ["face-low", "low_confidence", ["SYN-002"]],
    ]);
    expect(details("outside-roster")).toEqual([
      ["face-outside", "reliable", ["SYN-999"]],
    ]);
  });

  it("allocates independent nested data on every load", () => {
    const first = loadSyntheticFixtures();
    const second = loadSyntheticFixtures();

    expect(second).toEqual(first);
    expect(second.roster).not.toBe(first.roster);
    expect(second.roster.students).not.toBe(first.roster.students);
    expect(second.roster.students[0]).not.toBe(first.roster.students[0]);
    expect(second.session).not.toBe(first.session);
    expect(second.recognitionCases).not.toBe(first.recognitionCases);
    expect(second.recognitionCases[0].result).not.toBe(first.recognitionCases[0].result);
    const firstDetections = first.recognitionCases[0].result.detections;
    const secondDetections = second.recognitionCases[0].result.detections;
    expect(secondDetections).not.toBe(firstDetections);
    expect(secondDetections[0]).not.toBe(firstDetections[0]);
    expect(secondDetections[0].candidateStudentIds).not.toBe(
      firstDetections[0].candidateStudentIds,
    );
  });
});

describe("malformed synthetic fixture inputs", () => {
  const firstDetection = recognitionJson["reviewed-example"].detections[0];

  it("rejects empty rosters and duplicate official student IDs", () => {
    expect(() => parseSyntheticFixtures({ ...rosterJson, students: [] }, recognitionJson))
      .toThrow(/at least one student/);
    expect(() => parseSyntheticFixtures({
      ...rosterJson,
      students: [...rosterJson.students, rosterJson.students[0]],
    }, recognitionJson)).toThrow(/roster student IDs must be unique/);
    expect(() => parseSyntheticFixtures({ ...rosterJson, version: 0 }, recognitionJson))
      .toThrow(/roster\.version/);
    expect(() => parseSyntheticFixtures({ ...rosterJson, module_id: " " }, recognitionJson))
      .toThrow(/roster\.module_id/);
  });

  it.each([
    { changes: { outcome: undefined }, field: /outcome/ },
    { changes: { outcome: "queued" }, field: /outcome/ },
    { changes: { outcome: "failed" }, field: /outcome must be completed/ },
    { changes: { event_id: "" }, field: /event_id/ },
    { changes: { session_id: "other-session" }, field: /session and roster snapshot/ },
    { changes: { snapshot_id: "other-roster" }, field: /session and roster snapshot/ },
    { changes: { roster_version: 2 }, field: /session and roster snapshot/ },
    { changes: { detections: undefined }, field: /detections must be an array/ },
    { changes: { detections: {} }, field: /detections must be an array/ },
    { changes: { detections: [] }, field: /zero-face scenario/ },
    { changes: { detections: [null] }, field: /detections\[0\] must be an object/ },
    { changes: { detections: [firstDetection, firstDetection] }, field: /detection IDs must be unique/ },
    { changes: { detections: [{ ...firstDetection, detection_id: " " }] }, field: /detection_id/ },
    { changes: { detections: [{ ...firstDetection, assessment: "known" }] }, field: /assessment/ },
    { changes: { detections: [{ ...firstDetection, candidates: "SYN-001" }] }, field: /candidates must be an array/ },
    { changes: { detections: [{ ...firstDetection, candidates: [" "] }] }, field: /candidates\[0\]/ },
  ])("rejects malformed mixed result %#", ({ changes, field }) => {
    expect(() => parseSyntheticFixtures(rosterJson, withMixedResult(changes)))
      .toThrow(field);
  });

  it("rejects missing or extra scenario slots and reused catalog event IDs", () => {
    const { failed, ...withoutFailure } = recognitionJson;
    expect(() => parseSyntheticFixtures(rosterJson, withoutFailure))
      .toThrow(/exactly the six stored cases/);
    expect(() => parseSyntheticFixtures(rosterJson, {
      ...withoutFailure,
      "synthetic-new-result": failed,
    })).toThrow(/recognitionCases\.failed is required/);
    expect(() => parseSyntheticFixtures(rosterJson, {
      ...recognitionJson,
      failed: { ...failed, event_id: recognitionJson["reviewed-example"].event_id },
    })).toThrow(/recognition event IDs must be unique/);
  });
});
