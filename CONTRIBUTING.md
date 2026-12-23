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
dismissal, required conversation resolution, the Foundation validate check and
the reviewer-approval-gate check after its workflow has landed and been verified on each branch. GitHub's fixed approval count cannot enforce
the varying requested set; the status checks each requested human reviewer against
the current PR head. The PR author and merger should verify the review list too.

`reviewer-approval-gate` is a commit status, not a job. The
`report-reviewer-approvals` jobs publish it on the PR head for every PR and
review event, and each newer status replaces the older one, so an approval turns
it green without re-running earlier runs. Require the status context
`reviewer-approval-gate` in branch protection. Draft PRs get a pending status.
Heads evaluated before this change still carry red job check runs that were
named `reviewer-approval-gate`; push a new commit or re-run those old runs to
clear them. If the base branch does not contain
`scripts/checks/reviewer_approvals.py` yet (for example the first `dev` to
`main` promotion), the job publishes an `error` status. Land the script on that
branch through a reviewed PR whose merger records that the gate could not run.

Only trusted workflows hold `statuses: write`. `reviewer-approvals.yml` uses
`pull_request_target`, so GitHub loads it from the base branch, and it never
checks out or runs PR code. Review events have no base-context trigger:
`reviewer-review-relay.yml` runs on `pull_request_review` with no permissions,
and `reviewer-approvals-review.yml` (a `workflow_run`, loaded from the default
branch `main`) finds the open PR by head SHA and publishes the status. Until
that file is on `main`, an approval alone does not update the status; any later
PR event, such as editing the title, re-evaluates it.

This does not stop a same-repository PR from adding its own workflow that
requests `statuses: write` and posts a forged `reviewer-approval-gate` status.
Only enforced code-owner review of `.github/workflows/` prevents that. Enable
branch protection with required code-owner review for workflow, gate script and
CODEOWNERS changes before relying on the check. Reviewers of those changes must
inspect the gate logic itself.
