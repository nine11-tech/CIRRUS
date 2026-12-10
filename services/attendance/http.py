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
from services.auth.http import verified_identity, RequestError
from services.auth.policy import Scope, allows, authenticate

from . import store
from .photos import MAX_MULTIPART_OVERHEAD, PhotoUploadService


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
}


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


def attendance_server(address, *, connect, token_validator, upload_service,
                      project_id, max_photo_bytes=MAX_PHOTO_BYTES, max_concurrent_uploads=4):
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
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.send_header("X-Correlation-ID", correlation)
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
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
            if context["finalized"]:
                raise store.ServiceError(409)
            if not allows(identity, OPERATION["x-authorization"], scope):
                raise store.ServiceError(403)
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
                else:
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
                self.send_error(404)
                return
            try:
                with connect() as db:
                    db.execute("SELECT 1").fetchone()
            except Exception:
                self.respond(503, {"status": "unavailable"}, uuid4().hex)
                return
            self.respond(200, {"status": "ok"}, uuid4().hex)

    return ThreadingHTTPServer(address, Handler)
