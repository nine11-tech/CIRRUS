"""S03-24 burst uploader: send an authorized, bounded burst of synthetic photos. Python 3.12+, stdlib.

    python3 -B scripts/kubernetes/burst_upload.py synthesize --out-dir .local/s03-24/photos \
        --count 36 [--width 640 --height 480]

    python3 -B scripts/kubernetes/burst_upload.py upload --base-url 'https://<floating IP>' \
        --sessions S1,S2 --photos 36 --rate 60 --photo-dir .local/s03-24/photos \
        --auth-file .local/s03-24/teacher.token --uploads .local/s03-24/uploads.json \
        --deadline 2027-01-03T19:10:00Z [--ca-file CA.pem] [--run-id ID] [--retries 2] \
        [--retry-wait 2] [--request-timeout 30] [--parallel 1]

--base-url is the gateway by its floating IP: the gateway CA is IP-only (S03-17), so a host name
fails verification. Pass that CA as --ca-file.

`synthesize` writes faceless PNGs (diagonal stripes from a SHA-256 of the file name; no person).
`upload` only sends files that are byte-for-byte what `synthesize` makes for that name, so no
other image (and no student photograph) can be sent by mistake.

`upload` sends exactly --photos uploads to POST /api/v1/attendance/sessions/{session_id}/photos,
round-robin over --sessions and over the files. Each upload n has a stable Idempotency-Key and
X-Correlation-ID, burst-<run>-<n>, and the same bytes on every attempt, so a retry after a
network error recovers the original photo instead of storing a second one
(contracts/http/v1/attendance.openapi.json).

With --parallel 1 (the default) it sends one at a time: an upload starts no sooner than 60/--rate
seconds after the previous 201 arrived, so the acknowledgements are never faster than the rate.
One client then cannot go faster than one request round trip, whatever --rate allows. With
--parallel N (at most 4), up to N uploads are in flight at once. Upload 1 goes alone, and upload
n starts no sooner than the first 201 plus (n - 1) * 60/--rate seconds, and no sooner than
60/--rate after the previous start: starts are never faster than one per 60/--rate, even after
a slow reply. Every later 201 arrives
after its start, so the acknowledgements from first to last still span at least
(count - 1) * 60/--rate seconds: the acknowledged rate the collector checks never exceeds --rate.
After the first error no upload starts; those already in flight finish, and their 201s are kept.

Nothing is sent at or after --deadline (UTC; the collector prints it with START UPLOADS): no
upload or retry starts once it is reached, or with less than MIN_REQUEST (0.25 s) left (it
is then not sent: no connection is opened), and no request runs past it. Each attempt gets one
absolute limit on the monotonic clock, the deadline or --request-timeout from its start,
whichever is sooner, and the transport holds it as a total wall-clock bound across the name
lookup, connect, TLS handshake, send, response headers and body: before every socket step the
timeout is set to the time left, and the body is read in small chunks with the limit checked
between them, so a slow or trickling peer cannot stretch a request past it. At the deadline
the connection is closed, the photo is not recorded, and the file stays incomplete. The run is
refused up front if the paced plan cannot fit before the deadline.

It writes --uploads, the file scripts/kubernetes/burst_collect.py reads:
{"uploads": [{"photo_id", "session_id", "at"}, ...]}, one row per 201, photo_id and session_id
from the response body, "at" the UTC time the response arrived. The file is rewritten after
every 201, so it lists every 201 received even if the run stops early, with "complete": false.
Only a run that got every planned 201, with no error and before the deadline, writes it a
last time with "complete": true and "completed_at". That is the completion signal: the
collector does not settle before it sees it, and refuses a file without it.

Any status other than 201 stops the run. A network error, including an attempt that ran past
--request-timeout, is retried with the same key up to --retries times, then stops the run.
So does reaching --deadline. Each one is reported and
the exit is 1, also when a retry recovered. Exit 0 = exactly --photos 201s, no error, file
marked complete; 1 = an upload failed or the deadline was reached; 2 = bad arguments or
inputs (nothing was sent).

The teacher's Keystone token is read from --auth-file and is sent only in the Authorization
header. It is never printed, logged or written. Plain http is allowed only to a loopback host
(e.g. kubectl port-forward); anything else needs https, verified against --ca-file or the
system CAs.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import struct
import sys
import threading
import time
from urllib.parse import quote, urlsplit
import zlib

# contracts/common/v1.json Id.
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
RUN_ID = re.compile(r'[a-z0-9]{1,32}')
# services/auth/policy.py: one Bearer credential, header at most 8192 characters.
CREDENTIAL = re.compile(r'[A-Za-z0-9._~+/\-]+=*')
MAX_AUTHORIZATION = 8192
API = '/api/v1/attendance/sessions/{}/photos'
MAX_PHOTOS = 1000
MAX_RATE = 600
# Uploads in flight at once with --parallel. Each holds one photo and one connection.
MAX_PARALLEL = 4
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_SIDE = 4096
PHOTO_NAME = re.compile(r'synthetic-(\d{5})\.png')
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
# The transport: bytes per send and per read, and the most response it will hold.
SEND_CHUNK = 65536
READ_CHUNK = 4096
MAX_RESPONSE = 65536
# No request starts with less than this left before --deadline: it could not finish anyway.
MIN_REQUEST = 0.25
# Response framing (RFC 9112), strict: an unsigned hex chunk-size of at most 8 digits, a decimal
# Content-Length of at most 10 digits, and at most MAX_INTERIM 1xx responses before the final one.
CHUNK_SIZE = re.compile(rb'[0-9A-Fa-f]{1,8}')
CONTENT_LENGTH = re.compile(r'[0-9]{1,10}')
MAX_INTERIM = 4


class InputError(ValueError):
    """Bad arguments or inputs: exit 2, nothing sent."""


# ------------------------------------------------------------------ synthetic photos

def synthetic_png(name, width, height):
    """A faceless PNG: diagonal grey stripes from SHA-256(name). Deterministic for its inputs."""
    shade = sha256(name.encode('utf-8')).digest()
    cycle = bytes(v for v in shade for _ in range(3))  # pixel k of the cycle is grey shade[k]
    span = width * 3
    reps = span // len(cycle) + 2
    rows = []
    for y in range(height):
        start = (y % len(shade)) * 3
        rows.append(b'\x00' + (cycle[start:] + cycle * reps)[:span])

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (PNG_SIGNATURE + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(b''.join(rows), 9))
            + chunk(b'IEND', b''))


def side(value, where):
    if not 16 <= value <= MAX_SIDE:
        raise InputError(f'{where} must be 16..{MAX_SIDE}')
    return value


def synthesize(out_dir, count, width, height):
    side(width, '--width'), side(height, '--height')
    if not 1 <= count <= MAX_PHOTOS:
        raise InputError(f'--count must be 1..{MAX_PHOTOS}')
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise InputError(f'{out} is not empty')
    for n in range(1, count + 1):
        name = f'synthetic-{n:05d}.png'
        (out / name).write_bytes(synthetic_png(name, width, height))
    return count


def load_photos(photo_dir):
    """[(name, bytes)] of the folder, each verified to be exactly what synthesize makes."""
    folder = Path(photo_dir)
    if not folder.is_dir():
        raise InputError(f'--photo-dir {folder} is not a folder')
    photos = []
    for path in sorted(folder.iterdir()):
        if not PHOTO_NAME.fullmatch(path.name) or not path.is_file():
            raise InputError(f'{path.name}: not a synthetic photo from "synthesize"; remove it')
        data = path.read_bytes()
        if len(data) > MAX_PHOTO_BYTES or len(data) < 33 or data[:8] != PNG_SIGNATURE:
            raise InputError(f'{path.name}: not a synthetic photo from "synthesize"')
        width, height = struct.unpack('>II', data[16:24])
        if (not 16 <= width <= MAX_SIDE or not 16 <= height <= MAX_SIDE
                or data != synthetic_png(path.name, width, height)):
            raise InputError(f'{path.name}: not a synthetic photo from "synthesize"')
        photos.append((path.name, data))
    if not photos:
        raise InputError(f'--photo-dir {folder} has no synthetic photos')
    return photos


# ------------------------------------------------------------------ plan and transport

def read_credential(path):
    """The token from --auth-file. Errors never quote the file's content."""
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise InputError(f'--auth-file cannot be read ({error.strerror})') from None
    try:
        value = raw.decode('ascii').strip()
    except UnicodeDecodeError:
        raise InputError('--auth-file does not hold one token') from None
    if not CREDENTIAL.fullmatch(value) or len('Bearer ' + value) > MAX_AUTHORIZATION:
        raise InputError('--auth-file does not hold one token')
    try:
        if os.stat(path).st_mode & 0o077:
            print('warning: --auth-file is readable by other users; chmod 600 it', file=sys.stderr)
    except OSError:
        pass
    return value


