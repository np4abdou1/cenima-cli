"""Subtitles saved beside downloaded videos: adding, moving, deleting and playing them."""
import asyncio
import json
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import cenima.cli as cli_module
from cenima.download import DownloadResult
from cenima.identity import Candidate, TitleFinder
from cenima.library import MediaStore
from cenima.storage import consolidate, rename_managed_title
from cenima.subtitles import online, sidecar
from cenima.subtitles.player import RAISED, SubtitleProblem
from cenima.worker import DownloadWorker
from test_subtitles import FRENCH, PAGE, SRT, WEB, Player, app, script  # noqa: F401

DUNE = Candidate('tt1160419', 'Dune', 2021, 2021)


@pytest.fixture
def media(app, tmp_path):  # noqa: F811
    folder = tmp_path / 'media'
    folder.mkdir()
    app.config.download_dir = str(folder)
    app._media_store = MediaStore(tmp_path / 'media.sqlite3')
    app._download_worker = Mock(error='', active={})
    app._download_worker.startup_error.return_value = ''
    return folder


def add(app, folder, title, **values):  # noqa: F811
    """A finished download; returns its library row."""
    store = app._media_store
    identity = store.enqueue({'catalog_url': PAGE + title, 'show_url': PAGE, 'show_title': 'Dune',
                              'download_title': title, 'content_type': 'movie', **values}, folder)
    path = folder / (title + '.mp4')
    path.write_bytes(b'video ' + title.encode())
    store.complete(next(job for job in store.jobs() if job['id'] == identity), path)
    return next(row for row in store.media() if row['id'] == identity)


def names(folder):
    return sorted(path.name for path in Path(folder).iterdir() if path.is_file())


def test_only_files_named_like_the_video_belong_to_it(tmp_path):
    for name in ('Film.mp4', 'Film.en.srt', 'Film.fre.vtt', 'Film.srt', 'Film.2.de.srt', 'Film 2.en.srt',
                 'Film.notes.srt', 'Film.en.txt', 'Other.en.srt'):
        (tmp_path / name).write_bytes(SRT)
    assert sidecar.beside(tmp_path / 'Film.mp4') == [('en', tmp_path / 'Film.en.srt'), ('fr', tmp_path / 'Film.fre.vtt')]
    assert sidecar.beside(tmp_path / 'nowhere' / 'Film.mp4') == []


def test_a_file_already_there_is_only_replaced_on_request(tmp_path):
    video, new = tmp_path / 'Film [1].mp4', tmp_path / 'cache.en.ass'
    video.write_bytes(b'v')
    new.write_bytes(b'new')
    mine = tmp_path / 'Film [1].en.srt'
    mine.write_bytes(b'mine')
    assert sidecar.place(new, video, 'en') == mine and mine.read_bytes() == b'mine'
    assert sidecar.place(new, video, 'eng', replace=True).name == 'Film [1].en.ass' and not mine.exists()
    with pytest.raises(ValueError):
        sidecar.place(new, video, '')
    video.unlink()
    with pytest.raises(ValueError):
        sidecar.place(new, video, 'fr')


def test_subtitles_are_deleted_renamed_and_moved_with_their_video(app, media, tmp_path):  # noqa: F811
    store, row = app._media_store, add(app, media, 'Dune')
    add(app, media, 'Dune 2')
    for name in ('Dune.en.srt', 'Dune.fr.srt', 'Dune 2.en.srt', 'Dune.srt'):
        (media / name).write_bytes(SRT)
    rename_managed_title(store, row['id'], 'Arrakis')
    assert {'Arrakis.mp4', 'Arrakis.en.srt', 'Arrakis.fr.srt', 'Dune 2.en.srt', 'Dune.srt'} <= set(names(media))
    target = tmp_path / 'new'
    target.mkdir()
    (target / 'Arrakis.fr.srt').write_bytes(b'another file')
    assert consolidate(store, target)['moved'] == 2
    assert names(target) == ['Arrakis.en.srt', 'Arrakis.fr.srt', 'Arrakis.mp4', 'Dune 2.en.srt', 'Dune 2.mp4']
    assert (target / 'Arrakis.fr.srt').read_bytes() == b'another file' and (media / 'Arrakis.fr.srt').exists()
    store.delete_media(row['id'])
    assert names(target) == ['Dune 2.en.srt', 'Dune 2.mp4']


def test_an_identical_copy_in_the_new_folder_keeps_the_subtitles(app, media, tmp_path):  # noqa: F811
    row = add(app, media, 'Dune')
    (media / 'Dune.en.srt').write_bytes(SRT)
    target = tmp_path / 'new'
    target.mkdir()
    (target / 'Dune.mp4').write_bytes(Path(row['path']).read_bytes())
    assert consolidate(app._media_store, target)['deduplicated'] == 1
    assert names(target) == ['Dune.en.srt', 'Dune.mp4'] and names(media) == []


