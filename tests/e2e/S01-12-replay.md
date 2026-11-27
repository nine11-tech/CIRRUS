# S01-12 synthetic teacher replay

Initial local verification on 2026-11-25 in `feat/S01-12-teacher-admin-ux`, based on `2f65efc498c8ad94cec05f1154488b52e57779d2`. The P2 correction was verified in the same checkout on 2026-11-26. The replay uses synthetic identities, attendance records and recognition outcomes throughout.

## Acceptance criteria

| Criterion | Evidence | Assessment |
| --- | --- | --- |
| AC1 — Replay the teacher journey with mock API responses | The [Playwright replay](../../apps/web/e2e/teacher-journey.spec.ts) exercised T01–T08 against same-origin MSW endpoints and compared the actual browser download to the canonical CSV byte-for-byte. The other browser cases exercised recognition recovery, successful retry through finalization, and module authorization. | Passed in the recorded local Chromium environment. |
| AC2 — Teacher and admin journeys, error paths and accessibility are shown in wireframes | The [storyboard](../../apps/web/s01-12/storyboard.md) maps T01–T08 and A01–A06 to the [teacher wireframes](../../apps/web/s01-12/wireframes/teacher-journey.svg), [administrator wireframes](../../apps/web/s01-12/wireframes/admin-journey.svg) and [error-state wireframes](../../apps/web/s01-12/wireframes/error-states.svg). The Step 4B design inspection covered the six corrections, including the distinct E05a/E05b errors, T07 return to review, and BR-09 traceability. | Design evidence is available for independent R3/R4 review. The administrator journey remains wireframe evidence, with administrator authorization conditional. |

The criteria are recorded in the [canonical backlog](../../docs/sprints/backlog.json).

## PR #96 review integrity corrections

