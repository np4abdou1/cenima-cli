"""Movie collections, watched marks and skipping intros."""
import asyncio
import shutil
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

import cenima.cli as cli_module
from cenima.intro import IntroSkipper, IntroStore, parse_span
from cenima.models import PlaybackOutcome
from cenima.mpv import run_mpv_monitored
from cenima.next_up import find_next
from cenima.picker import PickerAction
from cenima.scraper import TopCinemaScraper, collection_name
from test_guide import SITE, Site, answer, app, finish  # noqa: F401  (app is a fixture)

SHOW = SITE + '/suits'


# --- Collections ---

@pytest.mark.parametrize('title, name', [
    ('سلسلة افلام جومانجي Jumanji مترجمة', 'Jumanji'), ('سلسلة افلام الان تراني Now You See Me مترجمة', 'Now You See Me'),
    ('سلسلة افلام 28 Days Later مترجمة', '28 Days Later'), ('سلسلة افلام عربية', 'سلسلة افلام عربية')])
def test_collection_names_are_readable(title, name):
    assert collection_name(title) == name


def card(title, url, count=''):
    return (f'<div class="Small--Box"><a href="{SITE}{url}"><div class="number Collection"><span>{count}</span></div>'
            f'<h3 class="title">{title}</h3></a></div>')


def test_collection_pages_leave_out_suggestions_and_are_in_release_order():
    scraper = TopCinemaScraper(base_url=SITE, auto_discover=False)
    scraper._request = Mock(return_value=Mock(
        status_code=200, text=f'<div class="Posts--List">{card("سلسلة افلام Jumanji مترجمة", "/assemblies/j/", "3 فيلم")}</div>'))
    found = scraper.get_collections('/movies-collections/')['results'][0]
    assert (found['title'], found['count'], found['type']) == ('Jumanji', 3, 'collection')
    scraper._request = Mock(return_value=Mock(status_code=200, text=(
        '<div class="allseasonss"><div class="Blocks--List">' + card('فيلم B 2026', '/b/') + card('فيلم A 1995', '/a/')
        + '</div></div><div class="otherser"><div class="Blocks--List">' + card('فيلم Other 2020', '/o/') + '</div></div>')))
    assert [movie['title'] for movie in scraper.get_collection(found['url'])] == ['فيلم A 1995', 'فيلم B 2026']


def test_collection_opens_its_movies_and_shows_which_are_watched(app):
    app.history.set_watched([{'show_title': 'A', 'show_url': SITE + '/a/', 'content_type': 'movie'}])
    site = Mock()
    site.get_collections.return_value = {'results': [
        {'title': 'Jumanji', 'type': 'collection', 'url': 'c', 'count': 2}], 'next': None}
    site.get_collection.return_value = [{'title': n, 'type': 'movie', 'url': f'{SITE}/{n.lower()}/'} for n in 'AB']
    app.show_details_flow = AsyncMock()
    screens = answer(app, 'Jumanji', 'B', None, None)
    with patch.object(cli_module, 'scraper', site):
        assert asyncio.run(app.handle_command('/collections'))
    assert '2 movies' in screens[0].items[0]
    assert 'Watched' in screens[1].items[0] and 'Watched' not in screens[1].items[1]
    assert app.show_details_flow.await_args.args[0]['title'] == 'B'


# --- Watched marks ---

def season_of(app):
    season = Site().get_show_details('')['seasons'][0]
    app.current_show_title, app.current_show_url, app.current_season = 'Suits', SHOW, season
    app.current_episodes = Site().fetch_season_episodes(season)
    return season


def test_marking_and_unmarking_an_episode(app):
    season = season_of(app)
    finish(app, '1', position=300)
    app.mark_episodes(app.current_episodes[:1], season, True)
    assert 'Watched' in app._format_episode_label(app.current_episodes[0])
    assert app.history.get_recent_history()[0].time_pos == 300
    assert app._home_entries()[0][1]['episode_number'] == '2'
    app.mark_episodes(app.current_episodes[:1], season, False)
    assert app.history.get_recent_history() == [] and app._home_entries() == []