def target(base_url, ca_file):
    """(scheme, host, port, prefix, ssl context) for --base-url."""
    parts = urlsplit(base_url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise InputError('--base-url must be http(s)://host[:port][/prefix] with no user info')
    if parts.query or parts.fragment:
        raise InputError('--base-url must have no query or fragment')
    try:
        port = parts.port
    except ValueError:
        raise InputError('--base-url has a bad port') from None
    host = parts.hostname
    if parts.scheme == 'http':
        try:
            loopback = host == 'localhost' or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise InputError('plain http is allowed only to a loopback host; use https')
        if ca_file:
            raise InputError('--ca-file needs an https --base-url')
        context = None
    else:
        try:
            context = ssl.create_default_context(cafile=ca_file or None)
        except (OSError, ssl.SSLError) as error:
            raise InputError(f'--ca-file cannot be used ({error})') from None
    return parts.scheme, host, port, parts.path.rstrip('/'), context


class Clock:
    """Wall time for "at", a monotonic clock for spacing. Tests inject a fake one."""
    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)

    @staticmethod
    def now():
        return datetime.now(timezone.utc)


def utc(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def multipart(photo, name, correlation):
    boundary = 'cirrus-burst-' + secrets.token_hex(12)
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            'Content-Type: image/png\r\n\r\n').encode('ascii') + photo + (
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="correlation_id"\r\n'
            f'Content-Type: text/plain\r\n\r\n{correlation}\r\n--{boundary}--\r\n').encode('ascii')
    return f'multipart/form-data; boundary={boundary}', body


