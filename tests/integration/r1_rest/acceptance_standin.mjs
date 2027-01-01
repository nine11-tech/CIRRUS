// Run the S04-07 deployment-mode runner against the R1 REST walkthrough stack. LOCAL STAND-IN ONLY.
//
//   python3 -B tests/integration/r1_rest/r1_stack.py --tree PR147_TREE --ui-dist .local/dist-rest \
//     --attendance-image cirrus-r1-py312:local -- node tests/integration/r1_rest/acceptance_standin.mjs
//
// The stack supplies R1_BASE_URL (loopback HTTP), R1_USERNAME, R1_PASSWORD and R1_PROJECT_ID. This driver
// puts a throwaway-CA TLS front on loopback, writes owner-only synthetic inputs to a private temporary
// directory and checks nine cases. The provenance file is synthetic test data: its model checksums and image digests
// repeat the configured pins so the comparison runs, and a made-up digest stands for each image that is not
// built yet. Every report is
// labelled stand_in with deploymentEvidence false and never counts as S04-18 evidence.
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmod, copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { request } from "node:http";
import { createServer } from "node:https";
import { createServer as createTcpServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { IMAGE_PINS, RUNNER_WORKLOADS } from "../../../apps/web/scripts/deployment-acceptance.mjs";
import { configuredPins } from "../../../apps/web/scripts/run-acceptance.mjs";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const web = join(root, "apps/web");
const golden = join(root, "tests/fixtures/attendance/expected-reviewed.csv");
const out = resolve(process.argv[2] ?? join(root, ".local/acceptance/standin"));
const upstream = new URL(process.env.R1_BASE_URL ?? "");
if (upstream.protocol !== "http:" || upstream.hostname !== "127.0.0.1") throw new Error("Run inside r1_stack.py");

function openssl(args, cwd) {
  const run = spawnSync("openssl", args, { cwd, encoding: "utf8" });
  if (run.status !== 0) throw new Error(`openssl ${args[0]} failed`);
}

/** Same construction as the walkthrough's synthetic PNG: no faces, no person. */
function syntheticPng(width = 32) {
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const length = Buffer.alloc(4);
    length.writeUInt32BE(data.length);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(body));
    return Buffer.concat([length, body, crc]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(32, 4);
  header.set([8, 2, 0, 0, 0], 8);
  const rows = Buffer.concat(Array.from({ length: 32 }, (_, y) =>
    Buffer.from([0, ...Array.from({ length: width }, (_, x) => [x * 7 % 256, y * 5 % 256, 128]).flat()])));
  return Buffer.concat([Buffer.from("\x89PNG\r\n\x1a\n", "latin1"), chunk("IHDR", header),
    chunk("IDAT", deflateSync(rows)), chunk("IEND", Buffer.alloc(0))]);
}

async function privateJson(path, value) {
  await writeFile(path, JSON.stringify(value), { mode: 0o600, flag: "wx" });
  return path;
}

async function closedPort() {
  const server = createTcpServer();
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const { port } = server.address();
  await new Promise((done) => server.close(done));
  return port;
}

function runner(args) {
  return new Promise((done, fail) => {
    const child = spawn(process.execPath, ["scripts/run-acceptance.mjs", "--mode", "deployment", "--stand-in", ...args],
      { cwd: web, stdio: ["ignore", "inherit", "inherit"] });
    child.once("error", fail);
    child.once("close", done);
  });
}

const directory = await mkdtemp(join(tmpdir(), "cirrus-standin-"));
await chmod(directory, 0o700);
const front = { server: null };
const results = [];
try {
  // Throwaway CA and loopback leaf for the TLS front.
  openssl(["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
    "-subj", "/CN=CIRRUS stand-in CA", "-keyout", "ca.key", "-out", "ca.pem"], directory);
  openssl(["req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=127.0.0.1",
    "-keyout", "leaf.key", "-out", "leaf.csr"], directory);
  await writeFile(join(directory, "ext.cnf"), "subjectAltName=IP:127.0.0.1\n");
  openssl(["x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
    "-extfile", "ext.cnf", "-out", "leaf.pem"], directory);

  front.server = createServer({ cert: await readFile(join(directory, "leaf.pem")), key: await readFile(join(directory, "leaf.key")) },
    (incoming, outgoing) => {
      const headers = { ...incoming.headers, host: upstream.host };
      delete headers.connection;
      const forward = request({ host: upstream.hostname, port: upstream.port, method: incoming.method, path: incoming.url,
        headers }, (reply) => {
        outgoing.writeHead(reply.statusCode, reply.headers);
        reply.pipe(outgoing);
      });
      forward.once("error", () => {
        outgoing.writeHead(502);
        outgoing.end();
      });
      incoming.pipe(forward);
    });
  await new Promise((done) => front.server.listen(0, "127.0.0.1", done));
  const base = `https://127.0.0.1:${front.server.address().port}`;

  const credentials = await privateJson(join(directory, "credentials.json"), {
    username: process.env.R1_USERNAME, password: process.env.R1_PASSWORD, project_id: process.env.R1_PROJECT_ID });
  const refused = await privateJson(join(directory, "refused.json"), {
    username: process.env.R1_USERNAME, password: `${process.env.R1_PASSWORD}-not-this`, project_id: process.env.R1_PROJECT_ID });
  const review = JSON.parse(await readFile(join(root, "tests/fixtures/attendance/review-decisions.json"), "utf8"));
  const roster = await privateJson(join(directory, "roster.json"), {
    module_id: "synthetic-module", reason: review.reason, decisions: review.decisions, resolutions: review.resolutions,
    finalization_reason: "Synthetic teacher authorizes the reviewed roster for export",
  });
  // A module the teacher is not authorized for: the roster stage fails after sign-in.
  const wrongModule = await privateJson(join(directory, "wrong-module.json"), {
    ...JSON.parse(await readFile(roster, "utf8")), module_id: "synthetic-module-not-assigned" });
  const photo = join(directory, "photo.png");
  await writeFile(photo, syntheticPng(), { mode: 0o600 });
  // The stand-in inference answers this width with two unknown faces and no candidate, like the real worker today.
  const unknownPhoto = join(directory, "unknown.png");
  await writeFile(unknownPhoto, syntheticPng(64), { mode: 0o600 });
  const checkpointPlan = join(root, "tests/fixtures/attendance/checkpoint-review-plan.json");
  const expected = join(directory, "expected.csv");
  await copyFile(golden, expected);
  const altered = join(directory, "altered.csv");
  const goldenText = await readFile(golden, "utf8");
  if (!goldenText.includes("Zeta,A\n")) throw new Error("golden CSV changed");
  await writeFile(altered, goldenText.replace("Zeta,A\n", "Zeta,P\n"));

  const checklist = JSON.parse(await readFile(join(root, "config/release-checklist.json"), "utf8"));
  const lock = JSON.parse(await readFile(join(root, "services/recognition/experiments/models.lock.json"), "utf8"));
  const commitSha = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
  const pins = (await configuredPins()).images.entries;
  const document = {
    schemaVersion: 1,
    kind: "cirrus.runtime-provenance",
    collectedAt: new Date().toISOString().replace(/\.\d+Z$/, "Z"),
    runId: "standin-run",
    installationId: "standin-install",
    commitSha,
    models: lock.models.filter(({ id }) => lock.selected.includes(id)).map(({ id, sha256 }) => ({ id, sha256 })),
    images: [...checklist.required_image_workloads, ...RUNNER_WORKLOADS].map((workload) => {
      const pin = pins.find(({ id }) => id === IMAGE_PINS[workload]);
      const pinned = pin?.current.split("@")[1];
      const digest = pinned ?? `sha256:${createHash("sha256").update(`stand-in:${workload}`).digest("hex")}`;
      const reference = !pinned ? `stand-in.invalid/${workload}:stand-in@${digest}`
        : workload === "gateway" ? pin.k3sReference : pin.current;
      return { workload, reference, image: `stand-in.invalid/${workload}@${digest}`, digest, platform: "linux/amd64" };
    }),
  };
  const provenance = await privateJson(join(directory, "provenance.json"), document);
  const otherKafka = `sha256:${createHash("sha256").update("another image").digest("hex")}`;
  const wrongImage = await privateJson(join(directory, "wrong-image.json"), { ...document, images: document.images.map(
    (entry) => entry.workload === "kafka" ? { ...entry, image: `stand-in.invalid/kafka@${otherKafka}`, digest: otherKafka }
      : entry) });
  const wrongReference = await privateJson(join(directory, "wrong-reference.json"), { ...document,
    images: document.images.map((entry) => entry.workload === "kafka"
      ? { ...entry, reference: `stand-in.invalid/${entry.reference}` } : entry) });

  await rm(out, { recursive: true, force: true });
  await mkdir(out, { recursive: true });
  const ca = join(directory, "ca.pem");
  const common = (overrides = {}) => {
    const values = { "base-url": base, ca, credentials, roster, photo, "expected-csv": expected, provenance, ...overrides };
    return Object.entries(values).filter(([, value]) => value !== null).flatMap(([name, value]) => [`--${name}`, value]);
  };
  const cases = [
    { name: "missing-provenance", args: common({ provenance: null }), exit: 2, status: "blocked",
      reason: "deployment_input_missing" },
    { name: "unreachable", args: common({ "base-url": `https://127.0.0.1:${await closedPort()}` }), exit: 2,
      status: "blocked", reason: "service_unreachable" },
    { name: "refused-login", args: common({ credentials: refused }), exit: 1, status: "failed", reason: "login_refused" },
    // The stand-in inference returns the recognition contract's example detections whatever the photo shows,
    // so "proven" here only shows the counting works; the report is still stand_in and not evidence.
    { name: "pass", args: common(), exit: 0, status: "passed", reason: null, recognition: "proven:null" },
    { name: "checkpoint-plan", args: common({ roster: checkpointPlan, photo: unknownPhoto }), exit: 0, status: "passed",
      reason: null, recognition: "not_proven:no_matches", counts: { detections: 2, unknown: 2, resolvedByDefault: 2 } },
    { name: "image-digest-mismatch", args: common({ provenance: wrongImage }), exit: 1, status: "failed",
      reason: "image_digest_mismatch" },
    { name: "image-reference-mismatch", args: common({ provenance: wrongReference }), exit: 1, status: "failed",
      reason: "image_reference_mismatch" },
    { name: "csv-mismatch", args: common({ "expected-csv": altered }), exit: 1, status: "failed", reason: "csv_mismatch" },
    { name: "sign-out-after-failure", args: common({ roster: wrongModule }), exit: 1, status: "failed",
      reason: "teacher_path_failed", failedStage: "roster", signOut: "pass" },
  ];
  for (const scenario of cases) {
    const report = join(out, `${scenario.name}.json`);
    const exit = await runner([...scenario.args, "--report", report]);
    const written = JSON.parse(await readFile(report, "utf8"));
    const text = JSON.stringify(written);
    const leaked = [process.env.R1_PASSWORD, process.env.R1_PROJECT_ID].some((value) => text.includes(value));
    const ok = exit === scenario.exit && written.result.status === scenario.status
      && written.result.reason === scenario.reason && written.target.kind === "stand_in"
      && written.target.deploymentEvidence === false && !leaked
      && (scenario.failedStage === undefined || written.result.failedStage === scenario.failedStage)
      && (scenario.recognition === undefined
        || `${written.recognition.status}:${written.recognition.reason}` === scenario.recognition)
      && Object.entries(scenario.counts ?? {}).every(([name, value]) => written.recognition[name] === value)
      && (scenario.signOut === undefined || written.result.signOut === scenario.signOut);
    results.push({ case: scenario.name, ok, exit, status: written.result.status, reason: written.result.reason,
      failedStage: written.result.failedStage, signOut: written.result.signOut, recognition: written.recognition,
    target: written.target.kind, deploymentEvidence: written.target.deploymentEvidence,
      exactMatch: written.csv.exactMatch, checks: written.checks.map(({ stage, status }) => `${stage}:${status}`).join(" ") });
  }
} finally {
  front.server?.close();
  await rm(directory, { recursive: true, force: true });
}
const summary = { kind: "S04-07 deployment runner against the R1 stand-in stack (not deployment evidence)", results };
await writeFile(join(out, "summary.json"), JSON.stringify(summary, null, 1) + "\n");
console.log(JSON.stringify(summary, null, 1));
process.exitCode = results.length === 9 && results.every(({ ok }) => ok) ? 0 : 1;
