"""Finding subtitles, choosing them and adding them beside a playing video."""
import asyncio
import io
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from rich.console import Console

import cenima.cli as cli_module
from cenima.history import HistoryManager
from cenima.identity import Candidate
from cenima.models import PlaybackOutcome
from cenima.mpv import Companions, MpvState
from cenima.scraper import burned_language
from cenima.subtitles import mpv_subtitle_args, normalize_language, online
from cenima.subtitles.finder import SubtitleFinder, Video
from cenima.subtitles.online import SubtitleChoices, SubtitleFile, rank, readable_subtitle
from cenima.providers.topcinema import TopCinema
from cenima.subtitles.player import RAISED, Found, SubtitleLoader, SubtitleProblem

SRT = b'1\r\n00:00:01,000 --> 00:00:02,000\r\nHello\r\n'
HOST = 'https://subs5.strem.io/en/'
WEB = SubtitleFile('1', HOST + '1', 'en', 'Dune.2021.1080p.WEB-DL.x264-EVO', 23.976)
DISC = SubtitleFile('2', HOST + '2', 'en', 'Dune.2021.1080p.BluRay.x264-SPARKS', 23.976)
PAL = SubtitleFile('3', HOST + '3', 'en', 'Dune.2021.BluRay.x264-OLD', 25.0)
FRENCH = SubtitleFile('4', HOST + '4', 'fr', 'Dune.FRENCH.BluRay')
PAGE = 'https://topcinema.top/dune/'


def test_language_codes_have_one_spelling():
    assert [normalize_language(code) for code in ('spa', 'tur', 'pob', 'ara', 'Arabic', 'en-US', 'jpn', 'zht')] == [
        'es', 'tr', 'pt', 'ar', 'ar', 'en', 'ja', 'zh']
    assert normalize_language('') == normalize_language(None) == normalize_language('?') == ''
    assert mpv_subtitle_args('ar') == ['--slang=ar,en,eng,und', '--sub-auto=fuzzy']
    assert mpv_subtitle_args('fr', 'ar')[0] == '--slang=fr,ar,en,eng,und'


def test_the_site_says_what_is_in_the_picture():
    assert burned_language('فيلم Dune 2021 مترجم اون لاين') == 'ar'
    assert burned_language('انمي X مدبلج') == '' and burned_language('Dune') is burned_language(None) is None


def test_search_keeps_only_usable_files(tmp_path):
    rows = [{'id': 1, 'url': HOST + '1', 'lang': 'eng', 'movieReleaseName': ' A\n B ', 'fpsMilli': 23976},
            {'id': 1, 'url': HOST + '1', 'lang': 'eng'}, {'id': 2, 'url': 'https://evil.test/strem.io', 'lang': 'eng'},
            {'id': 3, 'url': 'http://subs5.strem.io/3', 'lang': 'eng'}, {'id': 4, 'url': HOST + '4', 'lang': None}]
    with patch.object(online, 'cached_json', return_value={'subtitles': rows}) as ask:
        found = online.search('tt1', (1, 2), tmp_path)
        assert ask.call_args.args[0].endswith('/series/tt1:1:2.json')
        online.search('tt1', None, tmp_path)
        assert ask.call_args.args[0].endswith('/movie/tt1.json')
    assert found == [SubtitleFile('1', HOST + '1', 'en', 'A B', 23.976)]


def test_the_most_likely_timing_comes_first():
    assert rank([WEB, PAL, DISC], '1080p BluRay', fps=23.976)[0] == DISC
    assert rank([PAL, DISC, WEB], '1080p WEB-DL')[0] == WEB
    assert rank([PAL, DISC, WEB], '1080p WEB-DL', like='Dune.Part.Two-SPARKS')[0] == DISC
    assert rank([PAL, WEB]) == [PAL, WEB]


def test_only_real_subtitles_are_accepted_and_become_utf8():
    assert readable_subtitle(SRT)[1] == 'srt'
    assert readable_subtitle(b'\xef\xbb\xbfWEBVTT\n\n00:01.000 --> 00:02.000\nHi')[1] == 'vtt'
    assert readable_subtitle(b'[Script Info]\n[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,,,,,,,Hi')[1] == 'ass'
    arabic = SRT.replace(b'Hello', 'مرحبا'.encode('cp1256'))
    assert 'مرحبا' in readable_subtitle(arabic, 'ar')[0]
    assert 'Hello' in readable_subtitle(SRT.decode().encode('utf-16'))[0]
    for bad in (b'', b'<!DOCTYPE html><p>00:00:01,000 --> 00:00:02,000', b'PK\x03\x04', b'\0' * 50, b'just text'):
        with pytest.raises(ValueError):
            readable_subtitle(bad)


