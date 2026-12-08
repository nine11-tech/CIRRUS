import rosterJson from "../../../../tests/fixtures/attendance/official-roster.json" with { type: "json" };
import recognitionJson from "../../../../tests/fixtures/attendance/recognition-cases.json" with { type: "json" };
import type {
  Assessment,
  AttendanceSession,
  Detection,
  OfficialRosterSnapshot,
  RecognitionOutcome,
  RecognitionResult,
  Student,
} from "../api/types.js";

const syntheticSessionId = "synthetic-session";

const caseRules = [
  ["reviewed-example", "completed"],
  ["failed", "failed"],
  ["incomplete", "incomplete"],
  ["no-faces", "completed"],
  ["low-confidence", "completed"],
  ["outside-roster", "completed"],
] as const satisfies readonly (readonly [string, RecognitionOutcome])[];

export type StoredRecognitionCaseName = (typeof caseRules)[number][0];

export interface StoredRecognitionCase {
  readonly name: StoredRecognitionCaseName;
  readonly result: RecognitionResult;
}

export interface SyntheticAttendanceFixtures {
  readonly roster: OfficialRosterSnapshot;
  readonly session: AttendanceSession;
  readonly recognitionCases: readonly StoredRecognitionCase[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isList(value: unknown): value is readonly unknown[] {
  return Array.isArray(value);
}

function record(value: unknown, path: string): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error(`${path} must be an object.`);
  }
  return value;
}

function list(value: unknown, path: string): readonly unknown[] {
  if (!isList(value)) {
    throw new Error(`${path} must be an array.`);
  }
  return value;
}

function nonBlankText(value: unknown, path: string): string {
  if (typeof value !== "string" || value.trim() === "") {
    throw new Error(`${path} must be a non-blank string.`);
  }
  return value;
}

function positiveVersion(value: unknown, path: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1) {
    throw new Error(`${path} must be a positive safe integer.`);
  }
  return value;
}

function requireUnique(ids: readonly string[], path: string): void {
  if (new Set(ids).size !== ids.length) {
    throw new Error(`${path} must be unique.`);
  }
}

function readOutcome(value: unknown, path: string): RecognitionOutcome {
  if (value === "completed" || value === "incomplete" || value === "failed") {
    return value;
  }
  throw new Error(`${path} must be completed, incomplete, or failed.`);
}

function readAssessment(value: unknown, path: string): Assessment {
  if (
    value === "reliable" ||
    value === "unknown" ||
    value === "ambiguous" ||
    value === "low_confidence"
  ) {
    return value;
  }
  throw new Error(
    `${path} must be reliable, unknown, ambiguous, or low_confidence.`,
  );
}

function readRoster(input: unknown): OfficialRosterSnapshot {
  const raw = record(input, "roster");
  const students = Array.from(
    list(raw.students, "roster.students"),
    (input, index): Student => {
      const path = `roster.students[${index}]`;
      const student = record(input, path);
      return {
        id: nonBlankText(student.student_id, `${path}.student_id`),
        name: nonBlankText(student.student_name, `${path}.student_name`),
      };
    },
  );

  if (students.length === 0) {
    throw new Error("roster.students must contain at least one student.");
  }
  requireUnique(students.map((student) => student.id), "roster student IDs");

  return {
    id: nonBlankText(raw.snapshot_id, "roster.snapshot_id"),
    moduleId: nonBlankText(raw.module_id, "roster.module_id"),
    version: positiveVersion(raw.version, "roster.version"),
    students,
  };
}

function readDetection(input: unknown, path: string): Detection {
  const raw = record(input, path);
  return {
    id: nonBlankText(raw.detection_id, `${path}.detection_id`),
    assessment: readAssessment(raw.assessment, `${path}.assessment`),
    candidateStudentIds: Array.from(
      list(raw.candidates, `${path}.candidates`),
      (candidate, index) =>
        nonBlankText(candidate, `${path}.candidates[${index}]`),
    ),
  };
}

function readResult(
  input: unknown,
  name: StoredRecognitionCaseName,
  session: AttendanceSession,
): RecognitionResult {
  const path = `recognitionCases.${name}`;
  const raw = record(input, path);
  const sessionId = nonBlankText(raw.session_id, `${path}.session_id`);
  const snapshotId = nonBlankText(raw.snapshot_id, `${path}.snapshot_id`);
  const rosterVersion = positiveVersion(raw.roster_version, `${path}.roster_version`);

  if (
    sessionId !== session.sessionId ||
    snapshotId !== session.snapshotId ||
    rosterVersion !== session.rosterVersion
  ) {
    throw new Error(`${path} does not match the fixture session and roster snapshot.`);
  }

  const id = nonBlankText(raw.event_id, `${path}.event_id`);
  const outcome = readOutcome(raw.outcome, `${path}.outcome`);
  const detections = Array.from(
    list(raw.detections, `${path}.detections`),
    (detection, index) => readDetection(detection, `${path}.detections[${index}]`),
  );
  requireUnique(detections.map((detection) => detection.id), `${path} detection IDs`);

  return { id, sessionId, snapshotId, rosterVersion, outcome, detections };
}

export function parseSyntheticFixtures(
  rosterInput: unknown,
  recognitionInput: unknown,
): SyntheticAttendanceFixtures {
  const roster = readRoster(rosterInput);
  const session: AttendanceSession = {
    sessionId: syntheticSessionId,
    snapshotId: roster.id,
    rosterVersion: roster.version,
    moduleId: roster.moduleId,
    state: "draft",
  };

  const rawCases = record(recognitionInput, "recognitionCases");
  if (Object.keys(rawCases).length !== caseRules.length) {
    throw new Error("recognitionCases must contain exactly the six stored cases.");
  }

  const recognitionCases = caseRules.map(([name, outcome]): StoredRecognitionCase => {
    if (!Object.hasOwn(rawCases, name)) {
      throw new Error(`recognitionCases.${name} is required.`);
    }
    const result = readResult(rawCases[name], name, session);
    if (result.outcome !== outcome) {
      throw new Error(`recognitionCases.${name}.outcome must be ${outcome}.`);
    }
    if (outcome === "completed" && (result.detections.length === 0) !== (name === "no-faces")) {
      throw new Error(
        `recognitionCases.${name} disagrees with the stored zero-face scenario.`,
      );
    }
    return { name, result };
  });

  requireUnique(
    recognitionCases.map(({ result }) => result.id),
    "recognition event IDs",
  );
  return { roster, session, recognitionCases };
}

export function exampleOfficialRoster(roster: OfficialRosterSnapshot) {
  return {
    ...roster,
    sourceId: "synthetic-administration",
    capturedAt: "2026-01-01T09:00:00Z",
  };
}

export function loadSyntheticFixtures(): SyntheticAttendanceFixtures {
  return parseSyntheticFixtures(rosterJson, recognitionJson);
}
