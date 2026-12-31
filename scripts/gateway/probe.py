"""S03-18 gateway probe: sends traffic through the gateway and judges what came back.

    python3 probe.py ready|routing|distribution|failover|rejoin [--gateway URL]

Runs in a container on the check's private network (scripts/gateway/gateway_check.py starts
it). Each phase prints one JSON object on stdout and exits 0 when it passes, 1 when not:

  ready         the gateway answers /ping and has sent requests to both backends
  routing       each public API prefix reaches a backend through its own rule with the path
                unchanged; unknown, look-alike and internal-only paths get the gateway's 404;
                Recognition answers GET only and the Keystone token path POST and DELETE only,
                with X-Auth-Token and X-Subject-Token passed both ways; body limits (413) and
                the upstream response timeout (504) hold
  distribution  N requests are spread roughly evenly over the two backends
  failover      steady load while one backend is stopped: failures are counted, they stop
                within a bounded window, and every request after it succeeds on the other
  rejoin        once the restarted backend answers its health check, the gateway sends it
                traffic within a bound, and the spread is even again

Standard library only; the judging functions are pure and tested in tests/test_gateway.py.
"""
import argparse
import http.client
import json
import math
import sys
import time
from urllib.parse import urlsplit

MiB = 1024 * 1024
INSTANCES = ('a', 'b')
# Path -> route that must answer it. Exact prefixes and deeper contract paths both count.
ROUTED = {
    '/api/v1/auth': 'auth',
    '/api/v1/auth/me': 'auth',
    '/api/v1/students/students': 'students',
    '/api/v1/students/modules/m-1/rosters/current': 'students',
    '/api/v1/attendance/sessions': 'attendance',
    '/api/v1/attendance/sessions/s-1/photos': 'attendance',
    '/api/v1/notifications/requests': 'notifications',
    # Recognition read API, GET only (ingressroutes.yaml).
    '/api/v1/recognition/jobs': 'recognition',
    '/api/v1/recognition/jobs/j-1': 'recognition',
    '/api/v1/recognition/results/r-1': 'recognition',
    '/api/v1/recognition/jobs/' + 'J' * 64: 'recognition',  # the longest contract Id
    # Teacher UI (S03-24, ingressroutes.yaml): the page and one level of hashed assets.
    '/': 'teacher-web',
    '/index.html': 'teacher-web',
    '/assets/index-AbC_1.js': 'teacher-web',
    '/assets/index-Zz9.css': 'teacher-web',
}
# Paths no rule may match on GET: the gateway itself answers 404 and no backend sees them.
UNROUTED = (
    '/api', '/api/v1', '/api/v1/unknown', '/api/v2/auth/me', '/api/v1/authx',
    '/api/v1/students-admin', '/healthz', '/api/v1/recognition', '/api/v1/recognition/',
    '/api/v1/recognition/jobsx', '/api/v1/recognition/models', '/api/v1/recognition/resultsx',
    # One ID segment in the contract's Id syntax, nothing deeper (ingressroutes.yaml).
    '/api/v1/recognition/jobs/', '/api/v1/recognition/results/', '/api/v1/recognition/jobs/a/b',
    '/api/v1/recognition/results/r-1/x', '/api/v1/recognition/jobs/j-1/', '/api/v1/recognition/jobs/-j',
    '/api/v1/recognition/jobs/j.1', '/api/v1/recognition/jobs/' + 'j' * 65,
    # Keystone: only the token path, and not on GET (validation stays closed).
    '/identity', '/identity/v3', '/identity/v3/auth/tokens', '/identity/v3/auth/tokens/x',
    '/identity/v3/auth/tokensx', '/identity/v3/users', '/identity/v3/projects', '/v3/auth/tokens',
    # Teacher UI: only its files; no MSW worker, no source, no listing, nothing deeper.
    '/mockServiceWorker.js', '/index.htm', '/src/main.tsx', '/.env', '/package.json', '/assets',
    '/assets/', '/assets/a/b.js', '/assets/.hidden', '/assets/-x.js', '/favicon.ico',
)
IDENTITY_PATH = '/identity/v3/auth/tokens'
# (method, path): the right path with a method the gateway must refuse (its 404).
WRONG_METHOD = (
    ('POST', '/api/v1/recognition/jobs'),  # service-only in the contract
    ('DELETE', '/api/v1/recognition/jobs/j-1'),
    ('HEAD', '/api/v1/recognition/jobs/j-1'),
    ('HEAD', IDENTITY_PATH), ('PATCH', IDENTITY_PATH), ('PUT', IDENTITY_PATH), ('OPTIONS', IDENTITY_PATH),
    ('POST', '/'), ('PUT', '/index.html'), ('DELETE', '/assets/index-AbC_1.js'), ('OPTIONS', '/'),
)
API_LIMIT = 1 * MiB
# A 10 MiB photo inside a multipart body of up to 10 MiB + 64 KiB (services/attendance).
PHOTO_LIMIT = 10 * MiB + 64 * 1024
RESPONSE_TIMEOUT = 5.0  # check/dynamic.toml responseHeaderTimeout
DETECTION_S = 2.5  # health check interval 1 s + timeout 0.5 s (check/dynamic.toml) + 1 s margin


