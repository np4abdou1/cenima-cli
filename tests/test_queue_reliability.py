"""Regressions found in the downloads and library audit: queue state and storage."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from cenima.download import DownloadResult, clean_partials, partial_root
from cenima.history import HistoryManager
from cenima.library import MediaStore
from cenima.models import (WatchProgress, canonical_content_url, catalog_owner, content_identity,
                           owns_catalog_item)
from cenima.scraper import TopCinemaScraper
from cenima.storage import consolidate, leftover_files, remove_leftovers
from cenima.watch_later import WatchLaterStore
from cenima.worker import DownloadWorker

OLD, NEW = 'https://topcineema.co', 'https://topcineema.guru'


def former_hash(url):
    return hashlib.sha256(url.encode()).hexdigest()


class MirrorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_every_site_spelling_has_one_identity(self):
        values = {canonical_content_url(f'https://{host}/episode/x/') for host in
                  ('topcinema.to', 'topcinemaa.one', 'topcineema.co', 'topcineema.guru')}
        self.assertEqual(values, {'topcinema:/episode/x'})
        self.assertNotEqual(canonical_content_url('https://topcinematic.example/x'), 'topcinema:/x')

    def test_files_owned_under_a_former_identity_are_still_recognised(self):
        for owner_host in (OLD, NEW):
            self.assertTrue(owns_catalog_item(former_hash(owner_host + '/x'), NEW + '/x'))
        self.assertTrue(owns_catalog_item(catalog_owner(OLD + '/x'), 'https://topcinema.to/x'))
        self.assertFalse(owns_catalog_item(former_hash(OLD + '/other'), NEW + '/x'))

    def test_saved_links_on_retired_mirrors_follow_the_current_site(self):
        scraper = TopCinemaScraper(base_url='https://topcineema.info', auto_discover=False)
        for saved in (OLD + '/movie/x/', 'https://topcinema.to/movie/x/', 'topcinema:/movie/x/'):
            self.assertEqual(scraper._normalize_url_domain(saved), 'https://topcineema.info/movie/x/')

    def test_parked_mirror_is_not_mistaken_for_the_site(self):
        scraper = TopCinemaScraper(base_url='https://topcineema.info', auto_discover=False)
        scraper.session = Mock()
        for body, expected in (('<html>parked</html>', None),
                               ('<link href="/wp-content/themes/movies2023/x.css">', 'https://topcinema.cc')):
            scraper.session.get.return_value = Mock(status_code=200, url='https://topcinema.cc/', text=body)
            self.assertEqual(scraper._probe_candidate('https://topcinema.cc', use_self_session=True), expected)

    def test_watch_history_and_watch_later_survive_the_identity_change(self):
        url = OLD + '/series/x'
        values = [url, 'episode', 1, '2', '']
        former = 'v2:' + hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()
        progress = WatchProgress(show_title='X', show_url=url, content_type='series', season_number=1,
                                 episode_number='2', time_pos=50, duration=100, content_id=former)
        path = self.root / 'history.json'
        path.write_text(json.dumps({former: progress.model_dump(mode='json')}), encoding='utf-8')
        found = HistoryManager(path).get_progress('X', 1, '2', show_url=NEW + '/series/x')
        self.assertEqual(found.time_pos, 50)

        movie = 'v2:' + hashlib.sha256(json.dumps([url, 'movie', None, None, '']).encode()).hexdigest()
        later = self.root / 'later.json'
        later.write_text(json.dumps({movie: {'title': 'X', 'url': url, 'show_url': url,
                                             'content_type': 'movie'}}), encoding='utf-8')
        self.assertTrue(WatchLaterStore(later).contains({'url': NEW + '/series/x', 'content_type': 'movie'}))


class QueueTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'media'
        self.folder.mkdir()
        self.store = MediaStore(self.root / 'media.sqlite3')

    def item(self, path='/one', title='Show S01E01', **values):
        return {'catalog_url': OLD + path, 'show_url': OLD + '/show', 'show_title': 'Show',
                'download_title': title, 'content_type': 'movie', **values}

    def finish(self, **values):
        item = self.item(**values)
        identity = self.store.enqueue(item, self.folder)
        path = self.folder / (item['download_title'] + '.mp4')
        path.write_bytes(b'media')
        self.store.complete(next(j for j in self.store.jobs() if j['id'] == identity), path)
        return identity, path

    def job(self, identity):
        return next(job for job in self.store.jobs() if job['id'] == identity)

    def test_upgrade_merges_mirror_duplicates_and_keeps_a_backup(self):
        path = self.root / 'old.sqlite3'
        db = sqlite3.connect(str(path))
        db.executescript('''
            CREATE TABLE jobs (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                updated REAL NOT NULL, progress TEXT NOT NULL DEFAULT '');
            CREATE TABLE media (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL,
                path TEXT NOT NULL, bytes INTEGER NOT NULL, updated REAL NOT NULL);''')
        done = self.folder / 'Done.mp4'
        done.write_bytes(b'media')

        def add(identity, host, page, title, status, created):
            metadata = {**self.item(page, title), 'catalog_url': host + page}
            db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)', (identity, json.dumps(metadata),
                       str(self.folder), status, '', created, created, ''))
            return json.dumps(metadata)
        metadata = add('a', OLD, '/done', 'Done', 'completed', 1)
        db.execute('INSERT INTO media VALUES (?,?,?,?,?,?)', ('a', metadata, str(self.folder), str(done), 5, 1))
        add('b', NEW, '/done', 'Done', 'running', 2)
        add('c', OLD, '/wait', 'Wait', 'failed', 3)
        add('d', NEW, '/wait', 'Wait', 'pending', 4)
        add('e', NEW, '/different', 'Done', 'failed', 5)
        db.commit()
        db.close()

        store = MediaStore(path)
        jobs = {job['id']: job for job in store.jobs()}
        self.assertEqual(set(jobs), {'a', 'c', 'e'})
        self.assertEqual(jobs['a']['status'], 'completed')
        self.assertEqual((jobs['c']['status'], jobs['c']['recover']), ('pending', 1))
        self.assertTrue(jobs['c']['catalog_url'].startswith(NEW))
        self.assertEqual(jobs['e']['download_title'], 'Done (2)')
        self.assertTrue(store.media()[0]['available'])
        backup = sqlite3.connect(str(path.with_name('old.before-v2.sqlite3')))
        self.assertEqual(backup.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 5)
        backup.close()
        self.assertEqual(len(MediaStore(path).jobs()), 3)

    def test_request_reports_what_happened(self):
        identity, _ = self.finish()
        mirror = {**self.item(), 'catalog_url': NEW + '/one'}
        self.assertEqual(self.store.request(mirror, self.folder), (identity, 'available'))
        self.assertEqual(self.store.request(self.item('/two', 'Two'), self.folder)[1], 'queued')
        self.assertEqual(self.store.request(self.item('/two', 'Two'), self.folder)[1], 'active')
        self.store.clear_finished()
        self.assertEqual(self.store.request(mirror, self.folder), (identity, 'available'))

    def test_queueing_again_uses_the_newest_preferences(self):
        identity = self.store.enqueue(self.item(quality='best', speed='unlimited', manager='idm'), self.folder)
        for status in ('failed', 'pending', 'delegated'):
            self.store.status(identity, status)
            self.store.enqueue(self.item(quality='480p', speed='2MB/s', manager='builtin'), self.folder)
            job = self.job(identity)
            self.assertEqual((job['status'], job['quality'], job['speed'], job['manager']),
                             ('pending', '480p', '2MB/s', 'builtin'))

    def test_changed_or_deleted_library_file_can_be_downloaded_again(self):
        identity, path = self.finish()
        path.write_bytes(b'different')
        self.assertEqual(self.store.media()[0]['state'], 'changed')
        self.assertEqual(self.store.request(self.item(), self.folder), (identity, 'queued'))
        self.assertEqual(self.job(identity)['recover'], 1)
        # Pausing overwrites the visible message, but must not lose the permission to recover.
        self.store.progress(identity, 'Paused on exit')
        self.assertEqual(MediaStore(self.store.path).next_pending()['recover'], 1)

    def test_different_titles_with_one_name_get_separate_files(self):
        self.finish()
        identity = self.store.enqueue(self.item('/remake'), self.folder)
        self.assertEqual(self.job(identity)['download_title'], 'Show S01E01 (2)')

    def test_removing_entries_keeps_files_and_deleting_is_limited_to_intact_files(self):
        identity, path = self.finish()
        self.store.forget_media([identity])
        self.assertTrue(path.exists())
        self.assertFalse(self.store.media() or self.store.jobs())
        identity, path = self.finish()
        path.write_bytes(b'edited by the user')
        with self.assertRaises(FileNotFoundError):
            self.store.delete_media(identity)
        self.assertTrue(path.exists())
        path.write_bytes(b'media')
        self.store.delete_media(identity)
        self.assertFalse(path.exists() or self.store.media())

    def test_unplugged_drive_is_not_forgotten_when_the_folder_changes(self):
        _, path = self.finish()
        unplugged = self.root / 'unplugged'
        self.folder.rename(unplugged)
        self.assertEqual(self.store.media()[0]['state'], 'offline')
        consolidate(self.store, self.root / 'new')
        unplugged.rename(self.folder)
        self.assertTrue(self.store.media()[0]['available'])
        self.assertEqual(Path(self.store.media()[0]['path']), path.resolve())

    def test_moving_the_folder_keeps_the_recorded_checksum(self):
        _, path = self.finish()
        root = partial_root(self.folder, 'Show S01E01')
        root.mkdir(parents=True)
        (root / 'owner.json').write_text(json.dumps({'identity': former_hash(OLD + '/one'), 'completed': {
            'name': path.name, 'bytes': 5, 'sha256': 'abc', 'duration': 9}}), encoding='utf-8')
        target = self.root / 'new'
        consolidate(self.store, target)
        saved = json.loads((partial_root(target, 'Show S01E01') / 'owner.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['completed']['sha256'], 'abc')

    def test_auto_cleanup_only_removes_transfer_folders(self):
        root = partial_root(self.folder, 'Title')
        source = root / '1234567890abcdef'
        source.mkdir(parents=True)
        for name in ('recovered', 'notes'):
            (root / name).mkdir()
        clean_partials(root)
        self.assertEqual({p.name for p in root.iterdir()}, {'recovered', 'notes'})

    def test_cleanup_only_removes_fragments_of_finished_downloads(self):
        self.finish()
        self.store.enqueue(self.item('/two', 'Two'), self.folder)
        kept = []
        for title, completed in (('Show S01E01', True), ('Two', True), ('Unknown', False)):
            root = partial_root(self.folder, title)
            (root / 'source').mkdir(parents=True)
            (root / 'recovered').mkdir()
            state = {'identity': 'x', **({'completed': {'name': 'n'}} if completed else {})}
            (root / 'owner.json').write_text(json.dumps(state), encoding='utf-8')
            (root / 'source' / 'a.part').write_bytes(b'12345')
            (root / 'recovered' / 'copy.mp4').write_bytes(b'user')
            kept += [root / 'owner.json', root / 'recovered' / 'copy.mp4']
        files = leftover_files(self.store, self.folder)
        self.assertEqual([path.parent.parent for path in files], [partial_root(self.folder, 'Show S01E01')])
        self.assertEqual(remove_leftovers(files), 5)
        self.assertTrue(all(path.exists() for path in kept))
        self.assertTrue((partial_root(self.folder, 'Two') / 'source' / 'a.part').exists())

    def test_cleanup_skips_linked_title_directory(self):
        target = self.root / 'unrelated'
        (target / '1234567890abcdef').mkdir(parents=True)
        (target / 'owner.json').write_text('{"completed": true}', encoding='utf-8')
        saved = target / '1234567890abcdef' / 'notes.txt'
        saved.write_bytes(b'keep')
        link = partial_root(self.folder, 'Title')
        link.parent.mkdir()
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        self.assertEqual(leftover_files(self.store, self.folder), [])
        clean_partials(link)
        self.assertEqual(saved.read_bytes(), b'keep')

    def test_cleanup_keeps_unfinished_work_when_the_folder_is_reached_through_a_link(self):
        self.store.enqueue(self.item('/two', 'Two'), self.folder)
        root = partial_root(self.folder, 'Two')
        (root / 'source').mkdir(parents=True)
        (root / 'owner.json').write_text('{"completed": {"name": "n"}}', encoding='utf-8')
        (root / 'source' / 'a.part').write_bytes(b'12345')
        link = self.folder.parent / 'link'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(self.folder), str(link))
        else:
            link.symlink_to(self.folder, target_is_directory=True)
        self.assertEqual(leftover_files(self.store, link), [])

    def wait_for(self, predicate):
        deadline = time.monotonic() + 8
        while not predicate():
            self.assertLess(time.monotonic(), deadline, 'Background worker timed out')
            time.sleep(0.02)

    def test_job_left_active_by_a_closed_session_can_be_cancelled(self):
        identity = self.store.enqueue(self.item(), self.folder)
        self.store.status(identity, 'running')
        with self.store.worker_lock():
            self.assertFalse(DownloadWorker(self.store, None).cancel(identity))
        self.assertTrue(DownloadWorker(self.store, None).cancel(identity))
        self.assertEqual(self.job(identity)['status'], 'cancelled')

    def test_cancel_before_the_first_step_never_leaves_a_job_active(self):
        identity = self.store.enqueue(self.item(), self.folder)
        worker = DownloadWorker(self.store, lambda: object())
        worker.cancelled.add(identity)
        try:
            worker.start()
            self.wait_for(lambda: self.job(identity)['status'] == 'cancelled')
        finally:
            worker.shutdown()

    def test_repeated_cancel_and_exit_never_interrupt_process_cleanup(self):
        for again in (True, False):
            started, cleaned = threading.Event(), []
            identity = self.store.enqueue(self.item(), self.folder)

            async def transfer(*args):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0.3)  # Stands for stopping yt-dlp and its children.
                    cleaned.append(True)
            with patch('cenima.worker.download_catalog_item', side_effect=transfer):
                worker = DownloadWorker(self.store, lambda: object())
                worker.start()
                self.assertTrue(started.wait(5))
                if again:
                    worker.cancel(identity)
                    worker.cancel(identity)
                worker.shutdown()
            self.assertEqual(cleaned, [True])
            self.assertFalse(worker.is_running())

    def test_second_window_explains_who_runs_the_queue(self):
        with self.store.worker_lock():
            worker = DownloadWorker(self.store, None)
            worker.start()
            self.assertIn('another session', worker.startup_error())
            worker.shutdown()

    def test_notification_counts_only_the_current_batch(self):
        self.finish()
        messages = []

        async def transfer(scraper, item, directory, title, progress):
            path = Path(directory) / (title + '.mp4')
            path.write_bytes(b'media')
            return DownloadResult(path)
        with patch('cenima.worker.download_catalog_item', side_effect=transfer):
            worker = DownloadWorker(self.store, lambda: object(), True, lambda _, text: messages.append(text))
            try:
                for number in (2, 3):
                    self.store.enqueue(self.item(f'/{number}', f'Title {number}'), self.folder)
                    worker.start()
                    self.wait_for(lambda: len(messages) == number - 1)
            finally:
                worker.shutdown()
        self.assertEqual(messages, ['1 completed · 0 failed'] * 2)
