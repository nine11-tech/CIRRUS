# Recognition autoscaling on Kafka lag (S03-13)

[recognition-scaledobject.yaml](recognition-scaledobject.yaml) is a KEDA `ScaledObject`
that scales the `cirrus-recognition` Deployment on the lag of the `recognition`
consumer group on `photo.stored`. KEDA creates and drives a normal HPA
(`keda-hpa-cirrus-recognition`) from it; it does not replace the HPA.

It is self-contained so the S03-11 Helm chart can include it as a template. The file is
YAML written in JSON flow style, like `infrastructure/heat/`, so the standard-library
checks can read it and `kubectl`/Helm accept it unchanged.

```sh
make autoscaling-check                                   # manifest guard + lag replay + kubeconform
python3 -m unittest tests.test_recognition_autoscaling -v
scripts/kubernetes/keda_live_check.sh                    # optional, ~8 min, needs Docker + network
```

## Values and why

| Setting | Value | Why |
| --- | ---: | --- |
| `minReplicaCount` | 1 | No scale to zero. A cold pod must fetch, verify and load the model before its first photo, so one warm replica stays up. `cooldownPeriod` (300 s) only applies to the 1↔0 step, so it has no effect here. It is set explicitly anyway so nobody assumes it controls scale-down. |
| `maxReplicaCount` | 3 | The smallest of three limits, all checked from repository files (see below): **3** pods fit the recognition guest's CPU, **3** fit its RAM, and `photo.stored` has **6** partitions. |
| `lagThreshold` | 10 | Target unprocessed photos per replica. The planning estimate was about one second per class photo (S01-04: about 6 ms of detection and 25 ms per face on one CPU thread). S04-09 (#143) measured more: a synthetic 32-face image (3548×1774) takes 1.08 s mean and 1.17 s p95 on one thread on aarch64, and 1.3–1.8 s mean on a 4-CPU x86_64 container, without the Swift fetch. So 10 queued photos is about 11–18 s of backlog per replica, not 10 s. The value stays 10 until the team decides the CPU or model sizing for S04-09: a lower threshold scales out sooner but cannot go past the cap of 3. |
| `pollingInterval` | 15 s | Matches the HPA sync period (15 s, k3s default), so KEDA does not poll the broker more often than the HPA can act. |
| scale-up behavior | no window, +2 pods / 15 s | A burst reaches the cap (1 → 3) in one HPA sync. Teachers wait for results, so scale-up is never delayed. |
| scale-down behavior | 120 s window, −1 pod / 60 s | The HPA keeps the highest recommendation of the last 120 s. Short gaps between uploads in the same lesson therefore do not remove a warm pod and force a model reload on the next photo. Pods are then removed one per minute. |
| `allowIdleConsumers` | `"false"` | KEDA caps the reported lag at partitions × threshold. A seventh consumer in a group with six partitions would get no partition and would only cost RAM. |
| `offsetResetPolicy` | `"earliest"` | Same as the consumers (`auto.offset.reset=earliest` in `services/*/runner.py`). Records produced before the group's first commit therefore count as lag. |
| `bootstrapServersFromEnv` | `KAFKA_BOOTSTRAP_SERVERS` | The address comes from the Deployment's container env, so it is set in one place. |
| `version` | `"3.9.0"` | The `kafka` scaler (Sarama) otherwise speaks Kafka 1.0 protocol versions. Kafka 4.x removed those versions (KIP-896), so the scaler needs a newer one. |
| `tls` | `"enable"` | The broker takes TLS only (see the [chart README](../README.md)). KEDA verifies it against the CA and checks its host name. `unsafeSsl` is left at its default, `false`, and the check refuses any other value. |
| `authenticationRef` | `cirrus-recognition-kafka` | [recognition-kafka-triggerauthentication.yaml](recognition-kafka-triggerauthentication.yaml) gives the scaler `ca` from the chart's Kafka CA ConfigMap (`cirrus-kafka-ca`, key `ca.pem`), through `configMapTargetRef`, and nothing else. There is no client certificate or SASL secret, because the broker asks for neither. |

The trigger type is `kafka`, KEDA's stable Kafka scaler. `apache-kafka` is still marked
experimental by KEDA.

### Replica cap from the guest budget

The cap comes from `infrastructure/architecture/single-host-plan.json` (the
`cirrus-recognition` guest has 8 GiB and 4 vCPUs) and from the ScaledObject's
`autoscaling.cirrus/*` annotations:

| | CPU | RAM |
| --- | ---: | ---: |
| recognition guest | 4,000 m | 8,192 MiB |
| reserved: OS and k3s | 1,000 m | 1,024 MiB |
| reserved: spikes ([operations plan](../../../docs/operations/single-host-architecture.md)) | — | 2,048 MiB |
| left for recognition pods | 3,000 m | 5,120 MiB |
| per pod | 1,000 m (one OpenCV thread, one inference at a time) | 1,536 MiB |
| **pods that fit** | **3** | **3** |

The per-pod memory of 1,536 MiB is about nine times the 160 MiB peak RSS that S01-04
measured for the model process. It leaves room for the real photo sizes. The operations
plan's unmeasured worst-case allowance (2 GiB model and runtime plus 3 GiB inference per
process) would fit only one pod. S01-18 and S04-09 must measure the real peak. If it is
higher, lower `maxReplicaCount` or raise `pod-memory-mib`: the check recomputes the cap
from these numbers and fails if the manifest asks for more. **The S03-11 chart must set the
recognition container's requests and limits to the same values** (`cpu: 1000m`,
`memory: 1536Mi`) and set `KAFKA_BOOTSTRAP_SERVERS` to a fully qualified Service name
(the chart uses `cirrus-kafka.cirrus.svc.cluster.local:9092`). The KEDA operator resolves
that value in its own `keda` namespace, so a short name would not resolve there.
`make k8s-render` checks both against this ScaledObject.

