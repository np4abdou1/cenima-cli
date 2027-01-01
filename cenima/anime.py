"""Intro times of anime from AniSkip, where viewers share them. It needs no key.

AniSkip counts with MyAnimeList numbers. The public list of github.com/Fribb/anime-lists (Open Database
License) says which one belongs to a season on IMDb. Sites use the Japanese names of anime, which film
services do not know, so Kitsu finds those. Only exactly the same name counts.
"""
import json
import logging
import time
from pathlib import Path
from urllib.parse import quote

from .identity import plain_title, whole_number, years
from .intro import check_span
from .public_data import DAY, cached_json, fetch, write_file

logger = logging.getLogger(__name__)
LIST = 'https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-mini.json'
ANISKIP = 'https://api.aniskip.com/v2/skip-times'
KITSU = ('https://kitsu.io/api/edge/anime?page%5Blimit%5D=10&fields%5Banime%5D=titles,canonicalTitle,'
         'abbreviatedTitles,startDate,subtype,episodeCount&filter%5Btext%5D=')
MAX_LIST = 30 * 1024 * 1024
KINDS = ('TV', 'ONA', 'SPECIAL')


def shorten(entries):
    """{'imdb': {number: [[season or None, episodes before it, MyAnimeList number, kind]]},
    'kitsu': {number: [MyAnimeList number, season or None, IMDb number or '']}} of the whole list."""
    imdb_rows, kitsu = {}, {}
    for entry in entries:
        season, mal = (entry.get('season') or {}).get('tvdb'), entry.get('mal_id')
        if entry.get('type') not in KINDS or not isinstance(mal, int) or season == 0:
            continue
        before = (entry.get('episode_offset') or {}).get('tvdb') or 0
        ids = entry.get('imdb_id') or []
        ids = ids if isinstance(ids, list) else [ids]
        for imdb in ids:
            imdb_rows.setdefault(imdb, []).append([season, before, mal, entry['type']])
        if entry.get('kitsu_id'):
            kitsu[str(entry['kitsu_id'])] = [mal, season, ids[0] if len(ids) == 1 else '']
    return {'imdb': imdb_rows, 'kitsu': kitsu}


def locate(rows, season, episode, absolute=None):
    """(MyAnimeList number, its episode), or None when it is not certain.

    A season shown in two halves is two entries. A very long show is one entry without a season, which
    counts all its episodes: ``absolute``.
    """
    same = [row for row in rows if season is not None and row[0] == season and row[1] < episode]
    if same:
        last = max(row[1] for row in same)
        same = [row for row in same if row[1] == last]
        if len(same) > 1:
            same = [row for row in same if row[3] == 'TV']
        return (same[0][2], episode - last) if len(same) == 1 else None
    whole = [row for row in rows if row[0] is None and row[3] == 'TV']
    if absolute and len(whole) == 1 and not any(row[0] in (1, season) for row in rows):
        return whole[0][2], absolute
    return None


class AnimeIntros:
    def __init__(self, folder):
        self.folder = Path(folder)

    def _list(self):
        """Asked once a week. It is large, so only the part that is needed is kept."""
        path, saved = self.folder / 'anime-numbers.json', None
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if time.time() - path.stat().st_mtime < 7 * DAY:
                return saved
        except (OSError, ValueError):
            pass
        try:
            short = shorten(json.loads(fetch(LIST, MAX_LIST, timeout=90)))
        except Exception:
            if saved is None:
                raise
            return saved
        try:
            write_file(path, json.dumps(short).encode())
        except OSError:
            pass
        return short

    def find(self, video, finder, duration):
        """(start, end) of the intro of one episode, or None. ``finder`` knows titles and the user's corrections."""
        place = self.place(video, finder)
        return self.times(*place, duration) if place else None

    def place(self, video, finder):
        """(MyAnimeList number, its episode), or None when it is not certain."""
        number, known = whole_number(video.episode), self._list()['imdb']
        if number is None or video.season is None:
            return None
        saved = finder.ids.get(video.page)
        if saved and known.get(saved['imdb']):
            return self._by_imdb(known[saved['imdb']], saved['imdb'], video, finder, number)
        if video.special or video.part:
            return None
        if not video.year and finder.complete:
            video = finder.complete(video)
        found = self._by_name(video, known, number)
        if found:
            return found
        imdb = finder.identify(video)[0]
        return self._by_imdb(known[imdb], imdb, video, finder, number) if known.get(imdb) else None

    @staticmethod
    def _by_imdb(rows, imdb, video, finder, number):
        code = finder.episode(video, imdb)
        if code:
            listed = finder.titles.meta(imdb, True).get('videos') or ()
            earlier = sum(1 for entry in listed if 0 < (entry.get('season') or 0) < code[0])
            return locate(rows, *code, code[1] + earlier if code[0] == 1 or earlier else None)
        if video.season == 1 and not video.part and not video.special:
            return locate(rows, None, number, number)  # Sites put every episode of a long show in one season.
        return None

    def _by_name(self, video, known, number):
        name, found = plain_title(video.title), {}
        # A page with one season began about when it says; an older anime of that name is another one.
        oldest = video.year - 1 if video.year and video.season == 1 and len(video.seasons) < 2 else 0
        for entry in cached_json(KITSU + quote(video.title, safe=''), self.folder).get('data') or ():
            about = entry.get('attributes') or {}
            names = [about.get('canonicalTitle'), *(about.get('titles') or {}).values(), *(about.get('abbreviatedTitles') or ())]
            began = years(str(about.get('startDate') or '')[:4])[0]
            if name and name in {plain_title(text) for text in names if text} and about.get('subtype') in ('TV', 'ONA') \
                    and (not began or oldest <= began <= (video.year or began)):
                found[str(entry.get('id'))] = about.get('episodeCount')
        if len(found) != 1:
            return None
        (kitsu, count), = found.items()
        mal, season, imdb = self._list()['kitsu'].get(kitsu) or (None, None, '')
        rows = known.get(imdb) or []
        if mal is None:
            return None
        if video.season == 1:
            # A page can join two halves of a season. A later part with a name of its own has its own numbers.
            place = locate(rows, 1, number) if season == 1 else None
            return place or ((mal, number) if not count or number <= count else None)
        return locate(rows, video.season, number) if season == 1 else None

    def times(self, mal, episode, duration):
        # AniSkip compares the length, so times of a differently cut video are never used.
        # "mixed-op" is an intro over scenes of the story, so only "op" is asked for.
        try:
            answer = cached_json(f'{ANISKIP}/{mal}/{episode}?types=op&episodeLength={round(duration)}', self.folder)
        except ConnectionError as exc:
            if '404' in str(exc):
                return None  # Nobody has shared times for it.
            raise
        for entry in answer.get('results') or []:
            span = entry.get('interval') or {}
            try:
                start, end = check_span(float(span['startTime']), float(span['endTime']))
            except (KeyError, TypeError, ValueError):
                continue
            if entry.get('skipType') == 'op' and 0 <= start and end < duration:
                return start, end
        return None
