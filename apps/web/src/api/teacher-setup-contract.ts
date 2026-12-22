import { array, choice, DecodeError, object, text } from "./demo-contract.js";
import type { Module, OfficialRosterSnapshot } from "./types.js";

export const authMePath = "/api/v1/auth/me";
export const studentsModulesPath = "/api/v1/students/modules";
export const currentRosterSuffix = "/rosters/current";

/** Teacher screens run only for a teacher-only identity: any other role means a privileged token reached the page. */
export function isTeacherOnly(identity: Pick<ScopedIdentity, "roles">): boolean {
  return identity.roles.length > 0 && identity.roles.every((role) => role === "teacher");
}

export interface ScopedIdentity {
  readonly subjectId: string;
  readonly projectId: string;
  readonly roles: readonly ("teacher" | "admin" | "worker")[];
  readonly moduleIds: readonly string[];
}

export interface CurrentOfficialRoster extends OfficialRosterSnapshot {
  readonly sourceId: string;
  readonly capturedAt: string;
}

export function isContractId(value: string): boolean {
  return /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?![\s\S])/.test(value);
}

function id(value: unknown, field: string): string {
  const result = text(value, field);
  if (!isContractId(result)) throw new DecodeError(`Invalid ${field}.`);
  return result;
}

function fields(value: unknown, name: string, ...keys: string[]): Record<string, unknown> {
  const record = object(value, name);
  if (Object.keys(record).length !== keys.length || !keys.every((key) => Object.hasOwn(record, key))) {
    throw new DecodeError(`Unexpected fields in ${name}.`);
  }
  return record;
}

function list<T>(
  value: unknown, field: string, min: number, read: (entry: unknown) => T,
): readonly T[] {
  if (!Array.isArray(value) || value.length < min || value.length > 1000) {
    throw new DecodeError(`Invalid length for ${field}.`);
  }
  return array(value, field, read);
}

function name(value: unknown, field: string): string {
  const result = text(value, field);
  if (Array.from(result).length > 200) throw new DecodeError(`Invalid ${field} length.`);
  return result;
}

function requireUnique(ids: readonly string[], field: string): void {
  if (new Set(ids).size !== ids.length) throw new DecodeError(`Duplicate ${field}.`);
}

export function readScopedIdentity(value: unknown): ScopedIdentity {
  const data = fields(value, "identity", "subject_id", "project_id", "roles", "module_ids");
  return {
    subjectId: id(data.subject_id, "subject_id"),
    projectId: id(data.project_id, "project_id"),
    roles: list(data.roles, "roles", 1, (entry) => choice(entry, "role", "teacher", "admin", "worker")),
    moduleIds: list(data.module_ids, "module_ids", 0, (entry) => id(entry, "module ID")),
  };
}

export function readAuthorizedModules(
  value: unknown, scopedModuleIds: readonly string[],
): readonly Pick<Module, "id" | "name">[] {
  const data = fields(value, "module listing", "items");
  const modules = list(data.items, "modules", 0, (entry) => {
    const module = fields(entry, "module", "module_id", "module_name");
    return { id: id(module.module_id, "module_id"), name: name(module.module_name, "module_name") };
  });
  requireUnique(modules.map((module) => module.id), "module IDs");
  const scope = new Set(scopedModuleIds);
  if (modules.some((module) => !scope.has(module.id))) {
    throw new DecodeError("Module listing is inconsistent with the verified project scope.");
  }
  return modules;
}

function captureTimestamp(value: unknown): string {
  const timestamp = text(value, "captured_at");
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d{1,6})?Z(?![\s\S])/.exec(timestamp);
  if (!match) throw new DecodeError("Invalid capture timestamp.");
  const seconds = match[1];
  const date = new Date(`${seconds}Z`);
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 19) !== seconds ||
      date.getUTCFullYear() < 1) {
    throw new DecodeError("Invalid capture date.");
  }
  return timestamp;
}

export function readCurrentOfficialRoster(value: unknown, requestedModuleId: string): CurrentOfficialRoster {
  const roster = fields(
    value, "current roster", "module_id", "snapshot_id", "roster_version", "source_id",
    "captured_at", "students", "official", "current",
  );
  if (roster.official !== true || roster.current !== true) {
    throw new DecodeError("Expected the requested module's current official roster.");
  }
  return readRosterFields(roster, requestedModuleId);
}

export function readSnapshot(value: unknown, requestedModuleId: string) {
  return readRosterFields(fields(value, "snapshot", "module_id", "snapshot_id", "roster_version",
    "source_id", "captured_at", "students"), requestedModuleId);
}

function readRosterFields(roster: Record<string, unknown>, requestedModuleId: string): CurrentOfficialRoster {
  const moduleId = id(roster.module_id, "module_id");
  if (moduleId !== requestedModuleId) throw new DecodeError("Unexpected roster module.");
  const version = roster.roster_version;
  if (typeof version !== "number" || !Number.isSafeInteger(version) || version < 1) {
    throw new DecodeError("Invalid roster_version.");
  }
  const students = list(roster.students, "students", 1, (entry) => {
    const student = fields(entry, "student", "student_id", "student_name");
    return { id: id(student.student_id, "student_id"), name: name(student.student_name, "student_name") };
  });
  requireUnique(students.map((student) => student.id), "student IDs");
  return {
    id: id(roster.snapshot_id, "snapshot_id"),
    moduleId,
    version,
    sourceId: id(roster.source_id, "source_id"),
    capturedAt: captureTimestamp(roster.captured_at),
    students,
  };
}

export function isNotFoundError(value: unknown, correlation: string): boolean {
  const error = fields(value, "API error", "code", "correlation_id");
  return error.code === "not_found" && error.correlation_id === correlation;
}

export { fields as exactFields, id as readContractId, captureTimestamp as readContractTimestamp };
