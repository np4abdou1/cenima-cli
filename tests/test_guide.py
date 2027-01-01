"""Title facts, plain errors, /menu, /browse, next episodes, setup and the fixed full-screen page."""
import asyncio
import io
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from bs4 import BeautifulSoup
from rich.console import Console
from rich.text import Text

import cenima.cli as cli_module
import cenima.guide_ui as guide
from cenima.details import fact_lines, readable
from cenima.errors import explain
from cenima.history import HistoryManager
from cenima.models import PlaybackOutcome
from cenima.next_up import NextUp, find_next
from cenima.picker import RichPicker
from cenima.providers.topcinema import TopCinema
from cenima.scraper import TopCinemaScraper
from cenima.setup_tools import refresh_path

SITE = 'https://topcineema.cc'
PAGE = '''<div class="menu">2.0 IMDb 648</div><h1 class="post-title">فيلم Dune 2026 مترجم</h1>
<div class="imdbR"><i></i><span>7.9</span><em>IMDb</em></div><ul class="RightTaxContent">
<li><span>نوع الفيلم :</span> <a>اكشن</a> <a>دراما</a> <a>نوع مجهول</a></li>
<li><span>جودة الفيلم : </span><a>1080p HDCAM</a></li><li><span>توقيت الفيلم : </span><strong> 150 دقيقة</strong></li>
<li><span>موعد الصدور :</span><a>2026</a></li><li><span>لغة الفيلم : </span><a>الأنجليزية</a></li>
<li><span>دولة الفيلم : </span><a>الولايات المتحدة الامريكية</a></li>
<li class="actor"><span>بطولة  : </span><a>Anya Taylor-Joy</a><a>ممثل</a></li></ul>'''


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cli_module, 'CONFIG_FILE', tmp_path / 'config.json')
    monkeypatch.setattr(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=120, height=40))
    app = object.__new__(cli_module.CinemaCLI)
    app.config = cli_module.Config()
    app.config.theme = 'blue'
    app.history = HistoryManager(tmp_path / 'history.json')
    app.github_stars, app.current_season, app.current_episodes, app.current_episode_index = 0, None, [], 0
    app.banner, app.log = Mock(), Mock()
    return app


def answer(app, *choices):
    pending, screens = list(choices), []

    def pick(items, **options):
        screens.append(SimpleNamespace(items=list(items), **{'title': None, 'subtitle': None, 'details': [], **options}))
        wanted = pending.pop(0)
        return None if wanted is None else next(i for i, item in enumerate(items) if wanted in item)
    app.run_fzf = pick
    return screens


def test_title_facts_are_correct_and_only_use_text_a_terminal_can_draw():
    scraper = TopCinemaScraper(base_url=SITE, auto_discover=False)
    details = {**scraper._parse_metadata(BeautifulSoup(PAGE, 'html.parser'), SITE), 'type': 'movie'}
    lines = [Text.from_markup(line).plain for line in fact_lines(details)]
    assert lines == ['★ 7.9 · 2026 · 2h 30m · 1080p HDCAM', 'Action, Drama', 'United States, English',
                     'Anya Taylor-Joy']
    roomy = [Text.from_markup(line).plain for line in fact_lines(details, True)]
    assert roomy[1].strip() == '' and roomy[2:] == [
        'Genre   Action, Drama', 'Origin  United States, English', 'Cast    Anya Taylor-Joy']
    assert all(readable(line) for line in lines)
    assert fact_lines({}) == fact_lines(None) == []


def test_facts_reach_both_kinds_of_list(app, monkeypatch):
    # Rich suppresses live updates under TERM=dumb even with force_terminal.
    monkeypatch.setenv('TERM', 'xterm-256color')
    app.config = Mock()
    app.config.get_theme.return_value = cli_module.THEMES['blue']
    process = Mock(returncode=130)
    process.__enter__, process.__exit__ = Mock(return_value=process), Mock(return_value=False)
    process.communicate.return_value = ('', None)
    with patch.object(cli_module.shutil, 'which', return_value='fzf'), \
            patch.object(cli_module.subprocess, 'Popen', return_value=process) as launch:
        app.run_fzf(['Play'], title='Dune', details=['★ 7.9', 'With A'])
    header = next(arg for arg in launch.call_args.args[0] if arg.startswith('--header='))
    lines = [Text.from_ansi(line).plain.strip() for line in header[len('--header='):].split('\n')]
    assert 'Dune' in lines[:2] and lines.index('With A') == lines.index('★ 7.9') + 1
    assert any('Enter select' in line and 'Esc back' in line for line in lines)
    assert '--height=100%' not in launch.call_args.args[0]

    screen = Console(file=io.StringIO(), force_terminal=True, width=40, height=12, legacy_windows=False)
    with patch('cenima.picker.read_key', return_value='\r'), patch('cenima.picker.raw_terminal'):
        assert RichPicker(screen, cli_module.THEMES['blue']).pick(
            [str(n) for n in range(50)], str, title='Dune', details=['FACT']) == 0
    assert 'FACT' in screen.file.getvalue()