class Overdue(TimeoutError):
    """An exchange reached its time limit and its connection was closed part-way."""


def resolve(host, port, left):
    """getaddrinfo cannot take a timeout, so it runs in a thread that is waited for at most
    left() seconds; a lookup still running then is abandoned (its thread is a daemon)."""
    result = {}

    def lookup():
        try:
            result['addresses'] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            result['error'] = error
    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(left())
    if thread.is_alive():
        raise Overdue(f'time limit reached resolving {host}')
    if 'error' in result:
        raise result['error']
    return result['addresses']


def framing_error(message):
    """Malformed framing is a protocol error: http.client.HTTPException, so it is handled like
    any other network error (reported, nothing recorded, retried with the same key)."""
    return http.client.HTTPException(f'malformed response: {message}')


def dechunk(data):
    """The body of a complete chunked message (RFC 9112 7.1), or None while more is needed.
    chunk = chunk-size [ BWS ";" chunk-ext ] CRLF chunk-data CRLF; last-chunk = 1*"0" ...; then
    trailer field lines and an empty line. Anything else is refused. Every pass of each loop moves
    `pos` forward, so the parse ends whatever the bytes are."""
    out, pos = bytearray(), 0
    while True:
        eol = data.find(b'\r\n', pos)
        if eol < 0:
            return None
        line = bytes(data[pos:eol])
        size_text, semicolon, _ext = line.partition(b';')
        if semicolon:
            size_text = size_text.rstrip(b' \t')
        if not CHUNK_SIZE.fullmatch(size_text):
            raise framing_error('bad chunk size')
        size = int(size_text, 16)
        if size > MAX_RESPONSE:
            raise framing_error('chunk larger than the response limit')
        start = eol + 2
        if size == 0:  # the trailer section: field lines, then an empty line
            while True:
                eol = data.find(b'\r\n', start)
                if eol < 0:
                    return None
                if eol == start:
                    return bytes(out)
                if b':' not in data[start:eol]:
                    raise framing_error('bad trailer field')
                start = eol + 2
        if len(data) < start + size + 2:
            return None
        if data[start + size:start + size + 2] != b'\r\n':
            raise framing_error('chunk data not ended by CRLF')
        out += data[start:start + size]
        if start + size + 2 <= pos:
            raise framing_error('chunk parse did not advance')
        pos = start + size + 2


