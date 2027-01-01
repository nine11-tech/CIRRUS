import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { chmod, mkdtemp, readFile, readdir, rm, stat, symlink, writeFile } from "node:fs/promises";
import { createServer as createHttpsServer } from "node:https";
import { connect as connectTcp, createServer as createTcpServer } from "node:net";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";
import { configuredPins, summarizeDeployment, summarizeFixture, validateProvenance, validateReviewPlan } from "./run-acceptance.mjs";
import { IMAGE_PINS, RUNNER_WORKLOADS, preflight, redact, runBrowser, runDeployment } from "./deployment-acceptance.mjs";

const cli = fileURLToPath(new URL("./run-acceptance.mjs", import.meta.url));
const golden = fileURLToPath(new URL("../../../tests/fixtures/attendance/expected-reviewed.csv", import.meta.url));
const trackedPackage = fileURLToPath(new URL("../package.json", import.meta.url));

function runAcceptance(args, env = {}) {
  return spawnSync(process.execPath, [cli, ...args], {
    encoding: "utf8",
    env: { ...process.env, ...env },
  });
}

async function withDirectory(action) {
  const directory = await mkdtemp(join(tmpdir(), "cirrus-acceptance-test-"));
  try {
    await action(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}
// These two strings stand in for CSV digests in reporter unit tests only.
const expected = "a".repeat(64);
const different = "b".repeat(64);

function fixtureReport({ digest = expected, status = "passed", outcome = "expected" } = {}) {
  return {
    suites: [{ specs: [{
      title: "Photo through CSV",
      tags: ["s04-07"],
      tests: [{
        status: outcome,
        results: [{ status, annotations: [{ type: "downloaded-csv-sha256", description: digest }] }],
      }],
    }] }],
    errors: [],
    stats: { expected: 1, unexpected: 0, skipped: 0, flaky: 0 },
  };
}

test("requires a passing journey and the downloaded CSV checksum", () => {
  const summary = summarizeFixture(fixtureReport(), 0, expected);
  assert.equal(summary.result.status, "passed");
  assert.equal(summary.downloadedCsvSha256, expected);
  assert.equal(summary.exactMatch, true);
});

test("does not report a mismatched CSV as passed even with a successful child exit", () => {
  const summary = summarizeFixture(fixtureReport({ digest: different }), 0, expected);
  assert.equal(summary.result.status, "failed");
  assert.equal(summary.result.reason, "csv_mismatch");
  assert.equal(summary.exactMatch, false);
});

test("fails closed on missing or invalid CSV evidence, failed exits, and skipped or empty suites", () => {
  const inputs = [
    [fixtureReport({ digest: "" }), 0],
    [fixtureReport(), 1],
    [fixtureReport({ status: "skipped", outcome: "skipped" }), 0],
    [{ ...fixtureReport(), suites: [] }, 0],
  ];
  for (const [report, exitCode] of inputs) {
    assert.equal(summarizeFixture(report, exitCode, expected).result.status, "failed");
  }
});

test("rejects missing or inconsistent Playwright counters for a passing scenario", () => {
  const report = fixtureReport();
  const counters = [
    undefined,
    { ...report.stats, expected: 0 },
    { ...report.stats, expected: 2 },
    { ...report.stats, expected: "1" },
    { ...report.stats, unexpected: 1 },
    { ...report.stats, skipped: 1 },
    { ...report.stats, flaky: 1 },
  ];
  for (const stats of counters) {
    const summary = summarizeFixture({ ...report, stats }, 0, expected);
    assert.equal(summary.result.status, "failed", JSON.stringify(stats));
  }
});

for (const { name, flip, digest, childExit, reason, match } of [
  { name: "a pass removes scratch", flip: false, childExit: 0, reason: null, match: true },
  { name: "a detected flip keeps diagnostics", flip: true, digest: different, childExit: 1,
    reason: "csv_mismatch", match: false },
  { name: "a broken flip run also exits 1 without proving detection", flip: true, digest: "", childExit: 1,
    reason: "fixture_check_failed", match: null },
  { name: "an ineffective flip keeps diagnostics even when Playwright passes", flip: true, childExit: 0,
    reason: "fault_injection_ineffective", match: true },
]) {
  test(name, async () => {
    await withDirectory(async (directory) => {
      const hash = createHash("sha256").update(await readFile(golden)).digest("hex");
      const fixture = fixtureReport({ digest: digest ?? hash });
      const npmStub = join(directory, "npm-stub.cjs");
      await writeFile(npmStub, `
        const fs = require("node:fs");
        const { join } = require("node:path");
        const output = process.argv[process.argv.indexOf("--output") + 1];
        fs.writeFileSync(join(__dirname, "output"), output);
        fs.mkdirSync(output, { recursive: true });
        fs.writeFileSync(join(output, "trace.zip"), "trace");
        fs.writeFileSync(join(output, "screenshot.png"), "screenshot");
        fs.writeFileSync(process.env.PLAYWRIGHT_JSON_OUTPUT_FILE, ${JSON.stringify(JSON.stringify(fixture))});
        process.exitCode = ${childExit};
      `);
      const path = join(directory, "report.json");
      const args = flip ? ["--flip-pa"] : [];
      const run = runAcceptance([...args, "--report", path], { npm_execpath: npmStub });
      const output = await readFile(join(directory, "output"), "utf8");
      const scratch = dirname(output);
      const artifacts = fileURLToPath(new URL("../../../.local/acceptance", import.meta.url));
      assert.equal(dirname(scratch), artifacts);
      assert.match(scratch, /playwright-[a-zA-Z0-9]+$/);
      try {
        assert.equal(run.status, reason ? 1 : 0, run.stderr);
        const report = JSON.parse(await readFile(path, "utf8"));
        assert.equal(report.schemaVersion, 1);
        assert.equal(report.fault, flip ? "flip_pa" : null);
        assert.equal(report.result.status, reason ? "failed" : "passed");
        assert.equal(report.result.reason, reason);
        assert.equal(report.result.playwrightExitCode, childExit);
        assert.equal(report.csv.exactMatch, match);
        assert.equal(report.csv.expectedSha256, hash);
        assert.equal(report.csv.downloadedSha256, match === null ? null : digest ?? hash);
        if (reason === "csv_mismatch") assert.notEqual(report.csv.downloadedSha256, hash);
        if (reason) {
          assert.ok(run.stderr.includes(scratch));
          assert.equal(await readFile(join(output, "trace.zip"), "utf8"), "trace");
          assert.equal(await readFile(join(output, "screenshot.png"), "utf8"), "screenshot");
        } else {
          await assert.rejects(stat(scratch), { code: "ENOENT" });
        }
      } finally {
        await rm(scratch, { recursive: true, force: true });
      }
    });
  });
}

test("a manifest preflight failure invalidates an earlier successful report", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "previous.json");
    await writeFile(path, JSON.stringify({
      schemaVersion: 1,
      source: { commitSha: "a".repeat(40) },
      mode: "fixture",
      csv: { fixture: "tests/fixtures/attendance/expected-reviewed.csv" },
      result: { status: "passed" },
    }));
    // The stub reads its input first: otherwise the runner can get EPIPE before it sees the exit code.
    await writeFile(join(directory, "python3"), "#!/bin/sh\ncat >/dev/null\nexit 31\n", { mode: 0o700 });

    const run = runAcceptance(["--report", path], { PATH: directory + delimiter + process.env.PATH });
    assert.equal(run.status, 2, run.stderr);
    assert.match(run.stderr, /Command failed: python3/);
    await assert.rejects(readFile(path), { code: "ENOENT" });
  });
});

test("refuses tracked report destinations directly and through a symlinked parent", async () => {
  await withDirectory(async (directory) => {
    const sourceBefore = await readFile(trackedPackage);
    await symlink(fileURLToPath(new URL("../", import.meta.url)), join(directory, "alias"), "dir");

    for (const path of [trackedPackage, join(directory, "alias", "package.json")]) {
      const run = runAcceptance(["--mode", "deployment", "--report", path]);
      assert.equal(run.status, 2, run.stderr);
      assert.match(run.stderr, /tracked file or directory/);
      assert.deepEqual(await readFile(trackedPackage), sourceBefore);
    }
  });
});

test("refuses to replace an unrelated file beside generated reports", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "unrelated.json");
    const contents = '{"keep":true}';
    await writeFile(path, contents);
    const run = runAcceptance(["--mode", "deployment", "--report", path]);
    assert.equal(run.status, 2, run.stderr);
    assert.match(run.stderr, /Refusing to replace/);
    assert.equal(await readFile(path, "utf8"), contents);
  });
});