def test_downloads_are_named_by_the_app_and_fetched_once(tmp_path):
    with patch.object(online, 'fetch', return_value=SRT) as fetch:
        path = online.download(WEB._replace(id='../../x'), tmp_path)
        assert online.download(WEB, tmp_path) == path and fetch.call_count == 1
        assert path.parent == tmp_path and path.name.endswith('.en.srt')
        with pytest.raises(ValueError):
            online.download(WEB._replace(url='https://evil.test/1'), tmp_path)


def test_choices_follow_the_show_and_delays_follow_the_file(tmp_path):
    choices = SubtitleChoices(tmp_path / 'c.json')
    choices.choose_file('show', 'one', WEB)
    choices.save_delay('one', 'a.srt', 1.5)
    assert choices.show('show')['language'] == 'en' and choices.item('two') == {}
    assert choices.delay('one', 'a.srt') == 1.5 and choices.delay('one', 'b.srt') == 0
    choices.choose_file('show', 'one', DISC)
    assert choices.delay('one', 'a.srt') == 1.5
    choices.turn_off('show', 'one')
    assert choices.show('show') == {'mode': 'off'} and choices.item('one') == {}
    choices.automatic('show', 'one')
    assert choices.show('show') == {}
    assert online.saved_file({'id': 1, 'url': 'file:///etc/passwd', 'language': 'en'}) is None
    assert online.saved_file(None) is online.saved_file({'id': 1}) is None


class Player:
    def __init__(self, **properties):
        self.properties, self.commands = {'track-list': [], 'container-fps': 24, 'sub-delay': 0.0, **properties}, []

    def get_property(self, name):
        return self.properties.get(name)

    def command(self, command):
        self.commands.append(command)
        if command[0] == 'set_property':
            self.properties[command[1]] = command[2]
        return {'error': 'success'}


def follow(loader, player, until=lambda loader: loader._done):
    end = time.time() + 5
    while not until(loader) and time.time() < end:
        loader.position(player, 1.0)
        time.sleep(0.01)
    assert until(loader)


def test_a_found_subtitle_is_added_above_the_picture_text_and_its_delay_is_kept():
    saved, player = [], Player()
    loader = SubtitleLoader(lambda fps: Found('a.srt', 'en', 'a.srt', 0.4), ('en',), True, lambda *a: saved.append(a))
    follow(loader, player)
    assert ['sub-add', 'a.srt', 'select', 'English subtitles', 'en'] in player.commands
    assert player.properties['sub-pos'] == RAISED and player.properties['sub-delay'] == 0.4
    loader.position(player, 2)
    assert saved == []
    for value in (0.5, 0.6, 0.6, 0.6):
        player.properties['sub-delay'] = value
        loader.position(player, 3)
    assert saved == [('a.srt', 0.6)]


def test_a_track_inside_the_video_is_preferred_over_searching():
    find, player = Mock(), Player(**{'track-list': [{'type': 'sub', 'id': 3, 'lang': 'eng'}]})
    follow(SubtitleLoader(find, ('en',)), player)
    find.assert_not_called()
    assert player.properties['sid'] == 3


@pytest.mark.parametrize('error, text', [(SubtitleProblem('No English'), 'No English'),
                                         (ConnectionError('x'), 'Subtitles could not be loaded')])
def test_a_failed_search_is_one_short_notice(error, text):
    player = Player()
    with patch.object(SubtitleLoader, 'pauses', (0,)):
        follow(SubtitleLoader(Mock(side_effect=error), ('en',)), player)
    assert player.commands == [['show-text', text, 4000]]


def test_a_search_that_the_buffering_video_starved_is_tried_again():
    find, player = Mock(side_effect=[TimeoutError('curl: (28)'), Found('a.srt', 'en', 'a.srt')]), Player()
    with patch.object(SubtitleLoader, 'pauses', (0,)):
        follow(SubtitleLoader(find, ('en',)), player)
    assert find.call_count == 2 and player.commands[0][0] == 'sub-add'


def test_one_failing_helper_does_not_stop_the_other():
    good, bad = Mock(), Mock()
    bad.position.side_effect = RuntimeError
    Companions(bad, good).position('player', 5)
    good.position.assert_called_once_with('player', 5)


def finder(tmp_path, match=Candidate('tt1160419', 'Dune', 2021, 2021), videos=()):
    from cenima.identity import TitleIds
    ids = TitleIds(tmp_path / 'ids.json')
    titles = Mock()
    titles.search.return_value = (match, [])
    titles.meta.return_value = {'videos': list(videos)}
    return SubtitleFinder(titles, ids, SubtitleChoices(tmp_path / 'c.json'), tmp_path)


