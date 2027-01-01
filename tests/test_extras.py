"""The backup subtitle service, subtitles without adverts, and intros of anime found online."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import cenima.anime as anime
from cenima.anime import AnimeIntros, locate, shorten
from cenima.identity import TitleIds
from cenima.intro import IntroSkipper, IntroStore
from cenima.providers import provider_class
from cenima.subtitles import online
from cenima.subtitles.adverts import without_adverts
from cenima.subtitles.finder import Video
from test_subtitles import app  # noqa: F401

LINE = '{}\n00:00:{:02d},000 --> 00:00:{:02d},900\n{}'


def srt(*texts):
    return '\n\n'.join(LINE.format(number, number, number, text) for number, text in enumerate(texts, 1)) + '\n'


# --- Backup ---

MAIN_ROW = {'id': '77', 'url': 'https://subs5.strem.io/en/77', 'lang': 'eng', 'movieReleaseName': 'A'}
BACK_ROW = {'id': 'v3+|77|A', 'sub_id': 77, 'lang': 'por', 'lang_code': 'pt-br', 'title': 'Dune.BluRay',
            'url': online.BACKUP + 'sub.vtt/?lang_code=pt-br&sub_id=77'}


@pytest.mark.parametrize('main', [ConnectionError('down'), {'subtitles': []}])
def test_the_backup_answers_when_the_first_service_does_not(tmp_path, main):
    with patch.object(online, 'cached_json', side_effect=[main, {'subtitles': [BACK_ROW]}]) as ask:
        found = online.search('tt1', (1, 2), tmp_path)
    assert [(file.id, file.language, file.release) for file in found] == [('77', 'pt', 'Dune.BluRay')]
    address = ask.call_args.args[0]
    assert address.startswith(online.BACKUP) and address.endswith('/series/tt1:1:2.json') and 'pt-br%7Cpt-pt' in address


def test_the_backup_is_not_asked_without_need_and_a_failure_of_both_is_reported(tmp_path):
    with patch.object(online, 'cached_json', return_value={'subtitles': [MAIN_ROW]}) as ask:
        assert len(online.search('tt1', None, tmp_path)) == 1 and ask.call_count == 1
    with patch.object(online, 'cached_json', side_effect=[{'subtitles': []}, ConnectionError('down')]):
        assert online.search('tt1', None, tmp_path) == []
    with patch.object(online, 'cached_json', side_effect=ConnectionError('down')), pytest.raises(ConnectionError):
        online.search('tt1', None, tmp_path)


def test_a_file_the_first_service_cannot_send_comes_from_the_backup(tmp_path):
    file = online.SubtitleFile('77', MAIN_ROW['url'], 'en')
    with patch.object(online, 'fetch', side_effect=[ConnectionError('down'), srt('Hello').encode()]) as ask:
        assert 'Hello' in online.download(file, tmp_path).read_text(encoding='utf-8')
    assert ask.call_args.args[0] == online.BACKUP + 'sub.vtt/?lang_code=en&sub_id=77'
    assert not online.usable_url('https://opensubtitles.stremio.homes.evil.test/sub.vtt/?x')


# --- Adverts ---

def test_adverts_go_and_dialogue_stays():
    film = [f'Line {number}' for number in range(20)]
    text = srt('Advertise your product or brand here\ncontact www\u200e.OpenSubtitles\u200e.org today',
               '<i>Synced by Ana</i>\n<font color="#fff">www.addic7ed.com</font>', *film,
               'We help VIP clients.', 'The trick is to synchronize a kick.', 'Write to www.acme.com now',
               'www.acme.com', *film, '- www.xvidfilm.com\n- Rachel, run!', 'Follow us on:\nwww.facebook.com/x')
    left = without_adverts(text, 'srt')
    for gone in ('Advertise', 'OpenSubtitles', 'addic7ed', 'xvidfilm', 'Follow us', 'facebook'):
        assert gone not in left
    for kept in ('Synced by Ana', 'VIP clients', 'synchronize', 'Write to www.acme.com now', '\nwww.acme.com', 'Rachel, run!'):
        assert kept in left
    assert without_adverts(left, 'srt') == left


def test_a_file_without_adverts_is_not_touched():
    text = srt('Hello', '', 'Bye').replace('\n', '\r\n')
    assert without_adverts(text, 'srt') == text
    only = srt('www.addic7ed.com')
    assert without_adverts(only, 'srt') == only


def test_adverts_in_other_formats():
    vtt = ('WEBVTT\n\nheader\n00:00:01.000 --> 00:00:06.000\n&gt;&gt;OpenSubtitles v3+ v0.0.4&lt;&lt;\n\n'
           'WEBVTT\n\n00:00:07.000 --> 00:00:08.000\nHello\n')
    assert without_adverts(vtt, 'vtt') == 'WEBVTT\n\n00:00:07.000 --> 00:00:08.000\nHello\n'
    row = 'Dialogue: 0,0:00:0{}.00,0:00:02.00,Default,,0,0,0,,{}'
    ass = '\n'.join(['[Script Info]', '[Events]', row.format(1, 'www.addic7ed.com'), row.format(2, r'Hi, you\NSubs: www.subdl.com')])
    assert without_adverts(ass, 'ass').split('\n')[2:] == [row.format(2, 'Hi, you')]


def test_downloaded_subtitles_are_cleaned_but_the_users_own_file_is_not(tmp_path):
    body = srt('www.addic7ed.com', 'Hello')
    with patch.object(online, 'fetch', return_value=body.encode()):
        assert 'addic7ed' not in online.download(online.SubtitleFile('1', MAIN_ROW['url'], 'en'), tmp_path).read_text()
    mine = tmp_path / 'mine.srt'
    mine.write_text(body)
    assert 'addic7ed' in online.local_copy(mine, 'en', tmp_path).read_text()


# --- Anime ---

def entry(mal, season, before=0, kind='TV', imdb='tt1111111', kitsu=None):
    return {'type': kind, 'mal_id': mal, 'imdb_id': [imdb] if imdb else None, 'kitsu_id': kitsu or mal * 10,
            **({'season': {'tvdb': season}} if season is not None else {}), 'episode_offset': {'tvdb': before} if before else None}


TITAN = [entry(1, 1), entry(2, 2), entry(3, 3), entry(4, 3, 12), entry(9, 0, kind='OVA')]


def test_seasons_halves_and_long_shows_are_counted():
    rows = shorten(TITAN)['imdb']['tt1111111']
    assert [locate(rows, 1, 5), locate(rows, 3, 12), locate(rows, 3, 13), locate(rows, 4, 1)] == [(1, 5), (3, 12), (4, 1), None]
    long = shorten([entry(21, None)])['imdb']['tt1111111']
    assert locate(long, 2, 3, 64) == (21, 64) and locate(long, 2, 3) is None
    unclear = shorten([entry(5, 1), entry(6, 1)])['imdb']['tt1111111']
    assert locate(unclear, 1, 1) is None


def about(number, name, began='2023-09-29', kind='TV', count=28):
    return {'id': str(number), 'attributes': {'canonicalTitle': name, 'titles': {}, 'subtype': kind, 'startDate': began,
                                              'episodeCount': count}}


@pytest.fixture
def place(tmp_path, monkeypatch):
    def run(entries, kitsu, title, season, episode, year=2026, seasons=(1,), imdb=None, code=None, **more):
        monkeypatch.setattr(AnimeIntros, '_list', lambda self: shorten(entries))
        monkeypatch.setattr(anime, 'cached_json', lambda url, folder: {'data': kitsu})
        ids = TitleIds(tmp_path / 'ids.json')
        finder = SimpleNamespace(ids=ids, complete=None, identify=lambda video: (imdb, []), episode=lambda video, number: code,
                                 titles=SimpleNamespace(meta=lambda number, series: {'videos': []}))
        video = Video('page', 'item', title, year, True, season, episode=str(episode), seasons=seasons, **more)
        return AnimeIntros(tmp_path).place(video, finder)
    return run


def test_japanese_names_lead_to_the_right_anime(place):
    frieren = [about(10, 'Sousou no Frieren'), about(20, 'Sousou no Frieren 2nd Season')]
    shows = [entry(1, 1), entry(2, 2)]
    assert place(shows, frieren, 'Sousou no Frieren', 2, 3, seasons=(1, 2)) == (2, 3)
    assert place(shows, frieren, 'Sousou no Frieren', 1, 3, seasons=(1, 2)) == (1, 3)
    assert place(shows, frieren, 'Frieren something else', 1, 3) is None


def test_a_later_part_with_its_own_name_never_gets_the_times_of_the_first_season(place):
    bleach = [entry(269, None), entry(500, 17)]
    found = [about(5000, 'BLEACH: Sennen Kessen-hen', '2022-10-10', count=13)]
    assert place(bleach, found, 'Bleach: Sennen Kessen-hen', 1, 2, year=2023) == (500, 2)
    assert place(bleach, found, 'Bleach: Sennen Kessen-hen', 1, 14, year=2023) is None


def test_a_new_show_with_an_old_name_is_not_the_old_one(place):
    old = [about(10, 'Keroro Gunsou', '2004-04-03')]
    assert place([entry(1, 1)], old, 'Keroro Gunsou', 1, 3) is None
    assert place([entry(1, 1)], old, 'Keroro Gunsou', 1, 3, year=2004) == (1, 3)
    twice = [about(10, 'X'), about(20, 'X')]
    assert place([entry(1, 1), entry(2, 1)], twice, 'X', 1, 3, year=2023) is None


def test_extras_and_unknown_numbers_are_left_alone(place):
    found = [about(10, 'X', '2026-01-01')]
    assert place([entry(1, 1)], found, 'X', 1, '7.5') is None
    assert place([entry(1, 1)], found, 'X', 1, 3, special=True) is None
    assert place(TITAN, [], 'Attack', 3, 14, imdb='tt1111111', code=(3, 14)) == (4, 2)


def test_times_are_checked(tmp_path):
    def answer(start, end, kind='op'):
        return {'results': [{'interval': {'startTime': start, 'endTime': end}, 'skipType': kind}]}
    for given, wanted in ((answer(60, 150), (60.0, 150.0)), (answer(60, 61), None), (answer(0, 900), None),
                          (answer(1390, 1480), None), (answer(60, 150, 'mixed-op'), None), ({}, None)):
        with patch.object(anime, 'cached_json', return_value=given) as ask:
            assert AnimeIntros(tmp_path).times(1, 2, 1470.4) == wanted
        assert ask.call_args.args[0].endswith('/1/2?types=op&episodeLength=1470')
    with patch.object(anime, 'cached_json', side_effect=ConnectionError('HTTP 404')):
        assert AnimeIntros(tmp_path).times(1, 2, 1470) is None


def test_the_list_is_kept_for_a_week_and_an_old_one_is_better_than_none(tmp_path):
    with patch.object(anime, 'fetch', return_value=json.dumps(TITAN).encode()) as ask:
        assert AnimeIntros(tmp_path)._list() == AnimeIntros(tmp_path)._list() and ask.call_count == 1
    import os
    path = tmp_path / 'anime-numbers.json'
    os.utime(path, (time.time() - 9e5,) * 2)
    with patch.object(anime, 'fetch', side_effect=ConnectionError):
        assert AnimeIntros(tmp_path)._list()['imdb']


def play(store, find, *positions, **options):
    skipper, player = IntroSkipper(store, 'https://topcinema.top/x/', find=find, **options), Mock()
    player.get_property.return_value = 1400
    for seconds in positions:
        skipper.position(player, seconds)
        time.sleep(0.05)
    return [call.args[0][2] for call in player.command.call_args_list if call.args[0][:2] == ['set_property', 'time-pos']]


def test_a_found_intro_is_skipped_once_and_a_marked_one_wins(tmp_path):
    store, find = IntroStore(tmp_path / 'intros.json'), Mock(return_value=(60.0, 150.0))
    assert play(store, find, 1, 61, 150, 62) == [150.0] and find.call_count == 1
    assert play(store, Mock(return_value=None), 1, 61) == [] and play(store, find, 1, 61, automatic=False) == []
    find.reset_mock()
    store.save('https://topcinema.top/x/', 10, 40)
    assert play(store, find, 1, 11) == [40.0] and not find.called
    assert store.get('https://topcinema.top/x/')['start'] == 10


def test_an_error_is_tried_again_and_never_stops_the_video(tmp_path):
    with patch.object(IntroSkipper, 'pauses', (0,)):
        assert play(IntroStore(tmp_path / 'i.json'), Mock(side_effect=[OSError, (60.0, 150.0)]), 1, 61) == [150.0]
        assert play(IntroStore(tmp_path / 'i.json'), Mock(side_effect=OSError), 1, 61) == []


def test_the_question_is_asked_once_and_only_for_anime(app):  # noqa: F811
    app.current_details = {'title': 'مسلسل Dark', 'type': 'series'}
    app.run_fzf = Mock(return_value=0)
    app._ask_anime_intros()
    assert not app.run_fzf.called and app.intro_finder(1, '1') is None
    app.current_details = {'title': 'انمي Frieren', 'type': 'anime'}
    assert app.intro_finder(1, '1') is None  # Nothing is sent before the user agreed.
    app._ask_anime_intros()
    app._ask_anime_intros()
    assert app.run_fzf.call_count == 1 and app.config.anime_intros and app.intro_finder(1, '1')
    app.config.skip_intro = False
    assert app.intro_finder(1, '1') is None
    assert provider_class('archive').is_anime({}, '') is False and provider_class('folders').is_anime({}, '') is None


def test_a_wrong_title_can_be_corrected_from_the_intro_page(app):  # noqa: F811
    app.current_details, app.config.anime_intros = {'type': 'anime', 'title': 'انمي X'}, True

    async def yes(*args):
        asked.append(args[0].episode)
        return 'tt1'
    asked, app._confirm_title, app._confirm_episode = [], yes, yes
    picks = iter(('Wrong title', 'Back'))
    app.run_fzf = lambda rows, **options: (lambda text: next(i for i, row in enumerate(rows) if text in row))(next(picks))
    asyncio.run(app.edit_intro(1, '4', {'url': 'x'}))
    assert asked == ['4', '4']
