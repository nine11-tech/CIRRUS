# S02-07 teacher setup and official roster

Issue #25. Branch `feat/S02-07-teacher-ui` starts from `origin/dev` at
`97be8b7fd29882713fa5d1a8aa2d65b0c8e1cda8`. The canonical backlog records no
dependencies. [Backlog](../../docs/sprints/backlog.json)

## Acceptance criteria

| Criterion | Implementation and evidence |
| --- | --- |
| Render login, roster and module screens against example API responses | The synthetic teacher picker starts the replay. Auth `/me` supplies the displayed subject and project, Students supplies the authorized module list, and the selected module's current official roster includes its source, capture time, snapshot, version, count and ordered students. [Setup UI](../../apps/web/src/features/attendance/TeacherSetup.tsx) · [Replay](../../apps/web/src/features/attendance/TeacherReplay.tsx) · [Browser checks](../../apps/web/e2e/teacher-setup.spec.ts) |
| Loading, empty and error states are usable | Setup announces pending reads and prevents duplicate submissions. Empty identities and modules have dedicated messages. A 401 returns to sign-in and clears protected state. A setup 403 discards the denied data and returns to a permitted selection. A 404 offers a return to modules. Transient read failures and MSW startup failures have explicit retries. In-flight roster reads are discarded after leaving the view, signing out or losing authorization. [Replay](../../apps/web/src/features/attendance/TeacherReplay.tsx) · [Startup](../../apps/web/src/App.tsx) · [Browser checks](../../apps/web/e2e/teacher-setup.spec.ts) |

## Synthetic API scope

- MSW serves GET `/api/v1/auth/me`, GET `/api/v1/students/modules`, and GET
  `/api/v1/students/modules/{module_id}/rosters/current`. The example requests
  carry an in-memory synthetic bearer and a per-request `X-Correlation-ID`.
  The handlers use the existing synthetic grant catalog and full project scope.
  [Auth OpenAPI](../../contracts/http/v1/auth.openapi.json) · [Students OpenAPI](../../contracts/http/v1/students.openapi.json) · [MSW handlers](../../apps/web/src/mocks/handlers.ts)
- Current-roster discovery is read-only. **Load sessions** still opens the exact
  session snapshot for the attendance replay. A Vitest fixture publishes a
  different current roster and verifies the earlier session roster stays
  bound to its original version and students.
  [API checks](../../apps/web/tests/teacher-setup-api.test.ts)
- Live Keystone and Students integration are not claimed. Keystone remains the
  identity authority. The demo starts a page-local synthetic session and uses
  fixture data. Authorization in deployment belongs to the owning services.
  The tests use synthetic student names and IDs.

## Review corrections

