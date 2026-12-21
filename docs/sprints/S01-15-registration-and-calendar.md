# S01-15 · Group registration and real deadline calendar

Owner: R1 (Abderrahman Chaoui). GitHub issue #15 was closed on 2026-12-04. The documentation supports both original acceptance criteria. [GitHub issue #15](https://github.com/nine11-tech/CIRRUS/issues/15) · [Canonical roadmap](../../roadmap.html#s01-15)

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
| Soutenance | Official date 2027-01-15 | Confirmed by R1 on 2026-12-04, superseding the earlier TBA status |

Grading reported by R1: final exam 40%, TP exam 20%, mini-project 40%.

## Sprint planning

R1 confirms that on 2026-12-04 the team approved the exact sprint dates below as flexible planning targets, along with the revised integration calendar. This approval supersedes the pending-boundary status in the earlier record. [Historical S01-15 planning record](https://github.com/nine11-tech/CIRRUS/blob/e764c1da8d6d3e7fb425e8fab7c71652ba504a41/docs/sprints/S01-15-registration-and-calendar.md#sprint-planning)

The original AC2 remains in effect. Any change requires explicit approval from the relevant team members in a reviewable record and a separate scope review. [PR #105 review](https://github.com/nine11-tech/CIRRUS/pull/105#pullrequestreview-6094568499)

| Sprint | Approved start | Approved end |
| --- | --- | --- |
| S01 | 2026-11-16 | 2026-12-04 |
| S02 | 2026-12-05 | 2026-12-20 |
| S03 | 2026-12-21 | 2027-01-03 |
| S04 | 2027-01-04 | 2027-01-10 |

The team sequences work by priority, dependencies, technical readiness, and applicable quality gates. Implementation and integration may finish earlier when prerequisites are ready. The objective is to finish efficiently while meeting the professor’s requirements.

Keep December 11 clear of mandatory integration sessions for the Cloud TP exam. The approved revised calendar books S02 on 2026-12-20, S03 on 2027-01-03 and S04 on 2027-01-10, all from 20:00 to 23:00 Africa/Casablanca. Final validation and academic preparation run from 2027-01-11 through 2027-01-14. The revised calendar supersedes the original bookings. [Integration calendar and booking history](S01-18-integration-coordination.md#integration-calendar)

## Acceptance status and placement

| Canonical acceptance criterion | Local evidence status |
| --- | --- |
| Group list with member names sent to the course lead and acknowledged | **Satisfied.** R1 reports submission and professor acknowledgment and cites the approved spreadsheet. |
| Sprint start/end dates and the soutenance date are recorded in the decision log | **Satisfied.** S01-01-Q03 records the exact approved S01–S04 start and end dates. S01-01-Q06 records the official 2027-01-15 soutenance. [Decision and risk log](S01-01-scope-and-work-packages.md#4-decision-and-risk-log) |

Issue #15 lists the generic `apps/web/` and `tests/e2e/` paths. This planning record and its manual validation evidence follow the [S01-01 documentation-placement precedent](S01-01-scope-and-work-packages.md#confirmed-planning-document-placement) under `docs/sprints/`.
