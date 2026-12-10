"""Run the notifications consumers: python3 -m notifications --bootstrap HOST:PORT --db PATH."""
import argparse
import os

from . import runner, store
from services.observability.config import from_environment


def main(argv=None):
    parser = argparse.ArgumentParser(prog='notifications', description=__doc__)
    parser.add_argument('--bootstrap', required=True, help='Kafka bootstrap server, for example localhost:9092')
    parser.add_argument('--db', required=True, help='SQLite database file (created if missing)')
    args = parser.parse_args(argv)
    try:
        import confluent_kafka as kafka
    except ImportError:
        raise SystemExit('confluent-kafka is not installed: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    try:
        conn = store.connect(args.db)
    except store.IncompatibleDatabase as error:
        raise SystemExit(f'FAIL: {args.db}: {error}')
    runner.run(kafka, args.bootstrap, conn, telemetry=from_environment('notifications', os.environ))


if __name__ == '__main__':
    main()
