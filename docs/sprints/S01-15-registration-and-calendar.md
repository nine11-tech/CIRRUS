# S01-15 · Group registration and real deadline calendar

Owner: R1 (Abderrahman Chaoui). Registration evidence recorded. The calendar criterion remains open. [GitHub issue #15 (open)](https://github.com/nine11-tech/CIRRUS/issues/15) · [Canonical roadmap](../../roadmap.html#s01-15)

## Registration evidence

The [official brief](../source/requirements.txt) requires a group of five and submission of the members’ names to the course coordinator. R1 confirms that the CIRRUS Groupe 5 list was sent to the professor. R1 also reports that the professor approved the spreadsheet “Répartition des groupes et membres — 11 groupes”, which includes Groupe 5 and all five members. The approved spreadsheet is the supporting record cited by R1 for the registration acknowledgment. Submission and approval dates are unrecorded. The spreadsheet screenshot and private correspondence are kept outside Git.

## Registration form and completed synthetic sample

Use the blank column as the internal registration template. The sample column contains synthetic values. Confirm any additional required fields with the course lead.

| Field | Blank template | Completed synthetic sample |
| --- | --- | --- |
| Group number | __________ | 99 |
| Member 1 full name | __________ | Alice Exemple |
| Member 2 full name | __________ | Basile Exemple |
| Member 3 full name | __________ | Céleste Exemple |
| Member 4 full name | __________ | Dorian Exemple |
| Member 5 full name | __________ | Élise Exemple |

The template requires a positive whole-number group identifier and exactly five nonblank full names. For duplicate checks, trim surrounding whitespace and compare names without regard to case.

## Manual field validation

On 2026-11-27, the completed sample and each single-change variant below were checked against the template rules. An independent in-memory check reproduced all seven results.

| Case | Expected result | Observed result |
| --- | --- | --- |
| Completed synthetic sample | Accept | Accepted. Group `99` is positive and all five names are distinct and nonblank. |
| Clear the group number | Reject | Rejected. The group number is required. |
| Set the group number to `0` | Reject | Rejected. Zero is outside the template’s range. |
| Replace Member 3’s name with spaces | Reject | Rejected. Only four names remain nonblank after trimming. |
| Replace Member 5’s name with ` ALICE EXEMPLE ` | Reject | Rejected. Trimming and case normalization match Member 1. |
| Remove the Member 5 row | Reject | Rejected. Only four member rows remain. |
| Add `Florence Exemple` as a sixth member | Reject | Rejected. The form has six member rows. |

## Academic calendar

| Item | Date or status | Source |
| --- | --- | --- |
| Cloud TP exam | Confirmed for 2026-12-11 | Official date reported by R1 |
| Semester 1 exam | Exact date unknown | R1 identified this exam as the scheduling reference for the soutenance |
| Soutenance | After the semester 1 exam. Exact date officially TBA. | Course timing and status reported by R1 |

Grading reported by R1: final exam 40%, TP exam 20%, mini-project 40%.

## Sprint planning

R1 reports that the team agreed through group messages to plan sprints flexibly. The private messages are kept outside Git. Previously proposed sprint dates remain provisional targets, and their values are pending recording.

The original AC2 remains in effect. Any change requires explicit approval from the relevant team members in a reviewable record and a separate scope review. [PR #105 review](https://github.com/nine11-tech/CIRRUS/pull/105#pullrequestreview-6094568499)

| Sprint | Provisional start target | Provisional end target |
| --- | --- | --- |
| S01 | Pending recording | Pending recording |
| S02 | Pending recording | Pending recording |
| S03 | Pending recording | Pending recording |
| S04 | Pending recording | Pending recording |

The team sequences work by priority, dependencies, technical readiness, and applicable quality gates. The objective is to finish efficiently while meeting the professor’s requirements.

Keep December 11 clear of mandatory integration sessions. Check proposed S02–S04 checkpoints against confirmed academic dates and review S04 demo preparation when the course announces the soutenance date. [Checkpoint dependency and booking criteria](../../roadmap.html#s01-18)

## Acceptance status and placement

| Canonical acceptance criterion | Local evidence status |
| --- | --- |
| Group list with member names sent to the course lead and acknowledged | AC1 supported by R1’s report of submission and professor acknowledgment, with the approved spreadsheet cited as supporting evidence. |
| Sprint start/end dates and the soutenance date are recorded in the decision log | AC2 open. R1 needs to record the S01–S04 start and end dates and the exact soutenance date in the decision log. S01-01-Q03 tracks the outstanding calendar and S01-01-Q06 tracks the course announcement. [Decision and risk log](S01-01-scope-and-work-packages.md#4-decision-and-risk-log) |

Issue #15 lists the generic `apps/web/` and `tests/e2e/` paths. This planning record and its manual validation evidence follow the [S01-01 documentation-placement precedent](S01-01-scope-and-work-packages.md#confirmed-planning-document-placement) under `docs/sprints/`.
