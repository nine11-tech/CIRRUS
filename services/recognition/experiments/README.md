# Sprint 1 R4 experiments

S01-03 / issue #3: privacy adapter, exercised with synthetic claims and descriptors.
S01-04 / issue #4: optional CPU inference experiment. These are local experiments;
the recognition service, identity matching and production integration remain planned.

Run all offline tests from the repository root:

```sh
make validate
make test
```

For S01-04 use Linux, CPython 3.12 and a virtual environment. The lock contains
hashed binary wheels for Linux aarch64 and x86_64. Only aarch64 was executed here;
x86_64 wheel availability is not execution or deployment evidence. Developers on
macOS or Windows should use a Linux VM or Linux container for this benchmark. No application
container or multi-architecture image is provided by this experiment.

```sh
python3 -m venv .local/s01-04-venv
.local/s01-04-venv/bin/python -m pip install --require-hashes --only-binary=:all: -r services/recognition/experiments/requirements.lock
.local/s01-04-venv/bin/python services/recognition/experiments/feasibility.py --download --prepare-only
.local/s01-04-venv/bin/python services/recognition/experiments/feasibility.py --repeats 20 --output .local/s01-04-result.json
```

The download step contacts Hugging Face to retrieve two pinned ONNX artifacts and
their licenses. Normal execution is offline and verifies cached sizes and SHA-256
hashes on every run. Missing or corrupt artifacts fail closed; inspect the cache and
remove only the affected ignored artifact before downloading it again. Dependency
installation enforces package versions and wheel hashes. Model weights, downloaded
licenses, environments and rerun output remain under ignored .local/.

The generator creates fixed 320×320 scene and 112×112 crop bytes in memory, without
student data or an external image. The byte hashes are regression tested. No images
or feature vectors are saved. The detector and recognizer are measured independently:
an artificial scene with zero detections still exercises the detector; the prepared
crop exercises feature extraction without claiming alignment or successful identity
matching. This is intentionally outside the future upload/recognition contracts.

Each benchmark runs in a fresh process. It records model-loading CPU/wall time,
20 raw CPU/wall samples per stage with summaries after three warmups, exposed CPU
identity fields, nearest-rank p95 and whole-process
peak RSS in KiB (Linux getrusage). Peak RSS includes imports, model load and warmup;
it is not incremental model memory or a deployment RAM budget. OpenCV runs one
thread with OpenCL disabled and explicit CPU DNN target. Timings vary across runs.
See [observed evidence](../../../docs/evidence/sprint-1/S01-04.md).

Do not use this synthetic result to choose an identity threshold, claim accuracy,
bias safety, classroom throughput, cross-CPU compatibility or final-host readiness.
Those require authorized evaluation and later roadmap evidence.


At the Sprint 2 checkpoint, R4 and R2 should rerun this command on the designated
integration CPU and retain its architecture-specific report. x86_64 execution
remains pending. The locked manylinux wheels require glibc. R5 owns the future
container base and shared version manifest in S01-06, referencing these locks.
R5's optional benchmark CI job belongs to S01-11.