test("rejects fault injection in deployment mode", async () => {
  await withDirectory(async (directory) => {
    const run = runAcceptance(["--mode", "deployment", "--flip-pa", "--report", join(directory, "invalid.json")]);
    assert.equal(run.status, 2, run.stderr);
    assert.match(run.stderr, /only in fixture mode/);
  });
});

// ---- Deployment mode (S04-07 live runner). No test here starts a browser or reaches a non-loopback host. ----

const repository = fileURLToPath(new URL("../../../", import.meta.url));
const lock = JSON.parse(await readFile(new URL("../../../services/recognition/experiments/models.lock.json", import.meta.url), "utf8"));
const lockModels = lock.models.filter(({ id }) => lock.selected.includes(id)).map(({ id, sha256 }) => ({ id, sha256 }));
const headSha = spawnSync("git", ["rev-parse", "HEAD"], { cwd: repository, encoding: "utf8" }).stdout.trim();
const checklist = JSON.parse(await readFile(new URL("../../../config/release-checklist.json", import.meta.url), "utf8"));
const workloads = [...checklist.required_image_workloads, ...RUNNER_WORKLOADS];
// The checkout's real pins, with a made-up digest for each image that is not built yet.
const digestOf = (text) => `sha256:${createHash("sha256").update(text).digest("hex")}`;
const pins = (await configuredPins()).images.entries;
const syntheticPins = pins.map((entry) => entry.id.startsWith("cirrus-")
  ? { ...entry, current: `registry.invalid/${entry.id}:synthetic@${digestOf(entry.id)}` } : entry);
const pinOf = (workload) => syntheticPins.find(({ id }) => id === IMAGE_PINS[workload]).current;
// The image in the pod spec: the pin itself, but k3s deploys the gateway from its own mirror and by tag.
const gatewayReference = "rancher/mirrored-library-traefik:3.7.15";
const referenceOf = (workload) => workload === "gateway" ? gatewayReference : pinOf(workload);
// Synthetic test-only provenance. Its digests are made up and never describe a running image.
function provenanceDocument(overrides = {}) {
  return {
    schemaVersion: 1,
    kind: "cirrus.runtime-provenance",
    collectedAt: new Date(Date.now() - 60_000).toISOString(),
    runId: "synthetic-run-a",
    installationId: "synthetic-install-a",
    commitSha: headSha,
    models: lockModels.map(({ id, sha256 }) => ({ id, sha256 })),
    images: workloads.map((workload) => {
      const [name, digest] = pinOf(workload).split("@");
      return { workload, reference: referenceOf(workload), image: `${name}@${digest}`, digest, platform: "linux/amd64" };
    }),
    ...overrides,
  };
}
const configured = { models: { selected: lockModels }, images: { entries: syntheticPins } };
// The CLI reads the real versions.toml. Repeat each reference and digest that is pinned there, so that a CLI test gives the same
// result before and after the cirrus-* images are pinned. An image that is not pinned keeps its made-up digest.
function checkoutProvenance() {
  return provenanceDocument({ images: provenanceDocument().images.map((entry) => {
    const current = pins.find(({ id }) => id === IMAGE_PINS[entry.workload])?.current;
    const digest = /@(sha256:[a-f0-9]{64})$/.exec(current ?? "")?.[1];
    return digest ? { ...entry, reference: entry.workload === "gateway" ? gatewayReference : current,
      image: `registry.invalid/${entry.workload}@${digest}`, digest } : entry;
  }) });
}
const context = { requiredWorkloads: workloads };

test("provenance: a complete observed document is accepted and keeps observed values", () => {
  const outcome = validateProvenance(provenanceDocument(), configured, headSha, context);
  assert.equal(outcome.status, "ok", JSON.stringify(outcome));
  assert.deepEqual(outcome.observed.models.map(({ id }) => id).sort(), lock.selected.slice().sort());
  assert.equal(outcome.observed.images.length, workloads.length);
});

test("provenance: the eleven workloads are required and extra workloads are recorded", () => {
  assert.deepEqual(workloads, ["auth", "students", "recognition", "attendance", "notifications", "postgresql", "kafka",
    "gateway", "teacher-web", "recognition-api", "attendance-finalizer"]);
  for (const missing of workloads) {
    const images = provenanceDocument().images.filter(({ workload }) => workload !== missing);
    const outcome = validateProvenance(provenanceDocument({ images }), configured, headSha, context);
    assert.equal(outcome.status, "invalid", missing);
    assert.ok(outcome.problems.includes("provenance.images"));
  }
  const digest = `sha256:${"9".repeat(64)}`;
  const extra = { workload: "other", reference: "registry.invalid/cirrus/other:1",
    image: `registry.invalid/cirrus/other@${digest}`, digest, platform: "linux/arm64" };
  const outcome = validateProvenance(provenanceDocument({ images: [...provenanceDocument().images, extra] }), configured,
    headSha, context);
  assert.equal(outcome.status, "ok", JSON.stringify(outcome));
  assert.deepEqual(outcome.observed.images.find(({ workload }) => workload === "other"),
    { ...extra, required: false, matchesConfigured: null, referenceMatchesConfigured: null });
  assert.ok(outcome.observed.images.filter(({ required }) => required).length === workloads.length);
});

test("image pins: each workload is compared with its own key in versions.toml", () => {
  assert.deepEqual(IMAGE_PINS, {
    auth: "cirrus-auth",
    students: "cirrus-students",
    recognition: "cirrus-recognition",
    "recognition-api": "cirrus-recognition",
    attendance: "cirrus-attendance",
    "attendance-finalizer": "cirrus-attendance",
    notifications: "cirrus-notifications",
    "teacher-web": "cirrus-teacher-web",
    migrations: "cirrus-migrations",
    postgresql: "postgres",
    kafka: "kafka",
    gateway: "traefik",
  });
  const keys = pins.map(({ id }) => id);
  for (const key of Object.values(IMAGE_PINS)) assert.ok(keys.includes(key), key);
});

test("provenance: collectedAt in the future or older than 24 hours blocks", () => {
  const now = Date.parse("2027-01-04T18:00:00Z");
  const at = (collectedAt) => validateProvenance(provenanceDocument({ collectedAt }), configured, headSha,
    { ...context, now });
  assert.equal(at("2027-01-04T18:00:00Z").status, "ok");
  assert.equal(at("2027-01-03T18:00:00Z").status, "ok");
  for (const [collectedAt, problem] of [["2027-01-04T18:00:01Z", "provenance.collectedAt:future"],
    ["2027-01-03T17:59:59Z", "provenance.collectedAt:stale"], ["2026-12-01T00:00:00Z", "provenance.collectedAt:stale"]]) {
    const outcome = at(collectedAt);
    assert.equal(outcome.status, "invalid", collectedAt);
    assert.deepEqual(outcome.problems, [problem]);
  }
});

test("provenance: missing or malformed fields block instead of passing", () => {
  const cases = [
    null,
    provenanceDocument({ schemaVersion: 2 }),
    provenanceDocument({ kind: "something-else" }),
    provenanceDocument({ commitSha: "abc" }),
    provenanceDocument({ collectedAt: "yesterday" }),
    provenanceDocument({ runId: "" }),
    provenanceDocument({ models: [] }),
    provenanceDocument({ models: lockModels.slice(1) }),
    provenanceDocument({ models: [...lockModels, { id: "extra", sha256: "c".repeat(64) }] }),
    provenanceDocument({ images: provenanceDocument().images.filter(({ workload }) => workload !== "notifications") }),
    provenanceDocument({ images: provenanceDocument().images.map((entry) => ({ ...entry, digest: "latest" })) }),
    provenanceDocument({ images: provenanceDocument().images.map((entry) => ({ ...entry, platform: undefined })) }),
    provenanceDocument({ images: [...provenanceDocument().images, provenanceDocument().images[0]] }),
  ];
  for (const document of cases) {
    const outcome = validateProvenance(document, configured, headSha, context);
    assert.equal(outcome.status, "invalid", JSON.stringify(document)?.slice(0, 120));
    assert.ok(outcome.problems.length > 0);
  }
});

const withImage = (workload, change) => provenanceDocument({ images: provenanceDocument().images.map((entry) =>
  entry.workload === workload ? { ...entry, ...change } : entry) });

