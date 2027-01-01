from pydantic import BaseModel, Field, HttpUrl
from typing import List, Optional, Dict, Any
from enum import Enum
import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit, unquote


# The site alternates between "topcinema", "topcinemaa" and "topcineema".
_TOPCINEMA_NAME = r"topcine+maa?"
# "topcineema" mirrors once had host-specific identities; saved state still holds them.
_FORMER_MIRROR_HOSTS = ("topcineema.co", "topcineema.guru", "topcineema.com", "topcineema.info")


def is_topcinema_host(host) -> bool:
    return bool(re.search(_TOPCINEMA_NAME, (host or "").lower()))


def _plain_url(parts, scheme=None, host=None) -> str:
    return urlunsplit((scheme or parts.scheme.lower(), host or parts.netloc.lower(),
                       unquote(parts.path).rstrip("/"), parts.query, ""))


def canonical_content_url(url: str) -> str:
    """Normalize catalog identities, including TopCinema mirror changes."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if re.fullmatch(_TOPCINEMA_NAME + r"\.[a-z]+", host):
        return "topcinema:" + unquote(parts.path).rstrip("/") + ("?" + parts.query if parts.query else "")
    return _plain_url(parts)


def former_canonical_urls(url: str) -> list:
    """Identities older versions saved for the same page on "topcineema" mirrors."""
    if not canonical_content_url(url).startswith("topcinema:"):
        return []
    parts = urlsplit(url)
    values = [_plain_url(parts, "https", host) for host in _FORMER_MIRROR_HOSTS]
    if parts.netloc and not re.fullmatch(r"topcinemaa?\.[a-z]+", (parts.hostname or "").lower()):
        values.insert(0, _plain_url(parts))
    return list(dict.fromkeys(values))


def catalog_owner(url: str) -> str:
    """Hidden ownership marker stored beside downloaded files."""
    return hashlib.sha256(canonical_content_url(url).encode()).hexdigest()


def owns_catalog_item(identity, url: str) -> bool:
    return identity == catalog_owner(url) or identity in {
        hashlib.sha256(value.encode()).hexdigest() for value in former_canonical_urls(url)}


def content_identity(show_url, season_number=None, episode_number=None,
                     season_part=None, content_type="movie") -> Optional[str]:
    """Identity uses catalog pages, never expiring CDN playback URLs."""
    if not show_url:
        return None
    return _content_identity(canonical_content_url(show_url), season_number,
                             episode_number, season_part, content_type)


def upgraded_content_identity(saved, show_url, season_number=None, episode_number=None,
                              season_part=None, content_type="movie"):
    """Replace a former mirror-specific identity; leave every other value alone."""
    if saved and show_url and saved in {
            _content_identity(value, season_number, episode_number, season_part, content_type)
            for value in former_canonical_urls(show_url)}:
        return content_identity(show_url, season_number, episode_number, season_part, content_type)
    return saved


def _content_identity(canonical, season_number, episode_number, season_part, content_type):
    kind = "episode" if season_number is not None or episode_number is not None else content_type
    values = [canonical, kind, season_number,
              str(episode_number) if episode_number is not None else None,
              (season_part or "").strip().casefold()]
    return "v2:" + hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


class NavigationOutcome(str, Enum):
    BACK = "back"
    SEARCH = "search"
    EPISODES = "episodes"
    NEXT = "next"
    REPLAY = "replay"


class PlaybackOutcome(str, Enum):
    FINISHED = "finished"
    CANCELLED = "cancelled"
    FAILED = "failed"

class ContentType(str, Enum):
    MOVIE = "movie"
    SERIES = "series"
    ANIME = "anime"
    UNKNOWN = "unknown"

class Metadata(BaseModel):
    year: Optional[int] = None
    rating: Optional[float] = None
    imdb_rating: Optional[float] = None
    quality: Optional[str] = None
    poster: Optional[str] = None
    genres: List[str] = Field(default_factory=list)
    synopsis: Optional[str] = None
    cast: List[str] = Field(default_factory=list)
    directors: List[str] = Field(default_factory=list)
    duration: Optional[str] = None
    language: Optional[str] = None
    country: Optional[str] = None

class StreamLink(BaseModel):
    name: str
    server_number: int
    embed_url: str
    video_url: Optional[str] = None

class Episode(BaseModel):
    episode_number: str
    display_number: str
    title: str = ""
    url: str
    is_special: bool = False
    servers: List[StreamLink] = Field(default_factory=list)

class Season(BaseModel):
    season_number: int
    season_part: Optional[str] = None
    display_label: str
    url: str
    poster: Optional[str] = None
    episodes: List[Episode] = Field(default_factory=list)

class Show(BaseModel):
    title: str
    url: str
    type: ContentType
    metadata: Metadata = Field(default_factory=Metadata)
    seasons: List[Season] = Field(default_factory=list)
    servers: List[StreamLink] = Field(default_factory=list) # For movies


class SearchResult(BaseModel):
    title: str = ""
    original_title: str = ""
    url: str
    type: str = "unknown"
    year: Optional[int] = None
    rating: Optional[float] = None
    poster: Optional[str] = None
    quality: Optional[str] = None


class ShowDetails(BaseModel):
    title: str = ""
    original_title: str = ""
    url: str
    type: str = "unknown"
    bg_poster: Optional[str] = None
    description: Optional[str] = None
    rating: Optional[float] = None
    year: Optional[int] = None
    genres: List[str] = Field(default_factory=list)
    trailer: Optional[str] = None
    seasons: List[Season] = Field(default_factory=list)
    servers: List[StreamLink] = Field(default_factory=list)


class StreamSource(BaseModel):
    """Resolved stream with machine-ready mpv launch data."""

    server_number: Optional[int] = None
    embed_url: Optional[str] = None
    video_url: str = ""
    headers: Dict[str, str] = Field(default_factory=dict)
    quality: Optional[str] = None
    mpv_command: str = ""
    mpv_arguments: List[str] = Field(default_factory=list)


class WatchStatus(str, Enum):
    UNWATCHED = "unwatched"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class WatchProgress(BaseModel):
    content_id: Optional[str] = None
    provider: str = "topcinema"  # Entries saved before there were several all came from it.
    show_title: str
    show_url: Optional[str] = None
    content_type: str = "movie"
    season_number: Optional[int] = None
    season_label: Optional[str] = None
    season_part: Optional[str] = None
    episode_number: Optional[str] = None
    episode_title: Optional[str] = None
    episode_url: Optional[str] = None
    time_pos: float = 0.0
    duration: float = 0.0
    progress_pct: float = 0.0
    status: WatchStatus = WatchStatus.UNWATCHED
    last_watched: float = 0.0


class HistoryItem(BaseModel):
    key: str
    progress: WatchProgress


class HistoryResponse(BaseModel):
    items: List[WatchProgress] = Field(default_factory=list)
    total: int = 0

