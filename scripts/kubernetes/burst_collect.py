"""S03-24 burst collector: record one bounded burst on the cluster as a capture. Python 3.12+, stdlib + kubectl.

    python3 -B scripts/kubernetes/burst_collect.py --sessions S1,S2 --photos 36 --rate 60 \
        --timeout 600 --commit SHA --host-id HOST --export reviewed.csv --uploads uploads.json \
        --out capture.json [--expected-outcome completed|incomplete] [--namespace cirrus] \
        [--tls-ca /etc/kafka/ca/ca.pem] [--record burst.json]

1. Samples consumer-group lag of `recognition` on photo.stored (kafka-consumer-groups in the broker
   pod) and Ready replicas of the cirrus-recognition Deployment every --interval seconds.
2. After --baseline idle samples it prints "START UPLOADS" with the start time and the latest
   uploader --deadline (start + --timeout). The operator then sends the authorized photos into
   the named burst sessions through the Attendance API with scripts/kubernetes/burst_upload.py,
   which records every 201 response in --uploads; this script uploads nothing.
3. It stops once the uploader has marked --uploads complete and, after that, lag has risen and
   stayed at zero for --settle samples; or at the timeout. A lag that drains to zero while the
   uploader is still sending does not end it.
4. It reads --uploads, the acknowledged uploads, independently of Kafka. Then it reads back, from
   the start of each topic: photo.stored (what the Attendance outbox published for the burst
   sessions), recognition.completed (outcomes; job_id is derived from photo_id exactly as
   services/recognition/worker.py does), the photo.stored DLQ (mapped back by source_event_id)
   and attendance.generated (finalizations of the burst sessions).
5. It reads the deployed ScaledObject, hashes --export (the reviewed P/A export of the golden
   workflow), writes the capture and runs scripts/checks/burst_evidence.py on it.

It only reads: kubectl get, and kubectl exec of the Kafka CLI tools in the broker pod. It needs
no database access and never sees photographs. With --tls-ca (the chart's CA path once Kafka
takes TLS only) the tools connect over verified TLS.
Exit codes are burst_evidence.py's: 0 PASS, 1 FAIL, 2 the cluster or --uploads could not be read.

--uploads is a JSON object {"uploads": [{"photo_id", "session_id", "at"}, ...]}: one row per 201
response, with photo_id and session_id from the response body and "at" the UTC time the response
arrived (like 2027-01-03T19:00:31Z). Every row must name a burst session. "complete": true and
"completed_at" (no earlier than any row) are the uploader's completion signal, written only after
its last planned 201. A file without them (the uploader stopped early or is still sending) is
refused with exit 2.
"""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import burst_evidence  # noqa: E402

TOPICS = ROOT / 'infrastructure/kafka/topics.json'
PHOTO_TOPIC = 'photo.stored'
RESULT_TOPIC = 'recognition.completed'
FINALIZED_TOPIC = 'attendance.generated'
GROUP = 'recognition'
DEPLOYMENT = 'cirrus-recognition'
SCALED_OBJECT = 'cirrus-recognition'
KAFKA_POD = 'cirrus-kafka-0'
BOOTSTRAP = 'cirrus-kafka:9092'
# Runs in the broker pod. Arguments arrive as positional parameters, never inside the script.
# Kafka 4.x: both tools take --command-config; the console consumer's deprecated --consumer.config
# prints a warning on stdout, which the strict record parser refuses.
TOOL = r'''
tool=$1 boot=$2 ca=$3; shift 3
export KAFKA_HEAP_OPTS=-Xmx128m
p=
if [ -n "$ca" ]; then
  p=/tmp/cirrus-burst-client.properties
  printf 'security.protocol=SSL\nssl.truststore.type=PEM\nssl.truststore.location=%s\nssl.endpoint.identification.algorithm=https\n' "$ca" > "$p"
fi
case $tool in
  groups) exec /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server "$boot" ${p:+--command-config "$p"} "$@" ;;
  consume) exec /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server "$boot" ${p:+--command-config "$p"} "$@" ;;
esac
exit 64
'''


class ClusterError(RuntimeError):
    """The cluster did not answer in the expected form."""


def stable_id(kind, photo_id):
    """services/recognition/worker.py _stable_id; tests/test_burst_collect.py checks they agree."""
    return sha256(f'{kind}:{photo_id}'.encode('utf-8')).hexdigest()[:32]


