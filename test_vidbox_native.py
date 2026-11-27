"""Resource checks for the shared HTTP worker and temporary streamed bodies."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
import unittest

import vidbox_downloader as core
from vidbox_native import NativeHttpWorker, NativeHttpError, NativeCancelled, TemporaryBody


@unittest.skipUnless(core.Http().shell, 'Native Windows HTTP client required')
class NativeWorkerTests(unittest.TestCase):
    def setUp(self):
        self.payload = bytes(range(256)) * 256
        payload = self.payload
        self.wait_started = threading.Event()
        wait_started = self.wait_started
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/slow':
                    wait_started.set()
                    time.sleep(2)
                status = 403 if self.path == '/refused' else 200
                body = b'' if status == 403 else payload
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'text/html')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = f'http://127.0.0.1:{self.server.server_port}'
        self.worker = NativeHttpWorker(core.Http().shell, core.ROOT)

    def tearDown(self):
        self.worker.close()
        self.server.shutdown()
        self.server.server_close()

    def test_many_requests_reuse_one_process_and_preserve_binary(self):
        pid = None
        for _ in range(8):
            body, status, headers = self.worker.fetch(self.address + '/segment')
            self.assertIsInstance(body, TemporaryBody)
            self.assertEqual(status, 200)
            self.assertEqual(headers['Content-Length'], str(len(self.payload)))
            path = body.path
            self.assertTrue(path.is_file())
            with body:
                self.assertEqual(body.read(), self.payload)
            self.assertFalse(path.exists())
            pid = pid or self.worker.process.pid
            self.assertEqual(self.worker.process.pid, pid)
        self.assertEqual(self.worker.start_count, 1, 'Segment requests must not launch a process each time')

    def test_http_failure_keeps_worker_usable(self):
        with self.assertRaisesRegex(NativeHttpError, '403'):
            self.worker.fetch(self.address + '/refused')
        body, _, _ = self.worker.fetch(self.address + '/segment')
        body.close()
        self.assertEqual(self.worker.start_count, 1)
        self.assertEqual(list(Path(self.worker.directory.name).iterdir()), [])

    def test_close_stops_worker_and_cleans_open_response(self):
        body, _, _ = self.worker.fetch(self.address + '/segment')
        process, path = self.worker.process, body.path
        self.worker.close()
        self.assertIsNotNone(process.poll())
        self.assertTrue(body.closed)
        self.assertFalse(path.exists())
        self.assertIsNone(self.worker.directory)

    def test_cancel_stops_inflight_request_and_worker(self):
        cancel = threading.Event()
        def cancel_request():
            self.wait_started.wait(timeout=5)
            cancel.set()
        threading.Thread(target=cancel_request, daemon=True).start()
        with self.assertRaises(NativeCancelled):
            self.worker.fetch(self.address + '/slow', cancel=cancel)
        self.assertIsNone(self.worker.process)


if __name__ == '__main__':
    unittest.main()
