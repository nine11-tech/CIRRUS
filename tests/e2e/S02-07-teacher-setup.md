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

## Automated validation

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

## Final Git verification

- `HEAD` and the local `origin/dev` ref both pointed to
  `97be8b7fd29882713fa5d1a8aa2d65b0c8e1cda8`. No integration merge was required.
- The change set contained 12 modified files and 4 new files relative to
  `HEAD`. `git diff --check` passed.