## What is checked

`scripts/checks/recognition_autoscaling.py` and `tests/test_recognition_autoscaling.py`:

- **Consistency.** The trigger's topic and consumer group come from
  `infrastructure/kafka/topics.json`. `minReplicaCount`, `maxReplicaCount`,
  `pollingInterval` and `cooldownPeriod` are set explicitly. `maxReplicaCount` is at most
  the partition count and at most what the guest budget fits. Every trigger key is a real
  `kafka` scaler key, taken from KEDA's own scaler schema. KEDA silently ignores a misspelt
  key, and the CRD types metadata as a free string map, so this check is needed.
- **Lag replay.** [recognition-lag-burst.json](../../../tests/fixtures/autoscaling/recognition-lag-burst.json)
  is a synthetic series with one sample per HPA sync: idle, a lag of 9, a burst to 120
  photos, draining, then idle. It is replayed through a model of the KEDA kafka scaler
  (lag capped at partitions × threshold) and of the HPA controller (AverageValue target,
  0.1 tolerance, stabilization windows, Pods/Percent policies). The model is built from the
  manifest's own values, so it cannot drift from the manifest. The checks: no scale-up
  while the lag is at or under the threshold, scale-up on the first sample above it, never
  more than `maxReplicaCount` or the partition count, no return to the minimum within the
  scale-down window after the last high sample, and the minimum reached by
  window + one policy period per replica.
- **Schema.** `kubeconform -strict` (digest-pinned image, no network) validates the
  manifest against the vendored `ScaledObject` schema. An unknown or misspelt field fails.

The model reproduces the upstream HPA replica arithmetic. It is a check of the configured
policy, not proof that a cluster behaves the same way. The live check covers that.

## Live check (optional)

`scripts/kubernetes/keda_live_check.sh` starts one throwaway k3s container (pinned by
digest), installs the pinned KEDA release manifest with its images rewritten to digests,
and runs one Kafka broker and a sleeping stand-in for the recognition Deployment. The broker
takes TLS only on the address KEDA reads, from a throwaway CA (`scripts/tls/make-test-ca.sh`).
It then applies this ScaledObject and its TriggerAuthentication unchanged, and drives the lag by hand: 9, then 120, then all
offsets committed to the end. Every 5 s it records the replica count and the HPA metric
to `.local/s03-13/live.json`. It fails if the stand-in scales up under the threshold, if
the burst does not reach the cap, or if the return to the minimum falls outside the
expected window. It is not part of `make ci`: it needs network access, about 2 GiB of
RAM and about 8 minutes. The TLS version of the check has not been run yet.

