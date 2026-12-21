import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, rm, stat, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { summarizeFixture } from "./run-acceptance.mjs";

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
    await writeFile(join(directory, "python3"), "#!/bin/sh\nexit 31\n", { mode: 0o700 });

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

test("deployment mode reports unavailable provenance without invoking the fixture suite", async () => {
  await withDirectory(async (directory) => {
    const path = join(directory, "blocked.json");
    const run = runAcceptance(["--mode", "deployment", "--report", path], {
      CIRRUS_ACCEPTANCE_FLIP_PA: "1",
      npm_execpath: join(directory, "missing-npm"),
    });
    assert.equal(run.status, 2, run.stderr);
    const report = JSON.parse(await readFile(path, "utf8"));
    assert.equal(report.schemaVersion, 1);
    assert.match(report.source.commitSha, /^[a-f0-9]{40}$/);
    assert.match(report.source.workingTree, /^(clean|dirty)$/);
    assert.equal(report.mode, "deployment");
    assert.equal(report.result.status, "blocked");
    assert.equal(report.result.reason, "live_adapter_and_observed_provenance_unavailable");
    assert.equal(report.csv.downloadedSha256, null);
    assert.deepEqual(report.provenance.observed, {
      model: { status: "unavailable", sha256: null },
      images: { status: "unavailable", digests: [] },
    });
    assert.ok(report.provenance.configured.models.selected.length > 0);
    assert.ok(report.provenance.configured.images.entries.length > 0);
  });
});

test("rejects fault injection in deployment mode", async () => {
  await withDirectory(async (directory) => {
    const run = runAcceptance(["--mode", "deployment", "--flip-pa", "--report", join(directory, "invalid.json")]);
    assert.equal(run.status, 2, run.stderr);
    assert.match(run.stderr, /only in fixture mode/);
  });
});
