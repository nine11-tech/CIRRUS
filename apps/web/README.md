# CIRRUS synthetic web onboarding

The S01-12 teacher replay uses synthetic identities, an official-roster fixture
and stored recognition outcomes. Mock Service Worker (MSW) serves the demo API
in the browser. This profile runs without OpenStack, Keystone, Swift, Kafka,
PostgreSQL, or backend credentials. Use the supplied fixtures throughout.

## 1. Prepare a clean checkout and Chromium

Use a fresh checkout of the revision being rehearsed and start in its repository
root. A clean run starts without `apps/web/node_modules`, `apps/web/dist`,
`apps/web/test-results`, or `apps/web/playwright-report`.

The verified environments include Kali rolling 2026.3 and, as reported by R5,
Debian trixie on Linux x86-64 with a regular user account and system Chromium.
The commands use Git, Bash, curl, tar with xz support, sha256sum, cmp, and
HTTPS access to nodejs.org and registry.npmjs.org. Use a desktop Chromium
session for the walkthrough. The browser suite runs headless. Other operating
systems and CPU architectures need their own verification.

Install Chromium and its runtime libraries using your distribution's package
manager if needed. On Kali, the package is available through
`sudo apt update && sudo apt install chromium`. Keep the package-managed
sandbox enabled and run Chromium as your regular user. Verify its path and
version in the shell you will use for the rehearsal.

On Ubuntu, Chromium is distributed as a Snap. Hamza reported that the Snap
installation was interrupted on WSL. He used an existing cached Chromium with
the sandbox enabled and reported its version. If using a cached executable,
set `CIRRUS_CHROMIUM_PATH` to its verified path.

```bash
export CIRRUS_CHROMIUM_PATH="${CIRRUS_CHROMIUM_PATH:-$(command -v chromium)}"
test -n "$CIRRUS_CHROMIUM_PATH" && test -x "$CIRRUS_CHROMIUM_PATH"
"$CIRRUS_CHROMIUM_PATH" --version
```

Playwright uses this executable with `chromiumSandbox: true`. If Chromium
reports a sandbox or namespace error, use a Linux session that permits the
distribution's Chromium sandbox. Keep Playwright's sandbox setting enabled.

## 2. Install the pinned runtime and dependencies

Use **Node.js 24.21.0** and **npm 12.2.0** as specified in
[`package.json`](package.json). The following Linux x86-64 setup installs both in
a new temporary directory. From the repository root, open a dedicated Bash
shell with error checking enabled. A failure during runtime setup closes this
shell before dependency installation.

```bash
bash --noprofile --norc -e -o pipefail
```

Run the setup block in that shell.

```bash
CIRRUS_ONBOARDING_DIR="$(mktemp -d)"
(
  cd "$CIRRUS_ONBOARDING_DIR"
  node_release=node-v24.21.0-linux-x64
  curl -fsSLO "https://nodejs.org/dist/v24.21.0/$node_release.tar.xz"
  curl -fsSLO https://nodejs.org/dist/v24.21.0/SHASUMS256.txt
  grep -F "  $node_release.tar.xz" SHASUMS256.txt | sha256sum --check -
  tar -xJf "$node_release.tar.xz"

  curl -fsSLO https://registry.npmjs.org/npm/-/npm-12.2.0.tgz
  printf '%s  %s\n' \
    6666b48816b39b86c3febac7b51a4ee4de6c5ca589c382ad8004b6b113f86677 \
    npm-12.2.0.tgz | sha256sum --check -
  mkdir -p npm bin
  tar -xzf npm-12.2.0.tgz -C npm --strip-components=1
  ln -s ../npm/bin/npm-cli.js bin/npm
)
export PATH="$CIRRUS_ONBOARDING_DIR/bin:$CIRRUS_ONBOARDING_DIR/node-v24.21.0-linux-x64/bin:$PATH"
export npm_config_cache="$CIRRUS_ONBOARDING_DIR/npm-cache"
hash -r
command -v node
command -v npm
node_version="$(node --version)"
npm_version="$(npm --version)"
printf 'Node.js %s\nnpm %s\n' "$node_version" "$npm_version"
test "$node_version" = v24.21.0
test "$npm_version" = 12.2.0

cd apps/web
set +e
set +o pipefail
npm ci
```