def parse_response(raw, eof):
    """(status, body) once `raw` holds a whole HTTP/1.x response, None while more is needed.
    At most MAX_INTERIM 1xx responses may come first. The body is framed by Transfer-Encoding:
    chunked, a Content-Length, or the connection close; malformed framing is refused."""
    for _interim in range(MAX_INTERIM + 1):
        end = raw.find(b'\r\n\r\n')
        if end < 0:
            if eof:
                raise http.client.HTTPException('connection closed before the response headers')
            return None
        lines = bytes(raw[:end]).decode('iso-8859-1').split('\r\n')
        match = re.fullmatch(r'HTTP/1\.[01] (\d{3})(?: .*)?', lines[0])
        if not match:
            raise http.client.HTTPException('not an HTTP/1.x response')
        status, fields = int(match[1]), {}
        for line in lines[1:]:
            name, colon, value = line.partition(':')
            if not colon:
                raise http.client.HTTPException('bad response header')
            fields.setdefault(name.strip().lower(), []).append(value.strip())
        raw = raw[end + 4:]
        if status == 101:
            raise framing_error('unexpected 101 Switching Protocols')
        if not 100 <= status < 200:  # not an interim response: this is the final one
            break
    else:
        raise framing_error(f'more than {MAX_INTERIM} interim (1xx) responses')
    rest = raw
    codings = [c.strip().lower() for v in fields.get('transfer-encoding', ()) for c in v.split(',')]
    lengths = [n.strip() for v in fields.get('content-length', ()) for n in v.split(',')]
    if codings and lengths:
        raise framing_error('both Transfer-Encoding and Content-Length')
    if codings:
        if codings != ['chunked']:
            raise framing_error('unsupported Transfer-Encoding')
        body = dechunk(rest)
    elif lengths:
        if not all(CONTENT_LENGTH.fullmatch(n) for n in lengths):
            raise framing_error('bad Content-Length')
        if len(set(int(n) for n in lengths)) != 1:
            raise framing_error('conflicting Content-Length values')
        length = int(lengths[0])
        if length > MAX_RESPONSE:
            raise framing_error('Content-Length over the response limit')
        body = bytes(rest[:length]) if len(rest) >= length else None
    else:
        body = bytes(rest) if eof else None
    if body is None and eof:
        raise http.client.HTTPException('connection closed before the end of the response')
    return None if body is None else (status, body)


