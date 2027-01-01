"""Choosing a quality, falling back between servers and continuing at the same position."""
import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from rich.console import Console

import cenima.cli as cli_module
from cenima import streams
from cenima.health import LIVE, OFFLINE, SLOW
from cenima.models import NavigationOutcome, PlaybackOutcome
from cenima.mpv import MpvState
from cenima.picker import PickerAction
from cenima.preferences import PREFERENCES, default
from cenima.processor import ServerProcessor, StreamURL
from cenima.streams import QualityOption, ResolvedStream, quality_options, rank_servers, resolve_stream, server_name
from cenima.transfer_safety import frame_quality

TUBE = {'name': '⚡ VideoTube (1080p - 720p - 480p - 240p)', 'embed_url': 'https://down.vidtube.one/d/qujoi3070sis.html'}
UP1080 = {'name': '⚡ UpDown (1080p)', 'embed_url': 'https://updown.cam/a1b2c3d4e5f6'}
UP720 = {'name': '⚡ UpDown (720p)', 'embed_url': 'https://updown.cam/f6e5d4c3b2a1'}
OK = {'name': '⚡ OkStream (1080p)', 'embed_url': 'https://okstream.online/abcdefgh1234'}
FILE = {'name': '⚡ Rapidgator (1080p)', 'embed_url': 'https://rapidgator.net/file/1'}
ALL = [FILE, TUBE, UP1080, OK, UP720]
PAGE = ''.join(f'<a href="/d/qujoi3070sis_{key}">{text}</a>' for key, text in (
    ('l', '240p SD 428x176, 273.7 MB'), ('x', '1080p FHD 1920x800, 1.9 GB'), ('h', '720p HD 1280x532, 1.3 GB')))


def names(servers):
    return [server['name'].lstrip('⚡ ') for server in servers]


def test_servers_are_ordered_by_quality_then_preference_and_file_hosts_come_last():
    assert names(rank_servers(ALL, 'best'))[:3] == [names([s])[0] for s in (TUBE, UP1080, OK)]
    assert names(rank_servers(ALL, '720p'))[:2] == [names([TUBE])[0], 'UpDown (720p)']
    assert names(rank_servers(ALL, '720p', 'UpDown'))[0] == 'UpDown (720p)'
    assert names(rank_servers(ALL, 'best', 'OkStream'))[0] == 'OkStream (1080p)'
    # Without the wanted quality: nearest lower first, a higher one only after that.
    assert names(rank_servers([UP1080, UP720], '480p')) == ['UpDown (720p)', 'UpDown (1080p)']
    assert names(rank_servers([UP1080, {**UP720, 'name': 'X (480p)'}], '720p')) == ['X (480p)', 'UpDown (1080p)']
    assert names(rank_servers(ALL, 'best'))[-1].startswith('Rapidgator')
    assert server_name(TUBE) == 'VideoTube'


def page_processor(text=PAGE, status=200):
    processor = ServerProcessor(session=Mock())
    processor.session.get.return_value = SimpleNamespace(status_code=status, text=text)
    return processor


def test_quality_list_reads_heights_and_sizes_from_the_server_page():
    assert page_processor().list_qualities(TUBE['embed_url']) == [(1080, '1.9 GB'), (720, '1.3 GB'), (240, '273.7 MB')]
    assert page_processor(status=502).list_qualities(TUBE['embed_url']) == []


def test_menu_only_lists_qualities_that_exist():
    with patch.object(streams, 'ServerProcessor', page_processor):
        options = quality_options(ALL)
    assert [(option.quality, option.size) for option in options] == [('1080p', '1.9 GB'), ('720p', '1.3 GB'), ('240p', '273.7 MB')]
    assert options[0].servers == ['VideoTube', 'UpDown', 'OkStream']
    with patch.object(streams, 'ServerProcessor', lambda: page_processor(status=502)):
        assert [option.quality for option in quality_options(ALL)] == ['1080p', '720p']


@pytest.mark.parametrize('wanted, expected', [('best', 1080), ('720p', 720), ('480p', 240), ('240p', 240)])
def test_link_reports_the_quality_it_really_has(wanted, expected):
    processor = page_processor()
    final = '<a class="submit-btn" href="https://cdn.test/v.mp4">go</a>'
    processor.session.get.side_effect = [SimpleNamespace(status_code=200, text=PAGE), SimpleNamespace(status_code=200, text=final)]
    assert processor.extract(TUBE['embed_url'], None, wanted).height == expected


def test_a_server_without_a_working_link_is_rejected():
    checker = Mock()
    checker.processor.return_value.extract.return_value = StreamURL('https://cdn.test/v.mp4')
    with patch.object(streams, 'ServerHealthChecker', return_value=checker):
        checker.verify.return_value = OFFLINE
        assert resolve_stream(UP720, '480p') is None
        checker.verify.return_value = LIVE
        assert resolve_stream(UP720, '480p').height == 720
        checker.processor.return_value.extract.return_value = None
        assert resolve_stream(UP720, '480p') is None


