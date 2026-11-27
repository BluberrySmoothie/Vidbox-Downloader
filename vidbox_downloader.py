"""Local Vidbox downloader. Run without arguments for the desktop window."""
from __future__ import annotations

import argparse
import base64
import ctypes
from dataclasses import dataclass, replace
import gc
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor
import http.cookiejar


ROOT = Path(__file__).resolve().parent
APP_VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
USER_AGENT = 'VidboxDownloader/1.0'
DEFAULT_RATE_LIMIT = 1024 * 1024


def use_background_priority():
    """Lower only this app's priority; child workers inherit background priority."""
    if os.name != 'nt':
        return False
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        return bool(kernel.SetPriorityClass(kernel.GetCurrentProcess(), subprocess.BELOW_NORMAL_PRIORITY_CLASS))
    except (AttributeError, OSError):
        return False


def parse_speed_limit(value):
    if str(value).strip().lower() in ('unlimited', '0'):
        return None
    try:
        speed = float(value)
        if not 0.1 <= speed <= 1024:
            raise ValueError()
        return max(1, int(speed * 1024 * 1024))
    except (ValueError, TypeError, OverflowError):
        raise ToolError('Choose a speed limit from 0.1 to 1024 MB/s, or Unlimited.') from None


class ToolError(Exception):
    pass


class Cancelled(ToolError):
    pass


class DownloadFailed(ToolError):
    def __init__(self, message, retryable=False, refresh=False):
        super().__init__(message)
        self.retryable = retryable
        self.refresh = refresh


class VerificationRequired(ToolError):
    def __init__(self, player_url):
        super().__init__('This title requires browser verification. Complete the check and press Play in the player window.')
        self.player_url = player_url


def check_cancel(event):
    if event and event.is_set():
        raise Cancelled('Download stopped. Partial downloads can be resumed.')


def origin(url):
    parts = urlsplit(url)
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username:
        raise ToolError('The player returned an invalid web address.')
    return urlunsplit((parts.scheme, parts.netloc, '', '', ''))


def add_query(url, **values):
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    query.update({key: [str(value)] for key, value in values.items()})
    return urlunsplit(parts._replace(query=urlencode(query, doseq=True)))


@dataclass
class Media:
    url: str
    kind: str
    id: str
    season: int | None = None
    episode: int | None = None


def parse_media(value, season=None, episode=None, *, require_episode=True):
    value = value.strip()
    if value.startswith(('vidbox.wtf/', 'www.vidbox.wtf/')):
        value = 'https://' + value
    parts = urlsplit(value)
    if parts.scheme != 'https' or parts.hostname not in ('vidbox.wtf', 'www.vidbox.wtf'):
        raise ToolError('Paste a Vidbox HTTPS movie or TV URL, such as https://vidbox.wtf/movie/1195803.')
    match = re.fullmatch(r'/(?:watch/)?(movie|tv)/(\d+)(?:/(\d+)(?:[-/](\d+)))?/?', parts.path)
    if not match:
        raise ToolError('This URL has no title ID. Use the /movie/12345 or /tv/12345 page address.')
    kind, media_id, path_season, path_episode = match.groups()
    query = parse_qs(parts.query)
    try:
        season = next((int(v) for v in (season, path_season, query.get('season', [None])[0]) if v not in (None, '')), None)
        episode = next((int(v) for v in (episode, path_episode, query.get('episode', [None])[0]) if v not in (None, '')), None)
    except (ValueError, TypeError):
        raise ToolError('Season and episode must be whole numbers.') from None
    if (season is not None and season < 0) or (episode is not None and episode < 1):
        raise ToolError('Season must be zero or higher; episode must be one or higher.')
    if kind == 'tv' and require_episode and (season is None or episode is None):
        raise ToolError('For a TV URL, choose at least one episode.')
    if kind == 'movie' and (season is not None or episode is not None):
        raise ToolError('Leave season and episode blank for a movie.')
    return Media(value, kind, media_id, season, episode)


@dataclass
class EpisodeCatalog:
    title: str
    media: Media
    episodes: dict[int, tuple[int, ...]]

    def jobs(self, selected):
        selected = sorted(set(selected))
        if not selected:
            raise ToolError('Choose at least one episode.')
        result = []
        for season, episode in selected:
            if episode not in self.episodes.get(season, ()):
                raise ToolError(f'S{season:02d}E{episode:02d} is not listed as available by the player.')
            result.append(replace(self.media, season=season, episode=episode))
        return result


