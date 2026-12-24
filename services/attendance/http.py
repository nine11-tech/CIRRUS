"""S02-19 multipart photo upload endpoint with trusted Keystone authorization."""

from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
from threading import BoundedSemaphore
from uuid import uuid4

from scripts.checks import contracts
from services.auth.http import verified_identity, RequestError, unique_object, reject_constant
from services.auth.keystone import log_identity_failure
from services.auth.policy import Scope, allows, authenticate

from . import store
from . import runtime_store
from .domain import ServiceError as RuntimeErrorResponse, validate
from .photos import MAX_MULTIPART_OVERHEAD


LOGGER = logging.getLogger(__name__)
SPEC = contracts.http_spec("attendance")
OPERATION = SPEC["paths"]["/sessions/{session_id}/photos"]["post"]
PATH = re.compile(r"^/api/v1/attendance/sessions/(?P<session_id>[^/]+)/photos$")
ID = contracts.validator({"$ref": "https://cirrus.invalid/contracts/common/v1.json#/$defs/Id"})
MAX_PHOTO_BYTES = 10 * 1024 * 1024
ERROR_CODES = {
    400: "validation_error", 401: "unauthenticated", 403: "forbidden",
    404: "not_found", 409: "conflict", 422: "validation_error",
    429: "rate_limited", 503: "dependency_unavailable",
    412: "precondition_failed",
}
ROUTES = tuple((method.upper(), re.compile('/'.join(
    f'(?P<{part[1:-1]}>[^/]+)' if part.startswith('{') else re.escape(part)
    for part in (SPEC['servers'][0]['url'] + path).split('/'))), operation)
    for path, methods in SPEC['paths'].items() for method, operation in methods.items())


def _single_header(headers, name):
    values = headers.get_all(name, ())
    return values[0] if len(values) == 1 else None


def _raw_dispositions(raw, boundary):
    marker = b"--" + boundary.encode("ascii")
    if not raw.startswith(marker + b"\r\n"):
        raise store.ServiceError(400)
    values = []
    for segment in raw[len(marker) + 2:].split(b"\r\n" + marker):
        if segment.startswith(b"--"):
            break
        headers, separator, _payload = segment.partition(b"\r\n\r\n")
        if not separator:
            raise store.ServiceError(400)
        unfolded = re.sub(rb"\r\n[ \t]+", b" ", headers)
        dispositions = re.findall(rb"(?im)^content-disposition[ \t]*:[ \t]*(.*)$", unfolded)
        if len(dispositions) != 1:
            raise store.ServiceError(400)
        names = re.findall(rb"(?:^|;)[ \t]*name[ \t]*=", dispositions[0], flags=re.IGNORECASE)
        if len(names) != 1:
            raise store.ServiceError(400)
        values.append(dispositions[0])
    return values


def parse_multipart(content_type, raw, *, max_photo_bytes):
    if not isinstance(content_type, str) or len(content_type) > 1024:
        raise store.ServiceError(400)
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") +
            b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
    except (UnicodeEncodeError, ValueError, RecursionError):
        raise store.ServiceError(400) from None
    boundary_values = re.findall(r"(?:^|;)\s*boundary\s*=", content_type, flags=re.IGNORECASE)
    if (not message.is_multipart() or message.get_content_type() != "multipart/form-data"
            or message.get_content_disposition() is not None
            or len(boundary_values) != 1 or not message.get_boundary()
            or len(message.get_boundary()) > 70
            or message.preamble or message.epilogue):
        raise store.ServiceError(400)
    _raw_dispositions(raw, message.get_boundary())
    parts = message.iter_parts()
    values = {}
    count = 0
    for part in parts:
        count += 1
        if count > 2 or part.is_multipart():
            raise store.ServiceError(400)
        dispositions = part.get_all("Content-Disposition", ())
        disposition_parameters = part.get_params(header="Content-Disposition", unquote=True) or ()
        names = [value for key, value in disposition_parameters[1:] if key.lower() == "name"]
        filenames = [value for key, value in disposition_parameters[1:] if key.lower() == "filename"]
        name = names[0] if len(names) == 1 else None
        if (len(dispositions) != 1 or part.get_content_disposition() != "form-data"
                or part.get_all("Content-Transfer-Encoding", ())
                or len(part.get_all("Content-Type", ())) != 1
                or len(names) != 1 or len(filenames) > 1
                or any(key.lower() not in ("name", "filename")
                       for key, _value in disposition_parameters[1:])):
            raise store.ServiceError(400)
        if name not in ("file", "correlation_id") or name in values:
            raise store.ServiceError(400)
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            raise store.ServiceError(400)
        values[name] = (part, payload)
    if "file" not in values:
        raise store.ServiceError(400)
    file_part, photo = values["file"]
    declared_type = file_part.get_content_type().lower()
    if declared_type not in ("image/jpeg", "image/png") or len(photo) > max_photo_bytes:
        raise store.ServiceError(422)
    body_correlation = None
    if "correlation_id" in values:
        part, data = values["correlation_id"]
        if part.get_content_type().lower() != "text/plain":
            raise store.ServiceError(400)
        try:
            body_correlation = data.decode("ascii")
        except UnicodeDecodeError:
            raise store.ServiceError(400) from None
    return photo, declared_type, body_correlation


