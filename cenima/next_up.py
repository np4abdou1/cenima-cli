"""Which episode comes after the one that was just finished."""
import json
import logging
import threading
import time

from .models import WatchStatus
from .scraper import parse_episode_number

logger = logging.getLogger(__name__)
RECHECK = 12 * 3600  # A show without a next episode may get one later.


def finished_episode(item):
    return bool(item.status == WatchStatus.COMPLETED and item.episode_number is not None
                and item.show_url and item.content_id)


def _number(episode):
    return parse_episode_number(episode.get('episode_number') or episode.get('display_number'))


def _record(season, episode):
    keep = ('season_number', 'season_part', 'display_label', 'url')
    return {'url': episode['url'], 'episode_number': str(episode.get('episode_number')),
            'season': {key: season.get(key) for key in keep}}


def following(episodes, number):
    """The episode with the next higher number; specials are never suggested."""
    current = parse_episode_number(number)
    later = [episode for episode in episodes if episode.get('url') and not episode.get('is_special')
             and current < _number(episode) < 99999]
    return min(later, key=_number) if later else None


def find_next(scraper, item):
    """Next episode of the same season, else the first of the season after it, else None."""
    details = scraper.get_show_details(item.show_url)
    if not details:
        raise ConnectionError('The show page could not be loaded')
    seasons = details.get('seasons') or []

    def same(season):
        return (season.get('season_number') == item.season_number
                and (season.get('season_part') or '').casefold() == (item.season_part or '').casefold())
    position = next((index for index, season in enumerate(seasons) if same(season)), None)
    if position is None:
        return None
    episodes = scraper.fetch_season_episodes(seasons[position])
    if not episodes:
        raise ConnectionError('The season could not be loaded')
    episode = following(episodes, item.episode_number)
    if episode:
        return _record(seasons[position], episode)
    if position + 1 < len(seasons):
        episode = following(scraper.fetch_season_episodes(seasons[position + 1]) or [], '0')
        if episode:
            return _record(seasons[position + 1], episode)
    return None


class NextUp:
    """Remembers next episodes on disk so that the home screen never waits for the network."""

    def __init__(self, path, make_scraper):
        self.path, self.make_scraper = path, make_scraper
        self._lock = threading.Lock()
        self._thread = None
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        self._known = {key: value for key, value in data.items() if isinstance(value, dict)} \
            if isinstance(data, dict) else {}

    def get(self, item):
        found = self._known.get(item.content_id) if finished_episode(item) else None
        try:
            return found if found and found['url'] and found['season']['url'] else None
        except (KeyError, TypeError):
            return None

    def _needs_check(self, item):
        known = self._known.get(item.content_id)
        return known is None or (not known.get('url') and time.time() - known.get('checked', 0) > RECHECK)

    def _store(self, changes):
        from .atomic import atomic_write_json
        with self._lock:
            self._known.update(changes)
            try:
                atomic_write_json(self.path, self._known)
            except OSError as exc:
                logger.debug('Could not remember the next episode: %s', exc)

    def remember(self, item, season, episodes):
        """Use an episode list that is already loaded, so nothing has to be looked up."""
        episode = following(episodes, item.episode_number) if finished_episode(item) else None
        if episode and (season or {}).get('url'):
            self._store({item.content_id: {**_record(season, episode), 'checked': time.time()}})

    def keep_only(self, items):
        """Forget everything that is no longer in the watch history."""
        wanted = {item.content_id for item in items}
        with self._lock:
            extra = [key for key in self._known if key not in wanted]
            for key in extra:
                del self._known[key]
        if extra:
            self._store({})

    def refresh(self, items, limit=3):
        """Look up missing entries in the background."""
        missing = [item for item in items if finished_episode(item)][:limit]
        missing = [item for item in missing if self._needs_check(item)]
        if missing and not (self._thread and self._thread.is_alive()):
            self._thread = threading.Thread(target=self._look_up, args=(missing,), daemon=True)
            self._thread.start()

    def _look_up(self, items):
        try:
            scraper = self.make_scraper()
            for item in items:
                try:
                    found = find_next(scraper, item) or {}
                except Exception as exc:
                    logger.debug('Next episode lookup failed: %s', exc)
                    continue
                self._store({item.content_id: {**found, 'checked': time.time()}})
        except Exception as exc:
            logger.debug('Next episode lookup could not start: %s', exc)
