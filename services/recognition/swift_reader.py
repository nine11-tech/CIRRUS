"""Read-only recognition storage boundary; no password or anonymous fallback.

Only stdlib HTTPS is used. Endpoints and size limits are explicit deployment
inputs, not values accepted from Kafka events. Never log credentials or tokens.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from infrastructure.swift.local_adapter import AccessDenied, InvalidObject, ObjectNotFound, SwiftAdapterError
from scripts.checks.least_privilege import PolicyError, READER_ROLE, load_service_credential


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_request(method, url, headers, body, limit, context):
    """Verify TLS, never redirect credentials, bound reads and suppress remote text."""
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            content = response.read(limit + 1)
            if len(content) > limit:
                raise SwiftAdapterError("response exceeds configured size limit")
            return response.status, dict(response.headers), content
    except HTTPError as error:
        status = error.code
        error.close()
        return status, {}, b""
    except (URLError, OSError, ValueError):
        raise SwiftAdapterError("protected storage transport failed") from None


@dataclass(frozen=True)
class ReadRef:
    container: str
    object_id: str
    etag: str


class ServiceAuthenticationRequired(RuntimeError):
    """Fatal worker authentication failure: do not DLQ, publish or commit the input.

    Deliberately not a SwiftAdapterError: the consumer must let this terminate
    its loop so a supervisor can restart with freshly validated credentials.
    """


class SwiftReader:
    """Authenticated reader for the two private containers in one exact project."""

    def __init__(self, credential_file, *, project_id, storage_url, max_photo_bytes,
                 cafile=None, _request=None):
        credential = load_service_credential(credential_file)  # must precede network/startup
        if not isinstance(project_id, str) or not re.fullmatch(r"[0-9a-f]{32}", project_id):
            raise PolicyError("recognition needs an explicit project identifier")
        if isinstance(max_photo_bytes, bool) or not isinstance(max_photo_bytes, int) or max_photo_bytes <= 0:
            raise PolicyError("recognition needs an explicit positive object byte limit")
        try:
            endpoint = urlsplit(storage_url)
            valid = (isinstance(storage_url, str) and not any(ord(c) < 33 for c in storage_url)
                     and endpoint.scheme == "https" and endpoint.hostname and endpoint.port != 0
                     and not endpoint.username and not endpoint.password and not endpoint.query
                     and not endpoint.fragment and endpoint.path.rstrip("/") == f"/v1/AUTH_{project_id}")
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise PolicyError("Swift URL must be the HTTPS account endpoint for the expected project")
        self._request = _request or https_request
        self._context = ssl.create_default_context(cafile=cafile)
        self._context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._url = storage_url.rstrip("/")
        self._limit = max_photo_bytes
        self._auth_failed = False
        payload = {"auth": {"identity": {"methods": ["application_credential"],
                   "application_credential": {"id": credential["application_credential_id"],
                                              "secret": credential["application_credential_secret"]}}}}
        try:
            status, headers, raw = self._request(
                "POST", credential["auth_url"].rstrip("/") + "/auth/tokens",
                {"Content-Type": "application/json"}, json.dumps(payload).encode(), 1048576, self._context)
            if status != 201:
                raise PolicyError("application credential authentication failed")
            token = json.loads(raw)["token"]
            if (token["project"]["id"] != project_id
                    or token["methods"] != ["application_credential"]
                    or [role["name"] for role in token["roles"]] != [READER_ROLE]):
                raise PolicyError("recognition token has unexpected project, method or roles")
            self._expires = datetime.fromisoformat(token["expires_at"].replace("Z", "+00:00"))
            if self._expires.tzinfo is None or self._expires <= datetime.now(timezone.utc):
                raise PolicyError("recognition token is expired or has no timezone")
            self._token = next(value for key, value in headers.items() if key.lower() == "x-subject-token")
            if (not isinstance(self._token, str) or not self._token
                    or any(ord(char) < 33 or ord(char) > 126 for char in self._token)):
                raise PolicyError("recognition token header is invalid")
        except (SwiftAdapterError, KeyError, TypeError, ValueError, StopIteration, AttributeError):
            raise PolicyError("recognition application credential startup failed") from None

    @staticmethod
    def resolve(object_ref):
        if not isinstance(object_ref, dict) or set(object_ref) != {"container", "object_id", "etag"}:
            raise InvalidObject("unexpected stored-photo reference")
        if object_ref["container"] not in ("cirrus-photos", "cirrus-references"):
            raise AccessDenied("container is outside recognition read scope")
        name, etag = object_ref["object_id"], object_ref["etag"]
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name)
                or not isinstance(etag, str) or not re.fullmatch(r"[0-9a-f]{32}", etag)):
            raise InvalidObject("invalid stored-photo identifier or etag")
        return ReadRef(**object_ref)

    def fetch(self, object_ref, *, actor):
        if actor != "recognition-worker" or not isinstance(object_ref, ReadRef):
            raise AccessDenied("recognition reader requires a validated reference and actor")
        ref = self.resolve(vars(object_ref))
        if self._auth_failed or self._expires <= datetime.now(timezone.utc):
            self._auth_failed = True
            raise ServiceAuthenticationRequired("recognition authentication expired; stop worker and restart")
        url = self._url + "/" + quote(ref.container, safe="") + "/" + quote(ref.object_id, safe="")
        status, _, content = self._request("GET", url, {"X-Auth-Token": self._token}, None, self._limit, self._context)
        if status == 401:
            self._auth_failed = True
            raise ServiceAuthenticationRequired("Swift authentication failed; stop worker and restart")
        if status == 403:
            raise AccessDenied("Swift rejected recognition reader")
        if status == 404:
            raise ObjectNotFound("Swift object is unavailable")
        if status != 200 or not isinstance(content, bytes) or not 0 < len(content) <= self._limit:
            raise SwiftAdapterError("Swift did not return a bounded object")
        return content