def test_a_whole_season_can_be_marked_and_the_next_season_follows(app):
    season = season_of(app)
    answer(app, 'Whole season: watched')
    app._choose_marks(app.current_episodes[0], season)
    assert all(app._is_watched(app._episode_entry(episode, season)) for episode in app.current_episodes)
    latest = app.history.get_recent_history()[0]
    assert latest.episode_number == '2'
    answer(app, 'Whole season: not watched')
    app._choose_marks(app.current_episodes[0], season)
    assert app.history.get_recent_history() == []


def open_seasons(app, *steps):
    """Walk through the season list; returns the labels shown each time."""
    season_of(app)
    pending, shown = list(steps), []

    def pick(items, label, **options):
        shown.append([label(item) for item in items])
        step = pending.pop(0) if pending else None
        if step is None:
            return None
        key, position = step
        return PickerAction(key, items[position], position) if key else items[position]
    app.run_fzf_objects = pick
    with patch.object(cli_module, 'scraper', Site()):
        asyncio.run(app.handle_series(Site().get_show_details('')))
    return shown


def test_w_marks_a_whole_season_from_the_season_list(app):
    finish(app, '1', position=300)
    shown = open_seasons(app, ('watched', 0))
    assert 'atched' not in shown[0][0]
    assert '✓ Watched' in shown[1][0] and 'atched' not in shown[1][1]
    assert [app.history.get_progress('Suits', 1, number, show_url=SHOW).time_pos for number in '12'] == [300, 0]
    assert find_next(Site(), app.history.get_recent_history()[0])['url'].endswith('/s2/e1')
    # Pressing it again asks first, and keeping is the default.
    answer(app, 'Keep')
    assert '✓ Watched' in open_seasons(app, ('watched', 0))[1][0]
    answer(app, 'Mark as not watched')
    assert 'atched' not in open_seasons(app, ('watched', 0))[1][0]
    assert app.history.get_recent_history() == []


def test_the_whole_series_can_be_marked_and_a_part_shows_its_count(app):
    finish(app, '1')
    shown = open_seasons(app, (None, 2))
    assert '1 watched' in shown[0][0]
    assert all('✓ Watched' in label for label in shown[1][:2])
    assert len(app.history.get_recent_history()) == 4
    latest = app.history.get_recent_history()[0]
    assert (latest.season_number, latest.episode_number) == (2, '2')


def test_nothing_is_marked_when_a_season_cannot_be_loaded(app):
    season_of(app)
    seasons = Site().get_show_details('')['seasons']
    app._load_with_retry = AsyncMock(side_effect=[Site().fetch_season_episodes(seasons[0]), None])
    asyncio.run(app.toggle_seasons(seasons))
    assert app.history.get_recent_history() == []


def test_w_toggles_the_highlighted_episode(app):
    episodes = Site().fetch_season_episodes({'url': 's'})
    season = season_of(app)
    app.run_fzf_objects = Mock(side_effect=lambda items, *a, **k: (
        PickerAction('watched', items[1], 1) if app.run_fzf_objects.call_count == 1 else None))
    with patch.object(cli_module, 'scraper', Site()):
        asyncio.run(app.handle_season_episodes(season))
    assert app._is_watched(app._episode_entry(episodes[1], season))
    assert app.run_fzf_objects.call_args.kwargs['initial_index'] == 1


def test_movie_page_marks_the_movie(app):
    app.current_show_title, app.current_show_url = 'Dune', SITE + '/dune/'
    screens = answer(app, 'Mark as watched', 'Mark as not watched', None)
    asyncio.run(app.handle_movie({'title': 'Dune', 'url': SITE + '/dune/', 'servers': []}))
    assert 'Watched' in screens[1].title and 'Watched' not in screens[2].title


# --- Intros ---

@pytest.mark.parametrize('text', ['45-90', '2:15-0:45', '0:10-9:00', '0:10-0:11', '0:99-2:00', ''])
def test_wrong_intro_times_are_refused(text):
    with pytest.raises(ValueError):
        parse_span(text)


