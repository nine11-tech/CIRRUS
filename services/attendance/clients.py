"""Authenticated REST clients. Fixed origins, bounded bodies, no redirects or fallback."""
from http.client import HTTPSConnection, HTTPConnection
import json
import ssl
from urllib.parse import urlsplit

from services.auth.http import valid_id, unique_object, reject_constant
from .domain import ServiceError


class RestClient:
    def __init__(self, origin, provider, *, synthetic_http=False, cafile=None):
        url = urlsplit(origin)
        if (url.scheme not in ('https', 'http') or not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or (url.scheme == 'http' and not synthetic_http)):
            raise ValueError('Configured fixed service origin required')
        if cafile is not None and url.scheme != 'https':
            raise ValueError('Custom CA requires HTTPS')
        self.context = ssl.create_default_context(cafile=cafile) if cafile is not None else None
        self.url, self.auth_factory = url, provider

    def get(self, path, trace):
        bearer_value = self.auth_factory()
        if not isinstance(bearer_value, str) or not bearer_value or '\r' in bearer_value or '\n' in bearer_value:
            raise ServiceError(503)
        if self.url.scheme == 'https':
            connection = HTTPSConnection(self.url.hostname, self.url.port, timeout=5, context=self.context)
        else:
            connection = HTTPConnection(self.url.hostname, self.url.port, timeout=5)
        try:
            connection.request('GET', self.url.path.rstrip('/') + path,
                               headers={'Authorization': 'Bearer ' + bearer_value, 'X-Correlation-ID': trace})
            response = connection.getresponse()
            if response.status != 200 or response.getheader('Content-Type', '').split(';')[0] != 'application/json':
                raise ServiceError(503)
            data = response.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise ServiceError(503)
            return json.loads(data.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=reject_constant)
        finally:
            connection.close()


class Dependencies:
    def __init__(self, students, recognition):
        self.students, self.recognition = students, recognition

    def current_roster(self, module_id, trace):
        if not valid_id(module_id):
            raise ServiceError(400)
        return self.students.get('/modules/' + module_id + '/rosters/current', trace)

    def result(self, result_id, trace):
        if not valid_id(result_id):
            raise ServiceError(400)
        return self.recognition.get('/results/' + result_id, trace)