test("provenance: an image reference must name its repository and end with its own digest", () => {
  const { image: good, digest } = provenanceDocument().images[0];
  const repository = good.split("@")[0];
  assert.equal(validateProvenance(withImage("auth", { image: good }), configured, headSha, context).status, "ok");
  for (const image of [repository, `${repository}:1`, digest, `@${digest}`, `${repository}${digest}`,
    `${repository}@sha256:${"d".repeat(64)}`, `${good}0`, `${good} `, ` ${good}`, `a@${good}`, "", undefined, 1]) {
    const outcome = validateProvenance(withImage("auth", { image }), configured, headSha, context);
    assert.deepEqual([outcome.status, outcome.problems], ["invalid", ["provenance.images"]], String(image));
  }
});

test("provenance: a malformed digest alone blocks", () => {
  const digest = pinOf("auth").split("@")[1];
  for (const bad of [digest.toUpperCase().replace("SHA256", "sha256"), digest.slice(0, -1), `${digest}0`, digest.slice(7)]) {
    const outcome = validateProvenance(withImage("auth", { image: `registry.invalid/auth@${bad}`, digest: bad }), configured,
      headSha, context);
    assert.deepEqual([outcome.status, outcome.problems], ["invalid", ["provenance.images"]], bad);
  }
});

test("provenance: each observed image digest must equal its pin, also for workloads that share an image", () => {
  const digest = digestOf("another image");
  for (const workload of workloads) {
    const outcome = validateProvenance(withImage(workload, { image: `registry.invalid/other@${digest}`, digest }),
      configured, headSha, context);
    assert.deepEqual([outcome.status, outcome.reason, outcome.workloads], ["failed", "image_digest_mismatch", [workload]]);
    assert.equal(outcome.observed.images.find((entry) => entry.workload === workload).matchesConfigured, false);
  }
  const migrations = { workload: "migrations", reference: pinOf("migrations"), image: `registry.invalid/other@${digest}`,
    digest, platform: "linux/amd64" };
  assert.equal(validateProvenance(provenanceDocument({ images: [...provenanceDocument().images, migrations] }), configured,
    headSha, context).reason, "image_digest_mismatch");
});

const migrationsImage = (reference) => {
  const digest = pinOf("migrations").split("@")[1];
  return { workload: "migrations", reference, image: `registry.invalid/cirrus-migrations@${digest}`, digest,
    platform: "linux/amd64" };
};

test("provenance: each pod spec reference must equal its pin in repository, tag and digest", () => {
  const check = (document) => validateProvenance(document, configured, headSha, context);
  for (const workload of [...workloads.filter((name) => name !== "gateway"), "migrations"]) {
    const withReference = (reference) => workload === "migrations"
      ? provenanceDocument({ images: [...provenanceDocument().images, migrationsImage(reference)] })
      : withImage(workload, { reference });
    const good = pinOf(workload);
    const [name, digest] = good.split("@");
    const [repository, tag] = name.split(":");
    assert.equal(check(withReference(good)).status, "ok", workload);
    for (const reference of [`registry.invalid/other:${tag}@${digest}`, `docker.io/library/${good}`,
      `${repository}:other@${digest}`, `${repository}@${digest}`, name, `${name}@${digestOf("another image")}`,
      `${good} `, good.toUpperCase()]) {
      const outcome = check(withReference(reference));
      assert.deepEqual([outcome.status, outcome.reason, outcome.workloads],
        ["failed", "image_reference_mismatch", [workload]], reference);
      const observed = outcome.observed.images.find((entry) => entry.workload === workload);
      assert.deepEqual([observed.matchesConfigured, observed.referenceMatchesConfigured], [true, false]);
    }
  }
  // Two workloads of the same registry must not be swapped either.
  assert.equal(check(withImage("attendance", { reference: pinOf("students") })).reason, "image_reference_mismatch");
});

test("provenance: a missing pod spec reference fails, also for an extra workload", () => {
  for (const reference of [undefined, null, "", " ", 1, [pinOf("auth")]]) {
    const outcome = validateProvenance(withImage("auth", { reference }), configured, headSha, context);
    assert.deepEqual([outcome.status, outcome.reason, outcome.workloads], ["failed", "image_reference_missing", ["auth"]]);
  }
  const digest = digestOf("other");
  for (const extra of [migrationsImage(undefined),
    { workload: "other", image: `registry.invalid/other@${digest}`, digest, platform: "linux/amd64" }]) {
    const outcome = validateProvenance(provenanceDocument({ images: [...provenanceDocument().images, extra] }), configured,
      headSha, context);
    assert.deepEqual([outcome.reason, outcome.workloads], ["image_reference_missing", [extra.workload]]);
  }
});

test("provenance: a foreign repository in the imageID passes with the right digest and reference", () => {
  for (const workload of workloads) {
    const digest = pinOf(workload).split("@")[1];
    const outcome = validateProvenance(withImage(workload, { image: `docker.io/library/import-2026-12-27@${digest}` }),
      configured, headSha, context);
    assert.equal(outcome.status, "ok", workload);
  }
});

test("gateway: the pod spec must hold the exact k3s reference of versions.toml, and the digest of the traefik pin", () => {
  const traefik = pins.find(({ id }) => id === "traefik");
  assert.equal(traefik.k3sReference, gatewayReference);
  assert.deepEqual(pins.filter(({ k3sReference }) => k3sReference !== undefined).map(({ id }) => id), ["traefik"]);
  const check = (change, pinned = configured) => validateProvenance(withImage("gateway", change), pinned, headSha, context);
  assert.equal(check({}).status, "ok");
  for (const reference of [traefik.current, "traefik:v3.7.15", "rancher/mirrored-library-traefik:3.7.14",
    "rancher/mirrored-library-traefik", `docker.io/${gatewayReference}`, "registry.invalid/mirrored-library-traefik:3.7.15",
    `${gatewayReference}@${traefik.current.split("@")[1]}`]) {
    const outcome = check({ reference });
    assert.deepEqual([outcome.status, outcome.reason, outcome.workloads],
      ["failed", "image_reference_mismatch", ["gateway"]], reference);
  }
  assert.equal(check({ reference: undefined }).reason, "image_reference_missing");
  const digest = digestOf("another image");
  assert.equal(check({ image: `docker.io/rancher/mirrored-library-traefik@${digest}`, digest }).reason, "image_digest_mismatch");
  // No other workload may use the k3s reference, and a manifest without the key blocks instead of skipping the check.
  assert.equal(validateProvenance(withImage("auth", { reference: gatewayReference }), configured, headSha, context).reason,
    "image_reference_mismatch");
  const withoutKey = { ...configured, images: { entries: syntheticPins.map(({ k3sReference: _omitted, ...entry }) => entry) } };
  const outcome = check({}, withoutKey);
  assert.deepEqual([outcome.status, outcome.reason, outcome.workloads], ["blocked", "image_pin_missing", ["gateway"]]);
});

test("provenance: a pin that is missing, not built or a placeholder blocks", () => {
  const zero = `registry.invalid/cirrus-auth:0.0.0-placeholder@sha256:${"0".repeat(64)}`;
  const withPin = (current) => ({ ...configured, images: { entries: syntheticPins.map((entry) =>
    entry.id === "cirrus-auth" ? { ...entry, current } : entry) } });
  const absent = { ...configured, images: { entries: syntheticPins.filter(({ id }) => id !== "cirrus-auth") } };
  for (const pinned of [absent, ...["not built", "TBD", undefined, "registry.invalid/cirrus-auth:1", zero].map(withPin)]) {
    const outcome = validateProvenance(provenanceDocument(), pinned, headSha, context);
    assert.deepEqual([outcome.status, outcome.reason, outcome.workloads], ["blocked", "image_pin_missing", ["auth"]]);
  }
  // An observed all-zero digest does not make the placeholder a pin.
  assert.equal(validateProvenance(withImage("auth", { image: zero, digest: zero.split("@")[1] }), withPin(zero), headSha,
    context).status, "blocked");
});

test("provenance: a commit or model checksum that differs from the candidate fails the run", () => {
  const lastDigit = headSha.slice(0, -1) + (headSha.endsWith("0") ? "1" : "0");
  for (const commitSha of ["e".repeat(40), lastDigit]) {
    const commit = validateProvenance(provenanceDocument({ commitSha }), configured, headSha, context);
    assert.deepEqual([commit.status, commit.reason], ["failed", "provenance_commit_mismatch"], commitSha);
  }
  const models = lockModels.map((model, index) => index === 0 ? { ...model, sha256: "f".repeat(64) } : model);
  const model = validateProvenance(provenanceDocument({ models }), configured, headSha, context);
  assert.deepEqual([model.status, model.reason], ["failed", "model_checksum_mismatch"]);
  assert.equal(model.observed.models.find(({ sha256 }) => sha256 === "f".repeat(64)).matchesConfigured, false);
});

