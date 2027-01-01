"""Regressions found in the downloads audit, with real yt-dlp transfers where needed."""
import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cenima import transfer_safety
from cenima.download import (DownloadError, LocalTransferError, download_catalog_item, download_stream,
                             partial_root)
from cenima.processor import ServerProcessor, StreamURL

PAGE = 'https://catalog.test/item'


class ServerChoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_quality_preference_picks_the_nearest_offer(self):
        links = ''.join(f'<a href="/d/abc12345{suffix}">x</a>' for suffix in ('_l', '_n', '_h', '_x'))
        for wanted, offered, expected in (('best', links, '_x'), ('1080p', links, '_x'), ('720p', links, '_h'),
                                          ('480p', links, '_n'), ('360p', links, '_l'),
                                          ('480p', '<a href="/d/abc12345_x">x</a>', '_x')):
            with self.subTest(wanted=wanted):
                session = Mock()
                session.get.return_value = Mock(status_code=200, text='<a class="submit-btn" href="/v.mp4">DL</a>')
                processor = ServerProcessor(session=session)
                self.assertTrue(processor._handle_vidtube_pro('https://host.test/d/abc12345.html', offered,
                                                              processor.headers, wanted))
                self.assertTrue(session.get.call_args.args[0].endswith(expected))

    async def test_local_problem_stops_instead_of_trying_every_server(self):
        servers = [{'name': str(i), 'video_url': StreamURL('https://cdn.test/v.mp4')} for i in range(4)]
        scraper = Mock(base_url='https://catalog.test')
        scraper.fetch_episode_servers.return_value = servers
        with patch('cenima.download.download_stream', new_callable=AsyncMock,
                   side_effect=LocalTransferError('Not enough disk space')) as transfer:
            with self.assertRaisesRegex(DownloadError, 'disk space'):
                await download_catalog_item(scraper, {'url': PAGE}, 'out', 'T')
        self.assertEqual(transfer.await_count, 1)

    async def test_missing_servers_are_explained(self):
        scraper = Mock(base_url='https://catalog.test')
        scraper.fetch_episode_servers.return_value = []
        with self.assertRaisesRegex(DownloadError, 'No download servers were found'):
            await download_catalog_item(scraper, {'url': PAGE}, 'out', 'T')


@unittest.skipUnless(importlib.util.find_spec('yt_dlp') and shutil.which('ffmpeg'),
                     'Requires optional yt-dlp and ffmpeg')
class TransferTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        clip = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x90:r=10', '-t', '2',
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p']
        subprocess.run(clip + [str(cls.root / 'clip.mp4')], check=True, capture_output=True)
        subprocess.run(clip + ['-g', '10', '-f', 'hls', '-hls_time', '1', '-hls_playlist_type', 'vod',
                               str(cls.root / 'media.m3u8')], check=True, capture_output=True)
        variant = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=160x90\n'
        (cls.root / 'master.m3u8').write_text(variant + 'media.m3u8\n')
        (cls.root / 'live.m3u8').write_text(
            (cls.root / 'media.m3u8').read_text().replace('#EXT-X-ENDLIST', ''))
        (cls.root / 'live-master.m3u8').write_text(variant + 'live.m3u8\n')
        (cls.root / 'page.html').write_text('<html>blocked</html>')

        class Handler(SimpleHTTPRequestHandler):
            def do_HEAD(self):
                if self.path == '/slow.mp4':
                    time.sleep(1.5)
                    self.path = '/clip.mp4'
                super().do_HEAD()

            def do_GET(self):
                if self.path == '/slow.mp4':
                    self.path = '/clip.mp4'
                super().do_GET()

            def log_message(self, *args):
                pass
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=cls.temp.name))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}/'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.temp.cleanup()

    async def fetch(self, name, folder, **options):
        return await download_stream(self.base + name, self.root / folder, 'Title', PAGE, **options)

    async def test_multi_quality_playlist_downloads_and_live_playlist_is_refused(self):
        result = await self.fetch('master.m3u8', 'master')
        self.assertGreater(result.path.stat().st_size, 0)
        for name in ('live.m3u8', 'live-master.m3u8'):
            with self.assertRaisesRegex(DownloadError, 'Live'):
                await self.fetch(name, 'live')

    async def test_rejected_file_is_never_published_and_the_next_server_works(self):
        real, calls = transfer_safety.validate_media, []

        async def validate(path, **options):
            calls.append(path)
            if len(calls) == 1:
                raise transfer_safety.IntegrityError('damaged')
            return await real(path, **options)
        out = self.root / 'rejected'
        with patch('cenima.transfer_safety.validate_media', validate):
            with self.assertRaisesRegex(DownloadError, 'damaged'):
                await self.fetch('clip.mp4', 'rejected')
            self.assertFalse(list(out.glob('*.mp4')))
            result = await self.fetch('clip.mp4?server=2', 'rejected')
        self.assertEqual(result.path.parent, out.resolve())
        # Success removes every fragment and keeps only the ownership record.
        self.assertEqual({entry.name for entry in partial_root(out, 'Title').iterdir()},
                         {'owner.json', 'download.lock'})

    async def test_finished_transfer_interrupted_while_verifying_is_not_downloaded_again(self):
        async def interrupted(path, **options):
            raise asyncio.CancelledError()
        with patch('cenima.transfer_safety.validate_media', interrupted):
            with self.assertRaises(asyncio.CancelledError):
                await self.fetch('clip.mp4', 'interrupted')
        with patch('cenima.download.asyncio.create_subprocess_exec',
                   wraps=asyncio.create_subprocess_exec) as launch:
            result = await self.fetch('clip.mp4', 'interrupted')
        self.assertFalse([call for call in launch.call_args_list if '--force-generic-extractor' in call.args])
        self.assertEqual(result.path.read_bytes(), (self.root / 'clip.mp4').read_bytes())

    async def test_slow_server_does_not_freeze_other_downloads(self):
        longest, finished = 0, False

        async def heartbeat():
            nonlocal longest
            previous = time.monotonic()
            while not finished:
                await asyncio.sleep(0.02)
                longest, previous = max(longest, time.monotonic() - previous), time.monotonic()
        beat = asyncio.create_task(heartbeat())
        await self.fetch('slow.mp4', 'slow')
        finished = True
        await beat
        self.assertLess(longest, 1)

    async def test_known_size_is_compared_with_free_space_before_transfer(self):
        with patch('cenima.download.asyncio.create_subprocess_exec') as launch, \
                patch('cenima.transfer_safety.shutil.disk_usage',
                      return_value=Mock(free=transfer_safety.DISK_RESERVE + 10)):
            with self.assertRaisesRegex(LocalTransferError, 'Not enough disk space'):
                await self.fetch('clip.mp4', 'full')
        launch.assert_not_called()

    async def test_web_page_is_reported_clearly(self):
        with self.assertRaisesRegex(DownloadError, 'web page instead of a video'):
            await self.fetch('page.html', 'page')

    async def test_processing_steps_are_not_treated_as_a_stall(self):
        import sys
        code = "import time; print('[Merger] Merging', flush=True); time.sleep(1); raise SystemExit(3)"
        messages = []
        with patch('cenima.download.check_download_tools', return_value=[sys.executable, '-c', code]):
            with self.assertRaisesRegex(DownloadError, 'exited with code 3'):
                await self.fetch('clip.mp4', 'merge', stall_timeout=0.6, on_progress=messages.append)
        self.assertIn('100% · Processing video', messages)
