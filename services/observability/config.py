"""Small environment boundary. No endpoints, identity configuration or secrets."""
import argparse
import json
import os
from pathlib import Path
import re

from .context import InvalidTelemetry
from .telemetry import Telemetry


def integer(env, name, default, maximum):
    value = env.get(name, str(default))
    if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 6:
        raise InvalidTelemetry('invalid_configuration')
    parsed = int(value)
    if not 1 <= parsed <= maximum:
        raise InvalidTelemetry('invalid_configuration')
    return parsed


def adapter_settings(env):
    if env.get('CIRRUS_DATA_MODE') != 'synthetic':
        raise InvalidTelemetry('synthetic_telemetry_only')
    environment = env.get('CIRRUS_ENV', 'development')
    if environment not in ('development', 'test', 'integration'):
        raise InvalidTelemetry('invalid_configuration')
    return {'environment': environment}


def settings(env):
    config = adapter_settings(env)
    return {**config,
            'capacity': integer(env, 'CIRRUS_TELEMETRY_CAPACITY', 10000, 10000),
            'window_seconds': integer(env, 'CIRRUS_ALERT_WINDOW_SECONDS', 60, 3600)}


def from_environment(service, env):
    enabled = env.get('CIRRUS_OBSERVABILITY_ENABLED', 'false')
    if enabled not in ('false', 'true'):
        raise InvalidTelemetry('invalid_configuration')
    if enabled == 'false':
        return None
    config = adapter_settings(env)
    return Telemetry(service, environment=config['environment'], data_mode=env['CIRRUS_DATA_MODE'])


def prometheus_config(env):
    adapter_settings(env)
    target = env.get('CIRRUS_METRICS_TARGET', '127.0.0.1:9464')
    match = re.fullmatch(r'127\.0\.0\.1:([0-9]{1,5})', target) if type(target) is str else None
    if match is None or not 1 <= int(match[1]) <= 65535:
        raise InvalidTelemetry('metrics_requires_loopback')
    template = Path(__file__).resolve().parents[2] / 'infrastructure/observability/prometheus.json.template'
    return json.loads(template.read_text().replace('${CIRRUS_METRICS_TARGET}', target))


def main():
    parser = argparse.ArgumentParser(description='Render the protected local Prometheus JSON/YAML-subset template.')
    parser.parse_args()
    try:
        config = prometheus_config(os.environ)
    except (InvalidTelemetry, OSError):
        parser.exit(1, 'FAIL: invalid synthetic metrics configuration\n')
    print(json.dumps(config, indent=2))


if __name__ == '__main__':
    main()
