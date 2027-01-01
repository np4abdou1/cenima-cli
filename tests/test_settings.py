"""Settings model, screens, player options, history actions and the home screen."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from rich.console import Console

import cenima.cli as cli_module
from cenima.history import HistoryManager
from cenima.library import MediaStore
from cenima.preferences import PREFERENCES, SETTINGS_VERSION, check, default, load_values, parse_mpv_options, player_args
from cenima.search import RecentSearches
from cenima.settings_io import (SAFE_KEYS, apply_settings, export_settings, read_settings_import,
                                validate_settings_payload)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cli_module, 'CONFIG_FILE', tmp_path / 'config.json')
    monkeypatch.setattr('cenima.search.CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=120, height=40))
    app = object.__new__(cli_module.CinemaCLI)
    app.config = cli_module.Config()
    app.config.theme = 'blue'
    app.history = HistoryManager(tmp_path / 'history.json')
    app.github_stars = 0
    return app


def answer(app, *choices):
    """Pick rows by their visible text; None presses Esc. Records every screen shown."""
    pending, screens = list(choices), []

    def pick(items, **options):
        screens.append((options.get('title'), list(items), options.get('subtitle')))
        wanted = pending.pop(0)
        return None if wanted is None else next(i for i, item in enumerate(items) if wanted in item)
    app.run_fzf = pick
    return screens


def test_defaults_are_valid_and_add_no_player_options():
    for key in PREFERENCES:
        assert check(key, default(key)) == default(key)
    assert player_args(SimpleNamespace(**{key: default(key) for key in PREFERENCES})) == []


def test_player_options_reach_mpv(app):
    values = dict(fullscreen=True, hwdec=True, buffering='large', volume=70, subtitles=False,
                  subtitle_size='large', mpv_args=['--speed=1.25'])
    for key, value in values.items():
        setattr(app.config, key, value)
    args = player_args(app.config)
    assert {'--fullscreen', '--hwdec=auto-safe', '--volume=70', '--sid=no', '--sub-scale=1.4'} <= set(args)
    assert any(arg.startswith('--demuxer-readahead') for arg in args) and args[-1] == '--speed=1.25'
    assert not any('demuxer' in arg for arg in player_args(app.config, local_file=True))
    with patch('subprocess.Popen') as launch, patch('cenima.mpv.MpvWatcher') as watcher:
        watcher.return_value.state = SimpleNamespace(time_pos=None, duration=None)
        launch.return_value.wait.return_value = 0
        app.current_show_title, app.current_season, app.banner, app.log = 'X', None, Mock(), Mock()
        app.play_video('https://cdn.test/v.mp4')
    assert '--fullscreen' in launch.call_args.args[0]


def test_one_damaged_value_does_not_lose_the_others():
    values = load_values({'settings_version': SETTINGS_VERSION, 'theme': 'red', 'download_quality': 'ultra',
                          'volume': 'loud', 'mpv_args': ['--fs', '--ytdl=yes', 5], 'fullscreen': True})
    assert (values['theme'], values['download_quality'], values['volume']) == ('red', 'best', 100)
    assert values['mpv_args'] == ['--fs'] and values['fullscreen'] is True


def test_full_screen_saved_by_older_releases_does_not_suddenly_apply():
    assert load_values({'fullscreen': True, 'hwdec': True, 'theme': 'red'})['fullscreen'] is False


def test_older_settings_files_import_and_unsafe_or_wrong_values_do_not(app, tmp_path):
    path = tmp_path / 'old.json'
    path.write_text(json.dumps({'schema': 1, 'settings': {'theme': 'red', 'simple_mode': True, 'referer': ''}}))
    assert read_settings_import(path) == {'theme': 'red'}
    for settings in ({'download_quality': 'ultra'}, {'theme': 'nope'}, {'mpv_args': ['--script=evil.lua']}):
        with pytest.raises(ValueError):
            validate_settings_payload({'schema': 1, 'settings': settings})
    assert 'mpv_args' not in export_settings(app.config)['settings']
    assert set(SAFE_KEYS) == set(export_settings(app.config)['settings'])


def test_failed_save_restores_every_value(app):
    with patch.object(cli_module.Config, 'save', return_value=False), pytest.raises(OSError):
        apply_settings(app.config, {'theme': 'red', 'volume': 50})
    assert (app.config.theme, app.config.volume) == ('blue', 100)


def test_mpv_option_text():
    assert parse_mpv_options('--speed=1.25 --sub-font="Noto Sans"') == ['--speed=1.25', '--sub-font=Noto Sans']
    for text in ('speed=2', '--ytdl=yes', '--input-ipc-server=x', '--a="b'):
        with pytest.raises(ValueError):
            parse_mpv_options(text)


def test_changes_are_visible_and_saved_at_once(app):
    screens = answer(app, 'Streaming', 'Quality', '480p', 'next episode', None, None)
    app.show_settings()
    assert cli_module.Config().stream_quality == '480p' and cli_module.Config().autoplay_next is True
    assert any('480p' in item for item in screens[3][1])
    assert any('480p' in item for item in screens[-1][1])


def test_every_section_opens_and_returns(app):
    names = ['Provider', 'Streaming', 'Player', 'Subtitles', 'Downloads', 'Appearance', 'General', 'Privacy', 'Backup']
    screens = answer(app, *[step for name in names for step in (name, None)], None)
    app.show_settings()
    assert len(screens) == 19 and all(len(items) > 1 for _, items, _ in screens)


def test_download_changes_reach_a_running_queue(app, tmp_path):
    app._media_store = MediaStore(tmp_path / 'media.sqlite3')
    worker = app.download_worker
    answer(app, 'Downloads', 'same time', '3', 'leftover', None, None)
    app.show_settings()
    assert (worker.max_concurrent, worker.keep_partials) == (3, True)


def test_invalid_mpv_option_is_explained_and_not_saved(app):
    screens = answer(app, 'Player', 'Extra mpv', 'Add options', 'Back', None, None)
    app.ask_text = Mock(return_value='speed=2')
    app.show_settings()
    assert 'could not be changed' in screens[3][0] and app.config.mpv_args == []


def test_reset_asks_first_and_keeps_the_media_folder(app, tmp_path):
    app.save_setting('download_dir', str(tmp_path / 'media'))
    app.save_setting('volume', 40)
    answer(app, 'Backup', 'Reset', 'Keep', 'Reset', 'Reset', None, None)
    app.show_settings()
    assert (app.config.volume, app.config.theme) == (100, 'auto')
    assert app.config.download_dir == str(tmp_path / 'media')


def test_export_does_not_replace_a_file_without_asking(app, tmp_path):
    target = tmp_path / 'mine.json'
    target.write_text('keep me')
    app.ask_text = Mock(return_value=str(target))
    answer(app, 'Choose another file', 'Keep it')
    app.export_settings()
    assert target.read_text() == 'keep me'
    answer(app, 'Choose another file', 'Replace it', 'Back')
    app.export_settings()
    assert json.loads(target.read_text())['schema'] == 1


def test_site_address_is_only_adopted_when_it_works(app):
    app.ask_text = Mock(return_value='example.test')
    with patch.object(cli_module, 'scraper', Mock(base_url='https://site.test')) as scraper:
        scraper.check_address.return_value = None
        screens = answer(app, 'Provider', 'Site address', 'Enter', 'Back', None, None)
        app.show_settings()
    scraper.check_address.assert_called_once_with('https://example.test')
    assert 'could not be changed' in screens[3][0]


def watch(app, title, position, duration=1000, episode=None):
    app.history.update_progress(title, season_number=1 if episode else None, episode_number=episode,
                                time_pos=position, duration=duration, content_type='series' if episode else 'movie',
                                show_url=f'https://topcineema.cc/{title}', episode_url=f'https://topcineema.cc/{title}/{episode}')


def test_history_entry_can_be_removed_and_clearing_asks_first(app):
    for title in ('A', 'B', 'C'):
        watch(app, title, 300)
    answer(app, 'B', 'Remove', 'A', 'Clear all', 'Keep', None)
    asyncio.run(app.show_history_menu())
    assert {item.show_title for item in app.history.get_recent_history()} == {'A', 'C'}
    answer(app, 'A', 'Clear all', 'Clear everything', 'Back')
    asyncio.run(app.show_history_menu())
    assert app.history.get_recent_history() == []


def test_history_and_searches_are_not_saved_when_turned_off(app):
    app.save_setting('remember_history', False)
    app.current_show_title, app.current_season, app.banner, app.log = 'Dune', None, Mock(), Mock()
    state = SimpleNamespace(time_pos=300, duration=1000)
    with patch.object(cli_module, 'run_mpv_monitored', return_value=(0, state)):
        app.play_video('https://cdn.test/v.mp4')
    assert app.history.get_recent_history() == []
    # The current session can still continue the video.
    assert app._last_playback['position'] == 300


def test_clearing_searches(app):
    RecentSearches().add('dune')
    answer(app, 'Privacy', 'Clear recent', None, None)
    app.show_settings()
    assert RecentSearches().load() == [] and app.search_history == []


def test_home_offers_the_latest_unfinished_item_of_each_title(app):
    watch(app, 'Show', 300, episode='1')
    watch(app, 'Movie', 400)
    watch(app, 'Finished', 200, episode='1')
    watch(app, 'Finished', 990, episode='2')
    assert [item.show_title for item, _ in app._home_entries()] == ['Movie', 'Show']
    lines = app._continue_lines()
    assert len(lines) == 3 and '/2' in lines[2] and 'S1E1' in lines[2]
    app.resume_progress = AsyncMock()
    assert asyncio.run(app.handle_command('/2'))
    assert app.resume_progress.await_args.args[0].show_title == 'Show'


def test_name_is_shown_on_the_home_screen(app):
    app.config.user_name = 'Sam [x]'
    cli_module.CONSOLE.print(app._banner_renderable(30))
    assert 'Sam [x]' in cli_module.CONSOLE.file.getvalue()


def test_animations_can_be_turned_off(app):
    assert app._motion()
    app.config.animations = False
    with app._working('Loading'):
        pass
    assert not app._motion() and 'Loading' in cli_module.CONSOLE.file.getvalue()