def utc(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def from_ms(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def run_command(argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClusterError(f'{argv[0]}: {error}') from None
    if done.returncode:
        raise ClusterError(f'{" ".join(argv[:6])} ... exit {done.returncode}: {done.stderr.strip()[:300]}')
    return done.stdout


class Cluster:
    def __init__(self, namespace='cirrus', kafka_pod=KAFKA_POD, bootstrap=BOOTSTRAP, tls_ca='',
                 kubectl='kubectl', run=run_command):
        self.namespace, self.kafka_pod, self.bootstrap, self.tls_ca = namespace, kafka_pod, bootstrap, tls_ca
        self.kubectl, self.run = kubectl, run

    def kafka(self, tool, *args):
        return self.run([self.kubectl, '-n', self.namespace, 'exec', self.kafka_pod, '-c', 'kafka', '--',
                         'sh', '-c', TOOL, 'sh', tool, self.bootstrap, self.tls_ca, *args])

    def get(self, kind, name):
        try:
            return json.loads(self.run([self.kubectl, '-n', self.namespace, 'get', kind, name, '-o', 'json']))
        except json.JSONDecodeError:
            raise ClusterError(f'kubectl get {kind} {name} did not return JSON') from None

    def lag(self, partitions, group=GROUP, topic=PHOTO_TOPIC):
        return parse_lag(self.kafka('groups', '--describe', '--group', group), topic, partitions)

    def ready(self, deployment=DEPLOYMENT):
        return int(self.get('deployment', deployment).get('status', {}).get('readyReplicas') or 0)

    def scaler(self, name=SCALED_OBJECT):
        spec = self.get('scaledobject', name)['spec']
        meta = spec['triggers'][0]['metadata']
        return {'topic': meta['topic'], 'consumer_group': meta['consumerGroup'],
                'lag_threshold': int(meta['lagThreshold']), 'min_replicas': int(spec['minReplicaCount']),
                'max_replicas': int(spec['maxReplicaCount'])}

    def records(self, topic):
        out = self.kafka('consume', '--topic', topic, '--from-beginning', '--timeout-ms', '15000',
                         '--formatter-property', 'print.timestamp=true')
        return parse_records(out, topic)


def parse_lag(text, topic, partitions):
    """Sum LAG over every partition of topic; a partition with no committed offset counts its
    whole log (offsetResetPolicy earliest, as the ScaledObject). Fails closed on missing rows."""
    header, rows = None, {}
    for line in text.splitlines():
        cells = line.split()
        if cells[:2] == ['GROUP', 'TOPIC']:
            header = cells
            continue
        if header and len(cells) >= 6 and cells[1] == topic:
            row = dict(zip(header, cells))
            try:
                part = int(row['PARTITION'])
                end = int(row['LOG-END-OFFSET'])
                lag = end if row['LAG'] == '-' else int(row['LAG'])
            except (KeyError, ValueError):
                raise ClusterError(f'unreadable consumer-group row: {line.strip()}') from None
            rows[part] = lag
    if header is None:
        raise ClusterError(f'kafka-consumer-groups printed no table for {topic}')
    missing = sorted(set(range(partitions)) - set(rows))
    if missing:
        raise ClusterError(f'group {GROUP} has no row for {topic} partition(s) {missing}')
    return sum(rows.values())


def parse_records(text, topic):
    """[(CreateTime ms, event)] from kafka-console-consumer with print.timestamp=true."""
    records = []
    for line in text.splitlines():
        if not line.strip():
            continue
        stamp, sep, body = line.partition('\t')
        if not sep or not stamp.startswith('CreateTime:'):
            raise ClusterError(f'{topic}: expected "CreateTime:<ms><TAB><json>", got {line[:80]!r}')
        try:
            records.append((int(stamp.removeprefix('CreateTime:')), json.loads(body)))
        except (ValueError, json.JSONDecodeError):
            raise ClusterError(f'{topic}: unreadable record {line[:80]!r}') from None
    return records


def upload_completion(path):
    """completed_at of a finished uploader run, or None while it runs, failed or the file is
    missing. The uploader replaces the file atomically, so a half-written file is not expected;
    anything unreadable simply counts as not finished yet."""
    try:
        body = json.loads(Path(path).read_text(encoding='utf-8'))
        if isinstance(body, dict) and body.get('complete') is True:
            return burst_evidence.moment(body.get('completed_at'), 'uploads.completed_at')
    except (OSError, ValueError):
        pass
    return None


def read_uploads(path, sessions):
    """The acknowledged uploads from the uploader's --uploads file, independent of Kafka.
    Raises ValueError (exit 2) on a bad shape, a row outside the burst sessions, or a file the
    uploader did not mark complete (it stopped early or is still sending)."""
    rows = burst_evidence.need(json.loads(Path(path).read_text(encoding='utf-8')), dict, 'uploads file')
    if rows.get('complete') is not True:
        raise ValueError('the uploads file is not marked complete: the uploader stopped early or '
                         'is still sending, so this burst cannot be checked')
    completed_at = burst_evidence.moment(rows.get('completed_at'), 'uploads.completed_at')
    uploads = []
    for i, row in enumerate(burst_evidence.need(rows.get('uploads'), list, 'uploads')):
        burst_evidence.fields(row, f'uploads[{i}]', 'photo_id session_id at')
        session = burst_evidence.ident(row['session_id'], f'uploads[{i}].session_id')
        if session not in sessions:
            raise ValueError(f'uploads[{i}] names session {session}, which is not a burst session')
        photo = burst_evidence.ident(row['photo_id'], f'uploads[{i}].photo_id')
        at = burst_evidence.moment(row['at'], f'uploads[{i}].at')
        if at > completed_at:
            raise ValueError(f'uploads[{i}] was acknowledged after the run was marked complete')
        uploads.append({'photo_id': photo, 'at': utc(at)})
    return uploads


def reconcile(sessions, stored, results, dlq, generated, started_at, ended_at):
    """Turn topic records into the capture's published, outcomes and finalized_sessions.
    [started_at, ended_at] is the capture window, from the upload start to the last sample."""
    published, by_event, by_job, repeats = {}, {}, {}, 0
    for ms, event in stored:
        payload = event.get('payload', {})
        photo = payload.get('photo_id')
        by_event[event.get('event_id')] = (payload.get('session_id'), photo)
        if payload.get('session_id') not in sessions:
            continue
        if photo in published:
            repeats += 1      # the Attendance outbox may publish the same photo again
            continue
        published[photo] = {'photo_id': photo, 'at': utc(from_ms(ms))}
        by_job[stable_id('job', photo)] = photo
    outcomes = []
    for ms, event in results:
        payload = event.get('payload', {})
        if payload.get('session_id') not in sessions:
            continue
        job = str(payload.get('job_id'))
        photo = by_job.get(job, f'unknown-job-{job[:16]}')
        # Kept as published: the checker compares it with the plan's expected outcome.
        outcome = payload.get('outcome')
        outcomes.append({'photo_id': photo, 'outcome': outcome, 'at': utc(from_ms(ms))})
    for ms, event in dlq:
        source = event.get('payload', {}).get('source_event_id')
        session, photo = by_event.get(source, (None, None))
        if session in sessions:
            # Kept whatever its time, so a late DLQ of a burst photo still fails the timeout check.
            outcomes.append({'photo_id': photo, 'outcome': 'dlq', 'at': utc(from_ms(ms))})
        elif source not in by_event and started_at <= from_ms(ms).replace(microsecond=0) <= ended_at:
            # A DLQ record of the capture window that names no known photo.stored event. One from
            # before the burst or after the last sample (the topics are read afterwards) is unrelated.
            outcomes.append({'photo_id': f'unknown-dlq-{ms}', 'outcome': 'dlq', 'at': utc(from_ms(ms))})
    finalized = sorted({e.get('payload', {}).get('session_id') for _, e in generated
                        if e.get('payload', {}).get('session_id') in sessions})
    return list(published.values()), outcomes, finalized, repeats


def sample_burst(cluster, partitions, interval, baseline, settle, deadline_seconds, threshold,
                 clock=time.time, sleep=time.sleep, say=print, *, completed, timeout=None):
    """Sample until the uploader has marked its run complete and, after that, lag has risen and
    stayed at zero for `settle` samples; or past the deadline. completed() is read before each
    sample, so every quiet sample that ends the run was taken after the completion signal:
    a lag that briefly reaches zero while the uploader is still sending never ends it.
    Returns (samples, started_at)."""
    samples, started_at, rose, quiet, done = [], None, False, 0, False
    begin = clock()
    while True:
        if started_at is not None and not done and completed():
            done = True
            say('uploader marked its run complete; waiting for the final drain')
        now = datetime.fromtimestamp(clock(), timezone.utc)
        lag, ready = cluster.lag(partitions), cluster.ready()
        samples.append({'at': utc(now), 'lag': lag, 'ready_replicas': ready})
        say(f'{utc(now)} lag={lag} ready={ready}')
        if started_at is None and len(samples) >= baseline:
            started_at = datetime.fromtimestamp(clock(), timezone.utc).replace(microsecond=0)
            end = (f'; latest uploader --deadline {utc(started_at + timedelta(seconds=timeout))}'
                   if timeout else '')
            say(f'START UPLOADS now: started_at={utc(started_at)} (lag threshold {threshold}){end}')
        elif started_at is not None:
            rose = rose or lag > 0
            quiet = quiet + 1 if done and rose and lag == 0 else 0
            if quiet >= settle:
                return samples, started_at
        if clock() - begin > deadline_seconds:
            say('deadline reached before the queue settled')
            return samples, started_at
        sleep(interval)


def collect(args, cluster, clock=time.time, sleep=time.sleep, say=print):
    topics = json.loads(TOPICS.read_text(encoding='utf-8'))
    photo = next(t for t in topics['topics'] if t['name'] == PHOTO_TOPIC)
    scaler = cluster.scaler()
    sessions = set(args.sessions)
    samples, started_at = sample_burst(
        cluster, photo['partitions'], args.interval, args.baseline, args.settle,
        args.baseline * args.interval + args.timeout + args.interval * (args.settle + 1),
        scaler['lag_threshold'], clock, sleep, say,
        completed=lambda: upload_completion(args.uploads) is not None, timeout=args.timeout)
    published, outcomes, finalized, repeats = reconcile(
        sessions, cluster.records(PHOTO_TOPIC), cluster.records(RESULT_TOPIC),
        cluster.records(photo['dlq']), cluster.records(FINALIZED_TOPIC), started_at,
        burst_evidence.moment(samples[-1]['at'], 'last sample'))
    if repeats:
        say(f'{repeats} repeated photo.stored record(s) for already published photos (outbox redelivery)')
    accepted = read_uploads(args.uploads, sessions)
    return {
        '$comment': 'S03-24 burst capture written by scripts/kubernetes/burst_collect.py.',
        'schema_version': burst_evidence.SCHEMA_VERSION, 'kind': burst_evidence.KIND, 'origin': args.origin,
        'commit': args.commit, 'host_id': args.host_id,
        'plan': {'photos': args.photos, 'rate_per_minute': args.rate, 'started_at': utc(started_at),
                 'timeout_seconds': args.timeout, 'expected_outcome': args.expected_outcome},
        'scaler': scaler, 'samples': samples, 'accepted': accepted, 'published': published,
        'outcomes': outcomes,
        'finalized_sessions': finalized, 'export_sha256': sha256(args.export.read_bytes()).hexdigest(),
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--sessions', required=True, type=lambda v: [s for s in v.split(',') if s],
                        help='comma-separated burst session IDs (fresh sessions used only for the burst)')
    parser.add_argument('--photos', required=True, type=int, help='authorized photo count')
    parser.add_argument('--rate', required=True, type=int, help='authorized uploads per minute')
    parser.add_argument('--timeout', required=True, type=int, help='seconds from start to drain')
    parser.add_argument('--expected-outcome', choices=burst_evidence.EXPECTED_OUTCOMES, default='completed',
                        help='terminal outcome every photo must reach: "incomplete" for the faceless photos '
                             'of burst_upload.py synthesize (the worker finds no face in them)')
    parser.add_argument('--commit', required=True, help='full candidate commit')
    parser.add_argument('--host-id', required=True, help='sanitized designated host ID')
    parser.add_argument('--origin', choices=burst_evidence.ORIGINS, default='designated-host',
                        help='"fixture" for a rehearsal anywhere but the designated host')
    parser.add_argument('--export', required=True, type=Path, help='reviewed P/A export CSV')
    parser.add_argument('--uploads', required=True, type=Path,
                        help="the uploader's record of every 201 response (see the module docstring)")
    parser.add_argument('--out', required=True, type=Path, help='capture file to write')
    parser.add_argument('--record', type=Path, help='also write the release burst record on PASS')
    parser.add_argument('--namespace', default='cirrus')
    parser.add_argument('--kafka-pod', default=KAFKA_POD)
    parser.add_argument('--bootstrap', default=BOOTSTRAP)
    parser.add_argument('--tls-ca', default='', help='CA path inside the broker pod, e.g. /etc/kafka/ca/ca.pem')
    parser.add_argument('--interval', type=int, default=15)
    parser.add_argument('--baseline', type=int, default=2)
    parser.add_argument('--settle', type=int, default=4)
    args = parser.parse_args(argv)
    if not args.sessions:
        parser.error('--sessions needs at least one session ID')
    if min(args.interval, args.baseline, args.settle, args.photos, args.rate, args.timeout) < 1:
        parser.error('counts, rate, timeout and intervals must be at least 1')
    return args


def main(argv=None, cluster=None, clock=time.time, sleep=time.sleep):
    args = parse_args(argv)
    cluster = cluster or Cluster(args.namespace, args.kafka_pod, args.bootstrap, args.tls_ca)
    try:
        capture = collect(args, cluster, clock, sleep)
    except (ClusterError, KeyError, ValueError, OSError) as error:
        print(f'FAIL could not collect the burst: {error}')   # Unreadable is a ValueError
        return 2
    args.out.write_text(json.dumps(capture, indent=2) + '\n', encoding='utf-8')
    print(f'capture written to {args.out}')
    check = ['--capture', str(args.out)] + (['--record', str(args.record)] if args.record else [])
    return burst_evidence.main(check)


if __name__ == '__main__':
    sys.exit(main())
