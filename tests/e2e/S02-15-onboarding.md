# S02-15 independent onboarding rehearsal

[S02-15 / GitHub issue #33](https://github.com/nine11-tech/CIRRUS/issues/33) · Owner R1 · P1 · 2 story points · Dependencies none

## Acceptance criteria

- AC1: Run a clean onboarding rehearsal for the UI profile and document expected results.
- AC2: A teammate other than the owner follows the onboarding steps without help.

**AC1 PASSED in the recorded environment.** The clean install, frontend
checks, dev-server journey, and both byte-for-byte CSV comparisons succeeded.

**AC2 accepted as a documented deviation.** Abderrahman (`ChAoUiv04sh`), the
S02-15 owner, [accepted the deviation on 2026-12-11](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7632905630).
Anass (`nine11-tech`) [confirmed it for the team on 2026-12-13](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7679651745).
[Hamza (R3)](#hamzas-ai-assisted-rehearsal) ran commit `54a583d` with 60/60 unit
tests and 24/24 E2E tests passing. The walkthrough yielded 4 P and 2 A, and the
235-byte CSV matched `expected-reviewed.csv` with `cmp` exit 0.
The run was Codex-assisted, and no independent human supervision was recorded.
The original "without help" wording was not literally passed.

## AC2 scope decision for independent review

| Field | Record |
| --- | --- |
| Team decision and date | On 2026-12-05, the team collectively approved an independently supervised, AI-assisted Codex clean-room rehearsal as an alternative AC2 verification method for S02-15. |
| Approval source | R1 (Abderrahman Chaoui), S02-15 owner and decision-log maintainer, directly confirmed the collective decision for this preparation. Individual approvals and course-lead approval are unrecorded. |
| Original criterion | A teammate other than the owner follows the onboarding steps without help. |
| Rationale for review | A fresh checkout at the fixed baseline, a pinned install, recorded command outcomes and an exact fixture comparison let a reviewer judge whether the written guide is reproducible. Independent supervision is part of the team-approved alternative. |
| Supporting evidence | The [initial rehearsal](#initial-linked-worktree-rehearsal-environment), [Ismail's reported second rehearsal](#ismails-reported-second-ai-assisted-rehearsal), [focused setup validation](#focused-validation-of-the-readme-follow-up), [Khalid's R2-session rehearsal](#khalids-r2-session-technical-rehearsal), [Ismail's manual walkthrough](#ismails-december-10-manual-walkthrough), and [Hamza's AI-assisted rehearsal](#hamzas-ai-assisted-rehearsal) document the technical outcomes. |
| Independent supervision | The second run's transcript identifies the simulation as R1-operated and AI-assisted. Ismail (R5) reported its results. A named independent supervisor, an observation record, and manual participation are unrecorded. Khalid's R2 report likewise leaves live human supervision and manual participation unverified. Hamza's R3 run also recorded no independent human supervision. |
| Separate scope review | Abderrahman (`ChAoUiv04sh`), the S02-15 owner, [accepted the documented deviation on 2026-12-11](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7632905630) for Hamza's rehearsal at `54a583d`. Anass (`nine11-tech`) [confirmed it for the team on 2026-12-13](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7679651745). |

The [decision and risk log](../../docs/sprints/S01-01-scope-and-work-packages.md#4-decision-and-risk-log)
records S01-01-Q07 as resolved for Sprint 2 by documented deviation. The
independent supervision required by the 2026-12-05 alternative was never
demonstrated.

## Initial linked-worktree rehearsal environment

- Date 2026-12-04. Repository `nine11-tech/CIRRUS`. Freshly fetched
  `origin/dev` baseline `bb8d8554ba12afa8c9f661d7de36f7f0166fbabc`.
- Tested revision was that baseline plus the uncommitted S02-15 documentation
  on `docs/S02-15-onboarding`. The open heads of PR #117 and PR #125 were
  outside the baseline ancestry.
- Fresh linked worktree with no frontend `node_modules`, `dist`, Playwright
  output, or other ignored frontend artifacts at the start. The npm cache and
  browser context were new. The runtime archives were downloaded and verified
  following the [guide](../../apps/web/README.md). The system runtimes were
  left intact.
- Kali GNU/Linux Rolling 2026.3, Linux x86-64, glibc 2.43. Node.js 24.21.0 and
  npm 12.2.0 installed in a temporary directory. Distro Chromium
  156.0.8078.79 at `/usr/bin/chromium`, with `chromiumSandbox: true` and
  a regular user. Git, Bash and the distribution Chromium were already available.
- Tests and the walkthrough used synthetic MSW fixtures on loopback. The
  walkthrough used headless Chromium to drive the documented visible controls
  on the dev server and save the real browser download.

## Expected and actual results

| Command or action | Exit | Expected and observed result |
| --- | ---: | --- |
| `git fetch --no-tags origin dev` | 0 | The remote branch matched the baseline above. |
| Chromium path, executable and version checks | 0 | System Chromium 156.0.8078.79 was available. |
| Runtime download and `sha256sum --check -` for both archives | 0 | Node and npm archives matched the guide's checksums. |
| `node --version`, `npm --version`, and the exact version assertions | 0 each | `v24.21.0` and `12.2.0`. |
| `npm ci` | 0 | Installed the locked dependency tree from an empty npm cache. npm reported 95 packages added and advertised a newer npm patch. The rehearsal stayed on 12.2.0. |
| `npm run typecheck` | 0 | Both TypeScript configurations passed. |
| `npm run test:unit` | 0 | 42 tests passed in 3 files. |
| `npm run build` | 0 | Vite 8.3.8 wrote `dist/`. The main JavaScript chunk was 674.39 kB, 238.04 kB gzipped. Vite emitted its 500 kB warning. |
| `npm run test:e2e` with `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium` | 0 | 5 tests passed using the sandboxed Chromium and Vite preview on port 4173. The [teacher test](../../apps/web/e2e/teacher-journey.spec.ts) compared the actual Playwright download bytes to the golden fixture. |
| `npm run dev` | Ran until Ctrl+C | Vite printed `http://127.0.0.1:5173/`. Chromium received HTTP 200 and the local service worker was active. The terminal returned exit 1 on the intentional interrupt. |
| Dev-server browser walkthrough | 0 | Synthetic teacher opened the six-student roster. Mixed detections advanced through Queued and Processing to Completed. Four flags and six individual decisions were reviewed, two absences were confirmed, and the finalization reason was entered separately. The summary was 4 P and 2 A. The authorized export was read-only and **Reset demo** returned to sign-in. |
| `cmp` on the dev-server browser download and the golden fixture | 0 | Actual `attendance.csv` matched all 235 bytes, including the header and six rows in official order. |

The downloaded file and [golden fixture](../fixtures/attendance/expected-reviewed.csv)
both had SHA-256 `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.

## Repository validation

Repository checks used Python 3.14.10 rather than the pinned host
Python 3.12.3, with the hash-locked contract tools
installed in a separate virtual environment. The pinned Terraform 1.17.1
archive checksum matched the one in the Foundation workflow.

| Check | Exit | Result |
| --- | ---: | --- |
| `python3 -m pip install --require-hashes -r tests/contracts/requirements.lock` | 0 | Installed the locked validation dependencies. |
| `make validate` before Terraform setup | 2 | The Swift contract check required Terraform 1.17.1. |
| `make validate` with Terraform during editing | 2 | The Markdown validator found the link to this evidence file before the file was created. |
| `make validate` with Terraform and the full documentation change | 0 | Roadmap, Markdown links, locks, infrastructure fixtures, contracts and Kafka catalogue passed. |
| `make test` before Terraform was on PATH | 2 | Of 768 tests, 9 Swift contract tests failed because Terraform was missing and 73 were skipped. |
| `make test` with Terraform on PATH | 0 | 695 passed and 73 opt-in checks were skipped out of 768 total. The skips were 64 PostgreSQL and 9 pinned CPU model checks. |
| `make ci` | 0 | Locks, lint, secret scan and tests passed. |
| `make ci-fixtures` | 0 | The passing fixture and deliberately invalid controls produced their expected results. |
| `git diff --check HEAD` | 0 | Tracked changes passed whitespace checks. |
| `git apply --check --whitespace=error-all` on the complete diff against the baseline files | 0 | All three documents, including this new file, passed whitespace and applicability checks. |

The restricted execution environment initially blocked the Git metadata write
(fetch exit 255) and outbound DNS for the runtime checks (curl exit 6). Those
preliminary operations succeeded with the required execution permissions. After
shutdown, loopback checks on ports 5173 and 4173 returned curl exit 7, confirming
both frontend listeners had stopped. The frontend check covers
this Linux x86-64 Chromium combination and synthetic data. Other operating
systems, browsers, physical devices, and live infrastructure remain unverified.
The demo stores state in browser page memory. Reloading resets the session.

## Ismail's reported second AI-assisted rehearsal

Ismail (R5) reported a second clean-room rehearsal conducted on 2026-12-04.
The retained transcript describes an R1-operated, AI-assisted simulation in an
isolated fresh clone at detached baseline
`bb8d8554ba12afa8c9f661d7de36f7f0166fbabc` with the supplied S02-15 review diff
applied. The checkout used its own object store, an empty npm cache and a fresh
Chromium browser context. The run used Kali Linux x86-64, Chromium 156.0.8078.79,
Node.js 24.21.0 and npm 12.2.0.

| Check | Exit | Observed result |
| --- | ---: | --- |
| Initial Node download in the restricted shell | 6 | DNS resolution failed before runtime installation. |
| Pinned setup and `npm ci` after HTTPS access was available | 0 | Both archive checks passed and npm installed 95 locked packages. |
| Typecheck, unit tests and build | 0 each | Both TypeScript configurations passed, 42/42 unit tests passed in 3 files, and Vite built with its documented chunk warning. |
| `npm run test:e2e` | 0 | All 5/5 Playwright tests passed in sandboxed Chromium, including the byte comparison of the actual browser download. |
| Headed desktop walkthrough | 0 | Playwright operated the documented controls. MSW was active at sign-in. Mixed detections advanced from Queued to Processing to Completed. The teacher reviewed four detections and six decisions, confirmed both absences and supplied a separate finalization reason. |
| Desktop CSV comparison | 0 | The six read-only rows showed 4 present and 2 absent. The downloaded `attendance.csv` matched all 235 bytes of the golden fixture. |
| Reset and shutdown | 130 on Ctrl+C | Reset returned to Teacher sign-in. Both frontend ports were closed after shutdown. |

The run logged a non-blocking `/favicon.ico` 404. It exposed two gaps in the
[onboarding guide](../../apps/web/README.md). A runtime setup or version check
could fail without preventing the rest of a pasted block from running, and
the DNS guidance pointed to `npm ci` even when the runtime download had failed.
The command and browser transcripts record the results above. The saved browser
download was checked against the repository fixture during local preparation.
The rehearsal's local Git snapshots show that existing worktree registrations
and refs were preserved. The rehearsal left PRs #117 and #125 untouched.

## Focused validation of the README follow-up

On 2026-12-05, the amended setup block was exercised in the documented
interactive Bash shell in the isolated clone. The successful install used
fresh HTTPS downloads and a new npm cache. During local acceptance preparation,
both Bash blocks and the README were matched against the retained validation
inputs before reusing those results. The checksum, version and dependency-install
errors were injected to exercise the failure and retry paths.
Two additional focused checks during acceptance preparation exercised DNS and
checksum failures at the npm archive step.

| Scenario | Exit | Observed result |
| --- | ---: | --- |
| Fresh pinned setup and `npm ci` | 0 | Both archive checks and both version checks passed. npm installed 95 packages. |
| Actual restricted-shell DNS failure during Node download | 6 | The dedicated setup shell exited before `npm ci`. |
| Simulated corrupt Node archive | 1 | The checksum check failed and the shell exited before `npm ci`. |
| Simulated DNS failure during npm archive download | 6 | The shell exited before `npm ci` after the Node archive check passed. |
| Simulated corrupt npm archive | 1 | The npm checksum check failed and the shell exited before `npm ci`. |
| Simulated Node version mismatch | 1 | The version assertion failed before `npm ci`. |
| Simulated npm version mismatch | 1 | The version assertion failed before `npm ci`. |
| Simulated `npm ci` failure after successful setup | 42, then 0 | The same setup shell remained open, and retrying `npm ci` there succeeded. |

The revised guide directs developers to restart the complete runtime setup
after a runtime download failure and to retry `npm ci` in the same shell
after a dependency-install failure. These focused checks cover the changed
setup instructions. The full frontend and backend suites were outside this
follow-up's validation scope.

## R5 verification after S02-07 integration

On 2026-12-05, Ismail (R5) reported independent technical
verification of PR #126 at `35c856d` and its merge simulation
with dev `42a1fa6`.

| Check | Original PR | Integrated dev |
| --- | --- | --- |
| Unit tests | 42 passed in 3 files | 60 passed in 4 files |
| Playwright | 5 passed | 24 passed |
| Golden CSV comparison | Exit 0 | Exit 0 |
| `make setup validate` | PASS | PASS |
| `make ci` | PASS | PASS |

R5 reported a fresh Debian trixie container, a regular user,
system Chromium 156 and an enabled browser sandbox. The pinned
runtime checks and clean installation of 95 packages succeeded.

The integrated walkthrough exposed the obsolete module label.
The correct label is `Synthetic module`. The remaining walkthrough
and golden CSV comparison succeeded according to R5.

These results are attributed to R5's review. They are distinct
from the earlier AI-assisted rehearsal. R5 confirmed participation
in that earlier rehearsal and clarified that his approval does
not establish independent supervision or separate scope acceptance.

That review preceded the owner's AC2 acceptance. In his later PR comment,
Ismail clarified that his earlier verification was assistant-run in his session.

## Integrated onboarding correction validation

On 2026-12-05, R1 performed AI-assisted technical validation
using Codex in an isolated source copy of onboarding HEAD
`35c856d9c4cc389e0349dafba4e5f575d658158d`, integrated with
dev `42a1fa6d6dbe502e443715aa5105b6ab9ee724d5` and the local
documentation corrections.

This was R1 technical validation, not independent AC2 execution.

Environment: Kali rolling 2026.3, Linux x86-64, regular user,
Node.js 24.21.0, npm 12.2.0, Chromium 156.0.8078.79 with
sandbox enabled, Python 3.14.10 and Terraform 1.17.1.
The Python version differs from the pinned host Python 3.12.3.

| Check | Exit | Observed result |
| --- | ---: | --- |
| Pinned runtime setup and clean npm ci | 0 | Both checksum and version checks passed; 95 packages installed. |
| npm run typecheck | 0 | Both TypeScript configurations passed. |
| npm run test:unit | 0 | 60 tests passed across four files. |
| npm run build | 0 | Largest JS chunk: 684.24 kB minified, 241.29 kB gzipped. Nonfatal Vite warning retained. |
| npm run test:e2e | 0 | 24 browser tests passed. |
| Corrected headed walkthrough | 0 | Current official roster, provenance, session-bound roster and human review verified. |
| CSV comparison | 0 | Four present, two absent; exact 235-byte match. |
| make validate | 0 | All final foundation validators passed. |
| make test | 0 | 695 passed, 73 opt-in skips, 768 total. |
| S01-01 acceptance verifier | 0 | A01-A05 passed against historical ref ee660c1. |
| S01-01 targeted tests | 0 | 55 tests passed. |
| Raw clean-clone audit | 1 | 61 credential-assignment review records. |
| Security reconciliation | 0 | All 23 distinct path/fingerprint pairs matched the existing dev allowlist; none unmatched. |
| Worktree preservation | 0 | Original index, all 326 tracked file hashes and both diffs preserved during execution. |

The browser download and golden fixture both had SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.

The walkthrough used the corrected Synthetic module label,
View current official roster, Back to modules, and the
session-bound attendance workflow. The demo was reset and
both frontend listeners were stopped afterward.

Initial restricted execution encountered DNS, missing Python
dependencies, loopback restrictions and missing Terraform.
The final successful runs used hash-locked Python dependencies,
the checksum-pinned Terraform CLI and required execution access.
The opt-in skips cover 64 PostgreSQL and nine CPU model checks.
A fresh full make ci run was not reported in this execution.

The raw clean-clone audit scanned the working tree and HEAD
history, not the complete pending merge ancestry. Its nine
working-tree records and 52 historical records corresponded
to previously reviewed OpenAPI and Compose path/fingerprint pairs.
The existing allowlist matched dev byte for byte. No allowlist
entries or scanner settings were changed. This reconciliation
does not replace the official CI secrets gate on the published
revision.

Validation covered synthetic fixtures only.

## Khalid's R2-session technical rehearsal

On 2026-12-07, Khalid (R2, Local Cloud / IaC) reported an independent
technical reproduction at PR #126 commit
`1be3d9733cc00bdf03a6fd2ed585f6d9184488fe`. A fresh standalone clone was
seeded from the local repository, then the PR head was fetched directly from
GitHub and checked out detached. The checkout started without frontend
artifacts and used a fresh runtime directory and empty npm cache. The
environment was Kali GNU/Linux Rolling 2026.1 on x86-64, Node.js 24.21.0,
npm 12.2.0, and system Chromium 147.0.7727.101 as a regular user with the
sandbox enabled. The headed walkthrough used display `:0.0` and a fresh
browser context. The rehearsal used synthetic fixtures and covered the
frontend. Foundation and backend suites were outside its scope.
[Khalid's exact report on PR #126](https://github.com/nine11-tech/CIRRUS/pull/126#issuecomment-7490655525)

| Check | Exit | Reported result |
| --- | ---: | --- |
| Pinned runtime setup and `npm ci` | 0 each | Archive checksums and version checks passed. npm installed 95 packages. |
| Typecheck, unit tests and build | 0 each | Both TypeScript configurations passed. 60/60 unit tests passed in four files. Vite built with the documented chunk-size warning. |
| `npm run test:e2e` with system Chromium | 0 | 24/24 tests passed in 26.4 seconds, including a byte-for-byte browser-download check. |
| Separate headed walkthrough | 0 | Current and session-bound rosters displayed six students. The mixed sample progressed from Queued to Processing to human review. Four detections and six decisions were reviewed, both absences confirmed, and a separate finalization reason supplied. Export showed six read-only rows, with 4 P and 2 A. Reset returned to sign-in and Vite was stopped. |
| `cmp` of the walkthrough download and golden CSV | 0 | Exact match across 235 bytes, with a header and six official-order rows. |

Both CSV files had SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.

The assistant operated the run in Khalid's R2 session, independently of R1's
execution environment and without execution-time technical help from R1 or R5.
Existing browser test source informed the locators. A temporary Playwright
script used the visible browser controls for the separate headed walkthrough.
Application source was unchanged, and the script made no direct API calls in
place of UI actions. Khalid's personal unaided execution and live independent
human supervision or manual participation remain unverified.

## Ismail's December 10 manual walkthrough

Ismail (R5) ran every command and made every browser click himself from a
fresh clone at `54a583d`. He received AI help throughout, including step-by-step
guidance and help spotting two entry mistakes. He received no human help.
[Ismail's completed checklist](https://github.com/nine11-tech/CIRRUS/pull/126#issuecomment-7572557971)

The automated tests ran on an Ubuntu Server 24.04 VM, outside the guide's
verified environments. He ran section 4 in Chrome on the macOS host over an
SSH tunnel, then copied the download back to the VM with `scp` for comparison.
He reported 60/60 unit tests, 24/24 browser tests, 4 P and 2 A, and an exact
235-byte match against `expected-reviewed.csv` with `cmp` exit 0 and SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.
Anass [accepted the technical results on 2026-12-10](https://github.com/nine11-tech/CIRRUS/pull/126#pullrequestreview-6282017982).
The walkthrough provides technical evidence. It does not establish an unaided
run or independent human supervision.

## Hamza's AI-assisted rehearsal

On 2026-12-11 at 19:56 UTC, Hamza (R3) reported a rehearsal at commit
`54a583db9e3d73be636a53d6f27d2c5224eb6bb1`. The environment was Ubuntu
26.04.1 under WSL on x86-64, Node.js 24.21.0, npm 12.2.0, and headless
Chromium 159.0.8154.6 with the sandbox enabled.
[Hamza's report on #33](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7632802594)

| Check | Reported result |
| --- | --- |
| `npm ci` | PASS. npm installed 95 packages. |
| `npm run typecheck` | PASS. |
| `npm run test:unit` | 60/60 tests passed. |
| `npm run build` | PASS, with a non-blocking bundle-size warning. |
| `npm run test:e2e` | 24/24 Playwright tests passed. |
| Browser walkthrough | PASS. The summary was 4 P and 2 A. |
| `cmp` of the download and `expected-reviewed.csv` | Exit 0. The CSV was 235 bytes. |

The downloaded CSV had SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.

The Snap Chromium installation was interrupted, so the run used the cached
Chromium. Two selector errors in Hamza's own automation were corrected. They
require no guide change. Hamza declared the run AI-assisted with Codex, with
no independent human supervision recorded.

## Hamza's reported checklist

The entries below reflect only what
[Hamza reported on #33](https://github.com/nine11-tech/CIRRUS/issues/33#issuecomment-7632802594).

- Teammate, role and date: Hamza (R3), 2026-12-11. Codex-assisted, with no independent human supervision recorded.
- Tested commit and documentation patch SHA-256, if applicable: `54a583db9e3d73be636a53d6f27d2c5224eb6bb1`. No documentation patch reported.
- OS, CPU, Node and npm versions, Chromium version/path, and sandbox status: Ubuntu 26.04.1 WSL, x86-64, Intel i5-8350U, Node.js 24.21.0, npm 12.2.0, headless Chromium 159.0.8154.6 (cached; path not reported), sandbox enabled.
- Starting checkout, cache and browser profile conditions: not reported.
- [x] Verify the runtime versions and run `npm ci`. Record exits and observations: Node.js 24.21.0 and npm 12.2.0. `npm ci` PASS, 95 packages installed.
- [x] Run typecheck, unit tests, build and browser tests. Record exits and test counts: typecheck PASS, 60/60 unit tests, build PASS with a non-blocking bundle-size warning, 24/24 Playwright tests.
- [ ] Start Vite, sign in, inspect both official rosters, and advance Mixed detections to human review. Vite startup, sign-in, roster provenance and status transitions: not reported.
- [ ] Review all four detections and six student decisions, confirm both absences, and finalize with a separate reason. Step details were not reported. Hamza reported browser walkthrough PASS, 4 P and 2 A.
- [ ] Verify six read-only export rows and download `attendance.csv`. The read-only row check was not reported. The download matched `expected-reviewed.csv`: `cmp` exit 0, 235 bytes, SHA-256 `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.
- [ ] Reset the demo and stop Vite. Reset and shutdown: not reported.
- Assistance received, including any AI or human help (write “none” if applicable): AI-assisted with Codex. No independent human supervision was recorded.
- Failures, recovery steps and skipped steps: The Snap Chromium installation was interrupted, so the cached Chromium was used. Two selector errors in Hamza's own automation were corrected, requiring no guide change.

## Independent teammate checklist

Start with a fresh clone, check out the exact revision under review, and
record `git rev-parse HEAD`. Use the specified PR commit while the PR is open
or the specified `dev` commit after merge. For an uncommitted review
candidate, record the base commit and the applied documentation patch's
SHA-256. Use the [onboarding guide](../../apps/web/README.md) on your own.
Perform section 4 with the browser controls yourself. Record steps actually
performed, outcomes, and any assistance received.

- Teammate, role and date: ____________________
- Tested commit and documentation patch SHA-256, if applicable: ____________________
- OS, CPU, Node and npm versions, Chromium version/path, and sandbox status: ____________________
- Starting checkout, cache and browser profile conditions: ____________________
- [ ] Verify the runtime versions and run `npm ci`. Record exits and observations: ____________________
- [ ] Run typecheck, unit tests, build and browser tests. Record exits and test counts: ____________________
- [ ] Start Vite, sign in, inspect both official rosters, and advance Mixed detections to human review. Record roster provenance and status changes: ____________________
- [ ] Review all four detections and six student decisions, confirm both absences, and finalize with a separate reason. Record the observed P/A total: ____________________
- [ ] Verify six read-only export rows and download `attendance.csv`. Record the `cmp` exit against `expected-reviewed.csv`, download byte count and SHA-256: ____________________
- [ ] Reset the demo and stop Vite. Record observations: ____________________
- Assistance received, including any AI or human help (write “none” if applicable): ____________________
- Failures, recovery steps and skipped steps: ____________________
