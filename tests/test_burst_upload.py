"""S03-24: the burst uploader against a local stub Attendance API (synthetic photos only)."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import re
from pathlib import Path
import select
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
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

    def __init__(self, clock, script=(), tls=None, hold=0.0, fail_keys=None):
        self.clock, self.script, self.tls = clock, list(script), tls
        # hold: real seconds each request takes, so --parallel uploads overlap. fail_keys:
        # Idempotency-Key -> status, for a failure that does not depend on arrival order.
        self.hold, self.fail_keys = hold, dict(fail_keys or {})
        self.requests, self.stored = [], {}
        self.lock, self.inflight, self.max_inflight = threading.Lock(), 0, 0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                key = self.headers['Idempotency-Key']
                with stub.lock:
                    stub.requests.append({'path': self.path, 'headers': self.headers, 'body': body,
                                          'at': stub.clock.monotonic()})
                    action = stub.script.pop(0) if stub.script else 201
                    stub.inflight += 1
                    stub.max_inflight = max(stub.max_inflight, stub.inflight)
                if stub.hold:
                    time.sleep(stub.hold)
                with stub.lock:
                    stub.inflight -= 1
                action = stub.fail_keys.get(key, action)
                if isinstance(action, tuple):          # ('slow', seconds): a 201 that takes time
                    stub.clock.t += action[1]
                    action = 201
                session = self.path.split('/')[-2]
                if action in (201, 'drop'):
                    with stub.lock:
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
        if tls is not None:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self):
        scheme = 'https' if self.tls else 'http'
        return f'{scheme}://127.0.0.1:{self.server.server_address[1]}'


def response_201(session=SESSIONS[0], chunked=False, pad=0):
    """A 201 for one upload. pad adds a long header, so trickling the head takes a while."""
    body = json.dumps({'photo_id': 'photo-0001', 'state': 'stored', 'session_id': session,
                       'correlation_id': 'burst-r1-00001'}).encode()
    framing = (b'Transfer-Encoding: chunked\r\n' if chunked
               else b'Content-Length: %d\r\n' % len(body))
    if chunked:
        body = b'%x\r\n%s\r\n0\r\n\r\n' % (len(body), body)
    return (b'HTTP/1.1 201 Created\r\nContent-Type: application/json\r\n' + framing
            + b'X-Pad: ' + b'p' * pad + b'\r\n\r\n', body)


class Peer:
    """A real TCP (or TLS) peer on loopback, in real time. Per connection it reads the request,
    then sends the response head and body with `gap` seconds before each byte (0: at once). After
    `stall_after` bytes it falls silent; after `cap` seconds it closes. silent=True accepts and then
    neither reads nor writes (a TLS handshake that never completes)."""

    def __init__(self, head=b'', body=b'', gap=0.0, stall_after=None, cap=8.0, silent=False,
                 first=None):
        self.head, self.body, self.gap, self.stall_after = head, body, gap, stall_after
        self.cap, self.silent, self.first = cap, silent, first  # first: an answer sent at once
        self.requests, self.closed, self.connections = [], threading.Event(), 0
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.thread = threading.Thread(target=self.accept, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.closed.set()
        self.listener.close()

    @property
    def port(self):
        return self.listener.getsockname()[1]

    def accept(self):
        while not self.closed.is_set():
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        stop = time.monotonic() + self.cap
        with conn:
            if self.silent:
                self.closed.wait(self.cap)
                return
            request = b''
            while b'\r\n\r\n' not in request:
                request += conn.recv(65536)
            head, _, rest = request.partition(b'\r\n\r\n')
            length = int(next(line.split(b':')[1] for line in head.split(b'\r\n')
                              if line.lower().startswith(b'content-length:')))
            while len(rest) < length:
                rest += conn.recv(65536)
            self.requests.append(head)
            data = self.head + self.body
            if self.first is not None and len(self.requests) == 1:
                conn.sendall(self.first)
                return
            if not self.gap and self.stall_after is None:
                conn.sendall(data)
                return
            for sent, byte in enumerate(data):
                if time.monotonic() >= stop or self.closed.is_set():
                    return
                if self.stall_after is not None and sent >= self.stall_after:
                    self.closed.wait(max(0.0, stop - time.monotonic()))
                    return
                time.sleep(self.gap)
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    return  # the uploader closed the connection


def make_tls(folder):
    """A throwaway CA and a 127.0.0.1 server certificate it signed: (CA file, server context)."""
    folder = Path(folder)
    ca_key, ca_crt, key, csr, crt, ext = (folder / n for n in (
        'ca.key', 'ca.crt', 'server.key', 'server.csr', 'server.crt', 'server.ext'))
    ext.write_text('basicConstraints = critical, CA:FALSE\nextendedKeyUsage = serverAuth\n'
                   'subjectAltName = IP:127.0.0.1\n')

    def openssl(*args):
        subprocess.run(['openssl', *args], check=True, capture_output=True)
    openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
            '-keyout', str(ca_key), '-out', str(ca_crt), '-days', '1', '-subj', '/CN=s03-24-test-ca',
            '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext', 'keyUsage=critical,keyCertSign')
    openssl('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
            '-keyout', str(key), '-out', str(csr), '-subj', '/CN=127.0.0.1')
    openssl('x509', '-req', '-in', str(csr), '-CA', str(ca_crt), '-CAkey', str(ca_key), '-CAcreateserial',
            '-out', str(crt), '-days', '1', '-extfile', str(ext))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(crt), str(key))
    return ca_crt, context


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

    def run_upload(self, stub, photos=5, rate=600, extra=(), deadline='2030-01-03T20:00:00Z', clock=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        url = stub if isinstance(stub, str) else stub.url
        argv = ['upload', '--base-url', url, '--sessions', ','.join(SESSIONS),
                '--photos', str(photos), '--rate', str(rate), '--photo-dir', str(self.photos),
                '--uploads', str(self.out), '--auth-file', str(self.auth), '--run-id', 'r1',
                '--retry-wait', '1', '--deadline', deadline, *extra]
        with redirect_stderr(stderr):
            code = uploader.main(argv, clock=clock or self.clock, stdout=stdout)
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

    def start_times(self, stub):
        return {int(r['headers']['Idempotency-Key'].rsplit('-', 1)[1]): r['at'] for r in stub.requests}

    def test_parallel_sends_every_upload_with_several_in_flight(self):
        with Stub(self.clock, hold=0.2) as stub:
            code, output = self.run_upload(stub, photos=7, rate=600, extra=('--parallel', '3'))
        self.assertEqual(code, 0, output)
        self.assertIn('at most 600/min, 3 at a time', output)
        starts = self.start_times(stub)
        self.assertEqual(sorted(starts), list(range(1, 8)))            # each upload exactly once
        self.assertEqual(stub.max_inflight, 3)                         # overlapping, never above 3
        for request in stub.requests:                                  # round-robin by upload number
            n = int(request['headers']['Idempotency-Key'].rsplit('-', 1)[1])
            self.assertEqual(request['path'].split('/')[-2], SESSIONS[(n - 1) % 2])
        # Upload 1 goes alone; upload n starts no sooner than the first 201 + (n - 1) * 60 / rate.
        for n in range(2, 8):
            self.assertGreaterEqual(starts[n] - starts[1], (n - 1) * 0.1 - 1e-9, starts)
        rows = self.rows()
        self.assertEqual(len({r['photo_id'] for r in rows}), 7)
        self.assertIs(self.body()['complete'], True)
        accepted = burst_collect.read_uploads(self.out, set(SESSIONS))
        self.assertEqual(len(accepted), 7)

    def test_parallel_keeps_the_acknowledged_rate_within_the_plan(self):
        with Stub(self.clock, hold=0.05) as stub:
            code, output = self.run_upload(stub, photos=6, rate=30, extra=('--parallel', '2'))
        self.assertEqual(code, 0, output)
        starts = self.start_times(stub)
        self.assertTrue(all(starts[n] - starts[1] >= (n - 1) * 2.0 for n in range(2, 7)), starts)
        times = sorted(datetime.strptime(r['at'], '%Y-%m-%dT%H:%M:%SZ') for r in self.rows())
        span = (times[-1] - times[0]).total_seconds()
        self.assertLessEqual((len(times) - 1) * 60 / span, 30)

    def test_parallel_sends_no_catch_up_burst_after_a_slow_reply(self):
        # Upload 2 takes 3 s while the gap is 0.1 s, so the plan falls behind. Later starts must
        # still be at least one gap apart, not sent together to catch up (#224 review).
        with Stub(self.clock, hold=0.02, fail_keys={'burst-r1-00002': ('slow', 3.0)}) as stub:
            code, output = self.run_upload(stub, photos=12, rate=600, extra=('--parallel', '3'))
        self.assertEqual(code, 0, output)
        self.assertEqual(sorted(self.start_times(stub)), list(range(1, 13)))
        # Uploads 2-4 start 0.1 s apart (0.3 s), upload 2's reply takes 3 s, upload 5 starts
        # right after it, and uploads 6-12 still wait one gap each (0.7 s): no catch-up.
        self.assertGreaterEqual(self.clock.monotonic() - 1000.0, 0.3 + 3.0 + 7 * 0.1 - 1e-9,
                                self.clock.sleeps)

    def test_parallel_stops_new_uploads_after_an_error_and_keeps_the_201s(self):
        with Stub(self.clock, hold=0.1, fail_keys={'burst-r1-00003': 409}) as stub:
            code, output = self.run_upload(stub, photos=8, extra=('--parallel', '2'))
        self.assertEqual(code, 1, output)
        self.assertIn('upload 3/8 session burst-session-1: HTTP 409 conflict', output)
        starts = self.start_times(stub)
        # 1 alone, then 2 and 3 together; at most one more started before upload 3 failed.
        self.assertTrue({1, 2, 3} <= set(starts) and len(starts) <= 4, starts)
        rows = self.rows()
        self.assertEqual(len(rows), len(starts) - 1)                   # every 201, not the 409
        self.assertFalse(self.body()['complete'])
        with self.assertRaisesRegex(ValueError, 'not marked complete'):
            burst_collect.read_uploads(self.out, set(SESSIONS))

    def test_parallel_a_failed_first_upload_sends_nothing_else(self):
        with Stub(self.clock, fail_keys={'burst-r1-00001': 409}) as stub:
            code, output = self.run_upload(stub, photos=5, extra=('--parallel', '3'))
        self.assertEqual(code, 1, output)
        self.assertEqual(len(stub.requests), 1)
        self.assertEqual(self.rows(), [])

    def test_parallel_bounds(self):
        for value in ('0', '5'):
            with self.subTest(value), Stub(self.clock) as stub:
                code, output = self.run_upload(stub, photos=3, extra=('--parallel', value))
                self.assertEqual(code, 2, output)
                self.assertIn('--parallel must be 1..4', output)
                self.assertEqual(stub.requests, [])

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


MARGIN = timedelta(seconds=0.5)


class RealTimeDeadlineTest(unittest.TestCase):
    """--deadline against real sockets and the real clock: a request in flight is cut at it."""
    setUp, tearDown, run_upload, body = (BurstUploadTest.setUp, BurstUploadTest.tearDown,
                                         BurstUploadTest.run_upload, BurstUploadTest.body)

    def soon(self, seconds=2):
        """A --deadline seconds..seconds+1 away (the flag has whole seconds)."""
        at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=seconds + 1)
        return at, at.strftime('%Y-%m-%dT%H:%M:%SZ')

    def upload_until(self, url, extra=()):
        deadline, flag = self.soon()
        code, output = self.run_upload(url, photos=1, rate=60, deadline=flag, extra=extra,
                                       clock=uploader.Clock)
        return deadline, datetime.now(timezone.utc), code, output

    def assert_cut_at_deadline(self, deadline, finished, code, output):
        self.assertEqual(code, 1, output)
        self.assertLessEqual(finished, deadline + MARGIN, f'ran past the deadline\n{output}')
        self.assertIn('upload 1/1 session burst-session-1: deadline '
                      f'{deadline:%Y-%m-%dT%H:%M:%SZ} reached during attempt 1; connection closed, '
                      'not recorded; stopping', output)
        self.assertEqual(self.body()['uploads'], [])
        self.assertIs(self.body()['complete'], False)
        self.assertIsNone(burst_collect.upload_completion(self.out))

    def test_a_fast_server_completes_and_the_file_is_marked_complete(self):
        head, body = response_201(chunked=True)
        with Peer(head, body) as peer:
            deadline, finished, code, output = self.upload_until(f'http://127.0.0.1:{peer.port}')
        self.assertEqual(code, 0, output)
        self.assertEqual(len(peer.requests), 1)
        self.assertLess(finished, deadline)
        self.assertEqual([r['photo_id'] for r in self.body()['uploads']], ['photo-0001'])
        self.assertIs(self.body()['complete'], True)

    def test_trickled_response_headers_are_cut_at_the_deadline(self):
        # 10 header bytes a second: the head alone would take about 40 s.
        head, body = response_201(pad=400)
        with Peer(head, body, gap=0.1) as peer:
            result = self.upload_until(f'http://127.0.0.1:{peer.port}')
        self.assert_cut_at_deadline(*result)
        self.assertEqual(len(peer.requests), 1, 'no retry after the deadline')

    def test_a_trickled_response_body_is_cut_at_the_deadline(self):
        # Head at once, then a body byte about every 2 ms: data never stops for long, so only the
        # deadline, checked between reads, ends it.
        head = (b'HTTP/1.1 201 Created\r\nContent-Type: application/json\r\n'
                b'Content-Length: 60000\r\n\r\n')
        with Peer(b'', head + b' ' * 60000, gap=0.002) as peer:
            result = self.upload_until(f'http://127.0.0.1:{peer.port}')
        self.assert_cut_at_deadline(*result)

    def test_a_peer_that_trickles_then_stalls_is_cut_at_the_deadline(self):
        # About a second of header bytes, then silence: the read that waits must not outlive the
        # deadline, so its timeout has to be what is left, not what was left at connect.
        head, body = response_201(pad=400)
        with Peer(head, body, gap=0.05, stall_after=20) as peer:
            result = self.upload_until(f'http://127.0.0.1:{peer.port}')
        self.assert_cut_at_deadline(*result)

    def full_queue(self):
        """A listener whose accept queue holds one unaccepted connection, so the kernel drops
        new SYNs (a connect then waits, retrying the SYN after about 1 s, 3 s, ...)."""
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(0)
        self.addCleanup(listener.close)
        filler = socket.create_connection(listener.getsockname(), timeout=2)
        self.addCleanup(filler.close)
        probe = socket.socket()
        probe.setblocking(False)
        probe.connect_ex(listener.getsockname())
        _, writable, _ = select.select([], [probe], [], 0.4)
        probe.close()
        if writable:
            self.skipTest('this kernel completed a connect to a full accept queue')
        return listener

    def test_a_connect_that_never_completes_is_abandoned_at_the_deadline(self):
        listener = self.full_queue()
        result = self.upload_until(f'http://127.0.0.1:{listener.getsockname()[1]}')
        self.assert_cut_at_deadline(*result)

    @unittest.skipUnless(shutil.which('openssl'), 'TLS fixtures need OpenSSL')
    def test_a_slow_connect_then_a_silent_tls_handshake_is_cut_at_the_deadline(self):
        # The queue frees after 0.5 s, so the connect lands on the SYN retry about 1 s in; the
        # peer then never answers the ClientHello. The handshake must get only what is left
        # then, not what was left when the connect began.
        ca, _context = make_tls(self.dir)
        listener = self.full_queue()
        accepted = []
        timer = threading.Timer(0.5, lambda: accepted.append(listener.accept()[0]))
        timer.start()
        self.addCleanup(lambda: [c.close() for c in accepted])
        self.addCleanup(timer.cancel)
        result = self.upload_until(f'https://127.0.0.1:{listener.getsockname()[1]}',
                                   extra=('--ca-file', str(ca)))
        self.assert_cut_at_deadline(*result)

    @unittest.skipUnless(shutil.which('openssl'), 'TLS fixtures need OpenSSL')
    def test_a_tls_handshake_that_never_completes_is_cut_at_the_deadline(self):
        ca, _context = make_tls(self.dir)
        with Peer(silent=True) as peer:
            result = self.upload_until(f'https://127.0.0.1:{peer.port}', extra=('--ca-file', str(ca)))
        self.assert_cut_at_deadline(*result)

    @unittest.skipUnless(shutil.which('openssl'), 'TLS fixtures need OpenSSL')
    def test_https_with_the_ca_file_completes(self):
        ca, context = make_tls(self.dir)
        with Stub(FakeClock(), tls=context) as stub:
            deadline, finished, code, output = self.upload_until(stub.url, extra=('--ca-file', str(ca)))
        self.assertEqual(code, 0, output)
        self.assertEqual(stub.requests[0]['headers'].get_all('Authorization'), [f'Bearer {BEARER_VALUE}'])
        self.assertIs(self.body()['complete'], True)

    def test_a_request_timeout_short_of_the_deadline_is_retried_as_a_network_error(self):
        head, body = response_201(pad=400)
        with Peer(head, body, gap=0.1) as peer:
            deadline, finished, code, output = self.upload_until(
                f'http://127.0.0.1:{peer.port}', extra=('--request-timeout', '0.3', '--retries', '1',
                                                        '--retry-wait', '0'))
        self.assertEqual(code, 1, output)
        self.assertEqual(len(peer.requests), 2)
        self.assertIn('network error on attempt 2 (Overdue', output)
        self.assertLess(finished, deadline)
        self.assertIs(self.body()['complete'], False)
        # The aborted attempt and its retry carry the same key and correlation ID.
        for name in (b'Idempotency-Key', b'X-Correlation-ID'):
            values = {line.split(b': ', 1)[1] for head in peer.requests for line in head.split(b'\r\n')
                      if line.startswith(name + b':')}
            self.assertEqual(values, {b'burst-r1-00001'}, name)

    def test_no_connection_is_opened_with_too_little_time_left(self):
        # Already past, and 0.1 s away (under MIN_REQUEST): neither starts a request (no 10 ms floor).
        for left in (-1.0, 0.1):
            with self.subTest(left=left), Peer(*response_201()) as peer:
                out, stdout = self.dir / f'uploads{left}.json', io.StringIO()
                run = uploader.Uploader(
                    base_url=f'http://127.0.0.1:{peer.port}', sessions=SESSIONS[:1], photos=1, rate=60,
                    files=uploader.load_photos(self.photos), credential=BEARER_VALUE, out=out,
                    run_id='r1', deadline=datetime.now(timezone.utc) + timedelta(seconds=left),
                    clock=uploader.Clock, stdout=stdout)
                self.assertEqual(run.run(), 1)
                time.sleep(0.1)  # a connect would have been accepted by now
                self.assertEqual(peer.connections, 0)
                self.assertIn('upload 1/1 session burst-session-1: deadline', stdout.getvalue())
                self.assertIn('reached; not sent; stopping', stdout.getvalue())
                body = json.loads(out.read_text(encoding='utf-8'))
                self.assertEqual((body['uploads'], body['complete']), ([], False))

    def test_a_201_before_the_deadline_stays_evidence_when_the_next_upload_is_cut(self):
        first = b''.join(response_201())
        head, body = response_201(session=SESSIONS[1], pad=400)
        with Peer(head, body, gap=0.1, first=first) as peer:
            deadline, _ = self.soon()
            code, output = self.run_upload(f'http://127.0.0.1:{peer.port}', photos=2, rate=60,
                                           deadline=f'{deadline:%Y-%m-%dT%H:%M:%SZ}', clock=uploader.Clock)
            finished = datetime.now(timezone.utc)
        self.assertEqual(code, 1, output)
        self.assertLessEqual(finished, deadline + MARGIN, output)
        self.assertIn('upload 1/2 session burst-session-1: 201 photo photo-0001', output)
        self.assertIn('upload 2/2 session burst-session-2: deadline '
                      f'{deadline:%Y-%m-%dT%H:%M:%SZ} reached during attempt 1; connection closed, '
                      'not recorded; stopping', output)
        rows = self.body()['uploads']
        self.assertEqual([(r['photo_id'], r['session_id']) for r in rows], [('photo-0001', SESSIONS[0])])
        self.assertLess(datetime.strptime(rows[0]['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc),
                        deadline)
        self.assertIs(self.body()['complete'], False)
        self.assertIsNone(burst_collect.upload_completion(self.out))



class TransportLimitTest(unittest.TestCase):
    """exchange() against a real peer, with a monotonic clock that moves one second per check."""
    REQUEST = b'POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\n\r\n'
    HEAD = b'HTTP/1.1 201 Created\r\nContent-Length: 60000\r\n\r\n'

    def ticking(self):
        calls = []

        def monotonic():
            calls.append(None)
            return float(len(calls))
        return calls, monotonic

    def test_the_limit_is_checked_between_reads_while_data_still_flows(self):
        # The peer sends 60 kB at once: at most 4 kB per read means 15+ reads, more steps than the
        # 10 s limit allows on this clock. Data never pauses, so only the check can end it.
        calls, monotonic = self.ticking()
        with Peer(self.HEAD, b' ' * 60000) as peer:
            with self.assertRaises(uploader.Overdue):
                uploader.exchange('http', '127.0.0.1', peer.port, None, self.REQUEST, 10.0, monotonic)
        self.assertLessEqual(len(calls), 12)

    def test_the_same_exchange_completes_with_room_left(self):
        calls, monotonic = self.ticking()
        with Peer(self.HEAD, b' ' * 60000) as peer:
            status, body = uploader.exchange('http', '127.0.0.1', peer.port, None, self.REQUEST,
                                             1000.0, monotonic)
        self.assertEqual((status, len(body)), (201, 60000))
        self.assertGreater(len(calls), 15, 'the limit is checked at every read')

    def test_a_spent_limit_opens_no_connection(self):
        with Peer(self.HEAD, b' ' * 60000) as peer:
            with self.assertRaises(uploader.Overdue):
                uploader.exchange('http', '127.0.0.1', peer.port, None, self.REQUEST, time.monotonic() - 1)
            time.sleep(0.1)
        self.assertEqual(peer.connections, 0)



OK = b'HTTP/1.1 201 Created\r\n'
CHUNKED = OK + b'Transfer-Encoding: chunked\r\n\r\n'
CONTINUE = b'HTTP/1.1 100 Continue\r\n\r\n'
# name: (a complete malformed response, the error it must give at once, before any EOF)
MALFORMED = {
    'negative chunk size': (CHUNKED + b'-6\r\n', 'bad chunk size'),
    'signed chunk size': (CHUNKED + b'+6\r\n{"a":1}\r\n0\r\n\r\n', 'bad chunk size'),
    '0x chunk size': (CHUNKED + b'0x6\r\n{"a":1}\r\n0\r\n\r\n', 'bad chunk size'),
    'space-padded chunk size': (CHUNKED + b' 6\r\n{"a":1}\r\n0\r\n\r\n', 'bad chunk size'),
    'space after chunk size': (CHUNKED + b'6 \r\n{"a":1}\r\n0\r\n\r\n', 'bad chunk size'),
    'empty chunk size': (CHUNKED + b'\r\n', 'bad chunk size'),
    'chunk size too long': (CHUNKED + b'000000001\r\n', 'bad chunk size'),
    'huge chunk size': (CHUNKED + b'7fffffff\r\n', 'chunk larger than the response limit'),
    'missing CRLF after chunk': (CHUNKED + b'2\r\n{}0\r\n\r\n', 'chunk data not ended by CRLF'),
    'bare LF after chunk': (CHUNKED + b'2\r\n{}\n\r0\r\n\r\n', 'chunk data not ended by CRLF'),
    'bad trailer': (CHUNKED + b'2\r\n{}\r\n0\r\nno colon\r\n\r\n', 'bad trailer field'),
    'negative Content-Length': (OK + b'Content-Length: -1\r\n\r\n{}', 'bad Content-Length'),
    'signed Content-Length': (OK + b'Content-Length: +2\r\n\r\n{}', 'bad Content-Length'),
    'non-numeric Content-Length': (OK + b'Content-Length: 2a\r\n\r\n{}', 'bad Content-Length'),
    'Content-Length too long': (OK + b'Content-Length: 00000000002\r\n\r\n{}', 'bad Content-Length'),
    'conflicting Content-Length headers': (OK + b'Content-Length: 2\r\nContent-Length: 3\r\n\r\n{}x',
                                           'conflicting Content-Length values'),
    'conflicting Content-Length list': (OK + b'Content-Length: 2, 3\r\n\r\n{}x', 'conflicting Content-Length values'),
    'Content-Length over the limit': (OK + b'Content-Length: 65537\r\n\r\n{}', 'Content-Length over the response limit'),
    'Transfer-Encoding with Content-Length': (OK + b'Transfer-Encoding: chunked\r\nContent-Length: 2\r\n\r\n2\r\n{}\r\n0\r\n\r\n',
                                              'both Transfer-Encoding and Content-Length'),
    'unsupported Transfer-Encoding': (OK + b'Transfer-Encoding: gzip, chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n',
                                      'unsupported Transfer-Encoding'),
    'endless 100 Continue': (CONTINUE * 3000, 'more than 4 interim (1xx) responses'),
    '101 Switching Protocols': (b'HTTP/1.1 101 Switching Protocols\r\n\r\n', 'unexpected 101'),
}


class MalformedFramingTest(unittest.TestCase):
    """Malformed response framing fails at once: a protocol error, nothing recorded."""
    setUp, tearDown, run_upload, body = (BurstUploadTest.setUp, BurstUploadTest.tearDown,
                                         BurstUploadTest.run_upload, BurstUploadTest.body)

    def test_the_parser_refuses_malformed_framing_without_waiting_for_more(self):
        # Each parse runs in a thread joined for 2 s, so a parser that loops fails the test
        # instead of hanging the suite.
        for name, (raw, message) in MALFORMED.items():
            for eof in (False, True):
                with self.subTest(name, eof=eof):
                    result = {}

                    def parse():
                        try:
                            result['value'] = uploader.parse_response(bytearray(raw), eof)
                        except Exception as error:  # noqa: BLE001 - checked below
                            result['error'] = error
                    worker = threading.Thread(target=parse, daemon=True)
                    worker.start()
                    worker.join(2)
                    self.assertFalse(worker.is_alive(), 'the parser did not end')
                    self.assertIsInstance(result.get('error'), uploader.http.client.HTTPException, result)
                    self.assertRegex(str(result['error']),
                                     '^' + re.escape(f'malformed response: {message}'))

    def test_valid_chunked_framings_still_parse(self):
        for raw, body in ((CHUNKED + b'2\r\n{}\r\n0\r\n\r\n', b'{}'),
                          (CHUNKED + b'1 ;a=b\r\n{\r\n1\r\n}\r\n000\r\nX-T: 1\r\n\r\n', b'{}'),
                          (CHUNKED.replace(b'chunked', b'Chunked') + b'0\r\n\r\n', b''),
                          (CONTINUE * 4 + OK + b'Content-Length: 2, 2\r\n\r\n{}', b'{}')):
            with self.subTest(raw=raw):
                self.assertEqual(uploader.parse_response(bytearray(raw), False), (201, body))

    def test_each_malformed_response_fails_the_upload_promptly_and_records_nothing(self):
        for name, (raw, message) in MALFORMED.items():
            self.tearDown()
            self.setUp()
            with self.subTest(name), Peer(raw) as peer:
                outcome = {}
                deadline = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)

                def upload():
                    outcome['code'], outcome['output'] = self.run_upload(
                        f'http://127.0.0.1:{peer.port}', photos=1, rate=60, extra=('--retries', '0'),
                        deadline=f'{deadline:%Y-%m-%dT%H:%M:%SZ}', clock=uploader.Clock)
                worker = threading.Thread(target=upload, daemon=True)
                started = time.monotonic()
                worker.start()
                worker.join(5)
                self.assertFalse(worker.is_alive(), 'the upload did not end')
                self.assertLess(time.monotonic() - started, 2.0)
                self.assertEqual(outcome['code'], 1, outcome['output'])
                self.assertIn('upload 1/1 session burst-session-1: network error on attempt 1 '
                              f'(HTTPException: malformed response: {message}', outcome['output'])
                self.assertEqual(self.body()['uploads'], [])
                self.assertIs(self.body()['complete'], False)
                self.assertIsNone(burst_collect.upload_completion(self.out))


class ResponseParsingTest(unittest.TestCase):
    def test_framings(self):
        ok = b'HTTP/1.1 201 Created\r\n'
        self.assertEqual(uploader.parse_response(ok + b'Content-Length: 2\r\n\r\n{}', False), (201, b'{}'))
        self.assertIsNone(uploader.parse_response(ok + b'Content-Length: 4\r\n\r\n{}', False))
        self.assertEqual(uploader.parse_response(
            ok + b'Transfer-Encoding: chunked\r\n\r\n1\r\n{\r\n1;x=y\r\n}\r\n0\r\n\r\n', False), (201, b'{}'))
        self.assertIsNone(uploader.parse_response(ok + b'Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n', False))
        self.assertEqual(uploader.parse_response(
            b'HTTP/1.1 100 Continue\r\n\r\n' + ok + b'Content-Length: 0\r\n\r\n', False), (201, b''))
        self.assertIsNone(uploader.parse_response(ok + b'\r\n{}', False))
        self.assertEqual(uploader.parse_response(ok + b'\r\n{}', True), (201, b'{}'))

    def test_broken_responses_are_refused(self):
        for raw, eof in ((b'HTTP/1.1 201 Created\r\nContent-Length: 4\r\n\r\n{}', True),
                         (b'HTTP/1.1 201', True), (b'SSH-2.0\r\n\r\n', False),
                         (b'HTTP/1.1 201 Created\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n{}', False),
                         (b'HTTP/1.1 201 Created\r\nno colon\r\n\r\n', False),
                         (b'HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n', False)):
            with self.subTest(raw=raw), self.assertRaises(uploader.http.client.HTTPException):
                uploader.parse_response(raw, eof)


if __name__ == '__main__':
    unittest.main()
