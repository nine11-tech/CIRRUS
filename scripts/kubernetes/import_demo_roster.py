"""Prepare or verify the frozen synthetic S03-24 roster through the Students API."""
import argparse
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit

from services.auth.keystone import private_bytes

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'tests/fixtures/attendance/official-roster.json'
SOURCE = 'synthetic-administration'
TRACE = 's03-24-frozen-roster'
LIMIT = 2 * 1024 * 1024


class ImportRefused(Exception):
    """Fixed, safe diagnostic, never includes the HTTP response or credential."""


def fixture():
    raw = FIXTURE.read_bytes()
    if sha256(raw).hexdigest() != '8b20617ff7e4d58ccb31f291f468c02ae05ee1cf380df0bbdbd44c19e4a30ccb':
        raise ImportRefused('frozen roster fixture changed; coordinate a new freeze before importing')
    return json.loads(raw)


def token(path):
    value = private_bytes(path).decode('utf-8').strip()
    if not re.fullmatch(r'[A-Za-z0-9._~+/=\-]{1,8192}', value, flags=re.ASCII):
        raise ImportRefused('invalid protected token file')
    return value


class StudentsClient:
    def __init__(self, origin, cafile, bearer):
        self.url = urlsplit(origin)
        if (self.url.scheme != 'https' or not self.url.hostname or self.url.username is not None
                or self.url.password is not None or self.url.query or self.url.fragment
                or self.url.path.rstrip('/') != '/api/v1/students'):
            raise ImportRefused('expected the fixed HTTPS Students API base URL')
        self.context = ssl.create_default_context(cafile=cafile)
        self.bearer = bearer

    def request(self, method, path, body=None, key=None):
        headers = {'Authorization': 'Bearer ' + self.bearer, 'X-Correlation-ID': TRACE}
        if body is not None:
            headers['Content-Type'] = 'application/json'
            headers['Idempotency-Key'] = key
            body = json.dumps(body).encode('utf-8')
        conn = HTTPSConnection(self.url.hostname, self.url.port, timeout=10, context=self.context)
        try:
            conn.request(method, self.url.path.rstrip('/') + path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ImportRefused('Students response exceeds the bounded read limit')
            if response.status in (200, 201):
                if response.getheader('Content-Type', '').split(';')[0] != 'application/json':
                    raise ImportRefused('unexpected Students content type')
                return response.status, json.loads(raw)
            return response.status, None
        finally:
            conn.close()


def verify(value, frozen):
    if (not isinstance(value, dict) or value.get('module_id') != frozen['module_id']
            or type(value.get('roster_version')) is not int or value['roster_version'] != frozen['version']
            or value.get('official') is not True or value.get('current') is not True
            or value.get('students') != frozen['students']
            or not isinstance(value.get('snapshot_id'), str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', value['snapshot_id'])):
        raise ImportRefused('current roster differs from the frozen module, version, names or order')
    return value['snapshot_id']


def expect(client, method, path, body, key, expected):
    status, value = client.request(method, path, body, TRACE + '-' + key)
    if status != expected:
        raise ImportRefused(f'Students {method} returned HTTP {status}; stopped (no privilege bypass)')
    return value


def prepare(read, admin, frozen):
    module = frozen['module_id']
    prefix = '/modules/' + module
    status, value = read.request('GET', prefix + '/rosters/current')
    if status == 200:
        return verify(value, frozen)
    if status != 404 or admin is None:
        raise ImportRefused(f'current roster read returned HTTP {status}; no import performed')
    # Only a fresh module/import with stable keys. A pre-existing conflicting record stops;
    # do not overwrite records, publish a replacement version or modify the database directly.
    body = {'module_id': module, 'module_name': 'Synthetic Module'}
    if expect(admin, 'POST', '/modules', body, 'module', 201) != body:
        raise ImportRefused('unexpected module creation response')
    for student in frozen['students']:
        sid = student['student_id']
        if expect(admin, 'POST', '/students', student, 'student-' + sid, 201) != student:
            raise ImportRefused('unexpected student creation response')
        if expect(admin, 'PUT', prefix + '/enrollments/' + sid, {'state': 'enrolled'},
                  'enroll-' + sid, 200) != {'state': 'enrolled'}:
            raise ImportRefused('unexpected enrollment response')
    expect(admin, 'POST', prefix + '/rosters',
           {'source_id': SOURCE, 'expected_roster_version': 0, 'students': frozen['students']}, 'publish', 201)
    status, value = read.request('GET', prefix + '/rosters/current')
    if status != 200:
        raise ImportRefused(f'post-import roster read returned HTTP {status}')
    return verify(value, frozen)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--ca-file', required=True)
    parser.add_argument('--read-token-file', required=True)
    parser.add_argument('--apply', action='store_true', help='import into the authorized clean synthetic deployment')
    parser.add_argument('--admin-token-file')
    args = parser.parse_args()
    if os.environ.get('CIRRUS_DATA_MODE') != 'synthetic' or args.apply != bool(args.admin_token_file):
        parser.error('synthetic mode and an explicit --apply with admin-token-file are required for mutation')
    try:
        read = StudentsClient(args.base_url, args.ca_file, token(args.read_token_file))
        admin = StudentsClient(args.base_url, args.ca_file, token(args.admin_token_file)) if args.apply else None
        snapshot = prepare(read, admin, fixture())
    except ImportRefused as error:
        parser.exit(1, f'Roster check refused: {error}\n')
    except Exception:
        parser.exit(1, 'Roster check failed; inspect protected service health and credentials.\n')
    print(f'roster verified: module=synthetic-module version=1 students=6 snapshot_id={snapshot}')


if __name__ == '__main__':
    main()
