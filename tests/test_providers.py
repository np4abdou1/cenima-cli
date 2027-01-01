"""The provider registry, TopCinema behind it, and data saved before providers existed."""
import asyncio
import json
import sqlite3
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import cenima.api as api
import cenima.providers as providers
from cenima.errors import explain
from cenima.history import HistoryManager
from cenima.library import MediaStore
from cenima.models import content_identity
from cenima.providers import Catalogue, Provider, StreamURL, UnknownProvider, prepare_stream, provider_id
from cenima.providers.hosts import BROWSER, VIDTUBE_PAGE
from cenima.providers.topcinema import TopCinema
from cenima.scraper import TopCinemaScraper
from cenima.watch_later import WatchLaterStore
from provider_contract import ProviderContract

SITE = 'https://topcinema.top'
FIXTURES = Path(__file__).parent / 'fixtures'
FILM, SERIES = SITE + '/movie/example/', SITE + '/series/example/'
SERVERS = ('<h1>Example</h1><a class="downloadsLink" href="https://vidtube.one/embed-abc.html"><span>VideoTube</span><p>1080p</p></a>'
           '<a class="downloadsLink" href="https://updown.cam/abc"><span>UpDown</span><p>720p</p></a>')


def saved_page(method, url, **options):
    path = url.replace(SITE, '')
    name = ('search.html' if 'example' in str(options.get('data', '')) else None) if method == 'POST' else (
        'seasons_boxes.html' if path == '/series/example/' else 'episodes.html' if 'season-1' in path and 'episode' not in path
        else SERVERS if '/movie/' in path or 'episode' in path else None)
    text = '<html></html>' if name is None else name if name is SERVERS else (FIXTURES / name).read_text(encoding='utf-8')
    return Mock(status_code=200, url=url, text=text.replace('https://catalog.test', SITE))


class TestTopCinema(ProviderContract):
    kind, film_url, series_url = TopCinema, FILM, SERIES

    def make(self):
        scraper = TopCinemaScraper(base_url=SITE, auto_discover=False)
        scraper._request = saved_page
        scraper.session = Mock(headers={}, get=lambda url, **o: saved_page('GET', url, **o),
                               post=lambda url, **o: saved_page('POST', url, **o))
        provider = TopCinema([SITE])
        provider._providers = {SITE: scraper}
        return provider


class Archive(Provider):
    """A made-up second provider: direct files, nothing to resolve."""
    id, name = 'archive', 'Archive'

    @classmethod
    def owns(cls, url):
        return str(url).startswith(('archive:', 'https://archive.example/'))

    def get_show_details(self, url):
        return {'title': 'Old film', 'url': url}

    def fetch_episode_servers(self, item):
        return [{'name': 'File', 'video_url': 'https://archive.example/updown-vidtube.mp4'}]


@pytest.fixture
def two():
    with patch.object(providers, 'PROVIDERS', (TopCinema, Archive)):
        yield


def test_each_item_goes_to_its_own_provider(two):
    catalogue, site = Catalogue(), Mock(base_url=SITE)
    catalogue._started['topcinema'] = site
    page = 'https://archive.example/details/film'
    assert catalogue.get_show_details(page)['title'] == 'Old film'
    server = catalogue.fetch_episode_servers({'url': page})[0]
    assert catalogue.fetch_episode_servers({'url': 'saved', 'provider': 'archive'})
    site.get_show_details.assert_not_called()
    catalogue.get_show_details(FILM)
    catalogue.search_page('x', quick=True)
    site.get_show_details.assert_called_once_with(FILM)
    site.search_page.assert_called_once_with('x', quick=True)
    # The rules for the hosts of one site must not touch the links of another provider.
    link = prepare_stream(server['video_url'], server, SITE)
    assert (link.referer, link.headers, link.use_proxy) == ('', {}, False)


def test_nothing_starts_before_it_is_needed():
    with patch.object(TopCinema, '__init__', side_effect=AssertionError), patch.object(TopCinema, 'background') as background:
        assert Catalogue().base_url == '' and Catalogue(background=True).base_url == ''
        background.assert_not_called()
        quiet = Catalogue(background=True)
        quiet.get_show_details(FILM), quiet.get_show_details(SERIES)
        background.assert_called_once_with()


def test_an_item_of_an_unknown_provider_is_explained():
    with pytest.raises(UnknownProvider) as error:
        Catalogue().fetch_episode_servers({'url': 'x', 'provider': 'future'})
    what, advice = explain(error.value)
    assert 'future' in what and '/update' in advice
    assert provider_id('https://unknown.test/x') == provider_id(None) == 'topcinema'


@pytest.mark.parametrize('url, server, referer, proxy, named', [
    ('https://x.cdn-video.xyz/v.mp4', {}, VIDTUBE_PAGE, True, True),
    ('https://x.gamescdn.online/v.mp4', {'embed_url': 'https://other.test/e'}, 'https://updown.cam/', False, True),
    ('https://uqload.net/v.mp4', {}, 'https://uqload.net/', False, True),
    ('https://cdn.test/v.mp4', {'embed_url': 'https://host.test/e'}, 'https://host.test/e', False, False),
    ('https://cdn.test/v.mp4', {}, SITE, False, False),
    (StreamURL('https://x.vidtube.one/v.mp4', 'https://wrong.test/', {'user-agent': 'Own'}, 720), {}, VIDTUBE_PAGE, True, False),
    (StreamURL('https://cdn.test/v.mp4', 'https://right.test/', {'X-Key': '1'}), {}, 'https://right.test/', False, False)])
