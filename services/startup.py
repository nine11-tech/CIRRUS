"""Start of an HTTP service: settings from the environment, a clear refusal, a clean stop.

Used by services/auth/__main__.py and services/students/__main__.py. A refusal names the
setting and the rule it breaks, never its value: a value can be a secret put in the wrong place.
"""
import logging
import os
import re
import signal
import sys
import threading

from services.auth.http import valid_id
from services.auth.keystone import private_bytes
from services.observability.config import from_environment
from services.observability.context import InvalidTelemetry

LOGGER = logging.getLogger(__name__)
KEYSTONE_SETTINGS = ('CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_CA_FILE',
                     'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE')


class StartupError(Exception):
    """A setting is missing or wrong. The message is fixed text and holds no value."""


def required(name):
    value = os.environ.get(name)
    if not value or value != value.strip():
        raise StartupError(f'{name} must be set, without spaces around it')
    return value


def bind_address(host_name, port_name):
    host, port = required(host_name), required(port_name)
    if not re.fullmatch(r'[A-Za-z0-9.-]+', host):
        raise StartupError(f'{host_name} must be a host name or an IPv4 address')
    if not re.fullmatch(r'[1-9][0-9]{0,4}', port) or int(port) > 65535:
        raise StartupError(f'{port_name} must be a port from 1 to 65535')
    return host, int(port)


def private_line(name):
    """The one line of a private file, such as a DSN."""
    path = required(name)
    try:
        line = private_bytes(path).decode('utf-8').strip()
    except (OSError, ValueError):
        raise StartupError(f'{name} must be the absolute path of a private file: regular, owned by the service '
                           'user, mode 0400 or 0600, one link, no symlink, at most 16384 bytes') from None
    if not line or any(ord(character) < 32 for character in line):
        raise StartupError(f'the file of {name} must hold exactly one line')
    return line


def keystone_validator(factory, *extra_settings):
    """Run one factory of services.auth.keystone. There is no other source of identities."""
    for name in (*KEYSTONE_SETTINGS, *extra_settings):
        required(name)
    try:
        validator = factory()
    except ValueError as error:
        raise StartupError(str(error)) from None  # The factories raise fixed texts only.
    except OSError:
        raise StartupError('CIRRUS_KEYSTONE_CA_FILE must be a readable CA bundle') from None
    # An ID outside the contract would pass here and then turn every request into a 503.
    if not all(valid_id(module) and valid_id(mapping.project_id)
               for module, mapping in validator.module_map.items()):
        raise StartupError('CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE holds an ID the contracts do not accept')
    return validator


def telemetry(service):
    try:
        return from_environment(service, os.environ)
    except InvalidTelemetry:
        raise StartupError('CIRRUS_OBSERVABILITY_ENABLED must be true or false, and true needs '
                           'CIRRUS_DATA_MODE=synthetic and a valid CIRRUS_ENV') from None


def run(name, prepare):
    """Serve until SIGTERM or SIGINT. `prepare` checks every setting and returns (address, create)."""
    logging.basicConfig(level=logging.INFO)
    try:
        address, create = prepare()
        try:
            server = create(address)
        except (OSError, OverflowError):
            raise StartupError('the configured host and port cannot be used on this machine') from None
    except StartupError as error:
        sys.exit(f'{name} cannot start: {error}')
    # server_close() then waits for the requests in progress.
    server.daemon_threads = False

    def stop(*_signal):
        # shutdown() waits for the loop below, so it cannot run in this thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, stop)
    LOGGER.info('%s listening on the configured address', name)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
    LOGGER.info('%s stopped', name)
