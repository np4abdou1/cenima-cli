"""One provider, chosen by the user, for searches, lists, streams and downloads."""
import asyncio
import os
from unittest.mock import AsyncMock, Mock

import pytest

import cenima.cli as cli
from cenima.history import HistoryManager
from cenima.library import MediaStore
from cenima.preferences import default, load_values
from cenima.providers import PROVIDERS, Catalogue
from cenima.providers.folders import folder_list, scan
from cenima.subtitles import online

TOP, ARCHIVE = 'https://topcinema.top/dune/', 'https://archive.org/details/dune'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cli, 'CONFIG_FILE', tmp_path / 'config.json')
    monkeypatch.setattr(folder_list, '_path', tmp_path / 'folders.json')
    monkeypatch.setattr(cli, 'scraper', Catalogue())
    monkeypatch.setattr(cli, 'get_github_stars', lambda **options: 0)
    monkeypatch.setattr(cli, 'HistoryManager', lambda: HistoryManager(tmp_path / 'history.json'))
    monkeypatch.setattr('cenima.watch_later.WatchLaterStore', lambda: Mock(contains=Mock(return_value=False)))
    made = cli.CinemaCLI()
    made._subtitle_choices = online.SubtitleChoices(tmp_path / 'choices.json')
    made.banner, made.log = Mock(), Mock()

    async def load(label, operation, *args, **options):
        return operation(*args)
    made._load_with_retry = load
    yield made
    scan.forget()


def pick(app, *wanted):
    """Choose rows by their text; None is Esc. Returns what every screen showed."""
    pending, shown = list(wanted), []

    def choose(rows, **options):
        shown.append((options.get('title'), list(rows)))
        text = pending.pop(0)
        return None if text is None else next(number for number, row in enumerate(rows) if text in row)
    app.run_fzf = choose
    return shown


def sources(app):
    for identity in ('topcinema', 'archive', 'folders'):
        cli.scraper._started[identity] = Mock(search_page=Mock(return_value={'results': [], 'more': False}))
    return cli.scraper._started


def test_every_provider_explains_itself():
    assert all(provider.about and provider.name for provider in PROVIDERS)
    assert [provider.id for provider in PROVIDERS if not provider.extra_subtitles] == ['topcinema']
    assert default('provider') == 'topcinema' and load_values({'provider': 'gone'})['provider'] == 'topcinema'


def test_only_the_chosen_provider_is_asked(app):
    started = sources(app)
    for identity, call in (('topcinema', 'search_page'), ('archive', 'search_page')):
        app.config.provider = identity
        getattr(cli.scraper, call)('dune')
        assert [name for name, source in started.items() if source.search_page.called] == [identity]
        started[identity].search_page.reset_mock()
    # Saved titles and the site address keep their own provider.
    cli.scraper.get_show_details(TOP), cli.scraper.check_address()
    assert started['topcinema'].get_show_details.called and started['topcinema'].check_address.called


def test_changing_it_is_saved_and_asks_about_subtitles_once(app):
    shown = pick(app, 'Internet Archive', 'French')
    assert asyncio.run(app.handle_command('/provider'))
    saved = cli.Config()
    assert (saved.provider, saved.online_subtitles, saved.subtitle_language) == ('archive', True, 'fr')
    assert any('TopCinema' in row and '✓' in row for row in shown[0][1])
    assert len(pick(app, 'TopCinema')) == 0
    app.choose_provider()
    shown = pick(app, 'Internet Archive')
    assert app.choose_provider() and len(shown) == 1
    pick(app, None)
    assert not app.choose_provider() and app.config.provider == 'archive'


def test_own_videos_need_a_folder_first(app):
    pick(app, 'My videos', None)
    assert not app.choose_provider() and app.config.provider == 'topcinema'


def test_archive_and_videos_ask_before_switching(app):
    app.show_browse = AsyncMock()
    pick(app, 'Not now')
    asyncio.run(app.handle_command('/archive'))
    assert app.config.provider == 'topcinema' and not app.show_browse.called
    pick(app, 'Use Internet Archive', None)
    asyncio.run(app.handle_command('/archive'))
    assert app.config.provider == 'archive' and app.show_browse.called


def test_lists_a_provider_does_not_have_are_hidden_or_explained(app):
    app.config.provider = 'archive'
    shown = pick(app, None)
    asyncio.run(app.show_menu())
    assert not any('Latest' in row or 'collections' in row for row in shown[0][1])
    app.show_latest = AsyncMock()
    shown = pick(app, 'Back')
    asyncio.run(app.handle_command('/last-eps'))
    assert 'Internet Archive has no list' in shown[0][0] and not app.show_latest.called
    pick(app, 'Change provider', 'TopCinema')
    asyncio.run(app.handle_command('/last-eps'))
    assert app.show_latest.called


def test_nothing_found_offers_another_provider_and_searches_again(app):
    started = sources(app)
    app.config.subtitles_asked = True
    started['archive'].search_page.return_value = {'more': False, 'results': [
        {'title': 'Dune', 'type': 'movie', 'url': ARCHIVE, 'metadata': {}}]}
    app._browse_results = AsyncMock()
    shown = pick(app, 'Try another provider', 'Internet Archive')
    asyncio.run(app.search_titles('dune'))
    found = app._browse_results.call_args.args[1]
    assert 'No titles match' in shown[0][0] and [item['url'] for item in found.results] == [ARCHIVE]