## S03-24 burst evidence

S03-24 (#61) needs a real burst on the designated host: lag rising, Ready replicas
increasing within the cap, and lag returning to zero with no lost jobs.
`scripts/checks/burst_evidence.py` (`make burst-check`) checks one capture of that burst
and, with `--record FILE`, writes the `burst` object of the S04-15 release report
([release acceptance](../../../docs/operations/release-acceptance.md)). Without
`--capture` it reads the synthetic
[fixture](../../../tests/fixtures/autoscaling/burst-capture.json), which proves the checker,
not a deployment. Exit 0 = PASS, 1 = FAIL, 2 = the capture cannot be read.

A capture is one JSON object, `schema_version` 2, `kind` `cirrus-s03-24-burst-capture`:

| Field | Content |
| --- | --- |
| `origin`, `commit`, `host_id` | `designated-host` or `fixture`, the full candidate commit, the sanitized host ID |
| `plan` | The authorized, bounded workload: `photos`, `rate_per_minute`, `started_at` (UTC), `timeout_seconds`, and optionally `expected_outcome` (`completed`, the default, or `incomplete`) |
| `scaler` | `topic`, `consumer_group`, `lag_threshold`, `min_replicas`, `max_replicas` as deployed |
| `samples` | `{at, lag, ready_replicas}` for the `recognition` group on `photo.stored`, from before the first upload through the drain, at most 60 s apart |
| `accepted` | `{photo_id, at}` for every upload Attendance acknowledged with 201, from the uploader's own record, not from Kafka |
| `published` | `{photo_id, at}` for every `photo.stored` record of the burst sessions (first one per photo) |
| `outcomes` | `{photo_id, outcome, at}` for every terminal outcome seen: `completed`, `incomplete`, `failed` or `dlq`, repeats included |
| `finalized_sessions` | Sessions finalized during the burst window. Must be empty |
| `export_sha256` | SHA-256 of the reviewed P/A export |

It fails unless:

- the scaler is this ScaledObject;
- the accepted uploads match the plan's count, rate and window;
- every accepted upload was published to `photo.stored`, and every published photo was
  accepted. An upload acknowledged but never published by the outbox is a loss;
- lag starts at 0 with `minReplicaCount` Ready, rises above `lagThreshold`, Ready replicas
  rise while lag is still queued and never pass `maxReplicaCount`, and lag ends at 0
  within the timeout;
- the samples cover the whole workload: the last one is no earlier than the last
  upload, publication and outcome;
- every accepted photo has exactly one kind of outcome within the timeout, and it is the
  plan's `expected_outcome`; no photo failed or went to the DLQ, and no outcome names a
  photo that wasn't accepted. A repeated outcome is counted as a duplicate, not a loss;
- no session was finalized;
- the export is the tracked golden CSV.

`expected_outcome` is `completed` unless the plan sets `incomplete`. Recognition publishes
`incomplete` for a photo in which it finds no face (`services/recognition/runtime.py`),
and the uploader sends only faceless synthetic photos, so a burst of them expects
`incomplete`. That burst shows queueing, scaling, drain and per-photo accounting: every
photo was processed once, none failed, none was lost. It does not show recognition
accuracy; the golden workflow covers that. In the release `burst` record, `completed_jobs`
counts the jobs that reached the expected outcome; the capture keeps which one it was.

The checker shows that a capture is complete and consistent. It cannot show that the
capture came from the deployment; the release reviewer confirms that.

### Collecting the capture

`scripts/kubernetes/burst_collect.py` writes the capture on the designated host and then
runs the checker on it. It needs `kubectl` access to the `cirrus` namespace and only
reads: `kubectl get` of the `cirrus-recognition` Deployment and ScaledObject, and
`kubectl exec` of the Kafka CLI tools in `cirrus-kafka-0`. It has no database access, uploads
nothing, and never sees a photograph.

The accepted uploads come from the uploader, independently of Kafka, in a file passed as
`--uploads`: `{"uploads": [{"photo_id", "session_id", "at"}, ...]}`, one row per 201
response, with `photo_id` and `session_id` from the response body and `at` the UTC time
the response arrived. Every row must name a burst session. The collector does not make
this file; `scripts/kubernetes/burst_upload.py` sends the photos and writes it. The
uploader adds `"complete": true` and `"completed_at"` only after its last planned 201, with
no error and before its deadline. That is its completion signal: the collector does not
settle before it sees it, and refuses (exit 2) a file without it.

1. Do the golden workflow first and keep its reviewed export (criterion 1 of S03-24).
2. Create fresh burst sessions that are used for nothing else, and agree the photo count,
   rate and timeout with the owner of #61.
3. Make the synthetic photo set. The uploader sends nothing else: every file must be
   byte-for-byte what `synthesize` writes for its name (faceless grey stripes, no person).
   Nothing in `.local/` is committed. Recognition reports these faceless photos as
   `incomplete` (the #61 rehearsal saw that for all 30), so collect with
   `--expected-outcome incomplete`. Not yet shown on the cluster: that their inference cost
   builds lag above `lagThreshold` at the agreed rate. The face detector runs at the full
   frame size, so larger photos take longer. Lag only builds if one pod takes longer per
   photo than the gap between uploads (0.5 s at 120/min). Measured offline with the code
   and models of Y, at the pod's 1 CPU and 1536 MiB, in #61: 1920×1440 takes about 0.22 s
   (peak about 0.4 GiB), 3456×2592 about 0.66 s (about 0.9 GiB), 4096×3072 about 1.0 s
   (about 1.2 GiB). 4096×4096 reached the 1536 MiB limit. Check the size, rate and
   `--parallel` in a rehearsal before the evidence run.

   ```sh
   python3 -B scripts/kubernetes/burst_upload.py synthesize \
     --out-dir .local/s03-24/photos --count <n> [--width 640 --height 480]
   ```

   Put the burst teacher's Keystone token in a file only you can read
   (`chmod 600 .local/s03-24/teacher.token`). It is never passed on the command line and
   the uploader never prints or writes it.
4. Start the collector:

   ```sh
   python3 -B scripts/kubernetes/burst_collect.py --sessions <id>[,<id>...] \
     --photos <n> --rate <per-minute> --timeout <seconds> --commit <candidate> \
     --host-id <host> --export <reviewed.csv> --uploads .local/s03-24/uploads.json \
     --out .local/s03-24/burst-capture.json --expected-outcome incomplete \
     --record .local/s03-24/burst-record.json [--tls-ca /etc/kafka/ca/ca.pem]
   ```

   Use `--tls-ca` once Kafka takes TLS only; the tools then verify the broker against the
   chart's CA.
5. When it prints `START UPLOADS`, start the uploader in a second shell with the same
   sessions, count and rate. Give it a `--deadline` no later than the one the collector
   prints (`started_at` + `--timeout`), and earlier by the time the queue needs to drain:
   the outcomes must also arrive within the timeout. Don't finalize the sessions.

   ```sh
   python3 -B scripts/kubernetes/burst_upload.py upload --base-url https://<attendance-host> \
     --sessions <id>[,<id>...] --photos <n> --rate <per-minute> \
     --photo-dir .local/s03-24/photos --auth-file .local/s03-24/teacher.token \
     --uploads .local/s03-24/uploads.json --deadline <YYYY-MM-DDTHH:MM:SSZ> \
     [--ca-file <ca.pem>] [--parallel <1-4>]
   ```

   It sends exactly `--photos` uploads, round-robin over the sessions. With `--parallel 1`
   (the default) it sends one at a time and starts each one no sooner than 60/`--rate`
   seconds after the previous 201 arrived, so it can't go faster than one request round
   trip (about 0.86 s each in the #61 rehearsals, about 70/min). With `--parallel N` (at
   most 4) up to N uploads are in flight at once. Upload 1 goes alone, and upload *n* starts
   no sooner than the first 201 plus (*n* − 1) × 60/`--rate` seconds, and no sooner than
   60/`--rate` after the previous start. So starts are never faster than one per
   60/`--rate`, even after a slow reply (no catch-up burst), and the acknowledged rate the
   checker computes never exceeds `--rate`. After the first error no upload
   starts; those already in flight finish, and their 201s are recorded.
   Upload *n* always has the Idempotency-Key and X-Correlation-ID `burst-<run>-<n>` and the
   same bytes, so a retry after a network error (up to `--retries`, default 2) recovers the
   original photo instead of storing a second one. It rewrites `--uploads` after every
   201, so the file lists every 201 received even if the run stops. Any other status stops
   the run; so does a network error that the retries don't recover. No upload or retry
   starts at or after `--deadline`, or with less than 0.25 s left before it (no connection
   is opened then), and no request runs past it: each attempt has one
   absolute limit on the monotonic clock (the deadline, or `--request-timeout` from its
   start if that is sooner) that bounds the whole exchange, from the name lookup and
   connect through the TLS handshake, the send, the response headers and the body. Before
   each socket step the timeout is set to the time left, and the response is read in small
   chunks with the limit checked between them, so a slow connect or a server that trickles
   bytes cannot stretch a request past the deadline. At the deadline the connection is
   closed, that photo is not recorded, and the file stays incomplete (the server may still
   have stored it; the check then fails, as it should). A `--request-timeout` cut short of
   the deadline is a network error and is retried. The run is refused up front if the
   paced plan cannot fit before the deadline. A 201 that still arrives after the deadline
   (for example after a wall-clock step) is recorded, and the run fails. Exit 0 = exactly `--photos` 201s, no error,
   file marked complete; 1 = an error happened or the deadline was reached, also after a
   retry recovered (the output says which upload; the file is not marked complete); 2 =
   bad arguments or inputs, nothing sent. It refuses an
   existing `--uploads` file. Plain `http` is accepted only to a loopback address (for
   example through `kubectl port-forward`); otherwise use `https`, verified against
   `--ca-file` or the system CAs.

Every `--interval` seconds (default 15) it samples the lag of group `recognition` on
`photo.stored` and the Ready replicas. A partition with no committed offset counts its
whole log, as the ScaledObject's `offsetResetPolicy: earliest` does. It stops once the
uploader has marked `--uploads` complete and, after that, lag has risen and stayed at 0
for `--settle` samples, or at the timeout. So a short drain to 0 while photos are still
being sent does not end the capture; the final drain is always observed after the last
upload. If the uploader never marks the file complete, the collector samples to the
timeout and then exits 2: that burst cannot be checked, so start again with fresh
sessions. It then reads
these topics from the beginning, keeping only the burst sessions:

- `photo.stored`: what the Attendance outbox published. A repeated record for the same photo is reported, not
  counted twice.
- `recognition.completed`: outcomes. `job_id` is mapped back to the photo the way
  `services/recognition/worker.py` derives it. The outcome is recorded as published
  (`completed`, `incomplete` or `failed`); the checker compares it with `--expected-outcome`.
- `photo.stored.recognition.dlq`: mapped back by `source_event_id`.
- `attendance.generated`: finalizations of the burst sessions.

An outcome of a burst session that names no accepted photo is kept, so the check fails. So
is a DLQ record that names no known `photo.stored` event, if it is inside the capture window
(from `started_at` to the last sample); one from before or after is unrelated and ignored.
A DLQ record of a burst photo is kept whatever its time, so a late one fails the timeout rule. Exit codes are the checker's; 2 also means the cluster or the `--uploads` file could not be read.
Use `--origin fixture` for a rehearsal anywhere else.

## Pins and vendored files

`infrastructure/versions.toml` pins KEDA (`kubernetes.keda`, its three images) and the
`kubeconform`, `k3s` and `yq` images. [schemas/scaledobject_v1alpha1.json](../../../tests/fixtures/autoscaling/schemas/scaledobject_v1alpha1.json)
and [kafka-scaler-parameters.json](../../../tests/fixtures/autoscaling/kafka-scaler-parameters.json)
come from the KEDA release files, which are checked by SHA-256. After a KEDA upgrade,
regenerate them with `scripts/kubernetes/vendor_keda.sh`, after updating the version and
hashes in `scripts/kubernetes/vendor_keda.py`.
