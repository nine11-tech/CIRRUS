"""Check the S04-18 evidence cross-reference against the existing release gate."""
import copy
from graphlib import TopologicalSorter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from scripts.checks import release_acceptance as gate


ROOT = gate.ROOT
MAP_PATH = ROOT / "tests/e2e/S04-18-evidence-map.json"
RUNBOOK_PATH = ROOT / "tests/e2e/S04-18-acceptance-runbook.md"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def report_values(report, field):
    """Resolve a documentation path over every run for paths containing []."""
    values = [report]
    for part in field.split("."):
        if part.endswith("[]"):
            values = [item for value in values for item in value[part[:-2]]]
        else:
            values = [value[part] for value in values]
    return values


class RunbookTests(unittest.TestCase):
    def setUp(self):
        self.mapping = read_json(MAP_PATH)
        self.policy = gate.load_policy(gate.POLICY.read_bytes())
        self.report = read_json(ROOT / self.mapping["report_example"])

    def test_map_covers_canonical_issue_and_existing_report_fields(self):
        backlog = {issue["id"]: issue for issue in read_json(ROOT / "docs/sprints/backlog.json")}
        issue_id = self.mapping["issue"]
        issue = backlog[issue_id]
        self.assertEqual((issue_id, self.mapping["github_issue"]), ("S04-18", 79))
        self.assertEqual(ROOT / self.mapping["release_policy"], gate.POLICY)
        self.assertEqual(self.mapping["dependencies"], issue["deps"])
        criteria = self.mapping["criteria"]
        self.assertEqual(
            [{key: row[key] for key in ("criterion", "checks")} for row in criteria],
            self.policy["dependencies"][issue_id],
        )
        self.assertEqual(
            {key: row["brief_lines"] for key, row in self.mapping["brief_requirements"].items()},
            self.policy["brief_requirements"],
        )
        functional = self.mapping["mandatory_functional_tests"]
        self.assertEqual(list(functional), self.policy["mandatory_functional_tests"])
        for row in [*criteria, *self.mapping["brief_requirements"].values(), *functional.values()]:
            with self.subTest(row=row):
                self.assertIn(row["owner"], {"R1", "R2", "R3", "R4", "R5"})
                self.assertTrue(row["verification"].strip())
                self.assertTrue(row["blocking_dependencies"])
                self.assertLessEqual(set(row["blocking_dependencies"]), backlog.keys())
                self.assertTrue(row["report_fields"])
                for field in row["report_fields"]:
                    self.assertTrue(report_values(self.report, field))
        for key, row in self.mapping["brief_requirements"].items():
            self.assertIn(f"deployments[].brief_observations.{key}", row["report_fields"])
        for key, row in functional.items():
            self.assertIn(f"deployments[].functional_tests.{key}", row["report_fields"])

    def test_runbook_local_links_and_two_run_checklist(self):
        text = RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn(MAP_PATH.name, text)
        self.assertIn("| Owner and gate | A | B |", text)
        self.assertEqual(text.count("| ☐ | ☐ |"), 10)
        for target in re.findall(r"\]\(([^()]+)\)", text):
            path = target.split("#", 1)[0]
            if path and not path.startswith("https://"):
                with self.subTest(link=target):
                    self.assertTrue((RUNBOOK_PATH.parent / path).is_file())
        self.assertTrue((ROOT / self.mapping["brief_source"]).is_file())

    def test_observability_ownership_matches_backlog(self):
        canonical = read_json(ROOT / "docs/sprints/backlog.json")
        issue = next(row for row in canonical if row["id"] == "S03-14")
        observation = self.mapping["brief_requirements"]["observability"]
        self.assertEqual(observation["owner"], issue["owner"])
        self.assertEqual(observation["support"], issue["support"])
        self.assertIn(issue["id"], observation["blocking_dependencies"])
        owners = f'{issue["owner"]} with {"/".join(issue["support"])}'
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn(f'| {issue["id"]} | {owners} |', runbook)
        self.assertIn(f"{owners} records the S03-14", runbook)

    def test_capture_restore_and_qualification_follow_clean_run_order(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        deployment, later = runbook.split("## Post-run completion", 1)
        post_run, qualification = later.split("## Final combined release qualification", 1)
        self.assertLess(deployment.index("| 9. Per-run capture |"), deployment.index("| 10. Teardown |"))
        self.assertIn("Before B, verify A's cleanup", deployment)
        self.assertIn("before removing workloads or data", deployment.lower())
        self.assertIn("separate disposable restore context after both clean deployments", post_run)
        self.assertIn("Never use the backup or restored state to seed B", post_run)
        self.assertIn("Any missing required evidence", qualification)

        brief = self.mapping["brief_requirements"]
        post_run_issues = {
            key: row["post_run_dependencies"] for key, row in brief.items()
            if "post_run_dependencies" in row
        }
        self.assertEqual(post_run_issues, {
            "architecture-diagram": ["S04-17"],
            "team-and-defense-deliverables": ["S04-12", "S04-19"],
        })
        self.assertLessEqual(
            {"demo.recording_artifact", "demo.restore_artifact"},
            set(brief["team-and-defense-deliverables"]["report_fields"]),
        )

    def test_execution_graph_excludes_post_run_dependencies(self):
        graph = {issue["id"]: set(issue["deps"]) for issue in read_json(ROOT / "docs/sprints/backlog.json")}
        execution = graph["S04-18"]
        brief = self.mapping["brief_requirements"]
        for row in [*self.mapping["criteria"], *brief.values(), *self.mapping["mandatory_functional_tests"].values()]:
            execution.update(row["blocking_dependencies"])
        post_run = {issue for row in brief.values() for issue in row.get("post_run_dependencies", ())}
        self.assertEqual(post_run, {"S04-12", "S04-17", "S04-19"})
        self.assertTrue(post_run.isdisjoint(execution))
        order = list(TopologicalSorter(graph).static_order())
        for issue in post_run:
            self.assertLess(order.index("S04-18"), order.index(issue))

    def test_approval_source_and_plan_fit_existing_issue_artifact(self):
        check = self.report["issues"]["S04-18"]["all-mandatory-tests-and-frozen-targets-passed"]
        artifact = self.report["artifacts"][check["artifact"]]
        plan = b"Synthetic frozen performance plan"
        artifact["sample"] = json.dumps({
            "approval_source": "synthetic reviewer",
            "approved_at": self.report["performance_targets"]["frozen_at"],
            "plan_reference": "fixture/frozen-plan.txt",
            "plan_sha256": hashlib.sha256(plan).hexdigest(),
        })
        artifact["sha256"] = hashlib.sha256(artifact["sample"].encode()).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.json"
            command = [sys.executable, str(ROOT / "scripts/checks/release_acceptance.py"),
                       "--mode", "fixture", "--report", str(report)]
            for in_schema in (True, False):
                with self.subTest(in_schema=in_schema):
                    if not in_schema:
                        self.report["performance_targets"]["source"] = "synthetic reviewer"
                    report.write_text(json.dumps(self.report), encoding="utf-8")
                    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, 0 if in_schema else 1, result.stdout + result.stderr)
                    self.assertIn("CHECKLIST TEST PASS" if in_schema else "frozen targets contains unexpected fields",
                                  result.stdout)

    def test_portability_and_observed_architecture_remain_pending(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        inputs = runbook.split("## Portable rehearsal inputs", 1)[1].split("## Preflight", 1)[0]
        for text in ("tracked in PR #166", "528495ec67f38d4522e2150df037e9845d8ff848",
                     "portability gate closes when PR #166 merges", "immutable retrievable text artifacts",
                     "SHA-256", "operator and independent tester must demonstrate access",
                     "at their recorded commits", "record each file's commit and SHA-256 value",
                     "at or after the merge of #231"):
            self.assertIn(text, inputs)
        for path, digest in (
            ("docs/demo/ten-minute-script.md", "403c81c1404edc8188728caf77e478d13b99820b76e6886bcdfba9180d77bcc8"),
            ("docs/guides/enseignant.md", "4cbae0de40a27d57a11ae010af13e0f140e92ab87d5a3ebff308a3a1a94150ed"),
        ):
            with self.subTest(run_input=path):
                self.assertIn(f"| `{path}` | `{digest}` |", inputs)
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
        for stale in ("local-only, untracked", "portability gate remains open", "a61562266df3", "9e6f433a1194"):
            self.assertNotIn(stale, runbook)
        self.assertIn("#156 renders synthetic architecture only", runbook)
        self.assertIn("a separately reviewed renderer or transformation", runbook)
        self.assertEqual(self.mapping["brief_requirements"]["technical-documentation"]["owner"], "R3")

    def test_current_candidate_and_go_no_go_point_to_issue_61(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        candidate = runbook.split("### Candidate commits X and Y", 1)[1].split("### Open decisions and owners", 1)[0]
        for text in ("**X** is `4615b4d9f3f5ed326e1953814b56e1bfdbd98e04`",
                     "**Y** is `ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c`",
                     "Neither has been deployed", "this does not prove the bytes in memory",
                     "The runner still needs a valid provenance file"):
            self.assertIn(text, candidate)
        for text in ("[#61](https://github.com/nine11-tech/CIRRUS/issues/61) holds the current candidate",
                     "issues/61#issuecomment-8237541636", "labelled as synthetic"):
            self.assertIn(text, runbook)
        for stale in ("Y does not exist", "[UNMERGED"):
            self.assertNotIn(stale, runbook)

    def test_checkpoint_order_install_and_witness_follow_issue_61(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        y = "ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c"
        installs = re.findall(r"helm --kube-context <context> install cirrus [^`]*?(?=\n   [a-z]|\n```|\n   ```)", runbook)
        self.assertTrue(installs)
        for command in installs:
            with self.subTest(install=command):
                self.assertIn(f'--description "Y={y}"', command)
                self.assertNotIn("--wait", command)
                self.assertNotIn("--atomic", command)
        self.assertIn("issues/61#issuecomment-8239758461", runbook)

        order = runbook.split("### Sprint 3 checkpoint order on #61", 1)[1].split("\n### ", 1)[0]
        steps = ("1. **#57 READY (R2).**", "2. **#58 install and witness record (R5 installs, R1 witnesses).**",
                 "3. **Release health (R5).**", "4. **Runtime provenance (#71).**", "5. **GO (R4)** on #61.",
                 "6. **Roster (R3).**", "7. **Teacher workflow and CSV (R1).**", "8. **Burst (R5).**")
        positions = [order.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        for text in ("Never before GO", "Only after `cmp` exited 0", "do not start the next one",
                     "issues/61#issuecomment-8239847109", "issues/61#issuecomment-8256600442",
                     "Recognition stays `not_proven`", "open gap in #59", "does not prove the bytes in memory",
                     "No step of this checkpoint has run on the real host yet"):
            self.assertIn(text, order)
        roster = runbook.split("#### Roster", 1)[1].split("####", 1)[0]
        self.assertIn("GO of R4 on #61. Never before GO.", roster)
        self.assertIn("then the [roster](#roster) | R2–R5 | Step 6 below. R3 imports the roster only after GO.", runbook)

        witness = runbook.split("### Witness record", 1)[1].split("\n### ", 1)[0]
        for text in ("`witnessedAt` is the UTC time when the install command ended", "Never change a time",
                     "R1, the witness, writes it", "R5 posts the installation comment on #61 first",
                     "outside both checkouts", "a new witness record"):
            self.assertIn(text, witness)

    def test_runner_is_the_kali_vm_and_dates_stay_proposed(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        for text in ("Kali VM next to DevStack, eth0 `192.168.204.128`", "`$HOME/cirrus-runner-y`, clean at exactly",
                     "The R1 PC is for preparation and witnessing only and gets no gateway rule",
                     "never take `192.168.204.128` on trust", "The 56 runner tests must pass **on the VM**",
                     "The runs on the R1 PC do not count", "compares the fingerprint there"):
            self.assertIn(text, runbook)
        for text in ("the live run happens on the #61 checkpoint date, which R4 sets on",
                     "This runbook names no day and no hour for it",
                     "The install starts as soon as R2 hands over the cluster, not at a fixed hour",
                     "issues/61#issuecomment-8261049684", "Read the date and the GO or NO-GO on #61 only",
                     "issues/61#issuecomment-8259196257"):
            self.assertIn(text, runbook)
        # Only the 4-9 January run window of the roadmap and the history of 31 December may name a day.
        days = re.findall(r"(?i)\b(?:\d{1,2}(?:\s*[–-]\s*\d{1,2})?\s+January|January\s+\d{1,2})\b", runbook)
        self.assertEqual(set(days), {"4–9 January"})
        self.assertNotRegex(runbook, r"(?i)\b(go/no-go|install)[^.\n]*\bat \d{1,2}:\d{2}\b")
        self.assertNotRegex(runbook, r"(?i)\bproposed date\b")
        for stale in ("The live test targets the evening of 31 December", "The existing runner machine",
                      "writes no provenance report", "does not produce one", "done < pins.txt",
                      "**[NO PR]** for the collector", "**[NO PR]**, #71", "R2 writes the eleven running digests",
                      "9e62226b60dd0e12e006290cf1b05f7e49616ccd", "must print 9"):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, runbook)

    def test_witness_window_and_new_field_stay_pending_on_215(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        paragraphs = [part for part in runbook.split("\n") if "helmLastDeployed" in part or "30 minutes" in part]
        self.assertTrue(paragraphs)
        for paragraph in paragraphs:
            with self.subTest(paragraph=paragraph[:60]):
                self.assertIn("**Pending on #215, not decided:**", paragraph)
                self.assertIn("This field is **not** in #215 yet", paragraph)
                self.assertIn("the collector refuses a record with an extra field", paragraph)
        self.assertNotIn('"helmLastDeployed"', runbook)

    def test_provenance_check_uses_the_runner_function_and_its_results(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        section = runbook.split("### Check the provenance file before GO", 1)[1].split("\n### ", 1)[0]
        snippet = section.split("```sh\n", 1)[1].split("```", 1)[0]
        web = ROOT / "apps/web"
        sources = {}
        for names, module in re.findall(r"import \{ ([^}]+) \} from \"(\./scripts/[^\"]+)\"", snippet):
            source = (web / module).read_text(encoding="utf-8")
            sources[module] = source
            for name in (item.strip() for item in names.split(",")):
                with self.subTest(module=module, name=name):
                    self.assertRegex(source, rf"export (async function|function|const) {name}\b|export \{{[^}}]*\b{name}\b")
        self.assertEqual(len(sources), 2)
        for path in re.findall(r'readFileSync\("(\.\./[^"]+)"', snippet):
            self.assertTrue((web / path).is_file(), path)
        for text in ('"rev-parse", "--verify", "HEAD"', "...RUNNER_WORKLOADS", 'reason: "deployment_input_invalid"',
                     "process.exit({ ok: 0, failed: 1 }[r.status] ?? 2)", "catch (error)"):
            self.assertIn(text, snippet)
        catch = snippet.split("catch (error)", 1)[1].split("\nif (", 1)[0]
        self.assertIn('"provenance:unreadable", `at=${step}`, `error=${error?.code ?? error?.name ?? "unknown"}`', catch)
        self.assertNotIn("error.message", catch.replace("never error.message", ""))
        self.assertNotIn("error?.message", catch)
        self.assertNotIn("stack", catch)
        self.assertEqual(snippet.count("step = "), 5)

        self.assertIn("provenance.collectedAt:stale", section)
        self.assertIn("no reinstall is needed", section)

        runner = "".join((web / f"scripts/{name}").read_text(encoding="utf-8")
                         for name in ("run-acceptance.mjs", "deployment-acceptance.mjs"))
        results = runbook.split("### Results: failed or blocked", 1)[1].split("\n### ", 1)[0]
        failed = re.findall(r"`([a-z_]+)`", results.split("- **Exit 1, `failed`**", 1)[1].split("\n", 1)[0])
        blocked = re.findall(r"`([a-z_]+)`", results.split("- **Exit 2, `blocked`**", 1)[1].split("\n", 1)[0])
        self.assertTrue(set(failed).isdisjoint(blocked))
        expected_failed = {"provenance_commit_mismatch", "model_checksum_mismatch", "image_digest_mismatch",
                           "image_reference_mismatch", "image_reference_missing", "tls_verification_failed",
                           "csv_mismatch", "login_refused", "teacher_path_failed", "runner_error"}
        expected_blocked = {"deployment_input_missing", "deployment_input_invalid", "image_pin_missing",
                            "service_unreachable", "ui_unavailable", "working_tree_dirty", "certutil_missing"}
        self.assertEqual(set(failed), expected_failed)
        self.assertEqual(set(blocked), expected_blocked)
        for reason in expected_failed | expected_blocked:
            with self.subTest(reason=reason):
                self.assertIn(f'"{reason}"', runner)
        for reason in ("provenance_commit_mismatch", "model_checksum_mismatch", "image_digest_mismatch",
                       "image_reference_missing", "image_reference_mismatch", "runner_error"):
            self.assertRegex(runner, rf'status: "failed", reason: "{reason}"')
        for reason in ("image_pin_missing", "deployment_input_missing", "deployment_input_invalid", "working_tree_dirty"):
            self.assertRegex(runner, rf'status: "blocked", reason: "{reason}"')
        self.assertIn("outside every Git work tree", results)

    def test_gateway_has_separate_runner_and_pod_rules_with_two_probes_before_go(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        network = runbook.split("### Network and client position", 1)[1].split("\n### ", 1)[0]
        point4 = network.split("\n4. ", 1)[1].split("\n5. ", 1)[0]
        self.assertIn("exactly **two separate rules**", point4)
        self.assertIn("**Runner rule:**", point4)
        self.assertIn("**Pod rule:**", point4)
        self.assertIn("**Before GO, both paths must pass their own CA- and IP-verified HTTPS probe**", point4)
        self.assertIn("One probe never stands in for the other", point4)
        self.assertNotRegex(network, r"443/tcp only from `<runner IP>/32`")
        order = runbook.split("### Sprint 3 checkpoint order on #61", 1)[1].split("\n### ", 1)[0]
        steps = order.split("\n5. **GO (R4)**", 1)[0]
        self.assertIn("must pass before GO", steps)
        self.assertIn("both CA- and IP-verified HTTPS probes, from the Kali VM and from a general-pool pod", steps)

    def test_provenance_table_puts_a_commit_mismatch_in_exit_1(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        section = runbook.split("### Check the provenance file before GO", 1)[1].split("\n### ", 1)[0]
        rows = {line.split("|")[1].strip(): line for line in section.splitlines() if re.match(r"\| [012] \|", line)}
        self.assertEqual(set(rows), {"0", "1", "2"})
        self.assertIn("`provenance_commit_mismatch`", rows["1"])
        self.assertIn("the checkout is not the commit in the file", rows["1"])
        self.assertNotIn("provenance_commit_mismatch", rows["2"])
        self.assertNotIn("checkout is not Y", rows["2"])
        self.assertIn("commit X `failed provenance_commit_mismatch`", section)

    def test_secret_scan_on_the_vm_names_the_command_and_its_result(self):
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        step = runbook.split("6. **Client side.**", 1)[1].split("\n7. **Identity and CA.**", 1)[0]
        self.assertIn("issues/61#issuecomment-8259207159", step)
        self.assertIn('python3 -B .local/tools/scan-secrets.py "$HOME/cirrus-live-private/teacher.json" "<result folder>"', step)
        self.assertIn("It must print `N files scanned, 0 with a secret` and exit 0", step)
        self.assertIn("`SECRET IN <file>`", step)
        self.assertIn("copy nothing, and R2 revokes the password", step)
        self.assertIn("never the private folder", step)
        command = step.split("```sh\n", 1)[1].split("```", 1)[0]
        self.assertNotRegex(command, r"(?i)password=|--password|OS_PASSWORD|grep\b|echo\b|\$\(cat")

    def test_preliminary_fixture_rejects_each_blocking_condition(self):
        cases = (
            ("mandatory evidence", ("deployments", 0, "collector_artifact"),
             "missing-artifact", "missing artifact missing-artifact"),
            ("duplicate installation", ("deployments", 1, "installation_id"),
             self.report["deployments"][0]["installation_id"], "installation ID was reused"),
            ("runtime provenance", ("deployments", 1, "runtime", "commit"),
             "d" * 40, "observed commit, host, CPU, model or image digests differ"),
            ("CSV mismatch", ("deployments", 1, "export_sha256"),
             "0" * 64, "deployment P/A export differs from the golden CSV"),
            ("unavailable performance", ("deployments", 1, "performance"),
             None, "performance observations must be an object"),
            ("pending architecture diagram",
             ("deployments", 0, "brief_observations", "architecture-diagram", "status"),
             "pending", "brief requirement architecture-diagram has no accepted observation"),
            ("pending defense deliverables",
             ("deployments", 1, "brief_observations", "team-and-defense-deliverables", "status"),
             "pending", "brief requirement team-and-defense-deliverables has no accepted observation"),
            ("missing demo recording", ("demo", "recording_artifact"),
             "missing-recording", "missing artifact missing-recording"),
            ("missing snapshot restore", ("demo", "restore_artifact"),
             "missing-restore", "missing artifact missing-restore"),
        )
        with tempfile.TemporaryDirectory() as folder:
            report_path = Path(folder) / "report.json"
            command = [sys.executable, str(ROOT / "scripts/checks/release_acceptance.py"),
                       "--mode", "fixture", "--report", str(report_path)]
            for label, path, value, expected in cases:
                with self.subTest(case=label):
                    report = copy.deepcopy(self.report)
                    parent = report
                    for part in path[:-1]:
                        parent = parent[part]
                    parent[path[-1]] = value
                    report_path.write_text(json.dumps(report), encoding="utf-8")
                    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(expected, result.stdout)
                    self.assertNotIn("CHECKLIST TEST PASS", result.stdout)
