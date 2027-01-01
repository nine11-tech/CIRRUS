// S04-07 deployment mode: drive the real teacher path through the REST UI of a deployed CIRRUS.
// No mock, fixture or stand-in is substituted here. Missing inputs or observations block the run.
import { execFileSync, spawn } from "node:child_process";
import { X509Certificate, createHash } from "node:crypto";
import { chmod, lstat, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { request } from "node:https";
import { isIP } from "node:net";
import { createRequire } from "node:module";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { connect } from "node:tls";

export const STAGES = ["sign_in", "roster", "session", "upload", "recognition", "review", "submit_review", "finalize",
  "download", "sign_out"];
export const INPUTS = ["base-url", "ca", "credentials", "roster", "photo", "expected-csv", "provenance"];
// S04-10 must observe a running image for each workload the release checklist requires. Extra workloads are allowed.
export const RELEASE_CHECKLIST = "config/release-checklist.json";
// The runner also drives or depends on these. The S04-15 checklist does not list them.
export const RUNNER_WORKLOADS = ["teacher-web", "recognition-api", "attendance-finalizer"];
// Each workload's pin in infrastructure/versions.toml ([images.<key>]). Some workloads share an image.
export const IMAGE_PINS = { auth: "cirrus-auth", students: "cirrus-students", recognition: "cirrus-recognition",
  "recognition-api": "cirrus-recognition", attendance: "cirrus-attendance", "attendance-finalizer": "cirrus-attendance",
  notifications: "cirrus-notifications", "teacher-web": "cirrus-teacher-web", migrations: "cirrus-migrations",
  postgresql: "postgres", kafka: "kafka", gateway: "traefik" };
const SPEC_REASONS = new Set(["demo_build_detected", "service_worker_active", "login_refused", "review_plan_incomplete"]);
const MAX_PHOTO_BYTES = 10 * 1024 * 1024;
const TOOL_TIMEOUT_MS = 30_000;
const MAX_PROVENANCE_AGE_MS = 24 * 60 * 60 * 1000;
const UNREACHABLE = new Set(["ECONNREFUSED", "ENOTFOUND", "EAI_AGAIN", "ETIMEDOUT", "EHOSTUNREACH", "ENETUNREACH",
  "EHOSTDOWN", "ENETDOWN", "ECONNABORTED"]);
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const hex = (length) => ({ test: (value) => typeof value === "string" && new RegExp(`^[a-f0-9]{${length}}$`).test(value) });
const identifierPattern = /^[A-Za-z0-9._:-]{1,128}$/;
const identifier = { test: (value) => typeof value === "string" && identifierPattern.test(value) };
const nonEmpty = (value) => typeof value === "string" && value.trim().length > 0;

/** An imageID names its repository and ends with its digest: "<repository>@<digest>". A tag or a bare image ID does not. */
const carriesDigest = (image, digest) => typeof image === "string" && /^[^\s@]+@[^\s@]+$/.test(image)
  && image.endsWith(`@${digest}`);

/** The digest and the pod spec reference pinned for a workload, or null for a missing pin, "not built" or the all-zero
 * placeholder. The chart renders `current` as it is. Only the gateway differs: k3s deploys it with `k3s_reference`, and
 * without that key its pin counts as missing. */
function pinned(workload, entries = []) {
  const entry = entries.find(({ id }) => id === IMAGE_PINS[workload]);
  const digest = /^[^\s@]+@(sha256:[a-f0-9]{64})$/.exec(entry?.current ?? "")?.[1];
  const reference = workload === "gateway" ? entry?.k3sReference : entry?.current;
  return !digest || digest === `sha256:${"0".repeat(64)}` || !nonEmpty(reference) ? null : { digest, reference };
}

/** Validate an S04-10 runtime provenance document. Never fills a gap from configured pins. */
export function validateProvenance(document, configured, commitSha, { requiredWorkloads, now = Date.now() }) {
  if (!Array.isArray(requiredWorkloads) || requiredWorkloads.length === 0) throw new Error("required workloads");
  const problems = [];
  const object = document !== null && typeof document === "object" && !Array.isArray(document);
  if (!object) return { status: "invalid", problems: ["provenance"] };
  if (document.schemaVersion !== 1) problems.push("provenance.schemaVersion");
  if (document.kind !== "cirrus.runtime-provenance") problems.push("provenance.kind");
  if (!hex(40).test(document.commitSha ?? "")) problems.push("provenance.commitSha");
  if (typeof document.collectedAt !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$/.test(document.collectedAt)
    || Number.isNaN(Date.parse(document.collectedAt))) problems.push("provenance.collectedAt");
  else if (Date.parse(document.collectedAt) > now) problems.push("provenance.collectedAt:future");
  else if (now - Date.parse(document.collectedAt) > MAX_PROVENANCE_AGE_MS) problems.push("provenance.collectedAt:stale");
  for (const field of ["runId", "installationId"]) {
    if (!identifier.test(document[field] ?? "")) problems.push(`provenance.${field}`);
  }

  const selected = new Map(configured.models.selected.map(({ id, sha256: pinned }) => [id, pinned]));
  const models = Array.isArray(document.models) ? document.models : [];
  const modelIds = models.map((model) => model?.id);
  if (!Array.isArray(document.models) || models.length !== selected.size
    || new Set(modelIds).size !== models.length || !modelIds.every((id) => selected.has(id))
    || !models.every((model) => hex(64).test(model?.sha256 ?? ""))) problems.push("provenance.models");

  const images = Array.isArray(document.images) ? document.images : [];
  const imageProblem = !Array.isArray(document.images) || images.some((entry) => !identifier.test(entry?.workload ?? "")
    || !/^sha256:[a-f0-9]{64}$/.test(entry.digest ?? "") || !carriesDigest(entry.image, entry.digest)
    || !/^linux\/(amd64|arm64)$/.test(entry.platform ?? ""));
  const workloads = images.map((entry) => entry?.workload);
  if (imageProblem || new Set(workloads).size !== workloads.length
    || !requiredWorkloads.every((name) => workloads.includes(name))) problems.push("provenance.images");
  if (problems.length > 0) return { status: "invalid", problems };

  const observed = {
    commitSha: document.commitSha,
    runId: document.runId,
    installationId: document.installationId,
    collectedAt: document.collectedAt,
    models: models.map(({ id, sha256: digest }) => ({ id, sha256: digest, matchesConfigured: digest === selected.get(id) })),
    images: images.map(({ workload, reference, image, digest, platform }) => {
      const pin = pinned(workload, configured.images?.entries);
      const written = nonEmpty(reference) ? reference : null;
      return { workload, reference: written, image, digest, platform, required: requiredWorkloads.includes(workload),
        matchesConfigured: pin === null ? null : digest === pin.digest,
        referenceMatchesConfigured: pin === null ? null : written === pin.reference };
    }),
  };
  if (document.commitSha !== commitSha) return { status: "failed", reason: "provenance_commit_mismatch", observed };
  if (!observed.models.every(({ matchesConfigured }) => matchesConfigured)) {
    return { status: "failed", reason: "model_checksum_mismatch", observed };
  }
  const named = (test) => observed.images.filter(test).map(({ workload }) => workload);
  const different = named(({ matchesConfigured }) => matchesConfigured === false);
  if (different.length > 0) {
    return { status: "failed", reason: "image_digest_mismatch", workloads: different, observed };
  }
  // The repository in an imageID is only the name containerd holds, so the pod spec reference proves the repository.
  const unnamed = named(({ reference }) => reference === null);
  if (unnamed.length > 0) return { status: "failed", reason: "image_reference_missing", workloads: unnamed, observed };
  const renamed = named(({ referenceMatchesConfigured }) => referenceMatchesConfigured === false);
  if (renamed.length > 0) return { status: "failed", reason: "image_reference_mismatch", workloads: renamed, observed };
  const unpinned = named(({ workload, required, matchesConfigured }) => matchesConfigured === null
    && (required || Object.hasOwn(IMAGE_PINS, workload)));
  if (unpinned.length > 0) return { status: "blocked", reason: "image_pin_missing", workloads: unpinned, observed };
  return { status: "ok", observed };
}

/** The synthetic roster and the scripted human review the runner applies, in official roster order. */
export function validateReviewPlan(plan) {
  const problems = [];
  if (plan === null || typeof plan !== "object" || Array.isArray(plan)) return { status: "invalid", problems: ["roster"] };
  if (!identifier.test(plan.module_id ?? "")) problems.push("roster.module_id");
  for (const field of ["reason", "finalization_reason"]) if (!nonEmpty(plan[field])) problems.push(`roster.${field}`);
  const decisions = Array.isArray(plan.decisions) ? plan.decisions : [];
  if (decisions.length === 0 || decisions.some((entry) => !identifier.test(entry?.student_id ?? "")
    || !["P", "A"].includes(entry.status) || !nonEmpty(entry.reason))
    || new Set(decisions.map(({ student_id: id }) => id)).size !== decisions.length) problems.push("roster.decisions");
  const resolution = (entry) => (entry?.student_id === null || identifier.test(entry?.student_id ?? ""))
    && nonEmpty(entry?.reason);
  const resolutions = plan.resolutions ?? [];
  if (!Array.isArray(resolutions) || resolutions.some((entry) => !nonEmpty(entry?.detection_id) || !resolution(entry))) {
    problems.push("roster.resolutions");
  }
  // A detection the plan does not name may only be excluded: the runner never guesses an identity.
  if (plan.default_resolution !== undefined && (!resolution(plan.default_resolution)
    || plan.default_resolution.student_id !== null)) problems.push("roster.default_resolution");
  return problems.length > 0 ? { status: "invalid", problems } : { status: "ok", plan };
}

const count = (value) => Number.isInteger(value) && value >= 0;

/** What recognition returned, as the spec observed it. Zero detections or matches do not prove recognition. */
export function summarizeRecognition(observed) {
  const fields = ["detections", "matched", "unknown", "uncertain", "flagged", "resolvedByPlan", "resolvedByDefault"];
  const valid = observed !== null && typeof observed === "object" && fields.every((field) => count(observed[field]))
    && observed.matched + observed.unknown + observed.uncertain === observed.detections
    && observed.flagged <= observed.detections && observed.resolvedByPlan + observed.resolvedByDefault === observed.flagged;
  if (!valid) {
    return { status: "not_observed", reason: "recognition_not_observed", detections: null, matched: null, unknown: null,
      uncertain: null, resolvedByReview: null, resolvedByPlan: null, resolvedByDefault: null };
  }
  const reason = observed.detections === 0 ? "no_detections" : observed.matched === 0 ? "no_matches" : null;
  return { status: reason ? "not_proven" : "proven", reason, detections: observed.detections, matched: observed.matched,
    unknown: observed.unknown, uncertain: observed.uncertain, resolvedByReview: observed.flagged,
    resolvedByPlan: observed.resolvedByPlan, resolvedByDefault: observed.resolvedByDefault };
}

function findSpecs(suites = []) {
  return suites.flatMap(({ specs = [], suites: nested = [] }) => [...specs, ...findSpecs(nested)]);
}

/** Decide the deployment result. The runner compares bytes itself; the browser's view is not trusted for that. */
export function summarizeDeployment({ exitCode, report, outcome, downloaded, expected }) {
  const stages = Array.isArray(outcome?.stages) ? outcome.stages : [];
  const checks = stages.filter(({ stage }) => STAGES.includes(stage))
    .map(({ stage, status, reason }) => ({ stage, status, ...(SPEC_REASONS.has(reason) ? { reason } : {}) }));
  const complete = checks.length === STAGES.length && checks.every(({ stage, status }, index) =>
    stage === STAGES[index] && status === "pass");
  const specs = findSpecs(report?.suites);
  const attempt = specs.length === 1 && specs[0].tests?.length === 1 && specs[0].tests[0].results?.length === 1
    ? specs[0].tests[0].results[0] : null;
  const counts = {
    passed: report?.stats?.expected ?? null,
    failed: report?.stats?.unexpected ?? null,
    skipped: report?.stats?.skipped ?? null,
    flaky: report?.stats?.flaky ?? null,
  };
  const onePass = counts.passed === 1 && counts.failed === 0 && counts.skipped === 0 && counts.flaky === 0
    && attempt?.status === "passed" && (report?.errors ?? []).length === 0;
  const downloadedSha256 = downloaded ? sha256(downloaded) : null;
  const exactMatch = downloaded ? Buffer.compare(downloaded, expected) === 0 : null;
  const passed = exitCode === 0 && onePass && complete && exactMatch === true;

  const failure = checks.find(({ status }) => status === "fail");
  const signOut = checks.find(({ stage }) => stage === "sign_out")?.status ?? "blocked";
  let reason = null;
  if (!passed) {
    if (exactMatch === false) reason = "csv_mismatch";
    else if (failure?.reason) reason = failure.reason;
    else if ([401, 403].includes(outcome?.loginStatus)) reason = "login_refused";
    else reason = "teacher_path_failed";
  }
  return {
    downloadedSha256,
    exactMatch,
    checks,
    recognition: summarizeRecognition(outcome?.recognition),
    result: { status: passed ? "passed" : "failed", reason, failedStage: failure?.stage ?? null, signOut,
      playwrightExitCode: exitCode, counts },
  };
}

function loopback(hostname) {
  const host = hostname.replace(/^\[|\]$/g, "").replace(/^::ffff:/i, "");
  return host === "localhost" || host.endsWith(".localhost") || host === "::1" || host === "::" || host === "0.0.0.0"
    || /^127\./.test(host);
}

function insideGit(path, root) {
  const name = relative(root, path);
  if (!name.startsWith("..") && !isAbsolute(name)) return true;
  try {
    execFileSync("git", ["-C", dirname(path), "rev-parse", "--is-inside-work-tree"], { stdio: "ignore",
      env: { PATH: process.env.PATH, HOME: process.env.HOME } });
    return true;
  } catch {
    return false;
  }
}

async function privateFile(path, root) {
  const entry = await lstat(path);
  const real = await realpath(path);
  if (!entry.isFile() || entry.uid !== process.getuid() || (entry.mode & 0o077) !== 0) throw new Error("not private");
  if (insideGit(real, await realpath(root))) throw new Error("inside Git");
  return readFile(real, "utf8");
}

/** Read and check every input before any network use. Values never enter the report. */
export async function loadInputs(values, root, configured, commitSha) {
  const checklist = JSON.parse(await readFile(join(root, RELEASE_CHECKLIST), "utf8"));
  const listed = checklist.required_image_workloads;
  if (!Array.isArray(listed) || listed.length === 0
    || !listed.every((name) => identifier.test(name))) throw new Error(`${RELEASE_CHECKLIST}: required_image_workloads`);
  const requiredWorkloads = [...new Set([...listed, ...RUNNER_WORKLOADS])];
  const missing = INPUTS.filter((name) => !values[name]);
  if (missing.length > 0) return { status: "missing", missing };
  const problems = [];
  const inputs = {};
  const check = async (name, action) => {
    try {
      await action();
    } catch (error) {
      if (error?.problems) problems.push(...error.problems);
      else problems.push(name);
    }
  };
  await check("base-url", () => {
    const url = new URL(values["base-url"]);
    if (url.protocol !== "https:" || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
      throw new Error("base URL");
    }
    inputs.url = url;
  });
  await check("ca", async () => {
    const bytes = await readFile(resolve(values.ca));
    inputs.ca = bytes.toString("utf8");
    inputs.caSha256 = sha256(bytes);
    new X509Certificate(inputs.ca);
  });
  await check("credentials", async () => {
    const credentials = JSON.parse(await privateFile(resolve(values.credentials), root));
    if (!["username", "password", "project_id"].every((field) => nonEmpty(credentials?.[field]))) throw new Error("fields");
    inputs.credentialsPath = resolve(values.credentials);
    inputs.secrets = [credentials.username, credentials.password, credentials.project_id];
  });
  await check("roster", async () => {
    const bytes = await readFile(resolve(values.roster));
    const outcome = validateReviewPlan(JSON.parse(bytes));
    if (outcome.status !== "ok") throw Object.assign(new Error("roster"), { problems: outcome.problems });
    inputs.plan = outcome.plan;
    inputs.planSha256 = sha256(bytes);
  });
  await check("photo", async () => {
    const bytes = await readFile(resolve(values.photo));
    const png = bytes.subarray(0, 8).equals(Buffer.from("\x89PNG\r\n\x1a\n", "latin1"));
    const jpeg = bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;
    if (bytes.length === 0 || bytes.length > MAX_PHOTO_BYTES || !(png || jpeg)) throw new Error("photo");
    inputs.photo = { path: resolve(values.photo), type: png ? "image/png" : "image/jpeg", sha256: sha256(bytes),
      bytes: bytes.length };
  });
  await check("expected-csv", async () => {
    inputs.expected = await readFile(resolve(values["expected-csv"]));
    if (inputs.expected.length === 0) throw new Error("empty");
  });
  await check("provenance", async () => {
    const text = await readFile(resolve(values.provenance));
    const outcome = validateProvenance(JSON.parse(text), configured, commitSha, { requiredWorkloads });
    if (outcome.status === "invalid") throw Object.assign(new Error("provenance"), { problems: outcome.problems });
    inputs.provenance = { ...outcome, sha256: sha256(text) };
  });
  return problems.length > 0 ? { status: "invalid", problems } : { status: "ok", inputs };
}

function connectError(error) {
  return UNREACHABLE.has(error?.code) ? "service_unreachable" : "tls_verification_failed";
}

/** Verify the TLS chain and host name with the supplied CA, then fetch the UI entry page from the same address.
 * Returns the address actually connected to. `lookup` is for tests only. */
export async function preflight(url, ca, { lookup } = {}) {
  const host = url.hostname.replace(/^\[|\]$/g, "");
  const port = Number(url.port || 443);
  const servername = isIP(host) ? undefined : host;
  const handshake = await new Promise((done) => {
    const socket = connect({ host, port, servername, ca, rejectUnauthorized: true, ALPNProtocols: ["http/1.1"],
      ...(lookup ? { lookup } : {}) });
    socket.setTimeout(15_000, () => socket.destroy(Object.assign(new Error("timeout"), { code: "ETIMEDOUT" })));
    socket.once("secureConnect", () => {
      const address = socket.remoteAddress;
      socket.end();
      done({ address });
    });
    socket.once("error", (error) => done({ reason: connectError(error) }));
  });
  if (handshake.reason) return handshake;
  if (!handshake.address) return { reason: "service_unreachable" };
  const entry = await new Promise((done) => {
    // Connect to the verified address; the certificate is still checked against the host name, or against the
    // address when the URL has an IP: the empty servername only means that no SNI is sent (RFC 6066).
    const call = request({ host: handshake.address, port, servername: servername ?? "", ca, path: "/", method: "GET", agent: false, timeout: 15_000,
      headers: { accept: "text/html", host: url.host } }, (response) => {
      response.resume();
      done(response.statusCode === 200 && /^text\/html\b/.test(response.headers["content-type"] ?? "")
        ? {} : { reason: "ui_unavailable" });
    });
    call.once("timeout", () => call.destroy(Object.assign(new Error("timeout"), { code: "ETIMEDOUT" })));
    call.once("error", (error) => done({ reason: connectError(error) }));
    call.end();
  });
  return entry.reason ? entry : handshake;
}

/** Each secret as written raw, JSON-escaped, and JSON-escaped with non-ASCII as \\u escapes. */
function secretForms(value) {
  const escaped = JSON.stringify(value).slice(1, -1);
  const ascii = escaped.replace(/[\u0080-\uffff]/g, (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
  return [...new Set([value, escaped, ascii])];
}

export function redact(text, secrets) {
  return secrets.filter((value) => value.length > 0).flatMap(secretForms).sort((a, b) => b.length - a.length)
    .reduce((current, value) => current.split(value).join("[redacted]"), text);
}

/** A private home whose NSS store holds only the supplied CA, so Chromium verifies the chain and address itself. */
async function browserHome(home, ca) {
  const store = join(home, ".pki", "nssdb");
  await mkdir(store, { recursive: true, mode: 0o700 });
  const certutil = process.env.CIRRUS_CERTUTIL_PATH || "certutil";
  const options = { stdio: "pipe", timeout: TOOL_TIMEOUT_MS };
  try {
    execFileSync(certutil, ["-N", "-d", `sql:${store}`, "--empty-password"], options);
    execFileSync(certutil, ["-A", "-d", `sql:${store}`, "-n", "CIRRUS CA", "-t", "C,,"], { ...options, input: ca });
  } catch (error) {
    if (["ENOENT", "EACCES"].includes(error.code)) {
      throw Object.assign(new Error("certutil is missing. Install libnss3-tools or set CIRRUS_CERTUTIL_PATH."),
        { blocked: "certutil_missing" });
    }
    throw new Error("certutil could not create Chromium's CA store.");
  }
  return home;
}

/** Run the deployment spec in a browser that trusts the supplied CA. Keeps download and outcome. */
export async function runBrowser({ web, artifacts, inputs, address, cli }) {
  await mkdir(artifacts, { recursive: true });
  const scratch = await mkdtemp(join(artifacts, "deployment-"));
  await chmod(scratch, 0o700);
  const planPath = join(scratch, "plan.json");
  await writeFile(planPath, JSON.stringify({ credentials: inputs.credentialsPath, review: inputs.plan,
    photo: inputs.photo.path, photoType: inputs.photo.type, output: scratch }), { mode: 0o600, flag: "wx" });
  // Playwright writes its raw report here; it can quote typed values, so it never outlives this function.
  const rawReport = join(scratch, "playwright.raw.json");
  const home = join(scratch, "home");
  const env = { ...process.env, CIRRUS_DEPLOY_BASE_URL: inputs.url.origin, CIRRUS_DEPLOY_HOME: home,
    CIRRUS_DEPLOY_PLAN: planPath, PLAYWRIGHT_JSON_OUTPUT_FILE: rawReport,
    // Chromium connects to the address preflight verified, so the stand-in label describes its target too.
    ...(isIP(inputs.url.hostname.replace(/^\[|\]$/g, "")) ? {} : { CIRRUS_DEPLOY_RESOLVE: address }) };
  delete env.CIRRUS_ACCEPTANCE_FLIP_PA;
  const optional = (path) => readFile(path).catch((error) => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  let exitCode;
  let report = null;
  try {
    await browserHome(home, inputs.ca);
    const cliPath = cli ?? createRequire(join(web, "package.json")).resolve("@playwright/test/cli");
    const child = spawn(process.execPath, [cliPath, "test", "-c", "playwright.deployment.config.ts",
      "--reporter=line,json", "--output", join(scratch, "results")], { cwd: web, env, stdio: ["ignore", "pipe", "pipe"] });
    let output = "";
    child.stdout.on("data", (chunk) => { output += chunk; });
    child.stderr.on("data", (chunk) => { output += chunk; });
    exitCode = await new Promise((done, fail) => {
      child.once("error", fail);
      child.once("close", done);
    });
    process.stderr.write(redact(output, inputs.secrets));
    const raw = await optional(rawReport);
    if (raw !== null) {
      const text = raw.toString("utf8");
      await writeFile(join(scratch, "playwright.json"), redact(text, inputs.secrets), { mode: 0o600 });
      // Redacting a short value can break the JSON, so parse the original. A parse error would quote it.
      try {
        report = JSON.parse(text);
      } catch {
        throw new Error("Playwright's report is not valid JSON.");
      }
    }
  } finally {
    // Keep only the outcome, the downloaded bytes and the redacted Playwright summary, also after an error.
    await rm(rawReport, { force: true });
    await rm(join(scratch, "results"), { recursive: true, force: true });
    await rm(home, { recursive: true, force: true });
    await rm(planPath, { force: true });
  }
  const outcome = await optional(join(scratch, "outcome.json"));
  const downloaded = await optional(join(scratch, "downloaded.csv"));
  console.error(`Deployment run directory: ${scratch}`);
  return summarizeDeployment({ exitCode, report, outcome: outcome && JSON.parse(outcome), downloaded,
    expected: inputs.expected });
}

/** Fill the deployment fields of a v1 report. Returns the status that decides the exit code. */
export async function runDeployment({ values, report, root, web, artifacts, goldenSha256, probe = preflight,
  browser = runBrowser }) {
  const standInFlag = values["stand-in"] === true;
  const observed = report.provenance.observed;
  Object.assign(observed, { commitSha: null, runId: null, installationId: null, collectedAt: null });
  observed.model.files = [];
  report.target = { kind: standInFlag ? "stand_in" : "deployment", deploymentEvidence: false, origin: null,
    address: null };
  report.inputs = { ca: null, roster: null, photo: null, expectedCsv: null, provenance: null };
  report.csv.expectedSha256 = null;
  report.csv.expectedSource = "input";
  report.csv.expectedMatchesFixture = null;
  report.checks = [];
  report.recognition = summarizeRecognition(null);

  const loaded = await loadInputs(values, root, report.provenance.configured, report.source.commitSha);
  if (loaded.status === "missing") {
    report.result = { status: "blocked", reason: "deployment_input_missing", missing: loaded.missing };
    return;
  }
  if (loaded.status === "invalid") {
    report.result = { status: "blocked", reason: "deployment_input_invalid", problems: loaded.problems };
    return;
  }
  const { inputs } = loaded;
  let standIn = standInFlag || loopback(inputs.url.hostname);
  report.target = { kind: standIn ? "stand_in" : "deployment", deploymentEvidence: false, origin: inputs.url.origin,
    address: null };
  report.inputs = {
    ca: { sha256: inputs.caSha256 },
    roster: { sha256: inputs.planSha256 },
    photo: { sha256: inputs.photo.sha256, bytes: inputs.photo.bytes, type: inputs.photo.type },
    expectedCsv: { sha256: sha256(inputs.expected) },
    provenance: { sha256: inputs.provenance.sha256 },
  };
  report.csv.expectedSha256 = sha256(inputs.expected);
  report.csv.expectedMatchesFixture = report.csv.expectedSha256 === goldenSha256;
  const provenance = inputs.provenance.observed;
  const label = () => {
    const status = standIn ? "stand_in" : "observed";
    report.target.kind = standIn ? "stand_in" : "deployment";
    observed.model.status = status;
    observed.images.status = status;
  };
  Object.assign(observed, { commitSha: provenance.commitSha, runId: provenance.runId,
    installationId: provenance.installationId, collectedAt: provenance.collectedAt });
  observed.model = { status: null, sha256: null, files: provenance.models };
  observed.images = { status: null, digests: provenance.images };
  label();
  // A missing pin blocks every target but a stand-in, whose images are not built. A different digest always fails.
  const { status, reason, workloads } = inputs.provenance;
  if (status === "failed" || (status === "blocked" && !standIn)) {
    report.result = { status, reason, ...(workloads ? { workloads } : {}) };
    return;
  }

  const reachable = await probe(inputs.url, inputs.ca);
  if (reachable.address) {
    report.target.address = reachable.address;
    standIn ||= loopback(reachable.address);
    label();
  }
  if (reachable.reason) {
    report.result = { status: reachable.reason === "tls_verification_failed" ? "failed" : "blocked",
      reason: reachable.reason };
    return;
  }
  // Deployment evidence must name one commit: a dirty checkout only drives a stand-in.
  const clean = report.source.workingTree === "clean";
  if (!clean && !standIn) {
    report.result = { status: "blocked", reason: "working_tree_dirty" };
    return;
  }
  let outcome;
  try {
    outcome = await browser({ web, artifacts, inputs, address: reachable.address });
  } catch (error) {
    if (!error.blocked) throw error;
    console.error(error.message);
    report.result = { status: "blocked", reason: error.blocked };
    return;
  }
  report.csv.downloadedSha256 = outcome.downloadedSha256;
  report.csv.exactMatch = outcome.exactMatch;
  report.checks = outcome.checks;
  report.recognition = outcome.recognition;
  report.result = outcome.result;
  report.target.deploymentEvidence = !standIn && clean && report.csv.expectedMatchesFixture
    && outcome.result.status === "passed";
}
