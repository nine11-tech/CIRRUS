"""Fast expiry, private HTTP and authorization checks, synthetic descriptors only."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from email.utils import formatdate
from io import StringIO
import math
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import AbstractHTTPHandler

from infrastructure.swift.retention import (
    CLOCK_GUARD, HTTPSwiftTransport, MAX_EPOCH, NoRedirect, Policy, Ref, RetentionError, SwiftExpiry,
)
from services.students.retention import worker
from tests.retention_fixtures import Clock, SwiftHTTPFake, Validator


class ExpiryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.fake = SwiftHTTPFake(self.clock)
        self.swift = SwiftExpiry(self.fake, container='synthetic-private', clock=self.clock)
        self.ref = Ref('synthetic-private', 'synthetic-object', 'a' * 32)

    def schedule(self, mode='at', target=None):
        return self.swift.schedule(self.ref, target=target or int(self.clock()) + 60, mode=mode)

    def test_absolute_expiry(self):
        self.assertEqual(self.schedule(), int(self.clock()) + 60)
        self.assertEqual(self.fake.calls[1], ('POST', self.ref.container, self.ref.object_id,
                                             {'X-Delete-At': str(int(self.clock()) + 60)}))

    def test_relative_expiry(self):
        actual = self.schedule('after')
        self.assertEqual(actual, int(self.clock()) + 60 + CLOCK_GUARD)
        self.assertEqual(self.fake.calls[1][3], {'X-Delete-After': str(60 + CLOCK_GUARD)})

    def test_fractional_clock_cannot_round_deadline_down(self):
        self.clock.value += 0.9
        policy = Policy(60)
        target = policy.deadline(self.clock)
        self.assertGreaterEqual(target - self.clock(), 60)
        self.assertEqual(self.schedule(target=target), target)

    def test_relative_skew_never_expires_before_target(self):
        for skew in (-CLOCK_GUARD, CLOCK_GUARD):
            self.fake.delete_at = None
            self.fake.skew = skew
            target = int(self.clock()) + 60
            self.assertGreaterEqual(self.schedule('after', target), target)

    def test_policy_requires_explicit_synthetic_configuration(self):
        self.assertEqual(Policy.from_environment({'CIRRUS_DATA_MODE': 'synthetic',
                                                 'CIRRUS_SYNTHETIC_RETENTION_SECONDS': '17'}), Policy(17))
        for value in ('', '0', '-1', '+1', '1.5', 'NaN', ' 60', '2147483648', '9' * 40):
            with self.subTest(value=value), self.assertRaises(RetentionError):
                Policy.from_environment({'CIRRUS_DATA_MODE': 'synthetic',
                                         'CIRRUS_SYNTHETIC_RETENTION_SECONDS': value})
        for mode in ('real', 'production', None):
            with self.assertRaisesRegex(RetentionError, 'synthetic_only'):
                Policy.from_environment({'CIRRUS_DATA_MODE': mode})

    def test_invalid_policies(self):
        for value in (True, False, 0, -10, 1.2, None, '10', 2**40):
            with self.subTest(value=value), self.assertRaises(RetentionError):
                Policy(value)
        with self.assertRaises(RetentionError):
            Policy(60, 'unsupported')

    def test_bad_clock_and_overflow(self):
        for value in (True, -1, 0, math.nan, math.inf, MAX_EPOCH, MAX_EPOCH - 10, 10**400):
            with self.subTest(value=value), self.assertRaises(RetentionError):
                Policy(60).deadline(lambda: value)

    def test_bad_dates_no_post(self):
        for target in (0, -1, True, self.clock() - 1, self.clock(), self.clock() + 0.5, MAX_EPOCH + 1):
            with self.subTest(target=target), self.assertRaises(RetentionError):
                self.swift.schedule(self.ref, target=target, mode='at')
        self.assertEqual(self.fake.calls, [])

    def test_private_scope(self):
        foreign = Ref('synthetic-other', 'synthetic-object', 'a' * 32)
        with self.assertRaisesRegex(RetentionError, 'swift_scope'):
            self.swift.head(foreign)
        self.assertEqual(self.fake.calls, [])
        for object_id in ('../synthetic-object', 'real-object', 'synthetic-object?token=x'):
            with self.assertRaises(RetentionError):
                Ref('synthetic-private', object_id, 'a' * 32)

    def test_wrong_object_version(self):
        self.fake.etag = 'b' * 32
        with self.assertRaisesRegex(RetentionError, 'object_mismatch'):
            self.schedule()
        self.assertFalse(any(call[0] == 'POST' for call in self.fake.calls))

    def test_clock_skew_refuses_to_set_header(self):
        self.fake.skew = 20
        with self.assertRaisesRegex(RetentionError, 'clock_skew'):
            self.schedule()
        self.assertEqual(len(self.fake.calls), 1)

    def test_absolute_deadline_must_be_future_on_swift_clock(self):
        self.fake.skew = CLOCK_GUARD
        with self.assertRaisesRegex(RetentionError, 'invalid_expiry'):
            self.schedule(target=int(self.clock()) + 1)
        self.assertEqual(len(self.fake.calls), 1)

    def test_ambiguous_headers_fail_closed(self):
        self.fake.request = Mock(return_value=(200, {'ETag': 'a' * 32, 'etag': 'b' * 32}))
        with self.assertRaisesRegex(RetentionError, 'swift_unavailable'):
            self.swift.head(self.ref)

    def test_existing_expiry_recovery_does_not_renew(self):
        self.schedule()
        self.clock.value += 10
        self.assertEqual(self.schedule(target=self.fake.delete_at), self.fake.delete_at)
        self.assertEqual(sum(call[0] == 'POST' for call in self.fake.calls), 1)

    def test_earlier_or_later_unexpected_expiry_rejected(self):
        for offset in (-1, 1):
            self.fake.delete_at = int(self.clock()) + 60 + offset
            with self.assertRaisesRegex(RetentionError, 'expiry_mismatch'):
                self.schedule()
        self.assertFalse(any(call[0] == 'POST' for call in self.fake.calls))

    def test_expired_is_api_absence_only(self):
        target = self.schedule()
        self.clock.value = target - 1
        self.assertIsNotNone(self.swift.head(self.ref))
        self.clock.value = target
        self.assertIsNone(self.swift.head(self.ref))
        self.fake.serve_expired = True
        self.assertIsNotNone(self.swift.head(self.ref))
        self.assertNotIn('DELETE', [call[0] for call in self.fake.calls])

    def test_swift_errors_are_sanitized(self):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for failure in (401, 403, 429, 500, 503, 301, OSError('synthetic-private-detail')):
                self.fake.failure = failure
                with self.subTest(failure=failure), self.assertRaisesRegex(RetentionError, '^swift_unavailable$'):
                    self.swift.head(self.ref)
        self.assertEqual(output.getvalue(), '')

    def test_absent_before_scheduling(self):
        self.fake.absent = True
        with self.assertRaisesRegex(RetentionError, 'object_absent'):
            self.schedule()
        self.assertEqual(len(self.fake.calls), 1)

    def test_malformed_server_date_and_expiry(self):
        for headers, reason in (({'etag': self.ref.etag}, 'clock_skew'),
                                ({'etag': self.ref.etag, 'date': 'invalid'}, 'clock_skew'),
                                ({'etag': self.ref.etag, 'date': formatdate(self.clock(), usegmt=True),
                                  'x-delete-at': '-1'}, 'expiry_mismatch')):
            self.fake.request = Mock(return_value=(200, headers))
            with self.assertRaisesRegex(RetentionError, reason):
                self.schedule()


class PrivateHTTPTests(unittest.TestCase):
    def test_expiry_post_preserves_image_content_type(self):
        for mode, content_type in ((mode, kind) for mode in ('at', 'after') for kind in ('image/png', 'image/jpeg')):
            with self.subTest(mode=mode, content_type=content_type):
                clock = Clock()
                ref = Ref('synthetic-private', 'synthetic-object', 'a' * 32)
                transport = HTTPSwiftTransport('https://swift.invalid/v1/AUTH_test',
                                               lambda: 'synthetic-credential')
                state = {'content_type': content_type, 'delete_at': None}
                sent = []

                def open_request(request, timeout):
                    # Run urllib's actual header preparation before the fake Swift
                    # receives the request; it adds form Content-Type for data=b''.
                    handler = AbstractHTTPHandler()
                    handler.parent = Mock(addheaders=[])
                    handler.do_request_(request)
                    headers = {key.lower(): value for key, value in request.header_items()}
                    sent.append((request.method, request.data, headers))
                    if request.method == 'POST':
                        state['content_type'] = headers.get('content-type', state['content_type'])
                        state['delete_at'] = int(headers['x-delete-at']) if mode == 'at' else (
                            int(clock()) + int(headers['x-delete-after']))
                        response = Mock(status=202, headers={})
                    else:
                        values = {'ETag': ref.etag, 'Date': formatdate(clock(), usegmt=True),
                                  'Content-Type': state['content_type']}
                        if state['delete_at'] is not None:
                            values['X-Delete-At'] = str(state['delete_at'])
                        response = Mock(status=200, headers=values)
                    response.__enter__ = Mock(return_value=response)
                    response.__exit__ = Mock(return_value=False)
                    return response

                transport._opener = Mock()
                transport._opener.open.side_effect = open_request
                target = int(clock()) + 60
                actual = SwiftExpiry(transport, container=ref.container, clock=clock).schedule(
                    ref, target=target, mode=mode)
                post, = [entry for entry in sent if entry[0] == 'POST']
                self.assertIsNone(post[1])
                self.assertNotIn('content-type', post[2])
                expiry = 'x-delete-at' if mode == 'at' else 'x-delete-after'
                self.assertEqual(post[2][expiry], str(target if mode == 'at' else 60 + CLOCK_GUARD))
                self.assertEqual(state['content_type'], content_type)
                self.assertEqual(actual, state['delete_at'])

    def test_only_tls_scoped_account_endpoints(self):
        for endpoint in ('http://swift.invalid/v1/AUTH_test', 'https://swift.invalid',
                         'https://synthetic-user@swift.invalid/v1/AUTH_test',
                         'https://swift.invalid/v1/AUTH_test?secret=x',
                         'https://swift.invalid/v1/AUTH_test/other',
                         'https://swift.invalid/v1/AUTH_test#fragment'):
            with self.subTest(endpoint=endpoint), self.assertRaises(RetentionError):
                HTTPSwiftTransport(endpoint, lambda: 'synthetic-credential')

    def test_transport_headers_timeout_and_no_body_reads(self):
        transport = HTTPSwiftTransport('https://swift.invalid/v1/AUTH_test', lambda: 'synthetic-credential')
        response = Mock(status=202, headers={'X-Trans-Id': 'synthetic-request'})
        transport._opener = Mock()
        transport._opener.open.return_value.__enter__ = Mock(return_value=response)
        transport._opener.open.return_value.__exit__ = Mock(return_value=False)
        self.assertEqual(transport.request('POST', 'synthetic-private', 'synthetic-object',
                                           {'X-Delete-After': '60'})[0], 202)
        request = transport._opener.open.call_args.args[0]
        self.assertEqual(request.get_header('X-delete-after'), '60')
        self.assertEqual(request.get_header('X-auth-token'), 'synthetic-credential')
        self.assertEqual(transport._opener.open.call_args.kwargs, {'timeout': 5})
        response.read.assert_not_called()
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other.invalid'))

    def test_http_errors_are_closed_without_reading(self):
        transport = HTTPSwiftTransport('https://swift.invalid/v1/AUTH_test', lambda: 'synthetic-credential')
        body = Mock()
        transport._opener = Mock()
        transport._opener.open.side_effect = HTTPError('https://swift.invalid', 403, 'private', {}, body)
        self.assertEqual(transport.request('HEAD', 'synthetic-private', 'synthetic-object', {}), (403, {}))
        body.read.assert_not_called()
        body.close.assert_called()

    def test_provider_failure_is_sanitized(self):
        provider = Mock(side_effect=RuntimeError('synthetic-private-detail'))
        transport = HTTPSwiftTransport('https://swift.invalid/v1/AUTH_test', provider)
        with self.assertRaisesRegex(RetentionError, '^swift_unavailable$'):
            transport.request('HEAD', 'synthetic-private', 'synthetic-object', {})


class WorkerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.connect = Mock(side_effect=OSError('synthetic-private-detail'))
        self.validator = Validator()
        self.clock = Clock()
        self.swift = SwiftExpiry(SwiftHTTPFake(self.clock), container='synthetic-private', clock=self.clock)
        self.worker = worker(self.connect, self.swift, self.validator, project_id='synthetic-project',
                             worker_id='synthetic-retention-worker', policy=Policy(60),
                             data_mode='synthetic', clock=self.clock)

    def test_unauthorized_operations_never_connect(self):
        valid = self.validator.identity
        variants = [None, replace(valid, human=True), replace(valid, subject_id='other-worker'),
                    replace(valid, project_id='other-project'), replace(valid, roles=frozenset({'admin'})),
                    replace(valid, project_permissions=frozenset()), replace(valid, human='false'),
                    replace(valid, roles=frozenset({'unknown'}))]
        for identity in variants:
            self.validator.identity = identity
            for action in (lambda: self.worker.plan('synthetic-id', credential='synthetic-credential', correlation_id='trace'),
                           lambda: self.worker.run('job', credential='synthetic-credential', correlation_id='trace', attempt_id='try'),
                           lambda: self.worker.run_batch(credential='synthetic-credential', correlation_id='trace')):
                with self.assertRaisesRegex(RetentionError, 'unauthorized'):
                    action()
        self.connect.assert_not_called()

    def test_database_failure_no_detail_leakage(self):
        with self.assertRaisesRegex(RetentionError, '^database_unconfirmed$'):
            self.worker.plan('synthetic-id', credential='synthetic-credential', correlation_id='trace')
        with self.assertRaisesRegex(RetentionError, '^database_unconfirmed$'):
            self.worker.run('job', credential='synthetic-credential', correlation_id='trace', attempt_id='try')
        self.assertEqual(self.swift.transport.calls, [])

    def test_reserved_attempts_invalid_limits_and_identifiers(self):
        for attempt in ('intent', 'absence', 'bad identifier'):
            with self.assertRaises(RetentionError):
                self.worker.run('job', credential='synthetic-credential', correlation_id='trace', attempt_id=attempt)
        for limit in (True, 0, -1, 1001):
            with self.assertRaises(RetentionError):
                self.worker.run_batch(credential='synthetic-credential', correlation_id='trace', limit=limit)
        self.connect.assert_not_called()

    def test_real_mode_refused(self):
        with self.assertRaisesRegex(RetentionError, 'synthetic_only'):
            worker(self.connect, self.swift, self.validator, project_id='synthetic-project',
                   worker_id='synthetic-retention-worker', policy=Policy(60), data_mode='real')