class Gateway:
    def __init__(self, url):
        parts = urlsplit(url)
        self.host, self.port = parts.hostname, parts.port or 80
        self.last_headers = {}  # response headers of the last request()

    def request(self, method, path, body=None, timeout=3.0, headers=None):
        """(status, decoded JSON or None, raw text, seconds). Status 0 means no HTTP answer."""
        started = time.monotonic()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        self.last_headers = {}
        try:
            sent = {'Connection': 'close', **(headers or {})}
            if body is not None:
                sent['Content-Type'] = 'application/octet-stream'
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            raw = response.read().decode('utf-8', 'replace')
            status = response.status
            self.last_headers = {name.lower(): value for name, value in response.getheaders()}
        except (OSError, http.client.HTTPException) as error:
            return 0, None, f'{type(error).__name__}: {error}', time.monotonic() - started
        finally:
            conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        return status, data if isinstance(data, dict) else None, raw, time.monotonic() - started

    def announce(self, method, path, size, timeout=10.0):
        """Send only the headers of a `size`-byte body with Expect: 100-continue.

        This is what curl and most HTTP clients do for large uploads. A gateway that refuses
        the body answers at once (413) and closes; sending the body anyway would race that
        close and usually end in a connection reset instead of a readable status.
        """
        started = time.monotonic()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.putrequest(method, path)
            for name, value in (('Content-Type', 'application/octet-stream'), ('Content-Length', str(size)),
                                ('Expect', '100-continue'), ('Connection', 'close')):
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            raw, status = response.read().decode('utf-8', 'replace'), response.status
        except (OSError, http.client.HTTPException) as error:
            return 0, None, f'{type(error).__name__}: {error}', time.monotonic() - started
        finally:
            conn.close()
        return status, None, raw, time.monotonic() - started

    def ping(self):
        conn = http.client.HTTPConnection(self.host, 8082, timeout=2)
        try:
            conn.request('GET', '/ping')
            return conn.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()


def instance_of(status, data):
    return data.get('instance') if status == 200 and data else None


# --- judging (pure) ----------------------------------------------------------------------

def judge_routing(results):
    """results: list of dicts {case, expect, status, data, raw, seconds}; returns problems."""
    problems = []
    for r in results:
        case, expect, status, data = r['case'], r['expect'], r['status'], r['data']
        if expect['status'] != status:
            problems.append(f'{case}: HTTP {status}, expected {expect["status"]} ({r["raw"][:80]!r})')
            continue
        if status == 200:
            if not data or data.get('instance') not in INSTANCES:
                problems.append(f'{case}: 200 without a backend identity')
                continue
            for key in ('route', 'path', 'body_bytes', 'method', 'keystone_headers'):
                if key in expect and data.get(key) != expect[key]:
                    problems.append(f'{case}: {key}={data.get(key)!r}, expected {expect[key]!r}')
            for name, value in expect.get('reply_headers', {}).items():
                got = r.get('reply_headers', {}).get(name.lower())
                if got != value:
                    problems.append(f'{case}: response header {name}={got!r}, expected {value!r}')
        elif data and 'instance' in data:
            problems.append(f'{case}: HTTP {status} came from backend {data["instance"]}, not the gateway')
        low, high = expect.get('seconds', (0, None))
        if r['seconds'] < low or (high is not None and r['seconds'] > high):
            problems.append(f'{case}: answered in {r["seconds"]:.2f} s, expected {low}..{high} s')
    return problems


