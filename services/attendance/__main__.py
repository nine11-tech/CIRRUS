"""Run HTTP or outbox using an operator-supplied trusted integration factory."""
import argparse
from importlib import import_module
import time

from .http import attendance_server
from .outbox import dispatch_one


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--factory', required=True, help='Trusted Python module:function returning configuration')
    parser.add_argument('--mode', choices=('http', 'outbox'), default='http')
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8083)
    args = parser.parse_args()
    try:
        module, function = args.factory.split(':', 1)
        config = getattr(import_module(module), function)()
        if args.mode == 'outbox':
            while True:
                if not dispatch_one(config['connect'], config['publisher']):
                    time.sleep(1)
        else:
            with attendance_server((args.bind, args.port), config['connect'], config['validator'],
                                   config['dependencies'], project_id=config['project_id']) as server:
                server.serve_forever()
    except KeyboardInterrupt:
        return
    except Exception:
        # A factory/DB failure must not print DSNs, credentials or broker details.
        parser.exit(1, 'Attendance dependency unavailable; inspect protected service health.\n')


if __name__ == '__main__':
    main()
