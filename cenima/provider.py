"""Small provider contract with mirror fallback and health isolation."""

import threading
import time
from urllib.parse import urlsplit

from .config import MIRROR_DOMAINS
from .scraper import TopCinemaScraper

# Every provider already looks for the working address by itself, so a dead
# connection must not repeat that for each known mirror.
TIME_LIMIT = 25.0


class ProviderFallback:
    def __init__(self, mirrors=None):
        self.mirrors = list(mirrors or MIRROR_DOMAINS)
        self._providers = {}
        self._lock = threading.Lock()
        self._active = None
        self.failed = set()

    def __getattr__(self, operation):
        if operation.startswith('_'):
            raise AttributeError(operation)

        def delegated(*args, **kwargs):
            url = kwargs.pop('url', None)
            if args and isinstance(args[-1], dict):
                url = url or args[-1].get('url')
            return self.call(operation, *args, url=url, **kwargs)
        return delegated

    @property
    def base_url(self):
        """The address in use now; mirrors redirect to it."""
        provider = self._providers.get(self._active)
        if provider is not None:
            return provider.base_url
        return self.mirrors[0] if self.mirrors else ''

    def _provider(self, base):
        with self._lock:
            if base not in self._providers:
                self._providers[base] = TopCinemaScraper(base_url=base)
            return self._providers[base]

    def _bases(self, url=None):
        ordered = list(self.mirrors)
        if url:
            host = (urlsplit(url).hostname or '').lower()
            ordered.sort(key=lambda mirror: (urlsplit(mirror).hostname or '').lower() != host)
        if self._active in ordered:
            # The provider that answered last knows the current address.
            ordered.remove(self._active)
            ordered.insert(0, self._active)
        return ordered

    @staticmethod
    def _address(provider):
        address = getattr(provider, 'base_url', None)
        return address if isinstance(address, str) else id(provider)

    def call(self, operation, *args, url=None, **kwargs):
        last_error, reported = None, None
        asked = set()
        started = time.monotonic()
        for base in self._bases(url):
            if asked and time.monotonic() - started > TIME_LIMIT:
                break
            try:
                provider = self._provider(base)
                if self._address(provider) in asked:
                    continue
                asked.add(self._address(provider))
                provider.last_error = None
                result = getattr(provider, operation)(*args, **kwargs)
                asked.add(self._address(provider))
                self.failed.discard(base)
                self._active = base
                # An empty search is an answer, not a reason to ask every mirror.
                if result or operation in ('search', 'search_page'):
                    return result
                # Some lookups return nothing and only note why.
                note = getattr(provider, 'last_error', None)
                reported = note if isinstance(note, str) else reported
            except Exception as exc:
                last_error = exc
                self.failed.add(base)
        if last_error:
            raise last_error
        if reported:
            raise RuntimeError(reported)
        return None

    def search(self, query, **kwargs):
        return self.call('search', query, **kwargs)

    def check_address(self, candidate=None):
        """Verify the saved address, or adopt a given one. Returns it, or None if unreachable."""
        base = self._bases()[0]
        found = self._provider(base).check_address(candidate)
        if found:
            self._active = base
        return found

    def details(self, url):
        return self.call('get_show_details', url)

    def episodes(self, url):
        return self.call('get_seasons', url, url=url)

    def resolve(self, episode_or_server):
        url = episode_or_server.get('embed_url') if isinstance(episode_or_server, dict) else None
        provider = self._provider(self._bases(url)[0])
        return provider.vidtube_processor.extract(url) if url else None