class Tags(HTMLParser):
    def __init__(self, body):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def find(self, tag, attr):
        return [attrs[attr] for name, attrs in self.tags if name == tag and attrs.get(attr)]


def config_from_html(body, name):
    match = re.search(r'window\.' + re.escape(name) + r'\s*=\s*', body)
    if not match:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(body[match.end():].lstrip())
        return value if isinstance(value, dict) else None
    except ValueError:
        raise ToolError('The player configuration format has changed.') from None


class Http:
    def __init__(self, cancel=None):
        self.cancel = cancel
        self.opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        # Use Windows' native HTTP client where available, matching the working
        # request flow on this computer. Each cross-origin API request is cookie-free.
        self.shell = (shutil.which('pwsh') or shutil.which('powershell')) if os.name == 'nt' else None

    def read(self, url, referer=None, binary=False):
        check_cancel(self.cancel)
        origin(url)
        if self.shell:
            return self.read_native(url, referer, binary)
        headers = {'User-Agent': USER_AGENT, 'Accept': '*/*'}
        if referer:
            headers.update({'Referer': origin(referer) + '/', 'Origin': origin(referer)})
        try:
            with self.opener.open(Request(url, headers=headers), timeout=25) as response:
                body = response.read(5 * 1024 * 1024 + 1)
                if len(body) > 5 * 1024 * 1024:
                    raise ToolError('An unexpected oversized response was returned by the player.')
                check_cancel(self.cancel)
                return body if binary else body.decode(response.headers.get_content_charset() or 'utf-8', errors='replace')
        except HTTPError as error:
            if error.code in (401, 403):
                raise ToolError(f'{urlsplit(url).hostname} refused access (HTTP {error.code}). '
                                'The title may need browser verification, or its link may have expired.') from None
            if error.code == 429:
                raise ToolError('The player is rate limiting requests. Wait a few minutes and try again.') from None
            raise ToolError(f'{urlsplit(url).hostname} returned HTTP {error.code}.') from None
        except (URLError, TimeoutError, OSError) as error:
            raise ToolError(f'Could not reach {urlsplit(url).hostname}: {error.reason if isinstance(error, URLError) else error}') from None

    def read_native(self, url, referer, binary):
        body, _, _ = self.native_response(url, referer)
        return body if binary else body.decode('utf-8', errors='replace')

    def native_response(self, url, referer, range_header=None, *, method='GET'):
        body, status, headers = self.native_stream(url, referer, range_header, method=method)
        try:
            return body.read(), status, headers
        finally:
            body.close()

    def native_stream(self, url, referer, range_header=None, *, method='GET'):
        from vidbox_native import get_worker, NativeHttpError, NativeCancelled
        check_cancel(self.cancel)
        try:
            return get_worker(self.shell, ROOT).fetch(url, origin(referer) if referer else None,
                                                     range_header, self.cancel, method=method)
        except NativeCancelled:
            raise Cancelled('Download stopped. Partial downloads can be resumed.') from None
        except NativeHttpError as error:
            if 'HTTP 429' in str(error):
                raise ToolError('The player is rate limiting requests. Wait a few minutes and try again.') from None
            raise ToolError(str(error)) from None

    def json(self, url, referer=None):
        body = self.read(url, referer)
        try:
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except ValueError:
            raise ToolError(f'{urlsplit(url).hostname} did not return the expected player data. '
                            'It may require browser verification.') from None