def test_intro_is_marked_skipped_once_and_can_be_undone(tmp_path):
    store, player = IntroStore(tmp_path / 'intros.json'), Mock()
    assert parse_span('0:45-2:15') == (45, 135) and store.empty
    first = IntroSkipper(store, SHOW)
    first.message(player, ['cenima-intro', 'end', '50'])
    first.message(player, ['cenima-intro', 'start', '40.0'])
    assert store.empty
    first.message(player, ['cenima-intro', 'end', '100.0'])
    first.position(player, 50)  # Not while it is being marked.
    assert not any('set_property' in call.args[0] for call in player.command.call_args_list)

    def jumps(skipper, *steps):
        player.reset_mock()
        for step in steps:
            step(skipper)
        return [call.args[0][2] for call in player.command.call_args_list if call.args[0][0] == 'set_property']

    def at(seconds):
        return lambda skipper: skipper.position(player, seconds)

    def f5(seconds):
        return lambda skipper: skipper.message(player, ['cenima-intro', 'skip', str(seconds)])
    mirror = 'https://topcinema.cam/suits'  # The same show after the site moved.
    assert jumps(IntroSkipper(store, mirror), at(10), at(41), at(60)) == [100]
    assert jumps(IntroSkipper(store, SHOW), at(41), f5(102), at(45)) == [100, 41]
    assert jumps(IntroSkipper(store, SHOW, automatic=False), at(41), f5(200)) == [260]
    store.save(SHOW, 40, 100, 'key')
    assert jumps(IntroSkipper(store, SHOW), at(41)) == []
    assert jumps(IntroSkipper(store, SITE + '/other'), at(41), f5(10)) == [95]


def test_damaged_intro_file_is_ignored(tmp_path):
    path = tmp_path / 'intros.json'
    for text in ('{broken', '[]', '{"topcinema:/suits": 5}', '{"topcinema:/suits": {"start": 9, "end": 1}}'):
        path.write_text(text)
        assert IntroStore(path).get(SHOW) is None


def test_intro_menu(app):
    season_of(app)
    app.ask_text = Mock(side_effect=['nonsense', '0:45-2:15'])
    screens = answer(app, 'Type', 'Back', 'Type', 'Only when', 'Forget', 'Back')
    asyncio.run(app.edit_intro())
    assert screens[1].title == 'The intro was not saved'
    assert '0:45 to 2:15 · automatically' in screens[3].subtitle and 'only when' in screens[4].subtitle
    assert app.intros.get(SHOW) is None


def test_only_episodes_get_an_intro_and_the_setting_is_respected(app):
    season_of(app)
    app.save_setting('skip_intro', False)
    state = SimpleNamespace(time_pos=None, duration=None)
    with patch.object(cli_module, 'run_mpv_monitored', return_value=(0, state)) as player:
        assert app.play_video('u', season_num=1, ep_num='1') == PlaybackOutcome.FINISHED
        assert player.call_args.kwargs['companion'].automatic is False
        app.play_video('u')
        assert player.call_args.kwargs['companion'] is None


@pytest.mark.skipif(not (shutil.which('mpv') and shutil.which('ffmpeg')), reason='Requires mpv and ffmpeg')
def test_real_player_marks_with_keys_and_skips_the_next_time(tmp_path):
    video = tmp_path / 'episode.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=black:s=64x64:r=5', '-t', '60',
                    '-g', '5', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True, timeout=20)
    store = IntroStore(tmp_path / 'intros.json')
    quiet = ['--no-config', '--vo=null', '--ao=null', '--really-quiet']

    class Keys(IntroSkipper):
        """Presses the real keys, then closes the player."""
        step = 0
        seen = 0

        def position(self, player, seconds):
            super().position(player, seconds)
            self.seen = max(self.seen, seconds)
            actions = ([['keypress', 'F6'], ['set_property', 'time-pos', 40], ['keypress', 'F7'], ['quit']]
                       if self.marking else [None, None, None, ['quit']])
            if self.step < len(actions):
                if actions[self.step]:
                    player.command(actions[self.step])
                self.step += 1
    first = Keys(store, SHOW)
    first.marking = True
    run_mpv_monitored(str(video), local_file=True, extra_args=quiet, companion=first)
    saved = store.get(SHOW)
    assert saved and saved['start'] < 5 and saved['end'] >= 39

    second = Keys(store, SHOW)
    second.marking = False
    # Start the check inside the marked part, whatever the exact moment of the key press was.
    second.intro = {**saved, 'start': 0}
    started = time.monotonic()
    run_mpv_monitored(str(video), local_file=True, extra_args=quiet, companion=second)
    assert second.seen >= saved['end'] - 1 and time.monotonic() - started < 20
