# Brief observations of a clean deployment run (S04-10)

[`scripts/checks/brief_observations.py`](../../scripts/checks/brief_observations.py) fills the
`brief_observations` and `collector_artifact` parts of one S04-18 run in the S04-15 bundle, which
[`release_acceptance.py`](../../scripts/checks/release_acceptance.py) then validates. The 20 brief
requirements are read from [`config/release-checklist.json`](../../config/release-checklist.json),
so the collector and the gate always use the same list.

## Use

The operator writes a manifest (private, next to the run's evidence):

```json
{
  "schema_version": 1,
  "run_id": "run-1",
  "host_id": "designated-pc",
  "commit": "<the release commit, 40 hex characters>",
  "observations": {
    "autoscaling": {
      "status": "observed",
      "observation": "Recognition went from 1 to 3 replicas while the lag rose, then back to 1",
      "evidence": ["burst/capture.json", "burst/hpa-watch.txt"]
    }
  }
}
```

Every requirement of the policy needs an entry. Then:

```bash
python3 scripts/checks/brief_observations.py manifest.json \
    --evidence-root "$RUN_EVIDENCE" --output collector-run-1.json --artifact-id collector-run-1
```

The collector writes `collector-run-1.json` (mode 0600) in the evidence folder: each
observation with the SHA-256 of its evidence files. It prints the bundle part, including the
`artifacts` entry of that record, with its SHA-256 and the `designated-host` origin. Use the same
evidence folder as the gate's `--artifact-root`.

## What it refuses

It writes nothing and exits 2 on any of these:
- a missing or unknown requirement, or a missing or extra field;
- a status other than `observed` or `not_observed`;
- an empty observation, or one over 600 characters;
- a 32-character hex ID or an IPv4 address in an observation, the run ID, the host ID, the
  artifact ID, the output name or an evidence path. Public evidence carries no Keystone IDs or
  addresses, so describe them instead;
- an evidence path that is absolute, has a `.` or `..` segment, goes through a symbolic link, is
  not a regular file, or is listed twice;
- an evidence root that does not exist, or an evidence file that cannot be read;
- an output file that already exists. One record is written per run.

A `not_observed` requirement is recorded as it is, and the collector then exits 1. The S04-15
gate blocks that run, so a missing result is never turned into a pass.

## Not proved

The tests use synthetic evidence only
([`tests/test_brief_observations.py`](../../tests/test_brief_observations.py)). The two real
bundles come from the S04-18 clean deployments. The collector checks the form of an observation,
not whether it is true: the operator writes it, and the reviewers check it against the evidence
files.