def exchange(scheme, host, port, context, request, limit, monotonic=time.monotonic):
    """Send one request (bytes) and read its response, never past `limit`: an absolute
    time.monotonic() value, fixed once for the whole exchange. Before every blocking step (the
    name lookup, each connect, the TLS handshake, each send, each read) the socket timeout is set
    to the time left before `limit`, and `limit` is checked again between steps, so neither a slow
    connect nor a peer that trickles header or body bytes can keep the exchange past it. Reads
    are at most READ_CHUNK bytes; a response over MAX_RESPONSE bytes is refused. At the limit the
    connection is closed and Overdue raised. Returns (status, body bytes)."""
    def left():
        rest = limit - monotonic()
        if rest <= 0:
            raise Overdue('time limit reached; connection closed')
        return rest
    sock = None
    try:
        for family, kind, proto, _name, address in resolve(host, port, left):
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(left())
                sock.connect(address)
                break
            except OSError:
                sock.close()
                sock = None
                if monotonic() >= limit:
                    raise
        if sock is None:
            raise ConnectionError(f'cannot connect to {host}:{port}')
        if context is not None:
            sock = context.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)
            sock.settimeout(left())
            sock.do_handshake()
        view = memoryview(request)
        while view:
            sock.settimeout(left())
            view = view[sock.send(view[:SEND_CHUNK]):]
        raw = bytearray()
        while True:
            sock.settimeout(left())
            data = sock.recv(READ_CHUNK)
            raw += data
            if len(raw) > MAX_RESPONSE:
                raise http.client.HTTPException(f'response over {MAX_RESPONSE} bytes')
            done = parse_response(raw, eof=not data)
            if done:
                return done
    except TimeoutError:
        if monotonic() >= limit:
            raise Overdue('time limit reached; connection closed') from None
        raise
    finally:
        if sock is not None:
            sock.close()


