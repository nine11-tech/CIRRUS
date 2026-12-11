"""S02-11 broker check: valid and invalid example events through a real Kafka broker.

    python3 scripts/kafka/broker_check.py --start-broker
    python3 scripts/kafka/broker_check.py --bootstrap localhost:9092 --write-synthetic-records

1. Creates the catalogue topics (infrastructure/kafka/topics.json) that are missing and
   checks the partition count and config of the ones that exist.
2. Produces every case below with the producer settings the services will use.
3. Reads each record back from the broker and runs the consumer-side check on it.
4. Sends each rejection's delivery.failed event to the topic's DLQ and reads it back.

Prints one stable line per case and exits 1 on any difference. --start-broker runs a
throwaway single-node broker from the pinned image and removes it afterwards; with
--bootstrap the synthetic records stay in that broker's topics, hence the extra flag.
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import tomllib
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402

FIXTURES = events.ROOT / 'tests/fixtures/contracts/kafka'
TIMEOUT = 60
# librdkafka logs every refused connection while the broker starts; keep errors.
QUIET = {'log_level': 3}


def fixture(path):
    return (FIXTURES / path).read_bytes()


def cases():
    """(case id, topic, key, value bytes, expected) with expected 'accepted' or a failure code."""
    out = []
    for entry in events.catalogue()['topics']:
        topic, field = entry['name'], entry['key']
        valid = json.loads(fixture(f'valid/{topic}.json'))
        key, value = events.encode(topic, valid)  # The producer path: strict schema, contract key.
        if key != valid['payload'][field].encode():
            raise SystemExit(f'FAIL: {topic} producer key is not payload.{field}')
        out.append((f'{topic}/valid', topic, key, value, 'accepted'))
        for name, code in (('missing-correlation', 'schema_invalid'),
                           ('unsupported-version', 'unsupported_version')):
            out.append((f'{topic}/{name}', topic, key, fixture(f'invalid/{topic}.{name}.json'), code))
        out.append((f'{topic}/wrong-key', topic, b'synthetic-other', value, 'schema_invalid'))
    compatible = json.loads(fixture('consumer/compatible.json'))[0]
    event = compatible['event']
    out.append(('photo.stored/compatible-1.1.0', compatible['topic'], event['payload']['photo_id'].encode(),
                events.compact(event), 'accepted'))
    out.append(('photo.stored/malformed', 'photo.stored', b'synthetic-photo',
                fixture('invalid/malformed.json.txt'), 'malformed'))
    out.append(('photo.stored/duplicate-json-key', 'photo.stored', b'synthetic-photo',
                b'{"event_id":"a","event_id":"b"}', 'malformed'))
    stray = json.loads(fixture('valid/photo.stored.json'))
    out.append(('attendance.generated/photo-event-on-wrong-topic', 'attendance.generated',
                b'synthetic-session', events.compact(stray), 'schema_invalid'))
    return out


def kafka_image():
    manifest = tomllib.loads((events.ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return manifest['images']['kafka']['target']


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def broker_name():
    return f'cirrus-kafka-check-{uuid.uuid4().hex[:12]}'


def start_broker(name=None):
    """Start the throwaway broker. A caller that passes `name` can register its removal before
    the container exists."""
    name = name or broker_name()
    port = free_port()
    settings = {
        'KAFKA_NODE_ID': '1',
        'KAFKA_PROCESS_ROLES': 'broker,controller',
        'KAFKA_LISTENERS': 'PLAINTEXT://:9092,CONTROLLER://:9093',
        'KAFKA_ADVERTISED_LISTENERS': f'PLAINTEXT://127.0.0.1:{port}',
        'KAFKA_CONTROLLER_LISTENER_NAMES': 'CONTROLLER',
        'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP': 'CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT',
        'KAFKA_CONTROLLER_QUORUM_VOTERS': '1@localhost:9093',
        'KAFKA_AUTO_CREATE_TOPICS_ENABLE': 'false',
        'KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR': '1',
        'KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR': '1',
        'KAFKA_TRANSACTION_STATE_LOG_MIN_ISR': '1',
        'KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS': '0',
        'KAFKA_HEAP_OPTS': '-Xms256m -Xmx512m',
        'TZ': 'UTC',
    }
    command = ['docker', 'run', '-d', '--rm', '--name', name, '--memory', '1g', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges:true', '-p', f'127.0.0.1:{port}:9092']
    for key, value in settings.items():
        command += ['-e', f'{key}={value}']
    subprocess.run(command + [kafka_image()], check=True, stdout=subprocess.DEVNULL)
    return name, f'127.0.0.1:{port}'


def stop_broker(name):
    subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for_broker(kafka, bootstrap):
    admin = kafka.admin.AdminClient({'bootstrap.servers': bootstrap, 'log_level': 0})
    deadline = time.monotonic() + 120
    while True:
        try:
            admin.list_topics(timeout=5)
            return admin
        except kafka.KafkaException:
            if time.monotonic() > deadline:
                raise SystemExit(f'FAIL: no Kafka broker answered at {bootstrap} within 120 s')
            time.sleep(1)


def wait_for_topics(admin, names, timeout=TIMEOUT, sleep=time.sleep):
    """Topic metadata once every name is listed and every partition has a leader.

    create_topics returns when the controller has accepted the topics; the broker's
    metadata can list them a moment later, so reading it straight away races.
    """
    deadline = time.monotonic() + timeout
    while True:
        topics = admin.list_topics(timeout=10).topics
        pending = [name for name in names
                   if name not in topics or topics[name].error is not None
                   or not topics[name].partitions
                   or any(p.leader < 0 for p in topics[name].partitions.values())]
        if not pending:
            return topics
        if time.monotonic() > deadline:
            raise SystemExit(f'FAIL: topics not ready within {timeout} s: {", ".join(pending)}')
        sleep(0.5)


def apply_topics(kafka, admin):
    """Create missing catalogue topics; fail on existing ones that differ. Never alters or deletes."""
    data = events.catalogue()
    problems = events.catalogue_problems(data)
    if problems:
        raise SystemExit('FAIL: catalogue differs from the contracts:\n  ' + '\n  '.join(problems))
    existing = admin.list_topics(timeout=10).topics
    new = [kafka.admin.NewTopic(name, num_partitions=partitions, replication_factor=data['replication_factor'],
                                config=data['config'])
           for name, partitions in events.topic_specs(data) if name not in existing]
    for name, future in (admin.create_topics(new) if new else {}).items():
        future.result()
    errors = []
    metadata = wait_for_topics(admin, [name for name, _ in events.topic_specs(data)])
    resources = [kafka.admin.ConfigResource('topic', name) for name, _ in events.topic_specs(data)]
    configs = {r.name: f.result() for r, f in admin.describe_configs(resources).items()}
    for name, partitions in events.topic_specs(data):
        found = len(metadata[name].partitions)
        if found != partitions:
            errors.append(f'{name}: {found} partitions on the broker, the catalogue says {partitions}')
        replicas = {len(p.replicas) for p in metadata[name].partitions.values()}
        if replicas != {data['replication_factor']}:
            errors.append(f'{name}: replication factor {sorted(replicas)}, the catalogue says {data["replication_factor"]}')
        for key, value in data['config'].items():
            if configs[name][key].value != value:
                errors.append(f'{name}: {key}={configs[name][key].value}, the catalogue says {value}')
    if errors:
        raise SystemExit('FAIL: existing topics differ from the catalogue (fix them by hand):\n  ' + '\n  '.join(errors))
    print(f'topics={len(events.topic_specs(data))} created={len(new)}')


def producer(kafka, bootstrap):
    # The settings services will use: every in-sync replica acknowledges, no duplicates on retry.
    return kafka.Producer({'bootstrap.servers': bootstrap, 'acks': 'all', 'enable.idempotence': True,
                           'compression.type': 'none', **QUIET})


def produce_all(kafka, bootstrap, records):
    """Produce (topic, key, value) records; return their (partition, offset) in the same order."""
    placed = [None] * len(records)
    failures = []

    def report(index):
        def done(error, message):
            if error is not None:
                failures.append(f'{records[index][0]}: {error.str()}')
            else:
                placed[index] = (message.partition(), message.offset())
        return done

    p = producer(kafka, bootstrap)
    for index, (topic, key, value) in enumerate(records):
        p.produce(topic, key=key, value=value, on_delivery=report(index))
        p.poll(0)
    if p.flush(TIMEOUT):
        failures.append('producer flush timed out')
    if failures:
        raise SystemExit('FAIL: produce failed:\n  ' + '\n  '.join(failures))
    return placed


def read_back(kafka, bootstrap, wanted):
    """Read the records at the given (topic, partition, offset) positions, straight from the broker."""
    consumer = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': f'cirrus-check-{uuid.uuid4().hex}',
                               'enable.auto.commit': False, 'auto.offset.reset': 'error', **QUIET})
    starts = {}
    for topic, partition, offset in wanted:
        starts[(topic, partition)] = min(offset, starts.get((topic, partition), offset))
    consumer.assign([kafka.TopicPartition(t, p, o) for (t, p), o in starts.items()])
    found = {}
    deadline = time.monotonic() + TIMEOUT
    try:
        while set(wanted) - set(found) and time.monotonic() < deadline:
            message = consumer.poll(1.0)
            if message is None:
                continue
            if message.error():
                raise SystemExit(f'FAIL: consume error: {message.error().str()}')
            position = (message.topic(), message.partition(), message.offset())
            if position in wanted:
                found[position] = message
    finally:
        consumer.close()
    missing = set(wanted) - set(found)
    if missing:
        raise SystemExit(f'FAIL: {len(missing)} records were not read back within {TIMEOUT} s')
    return found


def check_dlq_records(rejections, published, positions, read, failures):
    """Each DLQ record read back must be the exact record published for its rejection: same key
    and bytes, a valid delivery.failed event, pointing at the rejected record. Appends to
    `failures`; returns how many records each DLQ topic holds."""
    per_dlq = {}
    for (case_id, (topic, partition, offset), _), (_, key, value), position in zip(rejections, published, positions):
        message = read[position]
        if message.key() != key or message.value() != value:
            failures.append(f'{case_id}: the DLQ record read back differs from the one published')
            continue
        failed = json.loads(message.value())
        try:
            events.contracts.validate_producer_event('delivery.failed', failed)
        except Exception:
            failures.append(f'{case_id}: DLQ record is not a valid delivery.failed event')
            continue
        payload = failed['payload']
        if (payload['source_topic'], payload['source_partition'], payload['source_offset']) != (topic, partition, offset):
            failures.append(f'{case_id}: DLQ record points at the wrong source record')
        per_dlq[position[0]] = per_dlq.get(position[0], 0) + 1
    return per_dlq


def run(kafka, bootstrap):
    wait_for_broker(kafka, bootstrap)
    apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap, **QUIET}))
    all_cases = cases()
    placed = produce_all(kafka, bootstrap, [(topic, key, value) for _, topic, key, value, _ in all_cases])
    positions = [(case[1], partition, offset) for case, (partition, offset) in zip(all_cases, placed)]
    records = read_back(kafka, bootstrap, positions)
    failures, rejections = [], []
    for case, position in zip(all_cases, positions):
        case_id, topic, key, value, expected = case
        message = records[position]
        if message.key() != key or message.value() != value:
            failures.append(f'{case_id}: the broker returned different bytes')
            continue
        result = events.check_record(topic, message.key(), message.value(),
                                     partition=message.partition(), offset=message.offset())
        got = 'accepted' if isinstance(result, events.Accepted) else result.failure_code
        print(f'case={case_id} expected={expected} got={got}')
        if got != expected:
            failures.append(f'{case_id}: expected {expected}, got {got}')
        if isinstance(result, events.Rejected):
            rejections.append((case_id, position, result))
    dlq_records = [(r.dlq_topic, None, events.compact(r.dlq_event)) for _, _, r in rejections]
    dlq_placed = produce_all(kafka, bootstrap, dlq_records)
    dlq_positions = [(topic, p, o) for (topic, _, _), (p, o) in zip(dlq_records, dlq_placed)]
    dlq_read = read_back(kafka, bootstrap, dlq_positions)
    per_dlq = check_dlq_records(rejections, dlq_records, dlq_positions, dlq_read, failures)
    for name in sorted(per_dlq):
        print(f'dlq={name} records={per_dlq[name]}')
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    print(f'status=ok cases={len(all_cases)} accepted={len(all_cases) - len(rejections)} rejected={len(rejections)}')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument('--start-broker', action='store_true', help='run a throwaway broker from the pinned image')
    where.add_argument('--bootstrap', help='an existing broker, for example localhost:9092')
    parser.add_argument('--write-synthetic-records', action='store_true',
                        help='required with --bootstrap: the check leaves synthetic records in its topics')
    args = parser.parse_args(argv)
    if args.bootstrap and not args.write_synthetic_records:
        parser.error('--bootstrap writes synthetic records into the catalogue topics; '
                     'add --write-synthetic-records if that broker is disposable')
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError:
        raise SystemExit('FAIL: confluent-kafka is not installed; run: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    if args.bootstrap:
        return run(kafka, args.bootstrap)
    name, bootstrap = start_broker()
    try:
        return run(kafka, bootstrap)
    finally:
        stop_broker(name)


if __name__ == '__main__':
    sys.exit(main())
