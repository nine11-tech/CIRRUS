"""S03-17 gateway certificate check: the pinned Traefik with the default TLSStore, in containers.

    python3 scripts/gateway/gateway_tls_check.py [--mutant NAME]     (make gateway-tls-check)

Needs Docker and the pinned images in infrastructure/versions.toml; nothing else on the host.

1. scripts/tls/gateway-cert.sh runs in the pinned Python image (no network, read-only, as
   nobody). It makes the IP-only CIRRUS gateway CA for the gateway's IP and the gateway
   certificate for that IP. Then, outside the script, openssl signs a "forged" certificate by
   hand with the CA key, for the IP and a DNS name. It streams back a tar with the CA
   certificate and the two certificates and keys; the CA key never leaves that container, and
   nothing is written to the host disk.
2. On a private internal Docker network, at a fixed address, the pinned Traefik with
   infrastructure/kubernetes/gateway/check-tls/ (websecure on :443 only), in front of the S03-18
   sample backend. It runs three times:
     default  without the TLSStore: Traefik serves its self-signed TRAEFIK DEFAULT CERT;
     ip       the TLSStore with the gateway certificate;
     forged   the TLSStore with the forged certificate.
3. scripts/gateway/tls_cases.py, in a probe container that has only the CA certificate:
   a client trusting only that CA refuses the default certificate and accepts ours by IP;
   by a name that resolves to the gateway it refuses ours; it refuses the forged certificate
   by IP and by name (the CA permits no DNS name); whatever SNI the client sends, the
   gateway serves the same certificate; plain HTTP on :80 finds no listener.
4. Every container and the network are removed, also on failure.

--mutant breaks one thing on purpose; the check must then FAIL:
  no-store     the ip run without the TLSStore (as if tlsstore.yaml were missing)
  wrong-cert   the ip run serves the forged certificate (outside the CA's constraints)
  listen-80    Traefik also has a plain-HTTP entry point on :80
  no-hostname  the client does not check the host name or IP address
  no-verify    the client verifies nothing
Exit 0 = PASS, 1 = FAIL, 2 = Docker problem.
"""
import argparse
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / 'infrastructure/kubernetes/gateway/check-tls'
GATEWAY_SCRIPTS = ROOT / 'scripts/gateway'
TLS_SCRIPTS = ROOT / 'scripts/tls'
NOBODY = 65534
HARDENING = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--pids-limit', '128']
NAME = 'gateway.cirrus.test'  # resolves to the gateway; the IP-only CA permits no DNS name
PORT, CLOSED_PORTS = 443, [80, 8000, 8443]  # 8000/8443: where the k3s chart's Traefik listens
VARIANTS = ('default', 'ip', 'forged')
MUTANTS = ('no-store', 'wrong-cert', 'listen-80', 'no-hostname', 'no-verify')
LISTEN_80 = '\n[entryPoints.web]\n  address = ":80"\n'
TIMEOUT = 180


def image(name):
    manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return manifest['images'][name]['target']


def docker(*args, data=None, check=True, timeout=TIMEOUT):
    result = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=timeout, check=False)
    if check and result.returncode:
        raise RuntimeError(f'docker {args[0]} failed: {result.stderr.decode(errors="replace").strip()}')
    return result


def tar_of(files, uid):
    """A tar of {path: (bytes, mode)} owned by uid, with its directories (mode 0755)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        directories = set()
        for path in files:
            parent = Path(path).parent
            while str(parent) != '.':
                directories.add(str(parent))
                parent = parent.parent
        for path in sorted(directories):
            info = tarfile.TarInfo(path)
            info.type, info.mode, info.uid, info.gid = tarfile.DIRTYPE, 0o755, uid, uid
            tar.addfile(info)
        for path, (data, mode) in sorted(files.items()):
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.uid, info.gid = len(data), mode, uid, uid
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def untar(data):
    """{relative path: bytes} of the regular files in a tar."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[member.name.removeprefix('./')] = tar.extractfile(member).read()
    return files


WANTED = ('ca/ca.pem', 'ip/tls.crt', 'ip/tls.key', 'forged/tls.crt', 'forged/tls.key')