def test_key_hints_wrap_instead_of_being_cut(app, monkeypatch):
    app.config = Mock()
    app.config.get_theme.return_value = cli_module.THEMES['blue']
    for width in (40, 80, 120):
        monkeypatch.setattr(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=width, height=35))
        lines = [Text.from_markup(line).plain for line in app._above_list(
            '7 episodes', 'Enter: play · o: options · w: watched · d: download · m: select several · Esc: back',
            None, ['FACT'], True)]
        assert all(len(line) <= width - 8 for line in lines)
        shown = ' '.join(' '.join(lines).split())
        for part in ('7 episodes', 'FACT', 'Enter play', 'o options', 'm select several', '/ filter', 'Esc back'):
            assert part in shown
        assert lines[lines.index('FACT') - 1] == lines[lines.index('FACT') + 1] == ' '


def test_the_interface_has_no_emojis():
    import re
    from pathlib import Path
    emoji = re.compile('[\U0001F000-\U0001FAFF\u23E9-\u23FA\u231A\u231B\u26A0-\u26FF\u2B00-\u2BFF\uFE0F]')
    for path in Path(cli_module.__file__).parent.glob('*.py'):
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if '[★⭐]' not in line and 'lstrip(' not in line:  # Reads or removes them; never shown.
                assert not emoji.search(line), f'{path.name}:{number}'


@pytest.mark.skipif(os.name != 'nt', reason='Windows folders')
def test_mpv_is_found_where_its_windows_installer_puts_it(tmp_path, monkeypatch):
    folder = tmp_path / 'MPV Player'
    folder.mkdir()
    (folder / 'mpv.exe').write_bytes(b'')
    monkeypatch.setenv('ProgramFiles', str(tmp_path))
    monkeypatch.setenv('PATH', '')
    refresh_path()
    assert str(folder) in os.environ['PATH'].split(';')


def test_the_full_screen_page_is_kept_after_another_program(app, monkeypatch):
    output = io.StringIO()
    screen = Console(file=output, force_terminal=True, legacy_windows=False, _environ={'TERM': 'xterm-256color'})
    monkeypatch.setattr(cli_module, 'CONSOLE', screen)
    app._keep_screen()
    assert '1049h' not in output.getvalue()
    with screen.screen():
        app._keep_screen()
        assert output.getvalue().count('\x1b[?1049h') == 2
    assert output.getvalue().rstrip().endswith('\x1b[?25h') or '\x1b[?1049l' in output.getvalue()


@pytest.mark.parametrize('error, expected', [
    (OSError('Failed to perform, curl: (6) Could not resolve host: x'), 'could not be found'),
    (TimeoutError('timed out'), 'too long'), (RuntimeError('HTTP Error 404: '), 'no longer exists'),
    (RuntimeError('HTTP Error 403: '), 'refused'), (RuntimeError('HTTP 503'), 'having problems'),
    (RuntimeError('curl: (35) TLS connect error'), 'secure connection'), (ConnectionError(''), 'could not be reached'),
    (OSError(28, 'No space left on device'), 'disk is full'), (KeyError('odd'), 'Something went wrong')])
def test_errors_are_explained(error, expected):
    what, advice = explain(error)
    assert expected in what and advice


def test_a_failure_the_scraper_only_noted_is_reported_but_an_empty_answer_is_not():
    provider = Mock(base_url=SITE, last_error='from an earlier page')
    provider.get_show_details.return_value = None
    fallback = TopCinema(['https://a.test'])
    fallback._providers = {'https://a.test': provider}
    assert fallback.get_show_details('x') is None

    def fail(url):
        provider.last_error = 'Failed to get movie details: HTTP Error 404: '
    provider.get_show_details.side_effect = fail
    with pytest.raises(RuntimeError, match='404'):
        fallback.get_show_details('x')


def test_servers_that_never_answered_are_not_called_missing():
    scraper = TopCinemaScraper(base_url=SITE, auto_discover=False)
    scraper.last_error = None
    scraper._request = Mock(side_effect=OSError('curl: (28) timed out'))
    assert scraper.get_servers('', SITE + '/x/') == [] and 'timed out' in scraper.last_error
    scraper.last_error = None
    scraper._request = Mock(return_value=Mock(status_code=200, text='<html></html>'))
    assert scraper.get_servers('', SITE + '/x/') == [] and scraper.last_error is None


