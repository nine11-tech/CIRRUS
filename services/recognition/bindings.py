"""Trusted Attendance REST binding; never inspect its database directly."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from scripts.checks import contracts
from services.auth.http import valid_id
from services.auth.keystone import IdentityUnavailable
from .api import APIError


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class AttendanceBindings:
    def __init__(self, base_url, *, cafile, bearer_source, opener=None):
        parts = urllib.parse.urlsplit(base_url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.path.rstrip('/') != '/api/v1/attendance'):
            raise ValueError('Verified Attendance HTTPS base URL required')
        self.base_url, self.bearer_source = base_url.rstrip('/'), bearer_source
        context = ssl.create_default_context(cafile=cafile)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.opener = opener or urllib.request.build_opener(
            NoRedirect, urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
        spec = contracts.http_spec('attendance')
        self.schemas = {path: spec['paths'][path]['get']['responses']['200']['content']['application/json']['schema']
                        for path in ('/sessions/{session_id}', '/sessions/{session_id}/photos')}

    def read(self, path, schema, correlation):
        try:
            request = urllib.request.Request(self.base_url + path, headers={
                'Authorization': 'Bearer ' + self.bearer_source(), 'X-Correlation-ID': correlation})
            with self.opener.open(request, timeout=10) as response:
                if response.status != 200:
                    raise APIError(503)
                raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise APIError(503)
            document = json.loads(raw, object_pairs_hook=_unique_fields)
            if not contracts.validator(self.schemas[schema]).is_valid(document):
                raise APIError(503)
            return document
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            raise APIError(404 if status == 404 else 503) from None
        except IdentityUnavailable:
            raise  # Already sanitized. The API logs it and answers 503.
        except Exception:
            raise APIError(503) from None

    def resolve(self, session, photo, correlation):
        if not all(valid_id(x) for x in (session, photo, correlation)):
            raise APIError(400)
        resource = self.read('/sessions/' + session, '/sessions/{session_id}', correlation)
        listing = self.read('/sessions/' + session + '/photos', '/sessions/{session_id}/photos', correlation)
        ids = [p['photo_id'] for p in listing['items']]
        if len(ids) != len(set(ids)) or resource['session_id'] != session:
            raise APIError(503)
        matches = [p for p in listing['items'] if p['photo_id'] == photo]
        if not matches:
            raise APIError(404)
        row = matches[0]
        if any(resource[k] != row[k] for k in ('session_id', 'snapshot_id', 'roster_version')):
            raise APIError(409)
        # owner_id is absent if Attendance does not send it; the API then refuses teachers.
        return dict(row, module_id=resource['module_id'], owner_id=resource.get('owner_id'))


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate Attendance response field')
        result[key] = value
    return result
