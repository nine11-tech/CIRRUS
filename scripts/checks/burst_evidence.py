"""S03-24 burst evidence: check one captured photo burst and emit its release record. Python 3.12+, stdlib.

    python3 -B scripts/checks/burst_evidence.py [--capture FILE] [--record OUT]

The capture is what the operator collects on the designated host during the bounded burst of
issue #61: the authorized plan, timestamped consumer-group lag and Ready recognition replicas
from the baseline through scale-up and drain, the uploads Attendance acknowledged (from the
uploader's own record of each 201 response, not from Kafka), the photo.stored records published
for them, every terminal outcome seen (recognition.completed, failure or DLQ), the sessions
finalized during the window, and the SHA-256 of the reviewed export. The format is in
infrastructure/kubernetes/autoscaling/README.md ("S03-24 burst evidence").

The checker fails unless:
  - the scaler in the capture is the reviewed ScaledObject (topic, group, threshold, min, max);
  - the uploads stay inside the authorized plan: photo count, rate and timeout;
  - every acknowledged upload was published to photo.stored, and every burst photo.stored record
    belongs to an acknowledged upload (an outbox that never publishes is a loss);
  - lag starts at zero with the minimum Ready replicas, rises above the threshold, Ready replicas
    rise while lag is still queued, never pass the cap, and lag is back to zero inside the timeout;
  - the samples cover the whole workload: the last one is no earlier than the last upload,
    publication and outcome;
  - every accepted photo has exactly one terminal outcome kind, it is the plan's expected outcome
    ("completed" unless the plan says "incomplete"), no photo failed or went to the DLQ, and no
    outcome names a photo that was not accepted (repeats of the same outcome are counted as
    duplicates). "incomplete" is what services/recognition/runtime.py publishes for a photo in
    which it finds no face, so a plan of faceless synthetic photos expects it;
  - no session was finalized during the burst (finalization stays with a human reviewer);
  - the export SHA-256 is the tracked golden CSV.

With --record it writes the `burst` object of the S04-15 release report
(docs/operations/release-acceptance.md). The checker proves the capture is complete and
consistent; that the capture came from the deployment is for the release reviewer to confirm.
The default capture is a synthetic fixture, not a measurement.
Exit 0 = PASS, 1 = FAIL, 2 = the capture cannot be read.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml'
GOLDEN = ROOT / 'tests/fixtures/attendance/expected-reviewed.csv'
CAPTURE = ROOT / 'tests/fixtures/autoscaling/burst-capture.json'
KIND = 'cirrus-s03-24-burst-capture'
SCHEMA_VERSION = 2
ORIGINS = ('fixture', 'designated-host')
OUTCOMES = ('completed', 'incomplete', 'failed', 'dlq')
# The terminal outcome a plan may expect for every photo. "incomplete" is the worker's outcome for a
# photo without a face (services/recognition/runtime.py); burst_upload.py synthesizes only those.
EXPECTED_OUTCOMES = ('completed', 'incomplete')
# A gap longer than this between two samples could hide a replica count above the cap or a
# lag that never drained; four HPA syncs of 15 s.
MAX_SAMPLE_GAP = timedelta(seconds=60)
# The observed upload rate may exceed the authorized rate by this much (clock granularity).
RATE_SLACK = 1.1
HEX40 = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')
IDENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}')
UTC = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z')


class Unreadable(ValueError):
    """The capture does not have the shape this checker reads."""


def need(value, kind, where):
    if not isinstance(value, kind) or isinstance(value, bool) and kind is not bool:
        raise Unreadable(f'{where} must be {kind.__name__}')
    return value


def fields(value, where, names):
    need(value, dict, where)
    missing = [n for n in names.split() if n not in value]
    if missing:
        raise Unreadable(f'{where} is missing {", ".join(missing)}')
    return value


def count(value, where, minimum=0):
    if need(value, int, where) < minimum:
        raise Unreadable(f'{where} must be at least {minimum}')
    return value


def moment(value, where):
    if not UTC.fullmatch(need(value, str, where)):
        raise Unreadable(f'{where} must be a UTC time like 2027-01-03T19:00:00Z')
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def ident(value, where):
    if not IDENT.fullmatch(need(value, str, where)):
        raise Unreadable(f'{where} must be a plain identifier')
    return value


def reviewed_scaler(manifest_path=MANIFEST):
    spec = json.loads(Path(manifest_path).read_text(encoding='utf-8'))['spec']
    meta = spec['triggers'][0]['metadata']
    return {'topic': meta['topic'], 'consumer_group': meta['consumerGroup'],
            'lag_threshold': int(meta['lagThreshold']), 'min_replicas': int(spec['minReplicaCount']),
            'max_replicas': int(spec['maxReplicaCount'])}


def golden_sha256(path=GOLDEN):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(capture):
    """Parse the capture into plain values, or raise Unreadable."""
    fields(capture, 'capture', 'schema_version kind origin commit host_id plan scaler samples '
                               'accepted published outcomes finalized_sessions export_sha256')
    if capture['schema_version'] != SCHEMA_VERSION or capture['kind'] != KIND:
        raise Unreadable(f'schema_version must be {SCHEMA_VERSION} and kind "{KIND}"')
    if capture['origin'] not in ORIGINS:
        raise Unreadable(f'origin must be one of {", ".join(ORIGINS)}')
    if not HEX40.fullmatch(need(capture['commit'], str, 'commit')):
        raise Unreadable('commit must be the full 40-character candidate commit')
    ident(capture['host_id'], 'host_id')
    if not HEX64.fullmatch(need(capture['export_sha256'], str, 'export_sha256')):
        raise Unreadable('export_sha256 must be 64 lowercase hex digits')
    plan = fields(capture['plan'], 'plan', 'photos rate_per_minute started_at timeout_seconds')
    plan = {'photos': count(plan['photos'], 'plan.photos', 1),
            'rate_per_minute': count(plan['rate_per_minute'], 'plan.rate_per_minute', 1),
            'started_at': moment(plan['started_at'], 'plan.started_at'),
            'timeout': timedelta(seconds=count(plan['timeout_seconds'], 'plan.timeout_seconds', 1)),
            'expected': plan.get('expected_outcome', 'completed')}
    if plan['expected'] not in EXPECTED_OUTCOMES:
        raise Unreadable(f'plan.expected_outcome must be one of {", ".join(EXPECTED_OUTCOMES)}')
    scaler = fields(capture['scaler'], 'scaler',
                    'topic consumer_group lag_threshold min_replicas max_replicas')
    samples = []
    for i, s in enumerate(need(capture['samples'], list, 'samples')):
        fields(s, f'samples[{i}]', 'at lag ready_replicas')
        samples.append((moment(s['at'], f'samples[{i}].at'), count(s['lag'], f'samples[{i}].lag'),
                        count(s['ready_replicas'], f'samples[{i}].ready_replicas')))
    accepted, published = [], []
    for name, out in (('accepted', accepted), ('published', published)):
        for i, a in enumerate(need(capture[name], list, name)):
            fields(a, f'{name}[{i}]', 'photo_id at')
            out.append((ident(a['photo_id'], f'{name}[{i}].photo_id'), moment(a['at'], f'{name}[{i}].at')))
    outcomes = []
    for i, o in enumerate(need(capture['outcomes'], list, 'outcomes')):
        fields(o, f'outcomes[{i}]', 'photo_id outcome at')
        if o['outcome'] not in OUTCOMES:
            raise Unreadable(f'outcomes[{i}].outcome must be one of {", ".join(OUTCOMES)}')
        outcomes.append((ident(o['photo_id'], f'outcomes[{i}].photo_id'), o['outcome'],
                         moment(o['at'], f'outcomes[{i}].at')))
    finalized = [ident(s, f'finalized_sessions[{i}]')
                 for i, s in enumerate(need(capture['finalized_sessions'], list, 'finalized_sessions'))]
    return plan, scaler, samples, accepted, published, outcomes, finalized


def check(capture, scaler_reviewed=None, golden=None):
    """Return (problems, record, summary). The record is the release `burst` object, or None on
    failure; the summary holds the reconciled counts for the report."""
    scaler_reviewed = reviewed_scaler() if scaler_reviewed is None else scaler_reviewed
    golden = golden_sha256() if golden is None else golden
    plan, scaler, samples, accepted, published, outcomes, finalized = read(capture)
    problems = []
    end = plan['started_at'] + plan['timeout']

    for key, want in scaler_reviewed.items():
        if scaler.get(key) != want:
            problems.append(f'scaler {key} is {scaler.get(key)!r}; the reviewed ScaledObject has {want!r}')
    threshold, floor, cap = scaler_reviewed['lag_threshold'], scaler_reviewed['min_replicas'], scaler_reviewed['max_replicas']

    # The authorized, bounded workload.
    ids = [photo for photo, _ in accepted]
    if len(set(ids)) != len(ids):
        problems.append('an accepted photo ID appears more than once')
    if len(accepted) != plan['photos']:
        problems.append(f'{len(accepted)} photos accepted; the plan authorized {plan["photos"]}')
    times = sorted(when for _, when in accepted)
    if times and (times[0] < plan['started_at'] or times[-1] > end):
        problems.append('an upload was accepted outside the planned window')
    if len(times) > 1:
        span = (times[-1] - times[0]).total_seconds()
        rate = (len(times) - 1) * 60 / span if span else float('inf')
        if rate > plan['rate_per_minute'] * RATE_SLACK:
            problems.append(f'uploads ran at {rate:.1f}/min; the plan authorized {plan["rate_per_minute"]}/min')

    # Acknowledged uploads against photo.stored: the outbox must publish every one, and nothing else.
    stored = [photo for photo, _ in published]
    if len(set(stored)) != len(stored):
        problems.append('a published photo ID appears more than once')
    unpublished = [p for p in dict.fromkeys(ids) if p not in set(stored)]
    if unpublished:
        problems.append(f'{len(unpublished)} acknowledged upload(s) never reached photo.stored, '
                        f'e.g. {unpublished[0]}')
    unacknowledged = sorted(set(stored) - set(ids))
    if unacknowledged:
        problems.append(f'{len(unacknowledged)} photo.stored record(s) have no acknowledged upload, '
                        f'e.g. {unacknowledged[0]}')

    # Lag and Ready replicas from the baseline through scale-up and drain.
    if len(samples) < 3:
        return problems + ['need at least three samples: baseline, burst and drain'], None, {}
    at = [s[0] for s in samples]
    lags = [s[1] for s in samples]
    ready = [s[2] for s in samples]
    if any(b <= a for a, b in zip(at, at[1:])):
        problems.append('sample times must increase')
    elif any(b - a > MAX_SAMPLE_GAP for a, b in zip(at, at[1:])):
        problems.append(f'a gap between samples exceeds {int(MAX_SAMPLE_GAP.total_seconds())} s')
    if at[0] > plan['started_at']:
        problems.append('the first sample is after the burst started; no baseline')
    if lags[0] != 0 or ready[0] != floor:
        problems.append(f'baseline must be lag 0 with {floor} Ready replica(s), got lag {lags[0]} '
                        f'with {ready[0]}')
    above = [i for i, lag in enumerate(lags) if lag > threshold]
    if not above:
        problems.append(f'lag never rose above the threshold {threshold}; not a burst')
    elif not any(ready[i] > ready[0] and lags[i] > 0 for i in range(above[0], len(samples))):
        problems.append('Ready replicas did not rise while lag was queued')
    over = [i for i, n in enumerate(ready) if n > cap]
    if over:
        problems.append(f'{ready[over[0]]} Ready replicas at {samples[over[0]][0]:%H:%M:%S}, above the cap {cap}')
    peak = lags.index(max(lags))
    drained = next((i for i in range(peak, len(samples)) if lags[i] == 0), None)
    if lags[-1] != 0 or drained is None:
        problems.append('lag did not return to zero')
    elif at[drained] > end:
        problems.append(f'lag reached zero at {at[drained]:%H:%M:%S}, after the {int(plan["timeout"].total_seconds())} s timeout')
    # The samples must cover the whole workload, or the final zero lag could predate work still to come.
    events = ([('upload', w) for _, w in accepted] + [('publication', w) for _, w in published]
              + [('outcome', w) for _, _, w in outcomes])
    if events:
        what, latest = max(events, key=lambda e: e[1])
        if latest > at[-1]:
            problems.append(f'sampling ended at {at[-1]:%H:%M:%S}, before the last {what} at {latest:%H:%M:%S}')

    # Reconcile accepted IDs to terminal outcomes.
    seen = {}
    for photo, outcome, when in outcomes:
        seen.setdefault(photo, []).append((outcome, when))
    unknown = sorted(set(seen) - set(ids))
    if unknown:
        problems.append(f'{len(unknown)} outcome(s) for photos that were not accepted, e.g. {unknown[0]}')
    lost = [p for p in ids if p not in seen]
    conflicting = [p for p in ids if len({o for o, _ in seen.get(p, [])}) > 1]
    failed = [p for p in ids if p not in conflicting and {o for o, _ in seen.get(p, [])} & {'failed', 'dlq'}]
    late = [p for p in ids if any(w > end for _, w in seen.get(p, []))]
    duplicates = sum(len(v) - 1 for p, v in seen.items() if p in ids and p not in conflicting)
    # One outcome kind per photo here; which kind it is decides whether it matches the plan.
    settled = {p: seen[p][0][0] for p in dict.fromkeys(ids)
               if p in seen and p not in conflicting and p not in failed}
    expected = plan['expected']
    processed = [p for p, outcome in settled.items() if outcome == expected]
    unexpected = [p for p, outcome in settled.items() if outcome != expected]
    if lost:
        problems.append(f'{len(lost)} accepted photo(s) have no terminal outcome (lost), e.g. {lost[0]}')
    if conflicting:
        problems.append(f'{len(conflicting)} photo(s) have conflicting outcomes, e.g. {conflicting[0]}')
    if failed:
        problems.append(f'{len(failed)} photo(s) failed or went to the DLQ, e.g. {failed[0]}')
    if unexpected:
        problems.append(f'{len(unexpected)} photo(s) ended "{settled[unexpected[0]]}"; the plan expects '
                        f'"{expected}" for every photo, e.g. {unexpected[0]}')
    if late:
        problems.append(f'{len(late)} outcome(s) arrived after the timeout, e.g. {late[0]}')

    if finalized:
        problems.append(f'{len(finalized)} session(s) were finalized during the burst; '
                        'finalization must wait for a human reviewer')
    if capture['export_sha256'] != golden:
        problems.append('the reviewed export SHA-256 is not the golden CSV')

    summary = {'submitted': len(ids), 'expected': expected,
               'completed': sum(o == 'completed' for o in settled.values()),
               'incomplete': sum(o == 'incomplete' for o in settled.values()), 'lost': len(lost),
               'failed_or_dlq': len(failed), 'duplicates': duplicates, 'peak_lag': max(lags),
               'peak_ready': max(ready), 'cap': cap, 'threshold': threshold}
    if problems:
        return problems, None, summary
    # The release record's completed_jobs counts jobs that reached the plan's expected terminal
    # outcome; on PASS that is every submitted job. The capture keeps which outcome it was.
    record = {'export_sha256': capture['export_sha256'], 'replica_cap': cap,
              'submitted_jobs': len(ids), 'completed_jobs': len(processed), 'lost_jobs': len(lost),
              'samples': [{'lag': lag, 'replicas': n} for lag, n in zip(lags, ready)]}
    return [], record, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--capture', type=Path, default=CAPTURE)
    parser.add_argument('--record', type=Path, help='write the release `burst` object here on PASS')
    args = parser.parse_args(argv)
    try:
        capture = json.loads(args.capture.read_text(encoding='utf-8'))
        problems, record, summary = check(capture)
    except (OSError, json.JSONDecodeError, Unreadable) as error:
        print(f'FAIL cannot read {args.capture}: {error}')
        return 2
    print(f'Burst capture {args.capture} (origin {capture["origin"]}, commit {capture["commit"][:12]})')
    print(' '.join(f'{k}={v}' for k, v in summary.items()))
    for problem in problems:
        print(f'  FAIL {problem}')
    if problems:
        return 1
    if args.record:
        args.record.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
        print(f'release burst record written to {args.record}')
    if capture['origin'] == 'fixture':
        print('PASS (synthetic fixture: proves the checker, not a deployment)')
    else:
        print('PASS (the release reviewer still confirms the capture came from the deployment)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