def test_a_link_is_complete_before_it_reaches_the_player(url, server, referer, proxy, named):
    link = prepare_stream(url, server, SITE)
    assert (link.referer, link.use_proxy, link.headers.get('User-Agent') == BROWSER) == (referer, proxy, named)
    assert link.height == getattr(url, 'height', None)
    assert set(getattr(url, 'headers', {})) <= set(link.headers)


def test_the_local_api_only_opens_pages_of_a_provider():
    page = {'title': 'Example', 'url': FILM, 'type': 'movie'}
    server = {'name': 'UpDown', 'server_number': 0, 'embed_url': 'https://updown.cam/a',
              'video_url': StreamURL('https://x.cdn-video.xyz/v.mp4', '', {'User-Agent': 'UA'})}
    site = Mock(base_url=SITE)
    site.get_show_details.return_value, site.fetch_episode_servers.return_value = page, [server]
    fastapi = pytest.importorskip('fastapi')
    with patch.object(api._catalogue, '_started', {'topcinema': site}), patch('socket.getaddrinfo', return_value=[]):
        assert asyncio.run(api.health_check()) == {'status': 'ok', 'domain': SITE}
        assert asyncio.run(api.get_show_details(url=FILM)).title == 'Example'
        with pytest.raises(fastapi.HTTPException) as refused:
            asyncio.run(api.get_show_details(url='https://other.example/x'))
        assert refused.value.status_code == 400
        found = asyncio.run(api.resolve_stream(url=FILM)).model_dump()
    assert found['headers'] == {'Referer': VIDTUBE_PAGE, 'User-Agent': 'UA'}
    assert found['mpv_arguments'] == ['mpv', f'--referrer={VIDTUBE_PAGE}', '--user-agent=UA', server['video_url']]


# --- Data saved by the current version ---

def test_old_history_gets_a_provider_and_a_backup(tmp_path):
    path, identity = tmp_path / 'history.json', content_identity(FILM)
    path.write_text(json.dumps({
        identity: {'content_id': identity, 'show_title': 'Example', 'show_url': FILM, 'time_pos': 40.0, 'duration': 100.0,
                   'progress_pct': 40.0, 'status': 'in_progress', 'last_watched': 5.0},
        'no page::movie': {'show_title': 'No page', 'last_watched': 1.0}, 'damaged': 'x'}), encoding='utf-8')
    before = path.read_bytes()
    (tmp_path / 'history.json.legacy.bak').write_bytes(b'older')
    items = HistoryManager(path).get_recent_history()
    assert [(item.show_title, item.provider, item.time_pos) for item in items] == [
        ('Example', 'topcinema', 40.0), ('No page', 'topcinema', 0.0)]
    backup = tmp_path / 'history.json.before-providers.bak'
    assert backup.read_bytes() == before and (tmp_path / 'history.json.legacy.bak').read_bytes() == b'older'
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved[identity]['provider'] == 'topcinema' and saved['damaged'] == 'x'
    stamp = path.stat().st_mtime_ns
    HistoryManager(path)
    assert path.stat().st_mtime_ns == stamp and backup.read_bytes() == before  # Only once.


def test_old_watch_later_is_backed_up_at_the_first_change(tmp_path):
    path = tmp_path / 'watch_later.json'
    item = {'title': 'Example', 'show_url': FILM, 'content_type': 'movie'}
    path.write_text(json.dumps({WatchLaterStore.identity(item): item}), encoding='utf-8')
    before, backup = path.read_bytes(), tmp_path / 'watch_later.json.before-providers.bak'
    store = WatchLaterStore(path)
    assert store.list()[0]['provider'] == 'topcinema' and store.contains(item) and path.read_bytes() == before
    store.add({'title': 'Two', 'url': SERIES, 'content_type': 'series'})
    assert backup.read_bytes() == before
    assert {value['provider'] for value in WatchLaterStore(path).list()} == {'topcinema'}


def test_old_queue_and_library_open_unchanged_apart_from_the_provider(tmp_path):
    path = tmp_path / 'media.sqlite3'
    db = sqlite3.connect(str(path))
    db.executescript('''
        CREATE TABLE jobs (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL, status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
            progress TEXT NOT NULL DEFAULT '', recover INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE media (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL,
            path TEXT NOT NULL, bytes INTEGER NOT NULL, updated REAL NOT NULL);
        PRAGMA user_version=2;''')
    film = tmp_path / 'Example.mp4'
    film.write_bytes(b'media')
    data = json.dumps({'catalog_url': FILM, 'show_url': FILM, 'download_title': 'Example', 'quality': '720p'})
    # The queue was tidied, so only the library still knows this file.
    db.execute('INSERT INTO media VALUES (?,?,?,?,?,?)', ('a', data, str(tmp_path), str(film), 5, 1))
    db.commit()
    db.close()
    store = MediaStore(path)
    row = store.media()[0]
    assert row['available'] and (row['id'], row['quality'], row['provider']) == ('a', '720p', 'topcinema')
    assert store.request({'catalog_url': FILM, 'download_title': 'Example'}, tmp_path) == ('a', 'available')
    backup = sqlite3.connect(str(tmp_path / 'media.before-v3.sqlite3'))
    assert backup.execute('SELECT metadata FROM media').fetchone()[0] == data
    assert backup.execute('PRAGMA user_version').fetchone()[0] == 2
    backup.close()
