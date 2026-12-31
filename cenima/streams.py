"""Which servers can play, in which qualities, and in what order to try them."""
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlparse

from .health import DEAD_HOST_MARKERS, OFFLINE, ServerHealthChecker
from .processor import ServerProcessor, StreamURL

QUALITIES = ('best', '1080p', '720p', '480p', '240p')
# Older releases also offered 360p, which the site does not have.
ACCEPTED_QUALITIES = QUALITIES + ('360p',)
VIDTUBE_HOSTS = ('vidtube', 'cdn-video', 'serv-stream')
FRESH_SECONDS = 60  # Signed links expire, so an older one is resolved again.


def height_of(quality) -> Optional[int]:
    """'720p' -> 720; None means the best available."""
    match = re.fullmatch(r'(\d+)p', str(quality or ''))
    return int(match[1]) if match else None


def quality_label(quality):
    return quality if height_of(quality) else 'best quality'


def server_name(server):
    """'⚡ VideoTube (1080p - 720p)' -> 'VideoTube'."""
    return re.sub(r'\s*\(.*\)\s*$', '', str(server.get('name') or 'Server')).lstrip('⚡ ').strip() or 'Server'


def server_heights(server):
    return sorted({int(value) for value in re.findall(r'(?<!\d)(\d{3,4})p', str(server.get('name') or ''), re.I)},
                  reverse=True)


def can_play(server):
    """File hosts list the title but never give a link that a player can open."""
    host = (urlparse(str(server.get('embed_url') or '')).hostname or '').lower()
    return not any(marker in host for marker in DEAD_HOST_MARKERS)


def is_vidtube(server):
    host = (urlparse(str(server.get('embed_url') or '')).hostname or '').lower()
    return any(marker in host for marker in VIDTUBE_HOSTS)


def quality_distance(height, wanted):
    """Exact first, then the nearest lower quality, then the nearest higher one."""
    if wanted is None:
        return (0, -height)
    return (int(height > wanted), abs(height - wanted))


def pick_height(heights, wanted):
    return min(heights, key=lambda height: quality_distance(height, wanted)) if heights else None


def rank_servers(servers, quality='best', preferred='auto'):
    """Best quality match first; the preferred server wins among equals, then site order."""
    wanted = height_of(quality)

    def key(server):
        height = pick_height(server_heights(server), wanted)
        distance = quality_distance(height, wanted) if height else (2, 0)
        liked = preferred not in (None, 'auto') and server_name(server).casefold() == str(preferred).casefold()
        return (not can_play(server), distance, not liked)
    return sorted(servers, key=key)


@dataclass
class QualityOption:
    height: int
    size: str = ''
    servers: List[str] = field(default_factory=list)

    @property
    def quality(self):
        return f'{self.height}p'

    @property
    def label(self):
        return ' · '.join(part for part in (self.quality, self.size, ', '.join(self.servers)) if part)


def quality_options(servers, referer=None):
    """Qualities this title really offers, best first, with sizes where a server states them."""
    options = {}

    def add(height, server, size=''):
        option = options.setdefault(height, QualityOption(height))
        option.size = option.size or size
        if server_name(server) not in option.servers:
            option.servers.append(server_name(server))

    silent = []
    for server in filter(can_play, servers):
        if not is_vidtube(server):
            for height in server_heights(server):
                add(height, server)
            continue
        processor = ServerProcessor()
        try:
            listed = processor.list_qualities(server.get('embed_url'), referer)
        finally:
            processor.session.close()
        for height, size in listed:
            add(height, server, size)
        if not listed:
            silent.append(server)
    if not options:
        for server in silent:
            for height in server_heights(server):
                add(height, server)
    return [options[height] for height in sorted(options, reverse=True)]


@dataclass
class ResolvedStream:
    url: StreamURL
    health: str
    height: Optional[int]
    server: dict


def stream_referer(url, server, fallback=''):
    if getattr(url, 'referer', ''):
        return url.referer
    address = str(url).lower()
    if any(key in address for key in VIDTUBE_HOSTS):
        return 'https://down.vidtube.one/'
    if 'gamescdn' in address or 'updown' in address:
        return 'https://updown.cam/'
    if 'uqload' in address:
        return 'https://uqload.net/'
    return server.get('embed_url') or fallback


def resolve_stream(server, quality='best', referer=None):
    """A fresh, checked link for one server, or None when it cannot deliver."""
    checker = ServerHealthChecker(referer=referer)
    processor = checker.processor()
    try:
        url = processor.extract(server.get('embed_url'), referer, quality)
        if not url or not str(url).startswith('http'):
            return None
        health = checker.verify(url, server.get('embed_url'))
    finally:
        processor.session.close()
    if health == OFFLINE:
        return None
    height = getattr(url, 'height', None) or pick_height(server_heights(server), height_of(quality))
    return ResolvedStream(url, health, height, server)


def is_fresh(server):
    checked = server.get('checked_at')
    return bool(server.get('video_url')) and (checked is None or time.time() - checked < FRESH_SECONDS)
