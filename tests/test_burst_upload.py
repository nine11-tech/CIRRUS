"""S03-24: the burst uploader against a local stub Attendance API (synthetic photos only)."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from scripts.kubernetes import burst_collect
from scripts.kubernetes import burst_upload as uploader
from services.attendance.http import parse_multipart, ID as CONTRACT_ID
from services.attendance.photos import sniff_content_type
from services.recognition.image_policy import encoded_dimensions

BEARER_VALUE = 'gAAAAABsynthetic-teacher-token.not_real~value+/=='
SESSIONS = ['burst-session-1', 'burst-session-2']
T0 = datetime(2030, 1, 3, 19, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def now(self):
        return T0 + timedelta(seconds=self.t - 1000.0)


class Stub:
    """Attendance stand-in. script: per request, 201 | an int status | 'drop' (store, then close
    the connection without a response, as a lost reply). Keys map to one stored photo each."""

    def __init__(self, clock, script=()):
        self.clock, self.script = clock, list(script)
        self.requests, self.stored = [], {}
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                stub.requests.append({'path': self.path, 'headers': self.headers, 'body': body,
                                      'at': stub.clock.monotonic()})
                action = stub.script.pop(0) if stub.script else 201
                if isinstance(action, tuple):          # ('slow', seconds): a 201 that takes time
                    stub.clock.t += action[1]
                    action = 201
                key = self.headers['Idempotency-Key']
                session = self.path.split('/')[-2]
                if action in (201, 'drop'):
                    stub.stored.setdefault(key, f'photo-{len(stub.stored) + 1:04d}')
                if action == 'drop':
                    self.close_connection = True
                    return
                payload = ({'photo_id': stub.stored[key], 'state': 'stored', 'session_id': session,
                            'correlation_id': self.headers['X-Correlation-ID']}
                           if action == 201 else {'code': 'conflict', 'correlation_id': 'x'})
                data = json.dumps(payload).encode()
                self.send_response(action)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server.server_address[1]}'


class BurstUploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.photos = self.dir / 'photos'
        uploader.synthesize(self.photos, 3, 32, 24)
        self.auth = self.dir / 'teacher.token'
        self.auth.write_text(BEARER_VALUE + '\n', encoding='ascii')
        os.chmod(self.auth, 0o600)
        self.out = self.dir / 'uploads.json'
        self.clock = FakeClock()

    def tearDown(self):
        self.tmp.cleanup()

    def run_upload(self, stub, photos=5, rate=600, extra=(), deadline='2030-01-03T20:00:00Z'):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ['upload', '--base-url', stub.url, '--sessions', ','.join(SESSIONS),
                '--photos', str(photos), '--rate', str(rate), '--photo-dir', str(self.photos),
                '--uploads', str(self.out), '--auth-file', str(self.auth), '--run-id', 'r1',
                '--retry-wait', '1', '--deadline', deadline, *extra]
        with redirect_stderr(stderr):
            code = uploader.main(argv, clock=self.clock, stdout=stdout)
        return code, stdout.getvalue() + stderr.getvalue()

    def body(self):
        return json.loads(self.out.read_text(encoding='utf-8'))

    def rows(self):
        return self.body()['uploads']

    def test_happy_path_sends_exact_count_round_robin_with_contract_headers(self):
        with Stub(self.clock) as stub:
            code, output = self.run_upload(stub, photos=5)
        self.assertEqual(code, 0, output)
        self.assertEqual(len(stub.requests), 5)
        self.assertEqual([r['path'].split('/')[-2] for r in stub.requests], SESSIONS * 2 + SESSIONS[:1])
        for n, request in enumerate(stub.requests, 1):
            headers = request['headers']
            self.assertEqual(request['path'], f'/api/v1/attendance/sessions/{SESSIONS[(n - 1) % 2]}/photos')
            self.assertEqual(headers.get_all('Authorization'), [f'Bearer {BEARER_VALUE}'])
            self.assertEqual(headers['Idempotency-Key'], f'burst-r1-{n:05d}')
            self.assertTrue(CONTRACT_ID.is_valid(headers['Idempotency-Key']))
            self.assertTrue(CONTRACT_ID.is_valid(headers['X-Correlation-ID']))
            # The real Attendance multipart parser accepts the body.
            photo, declared, correlation = parse_multipart(
                headers['Content-Type'], request['body'], max_photo_bytes=10 * 1024 * 1024)
            self.assertEqual((declared, correlation), ('image/png', headers['X-Correlation-ID']))
            self.assertEqual(sniff_content_type(photo), 'image/png')
            self.assertEqual(encoded_dimensions(photo), (32, 24))
        rows = self.rows()
        self.assertEqual([r['photo_id'] for r in rows], [f'photo-{n:04d}' for n in range(1, 6)])
        self.assertEqual([r['session_id'] for r in rows], SESSIONS * 2 + SESSIONS[:1])

    def test_out_file_is_accepted_by_the_collector(self):
        with Stub(self.clock) as stub:
            code, output = self.run_upload(stub, photos=4)
        self.assertEqual(code, 0, output)
        accepted = burst_collect.read_uploads(self.out, set(SESSIONS))
        self.assertEqual([a['photo_id'] for a in accepted], [r['photo_id'] for r in self.rows()])
        with self.assertRaises(ValueError):
            burst_collect.read_uploads(self.out, {SESSIONS[0]})

    def test_rate_is_never_exceeded(self):
        with Stub(self.clock) as stub:
            code, output = self.run_upload(stub, photos=6, rate=30)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.clock.sleeps, [2.0] * 5)
        starts = [r['at'] for r in stub.requests]
        self.assertTrue(all(b - a >= 2.0 for a, b in zip(starts, starts[1:])), starts)
        times = [datetime.strptime(r['at'], '%Y-%m-%dT%H:%M:%SZ') for r in self.rows()]
        span = (times[-1] - times[0]).total_seconds()
        self.assertLessEqual((len(times) - 1) * 60 / span, 30)

    def test_non_201_stops_and_keeps_every_201(self):
        with Stub(self.clock, script=[201, 201, 409]) as stub:
            code, output = self.run_upload(stub, photos=5)
        self.assertEqual(code, 1)
        self.assertEqual(len(stub.requests), 3)
        self.assertIn('upload 3/5 session burst-session-1: HTTP 409 conflict', output)
        self.assertEqual(len(self.rows()), 2)
        self.assertFalse(self.body()['complete'])
        with self.assertRaisesRegex(ValueError, 'not marked complete'):
            burst_collect.read_uploads(self.out, set(SESSIONS))

    def test_retry_after_lost_reply_reuses_key_and_records_once(self):
        with Stub(self.clock, script=[201, 'drop', 201, 201]) as stub:
            code, output = self.run_upload(stub, photos=3)
        self.assertEqual(code, 1, 'a recovered network error is still reported as a failure')
        self.assertIn('network error on attempt 1', output)
        keys = [r['headers']['Idempotency-Key'] for r in stub.requests]
        self.assertEqual(keys, ['burst-r1-00001', 'burst-r1-00002', 'burst-r1-00002', 'burst-r1-00003'])
        self.assertEqual(stub.requests[1]['headers']['X-Correlation-ID'],
                         stub.requests[2]['headers']['X-Correlation-ID'])
        self.assertEqual(len(stub.stored), 3)
        self.assertEqual([r['photo_id'] for r in self.rows()], ['photo-0001', 'photo-0002', 'photo-0003'])

    def test_network_error_after_retries_stops(self):
        with Stub(self.clock, script=['drop', 'drop']) as stub:
            code, output = self.run_upload(stub, photos=3, extra=('--retries', '1'))
        self.assertEqual(code, 1)
        self.assertEqual(len(stub.requests), 2)
        self.assertIn('giving up', output)
        self.assertEqual(self.rows(), [])

    def test_only_a_finished_run_is_marked_complete_after_its_last_201(self):
        with Stub(self.clock) as stub:
            code, output = self.run_upload(stub, photos=3)
        self.assertEqual(code, 0, output)
        body = self.body()
        self.assertIs(body['complete'], True)
        self.assertGreaterEqual(body['completed_at'], body['uploads'][-1]['at'])
        self.assertEqual(burst_collect.upload_completion(self.out),
                         datetime.strptime(body['completed_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))

    def test_the_deadline_stops_paced_uploads_and_keeps_the_partial_file(self):
        # Each 201 takes 2 s; at 60/min the third upload would start at 6 s, past the 5 s deadline.
        with Stub(self.clock, script=[('slow', 2), ('slow', 2), ('slow', 2)]) as stub:
            code, output = self.run_upload(stub, photos=4, rate=60, deadline='2030-01-03T19:00:05Z')
        self.assertEqual(code, 1)
        self.assertEqual(len(stub.requests), 2)
        self.assertIn('upload 3/4: deadline 2030-01-03T19:00:05Z reached; not sent; stopping', output)
        self.assertEqual([r['at'] for r in self.rows()], ['2030-01-03T19:00:02Z', '2030-01-03T19:00:05Z'])
        self.assertIs(self.body()['complete'], False)
        self.assertIsNone(burst_collect.upload_completion(self.out))
        self.assertLessEqual(self.clock.now(), datetime(2030, 1, 3, 19, 0, 5, tzinfo=timezone.utc))

    def test_the_deadline_also_bounds_retries(self):
        # Retries 1 s apart would go on to attempt 6; the deadline 3 s away leaves room for three.
        with Stub(self.clock, script=['drop'] * 6) as stub:
            code, output = self.run_upload(stub, photos=2, extra=('--retries', '5'),
                                           deadline='2030-01-03T19:00:03Z')
        self.assertEqual(code, 1)
        self.assertEqual(len(stub.requests), 3)
        self.assertIn('upload 1/2 session burst-session-1: deadline 2030-01-03T19:00:03Z reached', output)
        self.assertEqual(self.rows(), [])
        self.assertIs(self.body()['complete'], False)

    def test_a_201_after_the_deadline_is_recorded_but_fails_the_run(self):
        with Stub(self.clock, script=[201, ('slow', 9)]) as stub:
            code, output = self.run_upload(stub, photos=3, deadline='2030-01-03T19:00:05Z')
        self.assertEqual(code, 1)
        self.assertEqual(len(stub.requests), 2)
        self.assertIn('201 arrived after the deadline', output)
        self.assertEqual(len(self.rows()), 2)
        self.assertIs(self.body()['complete'], False)

    def test_a_deadline_the_plan_cannot_meet_is_refused_before_sending(self):
        with Stub(self.clock) as stub:
            for deadline, message in (('2030-01-03T19:00:09Z', 'cannot finish before --deadline'),
                                      ('2030-01-03T18:59:59Z', 'in the future'),
                                      ('2030-01-05T19:00:00Z', 'at most 24 h'),
                                      ('19:10', 'UTC time like')):
                with self.subTest(deadline=deadline):
                    code, output = self.run_upload(stub, photos=6, rate=30, deadline=deadline)
                    self.assertEqual(code, 2)
                    self.assertIn(message, output)
            self.assertEqual(stub.requests, [])
            self.assertFalse(self.out.exists())

    def test_token_never_appears_in_output_or_out_file(self):
        with Stub(self.clock, script=[201, 'drop', 401]) as stub:
            code, output = self.run_upload(stub, photos=3)
        self.assertEqual(code, 1)
        self.assertNotIn(BEARER_VALUE, output)
        self.assertNotIn(BEARER_VALUE[:16], output)
        self.assertNotIn(BEARER_VALUE, self.out.read_text(encoding='utf-8'))

    def test_refuses_bad_inputs_without_sending(self):
        cases = {
            'foreign file': lambda: (self.photos / 'synthetic-00009.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'0' * 40),
            'other name': lambda: (self.photos / 'student.jpg').write_bytes(b'\xff\xd8\xff'),
            'out exists': lambda: self.out.write_text('{}'),
            'bad token': lambda: self.auth.write_text('Bearer has spaces\n'),
        }
        for name, spoil in cases.items():
            self.tearDown()
            self.setUp()
            spoil()
            with self.subTest(name), Stub(self.clock) as stub:
                code, output = self.run_upload(stub, photos=2)
                self.assertEqual(code, 2, output)
                self.assertEqual(stub.requests, [])
                self.assertNotIn(BEARER_VALUE, output)

    def test_tampered_synthetic_photo_is_refused(self):
        path = self.photos / 'synthetic-00002.png'
        data = bytearray(path.read_bytes())
        data[-20] ^= 1
        path.write_bytes(bytes(data))
        with self.assertRaisesRegex(uploader.InputError, 'synthetic-00002.png'):
            uploader.load_photos(self.photos)

    def test_plain_http_only_to_loopback(self):
        with self.assertRaises(uploader.InputError):
            uploader.target('http://attendance.example.test', '')
        with self.assertRaises(uploader.InputError):
            uploader.target('https://user@attendance.example.test', '')
        self.assertEqual(uploader.target('http://localhost:8080/', '')[:4], ('http', 'localhost', 8080, ''))
        self.assertIsNotNone(uploader.target('https://attendance.example.test', '')[4])

    def test_plan_bounds(self):
        with Stub(self.clock) as stub:
            for photos, rate in ((0, 60), (uploader.MAX_PHOTOS + 1, 60), (5, 0), (5, uploader.MAX_RATE + 1)):
                with self.subTest(photos=photos, rate=rate):
                    code, _ = self.run_upload(stub, photos=photos, rate=rate)
                    self.assertEqual(code, 2)
            self.assertEqual(stub.requests, [])

    def test_synthesize_is_deterministic_and_refuses_a_used_folder(self):
        other = self.dir / 'again'
        uploader.synthesize(other, 3, 32, 24)
        self.assertEqual([p.read_bytes() for p in sorted(other.iterdir())],
                         [p.read_bytes() for p in sorted(self.photos.iterdir())])
        with self.assertRaises(uploader.InputError):
            uploader.synthesize(other, 1, 32, 24)


if __name__ == '__main__':
    unittest.main()