def judge_distribution(answers, low=0.4, high=0.6):
    """answers: instance per request (None = failed). Each backend must get low..high of them."""
    counts = {name: answers.count(name) for name in INSTANCES}
    failed = sum(1 for a in answers if a not in INSTANCES)
    problems = [f'{failed} of {len(answers)} requests failed'] if failed else []
    for name, count in counts.items():
        share = count / len(answers) if answers else 0
        if not low <= share <= high:
            problems.append(f'backend {name} got {count}/{len(answers)} ({share:.0%}), expected {low:.0%}..{high:.0%}')
    return counts, problems


def failure_budget(records, detection=DETECTION_S, slack=5):
    """Failed requests a correct failover may cost at this load. With no retry, the requests
    that round robin sends to the stopped backend fail until the health check removes it
    (interval 1 s + timeout 0.5 s, plus margin = `detection`): about half the request rate
    times that, plus `slack`. A fixed number would be wrong on a faster or slower machine."""
    if len(records) < 2 or records[-1][0] <= records[0][0]:
        return slack
    rate = (len(records) - 1) / (records[-1][0] - records[0][0])
    return math.ceil(rate / len(INSTANCES) * detection) + slack


def judge_failover(records, stopped='b', window=5.0, max_failures=None, tail_min=100):
    """records: (seconds since start, instance or None) in send order, under steady load.

    The stop is located from the traffic itself (the last answer from the stopped backend),
    so no clock is shared with the host that stopped it. Every failure must fall within
    `window` seconds after that answer, there may be at most `max_failures` (by default the
    failure_budget of this load), and at least `tail_min` requests after the last failure
    must all succeed on the remaining backend.
    """
    if max_failures is None:
        max_failures = failure_budget(records)
    other = next(name for name in INSTANCES if name != stopped)
    served = [t for t, inst in records if inst == stopped]
    summary = {'requests': len(records), 'failures': sum(1 for _, i in records if i is None)}
    if not served:
        return summary, [f'backend {stopped} never answered: it was not in the pool before the stop']
    last_served = served[-1]
    failures = [t for t, inst in records if inst is None]
    early = [t for t in failures if t < last_served]
    last_failure = max(failures, default=last_served)
    tail = [inst for t, inst in records if t > max(last_failure, last_served)]
    summary.update({'max_failures': max_failures, 'last_answer_from_stopped_s': round(last_served, 3),
                    'failover_window_s': round(last_failure - last_served, 3),
                    'after_window': len(tail)})
    problems = []
    if early:
        problems.append(f'{len(early)} failures while both backends were up')
    if last_failure - last_served > window:
        problems.append(f'failures continued {last_failure - last_served:.2f} s after the stop, bound {window} s')
    if len(failures) > max_failures:
        problems.append(f'{len(failures)} failed requests, at most {max_failures} allowed')
    if len(tail) < tail_min:
        # Too few: the stop came late, or every request paid for a dead server (no health check).
        problems.append(f'only {len(tail)} requests after the failover window, need {tail_min}')
    wrong = [inst for inst in tail if inst != other]
    if wrong:
        problems.append(f'{len(wrong)} requests after the window did not succeed on backend {other}')
    return summary, problems


def judge_rejoin(up_at, rejoined, within, failures, before):
    """Times on the probe's clock: `up_at` when the restarted backend first answered its own
    health check directly, `rejoined` when it first answered through the gateway (None: never
    seen). `before`: answers from the other backend first; 0 means the stopped backend never
    left the pool. Returns (latency or None, problems). A missing measurement is a failure,
    never a zero."""
    problems = [] if before else ['the stopped backend answered first: it never left the pool']
    if rejoined is None:
        problems.append('restarted backend got no traffic through the gateway')
        return None, problems
    if up_at is None or up_at > rejoined:
        problems.append('rejoin timing unavailable: the backend answered through the gateway '
                        'before its own health check was seen')
        return None, problems
    latency = rejoined - up_at
    if latency > within:
        problems.append(f'restarted backend rejoined {latency:.2f} s after it was up, bound {within} s')
    if failures:
        problems.append(f'{failures} requests failed while the backend rejoined')
    return latency, problems