def attendance_server(address, connect, token_validator, dependencies=None, *, upload_service=None,
                      project_id, max_photo_bytes=MAX_PHOTO_BYTES, max_concurrent_uploads=4):
    if not ID.is_valid(project_id):
        raise ValueError('A configured Keystone project is required')
    if (not isinstance(max_photo_bytes, int) or isinstance(max_photo_bytes, bool)
            or max_photo_bytes < 1 or not isinstance(max_concurrent_uploads, int)
            or isinstance(max_concurrent_uploads, bool)
            or not 1 <= max_concurrent_uploads <= 4):
        raise ValueError("photo size and concurrency limits must be positive integers")
    slots = BoundedSemaphore(max_concurrent_uploads)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, _format, *_args):
            return

        def respond(self, status, payload, correlation):
            csv = isinstance(payload, str)
            body = payload.encode('utf-8') if csv else json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/csv; charset=utf-8" if csv else "application/json")
            if csv:
                self.send_header('Content-Disposition', 'attachment; filename="attendance.csv"')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.send_header("X-Correlation-ID", correlation)
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _authorize(self, session_id):
            try:
                identity = authenticate(self.headers.get_all("Authorization", ()), token_validator)
                if identity is None:
                    raise store.ServiceError(401)
                identity = verified_identity(identity)
            except RequestError as error:
                raise store.ServiceError(error.status) from None
            with connect() as db:
                context = store.session_context(db, session_id)
            scope = Scope(project_id=project_id, module_id=context["module_id"])
            # Rights first: a caller without them must not learn that the session is finalized.
            if (not allows(identity, OPERATION["x-authorization"], scope)
                    or not runtime_store.owns(identity, context)):
                raise store.ServiceError(403)
            if context["finalized"]:
                raise store.ServiceError(409)
            return identity

        def _body(self, correlation):
            lengths = self.headers.get_all("Content-Length", ())
            content_types = self.headers.get_all("Content-Type", ())
            if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                    or not re.fullmatch(r"[0-9]{1,8}", lengths[0])
                    or len(content_types) != 1):
                raise store.ServiceError(400)
            length = int(lengths[0])
            if length <= 0:
                raise store.ServiceError(400)
            if length > max_photo_bytes + MAX_MULTIPART_OVERHEAD:
                raise store.ServiceError(422)
            try:
                raw = self.rfile.read(length)
            except (TimeoutError, OSError):
                raise store.ServiceError(400) from None
            if len(raw) != length:
                raise store.ServiceError(400)
            photo, declared_type, body_correlation = parse_multipart(
                content_types[0], raw, max_photo_bytes=max_photo_bytes,
            )
            if body_correlation is not None and body_correlation != correlation:
                raise store.ServiceError(400)
            return photo, declared_type

        def do_POST(self):
            if PATH.fullmatch(self.path) is None:
                return self.runtime_dispatch()
            self.close_connection = True
            correlation = _single_header(self.headers, "X-Correlation-ID")
            if correlation is None or not ID.is_valid(correlation):
                correlation = uuid4().hex
                self.respond(400, {"code": ERROR_CODES[400], "correlation_id": correlation}, correlation)
                return
            if not slots.acquire(blocking=False):
                self.respond(429, {"code": ERROR_CODES[429], "correlation_id": correlation}, correlation)
                return
            try:
                match = PATH.fullmatch(self.path)
                if match is None:
                    raise store.ServiceError(404)
                session_id = match.group("session_id")
                if not ID.is_valid(session_id):
                    raise store.ServiceError(400)
                idem = _single_header(self.headers, "Idempotency-Key")
                if idem is None or not ID.is_valid(idem):
                    raise store.ServiceError(400)
                identity = self._authorize(session_id)
                if upload_service is None:
                    raise store.ServiceError(503)
                photo, declared_type = self._body(correlation)
                payload = upload_service.upload(
                    identity, session_id=session_id, idempotency_key=idem,
                    correlation_id=correlation, content=photo, declared_type=declared_type,
                )
                self.respond(201, payload, correlation)
            except store.ServiceError as error:
                self.respond(error.status, {"code": ERROR_CODES[error.status],
                                            "correlation_id": correlation}, correlation)
            except Exception as error:
                sqlstate = getattr(error, "sqlstate", None)
                if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
                    LOGGER.error("Attendance upload database failure (SQLSTATE %s)", sqlstate)
                elif not log_identity_failure(LOGGER, error):
                    LOGGER.error("Attendance upload dependency failure")
                self.respond(503, {"code": ERROR_CODES[503], "correlation_id": correlation}, correlation)
            finally:
                slots.release()

        def send_error(self, code, message=None, explain=None):
            self.close_connection = True
            correlation = uuid4().hex
            self.respond(400 if code < 500 else 503,
                         {"code": ERROR_CODES[400 if code < 500 else 503],
                          "correlation_id": correlation}, correlation)

        def do_GET(self):
            self.close_connection = True
            if self.path != "/healthz":
                return self.runtime_dispatch()
            try:
                with connect() as db:
                    db.execute("SELECT 1").fetchone()
            except Exception:
                self.respond(503, {"status": "unavailable"}, uuid4().hex)
                return
            self.respond(200, {"status": "ok"}, uuid4().hex)

        def do_PUT(self):
            return self.runtime_dispatch()

        def runtime_dispatch(self):
            self.close_connection = True
            trace = uuid4().hex
            try:
                values = self.headers.get_all('X-Correlation-ID', ())
                if len(values) != 1 or not ID.is_valid(values[0]):
                    raise RuntimeErrorResponse(400)
                trace = values[0]
                for method, pattern, operation in ROUTES:
                    match = pattern.fullmatch(self.path)
                    if self.command == method and match:
                        break
                else:
                    raise RuntimeErrorResponse(404)
                identity = authenticate(self.headers.get_all('Authorization', ()), token_validator)
                if identity is None:
                    raise RuntimeErrorResponse(401)
                identity = verified_identity(identity)
                if identity.project_id != project_id:
                    raise RuntimeErrorResponse(403)
                params, key = match.groupdict(), None
                for parameter in operation['parameters']:
                    name = parameter['name']
                    values = self.headers.get_all(name, ()) if parameter['in'] == 'header' else [params[name]]
                    if len(values) != 1 or not contracts.validator(parameter['schema']).is_valid(values[0]):
                        raise RuntimeErrorResponse(400)
                    if name == 'Idempotency-Key':
                        key = values[0]
                body = None
                if 'application/json' in operation.get('requestBody', {}).get('content', {}):
                    lengths, types = self.headers.get_all('Content-Length', ()), self.headers.get_all('Content-Type', ())
                    if (self.headers.get_all('Transfer-Encoding') or len(lengths) != 1
                            or not re.fullmatch(r'[0-9]{1,7}', lengths[0]) or len(types) != 1
                            or types[0].split(';', 1)[0].strip().lower() != 'application/json'):
                        raise RuntimeErrorResponse(400)
                    size = int(lengths[0])
                    if not 0 < size <= 2 * 1024 * 1024:
                        raise RuntimeErrorResponse(400)
                    try:
                        data = self.rfile.read(size)
                        if len(data) != size:
                            raise ValueError('truncated')
                        body = json.loads(data.decode('utf-8'), object_pairs_hook=unique_object,
                                          parse_constant=reject_constant)
                    except (ValueError, RecursionError, TimeoutError):
                        raise RuntimeErrorResponse(400) from None
                    validate(operation['requestBody']['content']['application/json']['schema'], body, 400)
                    if body.pop('correlation_id', trace) != trace:
                        raise RuntimeErrorResponse(400)
                    for name in ('expected_revision', 'roster_version'):
                        if name in body and type(body[name]) is not int:
                            raise RuntimeErrorResponse(400)
                with connect() as db:
                    status, payload = runtime_store.execute(db, operation, params, body, identity,
                                                            project_id, key, trace, dependencies)
                    response = operation['responses'][str(status)]['content']
                    media = 'text/csv' if isinstance(payload, str) else 'application/json'
                    validate(response[media]['schema'], payload)
            except (RuntimeErrorResponse, RequestError) as error:
                status, payload = error.status, {'code': ERROR_CODES[error.status], 'correlation_id': trace}
            except Exception as error:
                log_identity_failure(LOGGER, error)
                status, payload = 503, {'code': ERROR_CODES[503], 'correlation_id': trace}
            self.respond(status, payload, trace)

    return ThreadingHTTPServer(address, Handler)
