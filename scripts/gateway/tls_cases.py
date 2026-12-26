"""S03-17 gateway certificate cases, run inside the probe container of make gateway-tls-check.

    python3 tls_cases.py wait SPEC_JSON     wait until the gateway routes a TLS request
    python3 tls_cases.py run SPEC_JSON      one line per case; exit 1 on any difference

The client is scripts/tls/tls_probe.py's client_context(): it trusts the CIRRUS gateway CA
only (no system CAs) and checks the host name or IP address, as teacher-web's browser and
the burst uploader must. SPEC_JSON:

  {"variant": "default" | "ip" | "forged", "cafile": PATH, "certfile": PATH (the certificate
   the gateway should serve), "ip": ADDRESS, "name": NAME (resolves to the gateway; the CA
   is IP-only, so no valid certificate has it), "port": 443, "closed_ports": [80, ...],
   "mutant": null | "no-hostname" | "no-verify"}

Variants: "default" is Traefik without the TLSStore (it serves its self-signed TRAEFIK DEFAULT
CERT); "ip" serves the gateway certificate, whose only SAN is the gateway's IP address;
"forged" a certificate signed by hand with the CIRRUS CA key, outside gateway-cert.sh, for
the gateway's IP and NAME: the CA's name constraints must make a client refuse it either way.
Outcomes are tls_probe's (ok, untrusted, mismatch, rejected, refused, served,
unreachable, ...) plus, for the served certificate, ours / traefik-default / other, and for
plain HTTP on the TLS port, gateway-404 (Traefik's own 404; no backend was reached).
A mutant swaps in a broken client, so the cases it should break can be seen failing.
"""
import hashlib
import json
from pathlib import Path
import ssl
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_probe  # noqa: E402

TRAEFIK_DEFAULT = b'TRAEFIK DEFAULT CERT'
TRAEFIK_404 = b'404 page not found'


def pem_fingerprint(path):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(path).read_text())).hexdigest()


def served_certificate(host, port, sni, expected_sha256, timeout=tls_probe.TIMEOUT):
    """Which certificate the gateway serves for this SNI (None: no SNI, as for an IP)."""
    sock, failure = tls_probe.connect(host, port, timeout)
    if failure:
        return failure
    with sock:
        try:
            with tls_probe.unverified_context().wrap_socket(sock, server_hostname=sni) as tls:
                der = tls.getpeercert(binary_form=True)
        except (ssl.SSLError, OSError) as error:
            return 'refused', f'{type(error).__name__}: {error}'
    digest = hashlib.sha256(der).hexdigest()
    if digest == expected_sha256:
        return 'ours', f'sha256 {digest[:16]}'
    if TRAEFIK_DEFAULT in der:
        return 'traefik-default', f'TRAEFIK DEFAULT CERT, sha256 {digest[:16]}'
    return 'other', f'sha256 {digest[:16]}'