def test_downloads_are_unchanged_until_online_subtitles_are_on(app):  # noqa: F811
    app.run_fzf = Mock()
    app.config.subtitle_language = 'en'
    assert app.pick_download_subtitles() == []
    app.config.online_subtitles, app.config.download_subtitles = True, 'no'
    assert app.pick_download_subtitles() == []
    app.config.download_subtitles, app.config.subtitle_second_language = 'mine', 'fr'
    assert app.pick_download_subtitles() == ['en', 'fr']
    app.run_fzf.assert_not_called()


def test_the_question_offers_none_mine_or_several(app):  # noqa: F811
    app.config.online_subtitles, app.config.subtitle_language = True, 'en'
    screens = script(app, 'No subtitles')
    assert app.pick_download_subtitles() == [] and screens[0].items[1] == 'English' and screens[0].initial_index == 1
    script(app, 'English')
    assert app.pick_download_subtitles() == ['en']
    script(app, None)
    assert app.pick_download_subtitles() is None
    app.run_fzf = Mock(side_effect=[2, [], 2, [0, 1]])
    assert app.pick_download_subtitles() == ['en', 'ar']


def test_a_queued_download_keeps_its_languages_and_title(app, media):  # noqa: F811
    app.pick_download_subtitles = Mock(return_value=['en'])
    with patch('cenima.download.check_download_tools'), patch('cenima.managers.detected_managers', return_value=['builtin']):
        script(app, 'Keep')
        asyncio.run(app._queue_download_entries([({'url': PAGE}, None)]))
        job = app._media_store.next_pending()
        assert job['subtitles'] == ['en']
        assert job['subtitle_video'] == {'title': 'Dune: Part Two 2024', 'year': 2024, 'seasons': [],
                                         'quality': '1080p BluRay', 'special': False}
        assert app._saved_video(job) == app._subtitle_video()
        app.pick_download_subtitles.return_value = None
        app._request_downloads = Mock()
        asyncio.run(app._queue_download_entries([({'url': PAGE}, None)]))
        app._request_downloads.assert_not_called()


def run_queue(app, folder, subtitles, until):  # noqa: F811
    async def transfer(scraper, item, directory, title, progress):
        path = Path(directory) / (title + '.mp4')
        path.write_bytes(b'video')
        return DownloadResult(path)
    store = app._media_store
    store.enqueue({'catalog_url': PAGE, 'show_url': PAGE, 'show_title': 'Dune', 'download_title': 'Dune',
                   'subtitles': ['en', 'fr']}, folder)
    with patch('cenima.worker.download_catalog_item', side_effect=transfer):
        worker = DownloadWorker(store, object, subtitles=subtitles)
        worker.start()
        try:
            end = time.time() + 10
            while not until(store.jobs()[0]) and time.time() < end:
                time.sleep(0.02)
        finally:
            worker.shutdown()
    return store.jobs()[0]


def test_the_queue_saves_subtitles_and_reports_a_missing_language(app, media):  # noqa: F811
    app.config.remember_history = False
    with patch.object(TitleFinder, 'search', return_value=(DUNE, [DUNE])), patch.object(cli_module, 'background_catalogue'), \
            patch.object(online, 'search', return_value=[WEB]), patch.object(online, 'fetch', return_value=SRT):
        job = run_queue(app, media, app.add_download_subtitles, lambda job: 'French' in job['progress'])
    assert job['status'] == 'completed' and job['progress'] == '100% · Complete · No French subtitles were found'
    assert names(media) == ['Dune.en.srt', 'Dune.mp4'] and app._media_store.media()[0]['available']
    assert 'No French' in app._download_row(job)


@pytest.mark.parametrize('error, note', [(ConnectionError('https://x.test/secret'), 'Subtitles were not added'),
                                         (SubtitleProblem('No subtitles yet: x'), 'No subtitles yet: x')])
def test_a_subtitle_problem_never_fails_the_download(app, media, error, note):  # noqa: F811
    with patch.object(app, '_add_beside', side_effect=error, create=True):
        job = run_queue(app, media, app.add_download_subtitles, lambda job: note in job['progress'])
    assert (job['status'], job['error'], job['progress']) == ('completed', '', f'100% · Complete · {note}')


def test_closing_the_app_while_subtitles_are_searched_keeps_the_video(app, media):  # noqa: F811
    searching = threading.Event()

    def slow(job, path, stopped):
        searching.set()
        end = time.time() + 10
        while not stopped() and time.time() < end:
            time.sleep(0.02)
        return ''
    job = run_queue(app, media, slow, lambda job: searching.is_set())
    assert job['status'] == 'completed' and 'Adding' not in job['progress'] and names(media) == ['Dune.mp4']


def local(app, row):  # noqa: F811
    from cenima.mpv import MpvState
    app._restore_media_context(row)
    app.player_ready = Mock(return_value=True)
    with patch.object(cli_module, 'run_mpv_monitored', return_value=(0, MpvState())) as mpv:
        app.play_video(row['path'], local_file=True, start_at=0, season_num=row.get('season_number'),
                       ep_num=row.get('episode_number'))
    return mpv.call_args.kwargs


