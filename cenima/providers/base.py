"""What every video provider offers to the rest of the app."""


class StreamURL(str):
    """A link with everything the player and the downloader must send with it."""
    referer: str = ""
    headers: dict = {}
    height = None  # Quality that was actually selected, when the server states it.
    use_proxy = False  # The host refuses ordinary players, so a local proxy makes the requests.

    def __new__(cls, content: str, referer: str = "", headers: dict = None, height: int = None, use_proxy: bool = False):
        obj = super().__new__(cls, content)
        obj.referer = referer or ""
        obj.headers = headers or {}
        obj.height = height
        obj.use_proxy = use_proxy
        return obj


class ProviderProblem(Exception):
    """A provider's own words for the user: what happened, and what to do."""

    def __init__(self, what, advice=''):
        super().__init__(what)
        self.advice = advice


class Provider:
    """Base of all providers. tests/provider_contract.py checks what is written here.

    Every provider has these operations. They may use the network, and raise when it fails:

    - ``search_page(query, page=1, content_type=None, quick=False)`` -> ``{'results': [..], 'more': bool}``
    - ``get_show_details(url)`` -> title, type, year, seasons or servers; None when there is no such page
    - ``fetch_season_episodes(season)`` -> episodes in order, each with ``url`` and ``episode_number``
    - ``fetch_episode_servers(item)`` -> servers of a film or episode, each with a ``name`` and either a
      ready ``video_url`` or an ``embed_url`` to resolve

    Others belong to a feature: ``latest`` (get_latest_episodes, get_latest_movies, get_episode_context),
    ``categories`` (get_category), ``collections`` (get_collections, get_collection) and
    ``address`` (check_address). ``categories`` is also a list of (name, address), shown by /browse.
    ``discover`` (surprise) has lists of its best titles; ``popular``, ``best`` and ``decades`` are their
    addresses for get_category.
    ``subtitles`` (included_subtitles(url)) are files that belong to the video.
    """

    id = ''                  # Saved with history and downloads, so it must never change
    name = ''                # Shown to the user
    about = ''               # One line for the list where the user chooses a provider
    features = frozenset()
    base_url = ''
    picture_language = ''    # Most of its videos have text in this language in the picture
    extra_subtitles = True   # False: its videos are watched as they are, and nothing about subtitles is offered
    anime = True             # False: it has none, so nothing about anime is offered
    local = False            # Its videos are files on this computer: nothing to download, no web page

    @classmethod
    def background(cls):
        """One with its own connections, for a thread that runs beside the screens."""
        return cls()

    @classmethod
    def owns(cls, url):
        """Whether this page address, as shown or as saved, belongs to the provider."""
        raise NotImplementedError

    @classmethod
    def accepts_host(cls, host):
        """Whether the local API may open pages on this host."""
        return False

    @staticmethod
    def clean_title(title):
        """The name alone, for the screens and for comparing with a search."""
        return str(title or '')

    @staticmethod
    def film_name(title):
        """Like clean_title, but keeps words such as "Part 2" that are part of a film's name."""
        return str(title or '')

    @staticmethod
    def burned_language(title, url=''):
        """Language of the text inside the picture: '' for none, None when it is not known."""
        return ''

    @classmethod
    def drawn(cls, url):
        """Language that needs no subtitles here, because it is usually in the picture already."""
        return cls.picture_language

    @staticmethod
    def is_anime(details, url=''):
        """True, False, or None when the provider does not say."""
        return None

    @staticmethod
    def prepare(url, server, base_url=''):
        """The link with its referer, headers and need for the proxy. The player never guesses them."""
        return url if isinstance(url, StreamURL) else StreamURL(url)