def plain_on_tls_port(host, port, timeout=tls_probe.TIMEOUT):
    """Plain HTTP to the TLS entry point. Traefik answers it with its own 404 (it has no
    plain-HTTP router there); anything a backend answers would be 'served'."""
    sock, failure = tls_probe.connect(host, port, timeout)
    if failure:
        return failure
    with sock:
        try:
            sock.sendall(f'GET /healthz HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
            data = b''
            while len(data) < 4096:
                chunk = sock.recv(4096 - len(data))
                if not chunk:
                    break
                data += chunk
        except OSError as error:
            return 'refused', f'{type(error).__name__}: {error}'
    line = data.split(b'\r\n', 1)[0].decode(errors='replace')
    if not data.startswith(b'HTTP/'):
        return 'refused', f'no HTTP answer ({len(data)} bytes)'
    if line.split()[1:2] == ['404'] and data.rstrip().endswith(TRAEFIK_404):
        return 'gateway-404', line
    return 'served', line


def apply_mutant(name):
    """Replace the verifying client with a broken one (to show the cases catch it)."""
    if name is None:
        return
    strict = tls_probe.client_context
    if name == 'no-hostname':
        def client_context(cafile):
            context = strict(cafile)
            context.check_hostname = False
            return context
    elif name == 'no-verify':
        def client_context(cafile):
            return tls_probe.unverified_context()
    else:
        raise ValueError(f'unknown mutant {name}')
    tls_probe.client_context = client_context


def cases(spec):
    """(case, expected, probe). client_context is looked up at call time (see apply_mutant)."""
    ip, name, port = spec['ip'], spec['name'], spec['port']
    ca, variant = spec['cafile'], spec['variant']
    ours = pem_fingerprint(spec['certfile'])

    def tls(host):
        return lambda: tls_probe.probe_tls(host, port, tls_probe.client_context(ca), 'http')

    if variant == 'default':
        out = [('trusted-ip', 'untrusted', tls(ip)), ('by-name', 'untrusted', tls(name)),
               # Negative control: the route works for a client that verifies nothing, so the
               # refusals above come from the client's verification, not from a dead gateway.
               ('control-no-verify', 'ok',
                lambda: tls_probe.probe_tls(ip, port, tls_probe.unverified_context(), 'http'))]
        served = 'traefik-default'
    elif variant == 'ip':
        # Clients open the gateway by its IP. By a name that resolves to it, they refuse it.
        out = [('trusted-ip', 'ok', tls(ip)), ('by-name', 'mismatch', tls(name))]
        served = 'ours'
    elif variant == 'forged':
        # Signed by the CIRRUS CA for the right IP, but also for a DNS name: the CA permits no
        # DNS name, so the chain fails (verify error 47), whichever way the client connects.
        out = [('forged-ip', 'rejected', tls(ip)), ('forged-by-name', 'rejected', tls(name))]
        served = 'ours'
    else:
        raise ValueError(f'unknown variant {variant}')
    # Whatever the client sends as SNI (none for an IP, the gateway's name, a name Traefik
    # has no certificate for), the gateway serves the same certificate.
    for case, sni in (('served-no-sni', None), ('served-sni-name', name), ('served-sni-unknown', 'unknown.' + name)):
        out.append((case, served, lambda sni=sni: served_certificate(ip, port, sni, ours)))
    out.append((f'plaintext-{port}', 'gateway-404', lambda: plain_on_tls_port(ip, port)))
    for closed in spec['closed_ports']:
        out.append((f'plaintext-{closed}', 'unreachable',
                    lambda closed=closed: tls_probe.probe_plain(ip, closed, 'http', timeout=3)))
    return out


def run(spec, out=sys.stdout):
    apply_mutant(spec.get('mutant'))
    failures = []
    for case, expected, probe in cases(spec):
        got, detail = probe()
        print(f'variant={spec["variant"]} case={case} expected={expected} got={got} detail="{detail}"',
              file=out, flush=True)
        if got != expected:
            failures.append(f'{spec["variant"]}/{case}: expected {expected}, got {got} ({detail})')
    return failures


def wait(spec, timeout=90, sleep=time.sleep):
    """Until the route answers through TLS. The file provider loads routes and store together."""
    deadline = time.monotonic() + timeout
    while True:
        got, detail = tls_probe.probe_tls(spec['ip'], spec['port'], tls_probe.unverified_context(), 'http', timeout=5)
        if got == 'ok':
            print(f'ready variant={spec["variant"]} {detail}', flush=True)
            return
        if time.monotonic() > deadline:
            raise SystemExit(f'FAIL: gateway not ready within {timeout} s: {got} {detail}')
        sleep(1)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ('wait', 'run'):
        raise SystemExit('usage: tls_cases.py (wait|run) SPEC_JSON')
    spec = json.loads(argv[1])
    if argv[0] == 'wait':
        wait(spec)
        return 0
    failures = run(spec)
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