def test_automatic_choice_skips_a_damaged_file_and_uses_the_second_language(tmp_path):
    film = Video(PAGE, 'item', 'Dune', 2021, quality='1080p BluRay')
    found = finder(tmp_path)
    with patch.object(online, 'search', return_value=[WEB, DISC, FRENCH]), \
            patch.object(online, 'fetch', side_effect=[b'<html>', SRT]) as fetch:
        assert found.automatic(film, ('en',)).language == 'en'
        assert [call.args[0] for call in fetch.call_args_list] == [DISC.url, WEB.url]
        fetch.side_effect = [SRT]
        assert found.automatic(film, ('de', 'fr')).language == 'fr'
        with pytest.raises(SubtitleProblem, match='German'):
            found.automatic(film, ('de',))
    found.titles.search.assert_called_once()  # The match was remembered.


def test_nothing_is_guessed_when_the_title_or_episode_is_unclear(tmp_path):
    with patch.object(online, 'search') as search:
        with pytest.raises(SubtitleProblem, match='confirm the title'):
            finder(tmp_path, None).automatic(Video(PAGE, 'i', 'Dune', 2021), ('en',))
        episode = Video(PAGE, 'i', 'X', 2021, True, 1, None, '55')
        with pytest.raises(SubtitleProblem, match='confirm the episode'):
            finder(tmp_path, videos=[{'season': 1, 'episode': 1}]).automatic(episode, ('en',))
        search.assert_not_called()


# --- In the app ---

@pytest.fixture
def app(tmp_path, monkeypatch):
    # These pages stand for a provider that takes subtitles. TopCinema itself does not: see test_provider_choice.py.
    monkeypatch.setattr(TopCinema, 'extra_subtitles', True)
    monkeypatch.setattr(cli_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cli_module, 'CONFIG_FILE', tmp_path / 'config.json')
    monkeypatch.setattr(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=120, height=40))
    app = object.__new__(cli_module.CinemaCLI)
    app.config = cli_module.Config()
    app.config.theme = 'blue'
    app.history = HistoryManager(tmp_path / 'history.json')
    app.current_show_title, app.current_show_url, app.current_season = 'Dune', PAGE, None
    app.current_details = {'title': 'فيلم Dune: Part Two 2024 مترجم', 'year': 2024, 'quality': '1080p BluRay'}
    app.current_episodes, app.current_episode_index = [], 0
    app.banner, app.log = Mock(), Mock()
    return app


def script(app, *choices):
    pending, screens = list(choices), []

    def pick(items, **options):
        screens.append(SimpleNamespace(items=list(items), **{'title': '', 'subtitle': '', 'details': [], **options}))
        wanted = pending.pop(0)
        return None if wanted is None else next(i for i, item in enumerate(items) if wanted in item)
    app.run_fzf = pick
    return screens


def played(app, **options):
    with patch.object(cli_module, 'run_mpv_monitored', return_value=(0, MpvState())) as mpv:
        assert app.play_video('https://cdn.test/v.mp4', start_at=0, **options) == PlaybackOutcome.FINISHED
    return mpv.call_args.kwargs


def test_nothing_changes_until_the_user_asks_for_subtitles(app):
    call = played(app)
    assert call['companion'] is None and '--sid=no' not in call['extra_args'] and 'second_language' not in call
    app.config.online_subtitles = True  # Arabic is already in the picture.
    assert played(app)['companion'] is None
    app.config.subtitle_language = 'en'
    assert isinstance(played(app)['companion'], SubtitleLoader)
    assert played(app, local_file=True)['companion'] is None
    app.config.subtitles = False
    assert played(app)['companion'] is None


def test_an_intro_and_subtitles_work_side_by_side(app):
    app.config.online_subtitles, app.config.subtitle_language = True, 'en'
    app.current_season = {'season_number': 1}
    app.current_episodes = [{'url': PAGE + '1', 'episode_number': '1'}]
    helper = played(app, season_num=1, ep_num='1')['companion']
    assert isinstance(helper, Companions) and len(helper.helpers) == 2


def test_a_broken_choice_never_stops_playback(app):
    app.config.online_subtitles, app.config.subtitle_language = True, 'en'
    with patch.object(app, '_subtitle_finder', side_effect=OSError('disk')):
        assert played(app)['companion'] is None
    (cli_module.CONFIG_DIR / 'subtitle_choices.json').write_text('[1, 2')
    played(app)


def test_a_film_keeps_its_part_in_the_search(app):
    video = app._subtitle_video()
    assert (video.title, video.year, video.series) == ('Dune: Part Two 2024', 2024, False)


