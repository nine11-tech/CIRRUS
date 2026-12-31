"""Auth API entry point: real Keystone identities, or a local demo behind --synthetic."""
import argparse
import os

from services import startup

from .http import auth_server, single_module
from .keystone import auth_validator
from .policy import Scope


def prepare():
    address = startup.bind_address('CIRRUS_AUTH_BIND_HOST', 'CIRRUS_AUTH_PORT')
    validator = startup.keystone_validator(auth_validator)
    modules = validator.module_map

    def resolve(module_id):
        mapping = modules.get(module_id)
        return None if mapping is None else Scope(mapping.project_id, module_id)

    telemetry = startup.telemetry('auth')
    return address, lambda bound: auth_server(bound, validator, resolve, telemetry=telemetry)


def prepare_synthetic(port):
    """The S02-04 demo with public fake credentials, on this machine only."""
    from .fake import MODULE, PROJECT, demo_validator
    telemetry = startup.telemetry('auth')
    return ('127.0.0.1', port), lambda bound: auth_server(
        bound, demo_validator(), single_module(PROJECT, MODULE), telemetry=telemetry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--synthetic', action='store_true',
                        help='serve public fake identities on 127.0.0.1, for local development only')
    parser.add_argument('--port', type=int, help='port of the synthetic mode (default 8080)')
    args = parser.parse_args()
    fake = os.getenv('CIRRUS_AUTH_MODE') == 'fake'
    if not args.synthetic:
        if fake or args.port is not None:
            parser.error('CIRRUS_AUTH_MODE=fake and --port belong to the synthetic mode; add --synthetic. '
                         'The real service reads CIRRUS_AUTH_BIND_HOST and CIRRUS_AUTH_PORT')
        startup.run('Auth', prepare)
        return
    if not fake or (os.getenv('CIRRUS_ENV'), os.getenv('CIRRUS_DATA_MODE')) != ('development', 'synthetic'):
        parser.error('Set CIRRUS_AUTH_MODE=fake, CIRRUS_ENV=development and CIRRUS_DATA_MODE=synthetic')
    startup.run('Auth (synthetic)', lambda: prepare_synthetic(8080 if args.port is None else args.port))


if __name__ == '__main__':
    main()
