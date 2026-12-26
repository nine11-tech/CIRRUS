"""Run the S02-19 Attendance photo uploader and durable event outbox."""

from importlib import import_module
import argparse
import logging
import os
import re
import signal
import stat
from threading import Event, Thread, current_thread, main_thread
import sys

from infrastructure.swift.http_adapter import SwiftObjectAdapter
from services.attendance.http import attendance_server
from services.attendance.outbox import run as run_outbox
from services.attendance.photos import PhotoUploadService
from services.attendance.store import postgres_connector
from services.attendance.finalization_outbox import dispatch_one as dispatch_finalization
from services import kafka_tls, startup


LOGGER = logging.getLogger(__name__)
_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_CONFIG_ERRORS = frozenset({
    'Configured fixed service origin required', 'Custom CA requires HTTPS',
    'invalid Keystone project', 'Swift and Keystone endpoints must be verified HTTPS URLs',
    'Swift credential file is invalid', 'Swift credential file must be owner-only, single-link and mode 0400 or 0600',
    'invalid Keystone application-credential fields', 'invalid Swift project scope',
    'Swift URL does not match the Keystone project', 'invalid Keystone application credential',
    'unsupported Swift credential type', 'no Keystone Swift role is assigned to this actor',
    'TempAuth requires explicit SAIO rehearsal mode', 'invalid Swift container', 'invalid Swift actor',
})


def _required(name):
    value = os.environ.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be configured")
    return value


def _positive_int(name):
    value = _required(name)
    if not value.isascii() or not value.isdecimal() or value != str(int(value)):
        raise ValueError(f"{name} must be a positive integer")
    number = int(value)
    if number < 1:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _private_text_file(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except (OSError, TypeError, ValueError):
        raise ValueError("configured secret file is invalid") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1
                or info.st_size > 16 * 1024):
            raise ValueError("configured secret file must be owner-only, single-link and mode 0400 or 0600")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            content = stream.read(16 * 1024 + 1)
        if len(content) > 16 * 1024:
            raise ValueError("configured secret file is invalid")
        content = content.decode("utf-8").strip()
    except (OSError, UnicodeError):
        raise ValueError("configured secret file is invalid") from None
    finally:
        os.close(fd)
    if not content:
        raise ValueError("configured secret file is empty")
    return content


def _factory(spec):
    if not _FACTORY.fullmatch(spec):
        raise ValueError("attendance auth factory must be a trusted module:factory path")
    module, name = spec.split(":", 1)
    factory = getattr(import_module(module), name, None)
    if not callable(factory):
        raise ValueError("attendance auth factory is unavailable")
    validator = factory()
    if not callable(getattr(validator, "validate", None)):
        raise ValueError("attendance auth factory returned an invalid validator")
    return validator


def main():
    from confluent_kafka import Producer

    max_photo_bytes = _positive_int("CIRRUS_MAX_PHOTO_BYTES")
    if max_photo_bytes != 10 * 1024 * 1024:
        raise ValueError("CIRRUS_MAX_PHOTO_BYTES does not match the #148 handoff")
    retention_seconds = _positive_int("CIRRUS_SWIFT_RETENTION_SECONDS")
    if retention_seconds > 2_147_483_647:
        raise ValueError("CIRRUS_SWIFT_RETENTION_SECONDS exceeds the supported PostgreSQL range")
    concurrency = _positive_int("CIRRUS_UPLOAD_CONCURRENCY")
    if concurrency > 4:
        raise ValueError("CIRRUS_UPLOAD_CONCURRENCY must be between 1 and 4")
    connect = postgres_connector(_private_text_file(_required("CIRRUS_DATABASE_DSN_FILE")))
    project_id = _required("CIRRUS_ATTENDANCE_PROJECT_ID")
    container = _required("CIRRUS_SWIFT_CONTAINER")
    swift_project_id = _required("CIRRUS_SWIFT_PROJECT_ID")
    if swift_project_id != project_id:
        raise ValueError("attendance and Swift project scopes must match")
    writer = SwiftObjectAdapter.from_credential_file(
        _required("CIRRUS_SWIFT_CREDENTIAL_FILE"), container=container,
        actor="attendance-uploader", max_photo_bytes=max_photo_bytes,
        storage_url=_required("CIRRUS_SWIFT_STORAGE_URL"), project_id=swift_project_id,
        cafile=_required("CIRRUS_SWIFT_CA_FILE"),
        allow_tempauth=os.environ.get("CIRRUS_SAIO_REHEARSAL") == "1",
    )
    identity_validator = _factory(_required("CIRRUS_ATTENDANCE_AUTH_FACTORY"))
    upload_service = PhotoUploadService(
        connect=connect, writer=writer, project_id=project_id, container=container,
        max_photo_bytes=max_photo_bytes, retention_seconds=retention_seconds,
    )
    bind_host = _required("CIRRUS_ATTENDANCE_BIND_HOST")
    port = _positive_int("CIRRUS_ATTENDANCE_PORT")
    bootstrap = _required("KAFKA_BOOTSTRAP_SERVERS")
    if (not re.fullmatch(r"[A-Za-z0-9.-]+", bind_host)
            or not 1 <= port <= 65535):
        raise ValueError("invalid attendance bind address")
    producer = Producer({"bootstrap.servers": bootstrap, "acks": "all",
                         "enable.idempotence": True, **kafka_tls.client_settings()})
    server = attendance_server(
        (bind_host, port), connect=connect, token_validator=identity_validator,
        upload_service=upload_service, project_id=project_id,
        max_photo_bytes=max_photo_bytes, max_concurrent_uploads=concurrency,
    )
    stop = Event()
    dispatcher = Thread(target=run_outbox, args=(producer, connect, stop), daemon=True)
    dispatcher.start()
    LOGGER.info("attendance photo upload endpoint listening on configured address")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        dispatcher.join(timeout=10)
        producer.flush(10)
        server.server_close()


