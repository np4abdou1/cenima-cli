"""Library, download queue and exit screens, driven without a terminal."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from cenima.cli import CinemaCLI, format_size
from cenima.library import MediaStore
from cenima.models import PlaybackOutcome
from cenima.picker import PickerAction, RichPicker


class ScreenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / 'media'
        self.folder.mkdir()
        console = patch('cenima.cli.CONSOLE', Console(file=io.StringIO(), width=100))
        console.start()
        self.addCleanup(console.stop)
        self.cli = object.__new__(CinemaCLI)
        self.cli.config = Mock(download_dir=str(self.folder), download_quality='720p',
                               download_speed='unlimited', download_concurrency=1, notifications=False)
        self.cli._media_store = MediaStore(Path(temporary.name) / 'media.sqlite3')
        self.cli._download_worker = Mock(error='', active={})
        self.cli._download_worker.startup_error.return_value = ''
        self.cli.run_fzf = Mock(return_value=None)
        for number in (10, 2, 1):
            self.add(f'Show S01E{number:02d}', season_number=1, episode_number=str(number),
                     show_title='Show', content_type='series')
        self.add('Film', show_title='Film', content_type='movie')
        (self.folder / 'Show S01E02.mp4').unlink()

    def add(self, title, **values):
        store = self.cli._media_store
        identity = store.enqueue({'catalog_url': 'https://catalog.test/' + title, 'show_url': 'https://catalog.test/s',
                                  'download_title': title, **values}, self.folder)
        path = self.folder / (title + '.mp4')
        path.write_bytes(b'media')
        store.complete(next(job for job in store.jobs() if job['id'] == identity), path)

    def rows(self):
        return {row['download_title']: row for row in self.cli._media_store.media()}

    def choose(self, text):
        """Answer the next menu by its label, exactly as a person would."""
        def answer(items, *args, **kwargs):
            wanted = answers.pop(0)
            return None if wanted is None else next(i for i, item in enumerate(items) if wanted in item)
        answers = list(text)
        self.cli.run_fzf = Mock(side_effect=answer)

    async def test_library_groups_episodes_in_order_and_offers_to_forget_deleted_files(self):
        shown = []

        def pick(entries, label, **options):
            shown.append([label(entry) for entry in entries])
            return None
        self.cli.run_fzf_objects = pick
        await self.cli.show_library()
        text = '\n'.join(shown[0])
        self.assertIn('Show · 2/3 episodes', text)
        self.assertIn('Film · 5 B', text)
        self.assertIn('Remove 1 entries', shown[0][-1])
        await self.cli._show_library_series('show')
        self.assertEqual([line.split(' ·')[0] for line in shown[1]], ['Show S01E01', 'Show S01E02', 'Show S01E10'])
        self.assertIn('File deleted', shown[1][1])

    def test_next_episode_skips_files_that_are_not_available(self):
        episodes = self.cli._library_entries(list(self.rows().values()))
        episodes = next(entry for entry in episodes if 'episodes' in entry)['episodes']
        self.cli.play_video = Mock(return_value=PlaybackOutcome.FINISHED)
        self.choose(['Play next · Show S01E10'])
        last = self.cli._play_library_item(episodes[0], episodes)
        self.assertEqual(last['download_title'], 'Show S01E10')
        self.assertEqual(self.cli.play_video.call_count, 2)

    async def test_deleted_file_can_be_downloaded_again_with_current_preferences(self):
        self.choose(['Download again', 'Keep browsing'])
        with patch('cenima.download.check_download_tools'):
            await self.cli._show_library_options(self.rows()['Show S01E02'])
        job = self.cli._media_store.next_pending()
        self.assertEqual((job['download_title'], job['quality'], job['recover']), ('Show S01E02', '720p', 1))
        self.cli._download_worker.start.assert_called_once()

    async def test_deleting_a_file_needs_an_explicit_second_choice(self):
        path = self.folder / 'Film.mp4'
        for confirmation in (None, 'Keep file'):
            self.choose(['Delete file from disk', confirmation])
            await self.cli._show_library_options(self.rows()['Film'])
            self.assertTrue(path.exists())
        self.choose(['Delete file from disk', 'Delete permanently'])
        await self.cli._show_library_options(self.rows()['Film'])
        self.assertFalse(path.exists())
        self.assertNotIn('Film', self.rows())

    async def test_removing_from_the_library_keeps_the_file(self):
        self.choose(['Remove from library (keep file)'])
        await self.cli._show_library_options(self.rows()['Film'])
        self.assertTrue((self.folder / 'Film.mp4').exists())
        self.assertNotIn('Film', self.rows())

    def test_already_downloaded_item_is_not_announced_as_queued(self):
        self.cli._request_downloads([self.rows()['Film']])
        self.assertEqual(self.cli.run_fzf.call_args.kwargs['title'], 'Already downloaded')
        self.cli._download_worker.start.assert_not_called()

    async def test_downloads_menu_clears_the_list_without_touching_the_library(self):
        self.choose(['Clear finished', 'Back', None])
        await self.cli.show_download_queue()
        self.assertFalse(self.cli._media_store.jobs())
        self.assertEqual(len(self.rows()), 4)

    def test_live_shortcuts_cancel_and_remove_the_highlighted_job(self):
        self.cli._media_store.enqueue({'catalog_url': 'https://catalog.test/new', 'download_title': 'New'}, self.folder)
        job = next(job for job in self.cli._media_store.jobs() if job['download_title'] == 'New')
        with patch('cenima.cli.RichPicker') as picker:
            picker.return_value.pick.side_effect = [PickerAction('cancel', job), PickerAction('remove', job),
                                                    PickerAction('back', job)]
            self.cli.show_live_downloads()
        self.cli._download_worker.cancel.assert_called_once_with(job['id'])
        self.assertNotIn('New', [job['download_title'] for job in self.cli._media_store.jobs()])

    def test_job_sent_to_idm_can_be_downloaded_here(self):
        identity = self.cli._media_store.enqueue({'catalog_url': 'https://catalog.test/idm', 'download_title': 'Idm',
                                                  'manager': 'idm'}, self.folder)
        self.cli._media_store.status(identity, 'delegated')
        job = next(job for job in self.cli._media_store.jobs() if job['id'] == identity)
        self.choose(['Download here instead'])
        with patch('cenima.cli.RichPicker') as picker:
            picker.return_value.pick.side_effect = [job, None]
            self.cli.show_live_downloads()
        self.assertEqual(self.cli._media_store.next_pending()['manager'], 'builtin')

    def test_exit_asks_only_while_something_is_downloading(self):
        self.assertTrue(self.cli.confirm_exit())
        self.cli.run_fzf.assert_not_called()
        self.cli._download_worker.active = {'one': object()}
        self.choose(['Keep downloading', 'Pause downloads and exit', None])
        self.assertEqual([self.cli.confirm_exit() for _ in range(3)], [False, True, False])

    def test_folder_change_resumes_the_queue_even_when_the_move_fails(self):
        worker = self.cli._download_worker
        for failure in (None, OSError('denied')):
            worker.is_running.side_effect = [True, False]
            worker.start.reset_mock()
            with patch('cenima.storage.consolidate', side_effect=failure, return_value={}):
                if failure:
                    with self.assertRaises(OSError):
                        self.cli.set_download_folder(str(self.folder))
                else:
                    self.cli.set_download_folder(str(self.folder))
            worker.start.assert_called_once()

    def test_catalog_badges_show_downloaded_and_queued_episodes(self):
        self.cli._media_store.enqueue({'catalog_url': 'https://catalog.test/q', 'download_title': 'Q'}, self.folder)
        badge = self.cli._download_badges()
        self.assertIn('Downloaded', badge({'url': 'https://catalog.test/Film/'}))
        self.assertIn('In queue', badge({'url': 'https://catalog.test/q'}))
        self.assertEqual(badge({'url': 'https://catalog.test/other'}), '')

    def test_sizes_and_letter_shortcuts(self):
        self.assertEqual([format_size(value) for value in (0, 2048, 5 * 1024**2, 3 * 1024**3)],
                         ['0 B', '2 KB', '5 MB', '3.0 GB'])
        picker = RichPicker(Console(file=io.StringIO(), force_terminal=True, width=40, height=10),
                            {'primary': 'cyan', 'accent': 'blue'})
        with patch('cenima.picker.raw_terminal'), patch('cenima.picker.read_key', side_effect=['O']):
            result = picker.pick(['a'], str, shortcuts={'o': 'options'})
        self.assertEqual((result.action, result.index), ('options', 0))