class Uploader:
    def __init__(self, *, base_url, sessions, photos, rate, files, credential, out, run_id,
                 deadline, ca_file='', retries=2, retry_wait=2.0, request_timeout=30.0,
                 parallel=1, clock=Clock, stdout=sys.stdout):
        self.scheme, self.host, self.port, self.prefix, self.context = target(base_url, ca_file)
        self.sessions, self.photos, self.rate, self.files = sessions, photos, rate, files
        self.deadline, self.parallel = deadline, parallel
        self.credential, self.out, self.run_id = credential, Path(out), run_id
        self.retries, self.retry_wait, self.request_timeout = retries, retry_wait, request_timeout
        self.clock, self.stdout = clock, stdout
        self.rows, self.errors = [], []
        # Guards rows, errors and the --uploads file when --parallel sends several at once.
        self.lock = threading.Lock()

    def say(self, message):
        print(message, file=self.stdout, flush=True)

    def fail(self, message, suffix=''):
        with self.lock:
            self.errors.append(message)
        self.say(message + suffix)

    def write(self, completed_at=None):
        """Rewrite --uploads atomically. "complete" is true only in the final write of a run that
        received every planned 201 with no error and before the deadline."""
        body = {'uploads': self.rows, 'complete': completed_at is not None}
        if completed_at is not None:
            body['completed_at'] = utc(completed_at)
        tmp = self.out.with_name(self.out.name + '.tmp')
        tmp.write_text(json.dumps(body, indent=2) + '\n', encoding='utf-8')
        os.replace(tmp, self.out)

    def remaining(self):
        """Seconds left before --deadline (wall clock, as the collector's plan window)."""
        return (self.deadline - self.clock.now()).total_seconds()

    def past_deadline(self, label, wait):
        """True (and an error recorded) when waiting `wait` seconds would pass the deadline."""
        if self.remaining() - wait > 0:
            return False
        self.fail(f'{label}: deadline {utc(self.deadline)} reached; not sent', '; stopping')
        return True

    def send(self, session, content_type, body, key, limit):
        """(status, parsed JSON or None), never past `limit` (time.monotonic()). Raises Overdue at
        the limit, OSError or HTTPException on another network error."""
        port = self.port or (443 if self.scheme == 'https' else 80)
        authority = f'[{self.host}]' if ':' in self.host else self.host
        if self.port:
            authority += f':{self.port}'
        head = ''.join(f'{name}: {value}\r\n' for name, value in (
            ('Host', authority), ('Authorization', 'Bearer ' + self.credential),
            ('Content-Type', content_type), ('Content-Length', str(len(body))),
            ('X-Correlation-ID', key), ('Idempotency-Key', key), ('Accept', 'application/json'),
            ('Accept-Encoding', 'identity'), ('Connection', 'close')))
        path = self.prefix + API.format(quote(session, safe=''))
        request = f'POST {path} HTTP/1.1\r\n{head}\r\n'.encode('ascii') + body
        status, raw = exchange(self.scheme, self.host, port, self.context, request, limit)
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        return status, payload

    def upload_one(self, n):
        """Upload n (1-based). True when its 201 was recorded."""
        session = self.sessions[(n - 1) % len(self.sessions)]
        name, photo = self.files[(n - 1) % len(self.files)]
        key = f'burst-{self.run_id}-{n:05d}'
        content_type, body = multipart(photo, name, key)
        label = f'upload {n}/{self.photos} session {session}'
        for attempt in range(self.retries + 1):
            if attempt:
                if self.past_deadline(label, self.retry_wait + MIN_REQUEST):
                    return False
                self.clock.sleep(self.retry_wait)
            elif self.past_deadline(label, MIN_REQUEST):
                return False
            # One absolute limit for the whole attempt: the deadline or --request-timeout, whichever
            # comes first. The transport holds it across connect, TLS, send, headers and body.
            budget = min(self.request_timeout, self.remaining())
            limit = time.monotonic() + budget
            try:
                status, payload = self.send(session, content_type, body, key, limit)
            except (OSError, http.client.HTTPException) as error:
                if isinstance(error, Overdue) and budget < self.request_timeout:
                    # Cut short by the deadline: closed, not recorded, the file stays incomplete.
                    # The server may still have stored it; the collector then sees it published
                    # but not acknowledged, and the check fails.
                    self.fail(f'{label}: deadline {utc(self.deadline)} reached during '
                              f'attempt {attempt + 1}; connection closed, not recorded', '; stopping')
                    return False
                self.fail(f'{label}: network error on attempt {attempt + 1} '
                          f'({type(error).__name__}: {str(error)[:200]})',
                          '; retrying with the same Idempotency-Key' if attempt < self.retries
                          else '; giving up')
                continue
            arrived = self.clock.now()
            if status != 201:
                code = payload.get('code') if isinstance(payload, dict) else None
                self.fail(f'{label}: HTTP {status}' + (f' {code}' if isinstance(code, str)
                                                       and ID.fullmatch(code) else ''), '; stopping')
                return False
            photo_id = payload.get('photo_id') if isinstance(payload, dict) else None
            if (not isinstance(photo_id, str) or not ID.fullmatch(photo_id)
                    or payload.get('session_id') != session):
                self.fail(f'{label}: 201 without a valid photo_id for this session', '; stopping')
                return False
            # Check, record and rewrite --uploads as one step: with --parallel another upload's
            # 201 may arrive at the same moment.
            with self.lock:
                repeat = any(row['photo_id'] == photo_id for row in self.rows)
                if not repeat:
                    self.rows.append({'photo_id': photo_id, 'session_id': session, 'at': utc(arrived)})
                    try:
                        self.write()
                        unwritten = None
                    except OSError as error:
                        unwritten = error.strerror
            if repeat:
                self.fail(f'{label}: 201 repeats photo {photo_id} of an earlier upload', '; stopping')
                return False
            if unwritten is not None:
                self.fail(f'{label}: 201 photo {photo_id} at {utc(arrived)}, but {self.out} '
                          f'could not be written ({unwritten}); stopping')
                return False
            self.say(f'{label}: 201 photo {photo_id} at {utc(arrived)}')
            if arrived > self.deadline:
                self.fail(f'{label}: 201 arrived after the deadline {utc(self.deadline)}',
                          '; recorded, stopping')
                return False
            return True
        return False

    def run_parallel(self, interval):
        """Up to --parallel uploads in flight. Upload 1 goes alone; upload n (n >= 2) starts no
        sooner than the first 201 plus (n - 1) * 60 / --rate, and no sooner than 60 / --rate after
        the previous start, so a slow reply is never followed by a catch-up burst: starts are
        never faster than one per 60 / --rate. Every later 201 then arrives at or
        after its start, so over the acknowledgements the collector checks, first to last span at
        least (count - 1) * 60 / --rate: the acknowledged rate never exceeds --rate. After an error
        no new upload starts; those already in flight finish and their 201s are recorded."""
        if not self.upload_one(1):
            return
        first_ack = last_start = self.clock.monotonic()
        stopped = threading.Event()
        slots = threading.Semaphore(self.parallel)
        workers = []

        def work(n):
            try:
                if not stopped.is_set() and not self.upload_one(n):
                    stopped.set()
            except BaseException as error:   # a bug must stop the run, not hang it
                self.fail(f'upload {n}/{self.photos}: {type(error).__name__} in the uploader')
                stopped.set()
            finally:
                slots.release()

        for n in range(2, self.photos + 1):
            slots.acquire()
            if stopped.is_set():
                slots.release()
                break
            # Never sooner than one interval after the previous start either, so a slow reply
            # cannot build a backlog that is then sent as a catch-up burst.
            wait = max(0.0, max(first_ack + (n - 1) * interval, last_start + interval)
                       - self.clock.monotonic())
            if self.past_deadline(f'upload {n}/{self.photos}', wait):
                slots.release()
                break
            if wait:
                self.clock.sleep(wait)
            if stopped.is_set():
                slots.release()
                break
            last_start = self.clock.monotonic()
            worker = threading.Thread(target=work, args=(n,), daemon=True)
            workers.append(worker)
            worker.start()
        for worker in workers:
            worker.join()

    def run(self):
        interval = 60 / self.rate
        self.say(f'run {self.run_id}: {self.photos} upload(s) into {len(self.sessions)} session(s), '
                 f'at most {self.rate}/min, {self.parallel} at a time, '
                 f'from {len(self.files)} synthetic photo(s)')
        try:
            self.write()
        except OSError as error:
            self.say(f'FAIL: {self.out} cannot be written ({error.strerror}); nothing sent')
            return 1
        if self.parallel == 1:
            last_ack = None
            for n in range(1, self.photos + 1):
                if last_ack is not None:
                    wait = max(0.0, last_ack + interval - self.clock.monotonic())
                    if self.past_deadline(f'upload {n}/{self.photos}', wait):
                        break
                    if wait:
                        self.clock.sleep(wait)
                if not self.upload_one(n):
                    break
                last_ack = self.clock.monotonic()
        else:
            self.run_parallel(interval)
        self.say(f'{len(self.rows)} of {self.photos} upload(s) acknowledged with 201; '
                 f'{self.out} lists them')
        if self.errors or len(self.rows) != self.photos:
            self.say(f'FAIL: {len(self.errors)} error(s); see above. {self.out} is not marked complete')
            return 1
        # The completion signal the collector waits for: written once, after the last 201.
        completed_at = self.clock.now()
        try:
            self.write(completed_at)
        except OSError as error:
            self.say(f'FAIL: {self.out} could not be marked complete ({error.strerror})')
            return 1
        self.say(f'complete at {utc(completed_at)}: {self.out} is marked complete')
        return 0


