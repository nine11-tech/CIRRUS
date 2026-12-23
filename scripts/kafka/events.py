"""S02-11 Kafka topic catalogue and the consumer-side record check.

`check_record` is what a consumer runs on every record it reads, before any effect:
it decodes the bytes, checks the schema version, validates the event against the
SUBSCRIBED topic's consumer schema (S01-08) and checks that the record key is the
payload field the contract names. An accepted record carries the parsed event. A
rejected one carries a minimized `delivery.failed` event for the consumer's DLQ:
coordinates and a failure code only, never the rejected body.

This module sends nothing. Retry with backoff is in retry.py (S03-05); idempotency
receipts belong to each consumer.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
import importlib.util
import json
from pathlib import Path
import re
import uuid

from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE = ROOT / 'infrastructure/kafka/topics.json'
MAX_EVENT_BYTES = 64 * 1024  # Events hold references only; anything this large is not one.
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
SUPPORTED_MAJOR = 1
# Contract events nest a few levels deep. A fixed limit makes a deeper value malformed on every
# Python version, instead of depending on how deep each version's parser can recurse.
MAX_NESTING = 32
# Topic settings the catalogue must give, each with its check. The broker check compares every
# one with the broker, so a setting left out could drift unnoticed.
WHOLE = re.compile(r'[1-9][0-9]*')
MINUTE_MS, YEAR_MS = 60_000, 365 * 24 * 3600 * 1000


def _load_contracts():
    spec = importlib.util.spec_from_file_location('cirrus_contracts', ROOT / 'scripts/checks/contracts.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contracts = _load_contracts()


@cache
def catalogue():
    return json.loads(CATALOGUE.read_text(encoding='utf-8'))


def topic_entry(topic, data=None):
    for entry in (data or catalogue())['topics']:
        if entry['name'] == topic:
            return entry
    raise ValueError(f'{topic!r} is not a business topic in {CATALOGUE.name}')


def topic_specs(data=None):
    """Every topic to create: (name, partitions). Business topics first, then their DLQs."""
    data = data or catalogue()
    specs = [(t['name'], t['partitions']) for t in data['topics']]
    return specs + [(t['dlq'], data['dlq_partitions']) for t in data['topics']]


def dlq_consumers():
    """source_topic -> consumer, read from the delivery.failed schema's if/then rules."""
    rules = contracts.producer_schema('delivery.failed')['properties']['payload']['allOf']
    return {r['if']['properties']['source_topic']['const']: r['then']['properties']['consumer']['const']
            for r in rules}


def catalogue_problems(data=None):
    """Differences between the catalogue and the S01-08 contracts. Empty when they agree."""
    data = data or catalogue()
    problems = []
    business = contracts.EVENT_TOPICS - {'delivery.failed'}
    names = [t.get('name') for t in data.get('topics', [])]
    if sorted(names) != sorted(business):
        problems.append(f'business topics are {sorted(names)}, the contracts define {sorted(business)}')
    consumers = dlq_consumers()
    for entry in data.get('topics', []):
        name = entry.get('name')
        if name not in business:
            continue
        expected_key = contracts.producer_schema(name).get('x-kafka-key')
        if entry.get('key') != expected_key:
            problems.append(f'{name}: key is {entry.get("key")!r}, the schema says {expected_key!r}')
        if entry.get('consumer_group') != consumers.get(name):
            problems.append(f'{name}: consumer group is {entry.get("consumer_group")!r}, '
                            f'delivery.failed says {consumers.get(name)!r}')
        expected_dlq = f'{name}.{consumers.get(name)}.dlq'
        if entry.get('dlq') != expected_dlq:
            problems.append(f'{name}: DLQ is {entry.get("dlq")!r}, expected {expected_dlq!r}')
        if not _positive_int(entry.get('partitions')):
            problems.append(f'{name}: partitions must be a positive integer')
    if not _positive_int(data.get('dlq_partitions')):
        problems.append('dlq_partitions must be a positive integer')
    if not _positive_int(data.get('replication_factor')):
        problems.append('replication_factor must be a positive integer')
    if problems:
        return problems
    config = data.get('config')
    if not isinstance(config, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                               for k, v in config.items()):
        return ['config must map setting names to string values, as Kafka expects']
    required = {'cleanup.policy', 'retention.ms', 'min.insync.replicas'}
    if set(config) != required:
        return [f'config must set exactly {sorted(required)}, found {sorted(config)}']
    if config['cleanup.policy'] != 'delete':
        # The keys are not unique per event, so compaction would drop events.
        problems.append('cleanup.policy must be "delete"')
    retention = config['retention.ms']
    if not _whole_at_most(retention, YEAR_MS) or int(retention) < MINUTE_MS:
        problems.append(f'retention.ms must be whole milliseconds from {MINUTE_MS} (one minute) '
                        f'to {YEAR_MS} (365 days), without leading zeros')
    min_isr = config['min.insync.replicas']
    if not _whole_at_most(min_isr, data['replication_factor']):
        # With acks=all, a minimum above the replica count makes every write fail.
        problems.append('min.insync.replicas must be a whole number from 1 to replication_factor')
    return problems


