"""The user's own videos: reading names, finding titles again, and playing without touching a file."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

import cenima.cli as cli
import cenima.providers.folders as own
from cenima.errors import explain
from cenima.file_names import read_folder
from cenima.health import LIVE, OFFLINE, ServerHealthChecker
from cenima.history import HistoryManager
from cenima.models import PlaybackOutcome, canonical_content_url
from cenima.providers import Catalogue, ProviderProblem, provider_of
from cenima.providers.folders import Folders, folder_list, scan, subtitles_of
from cenima.subtitles import online, track_in
from cenima.subtitles.player import SubtitleProblem
from provider_contract import ProviderContract

FILM, SHOW = 'folders:/film/example-film-2021', 'folders:/show/example-show'


def test_scan_stops_inside_a_large_folder(tmp_path, monkeypatch):
    root = tmp_path / 'many'
    for name in ('c.mp4', 'b.MKV', 'a.mp4'):
        video(root / name)
    monkeypatch.setattr(own, 'MAX_FILES', 2)
    assert [name for name, _ in own._files(root)[str(root)]] == ['a.mp4', 'b.MKV']


def video(path, size=1_500_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as file:
        file.truncate(size)
    return path


@pytest.fixture(autouse=True)
def media(tmp_path, monkeypatch):
    """A folder with a film in two qualities and a show, and its own list of folders."""
    root = tmp_path / 'Media 100% #1'
    for name in ('Example.Film.2021.1080p.BluRay.mkv', 'Example Film (2021) 480p.mp4', 'Series/Example Show/Season 1/01 - Start.mkv',
                 'Series/Example Show/Season 1/02.mkv', 'Series/Example Show/Season 2/Example.Show.S02E10.mkv', 'باب الحديد 1958.avi'):
        video(root / name)
    for name in ('Example.Film.2021-sample.mkv', 'Extras/Making of.mkv', '.hidden/x.mkv', 'notes.txt'):
        video(root / name)
    video(root / 'tiny.mkv', 1000)
    monkeypatch.setattr(folder_list, '_path', tmp_path / 'folders.json')
    folder_list.add(str(root))
    yield root
    scan.forget()


class TestFolders(ProviderContract):
    kind, film_url, series_url = Folders, FILM, SHOW

    def make(self):
        return Folders()


@pytest.mark.parametrize('name, wanted', [
    ('Dune.2021.1080p.BluRay.x264-GRP.mkv', ('Dune', 2021, None, None)),
    ('Blade.Runner.2049.2017.720p.mkv', ('Blade Runner 2049', 2017, None, None)),
    ('Blade Runner 2049.mkv', ('Blade Runner 2049', None, None, None)),
    ('1917.mkv', ('1917', None, None, None)), ('300.mkv', ('300', None, None, None)),
    ('2001 A Space Odyssey 1968.mp4', ('2001 A Space Odyssey', 1968, None, None)),
    ('12 Angry Men (1957).mkv', ('12 Angry Men', 1957, None, None)),
    ('home video 1920x1080.mp4', ('home video 1920x1080', None, None, None)),
    ('Star Wars Episode 4 A New Hope 1977.mkv', ('Star Wars Episode 4 A New Hope', 1977, None, None)),
    ('The.Office.US.S01E02.Diversity.Day.720p.mkv', ('The Office US', None, 1, 2)),
    ('Show 1x03 Title.mkv', ('Show', None, 1, 3)), ('24 S01E01-02.mkv', ('24', None, 1, 1)),
    ('[Group] Frieren - 12 [1080p].mkv', ('Frieren', None, 1, 12)),
    ('مسلسل الموسم 2 الحلقة 3.mkv', ('مسلسل', None, 2, 3))])
def test_names(name, wanted):
    found = read_folder([name], ['Movies'])[name]
    assert (found.title, found.year, found.season, found.episode) == wanted


def test_folders_say_what_short_names_mean():
    def one(name, *folders):
        found = read_folder([name], list(folders))[name]
        return found.title, found.year, found.season, found.episode
    assert one('movie.mkv', 'Movies', 'Dune (2021)') == ('Dune', 2021, None, None)
    assert one('Dune.mkv', 'Movies', 'Collection') == ('Dune', None, None, None)
    assert one('E02.mkv', 'TV', 'Dark (2017)', 'S02') == ('Dark', 2017, 2, 2)
    assert one('01.mkv', 'TV', 'Breaking Bad Season 1 1080p') == ('Breaking Bad', None, 1, 1)
    run = read_folder(['01.mp4', '02.mp4', '03.mp4'], ['TV', 'My Show'])
    assert [(item.title, item.episode) for item in run.values()] == [('My Show', 1), ('My Show', 2), ('My Show', 3)]
    films = read_folder(['12 Angry Men.mkv', '21.mkv', '300.mkv'], ['Movies', 'Good'])
    assert all(item.episode is None for item in films.values())


def test_only_real_videos_are_listed():
    assert [item['title'] for item in Folders.titles()] == ['Example Film', 'Example Show', 'باب الحديد']


def test_copies_of_a_film_are_choices_and_a_missing_one_disappears(media):
    source = Folders()
    assert [(server['name'], server['video_url'].height) for server in source.fetch_episode_servers({'url': FILM})] == [
        ('Example Film (2021) 480p.mp4', 480), ('Example.Film.2021.1080p.BluRay.mkv', 1080)]
    (media / 'Example Film (2021) 480p.mp4').unlink()
    assert len(source.fetch_episode_servers({'url': FILM})) == 1
    (media / 'Example.Film.2021.1080p.BluRay.mkv').unlink()
    with pytest.raises(ProviderProblem) as problem:
        source.fetch_episode_servers({'url': FILM})
    assert 'Connect the disk' in explain(problem.value)[1]


def test_a_renamed_folder_keeps_the_address_and_so_the_history(media, tmp_path):
    before = {item['url'] for item in Folders.titles()}
    moved = media.rename(tmp_path / 'Other disk')
    folder_list.remove(folder_list.all()[0]['path'])
    folder_list.add(str(moved))
    assert {item['url'] for item in Folders.titles()} == before
    assert all(canonical_content_url(url) == url for url in before)


def test_films_without_a_year_in_two_folders_stay_apart(media):
    video(media / 'a' / 'Holiday.mkv'), video(media / 'b' / 'Holiday.mkv')
    assert [item['title'] for item in Folders.titles(0)].count('Holiday') == 2


def test_folders_that_cannot_be_used_are_refused(media, tmp_path):
    for text in ('relative', str(tmp_path / 'missing'), str(media), str(media / 'notes.txt'), Path(media.anchor).anchor):
        with pytest.raises(ValueError):
            folder_list.add(text)
    folder_list.path.write_text('{"broken"', encoding='utf-8')
    assert folder_list.all() == []


def test_the_mark_of_the_inner_folder_counts(media):
    folder_list.add(str(media / 'Series'))
    folder_list.mark(str(media / 'Series'), True)
    assert Folders.drawn(SHOW) == 'ar' and Folders.drawn(FILM) == '' and Folders.drawn('folders:/film/gone') == ''
    assert len(Folders.files(SHOW + '/1/1')) == 1


def test_a_file_is_checked_on_the_disk(media):
    server = Folders().fetch_episode_servers({'url': FILM})[0]
    assert ServerHealthChecker().probe(server)['health'] == LIVE
    Path(server['video_url']).unlink()
    assert ServerHealthChecker().probe(server)['health'] == OFFLINE


def test_full_subtitles_win_over_signs_only():
    tracks = [{'type': 'sub', 'id': 1, 'lang': 'eng', 'forced': True}, {'type': 'sub', 'id': 2, 'lang': 'eng'}]
    assert track_in(tracks, 'en')['id'] == 2 and track_in(tracks[:1], 'en')['id'] == 1


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs ffmpeg')
def test_subtitles_inside_and_beside_a_real_file(tmp_path):
    text = '1\n00:00:00,000 --> 00:00:01,000\nHello\n'
    (tmp_path / 'in.srt').write_text(text, encoding='utf-8')
    target = tmp_path / 'Film.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:d=1', '-i', 'in.srt', '-i', 'in.srt', '-map', '0',
                    '-map', '1', '-map', '2', '-metadata:s:s:0', 'language=eng', '-metadata:s:s:1', 'language=ara',
                    '-disposition:s:0', 'forced', 'Film.mkv'], cwd=tmp_path, check=True)
    (tmp_path / 'Film.fr.srt').write_text(text, encoding='utf-8')
    (tmp_path / 'Film.srt').write_text(text, encoding='utf-8')
    found = subtitles_of(target)
    assert [(item['language'], item.get('track')) for item in found] == [('en', 1), ('ar', 2), ('fr', None), ('und', None)]
    assert 'only signs' in found[0]['name']


# --- Screens ---

def screens(tmp_path, url=FILM):
    app = object.__new__(cli.CinemaCLI)
    app.config, app.current_show_title, app.current_show_url = cli.Config(), 'Example Film', url
    app.current_details, app.current_season, app.current_episodes, app.current_episode_index = {}, None, [], 0
    app.history = HistoryManager(tmp_path / 'history.json')
    app._subtitle_choices = online.SubtitleChoices(tmp_path / 'choices.json')
    app.watch_later = Mock(contains=Mock(return_value=False))
    app.banner, app.log, app.current_theme = Mock(), Mock(), None

    async def load(label, operation, *args, **options):
        return operation(*args)
    app._load_with_retry = load
    return app


def test_a_film_plays_as_a_file_and_offers_no_download(tmp_path, media):
    app, menus = screens(tmp_path), []

    def choose(options, **more):
        menus.append(list(options))
        return 0 if len(menus) == 1 else None
    app.run_fzf = choose
    app.play_video = Mock(return_value=PlaybackOutcome.FINISHED)
    with patch.object(cli, 'scraper', Catalogue()):
        asyncio.run(app.show_details_flow({'title': 'Example Film', 'url': FILM, 'type': 'movie'}))
    assert app.play_video.call_args.kwargs['local_file'] is True
    assert app.play_video.call_args.args[0] == str(media / 'Example.Film.2021.1080p.BluRay.mkv')
    assert not any('ownload' in row or 'browser' in row or 'quality' in row for row in menus[0]) and 'Show in folder' in menus[0]


def test_episode_list_has_no_download_keys_and_next_episode_follows(tmp_path):
    app = screens(tmp_path, SHOW)
    seen = {}

    def pick(items, label, **more):
        seen.update(more)
        return items[0] if 'played' not in seen else None
    app.run_fzf_objects = pick

    async def play(servers, title, **options):
        seen.setdefault('played', []).append((servers[0]['name'], options['ep_num']))
        return PlaybackOutcome.FINISHED
    app._play_with_retry = play
    app.prompt_next_episode = AsyncMock(side_effect=[cli.NavigationOutcome.NEXT, cli.NavigationOutcome.EPISODES])
    source = Catalogue()
    with patch.object(cli, 'scraper', source):
        details = source.get_show_details(SHOW)
        asyncio.run(app.handle_season_episodes(details['seasons'][0]))
    assert seen['played'] == [('01 - Start.mkv', '1'), ('02.mkv', '2')]
    assert 'download' not in seen['header'] and set(seen['shortcuts']) == {'w', 'o'}


def test_subtitles_inside_a_file_are_remembered_and_never_search_online_by_surprise(tmp_path):
    app = screens(tmp_path, SHOW)
    app.current_season, app.current_episodes = {'season_number': 1}, [{'url': SHOW + '/1/1', 'episode_number': '1'}]
    video = app._subtitle_video(1, '1', app.current_episodes[0])
    path = Folders.files(SHOW + '/1/1')[0]
    app.run_fzf = Mock(return_value=0)
    with patch.object(cli, 'scraper', Catalogue()), patch.object(
            own, '_tracks', return_value=[{'tags': {'language': 'fre'}}, {'tags': {'language': 'eng'}}]):
        app.run_fzf.return_value = 1
        assert asyncio.run(app._pick_included(video))
    assert app.own_file_subtitles(path, 1, '1') == (['--sub-auto=exact', '--sid=2'], None)
    assert app.subtitle_summary(1, '1') == 'English, inside the video'
    # The next episode: the same language, from inside the file only.
    options, loader = app.own_file_subtitles(Folders.files(SHOW + '/1/2')[0], 1, '2')
    assert options == ['--sub-auto=exact'] and loader.languages == ('en',)
    with pytest.raises(SubtitleProblem):
        loader.find(24)


def test_arabic_mark_raises_other_subtitles(tmp_path, media):
    app = screens(tmp_path)
    app.config.online_subtitles, app.config.subtitle_language = True, 'ar'
    assert app._automatic_languages(FILM) == ('ar',) and not app.subtitle_loader().raised
    folder_list.mark(str(media), True)
    assert app._automatic_languages(FILM) == () and app._burned() == 'ar'
    app.config.subtitle_language = 'en'
    assert app.subtitle_loader().raised


def test_history_opens_the_page_of_its_own_provider(tmp_path):
    app = screens(tmp_path)
    app.history.update_progress('Example Film', time_pos=50, duration=100, show_url=FILM)
    assert app.history.get_recent_history()[0].provider == 'folders'
    app.run_fzf = Mock(side_effect=[0, 1, None])
    app.show_details_flow, app.search_and_open = AsyncMock(), AsyncMock()
    asyncio.run(app.show_history_menu())
    assert app.show_details_flow.call_args.args[0]['url'] == FILM and not app.search_and_open.called


def test_first_visit_asks_for_a_folder_and_lists_it(tmp_path, media):
    folder_list.remove(str(media.resolve()))
    app = screens(tmp_path, None)
    app._wrapped = lambda text: [text]
    app.ask_text = Mock(return_value=str(media))
    app.run_fzf = Mock(side_effect=[0, 0, None, None])  # Use it, add a folder, done, no subtitles question
    app.config.save = Mock(return_value=True)
    app.run_fzf_objects = Mock(return_value=None)
    asyncio.run(app.handle_command('/videos'))
    assert json.loads(folder_list.path.read_text(encoding='utf-8'))[0]['arabic'] is False
    assert app.run_fzf_objects.call_args.kwargs['subtitle'] == '3 titles'


def test_nothing_in_the_folders_is_changed_by_using_them(tmp_path, media):
    def state():
        return sorted((str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in media.rglob('*'))
    before = state()
    source = Folders()
    for item in Folders.titles(0):
        details = source.get_show_details(item['url'])
        for season in details.get('seasons', ()):
            source.fetch_season_episodes(season)
        source.fetch_episode_servers(item)
    folder_list.mark(str(media.resolve()), True)
    folder_list.remove(str(media.resolve()))
    assert state() == before and provider_of(FILM) is Folders


@pytest.mark.parametrize('hidden', ['show', 'everywhere'])
def test_a_track_picked_for_one_file_wins_over_off(tmp_path, media, hidden):
    app = screens(tmp_path)
    app.player_ready, app.config.subtitles = Mock(return_value=True), hidden != 'everywhere'
    film = app._subtitle_video()
    if hidden == 'show':
        app.subtitle_choices.turn_off(film.page, film.item)
    path = str(media / 'Example.Film.2021.1080p.BluRay.mkv')

    def options():
        with patch.object(cli, 'run_mpv_monitored', return_value=(0, None)) as mpv:
            app.play_video(path, title='Example Film', local_file=True)
        return [option for option in mpv.call_args.kwargs['extra_args'] if option.startswith('--sid=')]
    assert options() == ['--sid=no']
    app.subtitle_choices.choose_track(film.page, film.item, Path(path).name, 2, 'und')
    assert options() == ['--sid=2']
