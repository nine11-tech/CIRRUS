# ADR 0008: Teacher rights and service identities

Status: proposed for S03-24 ([#61](https://github.com/nine11-tech/CIRRUS/issues/61)); peer review pending.
Extends the checkpoint grant adapter in [ADR 0006](0006-s02-19-photo-upload-boundary.md) and replaces the
fixed Attendance bearer file in [ADR 0007](0007-recognition-read-model.md).

## Context

The contracts already say who may call each operation. The Keystone validator granted almost none of it:
a verified teacher could only upload a photo and read recognition results, and no service could call
another one. The missing part was the grants, so no `x-authorization` rule changes.

## Decision

**Teachers.** One set of permissions is defined in `services/auth/keystone.py`. A caller receives it for a
module only when all of these are true, checked with Keystone on every request:

1. the token methods are exactly `password`, and the token does not come from a Keystone trust
   (a trust lets a colleague's own login act under the teacher's user ID);
2. of `teacher`, `admin`, `student` and `worker`, the token holds only `teacher`;
3. the user is in a group that has the module's role on the module's project.

Each service has its own factory, which keeps only that service's permissions.

**Service identities.** Attendance and Recognition each get a dedicated Keystone user with the role `worker`
on the CIRRUS project and one application credential. Rights come from a private, reviewed map of user ID to
project, modules and permissions. The map accepts only `students.roster.read`, `recognition.read` and
`attendance.read`; anything else stops the process at startup. A service identity is never human, so the
contracts keep review, draft and finalization closed to it. The role `worker` alone gives nothing.
A received service token gets its mapped rights only if `worker` is its only role. Any other role in the
token, known to CIRRUS or not, such as `reader`, leaves it without rights.

**The validation credential stays separate.** Its role is `service`. It validates tokens and reads groups,
and never receives an application right, even if someone lists it in the map.

**Token reuse.** A service keeps its own tokens in memory until 60 seconds before expiry, with one renewal at
a time. If Keystone refuses the validator's token early, it is renewed once. **A caller's rights are never
kept**: a removed membership or a revoked token is refused on the next request.

**Session owner.** A teacher may act on an attendance session only if they created it. For every other
teacher, including one of the same module, each operation on that session is 403: reads, upload,
reconciliation, draft, review, finalization and export. Attendance compares the caller with
`attendance.sessions.created_by`, which a trigger keeps immutable, and checks rights before it reports that a
session is finalized. The rule needs no migration and no new grant. Service reads are not affected, and
creating a session stays open to every teacher of the module. There is no delegation yet. Peer review of
this rule is pending on #61.

## Consequences

- A teacher check makes 4 Keystone calls instead of 6 and a service check 1 instead of 2, plus 1 when the
  service needs a new token of its own. A recognition read makes 6, a reconciliation 7, a finalization 4.
  They run one after the other. Latency on the real host is not measured yet.
- Permissions are the contracts' smallest unit. `students.roster.read` also opens a roster by ID,
  `recognition.read` also opens jobs, and `attendance.read` also opens finalization metadata.
- **Known limit: recognition reads stay at module level.** Recognition does not know who created a session,
  so every teacher of a module can read that module's recognition results. The owner rule does not
  cover them.
- An access check answers for the module. It can say `attendance.read` is allowed although a session of
  another teacher is refused.
- If the owner is absent, nobody else can finish the session. Another teacher must create a new one.
- Administrators still have no rights through Keystone. Loading modules and rosters needs a reviewed seed.
- If Keystone revokes a service's outbound token before it expires, that service's calls fail with 503 until
  the token is due for renewal or the process restarts.
- Each service user must hold exactly one role on the CIRRUS project, `worker`, and the validation user exactly
  `service` on its own project. An extra role, also through a group, makes the credential unusable.
- Keystone's default policy lets `service` validate tokens, but not read a user's groups
  (`identity:list_groups_for_user`) or a group's project roles (`identity:list_grants`). The host needs an
  override of these two rules: the default text, plus `or (role:service and user_id:VALIDATION_USER_ID)`.
  It names our validation user, not every user with the role `service`. The exact text and its reach are in the
  [Auth README](../../services/auth/README.md#keystone-policy-for-the-two-group-lookups). **NOT VERIFIED on a
  real Keystone.** Without it, every teacher request ends in 503.

## Rejected

- The role `admin` or a system or domain `reader` for the validation user: far more access than two lookups.
- Both lookups for everyone with the role `service`: Nova, Neutron and other OpenStack services hold it too.
- Rights from the role name `worker`: every worker could then read every module.
- One shared identity for all services: Recognition could then read rosters.
- Remembering a teacher's rights for some seconds: a removed teacher would keep access.
