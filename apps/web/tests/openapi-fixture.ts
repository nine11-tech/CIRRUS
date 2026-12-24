// Contract-test helpers: load the repository OpenAPI v1 documents, validate
// values against their JSON Schemas and serve the documents' own examples.
// The validator implements only the keywords these contracts use; an unknown
// keyword fails loudly so a contract change cannot silently weaken a test.
import { readFileSync } from "node:fs";

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type Schema = { [key: string]: Json };

const contracts = new URL("../../../contracts/", import.meta.url);
const read = (path: string) => JSON.parse(readFileSync(new URL(path, contracts), "utf8")) as Schema;

export const services = ["auth", "students", "attendance", "recognition"] as const;
export type Service = (typeof services)[number];

const common = read("common/v1.json");
export const specs = Object.fromEntries(
  services.map((service) => [service, read(`http/v1/${service}.openapi.json`)]),
) as Record<Service, Schema>;

const commonRef = "https://cirrus.invalid/contracts/common/v1.json#/";

function pointer(root: Schema, path: string): Schema {
  return path.split("/").reduce<Json>((node, part) => (node as Schema)[part], root) as Schema;
}

function resolve(spec: Schema, schema: Schema): [Schema, Schema] {
  let current = schema;
  let root = spec;
  for (let depth = 0; typeof current.$ref === "string"; depth++) {
    if (depth > 16) throw new Error("Reference loop");
    const ref = current.$ref;
    if (ref.startsWith("#/")) current = pointer(root, ref.slice(2));
    else if (ref.startsWith(commonRef)) {
      root = common;
      current = pointer(common, ref.slice(commonRef.length));
    } else throw new Error(`Unsupported $ref ${ref}`);
  }
  return [current, root];
}

const ignored = new Set(["description", "title", "format", "examples", "example", "default", "$id", "$schema",
  "summary", "deprecated", "readOnly", "writeOnly"]);
const known = new Set(["$ref", "type", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum",
  "properties", "required", "additionalProperties", "items", "minItems", "maxItems", "uniqueItems",
  "allOf", "anyOf", "oneOf", "not", "if", "then", "else", "$defs"]);

function typeOf(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "number") return Number.isInteger(value) ? "integer" : "number";
  return typeof value;
}

export function validate(spec: Schema, schemaIn: Schema, value: unknown, at = "$"): string[] {
  const [schema, root] = resolve(spec, schemaIn);
  const errors: string[] = [];
  const sub = (s: Json, v: unknown, path = at) => validate(root, s as Schema, v, path);
  for (const key of Object.keys(schema)) {
    if (!known.has(key) && !ignored.has(key) && !key.startsWith("x-")) throw new Error(`Unsupported keyword ${key} at ${at}`);
  }
  if (schema.type !== undefined) {
    const types = Array.isArray(schema.type) ? schema.type : [schema.type];
    const actual = typeOf(value);
    if (!types.some((type) => type === actual || (type === "number" && actual === "integer"))) {
      return [`${at}: expected ${types.join("|")}, got ${actual}`];
    }
  }
  if (schema.enum !== undefined && !(schema.enum as Json[]).some((item) => item === value)) errors.push(`${at}: not in enum`);
  if (schema.const !== undefined && schema.const !== value) errors.push(`${at}: expected const ${JSON.stringify(schema.const)}`);
  if (typeof value === "string") {
    if (typeof schema.pattern === "string" && !new RegExp(schema.pattern, "u").test(value)) errors.push(`${at}: pattern`);
    const length = Array.from(value).length;
    if (typeof schema.minLength === "number" && length < schema.minLength) errors.push(`${at}: minLength`);
    if (typeof schema.maxLength === "number" && length > schema.maxLength) errors.push(`${at}: maxLength`);
  }
  if (typeof value === "number") {
    if (typeof schema.minimum === "number" && value < schema.minimum) errors.push(`${at}: minimum`);
    if (typeof schema.maximum === "number" && value > schema.maximum) errors.push(`${at}: maximum`);
  }
  if (typeOf(value) === "object") {
    const record = value as Record<string, unknown>;
    const properties = (schema.properties ?? {}) as Schema;
    for (const name of (schema.required ?? []) as string[]) {
      if (!Object.hasOwn(record, name)) errors.push(`${at}: missing ${name}`);
    }
    for (const [name, item] of Object.entries(record)) {
      if (Object.hasOwn(properties, name)) errors.push(...sub(properties[name], item, `${at}.${name}`));
      else if (schema.additionalProperties === false) errors.push(`${at}: unexpected ${name}`);
      else if (typeOf(schema.additionalProperties) === "object") {
        errors.push(...sub(schema.additionalProperties, item, `${at}.${name}`));
      }
    }
  }
  if (Array.isArray(value)) {
    if (typeof schema.minItems === "number" && value.length < schema.minItems) errors.push(`${at}: minItems`);
    if (typeof schema.maxItems === "number" && value.length > schema.maxItems) errors.push(`${at}: maxItems`);
    if (schema.uniqueItems === true && new Set(value.map((item) => JSON.stringify(item))).size !== value.length) {
      errors.push(`${at}: uniqueItems`);
    }
    if (schema.items !== undefined) value.forEach((item, index) => errors.push(...sub(schema.items, item, `${at}[${index}]`)));
  }
  for (const part of (schema.allOf ?? []) as Json[]) errors.push(...sub(part, value));
  if (schema.anyOf !== undefined && !(schema.anyOf as Json[]).some((part) => sub(part, value).length === 0)) {
    errors.push(`${at}: anyOf`);
  }
  if (schema.oneOf !== undefined && (schema.oneOf as Json[]).filter((part) => sub(part, value).length === 0).length !== 1) {
    errors.push(`${at}: oneOf`);
  }
  if (schema.not !== undefined && sub(schema.not, value).length === 0) errors.push(`${at}: not`);
  if (schema.if !== undefined) {
    const branch = sub(schema.if, value).length === 0 ? schema.then : schema.else;
    if (branch !== undefined) errors.push(...sub(branch, value));
  }
  return errors;
}