def certificate_script(ip):
    """The shell run in the generator container. Only WANTED leaves it: never ca/ca.key."""
    forged_ext = ('basicConstraints=critical,CA:FALSE\\nkeyUsage=critical,digitalSignature\\n'
                  f'extendedKeyUsage=serverAuth\\nsubjectAltName=IP:{ip},DNS:{NAME}\\n')
    return ('set -eu; cd /tmp; mkdir ca ip forged; '
            f'sh /tls/gateway-cert.sh ca ca IP:{ip} >&2; '
            f'sh /tls/gateway-cert.sh issue ca ip IP:{ip} >&2; '
            # By hand, with the CA key, past every check of the script: the client must refuse it.
            'openssl req -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -subj /CN=forged '
            '-keyout forged/tls.key -out forged/tls.csr 2>/dev/null; '
            f'printf "{forged_ext}" > forged/tls.ext; '
            'openssl x509 -req -in forged/tls.csr -CA ca/ca.pem -CAkey ca/ca.key -sha256 -days 1 '
            '-extfile forged/tls.ext -out forged/tls.crt 2>/dev/null; '
            f'tar -cf - {" ".join(WANTED)}')


def generate_certificates(prefix, ip):
    # The pinned Python image has no git and no clone, so the script's git check is waived.
    result = docker('run', '--rm', '--name', f'{prefix}-ca', '--network', 'none', '--read-only',
                    '-e', 'CIRRUS_CERT_NO_GIT=1',
                    '--tmpfs', '/tmp:mode=1777', '--user', f'{NOBODY}:{NOBODY}', *HARDENING,
                    '-v', f'{TLS_SCRIPTS}:/tls:ro', image('python'), 'sh', '-c', certificate_script(ip))
    files = untar(result.stdout)
    if sorted(files) != sorted(WANTED):
        raise RuntimeError(f'gateway-cert.sh produced {sorted(files)}, expected {sorted(WANTED)}')
    return files


def gateway_files(variant, certs, mutant):
    """What the Traefik container gets: the check config, and for ip/forged the store and certificate."""
    static = (CONFIG / 'traefik.toml').read_text(encoding='utf-8')
    if mutant == 'listen-80':
        static += LISTEN_80
    files = {'config/traefik.toml': (static.encode(), 0o644),
             'config/dynamic/routes.toml': ((CONFIG / 'routes.toml').read_bytes(), 0o644)}
    if variant == 'default' or (variant == 'ip' and mutant == 'no-store'):
        return files
    source = 'forged' if (variant == 'ip' and mutant == 'wrong-cert') else variant
    files['config/dynamic/store.toml'] = ((CONFIG / 'store.toml').read_bytes(), 0o644)
    files['config/certs/tls.crt'] = (certs[f'{source}/tls.crt'], 0o644)
    files['config/certs/tls.key'] = (certs[f'{source}/tls.key'], 0o600)
    return files


def probe_spec(variant, ip, mutant):
    return {'variant': variant, 'cafile': '/tls/ca.pem', 'certfile': f'/tls/{variant}.crt'
            if variant != 'default' else '/tls/ip.crt', 'ip': ip, 'name': NAME, 'port': PORT,
            'closed_ports': CLOSED_PORTS,
            'mutant': mutant if mutant in ('no-hostname', 'no-verify') else None}


