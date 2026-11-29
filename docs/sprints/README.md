# Four-sprint plan
The canonical roadmap is [roadmap.html](../../roadmap.html). backlog.json is an exact extraction of its 81 issue records.
Sprint 1 defines contracts and test fixtures. Sprint 2 proves the first Swift/Kafka/recognition integration on the powerful PC.
Sprint 3 deploys the full workflow on Nova guests. Sprint 4 repeats clean deployment and acceptance, then prepares the defense.
R1 Abderrahman, R2 Khalid, R3 Hamza, R4 Anass and R5 Ismail own their assigned issues. Local issues use synthetic fixtures or adapters. Integration issues require real evidence on the designated powerful PC.
The roadmap IDs remain stable when publishing GitHub issues. Copy the owner, priority, points, dependencies and acceptance criteria from backlog.json.
Use [the GitHub publisher](../../scripts/issues/publish.py) to preview, create and assign issues idempotently once GitHub access is available.

From the repository root, authenticate the account that owns the repository and grant repository and project access:

```sh
gh auth login -h github.com -s repo,project
gh auth status
python3 scripts/issues/publish.py
```

Review the 81 title and assignee mappings. Create a GitHub Project if needed, then publish the issues and add them to that project:

```sh
gh project create --owner nine11-tech --title "CIRRUS Roadmap"
gh project list --owner nine11-tech
python3 scripts/issues/publish.py --publish --project-number PROJECT_NUMBER
```

Replace `PROJECT_NUMBER` with the number returned by `gh project list`. The publisher checks the backlog against the canonical roadmap, then reads all pages of open and closed issues before creating anything. Duplicate roadmap IDs abort publication for manual review. New issue bodies retain support roles, tags, dependencies and acceptance criteria. It leaves existing issue bodies untouched and prints a review message if an existing title differs. The GitHub Project can group issues by Sprint and status after publication. The source of truth for issue scope remains the canonical roadmap.

`make test` verifies publication behavior with synthetic GitHub responses; it does not contact GitHub. Real publication and project membership remain unverified until the authenticated commands above run successfully.

Publication also checks that all five mapped GitHub accounts are assignable before changing any issue.
If an account is unavailable, resolve its repository access and rerun; canonical ownership is preserved.

[S01-01 scope and individual work packages (draft)](S01-01-scope-and-work-packages.md).

[S01-07 foundation acceptance (local evidence; review pending)](S01-07-foundation-acceptance.md).

[S01-15 group registration and calendar](S01-15-registration-and-calendar.md).