def runtime_main():
    parser = argparse.ArgumentParser(description='Run Attendance with a trusted integration factory')
    parser.add_argument('--factory', required=True)
    parser.add_argument('--mode', choices=('http', 'outbox'), default='http')
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args()
    try:
        module, function = args.factory.split(':', 1)
        config = getattr(import_module(module), function)()
        if args.mode == 'outbox':
            stop = Event()
            previous = ({number: signal.signal(number, lambda *_: stop.set())
                         for number in (signal.SIGTERM, signal.SIGINT)} if current_thread() is main_thread() else {})
            try:
                while not stop.is_set():
                    if not dispatch_finalization(config['connect'], config['publisher']):
                        stop.wait(1)
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
                producer = getattr(config['publisher'], 'producer', None)
                if producer is not None:
                    producer.flush(10)
        else:
            upload = config.get('upload_service')
            producer = config.get('photo_producer') if upload is not None else None
            if upload is not None and (producer is None or not callable(getattr(producer, 'produce', None))
                                       or not callable(getattr(producer, 'flush', None))):
                raise startup.StartupError('photo producer is required when uploads are enabled')
            stop, dispatcher = Event(), None
            try:
                with attendance_server((args.bind, args.port), config['connect'], config['validator'],
                                       config['dependencies'], project_id=config['project_id'],
                                       upload_service=upload,
                                       max_photo_bytes=config.get('max_photo_bytes', 10485760),
                                       max_concurrent_uploads=config.get('max_concurrent_uploads', 4)) as server:
                    server.daemon_threads = False
                    if producer is not None:
                        dispatcher = Thread(target=run_outbox, args=(producer, config['connect'], stop), daemon=True)
                        dispatcher.start()
                    def shutdown(*_signal):
                        if not stop.is_set():
                            stop.set()
                            Thread(target=server.shutdown, daemon=True).start()
                    previous = ({number: signal.signal(number, shutdown) for number in (signal.SIGTERM, signal.SIGINT)}
                                if current_thread() is main_thread() else {})
                    try:
                        server.serve_forever(poll_interval=0.25)
                    finally:
                        for number, handler in previous.items():
                            signal.signal(number, handler)
            finally:
                stop.set()
                if dispatcher is not None:
                    dispatcher.join()
                if producer is not None:
                    producer.flush(10)
    except KeyboardInterrupt:
        return
    except startup.StartupError as error:
        parser.exit(1, f'Attendance cannot start: {error}\n')
    except ValueError as error:
        if str(error) in _SAFE_CONFIG_ERRORS:
            parser.exit(1, f'Attendance cannot start: {error}\n')
        parser.exit(1, 'Attendance dependency unavailable; inspect protected service health.\n')
    except Exception:
        parser.exit(1, 'Attendance dependency unavailable; inspect protected service health.\n')


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) > 1:
        runtime_main()
    else:
        main()