export interface Operation {
  readonly service: Service;
  readonly method: string;
  readonly template: string;
  readonly pattern: RegExp;
  readonly definition: Schema;
}

export const operations: readonly Operation[] = services.flatMap((service) => {
  const spec = specs[service];
  const base = (spec.servers as Schema[])[0].url as string;
  return Object.entries(spec.paths as Schema).flatMap(([template, methods]) =>
    Object.entries(methods as Schema).map(([method, definition]) => ({
      service, method: method.toUpperCase(), template,
      pattern: new RegExp(`^${(base + template).replace(/\{[^}]+\}/g, "([^/?]+)")}$`),
      definition: definition as Schema,
    })));
});

export function operation(id: string): Operation {
  const found = operations.find(({ definition }) => definition.operationId === id);
  if (!found) throw new Error(`Unknown operation ${id}`);
  return found;
}

export function route(method: string, path: string): Operation | undefined {
  const bare = path.split("?")[0];
  return operations.find((candidate) => candidate.method === method && candidate.pattern.test(bare));
}

function response(op: Operation, status: string): { content: Schema; headers: Schema } {
  const [resolved] = resolve(specs[op.service], (op.definition.responses as Schema)[status] as Schema);
  return { content: resolved.content as Schema, headers: (resolved.headers ?? {}) as Schema };
}

/** The example named in the operation's success response, validated against its schema. */
export function example(id: string, name?: string): { status: number; media: string; value: unknown } {
  const op = operation(id);
  const status = Object.keys(op.definition.responses as Schema).find((code) => code.startsWith("2"))!;
  const { content } = response(op, status);
  const [media, body] = Object.entries(content)[0] as [string, Schema];
  const examples = body.examples as Schema;
  const chosen = (name ? examples[name] : Object.values(examples)[0]) as Schema | undefined;
  if (!chosen) throw new Error(`No example ${name ?? ""} for ${id}`);
  const value = resolve(specs[op.service], chosen)[0].value;
  const errors = validate(specs[op.service], body.schema as Schema, value);
  if (errors.length > 0) throw new Error(`${id} example violates its schema: ${errors.join("; ")}`);
  return { status: Number(status), media, value };
}

export function validateResponse(id: string, status: number, value: unknown): string[] {
  const op = operation(id);
  const [, body] = Object.entries(response(op, String(status)).content)[0] as [string, Schema];
  return validate(specs[op.service], body.schema as Schema, value);
}

/** Validate the request headers and JSON body the client sent for one operation. */
export function validateRequest(op: Operation, path: string, headers: Headers, body: unknown): string[] {
  const spec = specs[op.service];
  const errors: string[] = [];
  const match = op.pattern.exec(path.split("?")[0])!;
  const pathNames = [...op.template.matchAll(/\{([^}]+)\}/g)].map(([, name]) => name);
  const query = new URLSearchParams(path.split("?")[1] ?? "");
  for (const raw of (op.definition.parameters ?? []) as Schema[]) {
    const parameter = resolve(spec, raw)[0];
    const name = parameter.name as string;
    const value = parameter.in === "header" ? headers.get(name)
      : parameter.in === "query" ? query.get(name)
        : decodeURIComponent(match[pathNames.indexOf(name) + 1]);
    if (value === null || value === undefined) {
      if (parameter.required) errors.push(`missing ${parameter.in} ${name}`);
      continue;
    }
    errors.push(...validate(spec, parameter.schema as Schema, value, `${parameter.in}.${name}`));
  }
  const request = op.definition.requestBody as Schema | undefined;
  const json = (request?.content as Schema | undefined)?.["application/json"] as Schema | undefined;
  if (json) {
    if (headers.get("Content-Type") !== "application/json") errors.push("JSON body without application/json");
    errors.push(...validate(spec, json.schema as Schema, body, "body"));
  } else if (body !== undefined && !(body instanceof FormData)) {
    errors.push("unexpected request body");
  }
  return errors;
}