const reviewFixture = JSON.parse(await readFile(new URL("../../../tests/fixtures/attendance/review-decisions.json", import.meta.url), "utf8"));
function reviewPlan(overrides = {}) {
  return {
    module_id: "synthetic-module",
    reason: reviewFixture.reason,
    finalization_reason: "Synthetic teacher authorizes the reviewed roster for export",
    decisions: reviewFixture.decisions,
    resolutions: reviewFixture.resolutions,
    ...overrides,
  };
}

test("review plan: accepts the synthetic plan and rejects unusable ones", () => {
  assert.equal(validateReviewPlan(reviewPlan()).status, "ok");
  assert.equal(validateReviewPlan(reviewPlan({ default_resolution: { student_id: null, reason: "Excluded" } })).status, "ok");
  for (const plan of [
    null,
    reviewPlan({ module_id: "" }),
    reviewPlan({ decisions: [] }),
    reviewPlan({ decisions: [{ student_id: "SYN-001", status: "X", reason: "r" }] }),
    reviewPlan({ decisions: [...reviewFixture.decisions, reviewFixture.decisions[0]] }),
    reviewPlan({ resolutions: [{ detection_id: "d", student_id: 3, reason: "r" }] }),
    reviewPlan({ default_resolution: { student_id: null } }),
    reviewPlan({ finalization_reason: undefined }),
  ]) {
    assert.equal(validateReviewPlan(plan).status, "invalid", JSON.stringify(plan)?.slice(0, 80));
  }
});

const stageNames = ["sign_in", "roster", "session", "upload", "recognition", "review", "submit_review", "finalize",
  "download", "sign_out"];
function deploymentRun({ exitCode = 0, stages, bytes = Buffer.from("a,b\n"), expectedBytes = Buffer.from("a,b\n"),
  stats = { expected: 1, unexpected: 0, skipped: 0, flaky: 0 }, loginStatus = 201, recognition } = {}) {
  return {
    exitCode,
    report: { suites: [{ specs: [{ title: "deployment teacher path", tags: ["s04-07-deployment"],
      tests: [{ status: exitCode === 0 ? "expected" : "unexpected", results: [{ status: exitCode === 0 ? "passed" : "failed" }] }] }] }],
    errors: [], stats },
    outcome: { stages: stages ?? stageNames.map((stage) => ({ stage, status: "pass" })), loginStatus, recognition },
    downloaded: bytes,
    expected: expectedBytes,
  };
}

test("deployment summary: passes only with every stage, one Playwright pass and identical bytes", () => {
  const summary = summarizeDeployment(deploymentRun());
  assert.equal(summary.result.status, "passed");
  assert.equal(summary.exactMatch, true);
  assert.equal(summary.checks.length, stageNames.length);
});

test("deployment summary: a different CSV fails even when the browser run passed", () => {
  const summary = summarizeDeployment(deploymentRun({ bytes: Buffer.from("a,b\r\n") }));
  assert.deepEqual([summary.result.status, summary.result.reason, summary.exactMatch], ["failed", "csv_mismatch", false]);
  assert.notEqual(summary.downloadedSha256, null);
});

test("deployment summary: refused sign-in, missing stages, missing bytes and bad counters fail", () => {
  const blockedAfterLogin = stageNames.map((stage, index) => ({ stage, status: index === 0 ? "fail" : "blocked" }));
  const refused = summarizeDeployment(deploymentRun({ exitCode: 1, stages: blockedAfterLogin, bytes: null, loginStatus: 401 }));
  assert.deepEqual([refused.result.status, refused.result.reason], ["failed", "login_refused"]);
  const demo = summarizeDeployment(deploymentRun({ exitCode: 1, bytes: null,
    stages: [{ stage: "sign_in", status: "fail", reason: "demo_build_detected" }] }));
  assert.equal(demo.result.reason, "demo_build_detected");
  for (const run of [
    deploymentRun({ stages: stageNames.slice(0, -1).map((stage) => ({ stage, status: "pass" })) }),
    deploymentRun({ bytes: null }),
    deploymentRun({ stats: { expected: 1, unexpected: 0, skipped: 1, flaky: 0 } }),
    deploymentRun({ exitCode: 1 }),
    { ...deploymentRun(), outcome: null },
  ]) {
    assert.equal(summarizeDeployment(run).result.status, "failed");
  }
});

function openssl(args, cwd) {
  const run = spawnSync("openssl", args, { cwd, encoding: "utf8" });
  if (run.status !== 0) throw new Error(`openssl ${args[0]} failed: ${run.stderr}`);
}

// A throwaway CA and a 127.0.0.1 leaf for local TLS tests only. dnsName adds a synthetic host name to the leaf.
function makeCa(directory, name, dnsName) {
  openssl(["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
    "-subj", `/CN=${name}`, "-keyout", `${name}.key`, "-out", `${name}.pem`], directory);
  openssl(["req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=127.0.0.1",
    "-keyout", `${name}-leaf.key`, "-out", `${name}-leaf.csr`], directory);
  writeFileSync(join(directory, `${name}-ext.cnf`), `subjectAltName=IP:127.0.0.1${dnsName ? `,DNS:${dnsName}` : ""}\n`);
  openssl(["x509", "-req", "-in", `${name}-leaf.csr`, "-CA", `${name}.pem`, "-CAkey", `${name}.key`, "-CAcreateserial",
    "-days", "1", "-extfile", `${name}-ext.cnf`, "-out", `${name}-leaf.pem`], directory);
  return { ca: join(directory, `${name}.pem`), cert: join(directory, `${name}-leaf.pem`), key: join(directory, `${name}-leaf.key`) };
}

const syntheticPassword = "synthetic-password-never-logged-7d1e";

async function deploymentInputs(directory, { provenance = provenanceDocument(), withoutProvenance = false,
  credentialMode = 0o600, ca } = {}) {
  const credentials = join(directory, "credentials.json");
  await writeFile(credentials, JSON.stringify({ username: "synthetic-teacher", password: syntheticPassword,
    project_id: "synthetic-project" }));
  await chmod(credentials, credentialMode);
  const roster = join(directory, "roster.json");
  await writeFile(roster, JSON.stringify(reviewPlan()));
  const photo = join(directory, "photo.png");
  await writeFile(photo, Buffer.concat([Buffer.from("\x89PNG\r\n\x1a\n", "latin1"), Buffer.alloc(16)]));
  const expectedCsv = join(directory, "expected.csv");
  await writeFile(expectedCsv, await readFile(golden));
  const provenancePath = join(directory, "provenance.json");
  if (!withoutProvenance) await writeFile(provenancePath, JSON.stringify(provenance));
  return [
    "--ca", ca ?? makeCa(directory, "input-ca").ca, "--credentials", credentials, "--roster", roster, "--photo", photo,
    "--expected-csv", expectedCsv, ...(withoutProvenance ? [] : ["--provenance", provenancePath]),
  ];
}

async function closedPort() {
  const server = createTcpServer();
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const { port } = server.address();
  await new Promise((done) => server.close(done));
  return port;
}

function runAcceptanceAsync(args) {
  return new Promise((done, fail) => {
    const child = spawn(process.execPath, [cli, ...args], { env: process.env });
    let stdout = "", stderr = "";
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.on("error", fail);
    child.on("close", (status) => done({ status, stdout, stderr }));
  });
}

async function readReport(path) {
  return JSON.parse(await readFile(path, "utf8"));
}

test("deployment: no inputs blocks with every missing input named and no observed values", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "blocked.json");
    const run = runAcceptance(["--mode", "deployment", "--report", path], {
      CIRRUS_ACCEPTANCE_FLIP_PA: "1",
      npm_execpath: join(directory, "missing-npm"),
    });
    assert.equal(run.status, 2, run.stderr);
    const report = await readReport(path);
    assert.equal(report.schemaVersion, 1);
    assert.equal(report.mode, "deployment");
    assert.match(report.source.commitSha, /^[a-f0-9]{40}$/);
    assert.equal(report.csv.fixture, "tests/fixtures/attendance/expected-reviewed.csv");
    assert.deepEqual([report.result.status, report.result.reason], ["blocked", "deployment_input_missing"]);
    assert.deepEqual(report.result.missing.sort(),
      ["base-url", "ca", "credentials", "expected-csv", "photo", "provenance", "roster"]);
    assert.deepEqual(report.checks, []);
    assert.equal(report.csv.downloadedSha256, null);
    assert.equal(report.provenance.observed.model.status, "unavailable");
    assert.deepEqual(report.provenance.observed.model.files, []);
    assert.deepEqual(report.provenance.observed.images, { status: "unavailable", digests: [] });
    assert.equal(report.provenance.observed.commitSha, null);
    assert.ok(report.provenance.configured.models.selected.length > 0);
  });
});

