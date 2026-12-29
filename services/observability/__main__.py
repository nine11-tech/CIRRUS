"""Offline central correlation/alert checks over protected synthetic signal files."""
import argparse
import json
import os
from pathlib import Path

from .alerts import AlertEvaluator
from .collector import Collector
from .config import settings
from .context import InvalidTelemetry
from .metrics import read_snapshot
from .signals import MAX_LINE


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs', type=Path, required=True, nargs='+')
    parser.add_argument('--metrics', type=Path, required=True)
    parser.add_argument('--correlation', help='Require full photo-to-attendance proof for this correlation')
    args = parser.parse_args(argv)
    try:
        config = settings(os.environ)
        collector = Collector(config['capacity'])
        if len(args.logs) > 32:
            raise InvalidTelemetry('too_many_streams')
        count = 0
        for path in args.logs:
            with path.open('rb') as stream:
                while line := stream.readline(MAX_LINE + 2):
                    count += 1
                    if count > 10000:
                        raise InvalidTelemetry('too_many_signals')
                    collector(line.rstrip(b'\n'))
        with args.metrics.open('rb') as stream:
            snapshot = read_snapshot(stream.read(262145))
        alerts = AlertEvaluator(window_seconds=config['window_seconds']).evaluate(snapshot, collector.records(), now=snapshot['observed_at'])
        report = {'correlation_proof': collector.prove(args.correlation) if args.correlation else None, 'alert_changes': alerts}
    except (InvalidTelemetry, OSError):
        parser.exit(1, 'FAIL: invalid, incomplete or unavailable synthetic telemetry\n')
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