def test_a_downloaded_video_plays_offline_with_its_subtitle_and_delay(app, media):  # noqa: F811
    row = add(app, media, 'Dune')
    assert local(app, row)['extra_args'] == ['--sub-auto=exact'] and local(app, row)['companion'] is None
    for code in ('en', 'fr'):
        (media / f'Dune.{code}.srt').write_bytes(SRT)
    app.config.subtitle_second_language, app.config.mpv_args = 'fr', ['--sub-pos=100']
    with patch('cenima.public_data.fetch', side_effect=AssertionError('no network')):
        call = local(app, row)
    assert call['extra_args'] == ['--sub-auto=exact', '--slang=fr,en', f'--sub-pos={RAISED}', '--sub-pos=100']
    player = Player(**{'sub-delay': 0.7})
    for _ in range(3):
        call['companion'].position(player, 1)
    assert '--sub-delay=0.7' in local(app, row)['extra_args'] and player.commands == []
    (media / 'Dune.fr.srt').write_bytes(SRT + b'\n')  # Another file starts without the old delay.
    assert not any('delay' in option for option in local(app, row)['extra_args'])
    app.subtitle_choices.turn_off(app._saved_video(row).page, 'x')
    call = local(app, row)
    assert '--sid=no' in call['extra_args'] and call['companion'] is None


def test_the_library_finds_replaces_and_deletes_subtitles(app, media, tmp_path):  # noqa: F811
    row = add(app, media, 'Dune')
    app.title_ids.save(row['show_url'], DUNE)
    with patch.object(online, 'search', return_value=[WEB, FRENCH]), patch.object(online, 'fetch', return_value=SRT):
        screens = script(app, 'Subtitles', 'Find', 'English', 'EVO', None)
        asyncio.run(app._show_library_options(row))
    assert 'none' in screens[1].subtitle and 'English' in screens[-1].subtitle
    assert (media / 'Dune.en.srt').read_bytes() == SRT
    mine = tmp_path / 'mine.srt'
    mine.write_bytes(SRT.replace(b'Hello', b'Mine'))
    app.ask_text = Mock(return_value=str(mine))
    script(app, 'Use a file', 'English', 'Keep', 'Use a file', 'English', 'Replace', None)
    asyncio.run(app.library_subtitles(row))
    assert b'Mine' in (media / 'Dune.en.srt').read_bytes()
    screens = script(app, 'Delete file', 'Keep file')
    asyncio.run(app._show_library_options(row))
    assert 'subtitle files are deleted too' in screens[1].subtitle
    script(app, 'Delete the English', None)
    asyncio.run(app.library_subtitles(row))
    assert names(media) == ['Dune.mp4']


def test_a_whole_show_gets_the_same_languages(app, media):  # noqa: F811
    rows = [add(app, media, f'Dune S01E0{number}', content_type='series', season_number=1, episode_number=str(number))
            for number in (1, 2, 3)]
    (media / 'Dune S01E01.en.srt').write_bytes(b'mine')
    app.config.subtitle_language, app.config.online_subtitles = 'en', True
    screens = []

    def pick(items, **options):
        screens.append((items, options))
        return [0] if options.get('multi') else None
    app.run_fzf = pick
    videos = [{'season': 1, 'episode': number} for number in (1, 2, 3)]
    with patch.object(TitleFinder, 'search', return_value=(DUNE, [DUNE])), patch.object(cli_module, 'background_catalogue') as site, \
            patch.object(TitleFinder, 'meta', return_value={'videos': videos}), \
            patch.object(online, 'search', side_effect=[[WEB], []]), patch.object(online, 'fetch', return_value=SRT):
        site.return_value.get_show_details.return_value = {}
        asyncio.run(app.series_subtitles('Dune', rows))
    assert screens[-1][1]['subtitle'] == '1 file added · 1 to look at'
    assert 'S01E03: no English' in screens[-1][0][0]
    assert (media / 'Dune S01E01.en.srt').read_bytes() == b'mine' and (media / 'Dune S01E02.en.srt').exists()


def test_downloads_saved_by_older_versions_still_open(app, media):  # noqa: F811
    row = add(app, media, 'Dune')
    with app._media_store.connect() as db:
        for table in ('media', 'jobs'):
            data = json.loads(db.execute(f'SELECT metadata FROM {table}').fetchone()[0])
            data.pop('subtitles'), data.pop('subtitle_video')
            db.execute(f'UPDATE {table} SET metadata=?', (json.dumps(data),))
    row = app._media_store.media()[0]
    assert 'subtitles' not in row and app._saved_video(row).title == 'Dune'
    Path(row['path']).unlink()
    script(app, 'Keep browsing')
    with patch('cenima.download.check_download_tools'):
        app._download_again([row])
    assert app._media_store.next_pending().get('subtitles') is None


def test_frame_rate_is_optional(tmp_path):
    with patch('subprocess.run', return_value=Mock(stdout=b'{"streams":[{"avg_frame_rate":"24000/1001"}]}')), \
            patch('cenima.transfer_safety.ffprobe_command', return_value='ffprobe'):
        assert round(sidecar.frame_rate('x'), 3) == 23.976
    with patch('subprocess.run', side_effect=OSError):
        assert sidecar.frame_rate('x') is None