@pytest.mark.parametrize('width, height, expected', [
    (1920, 800, '1080p'), (1280, 532, '720p'), (852, 356, '480p'), (428, 176, '240p'), (1440, 1080, '1080p')])
def test_downloaded_quality_is_named_from_the_frame(width, height, expected):
    assert frame_quality({'width': width, 'height': height}) == expected


@pytest.fixture
def app():
    app = object.__new__(cli_module.CinemaCLI)
    app.config = SimpleNamespace(**{key: default(key) for key in PREFERENCES}, get_theme=lambda: cli_module.THEMES['blue'])
    app.current_show_title, app.current_season, app.current_episodes = 'Dune', None, []
    app.current_episode_index = 0
    app.history = Mock()
    app.history.get_progress.return_value = None
    app.banner, app.log, app.run_fzf = Mock(), Mock(), Mock(return_value=0)
    with patch.object(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=100)), \
            patch.object(cli_module, 'scraper', Mock(base_url='https://site.test')):
        yield app


def play(app, servers, broken=(), results=(), slow=(), **options):
    """Run the real flow with fake servers and a fake player; returns (outcome, tried, mpv calls)."""
    tried, calls, results = [], [], list(results)

    def resolve(server, quality, referer):
        tried.append((server['name'].lstrip('⚡ '), quality))
        if server in broken:
            return None
        height = streams.pick_height(streams.server_heights(server), streams.height_of(quality))
        return ResolvedStream(StreamURL('https://cdn.test/' + server_name(server)), SLOW if server in slow else LIVE,
                              height, server)

    def mpv(**kwargs):
        calls.append(kwargs)
        code, position, duration = results.pop(0) if results else (0, 95, 100)
        state = MpvState()
        state.time_pos, state.duration = position, duration
        return code, state
    app.history.update_progress.return_value = SimpleNamespace(status=None, progress_pct=1, time_pos=1)
    with patch.object(cli_module, 'resolve_stream', resolve), patch.object(cli_module, 'run_mpv_monitored', mpv):
        outcome = asyncio.run(app.select_and_play(servers, 'Dune', **options))
    return outcome, tried, calls


def test_play_starts_at_once_in_the_preferred_quality(app):
    app.config.stream_quality = '720p'
    outcome, tried, calls = play(app, ALL)
    assert (outcome, tried) == (PlaybackOutcome.FINISHED, [('VideoTube (1080p - 720p - 480p - 240p)', '720p')])
    assert calls[0]['extra_args'] == ['--osd-playing-msg=720p · VideoTube']
    app.run_fzf.assert_not_called()


def test_broken_server_is_skipped_and_a_failed_player_moves_on(app):
    outcome, tried, calls = play(app, ALL, broken=[TUBE], results=[(2, None, None), (0, 95, 100)])
    assert outcome == PlaybackOutcome.FINISHED
    assert [name for name, _ in tried] == ['VideoTube (1080p - 720p - 480p - 240p)', 'UpDown (1080p)', 'OkStream (1080p)']
    assert [call['url'].rsplit('/', 1)[1] for call in calls] == ['UpDown', 'OkStream']


def test_failure_in_the_middle_continues_on_the_next_server_at_the_same_position(app):
    _, _, calls = play(app, [TUBE, UP1080], results=[(2, 600, 6000), (0, 5900, 6000)])
    assert [call['start_time'] for call in calls] == [0.0, 600]


def test_resume_is_asked_once_even_when_the_first_server_fails(app):
    app.history.get_progress.return_value = SimpleNamespace(time_pos=500, progress_pct=10, status=None, duration=5000)
    app.run_fzf = Mock(return_value=1)
    _, _, calls = play(app, [TUBE, UP1080], results=[(2, None, None), (0, 95, 100)])
    assert [call['start_time'] for call in calls] == [0.0, 0.0]
    app.run_fzf.assert_called_once()


def test_slow_server_is_kept_for_last(app):
    _, _, calls = play(app, [TUBE, UP1080], slow=[TUBE])
    assert calls[0]['url'].endswith('UpDown')
    _, _, calls = play(app, [TUBE, UP1080], slow=[TUBE, UP1080])
    assert calls[0]['url'].endswith('VideoTube')


def test_every_server_down_is_reported_with_their_names(app):
    app.run_fzf = Mock(return_value=2)
    with patch.object(cli_module, 'resolve_stream', return_value=None):
        assert asyncio.run(app._play_with_retry([TUBE, UP1080], 'Dune')) == PlaybackOutcome.CANCELLED
    assert app.run_fzf.call_args.kwargs['subtitle'] == 'Tried VideoTube, UpDown'


def test_user_is_told_when_the_quality_is_missing(app):
    _, _, calls = play(app, [UP720], quality='480p')
    assert calls[0]['extra_args'] == ['--osd-playing-msg=480p is not available · playing 720p · UpDown']


