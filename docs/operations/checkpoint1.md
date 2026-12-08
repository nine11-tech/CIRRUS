# S02-19 integration checkpoint 1 runner

Issue #37 (S02-19); R5 provides the broker run and the joint runner. The checkpoint itself
needs the attendance upload endpoint (R3), the Swift adapter and endpoint (R2) and a runnable
recognition worker (R4). See the [workplan on #37](https://github.com/nine11-tech/CIRRUS/issues/37).

```sh
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock -r tests/kafka/requirements.lock
make checkpoint1                                        # stand-in rehearsal
python3 tests/integration/checkpoint1.py --config FILE  # another configuration
```

Docker is required for the broker. The record is written to
`.local/s02-19/checkpoint1-<UTC time>.json` (ignored by Git), or to `--record FILE`.

## What one run does

1. **Preflight.** The configuration is checked. An evidence run (`"evidence": true`) refuses
   stand-in services, generated identities and the stand-in storage probe. It also needs a
   clean, identifiable commit.
2. **Broker.** A throwaway single-node broker starts from the pinned image, using the S02-11
   helper `scripts/kafka/broker_check.py`. The catalogue topics are created with
   auto-create off, and a topic that already holds records stops the run. The broker is
   removed afterwards. Topic names stay the catalogue names, so isolation comes from a fresh
   broker for every run: a run can never write to a shared broker.
3. **Services.** The configured processes start in order, and the runner waits for each
   `ready_url`. Each process gets:
   - `KAFKA_BOOTSTRAP_SERVERS`: the throwaway broker, and the only way it is given;
   - `CIRRUS_RUN_DIR`: an owner-only folder for this run;
   - `CIRRUS_CHECKPOINT_IDENTITIES`: the path of an owner-only JSON file with the identities
     (`bearer` for the upload; `uploader`, `worker` and `reader` storage identities). The
     values never appear in the configuration, logs or record;
   - `CIRRUS_CHECKPOINT_BINDING`: the run-unique synthetic binding (`session_id`,
     `module_id`, `snapshot_id`, `roster_version`).
4. **Upload.** One generated 16×16 PNG, with no faces and no real person, is sent to
   `POST /sessions/{session_id}/photos` as in the S01-08 contract: bearer token,
   `X-Correlation-ID`, `Idempotency-Key`, and a multipart `file`.
5. **Evidence**, from this run only:

   | Check | Pass condition |
   | --- | --- |
   | upload | HTTP 201 with exactly the contract body; state `stored`; the same session and correlation ID |
   | kafka | exactly one `photo.stored`, keyed by the photo ID, passing the S02-11 consumer check, with the upload's correlation ID, binding and the MD5 ETag of the bytes, and no bytes; exactly one `recognition.completed` with the same correlation ID and session/snapshot/roster binding; an empty DLQ |
   | offsets | the `photo.stored` consumer group has committed every partition to its end |
   | storage | the object named by `photo.stored` exists; its ETag is the MD5 of the upload; the reader identity reads back the same bytes; an anonymous read returns 401 or 403 |
   | references | exactly one reference row for the photo, holding the same container, object ID and ETag, and no copy of the bytes (raw, hex or base64) anywhere in the session's rows |

6. **Cleanup** always runs, and a failed step fails the run. It removes the synthetic object
   and the session's reference rows (`reference_cleanup`), stops the services, removes the
   broker and deletes the run folder.
7. **Record.** A sanitized JSON record holds the UTC times, commit SHA and dirty flag, host,
   Kafka image, binding, correlation ID, photo SHA-256 and size, event IDs, object
   reference, each check and cleanup result, and PASS/FAIL. It holds no identities and no
   image bytes.

## Configuration

`tests/integration/checkpoint1.standins.json` is the rehearsal. A real configuration has the
same keys:

| Key | Meaning |
| --- | --- |
| `evidence` | `true` only for the joint run on the powerful PC |
| `identities` | `generate` (stand-ins only) or `external`: `CIRRUS_CHECKPOINT_IDENTITIES` names an owner-only file delivered outside GitHub |
| `ports` | names that get a free local port, used as `{port_<name>}` |
| `services` | `name`, `command`, optional `env`, `ready_url`; the `uploader` also has `base_url` |
| `storage_probe` | how the runner reads storage. Only `standin-http` exists now; the Swift probe comes with the S02-08 adapter |
| `reference_probe` | a command; the runner appends the session ID. It prints a JSON list of rows normalized to `photo_id`, `session_id`, `container`, `object_id`, `etag` (plus any other columns) |
| `reference_cleanup` | optional command; the runner appends the session ID |

Placeholders: `{python}`, `{root}`, `{run_dir}`, `{bootstrap}`, `{port_<name>}`.

## What the real pieces need to provide

- **Uploader (R3):** a launch command and a readiness URL. It reads `KAFKA_BOOTSTRAP_SERVERS`
  and its storage credential, and serves `POST /sessions/{session_id}/photos` as in the
  contract. It also needs a way to seed the run's synthetic session from
  `CIRRUS_CHECKPOINT_BINDING`, and a read-only reference query for `reference_probe`.
- **Worker (R4):** a launch command. It reads `KAFKA_BOOTSTRAP_SERVERS` and its reader
  credential, and commits a `photo.stored` offset only after its output is confirmed.
- **Swift (R2):** the adapter's configuration (auth URL, the container, the object-name
  rule) and the reader/owner credentials for the probe and cleanup, delivered outside
  GitHub.

## Stand-ins

`tests/integration/checkpoint1_standins.py` holds **test stand-ins**, run as separate
processes:

- **object store:** Swift-shaped HTTP with MD5 ETags, a token per identity, and 401 without
  a token;
- **uploader:** the contract endpoint around the S02-14 upload stand-in, with references
  kept in a JSON-lines file instead of PostgreSQL;
- **worker:** the S02-12 `RecognitionWorker` and `process_message` in a consumer loop, with
  a stub recognizer.

They exist so the runner is tested before the real pieces land. A stand-in record says
"stand-in rehearsal: NOT S02-19 evidence", and an evidence configuration refuses them.

## Limits

- No real Swift, PostgreSQL, upload endpoint or recognition model is exercised yet.
  S02-19's acceptance criteria stay open until the joint run with `"evidence": true` passes
  and its record is attached to #37.
- The runner checks one upload. Retries, duplicates and failure paths are covered by S02-14,
  S03-05 and S04-03.
