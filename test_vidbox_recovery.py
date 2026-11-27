"""Integration tests: real HLS downloads with failed segments on a local server."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import vidbox_downloader as tool


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg and ffprobe required')
class RecoveryIntegrationTests(unittest.TestCase):
    def run_download(self, expired=False, transient_status=None, native_only=False, native_fallback=False,
                     cached_empty=False, empty_post_once=False):
        with tempfile.TemporaryDirectory(prefix='vidbox-recovery-', dir=tool.ROOT) as directory:
            root = Path(directory)
            fixture = root / 'fixture'
            fixture.mkdir()
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=12',
                            '-f', 'lavfi', '-i', 'sine=frequency=400:sample_rate=44100', '-t', '4',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '12', '-sc_threshold', '0',
                            '-c:a', 'aac', '-f', 'hls', '-hls_time', '1', '-hls_list_size', '0',
                            '-hls_segment_filename', str(fixture / 'segment-%d.ts'), str(fixture / 'quality.m3u8')],
                           check=True, capture_output=True, timeout=20)
            counts = Counter()
            methods = Counter()
            agents = set()
            tokens = []
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    parts = urlsplit(self.path)
                    agents.add(self.headers.get('User-Agent'))
                    token = parse_qs(parts.query).get('token', [''])[0]
                    if parts.path.startswith('/pl/'):
                        body = b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=160x90\n/quality.m3u8\n'
                        kind = 'application/vnd.apple.mpegurl'
                    else:
                        name = Path(parts.path).name
                        if name.endswith('.ts'):
                            counts[name] += 1
                            methods[(name, self.command)] += 1
                            tokens.append(token)
                        deny_native = native_only and self.headers.get('User-Agent') == tool.USER_AGENT
                        broken_cache = cached_empty and self.command == 'GET'
                        broken_post = cached_empty and empty_post_once and self.command == 'POST' and methods[(name, 'POST')] == 1
                        ordinary_failure = not native_only and not cached_empty and ((expired and token == 'old') or (not expired and counts[name] == 1))
                        if name == 'segment-2.ts' and (deny_native or ordinary_failure or broken_cache or broken_post):
                            self.send_response(403 if expired or native_only else transient_status or 200)
                            self.send_header('Content-Length', '0')
                            self.end_headers()
                            return
                        body = (fixture / name).read_bytes()
                        if name.endswith('.m3u8'):
                            body = body.replace(b'segment-', b'content/segment-')
                        kind = 'application/vnd.apple.mpegurl' if name.endswith('.m3u8') else 'video/mp2t'
                        if native_only and name.endswith('.ts'):
                            kind = 'text/html'  # The real provider also mislabels binary video.
                    self.send_response(200)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                def log_message(self, *args):
                    pass
                def do_POST(self):
                    self.do_GET()
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            media = tool.parse_media('https://vidbox.wtf/movie/123')
            address = f'http://127.0.0.1:{server.server_port}'
            resolves = []
            def resolve(item):
                token = 'new' if resolves else 'old'
                resolves.append(token)
                return tool.Source('Recovery fixture', f'{address}/pl/fixture?token={token}', address + '/', media)
            checkpoints = []
            messages = []
            output = root / 'output'
            def backoff(*args):
                for checkpoint in output.glob('*.ytdl'):
                    checkpoints.append(json.loads(checkpoint.read_text())['downloader']['current_fragment']['index'])
            try:
                with patch.object(tool, 'wait_for_retry', side_effect=backoff):
                    saved = tool.download_with_retries(media, output, resolver=resolve, log=messages.append,
                                                       segment_retries=1 if transient_status else 0, retries=2,
                                                       native_fallback=native_fallback)
                probe = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0',
                                        '-show_entries', 'stream=nb_read_frames', '-of', 'json', str(saved)],
                                       capture_output=True, text=True, check=True, timeout=20)
                self.assertEqual(int(json.loads(probe.stdout)['streams'][0]['nb_read_frames']), 48)
                self.assertEqual(counts['segment-0.ts'], 1, 'Completed segments must not be downloaded again')
                self.assertEqual(counts['segment-1.ts'], 1, 'Completed segments must not be downloaded again')
                expected = 1 if native_only else 4 if cached_empty and empty_post_once else 2
                self.assertEqual(counts['segment-2.ts'], expected,
                                 'The failed segment must be retried')
                self.assertEqual(counts['segment-3.ts'], 1)
                if native_only:
                    self.assertNotIn(tool.USER_AGENT, agents, 'Token-bound requests must all use the issuing client')
                elif cached_empty:
                    self.assertTrue(any('recovered from the uncached copy' in text for text in messages))
                    self.assertEqual(methods[('segment-2.ts', 'POST')], 2 if empty_post_once else 1)
                else:
                    self.assertIn(2, checkpoints, 'Recovery must use the saved segment checkpoint')
                self.assertEqual(resolves, ['old', 'new'] if expired else ['old'])
                if expired:
                    self.assertIn('new', tokens)
                self.assertFalse(list(output.glob('*.part')))
            finally:
                server.shutdown()
                server.server_close()

    def test_empty_segment_is_retried_from_checkpoint(self):
        self.run_download()

    def test_expired_token_is_refreshed_without_losing_completed_segments(self):
        self.run_download(expired=True)

    def test_transient_403_uses_native_fragment_retry_callback(self):
        self.run_download(transient_status=403)

    def test_transient_500_uses_native_http_retry_callback(self):
        self.run_download(transient_status=500)

    @unittest.skipUnless(tool.Http().shell, 'Native Windows HTTP client required')
    def test_token_bound_requests_keep_the_native_client_without_corrupting_binary(self):
        self.run_download(native_only=True, native_fallback=True)

    @unittest.skipUnless(tool.Http().shell, 'Native Windows HTTP client required')
    def test_native_refusal_refreshes_credentials_without_ten_retries(self):
        self.run_download(expired=True, native_fallback=True)

    @unittest.skipUnless(tool.Http().shell, 'Native Windows HTTP client required')
    def test_permanently_empty_cached_get_recovers_the_original_segment(self):
        self.run_download(cached_empty=True, native_fallback=True)

    @unittest.skipUnless(tool.Http().shell, 'Native Windows HTTP client required')
    def test_uncached_empty_response_retries_without_repeating_completed_segments(self):
        self.run_download(cached_empty=True, empty_post_once=True, native_fallback=True)


if __name__ == '__main__':
    unittest.main()
