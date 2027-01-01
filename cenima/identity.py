"""Which film or series a page is about, as an IMDb number shared by every service.

A wrong match gives wrong subtitles, so a match is only automatic when the name and
the year agree and exactly one title fits. Everything else is left to the user.
"""
import re
import threading
import time
import unicodedata
from typing import NamedTuple, Optional
from urllib.parse import quote

from .models import canonical_content_url
from .public_data import cached_json

CINEMETA = 'https://v3-cinemeta.strem.io'
TVMAZE = 'https://api.tvmaze.com/search/shows?q='
WIKIDATA = 'https://www.wikidata.org/w/api.php?format=json&'
IMDB = re.compile(r'tt\d{5,10}')


class Candidate(NamedTuple):
    imdb: str
    title: str
    start: Optional[int] = None
    end: Optional[int] = None  # None: still running, or unknown
    alias: str = ''            # The name in another language that found it

    @property
    def label(self):
        years = str(self.start or '') + (f'–{self.end}' if self.end and self.end != self.start else '')
        return self.title + (f' ({years})' if years else '')


def plain_title(text):
    """'Joker: Folie à Deux' and 'joker folie a deux' are the same name."""
    text = unicodedata.normalize('NFKD', str(text or '')).casefold().replace('&', ' and ')
    text = ''.join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"['’`´]", '', text)
    return ' '.join(re.sub(r'[\W_]+', ' ', text).split())


def split_year(title, year=None, series=False):
    """'Dune 2021' -> ('Dune', 2021). 'Blade Runner 2049' and '1917' keep their number.

    The page of a series shows the year of its latest season, so there a year in the
    name says when the show began.
    """
    match = re.fullmatch(r'(.+?)\s*\(?((?:19|20)\d\d)\)?', str(title or '').strip())
    if match and year and (int(match[2]) == year or (series and int(match[2]) <= year)):
        return match[1].strip(), int(match[2])
    return str(title or '').strip(), None


def years(text):
    """'2018–2024' -> (2018, 2024); '2018–' -> (2018, None); '2009' -> (2009, 2009)."""
    found = [int(value) for value in re.findall(r'\d{4}', str(text or ''))]
    if not found:
        return None, None
    return found[0], None if re.search(r'[-–—]\s*$', str(text)) else found[-1]


def pick(candidates, title, year, series):
    """The only candidate whose name and year both agree, or None."""
    name, named_year = split_year(title, year, series)
    if not year:
        return None

    def fits(names):
        found = {}
        for item in candidates:
            if item.start is None or not names & {plain_title(item.title), plain_title(item.alias)} - {''}:
                continue
            if named_year and series:
                distance = abs(item.start - named_year)
            elif series:
                distance = 0 if item.start <= year <= (item.end or 9999) else 99
            else:
                distance = abs(item.start - year)
            # Release years differ by one between countries.
            if distance <= (0 if series else 1):
                found.setdefault(item.imdb, (distance, item))
        exact = [item for distance, item in found.values() if distance == 0]
        near = [item for _, item in found.values()]
        # Two titles of one name in neighbouring years are too close to choose between.
        return near[0] if len(near) == 1 else exact[0] if len(exact) == 1 and series else None
    return fits({plain_title(name), plain_title(title)})


