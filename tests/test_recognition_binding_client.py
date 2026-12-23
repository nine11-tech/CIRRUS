"""Real TLS tests for the Attendance binding boundary; no credentials leave loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import ssl
import socket
from unittest.mock import patch
import tempfile
import threading
import unittest

from services.recognition.api import APIError
from services.recognition.bindings import AttendanceBindings
from test_checkpoint1_devstack import swift


@unittest.skipUnless(shutil.which('openssl'), 'TLS fixtures require OpenSSL')
class BindingTLSClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.ca, cert_dir = swift.make_tls(Path(cls.temp.name))
        owner = cls
        cls.mode = 'ok'
        cls.requests = []
        cls.redirect_hits = []
        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                owner.redirect_hits.append(self.headers.get('Authorization'))
                self.send_response(200)
                self.end_headers()
        cls.redirect_server = ThreadingHTTPServer(('127.0.0.1', 0), RedirectHandler)
        cls.redirect_thread = threading.Thread(target=cls.redirect_server.serve_forever, daemon=True)
        cls.redirect_thread.start()
        cls.addClassCleanup(cls.redirect_server.server_close)
        cls.addClassCleanup(cls.redirect_server.shutdown)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                owner.requests.append(self.path)
                if owner.mode == 'redirect':
                    self.send_response(302)
                    self.send_header('Location', f'http://127.0.0.1:{owner.redirect_server.server_address[1]}/steal')
                    self.end_headers()
                    return
                if owner.mode == 'denied':
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                session = {'session_id': 'session', 'module_id': 'module', 'snapshot_id': 'snapshot',
                           'roster_version': 1, 'state': 'draft', 'revision': 1}
                photo = {'photo_id': 'photo', 'session_id': 'session', 'snapshot_id': 'snapshot',
                         'roster_version': 1, 'correlation_id': 'upload', 'state': 'stored'}
                if owner.mode == 'drift':
                    photo['snapshot_id'] = 'wrong'
                document = {'items': [photo] * (2 if owner.mode == 'duplicate' else 1)} if self.path.endswith('/photos') else session
                self.wfile.write(json.dumps(document).encode())
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert_dir / 'server.crt'), str(cert_dir / 'server.key'))
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.url = f'https://127.0.0.1:{cls.server.server_address[1]}/api/v1/attendance'

    def setUp(self):
        type(self).mode = 'ok'
        type(self).requests = []
        type(self).redirect_hits = []

    def client(self, url=None, ca=None):
        return AttendanceBindings(url or self.url, cafile=str(ca or self.ca), bearer_source=lambda: 'synthetic-service')

    def test_verified_session_photo_binding(self):
        result = self.client().resolve('session', 'photo', 'poll')
        self.assertEqual(result['module_id'], 'module')
        self.assertEqual(result['correlation_id'], 'upload')

    def test_redirect_unavailable_duplicate_and_binding_drift_fail_closed(self):
        for mode, status in (('redirect', 503), ('denied', 503), ('duplicate', 503), ('drift', 409)):
            type(self).mode = mode
            with self.subTest(mode=mode), self.assertRaises(APIError) as error:
                self.client().resolve('session', 'photo', 'poll')
            self.assertEqual(error.exception.status, status)
        self.assertEqual(type(self).redirect_hits, [])

    def test_wrong_certificate_hostname_and_plaintext_rejected(self):
        resolve = socket.getaddrinfo
        def local_address(host, *args, **kwargs):
            return resolve('127.0.0.1' if host == 'wrong-name.invalid' else host, *args, **kwargs)
        with patch('socket.getaddrinfo', side_effect=local_address), self.assertRaises(APIError):
            self.client(url=self.url.replace('127.0.0.1', 'wrong-name.invalid')).resolve('session', 'photo', 'poll')
        with self.assertRaises(ValueError):
            self.client(url=self.url.replace('https:', 'http:'))