# --- phases -------------------------------------------------------------------------------

def phase_ready(gw, args):
    deadline, seen = time.monotonic() + args.timeout, set()
    while time.monotonic() < deadline:
        if gw.ping():
            status, data, _, _ = gw.request('GET', '/api/v1/auth/me')
            seen.add(instance_of(status, data))
            if set(INSTANCES) <= seen:
                return {'seen': sorted(i for i in seen if i)}, []
        time.sleep(0.2)
    return {'seen': sorted(i for i in seen if i)}, [f'gateway not routing to both backends within {args.timeout} s']


def keystone_headers(auth=None, subject=None):
    return {'X-Auth-Token': auth, 'X-Subject-Token': subject}


def routing_cases():
    """(case, method, path, size, expect[, request headers]). A negative size: headers only."""
    cases = [(f'GET {p}', 'GET', p, None, {'status': 200, 'route': r, 'path': p}) for p, r in ROUTED.items()]
    cases += [(f'GET {p}', 'GET', p, None, {'status': 404}) for p in UNROUTED]
    cases += [(f'{m} {p}', m, p, None, {'status': 404}) for m, p in WRONG_METHOD]
    # Keystone token API: sign-in returns the token in X-Subject-Token; revocation sends the
    # caller's token in X-Auth-Token and the one to revoke in X-Subject-Token. Synthetic values.
    caller, revoked = 'probe-caller-1', 'probe-revoked-1'
    cases += [
        ('POST token (sign-in)', 'POST', IDENTITY_PATH, 512,
         {'status': 200, 'route': 'identity', 'method': 'POST', 'path': IDENTITY_PATH, 'body_bytes': 512,
          'keystone_headers': keystone_headers(), 'reply_headers': {'X-Subject-Token': 'issued-by-{instance}'}}),
        ('DELETE token (revoke)', 'DELETE', IDENTITY_PATH, None,
         {'status': 200, 'route': 'identity', 'method': 'DELETE', 'path': IDENTITY_PATH,
          'keystone_headers': keystone_headers(caller, revoked)},
         {'X-Auth-Token': caller, 'X-Subject-Token': revoked}),
        ('POST token 1 MiB + 1 (announced)', 'POST', IDENTITY_PATH, -(API_LIMIT + 1), {'status': 413}),
    ]
    students, photos = '/api/v1/students/students', '/api/v1/attendance/sessions/s-1/photos'
    cases += [
        ('POST students 1 MiB', 'POST', students, API_LIMIT, {'status': 200, 'body_bytes': API_LIMIT}),
        ('POST students 1 MiB + 1 (announced)', 'POST', students, -(API_LIMIT + 1), {'status': 413}),
        ('POST photo 2 MiB', 'POST', photos, 2 * MiB, {'status': 200, 'route': 'attendance', 'body_bytes': 2 * MiB}),
        ('POST photo 10 MiB', 'POST', photos, 10 * MiB, {'status': 200, 'body_bytes': 10 * MiB}),
        ('POST photo 10 MiB + 64 KiB', 'POST', photos, PHOTO_LIMIT, {'status': 200, 'body_bytes': PHOTO_LIMIT}),
        ('POST photo 10 MiB + 64 KiB + 1 (announced)', 'POST', photos, -(PHOTO_LIMIT + 1), {'status': 413}),
        # A slow backend: the gateway gives up at the response header timeout, once (no retry).
        ('GET slow backend', 'GET', '/api/v1/auth/me?sleep=12', None,
         {'status': 504, 'seconds': (RESPONSE_TIMEOUT - 0.5, RESPONSE_TIMEOUT + 2)}),
    ]
    return cases  # A negative size: send only the headers, with Expect: 100-continue.


