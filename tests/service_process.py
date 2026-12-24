"""Real service processes for the start tests: `python -m services.X` and one synthetic Keystone over TLS."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests.integration import checkpoint1_swift
from tests.keystone_fixtures import (MODULE, OTHER_MODULE, PROJECT, SERVICE_PROJECT, FakeKeystone, module_scopes,
                                     private_json, service_map)

ROOT = Path(__file__).resolve().parents[1]
TRACE = 'synthetic-start-trace'


def free_port():
    with closing(socket.socket()) as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Process:
    def __init__(self, module, environment, *arguments):
        self.log = tempfile.TemporaryFile('w+')
        # Nothing of this machine's environment reaches the service, except where programs are.
        self.child = subprocess.Popen([sys.executable, '-B', '-m', module, *arguments], cwd=ROOT,
                                      env={'PATH': os.environ['PATH'], **environment},
                                      stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT)

    def output(self):
        self.log.seek(0)
        return self.log.read()

    def terminate(self, timeout=20):
        if self.child.poll() is None:
            self.child.send_signal(signal.SIGTERM)
        return self.child.wait(timeout)

    def close(self):
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait(10)
        self.log.close()


@unittest.skipUnless(hasattr(os, 'O_PATH'), 'Linux credential policy')
class ServiceProcessCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        ca, server = checkpoint1_swift.make_tls(self.folder)
        self.keystone = keystone = FakeKeystone()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                reply = keystone.handle(self.command, self.path.removeprefix('/v3'), dict(self.headers), body)
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(reply.body)))
                self.end_headers()
                self.wfile.write(reply.body)

            do_GET = do_POST = answer

        listener = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(server / 'server.crt'), str(server / 'server.key'))
        listener.socket = tls.wrap_socket(listener.socket, server_side=True)
        thread = threading.Thread(target=listener.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.listener, self.keystone_running = listener, True
        self.addCleanup(thread.join)
        self.addCleanup(self.stop_keystone)
        for application in (keystone.validation, keystone.attendance_service):
            application['auth_url'] = f'https://127.0.0.1:{listener.server_port}/v3'
        self.settings = {
            'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': self.private('validation.json', keystone.validation),
            'CIRRUS_KEYSTONE_CA_FILE': str(ca),
            'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': SERVICE_PROJECT,
            'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': self.private('scopes.json', {
                **module_scopes(), OTHER_MODULE: {'project_id': PROJECT, 'required_role': 'other-teachers'}}),
            'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': self.private('services.json', service_map()),
        }

    def private(self, name, document):
        return private_json(self.folder, name, document)

    def stop_keystone(self):
        if self.keystone_running:
            self.keystone_running = False
            self.listener.shutdown()
            self.listener.server_close()

    def spawn(self, module, settings, *arguments):
        if module == 'services.students':
            try:
                import psycopg  # noqa: F401
            except ImportError:
                self.skipTest('Students needs psycopg and libpq (services/students/requirements.lock)')
        process = Process(module, settings, *arguments)
        self.addCleanup(process.close)
        return process

    def start(self, module, settings, port, *arguments):
        process = self.spawn(module, settings, *arguments)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.child.poll() is not None:
                self.fail('the service stopped at its start:\n' + process.output())
            try:
                self.request(port, '/healthz')
                return process
            except OSError:
                time.sleep(0.05)
        self.fail('the service does not listen:\n' + process.output())

    def request(self, port, path, bearer=None, method='GET', body=None):
        headers = {}
        if bearer is not None:
            headers = {'Authorization': 'Bearer ' + bearer, 'X-Correlation-ID': TRACE,
                       'Idempotency-Key': 'synthetic-key', 'Content-Type': 'application/json'}
        with closing(HTTPConnection('127.0.0.1', port, timeout=30)) as connection:
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    def secrets(self):
        """Every value that must never be printed: credentials, bearers, IDs and the Keystone URL."""
        values = {self.keystone.validation['auth_url'], MODULE, *self.keystone.tokens, *self.keystone.passwords,
                  *(entry[0] for entry in self.keystone.passwords.values())}
        for name, entry in self.keystone.applications.items():
            values |= {name, entry[0], entry[1]}
        return values

    def assert_no_secret(self, text, *more):
        for value in self.secrets() | set(more):
            self.assertNotIn(value, text)

    def assert_refused(self, module, settings, expected, *more):
        process = self.spawn(module, settings)
        code, output = process.child.wait(60), process.output()
        self.assertEqual(code, 1, output)
        # One line: no traceback, and nothing listened.
        self.assertRegex(output, r'\A(Auth|Students) cannot start: [^\n]+\n\Z')
        self.assertIn(expected, output)
        self.assert_no_secret(output, *more)