def test_title_with_only_file_hosts_explains_itself(app):
    outcome, tried, _ = play(app, [FILE])
    assert (outcome, tried) == (PlaybackOutcome.CANCELLED, [])
    assert app.run_fzf.call_args.kwargs['title'] == 'Nothing to play'


def test_quality_menu_preselects_the_saved_quality_and_esc_cancels(app):
    options = [QualityOption(1080, '1.9 GB', ['VideoTube']), QualityOption(240, '273 MB', ['VideoTube'])]
    app.config.stream_quality = '480p'
    app.run_fzf = Mock(return_value=0)
    with patch.object(cli_module, 'quality_options', return_value=options):
        _, tried, _ = play(app, [TUBE], pick_quality=True)
        assert app.run_fzf.call_args.kwargs['initial_index'] == 1
        assert app.run_fzf.call_args.args[0][0] == '1080p · 1.9 GB · VideoTube'
        assert tried[0][1] == '1080p'
        app.run_fzf.return_value = None
        outcome, tried, _ = play(app, [TUBE], pick_quality=True)
        assert (outcome, tried) == (PlaybackOutcome.CANCELLED, [])
        app.config.ask_stream_quality = True
        app.run_fzf.reset_mock()
        play(app, [TUBE], quality='720p')
        app.run_fzf.assert_not_called()


def test_stopped_movie_can_continue_in_another_quality(app):
    app.run_fzf = Mock(side_effect=[1, None])
    seen = []

    async def once(**options):
        seen.append(options)
        app._last_playback = {'position': 600.0, 'completed': False, 'quality': '1080p'}
        return PlaybackOutcome.FINISHED
    asyncio.run(app._play_until_done(once))
    assert seen == [{}, {'start_at': 600.0, 'quality': '1080p', 'pick_quality': True}]


def test_autoplay_only_follows_a_finished_episode(app):
    app.current_episodes, app.config.autoplay_next = [{}, {}], True
    app.run_fzf = Mock(return_value=None)
    app._last_playback = {'position': 5, 'completed': False}
    assert asyncio.run(app.prompt_next_episode()) == NavigationOutcome.EPISODES
    app._last_playback = {'position': 95, 'completed': True}
    app.run_fzf.reset_mock()
    assert asyncio.run(app.prompt_next_episode()) == NavigationOutcome.NEXT
    app.run_fzf.assert_not_called()


def test_quality_chosen_for_one_episode_is_kept_for_the_next(app):
    episodes = [{'episode_number': '1', 'url': 'a'}, {'episode_number': '2', 'url': 'b'}]
    app._load_with_retry = AsyncMock(return_value=episodes)
    app._download_badges = lambda: lambda episode: ''
    app.run_fzf_objects = Mock(side_effect=[PickerAction('options', episodes[0], 0), None])
    app.run_fzf = Mock(side_effect=[1, 0, 1])  # another quality, then next episode, then back
    seen = []

    async def episode(item, label, **options):
        seen.append((item['url'], options))
        app._last_playback = {'position': 95, 'completed': True, 'quality': '480p'}
        return PlaybackOutcome.FINISHED
    app.play_episode = episode
    asyncio.run(app.handle_season_episodes({'url': 's', 'season_number': 1}))
    assert seen == [('a', {'pick_quality': True}), ('b', {'quality': '480p'})]


def test_movie_page_stays_open_after_an_action(app):
    app.download_items, app.watch_later = AsyncMock(), Mock()
    app.watch_later.contains.return_value = False
    app.run_fzf = Mock(side_effect=[3, 4, 5, 8])
    details = {'title': 'Dune', 'url': 'u', 'servers': [TUBE]}
    assert asyncio.run(app.handle_movie(details)) == NavigationOutcome.BACK
    assert [call.kwargs for call in app.download_items.await_args_list] == [{}, {'pick_quality': True}]
    app.watch_later.add.assert_called_once()


def test_batch_download_uses_the_chosen_quality_for_every_episode(app):
    app._load_with_retry = AsyncMock(side_effect=[[TUBE], [QualityOption(720), QualityOption(480)]])
    app.run_fzf = Mock(side_effect=[1, 0])
    app._media_store, app._download_worker = Mock(), Mock()
    app._media_store.request.return_value = ('id', 'queued')
    app._worker_error = Mock(return_value='')
    app.config.download_quality = 'best'
    items = [{'url': 'a', 'episode_number': '1'}, {'url': 'b', 'episode_number': '2'}]
    with patch('cenima.download.check_download_tools'), patch('cenima.managers.detected_managers', return_value=['builtin']):
        asyncio.run(app.download_items(items, {'season_number': 1}, pick_quality=True))
    assert [call.args[0]['quality'] for call in app._media_store.request.call_args_list] == ['480p', '480p']
    assert app.config.download_quality == 'best'
