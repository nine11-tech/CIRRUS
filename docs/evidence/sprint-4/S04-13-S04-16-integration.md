# S04-13 and S04-16 integration on PR #153

[Issue #74](https://github.com/nine11-tech/CIRRUS/issues/74) ·
[Issue #77](https://github.com/nine11-tech/CIRRUS/issues/77) ·
[Timed demo script](../../demo/ten-minute-script.md) ·
[Teacher guide](../../guides/enseignant.md)

The local fixture integration uses the published [PR #153 head](https://github.com/nine11-tech/CIRRUS/pull/153),
`8d8ee50cbf7c14f39735bffe018e23ea8d7be9d0`.
The [original rehearsal](S04-13.md) and [original guide verification](S04-16.md)
record the PR #133 results and recordings from 7 December 2026.

## Source integrity

The remote pull ref and detached worktree resolved to the same SHA. On
the original baseline `5051c3c0eb394bdd56896f2fece2746062b86312`, the archived
17-file patch applied with a temporary index and reproduced the original
working files byte for byte. The pre-existing file and recording hashes
matched. The brief, canonical roadmap, attendance fixtures and Kafka contract
fixtures match across both baselines.

The screenshots and synthetic input are release assets listed by SHA-256 in
[the inventory](S04-16.md#screenshot-inventory), not stored in Git because of
the S01-11 scan.

The archived patch is `CIRRUS-S04-13-S04-16-review.diff`, SHA-256
`b6abababaeb00384d6e6d93dab3a9adbdca57d8f13f88769c0486bf5eacd446e`.
The historical review copy is 600.000 seconds and the uncut recording is
623.760 seconds. Both are preserved in the original worktree.

## Guide walkthrough

The integration used the production frontend bundle on loopback with
Playwright 1.65.1 and sandboxed Chromium 156.0.8078.79 on Linux x86-64.
The main walkthrough used `synthetic-reviewer`, `synthetic-module`, and
`synthetic-session`. The file upload used the guide's 1 × 1 PNG. The harness
selected the file through the browser's input API. Chromium handled the
multipart submission and the download. The timed harness ran on Node.js
24.22.2. The frontend was independently rebuilt and tested on the pinned
Node.js 24.21.0 and npm 12.2.0. The rehearsal video uses French captions.

| Guide section | Verification |
| --- | --- |
| 1–3, sign-in and rosters | Selected the teacher and module, loaded the session, and checked snapshot `synthetic-roster` v1 with six rows. Opened the current module roster separately and exercised **Back to modules** from both screens. |
| 4–5, upload and status | Selected the guide PNG, saw the receipt and the waiting, queued, processing and completed states, and opened the bound result. The guide's sample route opened independently. Tested empty, unsupported and oversized files, the 10 MiB limit and valid replacement. |
| 6, review | Checked the result and snapshot, resolved four flags, entered six decisions, recorded a session reason and confirmed both absences. Exercised **Exclude detection**, absence confirmation reset when a reason changes, and the error summary's focus links. Opened the zero-face sample and verified the additional manual reason. |
| 7, finalization and export | Checked 4 P and 2 A, returned to the draft with **Back to review**, reopened the summary, confirmed with a finalization reason and downloaded the official-order CSV. The browser suite covers the required-reason and premature-export checks. |
| Recovery and permissions | Recovered from an identity load failure, checked unassigned access and the review-only HTTP 403 upload result. Exercised refresh, sign-out and reset. A synthetic export refusal displayed an error and produced no download. Retrying returned the golden CSV. Signing in again after finalization left the prior export unavailable while the saved file remained readable. Browser tests cover pre-receipt idempotent retry, post-receipt discovery and polling, terminal results and replacement focus, and stale review recovery. |

The downloaded CSV is 235 bytes and exactly matches the checked-in golden
fixture with SHA-256
`ce074b3e3154bd018a1f53032d201dabbe3e03cbab3335c62fa89d234cb161d4`.
The rows are `SYN-003 P`, `SYN-001 P`, `SYN-006 A`, `SYN-002 P`,
`SYN-005 P` and `SYN-004 A`. [Golden CSV](../../../tests/fixtures/attendance/expected-reviewed.csv)

## Screenshot verification

The ten guide PNGs were recaptured with captions hidden and matched the
originals pixel for pixel and byte for byte. Seven are 1280 × 900 viewport
captures. The detection flags and decision fieldsets are 902 × 615 and
902 × 1086. The 1280 × 1077 export capture includes the download control,
official order and download status. The guide references the original release assets
alongside the separate 70-byte synthetic upload PNG by SHA-256.

## Rehearsal coverage and deployment handoff

| Brief stage | What the rehearsal shows |
| --- | --- |
| Photo and upload | Local teacher sign-in, authorized fixture session and a browser multipart upload of the synthetic PNG. |
| Swift | The MSW receipt and the `photo.stored` example's object reference. The caption describes private Swift storage, ACLs, encryption and retention. |
| Recognition | Polling over browser fixtures and a completed result linked to the uploaded photo. The caption describes deployed model inference. |
| Kafka | The `photo.stored`, `recognition.completed` and `attendance.generated` example envelopes, with version and correlation fields and the causal sequence. |
| PostgreSQL and comparison | The browser's in-memory session, official snapshot, result and proposed presences. The caption describes the deployed PostgreSQL records and audit. The teacher resolves the flags and verifies every official row. |
| P/A export | The browser submits human review and finalization, displays the official row order read-only and downloads a CSV that matches the golden bytes. |

Keystone, Swift, Kafka, PostgreSQL, model inference and DevStack deployment
are represented by fixtures, example contracts and captions in this local
replay. S04-18 is the designated-host verification and independent guide
walkthrough. S04-19 records the final video on that deployment.
[S04-18](../../../roadmap.html#s04-18) · [S04-19](../../../roadmap.html#s04-19)

## Timed run on 8 December 2026

The monotonic run ended at **585.003 seconds**. The uncut Chromium capture
is **608.720 seconds**, including the recorder's stationary closing-screen
tail. The review playback is **600.000 seconds**. All 15,000 encoded video
packets in the review playback match the prefix of the uncut capture. The
raw VP9 video decoded end to end. Frame inspection verified the chapter
screens and that the cut falls on the conclusion with the final export visible.

| Offset (seconds) | Observed action |
| --- | --- |
| 45.095, 65.129, 83.135 | Signed in, selected module and session, and opened the official roster. |
| 126.060 | Selected the synthetic PNG. |
| 173.040, 173.063 | Upload returned HTTP 201 and receipt `demo-photo-1` appeared. |
| 173.366, 174.174, 175.166 | Queued, processing and completed result `demo-job-1-result`. |
| 265.031 | Displayed the three Kafka example envelopes. |
| 339.090 | Opened human review linked to the same result and roster version. |
| 354.029–396.032 | Resolved the known face, duplicate, unknown and ambiguous detections. |
| 427.022–462.060 | Entered six attendance decisions and both absence confirmations. |
| 475.068, 503.161 | Saved the 4 P / 2 A review and verified draft preservation. |
| 515.054, 531.155 | Finalized and verified the CSV byte comparison. |
| 555.023, 585.002 | Displayed the CSV and handoff, then ended the rehearsal. |

| Recording in the integration worktree | SHA-256 |
| --- | --- |
| `.local/rehearsal/S04-13-repetition-10m.webm` | `8948b828f0cb44a2cc11a92f42bb23c8acfc3a99ff5e7f429f140f6eacdbeb03` |
| `.local/rehearsal/S04-13-repetition.webm` | `17e9d9903a5e31c93061440055383e04c20ad882ee18de4c744ffaf92aa17b5f` |

## Test and publication status

| Check | Result |
| --- | --- |
| Frontend on Node.js 24.21.0 and npm 12.2.0 | Offline locked install, typecheck and build passed. Vitest passed 77 tests in five files. Playwright Chromium passed 44 tests. The existing Vite chunk-size warning reported 695.84 kB. |
| Acceptance runner | Ten runner tests passed. The positive fixture command passed and recorded the golden SHA-256. The flipped P/A control exited 1 with `csv_mismatch`. |
| `make validate` | Passed with Terraform 1.17.1 and the pinned contract dependencies. |
| `make test` | 796 reported, 703 passed and 93 opt-in skips. |
| `make ci` | Locks, lint and tests passed. The secret scan rejects all 11 task PNGs as image artifacts and unexpected binary files. The clean PR #153 baseline passes that scan. The screenshots and synthetic input are now referenced as release assets by SHA-256 rather than stored in Git. |

The browser harness, logs, screenshots, downloaded CSV and video are under
`.local/rehearsal/` in the integration worktree. The original worktree retains
its own `.local/rehearsal/` directory and recordings.
