"""S03-17 sample HTTPS endpoint: what a CIRRUS HTTP service looks like with TLS on.

    python3 sample_https_server.py --port 8443 --cert server.pem --key server.key

Serves only TLS 1.2+ on one port (there is no plain-HTTP listener at all) and answers
GET /healthz with 200. Standard library only, like the services' HTTP adapters.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_probe  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, body = (200, b'ok\n') if self.path == '/healthz' else (404, b'not found\n')
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Strict-Transport-Security', 'max-age=31536000')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TLSServer(ThreadingHTTPServer):
    """Hands each accepted connection to TLS; a failed handshake only drops that connection."""
    daemon_threads = True

    def __init__(self, address, context):
        super().__init__(address, Handler)
        self.context = context

    def get_request(self):
        sock, address = super().get_request()
        return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

    def finish_request(self, request, client_address):
        request.settimeout(10)
        request.do_handshake()
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        pass  # plaintext and untrusted clients end here; the server keeps serving


def serve(port, certfile, keyfile, host='0.0.0.0'):
    return TLSServer((host, port), tls_probe.server_context(certfile, keyfile))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=8443)
    parser.add_argument('--cert', required=True)
    parser.add_argument('--key', required=True)
    args = parser.parse_args(argv)
    serve(args.port, args.cert, args.key).serve_forever()


if __name__ == '__main__':
    main()
