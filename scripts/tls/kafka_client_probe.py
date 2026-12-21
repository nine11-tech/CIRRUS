"""S03-17 Kafka TLS cases with the services' real client (confluent-kafka / librdkafka).

    python3 kafka_client_probe.py --cafile ca.pem --broker kafka.cirrus.test:9093 \
        --mismatch kafka.other.test:9093 --impostor impostor.cirrus.test:9093

The client settings in client_config() are the ones a CIRRUS service should use: SSL only,
the CIRRUS CA file, hostname verification on. Prints one line per case, exit 1 on a difference.
"""
import argparse
import re
import sys

TIMEOUT = 10


def client_config(bootstrap, cafile):
    return {
        'bootstrap.servers': bootstrap,
        'security.protocol': 'SSL',
        'ssl.ca.location': cafile,
        'ssl.endpoint.identification.algorithm': 'https',
        'enable.ssl.certificate.verification': True,
    }


def summary(errors, keep=2):
    """librdkafka repeats each error on every retry; keep the first distinct ones."""
    distinct = dict.fromkeys(re.sub(r' \(after \d+ms in state \w+\)', '', e) for e in errors
                             if not re.fullmatch(r'\d+/\d+ brokers are down', e))
    return ' | '.join(list(distinct)[:keep])


def attempt(kafka, config, timeout=TIMEOUT):
    errors = []
    admin = kafka.admin.AdminClient({**config, 'error_cb': lambda error: errors.append(error.str()),
                                     'log_level': 0, 'reconnect.backoff.max.ms': 1000})
    try:
        metadata = admin.list_topics(timeout=timeout)
        brokers = ','.join(f'{b.host}:{b.port}' for b in metadata.brokers.values())
        return 'ok', f'metadata from cluster {metadata.cluster_id}, brokers {brokers}'
    except kafka.KafkaException as error:
        for _ in range(3):
            admin.poll(0.5)
        text = summary(errors) or str(error)
        return ('rejected' if 'certificate verify failed' in text else 'refused'), text


def cases(args):
    plain = {'bootstrap.servers': args.broker, 'security.protocol': 'PLAINTEXT'}
    no_verify = {**client_config(args.impostor, args.cafile), 'enable.ssl.certificate.verification': False,
                 'ssl.endpoint.identification.algorithm': 'none'}
    return [
        ('trusted', 'ok', client_config(args.broker, args.cafile)),
        ('untrusted-ca', 'rejected', client_config(args.impostor, args.cafile)),
        ('hostname-mismatch', 'rejected', client_config(args.mismatch, args.cafile)),
        ('plaintext', 'refused', plain),
        ('control-no-verify', 'ok', no_verify),
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for flag in ('--cafile', '--broker', '--mismatch', '--impostor'):
        parser.add_argument(flag, required=True)
    args = parser.parse_args(argv)
    import confluent_kafka as kafka
    import confluent_kafka.admin  # noqa: F401
    failures = []
    for case, expected, config in cases(args):
        got, detail = attempt(kafka, config)
        print(f'endpoint=kafka-client case={case} expected={expected} got={got} detail="{detail}"', flush=True)
        if got != expected:
            failures.append(f'kafka-client/{case}: expected {expected}, got {got}')
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