def test_error_page_says_what_to_do(app):
    screens = answer(app, 'Back')
    assert asyncio.run(app._load_with_retry('Loading title', Mock(side_effect=TimeoutError('timed out')))) is None
    assert 'too long' in screens[0].title and 'retry' in ' '.join(screens[0].details)


def test_menu_runs_the_chosen_action_and_every_command_exists(app):
    app.show_library = AsyncMock()
    answer(app, 'Library')
    asyncio.run(app.show_menu())
    app.show_library.assert_called_once()
    app.show_library.reset_mock()
    answer(app, '/library')
    asyncio.run(app.show_help())
    app.show_library.assert_called_once()

    for name in ('show_history_menu', 'show_watch_later', 'show_latest', 'show_download_queue', 'show_browse',
                 'show_menu', 'show_help', 'show_collections', 'show_discover'):
        setattr(app, name, AsyncMock())
    for name in ('show_settings', 'theme_selector', 'show_doctor', 'show_setup', 'show_update', 'export_settings', 'import_settings'):
        setattr(app, name, Mock())
    app.run_fzf = Mock(return_value=None)
    with patch('cenima.storage.open_media_folder'):
        for command, *_ in guide.MENU + guide.OTHER_COMMANDS:
            if command != 'exit':
                assert asyncio.run(app.handle_command(command.split()[0])), command


def listing(*names, following=None):
    cards = ''.join(f'<div class="Small--Box"><a href="{SITE}/series/{n}/"><h3 class="title">{n}</h3></a></div>'
                    for n in names)
    link = f'<ul class="page-numbers"><a href="{SITE}{following}">»</a></ul>' if following else ''
    return Mock(status_code=200, text=f'<div class="Posts--List">{cards}</div>{link}')


def test_category_pages_follow_the_site_and_keep_their_filter():
    scraper = TopCinemaScraper(base_url=SITE, auto_discover=False)
    scraper._request = Mock(side_effect=[listing('A', following='/netflix-series/page/2/?cat=7'), listing('B')])
    first = scraper.get_category('/netflix-series/?cat=7')
    assert first['next'] == '/netflix-series/page/2/?cat=7'
    assert scraper.get_category(first['next'])['next'] is None
    assert scraper._request.call_args.args[1] == SITE + '/netflix-series/page/2/?cat=7'
    scraper._request = Mock(return_value=listing(following='/x/page/4/'))
    assert scraper.get_category('/x/page/3/') == {'results': [], 'next': None}
    scraper._request = Mock(return_value=Mock(status_code=200, text='<html></html>'))
    with pytest.raises(ValueError):
        scraper.get_category('/x/')


def test_browse_loads_more_and_returns_to_the_lists(app):
    pages = {'/top-rating-imdb/': (['A', 'B'], '/p2'), '/p2': (['B'], '/p3'), '/p3': (['C'], None)}
    site = Mock()
    site.get_category = lambda path: {
        'results': [{'title': n, 'url': n, 'type': 'movie'} for n in pages[path][0]], 'next': pages[path][1]}
    screens = answer(app, 'Top rated movies', 'Load more', None, None)
    with patch.object(cli_module, 'scraper', site):
        asyncio.run(app.show_browse())
    assert [len(screen.items) for screen in screens] == [11, 3, 3, 11]
    assert 'C' in screens[2].items[2]


class Site:
    """Two seasons of two episodes each."""

    def get_show_details(self, url):
        return {'seasons': [{'season_number': n, 'season_part': None, 'display_label': f'Season {n}',
                             'url': f'{SITE}/s{n}'} for n in (1, 2)]}

    def fetch_season_episodes(self, season):
        return [{'episode_number': str(n), 'url': f"{season['url']}/e{n}"} for n in (1, 2)]


def finish(app, episode, season=1, position=990):
    return app.history.update_progress('Suits', season_number=season, episode_number=episode, time_pos=position,
                                       duration=1000, content_type='series', show_url=SITE + '/suits',
                                       episode_url=f'{SITE}/s{season}/e{episode}')


def test_next_episode_crosses_seasons_and_ends_with_the_show(app):
    assert find_next(Site(), finish(app, '1'))['url'].endswith('/s1/e2')
    assert find_next(Site(), finish(app, '2'))['url'].endswith('/s2/e1')
    assert find_next(Site(), finish(app, '2', season=2)) is None


