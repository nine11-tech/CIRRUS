# Runtime provenance observations — draft, not acceptance evidence

This is unfinished preparation for S04-10 (#71). It is not the collector
required by the January 3 acceptance runner, and it must not be used to claim
an integration pass.

`scripts/checks/runtime_provenance_observations.py` contains draft helpers
that inspect an explicitly selected Kubernetes context. They derive image
references from pod specifications and digest-bearing image IDs from running
containers; they reject incomplete rollouts, unready replicas, inconsistent
replicas and changing pod/container identities. The helpers can also hash the
current recognition model files in the running pod's read-only mount, while
checking that pod identities, mount specifications and file hashes remain
stable during the observation.

The optional command below emits a diagnostic JSON object to stdout only after
all observations succeed. It executes a small read-only hash program in each
recognition pod and therefore requires the appropriate `kubectl exec` access.
It does not write a report file. Do not feed its output to the acceptance runner.

```sh
python3 -B scripts/checks/runtime_provenance_observations.py --context <explicit-context>
```

The file hashes are **only current on-disk observations**. They do not prove
which bytes an already-running process loaded. The helpers also do not prove
which Git commit was deployed. They deliberately do not emit the runner's
`cirrus.runtime-provenance` document, `models` field or `commitSha`.

Before this work can satisfy #71, agree and implement a trustworthy method to
bind the deployed Y revision and the worker's loaded model bytes to observed
runtime identities, then implement fail-closed report writing and test against
the exact #179 runner contract. Test the collector on the designated cluster;
the unit tests here use synthetic Kubernetes objects and do not establish a
live deployment or cluster permissions. Keep S4 changes outside `dev` until
the team lifts the freeze; any candidate inclusion needs the agreed process.