def phase_routing(gw, args):
    results = []
    for case, method, path, size, expect, *sent in routing_cases():
        reply = {}
        if size is not None and size < 0:
            status, data, raw, seconds = gw.announce(method, path, -size)
        else:
            body = b'\0' * size if size is not None else None
            status, data, raw, seconds = gw.request(method, path, body=body, timeout=20,
                                                    headers=sent[0] if sent else None)
            reply = gw.last_headers
        if 'reply_headers' in expect and data:
            # The value names the backend that answered: fill it in before judging.
            expect = dict(expect, reply_headers={k: v.format(instance=data.get('instance'))
                                                 for k, v in expect['reply_headers'].items()})
        results.append({'case': case, 'expect': expect, 'status': status, 'data': data, 'raw': raw,
                        'seconds': seconds, 'reply_headers': reply})
    slow = next(r['seconds'] for r in results if r['case'] == 'GET slow backend')
    return {'cases': len(results), 'slow_backend_504_after_s': round(slow, 2)}, judge_routing(results)


def phase_distribution(gw, args):
    answers = [instance_of(*gw.request('GET', '/api/v1/students/modules')[:2]) for _ in range(args.requests)]
    counts, problems = judge_distribution(answers)
    return {'requests': args.requests, 'counts': counts}, problems


def phase_failover(gw, args):
    print('LOAD started', file=sys.stderr, flush=True)
    start, records = time.monotonic(), []
    while time.monotonic() - start < args.duration:
        sent = time.monotonic() - start
        status, data, _, _ = gw.request('GET', '/api/v1/attendance/sessions', timeout=3)
        records.append((sent, instance_of(status, data)))
        time.sleep(args.interval)
    return judge_failover(records, window=args.window, max_failures=args.max_failures)


def backend_up(name):
    """True if the backend answers its health check directly, bypassing the gateway."""
    status, _, _, _ = Gateway(f'http://backend-{name}:8080').request('GET', '/healthz', timeout=0.5)
    return status == 200


def phase_rejoin(gw, args):
    """Started under load before the backend is restarted. The probe sees the backend come up
    on its own health check and through the gateway, on one clock: the gap between the two is
    the rejoin time, without the time Docker takes to start the container."""
    print('LOAD started', file=sys.stderr, flush=True)
    start, failures, before, up_at, rejoined = time.monotonic(), 0, 0, None, None
    while time.monotonic() - start < args.wait:
        if up_at is None and backend_up('b'):
            up_at = time.monotonic()
        status, data, _, _ = gw.request('GET', '/api/v1/notifications/requests', timeout=3)
        answer = instance_of(status, data)
        failures += answer is None
        if answer == 'b':
            rejoined = time.monotonic()
            break
        before += answer == 'a'
        time.sleep(0.05)
    latency, problems = judge_rejoin(up_at, rejoined, args.within, failures, before)
    summary = {'rejoin_after_up_s': round(latency, 3) if latency is not None else None,
               'answers_from_a_before': before}
    if not problems:
        more, problems = phase_distribution(gw, args)
        summary.update(more)
    return summary, problems


PHASES = {'ready': phase_ready, 'routing': phase_routing, 'distribution': phase_distribution,
          'failover': phase_failover, 'rejoin': phase_rejoin}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('phase', choices=sorted(PHASES))
    parser.add_argument('--gateway', default='http://gateway:8000')
    parser.add_argument('--timeout', type=float, default=60.0, help='ready: seconds to wait')
    parser.add_argument('--requests', type=int, default=200, help='distribution/rejoin: requests to count')
    parser.add_argument('--duration', type=float, default=18.0, help='failover: seconds of load')
    parser.add_argument('--interval', type=float, default=0.02, help='failover: pause between requests')
    parser.add_argument('--window', type=float, default=5.0, help='failover: bound on the failure window')
    parser.add_argument('--max-failures', type=int, default=None,
                        help='failover: failed requests allowed (default: from the measured load)')
    parser.add_argument('--within', type=float, default=3.0,
                        help='rejoin: seconds from backend up to first answer through the gateway')
    parser.add_argument('--wait', type=float, default=60.0, help='rejoin: seconds to wait in all')
    args = parser.parse_args(argv)
    summary, problems = PHASES[args.phase](Gateway(args.gateway), args)
    print(json.dumps({'phase': args.phase, 'ok': not problems, 'problems': problems, **summary},
                     sort_keys=True), flush=True)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