def test_home_offers_the_next_episode_and_starts_it(app, tmp_path):
    item = finish(app, '1')
    app._next_up = NextUp(tmp_path / 'next_up.json', Site)
    assert app._continue_lines() == []
    app._find_next_episodes()
    app.next_up._thread.join(5)
    assert 'S1E2' in app._continue_lines()[1] and 'next episode' in app._continue_lines()[1]
    assert NextUp(tmp_path / 'next_up.json', Site).get(item)['url'].endswith('/s1/e2')

    app.play_episode = AsyncMock(return_value=PlaybackOutcome.CANCELLED)
    app.download_worker_status = None
    screens = answer(app, None)
    with patch.object(cli_module, 'scraper', Site()):
        assert asyncio.run(app.handle_command('/continue'))
    assert app.play_episode.await_args.args[0]['episode_number'] == '2'
    assert 'Suits' in screens[0].title

    app.next_up.keep_only([])
    assert app._home_entries() == []


def test_finishing_an_episode_needs_no_lookup(app, tmp_path):
    app._next_up = NextUp(tmp_path / 'next_up.json', Mock(side_effect=AssertionError('no lookup expected')))
    season = Site().get_show_details('')['seasons'][0]
    app.current_show_title, app.current_show_url, app.current_season = 'Suits', SITE + '/suits', season
    app.current_episodes = Site().fetch_season_episodes(season)
    with patch.object(cli_module, 'run_mpv_monitored', return_value=(0, SimpleNamespace(time_pos=990, duration=1000))):
        app.play_video('https://cdn.test/v.mp4', season_num=1, ep_num='1', content_type='series')
    assert app._home_entries()[0][1]['episode_number'] == '2'


def test_setup_saves_the_choices_and_only_opens_on_the_first_start(app, tmp_path):
    with patch.object(guide, 'installed', return_value=True):
        answer(app, 'Start', 'TopCinema', '720p', 'Use this', 'Start watching')
        app.show_setup()
    saved = cli_module.Config()
    assert (saved.stream_quality, saved.download_quality) == ('720p', '720p')
    assert not saved.online_subtitles and saved.subtitle_language == 'ar'
    assert (tmp_path / 'config.json').exists()


def test_skipping_setup_is_remembered(app, tmp_path):
    answer(app, 'Skip')
    app.show_setup()
    assert (tmp_path / 'config.json').exists() and cli_module.Config().stream_quality == 'best'


def test_nothing_is_installed_without_agreement(app):
    with patch.object(guide, 'installed', return_value=False), patch.object(guide, 'refresh_path'), \
            patch.object(guide, 'install_command', return_value=['winget', 'install', 'x']), \
            patch.object(subprocess, 'run', return_value=Mock(returncode=1)) as run:
        screens = answer(app, 'Not now')
        assert app.install_tool(guide.TOOLS[0]) is False
        run.assert_not_called()
        assert 'winget install x' in ' '.join(screens[0].details)
        screens = answer(app, 'Install now', 'Back')
        app.install_tool(guide.TOOLS[0])
        run.assert_called_once_with(['winget', 'install', 'x'])
        assert 'was not installed' in screens[1].title


def test_opening_a_video_without_mpv_offers_to_install_it(app, monkeypatch):
    monkeypatch.setattr(cli_module.CinemaCLI, 'check_deps', lambda self: False)
    app.current_show_title = 'Dune'
    with patch.object(guide, 'installed', return_value=False), patch.object(guide, 'refresh_path'), \
            patch.object(cli_module, 'run_mpv_monitored') as player:
        screens = answer(app, None)
        assert app.play_video('https://cdn.test/v.mp4') == PlaybackOutcome.CANCELLED
    player.assert_not_called()
    assert 'mpv' in screens[0].title


def test_only_web_pages_are_opened_in_the_browser(app):
    screens = answer(app, 'Back')
    with patch('webbrowser.open', return_value=True) as browser:
        app.open_in_browser('file:///c:/x')
        browser.assert_not_called()
        assert 'No browser' in screens[0].title
        app.open_in_browser(SITE + '/dune/')
        browser.assert_called_once_with(SITE + '/dune/')


@pytest.mark.parametrize('height', [12, 24, 35])
def test_home_never_grows_past_the_window(app, monkeypatch, height):
    console = Console(file=io.StringIO(), width=120, height=height)
    monkeypatch.setattr(cli_module, 'CONSOLE', console)
    del app.banner
    for number in range(4):
        app.history.update_progress(f'Title {number}', time_pos=300, duration=1000, show_url=f'{SITE}/{number}')
    app.config.user_name, app._address_checked, app.search_history = 'Sam', True, ['dune']
    app._download_notice = lambda: 'notice'
    prompt = Mock()
    prompt.ask.side_effect = ['exit']
    app.goodbye = Mock()
    with patch.object(cli_module, 'CustomPrompt', return_value=prompt), pytest.raises(SystemExit):
        asyncio.run(app.search_flow())
    # The search line itself needs one more row.
    assert console.file.getvalue().count('\n') + 1 <= height
