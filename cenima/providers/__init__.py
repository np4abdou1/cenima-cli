"""The providers of films and series, and the one place that decides which of them to ask."""
import threading

from .archive import Archive
from .base import Provider, ProviderProblem, StreamURL
from .folders import Folders
from .topcinema import TopCinema

# The first one is the default: items saved before providers existed all came from it.
PROVIDERS = (TopCinema, Archive, Folders)
DEFAULT = TopCinema.id
# These get an item or its address first, so its own provider must answer.
BY_ITEM = frozenset(('get_show_details', 'fetch_season_episodes', 'fetch_episode_servers',
                     'get_episode_context', 'get_collection', 'included_subtitles'))

# These belong to the one the user chose. Everything else, such as the site address, is about the default one.
BY_CHOICE = frozenset(('search_page', 'get_category', 'get_collections', 'get_latest_episodes', 'get_latest_movies',
                       'surprise'))


class UnknownProvider(LookupError):
    """An item saved by another version of the app."""

    def __init__(self, identity):
        super().__init__(f'This version of cenima-cli cannot open items from "{identity}"')


def provider_class(identity=None):
    for provider in PROVIDERS:
        if provider.id == (identity or DEFAULT):
            return provider
    raise UnknownProvider(identity)


def provider_id(url):
    """The provider a page address belongs to."""
    return next((provider.id for provider in PROVIDERS if url and provider.owns(str(url))), DEFAULT)


def provider_of(item):
    """The provider class of a page address, or of an item that has one."""
    if isinstance(item, dict):
        return provider_class(item.get('provider') or provider_id(item.get('url')))
    return provider_class(provider_id(item))


def item_title(item):
    """The clean name of a search result or page."""
    return provider_of(item).clean_title(item.get('title'))


def prepare_stream(url, server, base_url=''):
    """The link of one server, complete for the player and the downloader."""
    return provider_class((server or {}).get('provider')).prepare(url, server or {}, base_url)


class Catalogue:
    """Used like a provider: sends each operation to the provider that owns the item, or to the chosen one."""

    def __init__(self, background=False):
        self.chosen = lambda: DEFAULT
        self._background = background
        self._started = {}
        self._lock = threading.Lock()

    @property
    def base_url(self):
        """Empty until the first request: drawing the interface must not start a provider."""
        provider = self._started.get(DEFAULT)
        return provider.base_url if provider is not None else ''

    def provider(self, identity=None):
        wanted = provider_class(identity)
        with self._lock:
            if wanted.id not in self._started:
                self._started[wanted.id] = wanted.background() if self._background else wanted()
            return self._started[wanted.id]

    def _owner(self, operation, args):
        if operation in BY_CHOICE:
            return self.chosen()
        if operation not in BY_ITEM or not args:
            return DEFAULT
        item = args[0]
        if isinstance(item, dict):
            return item.get('provider') or provider_id(item.get('url'))
        return provider_id(item)

    def __getattr__(self, operation):
        if operation.startswith('_'):
            raise AttributeError(operation)

        def routed(*args, **kwargs):
            owner = self._owner(operation, args)
            result = getattr(self.provider(owner), operation)(*args, **kwargs)
            if operation == 'fetch_episode_servers':
                for server in result or ():
                    server.setdefault('provider', owner)
            return result
        return routed


__all__ = ['BY_ITEM', 'Catalogue', 'DEFAULT', 'PROVIDERS', 'Provider', 'ProviderProblem', 'StreamURL',
           'UnknownProvider', 'item_title', 'prepare_stream', 'provider_of', 'provider_class', 'provider_id']
