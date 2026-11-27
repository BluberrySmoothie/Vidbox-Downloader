import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import vidbox_downloader as tool


class FakeHttp:
    def __init__(self, gated=False, failover=False, tv=False):
        self.calls = []
        self.gated = gated
        self.failover = failover
        self.tv = tv

    def read(self, url, referer=None, binary=False):
        self.calls.append((url, referer))
        parts = urlsplit(url)
        if parts.hostname == 'vidbox.wtf':
            if '/_next/' in parts.path:
                return 'const providers=[{name:"Max",url:"https://embed.example/embed/"}];'
            return '<script src="/_next/static/chunks/common.123.js"></script>'
        if parts.hostname == 'embed.example':
            if parts.path == '/vs_src.php':
                return json.dumps({'src': 'https://player.example/embed/movie/123?vs=fresh'})
            return '<iframe id="player_iframe" data-api="/vs_src.php?type=movie&amp;id=123"></iframe>'
        if parts.path == '/embed/movie/123':
            return 'window.CFG = {"playerUrl":"/embed/player/movie/123?vs=next"};'
        if parts.path == '/embed/player/movie/123':
            config = {'api': 'https://data.example/api.php?type=movie&tmdb=123&stream_urls',
                      'metaApi': 'https://data.example/api.php?type=movie&tmdb=123'}
            if not self.gated:
                config['apiToken'] = 'fresh-api-token'
            if self.tv:
                config['streamBase'] = 'https://data.example/api.php?type=tv&tmdb=123'
            return 'window.CONFIG = ' + json.dumps(config) + ';'
        if parts.hostname == 'data.example':
            return json.dumps({'data': {'title': 'Example', 'stream_urls_api_host': 'pool.example',
                                       'eps': {'2': ['1', '3'], '1': ['2', '1', '2', 'bad'], '0': ['1']}}})
        if parts.hostname == 'pool.example':
            query = parse_qs(parts.query)
            if query.get('api_token') != ['fresh-api-token']:
                raise AssertionError('Fresh API token not forwarded')
            return json.dumps({'status_code': '200', 'data': {'title': 'Example', 'stream_urls': [
                'https://first.example/pl/abcdef', 'https://second.example/pl/abcdef']}})
        if parts.path == '/generate.php':
            if self.failover and parts.hostname == 'first.example':
                raise tool.ToolError('First server unavailable')
            return json.dumps({'token': 'fresh.playback.token'})
        if parts.path.startswith('/pl/'):
            if parse_qs(parts.query).get('token') != ['fresh.playback.token']:
                raise AssertionError('Playback token not applied')
            return '#EXTM3U\n#EXT-X-ENDLIST\n'
        raise AssertionError('Unexpected request: ' + url)

    def json(self, url, referer=None):
        return json.loads(self.read(url, referer))