class Check:
    def __init__(self, mutant=None):
        self.prefix = f'cirrus-gwtls-{secrets.token_hex(5)}'
        self.network = f'{self.prefix}-net'
        self.mutant = mutant
        self.containers = []
        self.python, self.traefik = image('python'), image('traefik')
        self.ip = None

    def create_network(self):
        """An internal network on a random private /24, so the gateway's address is known
        before its certificate is issued. A subnet already in use is retried."""
        for _ in range(8):
            third = secrets.randbelow(254) + 1
            result = docker('network', 'create', '--internal', '--subnet', f'10.231.{third}.0/24', self.network,
                            check=False)
            if result.returncode == 0:
                self.ip = f'10.231.{third}.10'
                return
        raise RuntimeError(f'no free subnet for the check network: {result.stderr.decode(errors="replace").strip()}')

    def create(self, name, user, files, args, network_args=()):
        """docker create, copy the files in from memory, docker start."""
        container = f'{self.prefix}-{name}'
        self.containers.append(container)
        docker('create', '--name', container, '--user', f'{user}:{user}', '--network', self.network,
               *network_args, *HARDENING, *args)
        if files:
            docker('cp', '-a', '-', f'{container}:/', data=tar_of(files, user))
        docker('start', container)
        return container

    def start(self, certs):
        self.create('backend', NOBODY, {}, [
            '--read-only', '--memory', '64m', '--network-alias', 'backend', '-e', 'CIRRUS_INSTANCE=a',
            '-v', f'{GATEWAY_SCRIPTS}:/app:ro', self.python,
            'python3', '-I', '-B', '/app/sample_backend.py', '--port', '8080'])
        app = {f'app/{name}': (path.read_bytes(), 0o644) for name, path in (
            ('tls_probe.py', TLS_SCRIPTS / 'tls_probe.py'), ('tls_cases.py', GATEWAY_SCRIPTS / 'tls_cases.py'))}
        app.update({'tls/ca.pem': (certs['ca/ca.pem'], 0o644), 'tls/ip.crt': (certs['ip/tls.crt'], 0o644),
                    'tls/forged.crt': (certs['forged/tls.crt'], 0o644)})
        self.probe = self.create('probe', NOBODY, app, ['--memory', '96m', self.python, 'sleep', '3600'])

    def gateway(self, variant, certs):
        name = f'gateway-{variant}'
        # Traefik binds :443 (and :80 for the listen-80 mutant) as nobody, without capabilities.
        return self.create(name, NOBODY, gateway_files(variant, certs, self.mutant), [
            '--memory', '256m', '--ip', self.ip, '--network-alias', NAME,
            '--sysctl', 'net.ipv4.ip_unprivileged_port_start=0', self.traefik,
            '--configFile=/config/traefik.toml'])

    def cases(self, variant, certs):
        gateway = self.gateway(variant, certs)
        try:
            spec = json.dumps(probe_spec(variant, self.ip, self.mutant))
            ready = docker('exec', self.probe, 'python3', '-I', '-B', '/app/tls_cases.py', 'wait', spec, check=False)
            failures = show(ready)
            if failures:
                logs = docker('logs', '--tail', '20', gateway, check=False)
                return failures + [(logs.stdout + logs.stderr).decode(errors='replace').strip()]
            return show(docker('exec', self.probe, 'python3', '-I', '-B', '/app/tls_cases.py', 'run', spec,
                               check=False))
        finally:
            docker('rm', '-f', gateway, check=False)  # the next variant takes the same address

    def cleanup(self):
        for name in reversed(self.containers):
            docker('rm', '-f', name, check=False)
        docker('network', 'rm', self.network, check=False)


def show(result):
    sys.stdout.write(result.stdout.decode(errors='replace'))
    sys.stdout.flush()
    if result.returncode == 0:
        return []
    lines = [line.strip() for line in result.stderr.decode(errors='replace').splitlines()]
    return [line for line in lines if line and line != 'FAIL:'] or [f'exit {result.returncode}']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--mutant', choices=MUTANTS)
    args = parser.parse_args(argv)
    try:
        docker('version', '--format', '{{.Server.Version}}')
    except (OSError, RuntimeError) as error:
        print(f'FAIL: Docker is not available: {error}')
        return 2
    check = Check(args.mutant)
    print(f'gateway={check.traefik}\nclients={check.python}\nrun={check.prefix} mutant={args.mutant}', flush=True)
    failures = []
    try:
        check.create_network()
        certs = generate_certificates(check.prefix, check.ip)
        print(f'certificates: IP-only CA for IP:{check.ip}; the gateway certificate; a forged one '
              f'(IP:{check.ip}, DNS:{NAME}) signed by hand with the CA key', flush=True)
        check.start(certs)
        for variant in VARIANTS:
            failures += check.cases(variant, certs)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as error:
        failures.append(str(error))
    finally:
        check.cleanup()
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures))
    print(f'gateway-tls-check: {"FAIL" if failures else "PASS"}')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
