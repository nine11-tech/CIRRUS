"""Kafka client TLS settings shared by the services (S03-17).

`CIRRUS_KAFKA_CA_FILE` names a PEM CA bundle. When it is set, every Kafka client the services
build connects over TLS only, verifies the broker's certificate against that bundle and checks
the broker's host name. When it is not set, the clients connect in plaintext, as the local
Compose stack and the tests do. The Kubernetes chart sets it for every Kafka client, and its
broker has no plaintext listener on the network, so a release cannot fall back to plaintext.

A setting that is present but unusable (empty, relative, missing, not a regular file, too large
or without a PEM certificate) raises ValueError at startup instead of connecting without TLS.
"""
import os
import stat

CA_FILE_NAME = 'CIRRUS_KAFKA_CA_FILE'
MAX_CA_BYTES = 1024 * 1024
PEM_CERTIFICATE = b'-----BEGIN CERTIFICATE-----'


def _problem():
    return ValueError(f'{CA_FILE_NAME} must name a readable PEM CA bundle (absolute path)')


def client_settings(environ=None):
    """librdkafka settings to merge into a Producer, Consumer or AdminClient config."""
    environ = os.environ if environ is None else environ
    path = environ.get(CA_FILE_NAME)
    if path is None:
        return {}
    if (not isinstance(path, str) or not path or path != path.strip() or not os.path.isabs(path)
            or any(ord(c) < 32 or ord(c) == 127 for c in path)):
        raise _problem()
    try:
        # stat() follows links: a ConfigMap volume serves each key as a link into ..data.
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CA_BYTES:
            raise _problem()
        with open(path, 'rb') as stream:
            content = stream.read(MAX_CA_BYTES + 1)
    except OSError:
        raise _problem() from None
    if len(content) > MAX_CA_BYTES or PEM_CERTIFICATE not in content:
        raise _problem()
    return {
        'security.protocol': 'ssl',
        'ssl.ca.location': path,
        'enable.ssl.certificate.verification': True,
        'ssl.endpoint.identification.algorithm': 'https',
    }
