"""Synthetic descriptors and an HTTP fake; never stores object bodies."""
from email.utils import formatdate

from services.auth.policy import Identity


class Clock:
    def __init__(self, value=1_800_000_000):
        self.value = value

    def __call__(self):
        return self.value


class SwiftHTTPFake:
    def __init__(self, clock, etag='a' * 32):
        self.clock, self.etag = clock, etag
        self.delete_at = None
        self.absent = False
        self.serve_expired = False
        self.failure = None
        self.calls = []
        self.skew = 0

    def request(self, method, container, object_id, headers):
        self.calls.append((method, container, object_id, headers.copy()))
        if self.failure:
            if isinstance(self.failure, Exception):
                raise self.failure
            return self.failure, {}
        now = int(self.clock() + self.skew)
        if self.absent or (self.delete_at is not None and now >= self.delete_at and not self.serve_expired):
            return 404, {}
        if method == 'POST':
            if 'X-Delete-At' in headers:
                self.delete_at = int(headers['X-Delete-At'])
            else:
                self.delete_at = now + int(headers['X-Delete-After'])
            return 202, {}
        received = {'ETag': self.etag, 'Date': formatdate(now, usegmt=True)}
        if self.delete_at is not None:
            received['X-Delete-At'] = str(self.delete_at)
        return 200, received


class Validator:
    def __init__(self, owner='students'):
        permission = 'students.manage' if owner == 'students' else 'attendance.upload'
        self.identity = Identity('synthetic-retention-worker', 'synthetic-project', frozenset({'worker'}),
                                 False, project_permissions=frozenset({permission}))

    def validate(self, credential):
        return self.identity if credential == 'synthetic-credential' else None