class Tests(unittest.TestCase):
    def test_movie_url(self):
        media = tool.parse_media(' https://vidbox.wtf/movie/1195803 ')
        self.assertEqual((media.kind, media.id), ('movie', '1195803'))

    def test_unsupported_and_incomplete_urls(self):
        for value in ('https://evil.example/movie/123', 'https://vidbox.wtf.evil.example/movie/123',
                      'https://vidbox.wtf/watch/movie', 'file:///movie/123', 'https://vidbox.wtf/tv/123'):
            with self.subTest(value=value), self.assertRaises(tool.ToolError):
                tool.parse_media(value)

    def test_tv_url_forms(self):
        for value in ('https://vidbox.wtf/tv/123/2/3', 'https://vidbox.wtf/tv/123/2-3',
                      'https://vidbox.wtf/tv/123?season=2&episode=3'):
            self.assertEqual((tool.parse_media(value).season, tool.parse_media(value).episode), (2, 3))

    def test_live_request_sequence_and_fresh_tokens(self):
        client = FakeHttp()
        source = tool.Resolver(log=lambda _: None, client=client).resolve(tool.parse_media('https://vidbox.wtf/movie/123'))
        self.assertEqual(source.title, 'Example')
        self.assertEqual(source.referer, 'https://player.example/')
        self.assertEqual(parse_qs(urlsplit(source.url).query)['token'], ['fresh.playback.token'])
        self.assertTrue(any('pool.example/api.php' in url for url, _ in client.calls))
        self.assertTrue(all(ref == source.referer for url, ref in client.calls if 'first.example' in url))

    def test_fallback_server(self):
        client = FakeHttp(failover=True)
        source = tool.Resolver(log=lambda _: None, client=client).resolve(tool.parse_media('https://vidbox.wtf/movie/123'))
        self.assertEqual(urlsplit(source.url).hostname, 'second.example')

    def test_verification_is_not_silently_skipped(self):
        client = FakeHttp(gated=True)
        with self.assertRaises(tool.VerificationRequired):
            tool.Resolver(log=lambda _: None, client=client).resolve(tool.parse_media('https://vidbox.wtf/movie/123'))
        self.assertFalse(any('/generate.php' in url for url, _ in client.calls))

    def test_tv_episode_binding(self):
        client = FakeHttp(tv=True)
        source = tool.Resolver(log=lambda _: None, client=client).resolve(tool.parse_media('https://vidbox.wtf/tv/123', 2, 3))
        self.assertEqual(source.title, 'Example S02E03')
        api = next(url for url, _ in client.calls if urlsplit(url).hostname == 'pool.example')
        self.assertEqual(parse_qs(urlsplit(api).query)['episode'], ['3'])

    def test_safe_windows_names(self):
        self.assertEqual(tool.safe_filename('CON'), '_CON')
        self.assertEqual(tool.safe_filename('A/B: C? '), 'A_B_ C_')
        self.assertEqual(tool.safe_filename('...'), 'Video')

    def test_cancel_before_network_or_download(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(tool.Cancelled):
            tool.Http(event).read('https://example.com/')

    def test_download_carries_token_to_variants_and_fragments(self):
        import yt_dlp
        observed = {}
        class FakeDownload:
            def __init__(self, options):
                observed.update(options)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def download(self, urls):
                Path(observed['outtmpl'].replace('.%(ext)s', '.mp4').replace('%%', '%')).write_bytes(b'test')
                return 0
        source = tool.Source('Example', 'https://stream.example/pl/id?token=saved.token',
                             'https://player.example/', tool.parse_media('https://vidbox.wtf/movie/123'))
        with tempfile.TemporaryDirectory(dir=tool.ROOT) as folder, patch.object(yt_dlp, 'YoutubeDL', FakeDownload):
            with patch.object(tool.shutil, 'which', return_value='ffmpeg'):
                tool.download(source, folder, '720', log=lambda _: None)
        args = observed['extractor_args']['generic']
        self.assertEqual(args['fragment_query'], ['token=saved.token'])
        self.assertEqual(args['variant_query'], ['token=saved.token'])
        self.assertFalse(observed['skip_unavailable_fragments'])
        self.assertEqual(observed['http_headers']['Origin'], 'https://player.example')
        self.assertEqual(observed['format'], 'best[height<=720]')
        self.assertEqual(observed['ratelimit'], tool.DEFAULT_RATE_LIMIT)
        self.assertEqual(observed['buffersize'], 65536)
        self.assertEqual(observed['concurrent_fragment_downloads'], 1)
        with patch.object(tool, 'wait_for_retry') as wait:
            self.assertEqual(observed['retry_sleep_functions']['fragment'](n=2), 0)
            wait.assert_called_with(4, None)
            self.assertEqual(observed['retry_sleep_functions']['http'](n=0), 0)
            wait.assert_called_with(1, None)

    def test_browser_fallback_receives_original_url(self):
        media = tool.parse_media('https://vidbox.wtf/movie/123')
        with patch.object(tool.Resolver, 'resolve', side_effect=tool.VerificationRequired('https://player.example/gate')):
            with patch.object(tool, 'browser_resolve', return_value='captured') as fallback:
                self.assertEqual(tool.resolve_with_verification(media), 'captured')
                self.assertEqual(fallback.call_args.args[1], 'https://player.example/gate')
            with self.assertRaises(tool.VerificationRequired):
                tool.resolve_with_verification(media, allow_browser=False)


class BatchAndRetryTests(unittest.TestCase):
    def setUp(self):
        self.media = tool.parse_media('https://vidbox.wtf/tv/123', 1, 1)
        self.source = tool.Source('Example S01E01', 'https://stream.example/pl/fixed?token=old',
                                  'https://player.example/', self.media)

    def test_catalog_uses_available_episodes_and_orders_them(self):
        catalog = tool.Resolver(log=lambda _: None, client=FakeHttp(tv=True)).catalog(self.media)
        self.assertEqual(catalog.episodes, {0: (1,), 1: (1, 2), 2: (1, 3)})
        jobs = catalog.jobs([(2, 3), (1, 2), (2, 3)])
        self.assertEqual([(job.season, job.episode) for job in jobs], [(1, 2), (2, 3)])
        with self.assertRaises(tool.ToolError):
            catalog.jobs([(2, 2)])

    def test_catalog_accepts_bare_tv_urls_and_specials(self):
        self.assertIsNone(tool.parse_media('https://vidbox.wtf/tv/123', require_episode=False).episode)
        media = tool.parse_media('https://vidbox.wtf/tv/123', 0, 1)
        self.assertEqual((media.season, media.episode), (0, 1))

    def test_empty_response_retries_without_resolving_again(self):
        with patch.object(tool, 'download', side_effect=[tool.classify_download_error('Did not get any data blocks'), Path('done.mp4')]) as attempt:
            with patch.object(tool, 'wait_for_retry') as wait, patch.object(tool, 'resolve_with_verification', return_value=self.source) as resolve:
                self.assertEqual(tool.download_with_retries(self.media, 'downloads', log=lambda _: None), Path('done.mp4'))
        self.assertEqual(attempt.call_count, 2)
        self.assertEqual(resolve.call_count, 1)
        wait.assert_called_once()

    def test_speed_limit_is_retained_during_recovery(self):
        with patch.object(tool, 'download', side_effect=[tool.classify_download_error('Did not get any data blocks'), Path('done.mp4')]) as attempt:
            with patch.object(tool, 'wait_for_retry'), patch.object(tool, 'resolve_with_verification', return_value=self.source):
                tool.download_with_retries(self.media, 'downloads', rate_limit=524288, log=lambda _: None)
        self.assertEqual([call.kwargs['rate_limit'] for call in attempt.call_args_list], [524288, 524288])

    def test_speed_limit_parsing(self):
        self.assertEqual(tool.parse_speed_limit('0.5'), 524288)
        self.assertEqual(tool.parse_speed_limit('1'), 1048576)
        self.assertIsNone(tool.parse_speed_limit('Unlimited'))
        self.assertIsNone(tool.parse_speed_limit('0'))
        for invalid in ('-1', 'nan', 'inf', 'abc', '0.01'):
            with self.assertRaises(tool.ToolError):
                tool.parse_speed_limit(invalid)

    def test_expired_token_refreshes_and_preserves_filename(self):
        refreshed = tool.replace(self.source, title='A changed title', url='https://stream.example/pl/fixed?token=new')
        with patch.object(tool, 'download', side_effect=[tool.classify_download_error('HTTP Error 403: Forbidden'), Path('done.mp4')]) as attempt:
            with patch.object(tool, 'wait_for_retry'), patch.object(tool, 'resolve_with_verification', side_effect=[self.source, refreshed]) as resolve:
                tool.download_with_retries(self.media, 'downloads', log=lambda _: None)
        self.assertEqual(resolve.call_count, 2)
        source = attempt.call_args_list[1].args[0]
        self.assertIn('token=new', source.url)
        self.assertEqual(source.title, self.source.title)

    def test_changed_source_does_not_append_to_existing_video(self):
        other = tool.replace(self.source, url='https://stream.example/pl/different?token=new')
        with patch.object(tool, 'download', side_effect=tool.classify_download_error('HTTP Error 403')) as attempt:
            with patch.object(tool, 'wait_for_retry'), patch.object(tool, 'resolve_with_verification', side_effect=[self.source, other]):
                with self.assertRaisesRegex(tool.ToolError, 'source changed'):
                    tool.download_with_retries(self.media, 'downloads', log=lambda _: None)
        self.assertEqual(attempt.call_count, 1)

    def test_retry_limit_and_non_network_failure(self):
        with patch.object(tool, 'download', side_effect=tool.classify_download_error('Did not get any data blocks')) as attempt:
            with patch.object(tool, 'wait_for_retry'), patch.object(tool, 'resolve_with_verification', return_value=self.source):
                with self.assertRaisesRegex(tool.ToolError, 'partial file was kept'):
                    tool.download_with_retries(self.media, 'downloads', retries=1, log=lambda _: None)
        self.assertEqual(attempt.call_count, 2)
        with patch.object(tool, 'download', side_effect=tool.classify_download_error('Unable to open file for writing')) as attempt:
            with patch.object(tool, 'resolve_with_verification', return_value=self.source):
                with self.assertRaises(tool.DownloadFailed):
                    tool.download_with_retries(self.media, 'downloads', log=lambda _: None)
        self.assertEqual(attempt.call_count, 1)

    def test_stop_during_retry_delay(self):
        event = threading.Event()
        wait = tool.wait_for_retry
        def cancel_wait(*args):
            event.set()
            wait(0, event)
        with patch.object(tool, 'download', side_effect=tool.classify_download_error('Did not get any data blocks')) as attempt:
            with patch.object(tool, 'wait_for_retry', side_effect=cancel_wait), patch.object(tool, 'resolve_with_verification', return_value=self.source):
                with self.assertRaises(tool.Cancelled):
                    tool.download_with_retries(self.media, 'downloads', cancel=event, log=lambda _: None)
        self.assertEqual(attempt.call_count, 1)

    def test_batch_continues_after_failed_episode(self):
        jobs = [self.media, tool.replace(self.media, episode=2)]
        statuses = []
        with patch.object(tool, 'download_with_retries', side_effect=[tool.ToolError('Unavailable'), Path('episode2.mp4')]):
            result = tool.run_queue(jobs, 'downloads', log=lambda _: None, on_status=lambda *args: statuses.append(args))
        self.assertEqual(result.completed, [Path('episode2.mp4')])
        self.assertEqual(len(result.failed), 1)
        self.assertIn((0, 'Failed'), statuses)
        self.assertIn((1, 'Complete'), statuses)

    def test_stop_cancels_pending_episodes(self):
        statuses = []
        with patch.object(tool, 'download_with_retries', side_effect=tool.Cancelled('Stopped')) as download:
            with self.assertRaises(tool.Cancelled):
                tool.run_queue([self.media, tool.replace(self.media, episode=2)], 'downloads', log=lambda _: None,
                               on_status=lambda *args: statuses.append(args))
        self.assertEqual(download.call_count, 1)
        self.assertIn((0, 'Stopped'), statuses)
        self.assertIn((1, 'Cancelled'), statuses)

    def test_number_ranges_and_clean_error_messages(self):
        self.assertEqual(tool.parse_numbers('1,3-5,3'), {1, 3, 4, 5})
        for invalid in ('5-2', '1,hello', '1-1000000000'):
            with self.assertRaises(tool.ToolError):
                tool.parse_numbers(invalid)
        self.assertEqual(tool.redact('\x1b[0;31mERROR:\x1b[0m Did not get any data blocks'), 'Did not get any data blocks')


if __name__ == '__main__':
    unittest.main()