Expect `v24.21.0`, `12.2.0` and a successful install from
[`package-lock.json`](package-lock.json). Keep the same shell for the test and
startup commands.

## 3. Verify the frontend

Run from `apps/web` after installation. On 2026-12-21 at `8c59717`, all
80 Vitest tests across 5 files and all 45 Playwright tests passed.
[`make validate` also passed](../../docs/evidence/sprint-3/S03-03.md#verification)
from the repository root.

| Command | Expected result |
| --- | --- |
| `npm run typecheck` | Both TypeScript configurations pass. |
| `npm run test:unit` | 156 tests pass across 7 files, including the REST client contract tests. |
| `npm run build` | Vite writes `dist/`. The existing JavaScript chunk-size warning is non-fatal. |
| `npm run test:e2e` | 45 tests pass. The script rebuilds and Playwright starts and stops the production preview at `http://127.0.0.1:4173`. The main teacher test checks the suggested filename and compares the actual browser download byte-for-byte with the golden CSV. |

## 4. Launch and walk through the synthetic session

From `apps/web`, run `npm run dev`. Keep it running in the foreground and
open <http://127.0.0.1:5173> in Chromium. Vite prints the local URL and MSW
starts before **Teacher sign-in** appears. For an independent teammate
rehearsal, operate the controls yourself in the browser and record your
observations in the [teammate checklist](../../tests/e2e/S02-15-onboarding.md#independent-teammate-checklist).

For a VM without a desktop, keep Vite on loopback and forward its port from
your desktop with `ssh -N -L 5173:127.0.0.1:5173 user@vm-host`. Open the same
local URL in your desktop browser and record its version and the tunnel in the
checklist. If comparing the CSV on the VM, copy the downloaded file there with
`scp` before running `cmp`.

1. Choose **Synthetic teacher** in **Teacher identity** and click **Sign in**.
   Select **Synthetic module** and click **View current official roster**.
   Verify snapshot `synthetic-roster` v1, six students, source
   `synthetic-administration`, capture time `2026-01-01T09:00:00Z`,
   and official student order. Click **Back to modules**.
   Click **Load sessions**, select **synthetic-session**, and click
   **Open official roster**. Expect the session-bound snapshot
   `synthetic-roster` v1 with six students.
   Current-roster discovery is read-only and does not replace the
   session's bound roster snapshot.
2. Click **Continue to sample**, select **Mixed detections**, and click
   **Submit synthetic sample**. Expect **Queued**. Click **Advance demo
   processing** twice, observing **Processing** and then a completed result.
   Click **Open human review**.
3. Open [`review-decisions.json`](../../tests/fixtures/attendance/review-decisions.json).
   For each of its four `resolutions`, use the matching detection card, assign
   its `student_id`, and enter its `reason`. For each of the six `decisions`,
   match the student ID, choose **Present (P)** or **Absent (A)**, and enter
   the matching reason. Check each **Confirm absence** box after entering its
   reason. Copy the fixture's top-level `reason` into **Session review reason**.
4. Click **Review final decisions** and verify **4 Present (P) · 2 Absent (A)**.
   Click **Finalize attendance**, enter `Synthetic teacher authorizes the
   reviewed roster for export` as the **Finalization reason**, and click
   **Confirm finalization**.
5. On **Authorized CSV export**, verify that the six official rows are read-only.
   Click **Download finalized attendance CSV** and save the download as
   `attendance.csv`. In a second terminal from `apps/web`, compare it with
   [the golden CSV](../../tests/fixtures/attendance/expected-reviewed.csv).
   Substitute the actual download path if your browser uses a different one.

   ```bash
   cmp "$HOME/Downloads/attendance.csv" ../../tests/fixtures/attendance/expected-reviewed.csv
   ```

   An exact match prints nothing and exits 0. The golden file has one header
   and six student rows in official-roster order, totaling 235 bytes. For the
   teammate checklist, record the `cmp` exit before running other commands,
   then run `wc -c` and `sha256sum` on the same download.

Click **Reset demo** to clear the synthetic session and return to sign-in.
Once you have the CSV and any observations, close the demo tab and press
**Ctrl+C** in the terminal running Vite. Closing the setup shell restores your
usual runtime selection.

## Troubleshooting

- **Runtime download or version check fails**. If a download reports a DNS or
  HTTPS error, restore access to `nodejs.org` and `registry.npmjs.org`. For a
  version mismatch, check the printed executable paths and compare the
  versions with the pins. Once resolved, return to the repository root, open
  a new setup shell, and repeat all of section 2.
- **`npm ci` fails after the version checks pass**. Resolve the error and
  rerun `npm ci` from `apps/web` in the same setup shell. Restore HTTPS access
  to `registry.npmjs.org` if the install reports a DNS or registry error.
- **Port in use** — Use `ss -ltnp` to identify the listener on port 5173 for
  development or 4173 for browser tests. Stop your earlier server with
  **Ctrl+C** or use an environment where both ports are free. Both scripts use
  strict ports and Playwright expects to start its own preview.
- **Chromium launch failure** — Verify the executable path and version in the
  test shell. Run as a regular user on a host with working Chromium sandbox
  support.
- **Synthetic API startup fails** — Click **Retry starting the demo**.
  If the problem persists, verify browser service-worker support.
- **Sign-in fails to load** — Verify Vite is running at the exact loopback URL
  and that Chromium allows the service worker. Retry in a fresh Chromium profile
  or clear site data for that origin and reload. Clearing site data or
  refreshing restarts the mock session.
- **Review or export is blocked** — Follow the review error summary. Each
  flagged detection and student row needs a reason, each absence needs
  confirmation, and finalization requires a separate reason. If the export
  differs, check that you compared the new download and used the mixed sample
  and all fixture decisions in official-roster order.

## Acceptance report contract (v1)

Run `npm run test:acceptance` from `apps/web` for the positive fixture and
`npm run test:acceptance -- --flip-pa` for the negative check. Read the new
JSON report at `.local/acceptance/report.json` from the repository root or
at the supplied `--report` path.

For a failed `--flip-pa` run (`fault == "flip_pa"`), detection requires all
three conditions:

- `result.reason == "csv_mismatch"`
- `csv.exactMatch == false`
- `csv.downloadedSha256` is a valid SHA-256 digest different from `csv.expectedSha256`.

Exit code 1 alone proves nothing about detection. A browser startup failure
can also exit 1 with `fixture_check_failed` and a null comparison.

Failed runs keep available Playwright traces and screenshots under
`.local/acceptance/playwright-*/results/`, even with a custom report path.
The runner prints the directory on failure and removes its own scratch
directory on success. Keep diagnostics local.

Ismail's pinned hosted web job (#155) will cover these checks after the freeze.

## Classroom photo mock

On the session roster, select **Choose a classroom photo** to upload a synthetic
JPEG or PNG image of up to 10 MiB. The mock returns a photo receipt while
the browser discovers and polls the recognition job. Once recognition completes,
open human review to continue through the existing finalization and CSV flow.

**Retry** preserves the chosen file and upload key when the photo receipt is
unconfirmed. After the receipt appears, **Retry** resumes discovery or job
polling using the stored photo. While the job remains pending, the photo step
hides **Back to roster** and **Choose another photo**, including after a status
error. Use **Retry** when polling stops. **Reset demo** starts a new replay and
clears the receipt and pending job. Failed and incomplete results offer a new
file selection. The mock keeps its state in the current page and uses a stored
synthetic recognition scenario for the uploaded file. A deployed workflow
still needs navigation and recovery for long-running jobs.

## Recovery and HTTP contract

Teacher setup reads the synthetic Auth identity, authorized Students
modules and current official roster through the `/api/v1` fixture
endpoints. These requests use synthetic authorization and correlation
headers, not live Keystone credentials.

A 401 clears protected UI state and returns to sign-in. Setup 403
responses discard denied data and return to a permitted selection.
If the current official roster is unavailable, use **Back to modules**.
Transient setup failures offer **Retry**.

Leaving the current-roster screen or signing out cancels a pending
current-roster read. Returning from the current roster requires loading
attendance sessions again.

The replay keeps its React draft and MSW state in page memory. Refresh returns
to sign-in and starts a fresh mock session, so drafts, saved reviews, job
progress and finalized records from the previous page are lost. **Back to
review** retains the draft during the same signed-in replay. If a save is
rejected as stale, **Open current review** explicitly reloads the saved decisions
and current revision, replacing the local draft.

Sign-out clears the UI and revokes its demo handle. The mock job and saved
session data remain in memory on that page, but signing in again does not restore
the job screen or rediscover its ID. A queued or processing job blocks a new
submission. Use **Reset demo** after signing back in to clear it and restart.
Starting another job after a completed one replaces the current result and
invalidates its review. After signing out of a finalized session, the UI cannot
restore the export screen.

The synthetic `/demo-api` uses fixture jobs with manual progression and
camelCase request fields. `GET /sessions/{session_id}/review` returns the current
result, its flags and revision, and the latest complete review if present.
`PUT /sessions/{session_id}/review` saves a complete review in memory using
`expectedRevision`, and returns HTTP 412 for an outdated revision of the same
result. Each recorded flag for that result needs exactly one resolution.
Teachers enter individual P/A decisions separately, including manual overrides
of proposed attendance. `POST /sessions/{session_id}/finalize` binds to the saved
review by session, snapshot, result and revision and stores the separately entered
reason in the finalization audit. The mock returns 409 for a stale finalization
confirmation or a review bound to another result. It keeps the latest complete
review and assembles the audit at finalization.

The canonical S01-08 HTTP workflow saves partial work via
`PUT /sessions/{session_id}/review-draft` and recovers saved review state via
`GET /sessions/{session_id}/review`. It submits immutable complete reviews via
`POST /sessions/{session_id}/reviews`, and finalizes via
`POST /sessions/{session_id}/finalizations` using `review_id`, `expected_revision`
and a separate `reason`. The canonical workflow uses durable review history,
Keystone authorization, and a finalization audit and outbox transaction. The
mock implements the review checks locally and replays the teacher UX. See the
[merged S01-08 attendance contract](https://github.com/nine11-tech/CIRRUS/blob/b706f068aa4f7e9f03b35a1851fd1b3f19cc0ab5/contracts/http/v1/attendance.openapi.json)
and [S01-09 attendance schema](https://github.com/nine11-tech/CIRRUS/blob/b706f068aa4f7e9f03b35a1851fd1b3f19cc0ab5/database/migrations/attendance/001_initial.sql).

## REST mode (R1, S03-24)

The build has two API modes, chosen at build time with `VITE_API_MODE`:

| Mode | Build | Behaviour |
| --- | --- | --- |
| `demo` (default) | `npm run build` | MSW synthetic API, as described above. The default browser suite runs in this mode. |
| `rest` | `VITE_API_MODE=rest npm run build` | No MSW and no `mockServiceWorker.js`. Calls the real services under `/api/v1/<service>` on the same origin. |

Optional REST build settings: `VITE_API_BASE` (default `/api/v1`),
`VITE_KEYSTONE_BASE` (default `/identity/v3`), `VITE_KEYSTONE_USER_DOMAIN`
(default `Default`) and `VITE_KEYSTONE_PROJECT_ID` (pre-fills the project
field). Each base is resolved against the page and must stay on its origin:
a path or a same-origin URL works, while `//host`, `/\host` or another host
stops the build at startup. The REST build also refuses to start
outside a secure context or while a service worker controls the page.

In REST mode the teacher signs in with a Keystone v3 password token scoped to
one project. The token stays in page memory and is sent only as a bearer to
CIRRUS services. Sign-out asks Keystone to revoke it. CIRRUS still has no
account store. The flow uses these operations from `contracts/http/v1`:

| Step | Operations |
| --- | --- |
| Identity and setup | Auth `getCurrentIdentity`. Students `listModules`, `getCurrentOfficialRoster`, `getRosterSnapshot`. |
| Session | Attendance `createAttendanceSession`, `getAttendanceSession`. |
| Photo | Attendance `storeSessionPhoto`. Recognition `discoverPhotoRecognitionJob`, `getRecognitionJob`. |
| Review | Attendance `reconcileAttendance`, `getAttendanceReconciliation`, `saveAttendanceReviewDraft`, `getCurrentAttendanceReview`, `reviewAttendance`. Recognition `getRecognitionResult`. |
| Finalize and export | Attendance `finalizeAttendance`, `exportAttendance`. |

The Attendance v1 contract has no session listing, so the module screen
offers **Start a new attendance session** and **Open session** by ID.

### Save and reopen a review

Copy the session ID shown on the roster or review screen. Enter a session
reason, finish any started decisions and resolutions, and choose **Save draft**.
Blank entries stay unresolved. Wait for **Draft saved** before leaving.
After reload or in another tab, sign in, choose the same module, enter the
**Existing session ID** and choose **Open session**. A draft resumes at its
saved revision. A complete review opens the confirmation step. A finalized
session offers CSV download. Only **Review final decisions** submits the
complete review. Finalization requires a separate confirmation and reason.

A missing review (GET 404) starts a blank review only when review is required.
A stale review starts a fresh form with a warning. Failed writes retain the
form in page memory. After a 401, sign back in as the same teacher and project
in the same tab. Access is checked again. On conflict, copy any changes you
want to retain before confirming **Open current review**. Reloading, signing
out or switching accounts discards unsaved work. Identical writes retry with
the same idempotency key within that signed-in page. Retry after a lost session
creation resends the original roster binding, even if the official roster has
changed since. **Start a new attendance session** uses a new key and the latest roster.

Attendance v1 supplies flagged detection IDs without a reason or reason enum.
Only `flagReasons` in `src/api/rest-client.ts` derives display labels from
Recognition assessments, duplicate candidates and roster membership.
Attendance owns the decision about which detections need resolution.

The same-origin gateway forwards `Content-Disposition`, so the browser can
read the suggested CSV filename. Unsafe or missing names fall back to
`attendance.csv`. A cross-origin gateway would need to expose that header
through `Access-Control-Expose-Headers`. This build requires same-origin bases.

`tests/rest-contract.test.ts` checks every request against the OpenAPI
parameters and request schemas. It answers with the contract's own documented
examples, which are also validated against their response schemas.

For the local walkthrough against real services, see
[tests/integration/r1_rest](../../tests/integration/r1_rest/README.md).

## Future optimization

The integrated S02-15 validation build measured a 684.24 kB minified
JavaScript chunk (241.29 kB gzipped), above Vite's 500 kB warning threshold. Measure the replay bundle and
evaluate splitting the mock bootstrap or attendance feature in a later change.

## S01-12 UX design

The [storyboard](s01-12/storyboard.md) walks through the teacher replay and the
read-only administrator journey using the merged S01-02 synthetic fixtures.

- [Teacher journey wireframe](s01-12/wireframes/teacher-journey.svg)
- [Administrator journey wireframe](s01-12/wireframes/admin-journey.svg)
- [Error states wireframe](s01-12/wireframes/error-states.svg)

These editable SVGs and the storyboard document the design for AC2. The
teacher replay and its browser specification cover the AC1 implementation.
Record executed verification separately.
