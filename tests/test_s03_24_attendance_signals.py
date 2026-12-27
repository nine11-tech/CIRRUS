"""Subprocess checks for release-mode shutdown and safe startup diagnostics."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest


CHILD = r'''
import os, sys, types
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from services.attendance import __main__ as app
root = Path(os.environ['SIGNAL_TEST_DIR'])
def mark(name):
    (root / name).write_text('yes')
class Producer:
    def produce(self, *args, **kwargs): pass
    def flush(self, timeout): mark('flushed')
class Publisher:
    producer = Producer()
class Server(HTTPServer):
    def serve_forever(self, **kwargs):
        mark('ready')
        super().serve_forever(**kwargs)
def server(address, *args, **kwargs):
    return Server(address, BaseHTTPRequestHandler)
def dispatch(producer, connect, stop):
    stop.wait()
    mark('joined')
def finalization(connect, publisher):
    mark('ready')
    return False
app.attendance_server = server
app.run_outbox = dispatch
app.dispatch_finalization = finalization
module = types.ModuleType('signal_fixture')
module.http = lambda: {'connect': None, 'validator': None, 'dependencies': None,
                       'project_id': 'synthetic', 'upload_service': object(), 'photo_producer': Producer()}
module.outbox = lambda: {'connect': None, 'publisher': Publisher()}
def failure():
    if os.environ['FAILURE'] == 'safe':
        raise app.startup.StartupError('known safe configuration error')
    if os.environ['FAILURE'] == 'fixed':
        raise ValueError('Swift credential file is invalid')
    raise ValueError('secret-value')
module.failure = failure
sys.modules['signal_fixture'] = module
mode = os.environ['MODE']
sys.argv = ['attendance', '--factory', 'signal_fixture:' + mode, '--mode', 'outbox' if mode == 'outbox' else 'http',
            '--port', '0']
app.runtime_main()
'''


@unittest.skipUnless(hasattr(signal, 'SIGTERM') and os.name == 'posix', 'POSIX signals required')
class SignalTests(unittest.TestCase):
    def test_http_and_finalizer_stop_on_both_signals(self):
        for mode in ('http', 'outbox'):
            for sig in (signal.SIGTERM, signal.SIGINT):
                with self.subTest(mode=mode, signal=sig), tempfile.TemporaryDirectory() as directory:
                    env = dict(os.environ, SIGNAL_TEST_DIR=directory, MODE=mode)
                    process = subprocess.Popen([sys.executable, '-c', CHILD], env=env,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    try:
                        deadline = time.monotonic() + 15
                        while not (Path(directory) / 'ready').exists() and process.poll() is None:
                            if time.monotonic() > deadline:
                                self.fail('child did not become ready')
                            time.sleep(0.05)
                        self.assertIsNone(process.poll())
                        process.send_signal(sig)
                        _, err = process.communicate(timeout=20)
                        self.assertEqual(process.returncode, 0, err.decode(errors='replace'))
                        self.assertTrue((Path(directory) / 'flushed').exists())
                        if mode == 'http':
                            self.assertTrue((Path(directory) / 'joined').exists())
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.communicate()

    def test_diagnostics_expose_only_known_safe_errors(self):
        for failure in ('safe', 'fixed', 'unexpected'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                env = dict(os.environ, SIGNAL_TEST_DIR=directory, MODE='failure', FAILURE=failure)
                result = subprocess.run([sys.executable, '-c', CHILD], env=env, capture_output=True, text=True,
                                        timeout=15, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn('secret-value', result.stderr)
                expected = {'safe': 'known safe configuration error', 'fixed': 'Swift credential file is invalid',
                            'unexpected': 'Attendance dependency unavailable'}
                self.assertIn(expected[failure], result.stderr)