Independent reproductions at `9ee9972` confirmed that finalization accepted a
missing reason and copied the review reason into the audit, a stale submission
could overwrite a newer review for the same result, and an unflagged detection
could receive a resolution. [Hamza’s review](https://github.com/nine11-tech/CIRRUS/pull/96#pullrequestreview-6079974634)

| Correction | Regression evidence |
| --- | --- |
| Finalization requires a separately entered, non-blank reason | The mock API rejects missing, empty, and whitespace-only reasons before changing attendance or audit. The audit retains both submitted reasons. Playwright verifies the reason starts empty, blank input keeps the dialog open and focuses the field, and the typed request carries the separately entered reason. |
| Initial and updated review saves require the expected revision | The mock API rejects malformed revisions and returns HTTP 412 on stale same-result submissions. Of two concurrent updates with the same revision, one succeeds and the other leaves the winning review and audit intact. Playwright loads the winning revision after a conflict and successfully submits again. |
| Each recorded flag for the current result has exactly one resolution | State tests reject missing, unexpected, duplicate, and wrong-result resolutions while preserving the saved review and audit. A manual absence can override proposed presence for an unflagged detection without a resolution. |

Anass’s retry regression still verifies that the successful retry has its own
result ID and that the browser can review and finalize it. The main replay
still matches the 235-byte reference CSV byte-for-byte. The mock workflow
uses page memory, with refresh and sign-out recovery limits documented alongside
the S01-08 HTTP workflow differences. [State tests](../../apps/web/tests/attendance-state.test.ts) · [Mock API tests](../../apps/web/tests/demo-api.test.ts) · [Playwright replay](../../apps/web/e2e/teacher-journey.spec.ts) · [Recovery and HTTP contract](../../apps/web/README.md#recovery-and-http-contract)

| Check | Result on 2026-11-26 |
| --- | --- |
| `npm run typecheck` | Passed both TypeScript configurations. |
| `npm run test:unit` | All 42 frontend tests passed across three files. |
| Production build | Passed. Vite reported its existing chunk-size warning at 674.39 kB minified and 238.04 kB gzipped. |
| `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e` | All five scenarios passed on Linux x86-64 in Chromium 156.0.8078.47 with Chromium sandboxing enabled. |
| `make validate` | Passed compilation, pin verification, and foundation validation. |
| `make test` | All 203 repository tests passed in the PR checkout. |
| `git diff --check` | Passed. |

## PR #96 retry correction

The state test and Chromium reproduced the completed → failed → successful retry sequence in one attendance session. Before the correction, the retry displayed `synthetic-result-1` while human review loaded `synthetic-failed`. The mock now derives the result ID from the submitted job ID, for example `demo-job-3-result`, and preserves the canonical fixture data. [P2 review](https://github.com/nine11-tech/CIRRUS/pull/96#pullrequestreview-6074325970) · [Mock attendance state](../../apps/web/src/mocks/attendance-state.ts)

The state regressions verify that new results invalidate prior reviews, stale submissions and confirmations are rejected, and repeated delivery preserves the current result and saved review. The browser regression saves an initial review, reopens the same attendance session, runs the failure and retry, and confirms that the displayed result, loaded review, and saved review share the retry ID before finalization. [State regressions](../../apps/web/tests/attendance-state.test.ts) · [Browser regression](../../apps/web/e2e/teacher-journey.spec.ts)

| Check | Result on 2026-11-26 |
| --- | --- |
| `make validate` | Passed compilation, pin verification, and foundation validation. |
| `make test` | All 203 repository tests passed. |
| `npm run test:unit` | All 39 frontend tests passed across three files. |
| `npm run typecheck` | Passed both TypeScript configurations. |
| Production build | Passed. The main JavaScript chunk was 672.97 kB minified and 237.65 kB gzipped. Vite reported its existing 500 kB chunk-size warning. |
| `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e` | All four Playwright scenarios passed in Chromium 156.0.8078.47. |

## Initial implementation checks

| Check | Result |
| --- | --- |
| Initial repository `make validate` with dependencies installed | Exit 2. Python compilation and dependency pin checks passed. The Markdown validator reported 50 broken references in Git-ignored `apps/web/node_modules/` package documentation. |
| Initial repository `make test` with dependencies installed | Exit 2. 202 tests ran, with two validator-related failures and one bootstrap error in `test_foundation`. Bootstrap also runs the validator in its temporary repository copy. |
| `make validate` and `make test` in a temporary source snapshot | Both exited 0. Repository validation and all 202 tests passed. The snapshot copied the current tracked and non-ignored untracked paths from `git ls-files` and excluded installed dependencies, build output and local artifacts. The validator, Makefile and CI workflow were preserved. |
| Final repository `make validate` with dependencies installed | Exit 0. Python compilation, pins and foundation validation passed. |
| Final repository `make test` with dependencies installed | Exit 0. All 203 tests passed, including the new path-scope regression and the three previously affected foundation tests. |
| Frontend `npm run typecheck` | Exit 0 for browser and Node/test TypeScript configurations. |
| Frontend `npm run test:unit` | Exit 0. Vitest 5.1.2 passed 37 tests across three files. |
| Frontend `npm run build` | Exit 0. Vite 8.3.8 transformed 94 modules and built in 184 ms. The main JavaScript chunk was 672.94 kB minified and 237.64 kB gzip. Vite warned that it exceeds the 500 kB minified threshold. Code splitting remains a future optimization. |
| Playwright teacher replay | Exit 0. Playwright 1.65.1 passed all three scenarios with one worker in 7.7 seconds. |

The final validator excludes only `apps/web/node_modules/` in addition to its existing exclusions, for both Markdown link checks and shell syntax checks. The regression test verifies that both checks still report errors under `apps/web/src/` and `docs/node_modules/`.

The build output contained the runtime synthetic roster. Inspection found neither test-only fixture filename, any of the 11 scripted review reasons, nor any of the six complete golden CSV rows. The published MSW worker in the installed package, the frontend public copy and the built copy were byte-identical. SHA-256 was `b6205da2a650334ba09a6b48f04e91a03e082f24b3d1428b995920b9ada4836d`.

### Browser environment and replay command

Kali GNU/Linux Rolling 2026.3, Linux x86-64 with glibc 2.43, Node.js 24.21.0 and npm 12.2.0. Playwright used the existing system Chromium 156.0.8078.47 at `/usr/bin/chromium`, with Chromium sandboxing enabled in the configuration. Vite preview ran on `127.0.0.1:4173`. Desktop replay used a 1280 × 720 viewport. The recovery test used a 390 × 844 viewport.

From `apps/web/` with the reviewed dependencies installed, rebuild and replay with:

```bash
npm run typecheck
npm run test:unit
npm run build
env -u NO_COLOR CIRRUS_CHROMIUM_PATH=/usr/bin/chromium \
  ./node_modules/.bin/playwright test e2e/teacher-journey.spec.ts \
  --workers=1 --trace on --reporter=line
```

### Download comparison

Playwright waited for the actual browser download, checked the suggested filename `attendance.csv`, and compared the raw bytes with [expected-reviewed.csv](../fixtures/attendance/expected-reviewed.csv). The equality assertion passed. The fixture and matching download were 235 bytes. The fixture SHA-256 was `ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.

| Official roster order | Final status |
| --- | --- |
| SYN-003 | P |
| SYN-001 | P |
| SYN-006 | A |
| SYN-002 | P |
| SYN-005 | P |
| SYN-004 | A |

The four present and two absent decisions came from human review. The positive browser case withheld one individual absence confirmation, observed validation, confirmed it, and then finalized. The state and API tests cover individual confirmations and reasons, stale-review rejection, unresolved detections, finalization guards, BR-09 audit records and authorized CSV export under the [attendance rules](../../docs/domain/attendance-rules.md).

### Authorization and recovery

- **Browser authorization.** The unassigned synthetic teacher saw no assigned module. After sign-out, a permitted synthetic identity opened the module and official six-person roster. The positive replay downloaded CSV following finalization.
- **API authorization.** The unit tests exercised denied and premature export and fail-closed handling of unmatched demo requests. The earlier Step 5F browser check observed MSW registration and same-origin interception. It returned 401 for an unauthenticated roster request and 409 for premature CSV. Unmatched same-origin and cross-loopback demo requests returned 404 without reaching either server.
- **Recognition recovery.** The browser exercised failed and incomplete recognition and the return to sample selection. After a failed result, the selected scenario was retained and the review action was unavailable. A zero-face result opened manual review, showed no preselected absence confirmations and required a manual verification reason before advancing.

### Keyboard accessibility and mobile reflow

- Tab reached the skip link and Enter moved focus to the main landmark. The replay asserted focus on the module, roster, human-review, export and reset sign-in headings at their corresponding transitions.
- An unconfirmed absence focused the error summary. Its link moved focus to the individual confirmation control, which the test selected with Space.
- The confirmation dialog initially focused Cancel. Escape closed it and returned focus to the launch button. Back to review was a separate action and preserved the tested draft reason and confirmation.
- At 390 × 844 CSS pixels the manual-review validation screen had no document-level horizontal overflow. The assertion covered this viewport and screen. Screen-reader announcements, full keyboard-only completion, zoom and text resizing, contrast across every state, other browsers and physical mobile devices remain unverified. These checks do not establish WCAG conformance.

## Synthetic screenshot evidence

Three reviewed JPEG frames from the passing Playwright traces are stored locally in `tests/e2e/S01-12-evidence/`. The directory is scoped to local evidence. Raster captures and raw traces stay Git-ignored under the repository's artifact policy. The replay report and the scoped ignore file are versionable.

| Local file | Trace moment | SHA-256 |
| --- | --- | --- |
| `desktop-finalized.jpg` | T08 authorized CSV export, showing the six official rows | `1cfaf04b3496ac1d3c1e4ea55e8ac75256a8a5bd6805f85ae6f2ca725da8752e` |
| `confirmation-dialog.jpg` | T07 confirmation dialog before the test exits it with Escape | `10c340bc3216cc77c8da92f14b73563027d85919c03edc46c33dc33e786b13a6` |
| `mobile-manual-review.jpg` | T06 phone-width manual verification error summary | `0a413ff985dafd0d5cbb9f089d2fa56c3b3ebfe9dcf7084dc1340707f4e60b7c` |

To reproduce the captures, run the replay with tracing enabled and inspect the screencast frames in the corresponding ignored Playwright trace archives. The JPEGs are viewport captures from the recording. The desktop export and finalization-dialog frames supplement the assertions, which establish exact byte equality and keyboard focus.
