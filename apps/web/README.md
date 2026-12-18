# apps/web

S01-12 contains a synthetic teacher attendance replay. The browser starts
the local MSW worker before showing sign-in.

## Run the teacher replay

With the reviewed dependencies installed under Node.js 24.21.0 and npm 12.2.0,
run `npm run dev` from this directory and open `http://127.0.0.1:5173`.
Choose **Synthetic teacher**, then the permitted module and official session.
Select **Mixed detections** and advance processing twice. Resolve each flagged
detection, enter a reasoned decision for every student, and confirm each absence
individually. Review the summary, enter a finalization reason in the confirmation
dialog, then confirm and download the CSV.
**Reset demo** clears the synthetic session and returns to sign-in.

Use `npm run typecheck`, `npm run test:unit`, and `npm run build` for local
checks. To use the existing system Chromium with the configured sandbox, run
`CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e`.
The browser test compares the actual download to the golden CSV. The
scripted review and golden output are test inputs only.

## Classroom photo mock

On the session roster, select **Choose a classroom photo** to upload a synthetic
JPEG, PNG or WebP image of up to 10 MiB. The mock returns a photo receipt while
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

## Future optimization

The Step 5E build reported a 645.01 kB minified JavaScript chunk (230.92 kB
gzipped), above Vite’s 500 kB warning threshold. Measure the replay bundle and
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