# ------------------------------------------------------------------ command line

def parse_deadline(value, now, photos, rate):
    """--deadline as an aware UTC time. It must be ahead, at most a day away, and leave room for
    the paced plan: the last upload starts (photos - 1) * 60 / rate seconds after the first."""
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value):
        raise InputError('--deadline must be a UTC time like 2027-01-03T19:10:00Z')
    try:
        deadline = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        raise InputError('--deadline must be a UTC time like 2027-01-03T19:10:00Z') from None
    left = (deadline - now).total_seconds()
    if left <= 0 or left > 86400:
        raise InputError('--deadline must be in the future and at most 24 h away')
    if (photos - 1) * 60 / rate >= left:
        raise InputError(f'{photos} uploads at {rate}/min cannot finish before --deadline')
    return deadline


def session_list(value):
    sessions = [s for s in value.split(',')]
    if not sessions or any(not ID.fullmatch(s) for s in sessions) or len(set(sessions)) != len(sessions):
        raise InputError('--sessions must be distinct contract IDs, comma-separated')
    return sessions


def parser():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('synthesize', help='write faceless synthetic PNGs into an empty folder')
    s.add_argument('--out-dir', required=True)
    s.add_argument('--count', type=int, required=True)
    s.add_argument('--width', type=int, default=640)
    s.add_argument('--height', type=int, default=480)
    u = sub.add_parser('upload', help='send the burst through the Attendance API')
    u.add_argument('--base-url', required=True)
    u.add_argument('--sessions', required=True, help='burst session IDs, comma-separated')
    u.add_argument('--photos', type=int, required=True, help='exact number of uploads')
    u.add_argument('--rate', type=int, required=True, help='maximum uploads per minute')
    u.add_argument('--photo-dir', required=True, help='folder written by "synthesize"')
    u.add_argument('--uploads', required=True, help='out file for burst_collect.py --uploads')
    u.add_argument('--auth-file', required=True, help="file holding the teacher's Keystone token")
    u.add_argument('--ca-file', default='')
    u.add_argument('--run-id', default='', help='reuse to replay a run with the same keys')
    u.add_argument('--retries', type=int, default=2)
    u.add_argument('--retry-wait', type=float, default=2.0)
    u.add_argument('--request-timeout', type=float, default=30.0,
                   help='total seconds one attempt may take, connect to last body byte')
    u.add_argument('--parallel', type=int, default=1,
                   help=f'uploads in flight at once, 1..{MAX_PARALLEL} (the total stays within --rate)')
    u.add_argument('--deadline', required=True,
                   help='UTC time no upload may pass, e.g. 2027-01-03T19:10:00Z (the collector prints it)')
    return p