def decode_streams(data, client, referer):
    encrypted = data.get('data', {}).get('stream_urls')
    if isinstance(encrypted, list):
        return encrypted
    vs = data.get('vs', {})
    if not isinstance(encrypted, str) or not (vs.get('wasm_url') or vs.get('wasm')):
        raise ToolError('No stream URLs were returned for this title.')
    node = shutil.which('node')
    if not node:
        raise ToolError('Node.js is required to read this player response. Install Node.js and reopen the tool.')
    wasm = client.read(urljoin(referer, vs['wasm_url']), referer, binary=True) if vs.get('wasm_url') else base64.b64decode(vs['wasm'])
    try:
        process = subprocess.run(
            [node, '--max-old-space-size=128', str(ROOT / 'decode-streams.cjs')],
            input=json.dumps({'wasm': base64.b64encode(wasm).decode(), 'encrypted': encrypted}),
            text=True, capture_output=True, timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        streams = json.loads(process.stdout) if process.returncode == 0 else None
        if not isinstance(streams, list):
            raise ValueError()
        return streams
    except (subprocess.TimeoutExpired, ValueError):
        raise ToolError('The stream URL decoder failed. The player format may have changed.') from None


@dataclass
class Source:
    title: str
    url: str
    referer: str
    media: Media


class Resolver:
    def __init__(self, log=print, cancel=None, client=None):
        self.log = log
        self.cancel = cancel
        self.client = client or Http(cancel)

    def player_config(self, media):
        self.log('Reading Vidbox and locating the Max player...')
        body = self.client.read(media.url)
        tags = Tags(body)
        provider = None
        # Read configuration only; never execute the site's advertising scripts.
        scripts = tags.find('script', 'src')
        candidates = [body]
        for script in scripts:
            if '/_next/' in script and 'common.' in script:
                candidates.append(self.client.read(urljoin(media.url, script), media.url))
        for candidate in candidates:
            match = re.search(r'name\s*:\s*["\']Max["\']\s*,\s*url\s*:\s*["\']([^"\']+)', candidate)
            if match:
                provider = match[1].replace('\\/', '/')
                break
        if not provider:
            # The observed Max provider, if the site's bundle names have changed.
            provider = 'https://ythd.org/embed/'
            self.log('Using the current known Max provider address.')
        embed_url = provider.rstrip('/') + '/' + media.id
        if media.kind == 'tv':
            if media.season is None or media.episode is None:
                embed_url = provider.rstrip('/') + '/tv/' + media.id
            else:
                embed_url += f'/{media.season}-{media.episode}'
        body = self.client.read(embed_url, media.url)
        frame = next((attrs for tag, attrs in Tags(body).tags
                      if tag == 'iframe' and attrs.get('id') == 'player_iframe'), None)
        if not frame:
            raise ToolError('The Max player is unavailable or its embed format has changed.')
        if frame.get('data-api'):
            data = self.client.json(urljoin(embed_url, frame['data-api']), embed_url)
            player_url = urljoin(embed_url, data.get('src', ''))
        elif frame.get('src'):
            player_url = urljoin(embed_url, frame['src'])
        else:
            raise ToolError('The player did not provide an embedded video address.')
        self.log('Requesting fresh player credentials...')
        body = self.client.read(player_url, embed_url)
        landing = config_from_html(body, 'CFG')
        if landing and landing.get('playerUrl'):
            parent_url = player_url
            player_url = urljoin(player_url, landing['playerUrl'])
            body = self.client.read(player_url, parent_url)
        config = config_from_html(body, 'CONFIG')
        if not config:
            raise ToolError('The player did not expose its configuration. Browser verification may be needed.')
        if config.get('rateLimited'):
            raise ToolError('The player is rate limiting requests. Wait a few minutes before trying again.')
        return config, origin(player_url) + '/', player_url

    def catalog(self, media):
        if media.kind != 'tv':
            raise ToolError('Season and episode selection is available for TV URLs.')
        config, referer, _ = self.player_config(replace(media, season=None, episode=None))
        api = config.get('streamBase') or config.get('metaApi')
        if not api:
            raise ToolError('The player did not provide an episode list.')
        self.log('Loading the available seasons and episodes...')
        response = self.client.json(api, referer)
        if str(response.get('status_code', '200')) != '200':
            raise ToolError('The player could not list episodes for this show.')
        data = response.get('data', {})
        available = {}
        raw = data.get('eps', {})
        if isinstance(raw, dict):
            for season, episodes in raw.items():
                if not str(season).isdigit() or not isinstance(episodes, list):
                    continue
                numbers = sorted({int(e) for e in episodes if str(e).isdigit() and int(e) > 0})
                if numbers:
                    available[int(season)] = tuple(numbers)
        if not available:
            raise ToolError('No available episodes were listed for this show.')
        catalog = EpisodeCatalog(data.get('title') or f'TV {media.id}', media, dict(sorted(available.items())))
        self.log(f'{catalog.title}: {len(catalog.episodes)} seasons, {sum(map(len, catalog.episodes.values()))} episodes available.')
        return catalog

    def resolve(self, media):
        if media.kind == 'tv' and (media.season is None or media.episode is None):
            raise ToolError('Choose a specific TV episode before downloading.')
        config, referer, player_url = self.player_config(media)
        if not config.get('apiToken'):
            raise VerificationRequired(player_url)
        if config.get('metaApi'):
            meta = self.client.json(config['metaApi'], referer).get('data', {})
        else:
            meta = {}
        api = config.get('api')
        if media.kind == 'tv' and config.get('streamBase'):
            api = add_query(config['streamBase'], season=media.season, episode=media.episode, stream_urls='')
        if not api:
            raise ToolError('No stream API was provided for this title.')
        pool = meta.get('stream_urls_api_host')
        if pool:
            if not re.fullmatch(r'[A-Za-z0-9.-]+', pool):
                raise ToolError('The player returned an invalid stream server address.')
            api = urlunsplit(urlsplit(api)._replace(netloc=pool))
        data = self.client.json(add_query(api, api_token=config['apiToken']), referer)
        status = str(data.get('status_code', data.get('status', '200')))
        if status != '200':
            raise ToolError(f'This title is unavailable (player status {status}).')
        streams = decode_streams(data, self.client, referer)
        self.log('Stream links received; checking the video server...')
        failures = []
        for raw in streams[:5]:
            check_cancel(self.cancel)
            if not isinstance(raw, str):
                continue
            try:
                server = origin(raw)
                token_body = self.client.read(add_query(server + '/generate.php', api_token=config['apiToken']), referer).strip()
                try:
                    token = json.loads(token_body)
                    if isinstance(token, dict):
                        token = next((token[k] for k in ('token', 'data', 'string', 'result') if token.get(k)), '')
                except ValueError:
                    token = token_body
                if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', token):
                    raise ToolError('The video server did not issue a valid playback token.')
                stream_url = raw.replace('__TOKEN__', token) if '__TOKEN__' in raw else add_query(raw, token=token)
                if not self.client.read(stream_url, referer).lstrip().startswith('#EXTM3U'):
                    raise ToolError('The video server did not return a playlist.')
                title = data.get('data', {}).get('title') or meta.get('title') or f'{media.kind.title()} {media.id}'
                if media.kind == 'tv':
                    title += f' S{media.season:02d}E{media.episode:02d}'
                self.log(f'Found: {title}')
                return Source(title, stream_url, referer, media)
            except ToolError as error:
                if isinstance(error, Cancelled):
                    raise
                failures.append(str(error))
        raise ToolError('None of the available stream servers responded. ' + (failures[-1] if failures else 'No URLs were returned.'))


def browser_resolve(media, player_url, log=print, cancel=None, timeout=240):
    """Let the user complete verification in an ordinary, dedicated Edge window."""
    try:
        from playwright.sync_api import sync_playwright, Error as BrowserError
    except ImportError:
        raise ToolError('Browser verification needs Playwright. Run: python -m pip install playwright') from None
    candidates = [shutil.which('msedge'), shutil.which('chrome')]
    for root in (os.environ.get('PROGRAMFILES(X86)', ''), os.environ.get('PROGRAMFILES', ''), os.environ.get('LOCALAPPDATA', '')):
        if root:
            candidates.extend([str(Path(root) / 'Microsoft/Edge/Application/msedge.exe'),
                               str(Path(root) / 'Google/Chrome/Application/chrome.exe')])
    executable = next((path for path in candidates if path and Path(path).is_file()), None)
    if not executable:
        raise ToolError('Install Microsoft Edge or Google Chrome for browser verification.')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    log('Opening a separate player window. Complete verification and press Play there.')
    log('The stream will be captured automatically. Extra popup windows will be closed.')
    profile = ROOT / '.vidbox-browser'
    process = subprocess.Popen([executable, f'--remote-debugging-port={port}',
                                '--remote-debugging-address=127.0.0.1', f'--user-data-dir={profile}',
                                '--no-first-run', '--no-default-browser-check', '--new-window', 'about:blank'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    browser = None
    captured = {}
    try:
        with sync_playwright() as driver:
            try:
                deadline = time.monotonic() + 25
                while browser is None and time.monotonic() < deadline:
                    check_cancel(cancel)
                    try:
                        browser = driver.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=1500)
                    except BrowserError:
                        time.sleep(0.2)
                if browser is None:
                    raise ToolError('Could not connect to the separate player window. Close any previous tool player window and try again.')
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.new_page()

                def close_popup(extra):
                    if extra != page:
                        try:
                            extra.close()
                        except BrowserError:
                            pass

                def on_request(request):
                    parts = urlsplit(request.url)
                    if re.search(r'(?:/pl[ic]?/|\.m3u8$)', parts.path) and parse_qs(parts.query).get('token'):
                        headers = request.headers
                        captured.setdefault('url', request.url)
                        captured.setdefault('referer', headers.get('referer') or origin(player_url) + '/')

                def on_response(response):
                    if '/api.php' in urlsplit(response.url).path:
                        try:
                            data = response.json()
                            title = data.get('data', {}).get('title')
                            if isinstance(title, str) and title:
                                captured['title'] = title
                        except (BrowserError, ValueError, AttributeError):
                            pass

                context.on('page', close_popup)
                context.on('request', on_request)
                context.on('response', on_response)
                try:
                    page.goto(player_url, referer=origin(player_url) + '/', wait_until='domcontentloaded', timeout=45000)
                except BrowserError:
                    if page.is_closed():
                        raise ToolError('The player window was closed before a stream was found.') from None
                deadline = time.monotonic() + timeout
                while 'url' not in captured:
                    check_cancel(cancel)
                    if page.is_closed():
                        raise ToolError('The player window was closed before a stream was found.')
                    if time.monotonic() > deadline:
                        raise ToolError('No stream was detected within four minutes. Try again and complete verification in the player.')
                    page.wait_for_timeout(200)
                title = captured.get('title') or f'{media.kind.title()} {media.id}'
                if media.kind == 'tv' and not re.search(r'S\d+\s*E\d+', title):
                    title += f' S{media.season:02d}E{media.episode:02d}'
                log(f'Captured stream: {title}')
                return Source(title, captured['url'], captured['referer'], media)
            except BrowserError:
                check_cancel(cancel)
                raise ToolError('The player window disconnected before a stream was captured.') from None
            finally:
                if browser:
                    try:
                        browser.close()
                    except BrowserError:
                        pass
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def resolve_with_verification(media, log=print, cancel=None, allow_browser=True):
    try:
        return Resolver(log, cancel).resolve(media)
    except VerificationRequired as error:
        if not allow_browser:
            raise
        return browser_resolve(media, error.player_url, log, cancel)


def safe_filename(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).strip(' .')[:150].rstrip(' .')
    if not value:
        return 'Video'
    if re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', value, re.I):
        value = '_' + value
    return value


def redact(value):
    value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(value)).strip()
    value = re.sub(r'^(?:ERROR:\s*)+', '', value, flags=re.I)
    return re.sub(r'https?://[^\s\]"\']+', '[stream address]', value)


def retry_delay(attempt):
    return min(2 ** min(attempt, 4), 15)


def wait_for_retry(seconds, cancel=None):
    check_cancel(cancel)
    if cancel:
        if cancel.wait(seconds):
            check_cancel(cancel)
    else:
        time.sleep(seconds)


def classify_download_error(message):
    message = redact(message)
    refresh = bool(re.search(r'\b(?:401|403)\b|expired|invalid.?token', message, re.I))
    network = re.search(r'did not get any data blocks|timed?\s*out|connection|incomplete.?read|'
                        r'content too short|remote end closed|unable to download|fragment .+ not found|'
                        r'\bHTTP(?: Error)?\s*[: ]?\s*(?:408|429|5\d\d)\b', message, re.I)
    return DownloadFailed(message, retryable=bool(refresh or network), refresh=refresh)


def download(source, destination, quality='best', log=print, cancel=None, test=False, *, segment_retries=10,
             native_fallback=True, rate_limit=DEFAULT_RATE_LIMIT):
    try:
        import yt_dlp
    except ImportError:
        raise ToolError('yt-dlp is missing. Run: python -m pip install yt-dlp') from None
    if not shutil.which('ffmpeg'):
        raise ToolError('FFmpeg is missing from PATH. Install it and reopen this tool.')
    destination = Path(destination).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    basename = safe_filename(source.title) + f' [{source.media.id}]'
    if test:
        basename += ' test'
    output = str(destination / basename).replace('%', '%%') + '.%(ext)s'
    token_query = urlencode({key: values for key, values in parse_qs(urlsplit(source.url).query).items()
                             if key in ('token', 'cast_token')}, doseq=True)
    last_update = 0.0
    native_client = Http(cancel) if native_fallback else None

    class CompatibleDownloader(yt_dlp.YoutubeDL):
        def urlopen(self, request):
            from yt_dlp.networking import Response
            url = getattr(request, 'url', request)
            if (not native_client or not native_client.shell or not isinstance(url, str)
                    or origin(url) != origin(source.url)):
                return super().urlopen(request)
            # The native client minted this token. Python can use a different
            # proxy/public IP, so every request to the stream node must use the
            # issuing client, including requests that happen to hit the CDN cache.
            check_cancel(cancel)
            path = urlsplit(url).path
            is_segment = '/content/' in path or path.endswith(('.ts', '.m4s', '.m4a'))
            match = re.search(r'(?:page-|segment-)(\d+)', path)
            label = f' {int(match[1]) + 1}' if match else ''
            headers = getattr(request, 'headers', {})
            method = getattr(request, 'method', 'GET')
            try:
                payload, status, response_headers = native_client.native_stream(
                    url, source.referer, headers.get('Range'), method=method)
                if is_segment and method == 'GET' and response_headers.get('Content-Length') == '0':
                    payload.close()
                    log(f'Segment{label} is empty in the server cache; requesting an uncached copy...')
                    # These are authenticated, read-only media routes. POST is
                    # supported by the node and bypasses its broken cached GET.
                    # Return the whole segment; yt-dlp handles the HTTP 200 reset
                    # if it was trying to resume a partially received fragment.
                    payload, status, response_headers = native_client.native_stream(
                        url, source.referer, method='POST')
                    if response_headers.get('Content-Length') == '0':
                        payload.close()
                        raise DownloadFailed(f'Segment{label} is empty on both cached and uncached requests.',
                                             retryable=True)
                    log(f'Segment{label} recovered from the uncached copy.')
                return Response(payload, url=url, headers=response_headers, status=status)
            except Cancelled:
                raise
            except DownloadFailed:
                raise
            except ToolError as error:
                failure = classify_download_error(str(error))
                raise DownloadFailed(f'Stream request failed: {error}', retryable=failure.retryable,
                                     refresh=failure.refresh) from None

    class Logger:
        def debug(self, message):
            if 'retrying' in message.lower() or 'resuming download' in message.lower():
                log(redact(message))

        def warning(self, message):
            if 'Forcing generic information extractor' in message:
                return
            if message.startswith('Live HLS streams are not supported by the native downloader.'):
                # This provider omits ENDLIST even for its fixed movie/episode
                # playlists. yt-dlp still downloads their available segments.
                log('Downloading the available video segments.')
                return
            log('Warning: ' + redact(message))

        def error(self, message):
            # The recovery layer reports each failure once, without ANSI escapes.
            pass

    def request_backoff(n):
        # yt-dlp calls retry sleep functions with the keyword n (zero-based).
        wait_for_retry(retry_delay(n), cancel)
        return 0  # Waiting here lets Stop interrupt the backoff immediately.

    def progress(info):
        nonlocal last_update
        check_cancel(cancel)
        if info['status'] == 'downloading' and time.monotonic() - last_update >= 2:
            last_update = time.monotonic()
            done = info.get('downloaded_bytes', 0) / 1048576
            index, total = info.get('fragment_index'), info.get('fragment_count')
            detail = f' | segment {index}/{total}' if index is not None and total else ''
            speed = info.get('speed')
            if speed:
                detail += f' | {speed / 1048576:.1f} MB/s'
            log(f'Downloaded {done:.1f} MB{detail}')
        elif info['status'] == 'finished':
            log('Download received; preparing the MP4 file...')

    options = {
        'logger': Logger(), 'progress_hooks': [progress],
        'outtmpl': output, 'format': 'best' if quality == 'best' else f'best[height<={int(quality)}]',
        'http_headers': {'User-Agent': USER_AGENT, 'Origin': origin(source.referer), 'Referer': source.referer},
        'extractor_args': {'generic': {'is_live': ['false'], 'fragment_query': [token_query], 'variant_query': [token_query]}},
        'force_generic_extractor': True, 'hls_prefer_native': True,
        'skip_unavailable_fragments': False, 'retries': 3, 'fragment_retries': segment_retries,
        'retry_sleep_functions': {'http': request_backoff, 'fragment': request_backoff},
        'concurrent_fragment_downloads': 1, 'socket_timeout': 25,
        'ratelimit': rate_limit, 'buffersize': 65536,
        'continuedl': True, 'overwrites': False, 'noprogress': True, 'quiet': True,
        'test': test,
        'postprocessors': [{'key': 'FFmpegVideoRemuxer', 'preferedformat': 'mp4'}],
    }
    check_cancel(cancel)
    log('Downloading a short verification sample...' if test else f'Downloading at {quality} quality...')
    failure = None
    try:
        with CompatibleDownloader(options) as downloader:
            code = downloader.download([source.url])
        if code:
            raise DownloadFailed('The download was interrupted.', retryable=True)
    except yt_dlp.utils.DownloadError as error:
        check_cancel(cancel)
        failure = classify_download_error(error)
    except DownloadFailed as error:
        check_cancel(cancel)
        failure = DownloadFailed(str(error), retryable=error.retryable, refresh=error.refresh)
    if failure:
        # Raise outside the except block: retaining yt-dlp's exception traceback
        # also retains its open fragment stream and locks the .part file on Windows.
        # Collect its callback cycles before any new attempt opens the checkpoint.
        gc.collect()
        raise failure
    check_cancel(cancel)
    output_file = destination / (basename + '.mp4')
    if not output_file.is_file() or not output_file.stat().st_size:
        raise ToolError('The download finished without producing an MP4 file.')
    log(f'Saved: {output_file}')
    return output_file


def download_with_retries(media, destination, quality='best', log=print, cancel=None, *,
                          retries=5, test=False, resolver=None, on_retry=None, segment_retries=10,
                          native_fallback=True, rate_limit=DEFAULT_RATE_LIMIT):
    """Resume the saved HLS checkpoint even for errors yt-dlp cannot retry itself."""
    resolver = resolver or (lambda item: resolve_with_verification(item, log, cancel))
    check_cancel(cancel)
    source = resolver(media)
    original_title = source.title
    for attempt in range(retries + 1):
        check_cancel(cancel)
        try:
            return download(source, destination, quality, log, cancel, test,
                            segment_retries=segment_retries, native_fallback=native_fallback,
                            rate_limit=rate_limit)
        except DownloadFailed as error:
            if not error.retryable:
                raise
            if attempt == retries:
                raise ToolError(f'Download stopped after {retries} recovery retries: {error} '
                                'The partial file was kept. Run the same selection again to resume.') from None
            if on_retry:
                on_retry()
            delay = retry_delay(attempt)
            log(f'Segment download interrupted: {error}')
            log(f'Retrying in {delay}s ({attempt + 1}/{retries}); completed segments will be kept.')
            wait_for_retry(delay, cancel)
            if error.refresh or (attempt + 1) % 3 == 0:
                log('Refreshing the stream link before resuming...')
                try:
                    refreshed = resolver(media)
                except Cancelled:
                    raise
                except ToolError as refresh_error:
                    log(f'Could not refresh the link yet: {refresh_error}')
                    continue
                if urlsplit(refreshed.url).path != urlsplit(source.url).path:
                    raise ToolError('The stream source changed. The partial file was kept; '
                                    'choose another folder to start a fresh download safely.')
                source = replace(refreshed, title=original_title)


@dataclass
class BatchResult:
    completed: list[Path]
    failed: list[tuple[Media, str]]


def run_queue(jobs, destination, quality='best', log=print, cancel=None, *, retries=5,
              on_status=None, resolver=None, rate_limit=DEFAULT_RATE_LIMIT):
    try:
        return _run_queue(jobs, destination, quality, log, cancel, retries=retries,
                          on_status=on_status, resolver=resolver, rate_limit=rate_limit)
    finally:
        close_native_http()


def close_native_http():
    from vidbox_native import close_worker
    close_worker()


def _run_queue(jobs, destination, quality='best', log=print, cancel=None, *, retries=5,
               on_status=None, resolver=None, rate_limit=DEFAULT_RATE_LIMIT):
    result = BatchResult([], [])
    log(f'Download folder: {Path(destination).expanduser().resolve()}')
    log(f'Speed limit: {rate_limit / 1048576:g} MB/s' if rate_limit else 'Speed limit: Unlimited')
    report = on_status or (lambda index, status: None)
    for index, media in enumerate(jobs):
        check_cancel(cancel)
        label = f'S{media.season:02d}E{media.episode:02d}' if media.kind == 'tv' else f'Movie {media.id}'
        report(index, 'Downloading')
        log(f'Queue {index + 1}/{len(jobs)}: {label}')
        try:
            saved = download_with_retries(media, destination, quality, log, cancel, retries=retries,
                                          resolver=resolver, on_retry=lambda: report(index, 'Retrying'),
                                          rate_limit=rate_limit)
            result.completed.append(saved)
            report(index, 'Complete')
        except Cancelled:
            report(index, 'Stopped')
            for pending in range(index + 1, len(jobs)):
                report(pending, 'Cancelled')
            raise
        except (ToolError, OSError) as error:
            message = redact(error)
            result.failed.append((media, message))
            report(index, 'Failed')
            log(f'{label} failed: {message}')
    return result


def gui():
    from vidbox_gui import launch
    launch()


def parse_numbers(value):
    numbers = set()
    for part in value.split(','):
        match = re.fullmatch(r'\s*(\d+)(?:\s*-\s*(\d+))?\s*', part)
        if not match:
            raise ToolError('Use comma-separated numbers or ranges, such as 1,3-5.')
        first = int(match[1])
        last = int(match[2]) if match[2] else first
        if first > last or last > 10000:
            raise ToolError('Number ranges must be ascending and no higher than 10000.')
        numbers.update(range(first, last + 1))
    return numbers


def main():
    use_background_priority()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version=f'Vidbox Downloader {APP_VERSION}')
    parser.add_argument('url', nargs='?', help='Vidbox movie or TV URL')
    parser.add_argument('--output', type=Path, default=ROOT / 'downloads', help='Destination folder')
    parser.add_argument('--quality', choices=['best', '1080', '720', '480', '360'], default='best')
    parser.add_argument('--season', type=int)
    parser.add_argument('--episode', type=int)
    parser.add_argument('--seasons', help='Multiple seasons, such as 1,3-4; selects all their available episodes')
    parser.add_argument('--episodes', help='Episode numbers/ranges to select within each specified season')
    parser.add_argument('--all-episodes', action='store_true', help='Download every listed season and episode')
    parser.add_argument('--list-episodes', action='store_true', help='List available seasons and episodes without downloading')
    parser.add_argument('--retries', type=int, choices=range(0, 21), default=5, metavar='0-20', help='Recovery retry limit (default: 5)')
    parser.add_argument('--speed-limit', default='1', metavar='MB/S', help='Download speed limit in MB/s (default: 1; 0 means unlimited)')
    parser.add_argument('--test', action='store_true', help='Fetch a fresh stream and verify one short sample only')
    parser.add_argument('--resolve-only', action='store_true', help='Print fresh stream details without downloading')
    parser.add_argument('--no-browser', action='store_true', help='Report verification requirements without opening a browser')
    args = parser.parse_args()
    if not args.url:
        gui()
        return 0
    try:
        rate_limit = parse_speed_limit(args.speed_limit)
        batch = bool(args.seasons or args.episodes or args.all_episodes or args.list_episodes)
        media = parse_media(args.url, args.season, args.episode, require_episode=not batch)
        if batch:
            catalog = Resolver().catalog(media)
            if args.list_episodes:
                print(json.dumps({'title': catalog.title, 'seasons': catalog.episodes}, indent=2))
                return 0
            seasons = parse_numbers(args.seasons) if args.seasons else ({media.season} if media.season is not None else set(catalog.episodes))
            if args.all_episodes:
                seasons = set(catalog.episodes)
            for season in seasons:
                if season not in catalog.episodes:
                    raise ToolError(f'Season {season} is not listed as available.')
            episodes = parse_numbers(args.episodes) if args.episodes else None
            jobs = catalog.jobs((season, episode) for season in seasons
                                for episode in (sorted(episodes) if episodes is not None else catalog.episodes[season]))
        else:
            jobs = [media]
        if (args.test or args.resolve_only) and len(jobs) != 1:
            raise ToolError('--test and --resolve-only need a single episode or movie selection.')
        resolver = lambda item: resolve_with_verification(item, allow_browser=not args.no_browser)
        if args.resolve_only:
            source = resolver(jobs[0])
            print(json.dumps({'title': source.title, 'url': source.url, 'referer': source.referer}, indent=2))
        elif args.test:
            with tempfile.TemporaryDirectory(prefix='vidbox-check-', dir=ROOT) as temporary:
                saved = download_with_retries(jobs[0], temporary, args.quality, test=True,
                                               retries=args.retries, resolver=resolver, rate_limit=rate_limit)
                probe = shutil.which('ffprobe')
                if probe:
                    result = subprocess.run([probe, '-v', 'error', '-show_entries', 'stream=codec_name,width,height',
                                             '-of', 'compact', str(saved)], capture_output=True, text=True, timeout=20)
                    if result.returncode:
                        raise ToolError('The sample could not be read as video.')
                    print(result.stdout.strip())
                print('Verification passed. The sample was removed; the full video was not downloaded.')
        else:
            result = run_queue(jobs, args.output, args.quality, retries=args.retries, resolver=resolver,
                               rate_limit=rate_limit)
            print(f'Queue finished: {len(result.completed)} complete, {len(result.failed)} failed.')
            if result.failed:
                return 1
        return 0
    except (ToolError, OSError) as error:
        print('Error: ' + redact(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\nStopped. Run the same URL again to resume.', file=sys.stderr)
        return 130
    finally:
        close_native_http()


if __name__ == '__main__':
    raise SystemExit(main())
