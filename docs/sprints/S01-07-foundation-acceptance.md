# S01-07 — Foundation workflow and clean-clone acceptance

Status: LOCAL AC1/AC2 PASS WITH AUDIT LIMITS; PEER REVIEW AND S01-07 CI NOT RUN; ISSUE NOT DONE.
Canonical issue: [S01-07, GitHub issue #7](https://github.com/nine11-tech/CIRRUS/issues/7).
Owner: R1 — Abderrahman (Chaoui), GitHub `ChAoUiv04sh`. Support: R5 — Ismail.
Sprint: 1. Priority: P1. Estimate: 2 points. Dependencies: none. Tags: Git, Collaboration.

## 1. Scope and exact acceptance criteria

Description: Exercise the branch and test workflow on a sample change.

The following criteria are copied unchanged from the [canonical backlog](backlog.json) and [roadmap](../../roadmap.html#s01-07):

| ID | Exact acceptance criterion | Local assessment |
| --- | --- | --- |
| AC1 | Exercise the branch and test workflow on a sample change | PASS — isolated sample branch and documentation change exercised with make validate and make test; PR/CI/peer review pending |
| AC2 | A clean clone contains no credentials, Terraform state or biometric data | PASS within the approved clean dev-clone audit scope described below; no suspected sensitive material found |

This documentation change exercises existing foundation conventions. It does not add application behavior, CI fixture enforcement, deployment or a security scanner to the repository. S01-11 retains passing/failing CI fixtures and rejection of failing tests, lint, secret findings and missing locks. S01-06 retains immutable version/dependency locks. S01-03 retains privacy adapter behavior and the privacy register. No backlog criteria, roles, dependencies, ADRs or service boundaries change.

The issue publisher assigns R1's generic deliverable areas `apps/web/` and `tests/e2e/`. S01-07's actual description and criteria concern repository governance and validation evidence. This report belongs under `docs/sprints/`, alongside the canonical backlog, rather than introducing artificial UI or E2E implementation. Reviewer acceptance of that interpretation is pending; the GitHub issue is unchanged.

## 2. Existing foundation and ownership

The [official brief](../source/requirements.txt), [traceability](../source/traceability.md), [AGENTS.md](../../AGENTS.md), [contribution rules](../../CONTRIBUTING.md), [ADR 0001](../decisions/0001-foundation.md) and [ADR 0002](../decisions/0002-local-cloud.md) were read before documentation work. The backlog exactly matches all 81 embedded roadmap records, including S01-07's R1 owner and R5 support.

Existing behavior at the base revision:

- Monorepo: `apps/web/`; `services/auth/`, `students/`, `recognition/`, `attendance/`, `notifications/`; infrastructure, scripts, tests and documentation boundaries. Architecture rules require Keystone-owned identity, REST and versioned Kafka envelopes, no cross-service database writes, and no image bytes or embeddings in events; service behavior remains planned.
- Collaboration: short-lived issue branches start from current `dev`; work PRs target `dev`; reviewed, validated integration checkpoints promote to stable `main`. No unfinished direct shared-branch pushes or force pushes. Conventional commits use roadmap IDs.
- Ownership: R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail retain their canonical assignments. Developers test owned issues independently with synthetic fixtures/adapters; integration uses the designated powerful PC.
- Quality: [Makefile](../../Makefile), [validator](../../scripts/checks/validate.py), capability-only [preflight](../../scripts/checks/preflight.py), [bootstrap](../../scripts/bootstrap/setup.sh), [foundation tests](../../tests/test_foundation.py) and [synthetic publisher tests](../../tests/test_issue_publisher.py) already exist. Editor/line-ending rules are in `.editorconfig` and `.gitattributes`.
- CI: [Foundation](../../.github/workflows/foundation.yml) uses Ubuntu 24.04, Python >=3.12, checkout pinned by commit, read-only contents permission, disabled persisted checkout credentials and `make setup validate test`.
- Evidence and review: the [PR template](../../.github/pull_request_template.md), [issue template](../../.github/ISSUE_TEMPLATE/work-item.md), [sprint guide](README.md) and [reproduction runbook](../operations/reproduction.md) require actual results, security/privacy considerations and peer review. Privacy/cloud review needs the relevant expertise.
- Security: [ignore rules](../../.gitignore), [SECURITY.md](../../SECURITY.md), [privacy requirements](../security/privacy.md) and configuration examples prohibit credentials, Terraform state and biometric artifacts. Ignore rules alone do not establish absence or CI enforcement.

Full cloud deployments, multi-architecture compatibility, application behavior, biometric authorization and release acceptance are not established by these foundation checks.

## 3. Executed workspace and branch evidence

| Field | Observation |
| --- | --- |
| Verification date | 2026-11-21, Africa/Casablanca |
| Original workspace | `~/Desktop/CIRRUS`, branch `docs/S01-01-scope-work-packages`, HEAD `3f5ab2d515414f84f0f48bbc2c8d3cbf9c731fe7`; clean before clone |
| Original tracked-content fingerprint | SHA-256 `a259d690abaa6d68b16907741e7c03290102d52c147b7739d41d004d30a6f67d`; sorted tracked paths, each followed by NUL and its content SHA-256 digest, concatenated and hashed |
| Target precondition | `~/Desktop/CIRRUS-S01-07` did not exist; no overwrite/reset/delete |
| Live remote verification | Read-only `gh api repos/nine11-tech/CIRRUS/branches/dev` and corresponding `main` query: both `940a7ac03cdb316354e6f36dd55bc671b1226694`; both report `protected: false` |
| Clone command | `git clone --branch dev --single-branch https://github.com/nine11-tech/CIRRUS.git /home/A_Chaoui2026/Desktop/CIRRUS-S01-07` — exit 0 |
| Clone verification before setup/tests/builds | Origin URL exactly `https://github.com/nine11-tech/CIRRUS.git`; HEAD and `origin/dev` both equal the verified live dev SHA; clean status; no untracked or ignored untracked files; non-shallow clone |
| Cloned instructions | Cloned AGENTS.md and CONTRIBUTING.md read before branch/document changes |
| Branch command | `git switch -c docs/S01-07-foundation origin/dev` — exit 0; branch created at verified dev, with automatic upstream `origin/dev` |
| Sample change | This uncommitted report and the sprint-guide link, on `docs/S01-07-foundation`; no commit, push or PR authorized |
| Local tools | Linux `7.2.15+kali-amd64`, x86_64; Python 3.14.8; Git 2.53.0; GNU Make 4.4.1; GNU Bash 5.3.15 |
| Baseline versus change identity | HEAD remains the base; the uncommitted documentation diff is part of the reviewed input. No new commit identifier exists |

The clone command's absolute destination is retained as actual execution evidence; other documentation paths are relative or home-relative. No personal machine path is introduced into scripts/configuration. No global Git configuration was changed.

## 4. Clean-clone audit before validation

Audit execution: `2026-11-21T15:07:35.214505+00:00` (Africa/Casablanca), exit 0. No setup, tests or builds ran before this audit, and it did not alter either repository.

A one-off Python 3 standard-library inspector was stored outside both workspaces and executed as `python3 -B /tmp/cirrus-s01-07-audit-fNjGSE.py /home/A_Chaoui2026/Desktop/CIRRUS-S01-07`. Source SHA-256: `78ab0e2d7b9545774d339734895112b03fa7d742b848fcbfbd7ff124b5c3a58c`. This is a temporary session inspection artifact, not a maintained repository security tool; its source and sanitized JSON output are in the task transcript.

The exact temporary scanner is not committed. Reproducing its detection rules and synthetic inputs is only partially possible from this documentation alone.

The inspector used these read-only primitives:

```sh
git rev-parse HEAD
git rev-parse --is-shallow-repository
git for-each-ref --format='%(refname) %(objectname)' refs/heads refs/remotes refs/tags
git ls-tree -r -z HEAD
git rev-list --all
# For each returned commit and each unique tree entry:
git ls-tree -r -z COMMIT
git cat-file blob OBJECT
git cat-file commit COMMIT
# NUL-delimited historical paths supplied on standard input:
git check-ignore --no-index -z --stdin
git ls-files --others --exclude-standard -z
git ls-files --others --ignored --exclude-standard -z
```

Paths and blob contents were examined without displaying matched values:

- Credential filenames: local environment/configuration, OpenStack credentials, private-key extensions and conventional private-key names, with the intentional `.env.example` template distinguished.
- Content indicators: private-key headers; GitHub token formats; AWS access-key IDs; selected Slack/Stripe token formats; credential-bearing URLs; line-start password/secret/token/API-key assignments. Empty values, explicit replacement placeholders and shell-variable references were distinguished from suspect literal assignments. Configuration-template password fields were inspected in memory and reported only as placeholder/reference classifications.
- Terraform: state/state-backup and variable-input paths, `.terraform` entries, and JSON carrying `terraform_version` plus resources/serial even under a renamed filename.
- Biometric/data/model indicators: image/array/model/pickle suffixes; non-source dataset/embedding/student-photo path indicators; PNG/JPEG/GIF/WebP/NumPy signatures; unexpected binary files. This flags candidates for review rather than deciding whether every image depicts a student.
- Git boundaries: nonregular entries, uninspected LFS pointers, tracked paths matching current ignore rules and commit metadata. The official DOCX was inspected as an in-memory ZIP, including XML/rels credential checks and media/embedded-object names; nothing was extracted.

| Audit boundary | Actual observation | Result |
| --- | --- | --- |
| Clean checkout | 43 tracked entries; no findings; zero untracked and ignored untracked files | PASS |
| All history reachable in this clone | 2 commits; 55 unique path/mode/type/object entries and 55 unique blobs; no path/content findings | PASS |
| Commit metadata | Both reachable commit objects inspected; no credential indicators found | PASS |
| Tracked files matching current ignore rules | None, including across historical paths | PASS |
| Binary inventory | Only `docs/source/requirements.docx`; valid document archive, no media/embedded-object indicators; no unexpected binary artifacts | PASS |
| Nonregular/LFS entries | None found | PASS |
| Suspected real sensitive material | None found; no deletion, remediation or history rewriting performed | PASS |

The approved `--single-branch` clone includes complete dev ancestry, not every remote branch, PR ref, deleted/unreachable object or server-side artifact. `--all` above means all refs present in this clone: `dev`, `docs/S01-07-foundation` and `origin/dev`, all at the same base; no tag refs were present. Other remote branches and their histories were not fetched or audited.

This finite heuristic audit cannot prove absence of every secret or biometric dataset. It does not establish institutional authorization, inspect external stores, provide exhaustive entropy/semantic detection, or certify encoded/encrypted content. Those limits are retained alongside AC2's scoped local PASS; a full repository-wide all-branch audit is NOT RUN.

## 5. Synthetic failure-detection verification

All synthetic inputs were byte strings in memory; no fixture, credential, state or image was written into either repository. No real secret or image was used or printed. These checks exercise the same inspection function used above; the audit aborts if an expected detection is absent.

| Case | Expected detection | Observed result |
| --- | --- | --- |
| Fake credential in a plain text filename | GitHub-token-shaped credential indicator | PASS — detected |
| Fake Terraform state-backup filename and empty synthetic state JSON | Terraform path and content indicators | PASS — both detected |
| Synthetic biometric filename with plain marker text only | Image/biometric file indicator | PASS — detected |
| Synthetic state JSON renamed to ordinary JSON | Terraform content indicator | PASS — detected |
| Synthetic private-key header with invalid marker content | Private-key indicator | PASS — detected |
| Synthetic token assignment | Credential-assignment review indicator | PASS — detected |
| Benign synthetic planning text | No finding | PASS — no finding |
| Configuration example containing placeholders and references | No suspected literal credential | PASS — no finding |

These are local audit-method checks, not S01-11 pipeline fixtures or proof that CI rejects these artifacts.

## 6. Local validation and change review

Before execution, the Makefile, bootstrap/check scripts and both test modules were inspected. `make validate` creates Python bytecode caches via `compileall`, then checks roadmap fidelity, dependencies, Markdown targets, shell syntax and synthetic/review-required defaults. `make test` runs standard-library unittest: the bootstrap test creates and removes a disposable temporary checkout/configuration; publisher tests mock GitHub and do not publish anything. The real isolated checkout does not require `make setup` or an installation for these commands.

| Command or check | Actual result |
| --- | --- |
| `make validate` in isolated workspace | PASS — exit 0; compileall completed; validator printed `PASS: roadmap fidelity, dependencies, Markdown links, shell syntax, environment defaults` |
| `make test` in isolated workspace | PASS — exit 0; all 13 tests passed (`Ran 13 tests in 0.232s`, `OK`), including bootstrap/config preservation and publisher failure cases |
| One-shot `python3 -B -` exact-criteria, link, scope and security review | PASS — exact two criteria, all 81 canonical records, R1/R5 ownership and no dependencies preserved; only two authorized files changed; 25 relative-link occurrences/HTML anchors resolved; changed documentation had no selected sensitive-content/binary indicators |
| `git diff --check` and `git diff --no-index --check -- /dev/null docs/sprints/S01-07-foundation-acceptance.md` | PASS — exit 0, no whitespace errors in tracked diff or untracked report |
| Original workspace preservation recheck | PASS — original branch, full HEAD, clean status and tracked-content fingerprint unchanged |
| `git status --short --branch` | PASS — S01-07 branch at base; only modified sprint README and untracked S01-07 report; nothing staged |

The complete README diff and new-document diff were inspected using `git diff -- docs/sprints/README.md` and `git diff --no-index -- /dev/null docs/sprints/S01-07-foundation-acceptance.md`. The latter returned 1 because the new file differs from an empty file; this is the expected diff result, not a validation failure. No extra behavior tests were added for this documentation change.

Validation generated five ignored `.pyc` files under the existing script/test cache directories. They are local test artifacts, not committed source or clean-clone baseline contents. No `.env` was created in the real isolated checkout; bootstrap setup ran only inside its disposable test checkout. No dependencies were installed.

Final authorized file status:

```text
## docs/S01-07-foundation...origin/dev
 M docs/sprints/README.md
?? docs/sprints/S01-07-foundation-acceptance.md
```

Both local criteria pass based on this recorded sample workflow and the bounded clean-clone audit. Whole-issue completion remains pending external review/CI and administrator concerns below.

## 7. Remaining review and administrator concerns

- S01-07 commit, push, PR creation, CI run, reviewer request, peer approval and merge: NOT RUN and not authorized during this task. Existing CI definitions or unrelated PR results are not reported as S01-07 CI evidence.
- One peer must review the report, documentation placement and scoped acceptance interpretation. Definition of Done remains pending even if local AC1/AC2 pass. The issue is not marked DONE.
- Both live shared branches reported protection disabled. CONTRIBUTING requires administrator protection for peer review and the Foundation `validate` check. Earlier read-only effective-rules queries returned HTTP 403 citing a GitHub plan/public-repository restriction; no settings were changed. Administrator resolution is pending.
- S01-01, its original checkout, issue #1 and PR #84 are outside this change. S01-01's unmerged documentation was not copied into this clone or report.
- Application, infrastructure, CI security enforcement and version-lock work retain their existing owners and backlog scope. No deployment, model, multi-architecture or full-system acceptance is claimed.