test("deployment: missing provenance blocks before any network use even with every other input", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "report.json");
    const port = await closedPort();
    const inputs = await deploymentInputs(directory, { withoutProvenance: true });
    const run = runAcceptance(["--mode", "deployment", "--base-url", `https://127.0.0.1:${port}`, ...inputs, "--report", path]);
    assert.equal(run.status, 2, run.stderr);
    const report = await readReport(path);
    assert.deepEqual([report.result.status, report.result.reason, report.result.missing],
      ["blocked", "deployment_input_missing", ["provenance"]]);
    assert.equal(report.provenance.observed.model.status, "unavailable");
    assert.equal(report.provenance.observed.model.sha256, null);
    assert.deepEqual(report.checks, []);
  });
});

test("deployment: invalid inputs block (HTTP URL, URL credentials, credentials in Git or readable by others)", async () => {
  await withDirectory(async (directory) => {
    const inputs = await deploymentInputs(directory);
    // Synthetic userinfo, assembled here so the input is a URL carrying credentials.
    const withUserinfo = Object.assign(new URL("https://127.0.0.1:1"), { username: "user", password: "secret" }).href;
    for (const [url, extra] of [
      ["http://127.0.0.1:1", []],
      [withUserinfo, []],
      ["https://127.0.0.1:1/teacher", []],
    ]) {
      const path = join(directory, "invalid.json");
      const run = runAcceptance(["--mode", "deployment", "--base-url", url, ...inputs, ...extra, "--report", path]);
      assert.equal(run.status, 2, run.stderr);
      const report = await readReport(path);
      assert.deepEqual([report.result.status, report.result.reason], ["blocked", "deployment_input_invalid"]);
      assert.ok(report.result.problems.includes("base-url"), JSON.stringify(report.result));
      assert.ok(!JSON.stringify(report).includes("secret"));
    }
  });
  await withDirectory(async (directory) => {
    const path = join(directory, "readable.json");
    const inputs = await deploymentInputs(directory, { credentialMode: 0o644 });
    const run = runAcceptance(["--mode", "deployment", "--base-url", "https://127.0.0.1:1", ...inputs, "--report", path]);
    assert.equal(run.status, 2, run.stderr);
    assert.deepEqual((await readReport(path)).result.problems, ["credentials"]);
  });
  await withDirectory(async (directory) => {
    const path = join(directory, "symlink.json");
    const inputs = await deploymentInputs(directory);
    const link = join(directory, "credentials-link.json");
    await symlink(inputs[inputs.indexOf("--credentials") + 1], link);
    inputs[inputs.indexOf("--credentials") + 1] = link;
    const run = runAcceptance(["--mode", "deployment", "--base-url", "https://127.0.0.1:1", ...inputs, "--report", path]);
    assert.equal(run.status, 2, run.stderr);
    assert.deepEqual((await readReport(path)).result.problems, ["credentials"]);
  });
  const inside = join(repository, ".local", "acceptance", `credentials-test-${process.pid}.json`);
  await withDirectory(async (directory) => {
    const inputs = await deploymentInputs(directory);
    await writeFile(inside, await readFile(inputs[inputs.indexOf("--credentials") + 1]));
    await chmod(inside, 0o600);
    inputs[inputs.indexOf("--credentials") + 1] = inside;
    const path = join(directory, "in-git.json");
    try {
      const run = runAcceptance(["--mode", "deployment", "--base-url", "https://127.0.0.1:1", ...inputs, "--report", path]);
      assert.equal(run.status, 2, run.stderr);
      assert.deepEqual((await readReport(path)).result.problems, ["credentials"]);
    } finally {
      await rm(inside, { force: true });
    }
  });
});

test("deployment: a model checksum mismatch fails before contacting the service", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "model.json");
    const models = lockModels.map((model, index) => index === 0 ? { ...model, sha256: "f".repeat(64) } : model);
    const inputs = await deploymentInputs(directory, { provenance: provenanceDocument({ models }) });
    const run = runAcceptance(["--mode", "deployment", "--base-url", `https://127.0.0.1:${await closedPort()}`, ...inputs,
      "--report", path]);
    assert.equal(run.status, 1, run.stderr);
    const report = await readReport(path);
    assert.deepEqual([report.result.status, report.result.reason], ["failed", "model_checksum_mismatch"]);
    assert.deepEqual(report.checks, []);
  });
});

test("deployment: an unreachable service blocks, is labelled stand-in on loopback and leaks no secret", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "unreachable.json");
    const inputs = await deploymentInputs(directory, { provenance: checkoutProvenance() });
    const run = runAcceptance(["--mode", "deployment", "--base-url", `https://127.0.0.1:${await closedPort()}`, ...inputs,
      "--report", path]);
    assert.equal(run.status, 2, run.stderr);
    const text = await readFile(path, "utf8");
    const report = JSON.parse(text);
    assert.deepEqual([report.result.status, report.result.reason], ["blocked", "service_unreachable"]);
    assert.deepEqual(report.target, { kind: "stand_in", deploymentEvidence: false, origin: report.target.origin,
      address: null });
    assert.equal(report.provenance.observed.model.status, "stand_in");
    assert.deepEqual(report.checks, []);
    for (const output of [text, run.stdout, run.stderr]) {
      assert.ok(!output.includes(syntheticPassword));
      assert.ok(!output.includes("synthetic-project"));
    }
  });
});

test("deployment: a server certificate from another CA fails TLS verification", async () => {
  await withDirectory(async (directory) => {
    const served = makeCa(directory, "served-ca");
    const trusted = makeCa(directory, "trusted-ca");
    const server = createHttpsServer({ cert: await readFile(served.cert), key: await readFile(served.key) },
      (_request, response) => response.end("<!doctype html>"));
    await new Promise((done) => server.listen(0, "127.0.0.1", done));
    try {
      const path = join(directory, "tls.json");
      const inputs = await deploymentInputs(directory, { ca: trusted.ca, provenance: checkoutProvenance() });
      const run = await runAcceptanceAsync(["--mode", "deployment", "--base-url", `https://127.0.0.1:${server.address().port}`,
        ...inputs, "--report", path]);
      assert.equal(run.status, 1, run.stderr);
      const report = await readReport(path);
      assert.deepEqual([report.result.status, report.result.reason], ["failed", "tls_verification_failed"]);
      assert.deepEqual(report.checks, []);
    } finally {
      server.close();
    }
  });
});

test("TLS: the handshake and the page request each verify the certificate on their own", async () => {
  await withDirectory(async (directory) => {
    const good = makeCa(directory, "good-ca");
    const bad = makeCa(directory, "bad-ca");
    const requests = [];
    const servers = [];
    const listen = async (server) => {
      await new Promise((done) => server.listen(0, "127.0.0.1", done));
      servers.push(server);
      return server.address().port;
    };
    const https = async (name, { cert, key }) => listen(createHttpsServer({ cert: await readFile(cert),
      key: await readFile(key) }, (request, response) => {
      requests.push([name, request.socket.servername]);
      response.writeHead(200, { "content-type": "text/html" }).end("<!doctype html>");
    }));
    const ports = { good: await https("good", good), bad: await https("bad", bad) };
    // Sends the first connection to the first server and the second one to the second server.
    const visit = async (...order) => {
      let connections = 0;
      requests.length = 0;
      const port = await listen(createTcpServer((socket) => {
        const target = connectTcp(ports[order[Math.min(connections, order.length - 1)]], "127.0.0.1");
        connections += 1;
        for (const [from, to] of [[socket, target], [target, socket]]) from.on("error", () => to.destroy()).pipe(to);
      }));
      const outcome = await preflight(new URL(`https://127.0.0.1:${port}`), await readFile(good.ca, "utf8"));
      return { outcome, connections, requests: [...requests] };
    };
    try {
      // No server name is sent for an IP address.
      assert.deepEqual(await visit("good", "good"),
        { outcome: { address: "127.0.0.1" }, connections: 2, requests: [["good", false]] });
      const refused = { reason: "tls_verification_failed" };
      assert.deepEqual(await visit("bad", "good"), { outcome: refused, connections: 1, requests: [] });
      assert.deepEqual(await visit("good", "bad"), { outcome: refused, connections: 2, requests: [] });
    } finally {
      for (const server of servers) server.close();
    }
  });
});

