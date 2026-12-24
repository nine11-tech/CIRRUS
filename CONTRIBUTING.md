# Contributing
Use dev as the shared integration branch. Start short-lived branches from an up-to-date dev:
feat/S01-08-api-contracts, fix/S01-05-preflight, docs/S01-07-foundation.
Open work PRs into dev. Promote reviewed, validated integration checkpoints from dev into main;
main remains the stable baseline. Do not push unfinished feature work directly to either shared branch.

```sh
git fetch origin
git switch dev
git pull --ff-only origin dev
git switch -c feat/S01-08-api-contracts
make validate
make test
make ci
git push -u origin feat/S01-08-api-contracts
```

Use roadmap IDs S01-01 through S04-20, not GitHub issue numbers, as stable identities.
Conventional commits: feat, fix, docs, chore, test, ci; include the roadmap ID when applicable.
Open a PR linked to the canonical issue. Explain behavior, evidence, risks and documentation changes.
Request the reviewers needed for each PR into dev or main. Merge only after every
requested human reviewer has approved the current head commit, required CI has
passed, all review conversations are resolved, and the PR is mergeable. The number
of reviewers varies by PR; another person's approval cannot substitute for a
requested review. Ask the requested reviewers to review again after every push.
Do not remove a review request merely to make a PR mergeable. Privacy/cloud changes
require a reviewer familiar with that area. Use a merge commit; never self-merge
a failing check. Request named people, since the gate cannot enumerate team review
requests; bot reviews do not satisfy the human-review requirement.
For a mistaken request or unavailable reviewer, record the reason and proposed
replacement on the PR and obtain agreement from the author and an independent
maintainer. Until the gate supports recorded replacements, use a replacement PR
with the corrected reviewer list and obtain fresh approvals there.
Definition of Done: acceptance criteria and failure cases pass, evidence is linked, CI passes, peer review completes,
contracts/runbooks reflect the change, secrets and biometric data are absent. Cloud work includes rerun and cleanup proof.
Claim release acceptance only after two clean deployments on the designated powerful PC pass every mandatory functional test and the frozen performance targets. R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail own their roadmap issues.
No forced pushes to main or dev. Protect both branches with stale-approval
dismissal, required conversation resolution and the Foundation validate check.
GitHub's fixed approval count cannot enforce the varying requested set, so the
reviewer approval gate checks each requested human reviewer against the current
PR head. The gate is advisory until every rollout step below is done: the PR
author and merger must check the review list and the latest gate run by hand.

### Reviewer approval gate

Two parts exist while the gate is rolled out:

- `reviewer-approvals.yml` (job `reviewer-approval-gate`) is the advisory legacy
  check. It runs from the PR merge ref with a read-only token and reports through
  its exit code. Every event adds a check run and an earlier red run is not
  replaced by a later green one, so read the latest run, not the PR summary.
- `reviewer-approvals-trusted.yml`, `reviewer-review-relay.yml` and
  `reviewer-approvals-review.yml` publish one commit status,
  `requested-reviewer-approvals`, on the PR head. A newer status replaces the
  older one, so an approval turns it green. Each run first publishes `pending`,
  and an `error` if the run fails, so a crash never leaves an old success in
  place. Draft PRs get `pending`.

The status is only written from trusted contexts. `pull_request_target` and
`workflow_run` always load the workflow from the default branch, `main`, and run
in its context; the job never checks out or runs PR code, and the script comes
from the PR base commit. Review events have no such trigger:
`reviewer-review-relay.yml` runs on `pull_request_review` with no permissions,
and `reviewer-approvals-review.yml` finds the open PR by head SHA and publishes.

Limits:

- Nothing in the trusted part runs until its files are on `main`.
- Public repositories block `pull_request_target` by default since 2026-12-02.
  An administrator must add an Actions event policy that allows it for
  `.github/workflows/reviewer-approvals-trusted.yml`.
- A same-repository PR can add its own workflow that requests `statuses: write`
  (or names a job `reviewer-approval-gate`) and posts a forged green result.
  Only enforced code-owner review of `.github/workflows/` prevents that.
- A status belongs to a commit, not a PR. Two open PRs with the same head (for
  example one to dev and one to main) overwrite each other's status; check both
  review lists by hand in that case.
- Removing a review request does not remove the requirement; see above.

### Reviewer approval gate rollout

Do these in order; the gate stays advisory until step 6.

1. Merge the gate change into `dev` through a reviewed PR. The legacy check keeps
   running; nothing trusted runs yet.
2. Promote `dev` to `main` through a reviewed PR whose merger records that the
   trusted status could not run on it.
3. An administrator adds the Actions event policy that allows
   `pull_request_target` for `.github/workflows/reviewer-approvals-trusted.yml`
   only (Settings, Actions, Policies, or the REST API below). Without it the
   trusted run ends in `startup_failure` and publishes nothing.

   ```bash
   gh api -X POST repos/nine11-tech/CIRRUS/actions/policies -H "X-GitHub-Api-Version: 2026-03-10" --input - <<'EOF'
   {"name":"Allow pull_request_target for the trusted reviewer gate","enforcement":"active",
    "conditions":{"workflow_path":{"include":[".github/workflows/reviewer-approvals-trusted.yml"],"exclude":[]}},
    "rules":[{"type":"restrict_action_events","parameters":{"allowed_events":["pull_request_target"]}}]}
   EOF
   ```
4. On a test PR into `dev`, request a reviewer and confirm a `failure`
   `requested-reviewer-approvals` status; approve and confirm it turns `success`
   through `reviewer-approvals-review.yml`; push a commit and confirm `failure`
   on the new head. Record the run IDs on the rollout PR.
5. An administrator enables branch protection on `dev` and `main` with required
   code-owner review (CODEOWNERS owns `.github/workflows/`, `.github/CODEOWNERS`
   and the gate script) and requires the status
   context `requested-reviewer-approvals`.
6. Remove the legacy `reviewer-approvals.yml` through a reviewed PR and update
   this section.