def test_topcinema_offers_no_subtitles_anywhere(app, tmp_path):
    app.config.online_subtitles, app.config.subtitle_language, app.config.download_subtitles = True, 'en', 'mine'
    app.current_show_title, app.current_show_url = 'Dune', TOP
    video = app._subtitle_video()
    app.subtitle_choices.choose_path(video.item, tmp_path / 'old choice.srt')
    assert app.subtitle_loader() is None and app.pick_download_subtitles() == [] and app._subtitle_row() == []
    film = tmp_path / 'Dune.mp4'
    film.write_bytes(b'x')
    (tmp_path / 'Dune.en.srt').write_text('1\n00:00:01,000 --> 00:00:02,000\nHi\n')
    assert app.saved_subtitles(film) == (['--sub-auto=no'], None)
    assert app.add_download_subtitles({'catalog_url': TOP, 'subtitles': ['en']}, film, lambda: False) == ''
    shown = pick(app, 'Back')
    app._media_store = MediaStore(tmp_path / 'm.sqlite3')
    asyncio.run(app._show_library_options({'available': True, 'catalog_url': TOP, 'download_title': 'Dune', 'path': str(film)}))
    assert 'Subtitles' not in shown[0][1]
    assert 'Subtitles' not in [row[0] for row in app._download_rows() + app._provider_rows()]


def test_another_provider_offers_them_everywhere(app):
    app.config.provider, app.config.online_subtitles, app.config.subtitle_language = 'archive', True, 'en'
    app.config.download_subtitles = 'mine'
    app.current_show_title, app.current_show_url = 'Dune', ARCHIVE
    assert app.subtitle_loader().languages == ('en',) and app.pick_download_subtitles() == ['en']
    assert 'English' in app._subtitle_row()[0][1]
    assert 'Subtitles' in [row[0] for row in app._download_rows()] and 'Subtitles' in [row[0] for row in app._provider_rows()]
    assert 'Site address' not in [row[0] for row in app._provider_rows()]


def test_saved_titles_stay_and_say_where_they_come_from(app):
    app.history.update_progress('Dune', time_pos=500, duration=1000, show_url=TOP)
    app.config.provider = 'archive'
    shown = pick(app, '· TopCinema', "Open the title's page", None)
    app.search_titles = AsyncMock()
    asyncio.run(app.show_history_menu())
    # The title is looked up where it came from, and not in the archive.
    assert app.search_titles.call_args.kwargs['source'] is cli.scraper.provider('topcinema')
    app.config.provider = 'topcinema'
    shown = pick(app, None)
    asyncio.run(app.show_history_menu())
    assert 'TopCinema' not in shown[0][1][0] and 'TopCinema' not in app._continue_lines()[1]


def test_a_choice_that_cannot_be_saved_is_told_and_nothing_changes(app):
    app.config.save = Mock(return_value=False)
    shown = pick(app, 'Internet Archive', 'Back')
    assert app.choose_provider() is False and app.source.id == 'topcinema'
    assert shown[-1][0] == 'The provider could not be changed'


@pytest.mark.parametrize('provider, there', [('topcinema', True), ('archive', False), ('folders', False)])
@pytest.mark.parametrize('size', [(140, 45), (80, 30)])
def test_commands_are_only_shown_where_they_work(app, monkeypatch, provider, there, size):
    from rich.console import Console
    app.config.provider = provider
    console = Console(width=size[0], height=size[1], record=True, file=open(os.devnull, 'w', encoding='utf-8'))
    monkeypatch.setattr(cli, 'CONSOLE', console)
    console.print(app._banner_renderable(size[1] - 6))
    home = console.export_text()
    shown = pick(app, None, None)
    asyncio.run(app.show_help())
    app._unknown_command('/last-epz')
    helped = '\n'.join(shown[0][1])
    for command in ('/last-eps', '/last-mv'):
        assert (command in home) is there and (command in helped) is there
    assert ('/collections' in helped) is there and '/history' in home and '/browse' in helped
    for command in ('/popular', '/surprise'):
        assert (command in home) is (provider == 'archive') and (command in helped) is (provider == 'archive')


def test_anime_intros_are_not_a_setting_of_internet_archive(app):
    def rows():
        return [row[0] for row in app._streaming_rows()]
    assert 'Find intros of anime online' in rows()
    app.config.provider = 'archive'
    assert 'Find intros of anime online' not in rows() and 'Skip intros' in rows()


def test_discovery_commands_open_their_lists(app):
    app.config.provider = 'archive'
    opened = []

    async def category(name, address, back):
        opened.append((name, address))
    app._show_category = category
    pick(app, 'Films of the 1930s', None)
    for command in ('/popular', '/best', '/decades'):
        asyncio.run(app.handle_command(command))
    assert opened == [('Popular this month', '@popular'), ('Best rated', '@best'), ('Films of the 1930s', '@1930s')]

    films = [{'url': ARCHIVE + str(number)} for number in range(3)]
    started = sources(app)
    started['archive'].surprise = lambda known: next((film for film in films if film['url'] not in known), None)
    app.show_details_flow = AsyncMock(return_value=cli.NavigationOutcome.BACK)
    pick(app, 'Another film', 'Back')
    asyncio.run(app.handle_command('/surprise'))
    assert [call.args[0] for call in app.show_details_flow.call_args_list] == films[:2]


def test_discovery_from_another_provider_offers_to_change(app):
    app._show_category = AsyncMock(return_value=None)
    shown = pick(app, 'Back')
    asyncio.run(app.handle_command('/popular'))
    assert 'TopCinema has no list of popular films' in shown[0][0] and not app._show_category.called
    app.config.subtitles_asked = True
    pick(app, 'Change provider', 'Internet Archive')
    asyncio.run(app.handle_command('/popular'))
    assert app._show_category.called