// The gateway CA's shape (S03-17): it may sign one address and no DNS name. The leaf is always for 127.0.0.1.
function makeIpOnlyCa(directory, name, address) {
  openssl(["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
    "-subj", `/CN=${name}`, "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
    "-addext", "extendedKeyUsage=serverAuth", "-addext", `nameConstraints=critical,permitted;IP:${address}/255.255.255.255,`
      + "permitted;DNS:invalid,excluded;DNS:invalid", "-keyout", `${name}.key`, "-out", `${name}.pem`], directory);
  openssl(["req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=gateway",
    "-keyout", `${name}-leaf.key`, "-out", `${name}-leaf.csr`], directory);
  writeFileSync(join(directory, `${name}-ext.cnf`), `extendedKeyUsage=serverAuth\nsubjectAltName=IP:${address}\n`);
  openssl(["x509", "-req", "-in", `${name}-leaf.csr`, "-CA", `${name}.pem`, "-CAkey", `${name}.key`, "-CAcreateserial",
    "-days", "1", "-extfile", `${name}-ext.cnf`, "-out", `${name}-leaf.pem`], directory);
  return { ca: join(directory, `${name}.pem`), cert: join(directory, `${name}-leaf.pem`), key: join(directory, `${name}-leaf.key`) };
}

const certutilMissing = spawnSync(process.env.CIRRUS_CERTUTIL_PATH || "certutil", ["-H"]).error !== undefined;
const chromiumMissing = !existsSync(process.env.CIRRUS_CHROMIUM_PATH || chromium.executablePath());
const tlsToolsMissing = [certutilMissing && "certutil is not installed", chromiumMissing && "Chromium is not installed"]
  .filter(Boolean);
// CI sets CIRRUS_ACCEPTANCE_REQUIRE_TLS_TOOLS=1: there the TLS test never skips, so a missing tool fails the run.
const tlsToolsRequired = process.env.CIRRUS_ACCEPTANCE_REQUIRE_TLS_TOOLS === "1";
const tlsSkip = ({ required, missing }) => (!required && missing.length > 0 ? missing.join("; ") : false);

test("TLS: where CIRRUS_ACCEPTANCE_REQUIRE_TLS_TOOLS=1, a missing certutil or Chromium fails instead of skipping", () => {
  assert.equal(tlsSkip({ required: false, missing: ["certutil is not installed"] }), "certutil is not installed");
  assert.equal(tlsSkip({ required: true, missing: ["certutil is not installed", "Chromium is not installed"] }), false);
  assert.equal(tlsSkip({ required: false, missing: [] }), false);
  if (tlsToolsRequired) assert.deepEqual(tlsToolsMissing, [], "CI must provide certutil and Chromium to the runner tests");
});

test("TLS: Node and Chromium each verify an IP-only CA, and refuse a wrong CA and a wrong address", {
  skip: tlsSkip({ required: tlsToolsRequired, missing: tlsToolsMissing }),
}, async () => {
  await withDirectory(async (directory) => {
    const gateway = makeIpOnlyCa(directory, "gateway-ca", "127.0.0.1");
    const otherCa = makeIpOnlyCa(directory, "other-ca", "127.0.0.1");
    const otherAddress = makeIpOnlyCa(directory, "other-address", "127.0.0.2");
    for (const { name, served, trusted, accepted } of [
      { name: "right CA", served: gateway, trusted: gateway, accepted: true },
      { name: "wrong CA", served: gateway, trusted: otherCa, accepted: false },
      { name: "wrong address", served: otherAddress, trusted: otherAddress, accepted: false },
    ]) {
      // The demo sign-in form ends the browser run early, but only once the page was really loaded.
      let requests = 0;
      const server = createHttpsServer({ cert: await readFile(served.cert), key: await readFile(served.key) },
        (_request, response) => {
          requests += 1;
          response.writeHead(200, { "content-type": "text/html" })
            .end("<!doctype html><h1>Teacher sign-in</h1><label>Teacher identity <input></label>");
        });
      await new Promise((done) => server.listen(0, "127.0.0.1", done));
      try {
        const url = new URL(`https://127.0.0.1:${server.address().port}`);
        const ca = await readFile(trusted.ca, "utf8");
        const node = await preflight(url, ca);
        assert.deepEqual(node, accepted ? { address: "127.0.0.1" } : { reason: "tls_verification_failed" }, name);
        requests = 0;
        // Straight to the browser: Chromium must refuse on its own, without the preflight before it.
        const credentialsPath = join(directory, "credentials.json");
        await writeFile(credentialsPath, "{}");
        const browser = await runBrowser({ web: join(dirname(cli), ".."), artifacts: directory, address: "127.0.0.1",
          inputs: { url, ca, credentialsPath, plan: reviewPlan(), photo: { path: cli, type: "image/png" }, secrets: [],
            expected: Buffer.alloc(0) } });
        assert.deepEqual(browser.checks[0], { stage: "sign_in", status: "fail",
          ...(accepted ? { reason: "demo_build_detected" } : {}) }, name);
        assert.equal(requests > 0, accepted, `${name}: ${requests} requests reached the server`);
      } finally {
        server.close();
      }
    }
    assert.deepEqual((await readdir(directory, { recursive: true })).filter((path) => path.includes("nssdb")), []);
  });
});

test("TLS: without certutil the run is blocked and the message says what to install", async () => {
  await withDirectory(async (directory) => {
    const certutilPath = process.env.CIRRUS_CERTUTIL_PATH;
    process.env.CIRRUS_CERTUTIL_PATH = join(directory, "missing-certutil");
    try {
      await assert.rejects(runBrowser({ web: dirname(cli), artifacts: join(directory, "not-created-yet"),
        address: "127.0.0.1", cli: join(directory, "never-started.mjs"), inputs: { url: new URL("https://127.0.0.1"),
          ca: "", secrets: [], credentialsPath: "", plan: {}, photo: { path: "", type: "" }, expected: Buffer.alloc(0) } }),
      { message: /libnss3-tools/, blocked: "certutil_missing" });
      const report = deploymentReport();
      await runDeployment({ values: await deploymentValues(directory, "https://cirrus.example.invalid"), report,
        root: repository, web: dirname(cli), artifacts: directory, goldenSha256, probe: async () => ({ address: "192.0.2.10" }) });
      assert.deepEqual(report.result, { status: "blocked", reason: "certutil_missing" });
      assert.equal(report.target.deploymentEvidence, false);
    } finally {
      if (certutilPath === undefined) delete process.env.CIRRUS_CERTUTIL_PATH;
      else process.env.CIRRUS_CERTUTIL_PATH = certutilPath;
    }
  });
});

const goldenSha256 = createHash("sha256").update(await readFile(golden)).digest("hex");

// runDeployment with injected preflight and browser steps. No test below opens a browser or a non-loopback socket.
function deploymentReport(workingTree = "clean") {
  return {
    schemaVersion: 1, mode: "deployment", fault: null,
    source: { commitSha: headSha, workingTree },
    csv: { fixture: "tests/fixtures/attendance/expected-reviewed.csv", expectedSha256: null, downloadedSha256: null,
      exactMatch: null },
    provenance: { configured, observed: { model: { status: "unavailable", sha256: null },
      images: { status: "unavailable", digests: [] } } },
    result: { status: "blocked", reason: null },
  };
}

function passedBrowser(calls) {
  return async () => {
    calls.push("browser");
    return { downloadedSha256: null, exactMatch: true, checks: stageNames.map((stage) => ({ stage, status: "pass" })),
      result: { status: "passed", reason: null, playwrightExitCode: 0, counts: {} } };
  };
}

async function deploymentValues(directory, baseUrl, extra = {}, options = {}) {
  const args = await deploymentInputs(directory, options);
  const values = { "base-url": baseUrl, "stand-in": false, ...extra };
  for (let index = 0; index < args.length; index += 2) values[args[index].slice(2)] = args[index + 1];
  return values;
}

