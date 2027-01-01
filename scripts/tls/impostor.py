"""S03-17 impostor: a man in the middle with a certificate from the untrusted rogue CA.

    python3 impostor.py --cert rogue.pem --key rogue.key --cafile ca.pem \
        LISTEN_PORT=PROTOCOL:UPSTREAM_HOST:UPSTREAM_PORT ...

Clients connect to the impostor as if it were the real endpoint. It terminates their TLS with
the rogue certificate, opens its own verified TLS connection to the real endpoint and relays
bytes both ways. A client that verifies certificates must refuse it; a client that does not
gets a working connection, which is how the check proves a non-verifying client is caught.
For PostgreSQL it answers the SSLRequest (and declines GSSENCRequest) on both sides.
"""
import argparse
from pathlib import Path
import select
import socket
import socketserver
import ssl
import struct
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_probe  # noqa: E402


def relay(first, second, idle=30):
    """Copy bytes both ways until either side closes or both stay silent for `idle` seconds.

    One thread and non-blocking sockets: an OpenSSL connection must not be read and written
    from two threads at once, and a blocking read can stall on a TLS 1.3 session ticket."""
    peer = {first: second, second: first}
    for sock in peer:
        sock.setblocking(False)
    while True:
        ready = [sock for sock in peer if sock.pending()] or select.select(list(peer), [], [], idle)[0]
        if not ready:
            return
        for sock in ready:
            try:
                data = sock.recv(65536)
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                continue
            if not data:
                return
            target = peer[sock]
            target.settimeout(idle)
            target.sendall(data)
            target.setblocking(False)


def accept_postgres_tls_request(sock):
    """Read the client's pre-TLS requests; True once it asked for TLS and was told yes."""
    while True:
        length, code = struct.unpack('!ii', tls_probe.recv_exact(sock, 8))
        if length != 8:
            return False
        if code == tls_probe.PG_GSSENC_REQUEST:
            sock.sendall(b'N')
            continue
        if code == tls_probe.PG_SSL_REQUEST:
            sock.sendall(b'S')
            return True
        return False


def make_handler(protocol, upstream, server_tls, client_tls):
    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            raw = self.request
            raw.settimeout(30)
            downstream = up = None
            try:
                if protocol == 'postgres' and not accept_postgres_tls_request(raw):
                    return
                downstream = server_tls.wrap_socket(raw, server_side=True)
                up = socket.create_connection(upstream, timeout=30)
                if protocol == 'postgres' and not tls_probe.postgres_ssl_request(up):
                    return
                up = client_tls.wrap_socket(up, server_hostname=upstream[0])
                relay(downstream, up)
            except (OSError, EOFError, struct.error):
                return
            finally:
                for sock in (downstream, up):
                    if sock is not None:
                        sock.close()
    return Relay


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(port, protocol, upstream, server_tls, client_tls, host='0.0.0.0'):
    return Server((host, port), make_handler(protocol, upstream, server_tls, client_tls))


def parse_route(text):
    listen, rest = text.split('=', 1)
    protocol, host, port = rest.split(':')
    if protocol not in ('http', 'kafka', 'postgres'):
        raise argparse.ArgumentTypeError(f'unknown protocol {protocol}')
    return int(listen), protocol, (host, int(port))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cert', required=True)
    parser.add_argument('--key', required=True)
    parser.add_argument('--cafile', required=True, help='CA the impostor trusts for its upstream side')
    parser.add_argument('routes', nargs='+', type=parse_route)
    args = parser.parse_args(argv)
    server_tls = tls_probe.server_context(args.cert, args.key)
    client_tls = tls_probe.client_context(args.cafile)
    servers = [serve(port, protocol, upstream, server_tls, client_tls) for port, protocol, upstream in args.routes]
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == '__main__':
    main()
