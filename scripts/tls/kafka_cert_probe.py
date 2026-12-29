"""S03-22 probe for kafka_cert_check.py: runs in the probe container, one line per case.

    python3 -B kafka_cert_probe.py '{"mode": "broker"|"impostor", "names": [...], "port": 9092,
                                     "mismatch": NAME, "cafile": PATH, "rogue_cafile": PATH}'

broker    the real broker with the kafka-cert.sh keystore: metadata through each name with the
          CIRRUS CA; rejected with the rogue CA or a name not in the certificate; plaintext refused
impostor  openssl s_server with a rogue keystore for the same names: rejected with the CIRRUS CA,
          and openssl s_client verifies it with the rogue CA (the control)
Exit 1 on a difference.
"""
import json
import subprocess
import sys
import time

import kafka_client_probe as probe

READY_SECONDS = 120


def wait_ready(kafka, config):
    deadline = time.monotonic() + READY_SECONDS
    while True:
        got, detail = probe.attempt(kafka, config, timeout=5)
        if got == 'ok' or time.monotonic() > deadline:
            return got, detail


def s_client(address, cafile, name):
    """openssl s_client with verification and host-name checking; 'ok' only for a verified chain."""
    result = subprocess.run(['openssl', 's_client', '-connect', address, '-CAfile', cafile, '-verify_return_error',
                             '-verify_hostname', name, '-servername', name, '-brief'],
                            input=b'', capture_output=True, timeout=30, check=False)
    text = (result.stdout + result.stderr).decode(errors='replace')
    return ('ok' if result.returncode == 0 and 'Verification: OK' in text else 'rejected'), text.strip()[-300:]


def cases(spec):
    port, names = spec['port'], spec['names']
    first = f'{names[0]}:{port}'
    if spec['mode'] == 'broker':
        for name in names:
            yield f'names/{name}', 'ok', lambda n=name: probe.attempt(KAFKA, probe.client_config(f'{n}:{port}', spec['cafile']))
        yield 'rogue-ca', 'rejected', lambda: probe.attempt(KAFKA, probe.client_config(first, spec['rogue_cafile']))
        yield 'mismatch', 'rejected', lambda: probe.attempt(
            KAFKA, probe.client_config(f'{spec["mismatch"]}:{port}', spec['cafile']))
        yield 'plaintext', 'refused', lambda: probe.attempt(KAFKA, {'bootstrap.servers': first,
                                                                     'security.protocol': 'PLAINTEXT'})
        for name in names:
            yield f's_client/{name}', 'ok', lambda n=name: s_client(f'{n}:{port}', spec['cafile'], n)
    else:
        yield 'impostor', 'rejected', lambda: probe.attempt(KAFKA, probe.client_config(first, spec['cafile']))
        yield 'impostor-s_client', 'rejected', lambda: s_client(first, spec['cafile'], names[0])
        yield 'control', 'ok', lambda: s_client(first, spec['rogue_cafile'], names[0])


KAFKA = None


def main(argv):
    global KAFKA
    spec = json.loads(argv[0])
    import confluent_kafka
    import confluent_kafka.admin  # noqa: F401
    KAFKA = confluent_kafka
    failures = []
    if spec['mode'] == 'broker':
        got, detail = wait_ready(KAFKA, probe.client_config(f'{spec["names"][0]}:{spec["port"]}', spec['cafile']))
        print(f'endpoint=kafka mode=broker case=ready got={got} detail="{detail}"', flush=True)
        if got != 'ok':
            failures.append(f'the broker did not come up: {detail}')
    else:
        for _ in range(30):  # s_server starts in well under a second; wait for its port
            if s_client(f'{spec["names"][0]}:{spec["port"]}', spec['rogue_cafile'], spec['names'][0])[0] == 'ok':
                break
            time.sleep(1)
    if not failures:
        for case, expected, run in cases(spec):
            got, detail = run()
            detail = detail.replace('\n', ' ').replace('"', "'")
            print(f'endpoint=kafka mode={spec["mode"]} case={case} expected={expected} got={got} detail="{detail}"',
                  flush=True)
            if got != expected:
                failures.append(f'{spec["mode"]}/{case}: expected {expected}, got {got}')
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