async function drive({ workingTree = "clean", address, hostname = "cirrus.example.invalid", standIn = false,
  expectedCsv, provenance, entries }) {
  return withDirectoryResult(async (directory) => {
    const report = deploymentReport(workingTree);
    if (entries) report.provenance.configured = { ...configured, images: { entries } };
    const calls = [];
    const values = await deploymentValues(directory, `https://${hostname}`, { "stand-in": standIn }, { provenance });
    if (expectedCsv) await writeFile(values["expected-csv"], expectedCsv);
    await runDeployment({ values, report, root: repository, web: dirname(cli), artifacts: directory, goldenSha256,
      probe: async () => {
        calls.push("probe");
        return { address };
      },
      browser: passedBrowser(calls) });
    return { report, calls };
  });
}

async function withDirectoryResult(action) {
  let result;
  await withDirectory(async (directory) => { result = await action(directory); });
  return result;
}

test("stand-in: a host name whose connected address is loopback is labelled stand_in", async () => {
  for (const address of ["127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"]) {
    const { report } = await drive({ address });
    assert.deepEqual([report.target.kind, report.target.deploymentEvidence], ["stand_in", false], address);
    assert.equal(report.target.address, address);
    assert.equal(report.provenance.observed.model.status, "stand_in");
  }
  const { report } = await drive({ address: "192.0.2.10" });
  assert.deepEqual([report.target.kind, report.target.deploymentEvidence, report.result.status],
    ["deployment", true, "passed"]);
  assert.equal(report.provenance.observed.model.status, "observed");
});

test("evidence: only the golden CSV gives deployment evidence", async () => {
  const { report } = await drive({ address: "192.0.2.10", expectedCsv: "student_id,status\nSYN-X,P\n" });
  assert.deepEqual([report.result.status, report.csv.expectedMatchesFixture, report.target.deploymentEvidence],
    ["passed", false, false]);
});

test("image pins: a missing pin blocks a deployment but not a stand-in, a different digest fails both", async () => {
  const unbuilt = await drive({ address: "192.0.2.10", entries: pins.map((entry) =>
    entry.id === "cirrus-auth" ? { ...entry, current: "not built" } : syntheticPins.find(({ id }) => id === entry.id)) });
  assert.deepEqual(unbuilt.report.result, { status: "blocked", reason: "image_pin_missing", workloads: ["auth"] });
  assert.deepEqual(unbuilt.calls, []);
  const standIn = await drive({ address: "127.0.0.1", standIn: true, entries: [] });
  assert.deepEqual([standIn.report.result.status, standIn.report.target.deploymentEvidence], ["passed", false]);
  assert.ok(standIn.report.provenance.observed.images.digests.every(({ matchesConfigured }) => matchesConfigured === null));
  const digest = digestOf("another image");
  for (const target of [{ address: "192.0.2.10" }, { address: "127.0.0.1", standIn: true }]) {
    const { report, calls } = await drive({ ...target, provenance: withImage("kafka", { image: `other@${digest}`, digest }) });
    assert.deepEqual(report.result, { status: "failed", reason: "image_digest_mismatch", workloads: ["kafka"] });
    assert.deepEqual(calls, []);
  }
});

test("image references: a missing or different reference fails before any contact, also for a stand-in", async () => {
  const digest = pinOf("auth").split("@")[1];
  for (const target of [{ address: "192.0.2.10" }, { address: "127.0.0.1", standIn: true }]) {
    for (const [reference, reason] of [[undefined, "image_reference_missing"],
      [`registry.invalid/other:synthetic@${digest}`, "image_reference_mismatch"]]) {
      const { report, calls } = await drive({ ...target, provenance: withImage("auth", { reference }) });
      assert.deepEqual(report.result, { status: "failed", reason, workloads: ["auth"] });
      assert.deepEqual(calls, []);
      assert.equal(report.target.deploymentEvidence, false);
    }
  }
});

test("required workloads: a deployment without a workload that the runner adds blocks before any contact", async () => {
  for (const missing of ["teacher-web", "recognition-api", "attendance-finalizer"]) {
    const images = provenanceDocument().images.filter(({ workload }) => workload !== missing);
    const { report, calls } = await drive({ address: "192.0.2.10", provenance: provenanceDocument({ images }) });
    assert.deepEqual(report.result, { status: "blocked", reason: "deployment_input_invalid",
      problems: ["provenance.images"] }, missing);
    assert.deepEqual(calls, []);
    assert.equal(report.target.deploymentEvidence, false);
  }
});

test("image pins: an observed migrations image without a pin blocks a deployment", async () => {
  const provenance = provenanceDocument({ images: [...provenanceDocument().images, migrationsImage(pinOf("migrations"))] });
  const withPin = (current) => syntheticPins.map((entry) => entry.id === "cirrus-migrations" ? { ...entry, current } : entry);
  const pinned = await drive({ address: "192.0.2.10", provenance });
  assert.equal(pinned.report.result.status, "passed");
  for (const entries of [withPin("not built"), syntheticPins.filter(({ id }) => id !== "cirrus-migrations")]) {
    const { report, calls } = await drive({ address: "192.0.2.10", provenance, entries });
    assert.deepEqual(report.result, { status: "blocked", reason: "image_pin_missing", workloads: ["migrations"] });
    assert.deepEqual(calls, []);
  }
});

test("report: the CA and review plan checksums are recorded", async () => {
  await withDirectory(async (directory) => {
    const values = await deploymentValues(directory, "https://cirrus.example.invalid");
    const report = deploymentReport();
    await runDeployment({ values, report, root: repository, web: dirname(cli), artifacts: directory, goldenSha256,
      probe: async () => ({ reason: "service_unreachable" }) });
    for (const name of ["ca", "roster"]) {
      const sha256 = createHash("sha256").update(await readFile(values[name])).digest("hex");
      assert.deepEqual(report.inputs[name], { sha256 });
    }
  });
});

test("stand-in: preflight reports the address it actually connected to", async () => {
  await withDirectory(async (directory) => {
    const host = "cirrus-standin.test";
    const certificate = makeCa(directory, "named-ca", host);
    const server = createHttpsServer({ cert: await readFile(certificate.cert), key: await readFile(certificate.key) },
      (_request, response) => response.writeHead(200, { "content-type": "text/html" }).end("<!doctype html>"));
    await new Promise((done) => server.listen(0, "127.0.0.1", done));
    try {
      // Resolve the synthetic name to loopback, as a split-horizon or hosts entry would.
      const lookup = (_name, options, callback) => (options?.all
        ? callback(null, [{ address: "127.0.0.1", family: 4 }]) : callback(null, "127.0.0.1", 4));
      const outcome = await preflight(new URL(`https://${host}:${server.address().port}`),
        await readFile(certificate.ca, "utf8"), { lookup });
      assert.equal(outcome.reason, undefined, JSON.stringify(outcome));
      assert.equal(outcome.address, "127.0.0.1");
    } finally {
      server.close();
    }
  });
});

test("dirty tree: a deployment target blocks before the browser and never yields deployment evidence", async () => {
  const blocked = await drive({ workingTree: "dirty", address: "192.0.2.10" });
  assert.deepEqual([blocked.report.result.status, blocked.report.result.reason], ["blocked", "working_tree_dirty"]);
  assert.deepEqual(blocked.calls, ["probe"]);
  assert.equal(blocked.report.target.deploymentEvidence, false);
  for (const options of [{ address: "127.0.0.1" }, { address: "192.0.2.10", standIn: true }]) {
    const standIn = await drive({ workingTree: "dirty", ...options });
    assert.deepEqual([standIn.report.result.status, standIn.report.target.kind], ["passed", "stand_in"]);
    assert.deepEqual(standIn.calls, ["probe", "browser"]);
    assert.equal(standIn.report.target.deploymentEvidence, false);
  }
});

