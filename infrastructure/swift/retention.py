"""S03-07 private Swift expiry boundary. No object bodies are read or logged."""
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import math
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', re.ASCII)
ETAG = re.compile(r'[a-f0-9]{32}', re.ASCII)
MAX_EPOCH = 9_999_999_999
CLOCK_GUARD = 5  # Seconds of permitted client/server skew, not a retention policy.


class RetentionError(Exception):
    """Only fixed, non-sensitive reason codes cross this boundary."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def identifier(value):
    if type(value) is not str or not ID.fullmatch(value):
        raise RetentionError('invalid_identifier')
    return value


def epoch(clock):
    value = clock()
    if type(value) not in (int, float) or not 0 < value < MAX_EPOCH or not math.isfinite(value):
        raise RetentionError('invalid_clock')
    return value


@dataclass(frozen=True)
class Policy:
    seconds: int
    mode: str = 'at'

    def __post_init__(self):
        if type(self.seconds) is not int or not 0 < self.seconds <= 2_147_483_647:
            raise RetentionError('invalid_retention')
        if self.mode not in ('at', 'after'):
            raise RetentionError('invalid_retention')

    @classmethod
    def from_environment(cls, env):
        if env.get('CIRRUS_DATA_MODE') != 'synthetic':
            raise RetentionError('synthetic_only')
        value = env.get('CIRRUS_SYNTHETIC_RETENTION_SECONDS', '')
        if type(value) is not str or not re.fullmatch(r'[1-9][0-9]{0,9}', value):
            raise RetentionError('invalid_retention')
        return cls(int(value), env.get('CIRRUS_SYNTHETIC_EXPIRY_MODE', 'at'))

    def deadline(self, clock):
        value = math.ceil(epoch(clock)) + self.seconds
        if value + 2 * CLOCK_GUARD + 30 > MAX_EPOCH:
            raise RetentionError('invalid_retention')
        return value


@dataclass(frozen=True)
class Ref:
    container: str
    object_id: str
    etag: str

    def __post_init__(self):
        identifier(self.container)
        identifier(self.object_id)
        if (not self.object_id.startswith('synthetic-') or type(self.etag) is not str
                or not ETAG.fullmatch(self.etag)):
            raise RetentionError('synthetic_scope')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPSwiftTransport:
    """TLS-verified Swift HTTP; endpoint/token come from trusted deployment wiring.

    Credentials must already be Keystone project scoped. Redirects are refused,
    including same-origin redirects, so a token cannot follow an object redirect.
    """

    def __init__(self, endpoint, token_provider):
        parts = urlsplit(endpoint)
        if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or not re.fullmatch(r'/v1/AUTH_[A-Za-z0-9_-]+', parts.path)):
            raise RetentionError('invalid_endpoint')
        self._endpoint = endpoint
        self._token_provider = token_provider
        self._opener = build_opener(NoRedirect())

    def request(self, method, container, object_id, headers):
        identifier(container)
        identifier(object_id)
        if method not in ('HEAD', 'POST'):
            raise RetentionError('invalid_method')
        try:
            credential_value = self._token_provider()
            if (type(credential_value) is not str or not credential_value
                    or any(ord(c) < 33 or ord(c) > 126 for c in credential_value)):
                raise RetentionError('swift_unavailable')
            request = Request(f'{self._endpoint}/{container}/{object_id}', method=method,
                              headers=dict(headers, **{'X-Auth-Token': credential_value}),
                              data=b'' if method == 'POST' else None)
            with self._opener.open(request, timeout=5) as response:
                return response.status, dict(response.headers)
        except HTTPError as error:
            try:
                return error.code, dict(error.headers)
            finally:
                error.close()  # Never read or expose an error body.
        except Exception:
            raise RetentionError('swift_unavailable') from None


class SwiftExpiry:
    """Schedule expiry, then verify the stored absolute deadline using HEAD.

    This boundary never issues DELETE: Swift owns expiration. A HEAD 404 proves
    API absence only, including expired data awaiting asynchronous physical reap.
    """

    def __init__(self, transport, *, container, clock=time.time):
        self.container = identifier(container)
        self.transport = transport
        self.clock = clock

    def _request(self, method, ref, headers=None):
        if type(ref) is not Ref or ref.container != self.container:
            raise RetentionError('swift_scope')
        try:
            status, received = self.transport.request(method, ref.container, ref.object_id,
                                                      headers or {})
        except Exception:
            raise RetentionError('swift_unavailable') from None
        if type(status) is not int or status not in ((200, 404) if method == 'HEAD' else (202, 204)):
            raise RetentionError('swift_unavailable')
        if (type(received) is not dict or any(type(key) is not str or type(value) is not str
                                             for key, value in received.items())
                or len({key.lower() for key in received}) != len(received)):
            raise RetentionError('swift_unavailable')
        return status, {key.lower(): value for key, value in received.items()}

    def head(self, ref):
        status, headers = self._request('HEAD', ref, {'X-Newest': 'true'})
        if status == 404:
            return None
        if headers.get('etag', '').strip('"') != ref.etag:
            raise RetentionError('object_mismatch')
        # No untrusted body, object metadata, URL or credentials leave this adapter.
        return headers

    def schedule(self, ref, *, target, mode):
        now = epoch(self.clock)
        if type(target) is not int or not math.ceil(now) < target <= MAX_EPOCH or mode not in ('at', 'after'):
            raise RetentionError('invalid_expiry')
        headers = self.head(ref)
        if headers is None:
            raise RetentionError('object_absent')
        try:
            server_date = parsedate_to_datetime(headers['date'])
            if server_date.tzinfo is None:
                raise ValueError
            server_time = server_date.timestamp()
            if abs(server_time - now) > CLOCK_GUARD:
                raise ValueError
        except (KeyError, ValueError, TypeError, OverflowError):
            raise RetentionError('clock_skew') from None
        if target <= server_time:
            raise RetentionError('invalid_expiry')
        existing = self._delete_at(headers)
        # Recover a POST whose response/DB commit was lost without extending its TTL.
        if existing is not None:
            return self._verified(existing, target, mode)
        if mode == 'at':
            expiry_headers = {'X-Delete-At': str(target)}
        else:
            # Positive integer, rounded up, with a skew guard. Retention is a minimum;
            # the confirmed server deadline, never a locally guessed one, is stored.
            expiry_headers = {'X-Delete-After': str(target - math.floor(now) + CLOCK_GUARD)}
        self._request('POST', ref, expiry_headers)
        checked = self.head(ref)
        if checked is None:
            raise RetentionError('object_absent')
        return self._verified(self._delete_at(checked), target, mode)

    @staticmethod
    def _delete_at(headers):
        value = headers.get('x-delete-at')
        if value is None:
            return None
        if type(value) is not str or not re.fullmatch(r'[1-9][0-9]{0,9}', value):
            raise RetentionError('expiry_mismatch')
        return int(value)

    @staticmethod
    def _verified(actual, target, mode):
        maximum = target if mode == 'at' else target + 2 * CLOCK_GUARD + 30
        if actual is None or not target <= actual <= maximum:
            raise RetentionError('expiry_mismatch')
        return actual