def test_picking_a_subtitle_online_then_turning_it_off(app):
    from cenima.identity import TitleFinder
    match = Candidate('tt15239678', 'Dune: Part Two', 2024, 2024)
    with patch.object(TitleFinder, 'search', return_value=(None, [match])), \
            patch.object(online, 'search', return_value=[WEB, DISC, FRENCH]), patch.object(online, 'fetch', return_value=SRT):
        screens = script(app, 'Find subtitles', 'Dune: Part Two (2024)', 'English', 'SPARKS')
        asyncio.run(app.choose_subtitles())
        assert 'cannot be removed' in ' '.join(screens[0].details)
        assert [item.split()[0] for item in screens[2].items] == ['English', 'French']
        assert 'SPARKS' in screens[3].items[0]  # A BluRay page lists BluRay releases first.
        assert app.subtitle_summary() == 'English, chosen by you'
        loader = played(app)['companion']
        assert loader.languages == () and loader.raised and loader.find(None).language == 'en'
        script(app, 'Off', None)
        asyncio.run(app.choose_subtitles())
    call = played(app)
    assert app.subtitle_summary() == 'off' and call['companion'] is None and '--sid=no' in call['extra_args']
    script(app, 'Automatic', None)
    asyncio.run(app.choose_subtitles())
    assert app.subtitle_summary() == 'only what the video has'


def test_an_unclear_episode_is_asked_once_for_the_season(app):
    from cenima.identity import TitleFinder
    app.config.remember_history = False
    app.current_details = {'title': 'انمي X مترجم', 'year': 2021, 'type': 'anime'}
    app.current_season = {'season_number': 102, 'season_part': 'Part 2'}
    app.ask_text = Mock(side_effect=['nonsense', 'S04E17'])
    match = Candidate('tt2560140', 'X', 2013, 2023)
    with patch.object(TitleFinder, 'search', return_value=(match, [match])), \
            patch.object(TitleFinder, 'meta', return_value={'videos': [{'season': 4, 'episode': 17}]}), \
            patch.object(online, 'search', return_value=[WEB]) as search, patch.object(online, 'fetch', return_value=SRT):
        script(app, 'Find', 'Try again', 'English', 'EVO')
        asyncio.run(app.choose_subtitles(102, '1'))
        assert search.call_args.args[1] == (4, 17)
        # The next episode needs no question, and keeps the language.
        app.current_episodes = [{'url': PAGE + '2', 'episode_number': '2'}]
        loader = app.subtitle_loader(102, '2')
        assert loader.languages == ('en',) and loader.find(None).language == 'en'
        assert search.call_args.args[1] == (4, 18)


def test_a_file_on_the_computer_is_checked_and_never_changed(app, tmp_path):
    mine = tmp_path / 'mine.srt'
    mine.write_bytes(SRT.replace(b'Hello', 'é'.encode('cp1252')))
    before = mine.read_bytes()
    app.ask_text = Mock(return_value=str(mine))
    script(app, 'Use a file')
    asyncio.run(app.choose_subtitles())
    assert app.subtitle_summary() == 'your file mine.srt'
    found = played(app)['companion'].find(None)
    assert 'é' in open(found.path, encoding='utf-8').read() and mine.read_bytes() == before
    mine.write_text('not a subtitle')
    screens = script(app, 'Use a file', 'Back', None)
    asyncio.run(app.choose_subtitles())
    assert 'cannot be used' in screens[1].title


def test_a_title_opened_from_history_reads_its_page_first(app):
    app.current_details = {}
    page = {'title': 'فيلم Dune 2021 مترجم', 'year': 2021}
    with patch.object(cli_module, 'background_catalogue') as scraper:
        scraper.return_value.get_show_details.return_value = page
        assert app._complete_video(app._subtitle_video()).year == 2021
        app.current_show_url = 'https://topcinema.top/other/'
        video = app._subtitle_video()._replace(page='topcinema:/dune')
        assert app._complete_video(video) is video


def test_setup_and_settings_offer_the_languages(app):
    screens = script(app, 'French')
    app._setup_subtitles()
    assert (app.config.online_subtitles, app.config.subtitle_language) == (True, 'fr')
    assert len(screens[0].items) == 9 and app.config.subtitles_asked
    assert [label for label, _, _ in app._subtitle_rows()] == [
        'Show subtitles', 'Language', 'Second choice', 'Find subtitles online', 'Text size']
    app.subtitle_choices.choose_file('a', 'b', WEB)
    app.subtitle_folder.mkdir()
    (app.subtitle_folder / 'x.en.srt').write_bytes(SRT)
    script(app, 'Clear')
    app._clear_subtitles()
    assert app.subtitle_choices.show('a') == {} and list(app.subtitle_folder.iterdir()) == []