class TitleFinder:
    """Asks Cinemeta first, then TVmaze and Wikidata."""

    def __init__(self, cache):
        self.cache = cache

    def _json(self, url):
        return cached_json(url, self.cache)

    def meta(self, imdb, series):
        return self._json(f"{CINEMETA}/meta/{'series' if series else 'movie'}/{imdb}.json").get('meta') or {}

    def _candidate(self, imdb, series, alias=''):
        meta = self.meta(imdb, series)
        if not meta.get('name'):
            return None
        start, end = years(meta.get('year') or meta.get('releaseInfo'))
        if start and end:
            # The stated years can miss the newest season; its episodes have dates.
            now = time.gmtime().tm_year
            aired = [years(str(video.get('released') or '')[:4])[0] for video in meta.get('videos') or ()
                     if video.get('season')]
            end = max([end] + [value for value in aired if value and value <= now])
        return Candidate(imdb, meta['name'], start, end, alias)

    def cinemeta(self, title, series):
        found = self._json(f"{CINEMETA}/catalog/{'series' if series else 'movie'}/top/search="
                           f"{quote(title, safe='')}.json").get('metas') or []
        items = []
        for entry in found[:12]:
            imdb = str(entry.get('imdb_id') or entry.get('id') or '')
            if IMDB.fullmatch(imdb) and entry.get('name'):
                items.append(Candidate(imdb, entry['name'], *years(entry.get('releaseInfo'))))
        if series:
            # The list only has the first year; the years a show ran are on its own page.
            same = [item for item in items if plain_title(item.title) == plain_title(title)][:5]
            for item in same:
                items[items.index(item)] = self._candidate(item.imdb, True) or item
        return items

    def tvmaze(self, title):
        items = []
        for entry in self._json(TVMAZE + quote(title, safe=''))[:8]:
            show = entry.get('show') or {}
            imdb = str((show.get('externals') or {}).get('imdb') or '')
            if IMDB.fullmatch(imdb):
                items.append(Candidate(imdb, show.get('name') or '', years(str(show.get('premiered') or '')[:4])[0],
                                       years(str(show.get('ended') or '')[:4])[0]))
        return items

    def wikidata(self, title, series):
        """Finds names in Arabic and other languages."""
        language = 'ar' if re.search('[\u0600-\u06ff]', title) else 'en'
        found = self._json(WIKIDATA + f'action=wbsearchentities&language={language}&limit=7&search='
                           + quote(title, safe='')).get('search') or []
        ids = [entry['id'] for entry in found if re.fullmatch(r'Q\d+', str(entry.get('id')))]
        if not ids:
            return []
        entities = self._json(WIKIDATA + 'action=wbgetentities&props=claims&ids=' + '%7C'.join(ids)).get('entities') or {}
        items = []
        for entry in found:
            for claim in ((entities.get(entry.get('id')) or {}).get('claims') or {}).get('P345', [])[:1]:
                imdb = str(((claim.get('mainsnak') or {}).get('datavalue') or {}).get('value') or '')
                item = self._candidate(imdb, series, (entry.get('match') or {}).get('text') or '') \
                    if IMDB.fullmatch(imdb) else None
                if item:
                    items.append(item)
        return items

    def search(self, title, year=None, series=False):
        """(the certain match or None, every candidate). Raises only when no service answered."""
        name = split_year(title, year, series)[0]
        sources = [lambda: self.cinemeta(name, series)]
        if series:
            sources.append(lambda: self.tvmaze(name))
        sources.append(lambda: self.wikidata(name, series))
        items, answered, failure = [], False, None
        for source in sources:
            try:
                fresh = source()
                answered = True
            except Exception as exc:
                failure = exc
                continue
            known = {item.imdb for item in items}
            items += [item for item in fresh if item.imdb not in known]
            match = pick(items, title, year, series)
            if match:
                return match, items
        if not answered:
            raise ConnectionError(f'No title service answered: {failure}')
        return None, items


class TitleIds:
    """The IMDb number of every page seen, and corrections to its episode numbers."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self):
        from .atomic import load_json_state
        return load_json_state(self.path, {})

    def get(self, url):
        saved = self._load().get(canonical_content_url(url)) if url else None
        return saved if isinstance(saved, dict) and IMDB.fullmatch(str(saved.get('imdb'))) else None

    def save(self, url, candidate):
        """A different title starts without the corrections made for the previous one."""
        self._change(url, lambda old: {
            'imdb': candidate.imdb, 'title': candidate.label,
            **({'episodes': old['episodes']} if old.get('imdb') == candidate.imdb and old.get('episodes') else {})})

    def correct_episodes(self, url, season, part, episode, real_season, real_episode):
        """Remember what one episode is called elsewhere; the rest of the season follows it."""
        def change(old):
            episodes = dict(old.get('episodes') or {})
            episodes[season_key(season, part)] = [real_season, real_episode - whole_number(episode)]
            return {**old, 'episodes': episodes}
        self._change(url, change)

    def _change(self, url, change):
        from .atomic import atomic_write_json
        with self._lock:
            data = self._load()
            key = canonical_content_url(url)
            old = data.get(key)
            data[key] = change(old if isinstance(old, dict) else {})
            atomic_write_json(self.path, data)


def season_key(season, part):
    return f"{season}|{(part or '').casefold()}"


def whole_number(value):
    """'7' and '7.0' -> 7. Extras such as '7.5' and 'OVA' have no common number."""
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    return int(number) if number.is_integer() and number > 0 else None


def parse_episode_code(text):
    """'S04E17', '4x17' or '4 17' -> (4, 17)."""
    match = re.fullmatch(r'\s*s?\s*(\d{1,3})\s*(?:e|x|:|\s)\s*(\d{1,4})\s*', str(text), re.I)
    if not match or not int(match[2]):
        raise ValueError('Write the season and episode like S04E17')
    return int(match[1]), int(match[2])


def real_episode(saved, videos, season, part, episode, other_seasons=()):
    """(season, episode) as other services count them, or None when that is not certain.

    The site numbers a "final season" from 100 on and splits seasons into parts.
    """
    number = whole_number(episode)
    if number is None or season is None:
        return None
    correction = ((saved or {}).get('episodes') or {}).get(season_key(season, part))
    if isinstance(correction, list) and len(correction) == 2 and all(isinstance(value, int) for value in correction):
        return (correction[0], number + correction[1]) if number + correction[1] > 0 else None
    if part:
        return None
    listed = {(video.get('season'), video.get('episode') or video.get('number')) for video in videos or ()}
    if season >= 100:
        last = max((value for value, _ in listed if isinstance(value, int)), default=0)
        regular = [value for value in other_seasons if value < 100]
        if not regular or max(regular) != last - 1:
            return None
        season = last
    elif not listed:
        return season, number
    return (season, number) if (season, number) in listed else None
