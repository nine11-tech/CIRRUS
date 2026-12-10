"""Run the S02-04 development-only HTTP adapter from the repository root."""
import argparse
import os

from .fake import MODULE, PROJECT, demo_validator
from .http import auth_server, single_module
from services.observability.config import from_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args()
    if (os.getenv('CIRRUS_AUTH_MODE'), os.getenv('CIRRUS_ENV'), os.getenv('CIRRUS_DATA_MODE')) != (
        'fake', 'development', 'synthetic',
    ):
        parser.error('Set CIRRUS_AUTH_MODE=fake, CIRRUS_ENV=development and CIRRUS_DATA_MODE=synthetic')
    with auth_server(('127.0.0.1', args.port), demo_validator(), single_module(PROJECT, MODULE),
                     telemetry=from_environment('auth', os.environ)) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
