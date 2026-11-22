# S01-07 — Foundation workflow and clean-clone acceptance

Status: tracked in PR #87 and issue #7.
Canonical issue: [S01-07, GitHub issue #7](https://github.com/nine11-tech/CIRRUS/issues/7).
Owner: R1 — Abderrahman (Chaoui), GitHub `ChAoUiv04sh`. Support: R5 — Ismail.
Sprint: 1. Priority: P1. Estimate: 2 points. Dependencies: none. Tags: Git, Collaboration.

## Scope and acceptance criteria

S01-07 records the monorepo collaboration workflow and a bounded clean-clone audit. The [canonical backlog](backlog.json) and [roadmap](../../roadmap.html#s01-07) define the exact criteria:

| ID | Exact acceptance criterion | Technical evidence |
| --- | --- | --- |
| AC1 | Exercise the branch and test workflow on a sample change | Baseline-derived branch workflow and recorded validation below |
| AC2 | A clean clone contains no credentials, Terraform state or biometric data | Baseline audit findings, independently reproducible method and synthetic controls below |

This governance report belongs under `docs/sprints/`, alongside the backlog. The publisher's generic R1 areas `apps/web/` and `tests/e2e/` do not imply UI or E2E implementation for this issue. The local audit is not a required pipeline security gate; S01-11 owns CI security enforcement, and S01-06 owns version/dependency locks. No application, infrastructure or service-contract behavior is established by this evidence.

## Repository conventions

The [official brief](../source/requirements.txt), [traceability](../source/traceability.md), [AGENTS.md](../../AGENTS.md), [CONTRIBUTING.md](../../CONTRIBUTING.md), [ADR 0001](../decisions/0001-foundation.md) and [ADR 0002](../decisions/0002-local-cloud.md) govern the work.

- The monorepo separates `apps/web/`, five services (`auth`, `students`, `recognition`, `attendance`, `notifications`), infrastructure, scripts, tests and documentation. Keystone owns identity; service data boundaries prohibit cross-service database writes. REST and versioned Kafka envelopes carry references, never image bytes or embeddings.
- Short-lived issue branches start from `dev`; work PRs target `dev`; reviewed, validated integration checkpoints promote to `main`. Conventional commits include roadmap IDs. Peer review and successful foundation checks are contribution requirements, independently of administrator enforcement.
- R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail retain canonical ownership. Developers test their issues independently with synthetic fixtures/adapters; integration uses the designated powerful PC.
- [Makefile](../../Makefile), [validator](../../scripts/checks/validate.py), [capability preflight](../../scripts/checks/preflight.py), [bootstrap](../../scripts/bootstrap/setup.sh), `.editorconfig`, `.gitattributes` and [PR template](../../.github/pull_request_template.md) define the foundation workflow. The [Foundation workflow](../../.github/workflows/foundation.yml) defines automated checks; live run results belong in GitHub.
- [Ignore rules](../../.gitignore), [SECURITY.md](../../SECURITY.md) and [privacy requirements](../security/privacy.md) require synthetic data, authorized use, minimization and human review before attendance finalization. Credentials, Terraform state and biometric artifacts must not enter source control. Ignore rules alone do not prove absence.

## Reproduce the audit and tests

From the selected repository root:

```sh
python3 -B scripts/checks/audit_clean_clone.py --include-untracked
python3 -B -m unittest discover -s tests -p test_clean_clone_audit.py -v
make validate
make test
```

The [audit utility](../../scripts/checks/audit_clean_clone.py) and [synthetic tests](../../tests/test_clean_clone_audit.py) use Python 3.12+ standard library and an available Git executable. They require no temporary scanner, private transcript, personal path, real credential or biometric input.

`python3 -B scripts/checks/audit_clean_clone.py --help` describes these options:

| Option | Scope |
| --- | --- |
| `--repo PATH` | Select a repository root; default is the working directory |
| `--include-untracked` | Include nonignored untracked files in addition to tracked working-tree contents |
| `--history-ref REF` | Inspect the selected commit/ref's complete ancestry; default HEAD |
| `--all-refs` | Inspect ancestry of all locally available refs; mutually exclusive with --history-ref |

Re-running the commands reports the selected checkout's inventory, findings and test outcomes. Counts vary with the selected files and history; they are not predictions for another checkout.

## Baseline audit and sample workflow

The baseline audit against `dev@940a7ac03cdb316354e6f36dd55bc671b1226694` examined 43 tracked entries, 2 reachable commits and 55 unique blobs; no suspected findings were detected. It ran on 2026-11-21T15:07:35.214505+00:00 (Africa/Casablanca) before setup, tests or builds, using a non-shallow single-branch clone.

The clone's origin URL and revision were checked, its initial status contained no untracked or ignored untracked files, and its AGENTS.md/CONTRIBUTING.md were read. The sample branch was created from the verified `origin/dev` baseline and the foundation commands were exercised. These historical commands have normalized destinations, not verbatim personal machine paths:

```sh
git clone --branch dev --single-branch https://github.com/nine11-tech/CIRRUS.git ~/Desktop/CIRRUS-S01-07
git switch -c docs/S01-07-foundation origin/dev
```

| Baseline check | Observed result |
| --- | --- |
| Tracked checkout entries | 43; no suspected findings |
| Reachable history | 2 commits, 55 unique path/object versions and 55 unique blobs; no suspected findings |
| Commit metadata | Both commit objects inspected; no credential indicators |
| Tracked historical paths matching the checkout's ignore policy | None |
| Binary inventory | Only `docs/source/requirements.docx`; valid archive, no media/embedded-object indicators |
| Nonregular entries or uninspected LFS content | None |
| Sensitive-material remediation | No suspected material found; no deletion or history rewriting performed |

The original standard-library inspector's source SHA-256 was `78ab0e2d7b9545774d339734895112b03fa7d742b848fcbfbd7ff124b5c3a58c`. The independent utility provides a maintained method, not a claim of byte-for-byte replay of that inspector. The 43 / 2 / 55 figures describe only the named baseline.

## Audit methodology and boundaries

The baseline inspection read Git trees, raw blobs, commit metadata and NUL-delimited paths without displaying matched values. Its read-only primitives were:

```sh
git rev-parse HEAD
git rev-parse --is-shallow-repository
git for-each-ref --format='%(refname) %(objectname)' refs/heads refs/remotes refs/tags
git ls-tree -r -z HEAD
git rev-list --all
git ls-tree -r -z COMMIT
git cat-file blob OBJECT
git cat-file commit COMMIT
git check-ignore --no-index -z --stdin
git ls-files --others --exclude-standard -z
git ls-files --others --ignored --exclude-standard -z
```

- Credential checks cover sensitive filenames, private-key headers, selected GitHub/AWS/Slack/Stripe formats, credential-bearing URLs and line-start password/secret/token/API-key assignments. Explicit replacement placeholders and variable references are distinguished from suspicious literal assignments.
- Terraform checks cover state/backups, variable-input paths, `.terraform` entries and JSON carrying `terraform_version` plus resources/serial, including renamed files.
- Biometric/model checks cover image/array/model/pickle suffixes, dataset/embedding/student-photo path indicators and PNG/JPEG/GIF/WebP/NumPy signatures. These identify candidates rather than determining whether an image depicts a student.
- Binary checks cover unexpected files, LFS indicators and the official DOCX archive. Its XML/relationships are inspected in memory, media/embedded-object entries are flagged, and nothing is extracted or executed.
- The maintained utility separately reads tracked working-tree contents, optional nonignored untracked files, selected historical blobs/paths and commit metadata. It applies the selected checkout's `.gitignore` and repository `.git/info/exclude` policy to selected/historical paths; global ignore files and external fsmonitor hooks are disabled.

The utility uses offline Git reads with no optional locks, replacement objects, filters or lazy object fetch. Output contains sanitized paths, scopes, categories and counts, never matched payloads or Git stderr. Exit 0 means no suspicious candidates in scope; exit 1 means candidates requiring human review, not confirmed sensitive material; exit 2 means an incomplete scan or unsupported input.

Failed Git operations, inaccessible files/blobs, malformed archives, shallow history, nonregular working-tree entries and Git symlink/submodule entries fail rather than yielding PASS. Escaping paths are rejected. Per-file/object size is limited to 8 MiB; official-document expansion is limited to 32 MiB. Exceeding a limit fails the scan. Every image suffix is a candidate, including a documentation diagram; the official brief is the sole binary exception. Per-blob Git subprocesses also impose a cost as history grows. Policy allowlists, batch optimization and pipeline enforcement belong to S01-11.

The maintained method additionally handles exported assignments and explicit error/size/path checks. Its default inspects working-tree contents and HEAD ancestry, whereas the baseline inspector read HEAD-tree content and all refs available in that clone. `--all-refs` selects all refs already present locally; nothing is fetched.

A finite heuristic audit cannot prove absence of every secret or biometric dataset. Ignored local files, external stores, unfetched branches, PR-only refs, unreachable/deleted objects, remote service state and arbitrary encrypted/encoded data are outside scope. There is no entropy or semantic identity/roster analysis, confirmation that a candidate is real, or proof of institutional authorization. Single-host/cloud compatibility, model inference and deployment acceptance are separate from this evidence.

## Synthetic cases and recorded validation

The baseline inspector's six failure-detection cases and two benign controls used in-memory synthetic inputs; no real secret, image or embedding was used or printed:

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

The reusable suite also exercised historical/removed artifacts, ignore-policy findings, sanitized output, missing Git/repositories/blobs/files, malformed/unsupported input, shallow history, oversized content and path safety. Fixtures used memory or disposable directories; synthetic Git responses modeled history without creating repository commits.

Recorded local verification on 2026-11-21 used Python 3.14.8 and Git 2.53.0, with the named dev baseline as the foundation comparison point:

| Command or verification | Observed result |
| --- | --- |
| Baseline foundation test run | PASS; 13 existing foundation/publisher tests |
| `python3 -B scripts/checks/audit_clean_clone.py --include-untracked` | PASS, exit 0; no suspected findings in the selected verification checkout |
| `python3 -B -m unittest discover -s tests -p test_clean_clone_audit.py -v` | PASS, exit 0; 33 synthetic audit tests |
| `make validate` | PASS, exit 0; compilation, canonical roadmap/dependencies, Markdown links, shell syntax and synthetic/review-required defaults |
| `make test` | PASS, exit 0; 46 tests, comprising 33 audit tests and 13 foundation/publisher tests |

These are recorded execution outcomes, not a promise that every future input will pass. The baseline inventory and findings remain tied to `dev@940a7ac03cdb316354e6f36dd55bc671b1226694`; the four reproduction commands produce evidence for whichever checkout is selected. The [reproduction runbook](../operations/reproduction.md) defines separate full-deployment evidence requirements.