def _whole_at_most(text, limit):
    """Whole number without leading zeros, at most limit. Length is checked first:
    int() refuses more than 4,300 digits, and no longer text can be in range anyway."""
    return (WHOLE.fullmatch(text) is not None and len(text) <= len(str(limit))
            and int(text) <= limit)


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class Accepted:
    topic: str
    key: str
    event: dict


@dataclass(frozen=True)
class Rejected:
    topic: str
    failure_code: str
    reason: str
    dlq_topic: str
    dlq_event: dict


class _Malformed(Exception):
    pass


def _no_duplicate_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _Malformed('duplicate JSON key')  # json.loads would silently keep the last one.
    return dict(pairs)


def _reject_constant(name):
    raise _Malformed(f'non-JSON number {name}')


def _parse(value):
    if not isinstance(value, (bytes, bytearray)):
        raise _Malformed('no record value')
    if len(value) > MAX_EVENT_BYTES:
        raise _Malformed('record value too large')
    try:
        text = bytes(value).decode('utf-8')
        event = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as error:
        raise _Malformed('not UTF-8 JSON') from error
    except RecursionError as error:
        # A small value can nest deeper than the parser's stack.
        raise _Malformed('JSON nested too deeply') from error
    if not isinstance(event, dict):
        raise _Malformed('not a JSON object')
    if _nesting(event) > MAX_NESTING:
        raise _Malformed('JSON nested too deeply')
    return event


def _nesting(value):
    """How deeply objects and arrays nest, counted without recursion."""
    deepest, stack = 0, [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            deepest = max(deepest, depth)
            if depth > MAX_NESTING:
                break
            stack.extend((child, depth + 1) for child in (item.values() if isinstance(item, dict) else item))
    return deepest


def _version_problem(event):
    """'unsupported_version' for a well-formed other major, else None (the schema handles the rest)."""
    version = event.get('schema_version')
    match = SEMVER.fullmatch(version) if isinstance(version, str) else None
    # Compared as text: SEMVER has no leading zeros, and int() refuses more than 4,300 digits.
    if match and match.group(1) != str(SUPPORTED_MAJOR):
        return 'unsupported_version'
    return None


def _valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def utc_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def new_id():
    return uuid.uuid4().hex


def dlq_event(topic, event, failure_code, *, partition, offset, attempt=1, now=utc_now, make_id=new_id):
    """The minimized delivery.failed event. Only IDs that are already valid are kept."""
    entry = topic_entry(topic)
    event = event if isinstance(event, dict) else {}
    correlation = event.get('correlation_id')
    source_id = event.get('event_id')
    failed = {
        'event_id': make_id(),
        'event_type': 'delivery.failed',
        'schema_version': '1.0.0',
        # S01-08: a malformed event without a valid correlation gets a new one.
        'correlation_id': correlation if _valid_id(correlation) else make_id(),
        'occurred_at': now(),
        'payload': {
            'source_topic': topic,
            'consumer': entry['consumer_group'],
            'source_event_id': source_id if _valid_id(source_id) else None,
            'source_partition': partition,
            'source_offset': offset,
            'attempt': attempt,
            'failure_code': failure_code,
        },
    }
    contracts.validate_producer_event('delivery.failed', failed)
    return failed


def check_record(topic, key, value, *, partition, offset, attempt=1, now=utc_now, make_id=new_id):
    """Accept or reject one record read from `topic`. The topic is the subscription, never the body."""
    entry = topic_entry(topic)

    def reject(code, reason, event=None):
        failed = dlq_event(topic, event, code, partition=partition, offset=offset, attempt=attempt,
                           now=now, make_id=make_id)
        return Rejected(topic, code, reason, entry['dlq'], failed)

    try:
        event = _parse(value)
    except _Malformed as error:
        return reject('malformed', str(error))
    if _version_problem(event):
        return reject('unsupported_version', 'schema_version major is not 1', event)
    try:
        contracts.validate_consumer_event(topic, event)
    except ValidationError:
        # The validator message can quote the body, so it is not passed on.
        return reject('schema_invalid', f'does not match the {topic} consumer schema', event)
    expected = event['payload'][entry['key']]
    try:
        record_key = key.decode('utf-8') if isinstance(key, (bytes, bytearray)) else None
    except UnicodeDecodeError:
        record_key = None
    if record_key != expected:
        return reject('schema_invalid', f'record key is not payload.{entry["key"]}', event)
    return Accepted(topic, record_key, event)


def encode(topic, event):
    """Producer side: strict schema check, then (key, value) bytes. Same output on every retry."""
    key = contracts.partition_key(topic, event)
    return key.encode('utf-8'), compact(event)


def compact(event):
    return json.dumps(event, separators=(',', ':'), ensure_ascii=True).encode('ascii')


if __name__ == '__main__':
    found = catalogue_problems()
    if found:
        raise SystemExit('FAIL: infrastructure/kafka/topics.json differs from the contracts:\n  ' + '\n  '.join(found))
    print('PASS: S02-11 Kafka topic catalogue matches the S01-08 contracts')
