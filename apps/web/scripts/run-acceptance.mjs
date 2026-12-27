import { execFileSync, spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { link, lstat, mkdir, mkdtemp, readFile, realpath, rm, unlink, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { runDeployment } from "./deployment-acceptance.mjs";

export { summarizeDeployment, validateProvenance, validateReviewPlan } from "./deployment-acceptance.mjs";

const web = fileURLToPath(new URL("../", import.meta.url));
const root = resolve(web, "../..");
const artifacts = join(root, ".local", "acceptance");
const goldenCsv = "tests/fixtures/attendance/expected-reviewed.csv";
const modelManifest = "services/recognition/experiments/models.lock.json";
const imageManifest = "infrastructure/versions.toml";
const sha256 = /^[a-f0-9]{64}$/;

function git(...args) {
  return execFileSync("git", ["--no-optional-locks", "--literal-pathspecs", ...args], { cwd: root, encoding: "utf8" }).trimEnd();
}

export async function configuredPins() {
  const lock = JSON.parse(await readFile(join(root, modelManifest), "utf8"));
  // The version manifest is TOML. Use the same standard library parser as make pins.
  const images = JSON.parse(execFileSync("python3", ["-c",
    "import json, sys, tomllib; print(json.dumps(tomllib.load(sys.stdin.buffer)['images']))"],
  { input: await readFile(join(root, imageManifest)), encoding: "utf8", timeout: 30_000 }));
  return {
    models: {
      source: modelManifest,
      selected: lock.models.filter(({ id }) => lock.selected.includes(id))
        .map(({ id, revision, sha256 }) => ({ id, revision, sha256 })),
    },
    images: {
      source: imageManifest,
      entries: Object.entries(images).map(([id, { current, target, status, k3s_reference: k3sReference }]) => (
        { id, current, target, status, ...(k3sReference === undefined ? {} : { k3sReference }) })),
    },
  };
}

function findSpecs(suites) {
  return suites.flatMap(({ specs = [], suites = [] }) => [...specs, ...findSpecs(suites)]);
}

export function summarizeFixture(report, exitCode, expectedCsvSha256, flipPa = false) {
  const specs = findSpecs(report.suites);
  const spec = specs.length === 1 ? specs[0] : null;
  const testCase = spec?.tests.length === 1 ? spec.tests[0] : null;
  const attempt = testCase?.results.length === 1 ? testCase.results[0] : null;
  const description = attempt?.annotations?.find(({ type }) => type === "downloaded-csv-sha256")?.description;
  const downloadedCsvSha256 = sha256.test(description ?? "") ? description : null;
  const exactMatch = downloadedCsvSha256 === null ? null : downloadedCsvSha256 === expectedCsvSha256;
  const counts = {
    passed: report.stats?.expected ?? null,
    failed: report.stats?.unexpected ?? null,
    skipped: report.stats?.skipped ?? null,
    flaky: report.stats?.flaky ?? null,
  };
  const onePass = counts.passed === 1 && counts.failed === 0 && counts.skipped === 0 && counts.flaky === 0;
  const passed = !flipPa && onePass && exitCode === 0 && spec?.tags.includes("s04-07")
    && testCase?.status === "expected" && attempt?.status === "passed" && report.errors.length === 0 && exactMatch === true;

  let reason = null;
  if (!passed) {
    reason = "fixture_check_failed";
    if (exactMatch === false) reason = "csv_mismatch";
    if (flipPa && exactMatch === true) reason = "fault_injection_ineffective";
  }

  return {
    downloadedCsvSha256,
    exactMatch,
    result: {
      status: passed ? "passed" : "failed",
      reason,
      playwrightExitCode: exitCode,
      scenario: spec?.title ?? null,
      counts,
    },
  };
}

async function runFixture(expectedCsvSha256, flipPa) {
  await mkdir(artifacts, { recursive: true });
  const scratch = await mkdtemp(join(artifacts, "playwright-"));
  let outcome;
  try {
    const rawReport = join(scratch, "report.json");
    const args = ["run", "test:e2e", "--", "e2e/teacher-photo.spec.ts", "--grep", "@s04-07",
      "--reporter=line,json", "--output", join(scratch, "results")];
    const npm = process.env.npm_execpath;
    const run = spawnSync(npm ? process.execPath : "npm", npm ? [npm, ...args] : args, {
      cwd: web,
      stdio: "inherit",
      env: { ...process.env, CIRRUS_ACCEPTANCE_FLIP_PA: flipPa ? "1" : "0", PLAYWRIGHT_JSON_OUTPUT_FILE: rawReport },
    });
    if (run.error) throw run.error;
    const raw = await readFile(rawReport, "utf8").catch((error) => {
      if (error.code !== "ENOENT") throw error;
      return null;
    });
    outcome = raw === null ? {
      downloadedCsvSha256: null,
      exactMatch: null,
      result: { status: "failed", reason: "playwright_report_missing", playwrightExitCode: run.status },
    } : summarizeFixture(JSON.parse(raw), run.status, expectedCsvSha256, flipPa);
    return outcome;
  } finally {
    if (outcome?.result.status === "passed") {
      await rm(scratch, { recursive: true, force: true });
    } else {
      console.error(`Playwright diagnostics: ${scratch}`);
    }
  }
}

async function canonicalDirectory(path) {
  try {
    return await realpath(path);
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
    return join(await canonicalDirectory(dirname(path)), basename(path));
  }
}

function rejectTrackedPath(path, worktree) {
  const name = relative(worktree, path);
  if (name && name !== ".." && !name.startsWith(".." + sep) && !isAbsolute(name)
    && git("ls-files", "--cached", "-z", "--", name)) {
    throw new Error("Report path points to a tracked file or directory.");
  }
}

async function prepareReportPath(output) {
  const requested = resolve(output);
  const path = join(await canonicalDirectory(dirname(requested)), basename(requested));
  rejectTrackedPath(requested, root);
  if (path !== requested) rejectTrackedPath(path, await realpath(root));

  let entry;
  try {
    entry = await lstat(path);
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
    return path;
  }
  if (!entry.isFile()) throw new Error("Report path must name a regular file.");
  const contents = await readFile(path, "utf8");
  let previous;
  try {
    previous = JSON.parse(contents);
  } catch {
    throw new Error("Refusing to replace a file that is not a CIRRUS acceptance report.");
  }
  if (previous?.schemaVersion !== 1 || previous.csv?.fixture !== goldenCsv
    || !/^[a-f0-9]{40}$/.test(previous.source?.commitSha ?? "")
    || !["fixture", "deployment"].includes(previous.mode)
    || !["passed", "failed", "blocked"].includes(previous.result?.status)) {
    throw new Error("Refusing to replace a file that is not a CIRRUS acceptance report.");
  }
  // Invalidate the previous result before inspecting source, fixtures, or manifests.
  await unlink(path);
  return path;
}

async function writeReport(path, report) {
  await mkdir(dirname(path), { recursive: true });
  const temporary = `${path}.${randomUUID()}.tmp`;
  try {
    await writeFile(temporary, JSON.stringify(report, null, 2) + "\n", { flag: "wx" });
    // Publish atomically without replacing a file created since preflight.
    await link(temporary, path);
  } finally {
    await rm(temporary, { force: true });
  }
}

async function main() {
  const { values } = parseArgs({ options: {
    mode: { type: "string", default: "fixture" },
    report: { type: "string", default: join(artifacts, "report.json") },
    "flip-pa": { type: "boolean", default: false },
    // Deployment inputs. Each one is required in deployment mode.
    "base-url": { type: "string" },
    ca: { type: "string" },
    credentials: { type: "string" },
    roster: { type: "string" },
    photo: { type: "string" },
    "expected-csv": { type: "string" },
    provenance: { type: "string" },
    "stand-in": { type: "boolean", default: false },
  } });
  const { mode, report: output, "flip-pa": flipPa } = values;
  const path = await prepareReportPath(output);
  if (!["fixture", "deployment"].includes(mode) || (mode === "deployment" && flipPa)) {
    throw new Error("Use --mode fixture or --mode deployment. --flip-pa is available only in fixture mode.");
  }
  const deploymentOnly = ["base-url", "ca", "credentials", "roster", "photo", "expected-csv", "provenance", "stand-in"];
  if (mode === "fixture" && deploymentOnly.some((name) => values[name])) {
    throw new Error("Deployment inputs are accepted only with --mode deployment.");
  }

  const start = new Date().toISOString();
  const commitSha = git("rev-parse", "--verify", "HEAD");
  const dirty = git("status", "--porcelain=v1", "--untracked-files=normal").length > 0;
  const expectedSha256 = createHash("sha256").update(await readFile(join(root, goldenCsv))).digest("hex");
  const fixture = mode === "fixture";
  const provenanceStatus = fixture ? "not_used" : "unavailable";
  const report = {
    schemaVersion: 1,
    startedAt: start,
    mode,
    fault: flipPa ? "flip_pa" : null,
    source: { commitSha, workingTree: dirty ? "dirty" : "clean" },
    csv: { fixture: goldenCsv, expectedSha256, downloadedSha256: null, exactMatch: null },
    provenance: {
      configured: await configuredPins(),
      observed: {
        model: { status: provenanceStatus, sha256: null },
        images: { status: provenanceStatus, digests: [] },
      },
    },
    result: { status: "blocked", reason: "live_adapter_and_observed_provenance_unavailable" },
  };

  if (fixture) {
    try {
      const outcome = await runFixture(expectedSha256, flipPa);
      report.csv.downloadedSha256 = outcome.downloadedCsvSha256;
      report.csv.exactMatch = outcome.exactMatch;
      report.result = outcome.result;
    } catch (error) {
      console.error(error.message);
      report.result = { status: "failed", reason: "runner_error" };
    }
  }

  if (!fixture) {
    try {
      await runDeployment({ values, report, root, web, artifacts, goldenSha256: expectedSha256 });
    } catch (error) {
      console.error(error.message);
      report.result = { status: "failed", reason: "runner_error" };
    }
  }

  await writeReport(path, report);
  const label = report.target?.kind === "stand_in" ? " (STAND-IN, not deployment evidence)" : "";
  console.log(`Acceptance ${report.result.status}${label}: ${path}`);
  if (report.result.reason) console.error([report.result.reason, ...(report.result.workloads ?? [])].join(" "));
  if (report.recognition && report.recognition.status !== "proven" && report.result.status !== "blocked") {
    console.error(`Recognition not proven: ${report.recognition.reason}`);
  }
  process.exitCode = { passed: 0, failed: 1 }[report.result.status] ?? (fixture ? 1 : 2);
}

if (import.meta.main) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 2;
  });
}