def main(argv=None, clock=Clock, stdout=sys.stdout):
    args = parser().parse_args(argv)
    try:
        if args.command == 'synthesize':
            count = synthesize(args.out_dir, args.count, args.width, args.height)
            print(f'wrote {count} synthetic photo(s) to {args.out_dir}', file=stdout)
            return 0
        if not 1 <= args.photos <= MAX_PHOTOS:
            raise InputError(f'--photos must be 1..{MAX_PHOTOS}')
        if not 1 <= args.rate <= MAX_RATE:
            raise InputError(f'--rate must be 1..{MAX_RATE} per minute')
        if not 0 <= args.retries <= 5 or not 0 <= args.retry_wait <= 60:
            raise InputError('--retries must be 0..5 and --retry-wait 0..60 seconds')
        if not 0 < args.request_timeout <= 300:
            raise InputError('--request-timeout must be 0..300 seconds')
        if not 1 <= args.parallel <= MAX_PARALLEL:
            raise InputError(f'--parallel must be 1..{MAX_PARALLEL}')
        deadline = parse_deadline(args.deadline, clock.now(), args.photos, args.rate)
        run_id = args.run_id or secrets.token_hex(8)
        if not RUN_ID.fullmatch(run_id):
            raise InputError('--run-id must be 1-32 lowercase letters or digits')
        sessions = session_list(args.sessions)
        if Path(args.uploads).exists():
            raise InputError(f'--uploads {args.uploads} exists; keep it and pick a new file')
        if not Path(args.uploads).resolve().parent.is_dir():
            raise InputError(f'--uploads {args.uploads}: its folder does not exist')
        files = load_photos(args.photo_dir)
        credential = read_credential(args.auth_file)
        uploader = Uploader(base_url=args.base_url, sessions=sessions, photos=args.photos,
                            rate=args.rate, files=files, credential=credential, out=args.uploads,
                            run_id=run_id, deadline=deadline, ca_file=args.ca_file,
                            retries=args.retries, retry_wait=args.retry_wait,
                            request_timeout=args.request_timeout, parallel=args.parallel,
                            clock=clock, stdout=stdout)
    except InputError as error:
        print(f'error: {error}', file=sys.stderr)
        return 2
    return uploader.run()


if __name__ == '__main__':
    sys.exit(main())