- Students applies the `students.read` grant when listing caller-visible modules.
  Auth `/me.module_ids` provides the broader assignment scope in the verified
  project. Setup passes that scope from the `/me` response into the listing
  request, accepts an empty list or other subset, and rejects the entire
  listing if an unexpected module is present. These reads are separate. A
  scope change between them can produce a controlled error. Signing out and
  back in obtains a fresh scope. The resource services enforce authorization on
  every request. [Auth scope](../../services/auth/http.py#L96) ·
  [Students module list](../../contracts/http/v1/students.openapi.json#L271) ·
  [Frontend validation](../../apps/web/src/api/teacher-setup-contract.ts#L67)
- Loading sessions or opening a session roster clears earlier session metadata
  before the request. On setup 403, the UI returns to the module selector
  with no active module or session. A transient failure keeps the selected
  module and offers a fresh read. Changing modules discards the old retry.
  Returning from the current roster requires a fresh session read.
  [Replay state handling](../../apps/web/src/features/attendance/TeacherReplay.tsx)

## Positive and negative cases

- The API suite checks verified identity, permitted modules, request and response
  correlation, official roster provenance and order, missing and denied
  rosters, revoked sessions and cross-project denial. It also rejects a
  Students response that mixes a permitted module with an out-of-scope module
  and accepts an empty Students list for the same verified identity.
- It rejects invalid roster IDs, assertions, dates, duplicate students, empty
  successful roster arrays and mismatched bindings. It exercises network and 503 retry.
- Chromium covers the keyboard flow at 320 px, both empty lists, roster 401,
  403 and 404 recovery, network and 503 retry, pending announcements, duplicate
  submission prevention, cancellation on navigation, sign-out and expiry, and
  retrying startup. It verifies that a session reload removes old data while
  pending, a 403 after a successful load clears the selection, a 503 retries
  with fresh session data, roster denials do not restore earlier sessions,
  and changing the module discards a failed session-roster retry.
- The existing S01-12 browser suite covers mandatory human decisions,
  finalization, result and review recovery, and a byte-for-byte comparison
  of the exported CSV. [Attendance browser checks](../../apps/web/e2e/teacher-journey.spec.ts)

## Original automated validation

After the P2 corrections, frontend commands ran in a temporary source copy using the existing locked
packages from the S01-12 checkout. The lockfile entries matched; no packages
were installed. The run used Node 24.22.2, npm 12.2.0 and Chromium 156.0.8078.79.
Repository commands used the existing virtual environment and Terraform 1.17.1.

| Command | Result |
| --- | --- |
| `npm run typecheck` | Passed both TypeScript configurations. |
| `npm run build` | Passed. Vite retained its chunk-size warning at 684.24 kB minified. |
| `npm run test:unit` | 58 passed across four files, including 16 S02-07 cases. |
| `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e` | 22 passed, including 17 S02-07 scenarios and all five existing attendance scenarios. |
| `make validate` | Passed. |
| `make test` | 697 discovered, 624 passed, 73 opt-in checks skipped (64 PostgreSQL and nine CPU model tests), zero failures or errors. |
| `make ci` with local Docker images only | Passed locks, lint, secrets and tests. Docker ran with `--pull=never`. |
| `git diff --check` | Passed. |

## Independent R5 validation of `3ebeaf2`

Ismail reviewed `3ebeaf249cbccd1546a1ea68db677d4c3354b5c9` on December 4, 2026.
His Linux run used the non-root `node:24.21.0-bookworm-slim` image for
`npm ci`, typecheck, Vitest (58 passed), and the production build (passed with
the chunk-size warning). Playwright 1.65.1 ran as `pwuser` with Chromium's
sandbox enabled in `mcr.microsoft.com/playwright:v1.65.1-noble`. All 22 tests
passed under the image's Node 26 and again under Node 24.21.0. Exact npm,
Chromium, and Node 26 patch versions were unreported.

R5 reported that `make setup validate` and all four `make ci` checks passed
with Python 3.12 and Terraform 1.17.1. Seven of 17 guard removals were caught
by the original suite. The four removals addressed below survived, and two
independent probes confirmed the unchanged client rejects the correlation
mismatches. [R5 review](https://github.com/nine11-tech/CIRRUS/pull/117#pullrequestreview-6181612211)

## Manual browser verification

Reported manual observations from December 3, 2026.

- The teacher sign-in screen rendered successfully. The teacher identity and
  project appeared, and authorized module selection worked.
- The current official roster displayed six synthetic students. It showed
  snapshot `synthetic-roster` v1, source `synthetic-administration`, and capture
  timestamp `2026-01-01T09:00:00Z`.
- The official order was `SYN-003`, `SYN-001`, `SYN-006`, `SYN-002`,
  `SYN-005`, `SYN-004`.
- Synthetic sample submission and human review worked. Attendance finalized
  with five present and one absent. `SYN-002` was absent.
- The exported CSV text matched the finalized UI and official roster order.
  The automated attendance test provides the byte-for-byte CSV evidence.
- The unassigned teacher saw the expected empty-state message, “No modules
  are assigned to this synthetic identity.” Previous roster and session data
  were absent.

### Manual environment

- `npm ci` installed 95 packages. npm reported zero vulnerabilities.
- The manual run used Node 24.22.2, npm 12.2.0, and Vite 8.3.8. npm reported
  `EBADENGINE` because the repository pins Node 24.21.0.
- Vite started successfully. The browser replay used synthetic API responses.

## Original Git verification

- `HEAD` and the local `origin/dev` ref both pointed to
  `97be8b7fd29882713fa5d1a8aa2d65b0c8e1cda8`. No integration merge was required.
- The change set contained 12 modified files and 4 new files relative to
  `HEAD`. `git diff --check` passed.

## PR #117 corrective validation

The corrective run started from a clean `feat/S02-07-teacher-ui` checkout at
`81f6bce28bf141c48dbf98bf7be390eb4fe95da5`. It includes the reviewed commit
`3ebeaf2` and the verified `dev` baseline `169c50806f2ea326b158bdb699ef31ffbdd246d9`.
The baseline includes the Heat lifecycle merge (PR #100) and the asynchronous
recognition worker merge (PR #114). Production files, contracts, and
dependency manifests and locks match the starting commit.

### Regression tests and mutations

Each required mutation removed one guard in a separate temporary source copy
and ran the corresponding new test. The API cases use real MSW responses and
alter only the header or body correlation field. The browser cases alter the
module binding in successful demo responses while preserving the remaining
session and roster fields.

| Regression test | Guard removed in the temporary copy | Result |
| --- | --- | --- |
| A valid HTTP 200 roster with a mismatched `X-Correlation-ID` returns `invalid_response`. | `setupRead` response-header comparison | The mutated client accepted the roster and the test failed. |
| An HTTP 404 roster error with the correct header and a mismatched body `correlation_id` returns `invalid_response`. | `isNotFoundError` body correlation comparison | The mutated client returned `not_found` and the test failed. |
| A session from another module is rejected and the session picker and roster action are absent. | `openSessions` selected-module comparison | The test failed because the rejection alert was absent. The captured page offered the foreign session for selection. |
| A session roster from another module is rejected before the roster renders or the teacher can continue to the recognition sample. | `openSessionRoster` selected-module comparison | The test failed because the rejection alert was absent. The captured page showed the roster and **Continue to sample**. |

[Vitest cases](../../apps/web/tests/teacher-setup-api.test.ts) · [Playwright cases](../../apps/web/e2e/teacher-setup.spec.ts)

### Cancellation race

A temporary Playwright probe held two current-roster reads independently. It
cancelled the first with **Back to modules**, opened a second read immediately,
and released a stale HTTP 401 from the first while the second was still pending.
The first signal was aborted. The loading announcement stayed visible, no
error or roster appeared, and releasing the second read displayed the roster
and cleared the announcement. All three repetitions passed. Removing the
request-ownership check in a separate copy made the announcement disappear
while the second read was pending, and the probe failed. The probe stayed in
the temporary copy. The run reproduced no defect in the existing implementation.

### Corrective command results

Frontend validation ran on Linux x86-64 in a temporary source copy using
checksum-verified Node 24.21.0, npm 12.2.0, Vitest 5.1.2, Vite 8.3.8,
Playwright 1.65.1, and system Chromium 156.0.8078.79 with its sandbox enabled.
`npm ci --offline --no-audit` installed 95 packages from the existing cache
using the unchanged lockfile. Repository validation used Python 3.14.10,
Terraform 1.17.1, and Docker Engine 29.10.1 for CI lint.

| Command | Result |
| --- | --- |
| `npm run typecheck` | Passed both TypeScript configurations. |
| `npm run test:unit` | 60 passed across four files, including 18 S02-07 tests. |
| `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e` | 24 passed, including 19 S02-07 scenarios and all five existing attendance scenarios. |
| `npm run build` | Passed with the existing Vite chunk-size warning. The largest minified chunk was 684.24 kB. |
| `make validate` | Passed. |
| `make test` | 738 discovered, 665 passed, 73 skipped, zero failures or errors. The skips cover 64 opt-in PostgreSQL checks and nine opt-in CPU model checks. |
| `make ci` | Locks, lint, secrets and tests passed. Docker lint used local images with `--pull=never`. |
| `git diff --check` | Passed. |

Validation covered synthetic browser fixtures and local adapters. Live cloud
deployment and live service integration remain outside this evidence. The
hosted workflow and `make ci` exclude frontend checks, which ran separately
in this corrective pass.
