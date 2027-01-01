"""What the video hosts used by TopCinema expect from a player."""
from .base import StreamURL

VIDTUBE = ('vidtube', 'cdn-video', 'serv-stream')
UPDOWN = ('gamescdn', 'updown')
UQLOAD = ('uqload',)
VIDTUBE_PAGE, UPDOWN_PAGE, UQLOAD_PAGE = 'https://down.vidtube.one/', 'https://updown.cam/', 'https://uqload.net/'
BROWSER = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
           'Chrome/120.0.0.0 Safari/537.36')


def _has(text, names):
    return any(name in text for name in names)


def prepare(url, embed_url='', base_url=''):
    """Complete a link: a missing or unsuitable referer and browser name make these hosts refuse it."""
    address, headers = str(url).lower(), dict(getattr(url, 'headers', None) or {})
    referer = getattr(url, 'referer', '') or (
        VIDTUBE_PAGE if _has(address, VIDTUBE) else UPDOWN_PAGE if _has(address, UPDOWN) else
        UQLOAD_PAGE if _has(address, UQLOAD) else embed_url or base_url or '')
    page = referer.lower()
    vidtube = _has(address, VIDTUBE) or _has(page, ('vidtube', 'cdn-video'))
    updown = not vidtube and (_has(address, UPDOWN) or 'updown' in page)
    if vidtube and 'vidtube' not in page:
        referer = VIDTUBE_PAGE
    elif updown and 'updown' not in page:
        referer = UPDOWN_PAGE
    if (vidtube or updown or _has(address, UQLOAD) or 'uqload' in page) and not any(
            key.lower() == 'user-agent' for key in headers):
        headers['User-Agent'] = BROWSER
    # VidTube also checks how the connection is made, which only the proxy gets right.
    return StreamURL(str(url), referer, headers, getattr(url, 'height', None), use_proxy=vidtube)


def needs_context(host):
    """Hosts whose links only work with the right referer, so other download managers fail."""
    return _has(host or '', VIDTUBE + ('gamescdn',) + UQLOAD)
