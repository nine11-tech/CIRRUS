"""Pure reconciliation rules. No thresholds, default absences or inference data storage."""
from collections import Counter
from hashlib import sha256
import json

from scripts.checks import contracts


class ServiceError(Exception):
    def __init__(self, status):
        self.status = status


def digest(value):
    # Deterministic local JSON digest, not RFC 8785 JCS.
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False).encode('utf-8')).hexdigest()


def response_schema(service, path):
    return contracts.http_spec(service)['paths'][path]['get']['responses']['200']['content']['application/json']['schema']


def validate(schema, value, status=503):
    if not contracts.validator(schema).is_valid(value):
        raise ServiceError(status)
    # Reject text PostgreSQL cannot store, including invalid Unicode.
    try:
        json.dumps(value, ensure_ascii=False).encode('utf-8')
        if any('\x00' in text for text in text_values(value)):
            raise ValueError('NUL')
    except (ValueError, UnicodeError):
        raise ServiceError(status) from None


def text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from text_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from text_values(item)


def verify_roster(value, requested):
    validate(response_schema('students', '/modules/{module_id}/rosters/current'), value)
    if any(value[k] != requested[k] for k in ('module_id', 'snapshot_id', 'roster_version')):
        raise ServiceError(409)
    ids = [row['student_id'] for row in value['students']]
    if len(ids) != len(set(ids)):
        raise ServiceError(503)
    return value


def reconcile(result, session, roster):
    validate(response_schema('recognition', '/results/{result_id}'), result)
    if any(result[k] != session[k] for k in ('session_id', 'snapshot_id', 'roster_version')):
        raise ServiceError(409)
    if result['outcome'] != 'completed':
        raise ServiceError(409)
    detections = result['detections']
    ids = [d['detection_id'] for d in detections]
    if len(ids) != len(set(ids)):
        raise ServiceError(422)
    official = {r['student_id'] for r in roster}
    counts = Counter(d['candidates'][0] for d in detections if len(d['candidates']) == 1)
    proposed, flags = set(), []
    for detection in detections:
        candidates = detection['candidates']
        reliable = detection['assessment'] == 'reliable'
        if (not reliable or any(c not in official for c in candidates)
                or (len(candidates) == 1 and counts[candidates[0]] > 1)):
            flags.append(detection['detection_id'])
        if reliable and candidates[0] in official:
            proposed.add(candidates[0])
    return ([{'student_id': r['student_id'], 'proposed_status': 'P' if r['student_id'] in proposed else None}
             for r in roster], flags)


def check_review(body, session, roster, flags, count, *, complete):
    if (body['snapshot_id'] != session['snapshot_id'] or body['roster_version'] != session['roster_version']
            or body['recognition_result_id'] != session['current_result_id']):
        raise ServiceError(409)
    official = {r['student_id'] for r in roster}
    decisions = [r['student_id'] for r in body['decisions']]
    resolutions = [r['detection_id'] for r in body['resolutions']]
    if (len(set(decisions)) != len(decisions) or not set(decisions) <= official
            or len(set(resolutions)) != len(resolutions) or not set(resolutions) <= set(flags)
            or any(r['student_id'] is not None and r['student_id'] not in official for r in body['resolutions'])):
        raise ServiceError(422)
    if complete and (set(decisions) != official or set(resolutions) != set(flags)
                     or (count == 0 and not body.get('no_faces_reason', '').strip())):
        raise ServiceError(409)
