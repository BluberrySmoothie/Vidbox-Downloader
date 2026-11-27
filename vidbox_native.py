"""One reusable Windows HTTP worker, with bounded-memory file responses."""
import atexit
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import weakref


class NativeHttpError(Exception):
    pass


class NativeCancelled(NativeHttpError):
    pass


class TemporaryBody(io.BufferedReader):
    def __init__(self, path):
        self.path = Path(path)
        super().__init__(io.FileIO(self.path, 'rb'), buffer_size=65536)

    def close(self):
        try:
            super().close()
        finally:
            self.path.unlink(missing_ok=True)


class NativeHttpWorker:
    def __init__(self, shell, root):
        self.shell = shell
        self.root = Path(root)
        self.process = None
        self.directory = None
        self.lock = threading.Lock()
        self.responses = None
        self.open_bodies = weakref.WeakSet()
        self.start_count = 0

    @staticmethod
    def _read_responses(process, responses):
        try:
            for line in process.stdout:
                responses.put(line)
        finally:
            responses.put(None)

    def _start(self):
        if self.process and self.process.poll() is None:
            return
        self._stop()
        if self.directory is None:
            self.directory = tempfile.TemporaryDirectory(prefix='vidbox-native-', dir=self.root)
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == 'nt' else 0
        self.process = subprocess.Popen(
            [self.shell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(self.root / 'vidbox-http.ps1'), '-Worker'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', bufsize=1, creationflags=flags)
        self.responses = queue.Queue()
        threading.Thread(target=self._read_responses, args=(self.process, self.responses), daemon=True).start()
        self.start_count += 1

    def _stop(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        process.stdout.close()

    def fetch(self, url, referer=None, range_header=None, cancel=None, method='GET'):
        with self.lock:
            if cancel and cancel.is_set():
                raise NativeCancelled('Request cancelled.')
            self._start()
            with tempfile.NamedTemporaryFile(prefix='body-', suffix='.tmp', dir=self.directory.name, delete=False) as temporary:
                path = Path(temporary.name)
            try:
                payload = {'url': url, 'referer': referer, 'range': range_header, 'output': str(path), 'method': method}
                self.process.stdin.write(json.dumps(payload, ensure_ascii=True) + '\n')
                self.process.stdin.flush()
                deadline = time.monotonic() + 35
                while True:
                    if cancel and cancel.is_set():
                        self._stop()
                        raise NativeCancelled('Request cancelled.')
                    if time.monotonic() >= deadline:
                        self._stop()
                        raise NativeHttpError('The Windows HTTP request timed out.')
                    try:
                        line = self.responses.get(timeout=0.2)
                        break
                    except queue.Empty:
                        continue
                if line is None:
                    self._stop()
                    raise NativeHttpError('The Windows HTTP worker stopped unexpectedly.')
                result = json.loads(line.lstrip('\ufeff'))
                status = result.get('status', 0)
                if status not in (200, 206):
                    raise NativeHttpError(f'The Windows HTTP client returned HTTP {status or "connection failure"}.')
                body = TemporaryBody(path)
                self.open_bodies.add(body)
                return body, status, result.get('headers', {})
            except (ValueError, BrokenPipeError, OSError) as error:
                self._stop()
                path.unlink(missing_ok=True)
                raise NativeHttpError('Could not read the Windows HTTP worker response.') from error
            except NativeHttpError:
                path.unlink(missing_ok=True)
                raise
            except BaseException:
                self._stop()
                path.unlink(missing_ok=True)
                raise

    def close(self):
        with self.lock:
            self._stop()
            for body in list(self.open_bodies):
                body.close()
            if self.directory:
                self.directory.cleanup()
                self.directory = None


_shared_worker = None
_shared_lock = threading.Lock()


def get_worker(shell, root):
    global _shared_worker
    with _shared_lock:
        if _shared_worker is None:
            _shared_worker = NativeHttpWorker(shell, root)
            atexit.register(_shared_worker.close)
        return _shared_worker


def close_worker():
    with _shared_lock:
        if _shared_worker:
            _shared_worker.close()
