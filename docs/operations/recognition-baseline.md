# CPU recognition baseline

S02-09 uses the provisional YuNet FP32 detector and SFace FP32 recognizer selected
for the S01-04 experiment. The full model and license pins are in
`services/recognition/experiments/models.lock.json`. The baseline verifies every
artifact using the existing verifier and reuses the hashed experiment runtime.
The measured runtime is Linux with CPython 3.12.
On macOS or Windows, run the installation and inference commands inside a Linux
VM or container. The hashed lock supplies Linux x86_64 and aarch64 wheels.

In the k3s release the worker reads the same verified files from a read-only
PersistentVolumeClaim; the chart README section
[The recognition model](../../infrastructure/kubernetes/README.md) shows how to fill it.

`CPUBaseline.infer` accepts an in-memory BGR uint8 image up to 4096 by 4096 pixels.
YuNet detects boxes and five landmarks, then SFace aligns each detected face and
extracts a normalized 128-element embedding. An empty detection set produces
`no_faces` and zero embeddings. A lock serializes access to mutable inference
objects. Embeddings remain in the returned in-memory result for protected local
consumers. `Result.report()` includes counts, dimensions, checksums and model
provenance. Every report requires human review.
Detection boxes must overlap the image, and five-point landmarks must span a
two-dimensional region before alignment.
An invalid detection fails the entire image before a report is emitted. S03-08
must evaluate this conservative policy on the authorized quality dataset.

Install the existing runtime and fetch the pinned artifacts from the checkout root.

```sh
python3 -m venv .local/s02-09-venv
.local/s02-09-venv/bin/python -m pip install --require-hashes --only-binary=:all: -r services/recognition/experiments/requirements.lock
.local/s02-09-venv/bin/python services/recognition/experiments/feasibility.py --download --prepare-only
.local/s02-09-venv/bin/python services/recognition/baseline.py --model-cache .local/s01-04-models --similarity-threshold 0.5 --expect-faces 0
```

The similarity threshold is a required caller parameter recorded with each result.
The example value `0.5` exercises configuration and provenance. Threshold calibration,
identity assignment and quality evaluation belong to S03-08. S02-09 detection and
embedding execution alone cannot establish classroom recognition quality.

The two-face fixture was generated using built-in imagegen. Its exact prompt,
checksum and expected count are in `tests/fixtures/recognition/baseline.json`.
The binary is distributed as the versioned
[fixture release asset](https://github.com/nine11-tech/CIRRUS/releases/tag/s02-09-fixture-v1).
Download it into ignored local storage and verify its bytes before the model run.

```sh
mkdir -p .local/s02-09-fixtures
gh release download s02-09-fixture-v1 --repo nine11-tech/CIRRUS --pattern generated-two-faces.png --dir .local/s02-09-fixtures
printf '%s  %s\n' f9906307bfa76ba8f8435d9cdbf82881e33585d23e9b6f82c301a8f7e4e49793 .local/s02-09-fixtures/generated-two-faces.png | sha256sum --check
```

The asset SHA-256 matches the committed manifest. Regenerating from the prompt
produces a different image and a separate test record. The zero-face fixture is
fully reproducible from the command above.

With the exact two-face image available, run the real model tests.

```sh
CIRRUS_MODEL_TESTS=1 CIRRUS_MODEL_CACHE=.local/s01-04-models CIRRUS_SYNTHETIC_IMAGE=.local/s02-09-fixtures/generated-two-faces.png .local/s02-09-venv/bin/python -m unittest discover -s tests -p test_recognition_baseline.py -v
.local/s02-09-venv/bin/python services/recognition/baseline.py --model-cache .local/s01-04-models --synthetic-image .local/s02-09-fixtures/generated-two-faces.png --fixture-sha256 f9906307bfa76ba8f8435d9cdbf82881e33585d23e9b6f82c301a8f7e4e49793 --similarity-threshold 0.5 --expect-faces 2
```

An independent developer can generate a separate synthetic two-face PNG using the
recorded prompt, inspect it, record its checksum with `sha256sum`, and supply that
trusted value as `CIRRUS_SYNTHETIC_SHA256` to the opt-in tests and as
`--fixture-sha256` to the CLI. This is a separate test input and execution record.
The CLI checks encoded size, PNG dimensions and checksum before loading models
or decoding pixels. The exact recorded image remains available in the original
workspace for a comparison against the original manifest.

Default repository tests exercise configuration rejection and report minimization.
The opt-in model tests verify the real CPU paths, normalized embeddings, malformed
images, invalid detector output and invalid embeddings. Future
workers must keep vectors out of Kafka and fetch authorized references through
service contracts.