// Synthetic secrets with characters JSON escapes: a quote, a backslash, a tab and a non-ASCII letter.
const awkwardSecret = 'syn"the\\tic\tpass-\u00e9-7d1e';
const secretForms = [awkwardSecret, JSON.stringify(awkwardSecret).slice(1, -1),
  JSON.stringify(awkwardSecret).slice(1, -1).replace(/[\u0080-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`)];

test("redaction: covers the raw and JSON-escaped forms of each secret", () => {
  const text = secretForms.map((form) => `value=${form};`).join("\n");
  const redacted = redact(text, [awkwardSecret]);
  for (const form of secretForms) assert.ok(!redacted.includes(form), form);
  assert.equal(redacted.split("[redacted]").length - 1, secretForms.length);
});

test("redaction: covers short values", () => {
  assert.equal(redact("pw=abc", ["abc"]), "pw=[redacted]");
  assert.equal(redact("unchanged", [""]), "unchanged");
});

test("redaction: an error after Playwright leaves no unredacted report and no secret on disk", async () => {
  await withDirectory(async (directory) => {
    const cliStub = join(directory, "playwright-stub.mjs");
    // Writes a report that quotes the secret in escaped form and then breaks the JSON.
    await writeFile(cliStub, `import { writeFileSync } from "node:fs";
      writeFileSync(process.env.PLAYWRIGHT_JSON_OUTPUT_FILE, ${JSON.stringify(`{"errors":["${secretForms[1]}" `)});
      process.stderr.write(${JSON.stringify(`failed with ${secretForms[1]} and ${awkwardSecret}\n`)});
      process.exitCode = 1;`);
    const artifacts = join(directory, "artifacts");
    await rm(artifacts, { recursive: true, force: true });
    await (await import("node:fs/promises")).mkdir(artifacts);
    const printed = [];
    const write = process.stderr.write;
    // This test needs no CA store: a stub that reads its input stands in for certutil.
    const certutilPath = process.env.CIRRUS_CERTUTIL_PATH;
    process.env.CIRRUS_CERTUTIL_PATH = join(directory, "certutil-stub");
    await writeFile(process.env.CIRRUS_CERTUTIL_PATH, "#!/bin/sh\ncat >/dev/null\n", { mode: 0o700 });
    process.stderr.write = (chunk, ...rest) => {
      printed.push(String(chunk));
      return true;
    };
    try {
      await assert.rejects(runBrowser({ web: dirname(cli), artifacts, address: "127.0.0.1", cli: cliStub,
        inputs: { url: new URL("https://127.0.0.1"), credentialsPath: join(directory, "c.json"),
          plan: {}, photo: { path: cliStub, type: "image/png" }, secrets: [awkwardSecret], expected: Buffer.alloc(0) } }),
      { message: "Playwright's report is not valid JSON." });
    } finally {
      process.stderr.write = write;
      if (certutilPath === undefined) delete process.env.CIRRUS_CERTUTIL_PATH;
      else process.env.CIRRUS_CERTUTIL_PATH = certutilPath;
    }
    for (const form of secretForms) assert.ok(!printed.join("").includes(form), `stderr: ${form}`);
    const files = await readdir(artifacts, { recursive: true, withFileTypes: true });
    assert.ok(files.length > 0);
    for (const file of files.filter((entry) => entry.isFile())) {
      assert.notEqual(file.name, "playwright.raw.json");
      const text = await readFile(join(file.parentPath, file.name), "utf8");
      for (const form of secretForms) assert.ok(!text.includes(form), `${file.name}: ${form}`);
    }
  });
});

test("sign-out: a later failure keeps the first failure and still reports the sign-out result", () => {
  const stages = (failed, signOut) => stageNames.map((stage) => ({ stage,
    status: stage === "sign_out" ? signOut : stageNames.indexOf(stage) < stageNames.indexOf(failed) ? "pass"
      : stage === failed ? "fail" : "blocked",
    ...(stage === failed && failed === "review" ? { reason: "review_plan_incomplete" } : {}) }));
  const revoked = summarizeDeployment(deploymentRun({ exitCode: 1, bytes: null, stages: stages("upload", "pass") }));
  assert.deepEqual([revoked.result.status, revoked.result.reason, revoked.result.failedStage, revoked.result.signOut],
    ["failed", "teacher_path_failed", "upload", "pass"]);
  assert.deepEqual(revoked.checks.at(-1), { stage: "sign_out", status: "pass" });
  const notRevoked = summarizeDeployment(deploymentRun({ exitCode: 1, bytes: null, stages: stages("review", "fail") }));
  assert.deepEqual([notRevoked.result.reason, notRevoked.result.failedStage, notRevoked.result.signOut],
    ["review_plan_incomplete", "review", "fail"]);
  const refused = summarizeDeployment(deploymentRun({ exitCode: 1, bytes: null, loginStatus: 401,
    stages: stageNames.map((stage, index) => ({ stage, status: index === 0 ? "fail" : "blocked" })) }));
  assert.deepEqual([refused.result.reason, refused.result.failedStage, refused.result.signOut],
    ["login_refused", "sign_in", "blocked"]);
  assert.equal(summarizeDeployment(deploymentRun()).result.signOut, "pass");
});

test("timeouts: every stage has a budget and the test timeout exceeds their sum", async () => {
  const budgets = JSON.parse(await readFile(new URL("../e2e/deployment/stage-budgets.json", import.meta.url), "utf8"));
  assert.deepEqual(Object.keys(budgets.stages), stageNames);
  const sum = Object.values(budgets.stages).reduce((total, value) => {
    assert.ok(Number.isInteger(value) && value > 0);
    return total + value;
  }, 0);
  assert.ok(budgets.testTimeoutMs > sum, `${budgets.testTimeoutMs} <= ${sum}`);
  const spec = await readFile(new URL("../e2e/deployment/teacher-path.spec.ts", import.meta.url), "utf8");
  assert.match(spec, /test\.setTimeout\(budgets\.testTimeoutMs\)/);
  assert.match(spec, /\{ timeout: budgets\.stages\[name\] \}/);
});

const observedRecognition = (overrides = {}) => ({ detections: 4, matched: 2, unknown: 1, uncertain: 1, flagged: 2,
  resolvedByPlan: 1, resolvedByDefault: 1, ...overrides });

test("recognition: the report states what recognition returned and whether it is proven", () => {
  const proven = summarizeDeployment(deploymentRun({ recognition: observedRecognition() }));
  assert.equal(proven.result.status, "passed");
  assert.deepEqual(proven.recognition, { status: "proven", reason: null, detections: 4, matched: 2, unknown: 1,
    uncertain: 1, resolvedByReview: 2, resolvedByPlan: 1, resolvedByDefault: 1 });
  for (const [recognition, reason] of [
    [observedRecognition({ detections: 0, matched: 0, unknown: 0, uncertain: 0, flagged: 0, resolvedByPlan: 0,
      resolvedByDefault: 0 }), "no_detections"],
    [observedRecognition({ matched: 0, unknown: 3 }), "no_matches"],
  ]) {
    const summary = summarizeDeployment(deploymentRun({ recognition }));
    assert.equal(summary.result.status, "passed", "the CSV check can still pass");
    assert.deepEqual([summary.recognition.status, summary.recognition.reason], ["not_proven", reason]);
  }
  for (const recognition of [undefined, observedRecognition({ matched: 3 }), observedRecognition({ unknown: -1 }),
    observedRecognition({ resolvedByPlan: 2 }), observedRecognition({ detections: "4" })]) {
    const summary = summarizeDeployment(deploymentRun({ recognition }));
    assert.deepEqual([summary.recognition.status, summary.recognition.reason, summary.recognition.detections],
      ["not_observed", "recognition_not_observed", null], JSON.stringify(recognition));
  }
});

test("review plan: the #61 checkpoint plan excludes two unknown faces and proves no recognition", async () => {
  const bytes = await readFile(new URL("../../../tests/fixtures/attendance/checkpoint-review-plan.json", import.meta.url));
  assert.equal(createHash("sha256").update(bytes).digest("hex"),
    "1fe6f4ce84bf541ba5c95501935182f16c9b48350a7227bede04e1a033080214");
  const plan = JSON.parse(bytes);
  assert.equal(validateReviewPlan(plan).status, "ok");
  // No planned resolution, so both faces take the default one. The stand-in stack runs this path in the browser.
  assert.deepEqual([plan.resolutions, plan.default_resolution.student_id], [undefined, null]);
  const summary = summarizeDeployment(deploymentRun({ recognition: observedRecognition({ detections: 2, matched: 0,
    unknown: 2, uncertain: 0, flagged: 2, resolvedByPlan: 0, resolvedByDefault: 2 }) }));
  assert.equal(summary.result.status, "passed");
  assert.deepEqual([summary.recognition.status, summary.recognition.reason, summary.recognition.resolvedByDefault],
    ["not_proven", "no_matches", 2]);
});

test("review plan: default_resolution may only exclude a detection, never assign a student", () => {
  assert.equal(validateReviewPlan(reviewPlan({ default_resolution: { student_id: null, reason: "Not in this class" } })).status,
    "ok");
  const assigned = validateReviewPlan(reviewPlan({ default_resolution: { student_id: "SYN-001", reason: "Guess" } }));
  assert.deepEqual([assigned.status, assigned.problems], ["invalid", ["roster.default_resolution"]]);
});
