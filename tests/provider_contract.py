"""What every video provider must do. A provider's tests inherit this class and describe themselves.

The provider under test must not use the network: give it saved pages.
"""
from pathlib import Path
from unittest.mock import patch

import cenima.providers as providers
from cenima.library import MediaStore
from cenima.history import HistoryManager
from cenima.models import canonical_content_url, content_identity
from cenima.providers import Catalogue, Provider, StreamURL, prepare_stream, provider_id

FEATURES = {
    'latest': ('get_latest_episodes', 'get_latest_movies', 'get_episode_context'),
    'categories': ('get_category',), 'collections': ('get_collections', 'get_collection'), 'address': ('check_address',),
    'subtitles': ('included_subtitles',), 'discover': ('surprise',)}


class ProviderContract:
    kind = Provider        # The provider class
    film_url = ''          # A film, a series (None when there are none) and a page of someone else
    series_url = None
    foreign_url = 'https://other.example/movie/example/'
    query, no_match = 'example', 'zzz'

    def make(self):
        """A provider that answers from saved pages."""
        raise NotImplementedError

    def catalogue(self):
        catalogue = Catalogue()
        catalogue._started[self.kind.id] = self.make()
        return catalogue

    def use(self):
        """Register the provider for one test, whether or not the app already offers it."""
        others = tuple(item for item in providers.PROVIDERS if item is not self.kind)
        return patch.object(providers, 'PROVIDERS', others + (self.kind,))

    def test_it_is_described(self):
        assert issubclass(self.kind, Provider) and self.kind.name
        assert self.kind.id.isascii() and self.kind.id.isalnum() and self.kind.id.islower()
        assert self.kind.features <= set(FEATURES)
        provider = self.make()
        for feature in self.kind.features:
            assert all(callable(getattr(provider, operation)) for operation in FEATURES[feature])

    def test_only_its_own_pages_belong_to_it(self):
        with self.use():
            for url in filter(None, (self.film_url, self.series_url)):
                assert self.kind.owns(url) and provider_id(url) == self.kind.id
                saved = canonical_content_url(url)
                assert self.kind.owns(saved) and canonical_content_url(saved) == saved
            assert not self.kind.owns(self.foreign_url) and not self.kind.owns('')

    def test_search(self):
        page = self.make().search_page(self.query)
        assert page['results'] and isinstance(page['more'], bool)
        for item in page['results']:
            assert item['title'] and item['type'] in ('movie', 'series', 'anime') and self.kind.owns(item['url'])
        assert not self.make().search_page(self.no_match)['results']

    def test_film(self):
        with self.use():
            details = self.catalogue().get_show_details(self.film_url)
            assert details['title'] and details['type'] == 'movie' and self.kind.owns(details['url'])
            self.check_servers({'url': self.film_url})

    def test_series(self):
        if not self.series_url:
            return
        with self.use():
            details = self.catalogue().get_show_details(self.series_url)
            assert details['title'] and details['type'] in ('series', 'anime') and details['seasons']
            season = details['seasons'][0]
            assert isinstance(season['season_number'], int) and season['display_label'] and self.kind.owns(season['url'])
            episodes = self.catalogue().fetch_season_episodes(season)
            numbers = [float(item['episode_number']) for item in episodes if not item.get('is_special')]
            assert numbers and numbers == sorted(set(numbers)) and all(self.kind.owns(item['url']) for item in episodes)
            self.check_servers(episodes[-1])

    def check_servers(self, item):
        catalogue = self.catalogue()
        servers = catalogue.fetch_episode_servers(dict(item))
        assert servers
        for server in servers:
            assert server['name'] and server['provider'] == self.kind.id
            assert server.get('video_url') or server.get('embed_url')
            link = prepare_stream(server.get('video_url') or StreamURL('https://cdn.example/v.mp4'), server, catalogue.base_url)
            assert isinstance(link, StreamURL) and (
                Path(link).is_file() if self.kind.local else link.startswith(('http://', 'https://'))) and isinstance(link.use_proxy, bool)
            again = prepare_stream(link, server, catalogue.base_url)
            assert (str(again), again.referer, again.headers, again.use_proxy) == (
                str(link), link.referer, link.headers, link.use_proxy)

    def test_saved_items_name_it(self, tmp_path):
        with self.use():
            history = HistoryManager(tmp_path / 'history.json')
            history.update_progress('Example', time_pos=50, duration=100, show_url=self.film_url)
            saved = history.get_recent_history()[0]
            assert saved.provider == self.kind.id and saved.content_id == content_identity(self.film_url)
            store = MediaStore(tmp_path / 'media.sqlite3')
            store.enqueue({'catalog_url': self.film_url, 'download_title': 'Example'}, tmp_path)
            assert store.next_pending()['provider'] == self.kind.id
