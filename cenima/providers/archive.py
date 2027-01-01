"""Internet Archive: older films and series, free to share, with nothing drawn into the picture.

Anyone can upload there, so only items that state a licence are offered, and a claim that
cannot be right (see ``accepted_licence``) counts as none.
"""
import random
import re
from pathlib import PurePosixPath
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from ..config import CONFIG_DIR
from ..public_data import DAY, cached_json, remove_old
from ..subtitles.languages import NAMES, normalize_language
from .base import Provider, ProviderProblem, StreamURL

SITE = 'https://archive.org'
FIELDS = ('identifier', 'title', 'year', 'date', 'licenseurl', 'collection')
# Searching everything would mostly find home videos and recordings of games.
SHELVES = ('feature_films', 'moviesandfilms', 'classic_tv', 'television', 'animationandcartoons', 'open-film-trust')
PUBLIC_DOMAIN = tuple(f'{scheme}://creativecommons.org/{path}/' for scheme in ('http', 'https') for path in (
    'licenses/publicdomain', 'publicdomain/mark/1.0', 'publicdomain/zero/1.0'))
LAST_FREE_YEAR = 1977       # Later films are protected without any registration, in the USA too
FIRST_CC_YEAR = 2002        # Creative Commons did not exist before
MAX_RATE = 10_000_000       # Bits per second. Untouched disc copies are too heavy to stream
VIDEO = ('.mp4', '.m4v', '.mkv', '.webm', '.mov')
SUBTITLE = ('.srt', '.vtt', '.ass')
ROWS = 50
FILMS = '(feature_films OR silent_films)'
# address: (what to ask besides public domain films, the order)
LISTS = {
    '@popular': ('', 'month desc'),
    '@best': (' AND num_reviews:[10 TO 99999] AND avg_rating:[4 TO 5]', 'avg_rating desc'),
    '@good': (' AND num_reviews:[5 TO 99999] AND avg_rating:[3.5 TO 5]', 'downloads desc'),
    **{f'@{year}s': (f' AND year:[{year} TO {year + 9}]', 'downloads desc') for year in range(1910, 1980, 10)},
}
GOOD_PAGES = 6              # Parts of the list that /surprise chooses from
SLOW = 45                   # Seconds. Long lists can take half a minute
CODE = re.compile(r'(?<![a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})(?!\d)|(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)', re.I)
SMALL = re.compile(r'ipod|psp|512kb', re.I)
MARKED = re.compile(r'(?<![a-z])(ep(?:isode)?|chapter|part|pt|cd|disc|reel)[ ._-]*(\d{1,3})(?!\d)', re.I)


def _first(value):
    return value[0] if isinstance(value, list) and value else value or ''


def _list(value):
    return value if isinstance(value, list) else [value] if value else []


def name_and_year(item):
    """'House on Haunted Hill (1959)' -> the name and the year. The year of an upload is not used."""
    title = ' '.join(str(_first(item.get('title'))).split())
    named = re.search(r'\s*[(\[][^()\[\]]*?\b(1[89]\d\d|20\d\d)\b[^()\[\]]*[)\]]\s*$', title)
    years = [int(named[1])] if named and title[:named.start()] else []
    if years:
        title = title[:named.start()]
    title = re.sub(r'(?<=\w)[\s,:–-]+TV (?:show|series)$', '', title, flags=re.I)
    stated = re.match(r'\d{4}', str(_first(item.get('year')) or _first(item.get('date'))))
    if stated:
        years.append(int(stated[0]))
    return title, min(years) if years else None


def accepted_licence(item):
    """The name of a licence that allows sharing, or '' when there is none or it cannot be true."""
    parts = urlsplit(str(_first(item.get('licenseurl'))).strip().lower())
    if (parts.hostname or '').replace('www.', '') != 'creativecommons.org':
        return ''
    year = name_and_year(item)[1]
    if 'publicdomain' in parts.path:
        return 'Public domain' if year and year <= LAST_FREE_YEAR else ''
    named = re.match(r'/licenses/(by[a-z-]*)(?:/(\d\.\d))?', parts.path)
    if not named or (year and year < FIRST_CC_YEAR):
        return ''
    return f"CC {named[1].upper()} {named[2] or ''}".strip()


def _seconds(value):
    try:
        total = 0.0
        for part in str(value or 0).split(':'):
            total = total * 60 + float(part)
        return total
    except ValueError:
        return 0.0


def _number(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _size(size):
    return f'{size / 1e9:.1f} GB' if size >= 1e9 else f'{size / 1e6:.0f} MB' if size else ''


def _stem(name):
    return PurePosixPath(name).stem


def recordings(files):
    """One entry per recording, each with every version of it: name, seconds, files."""
    known = {str(file.get('name')): file for file in files}
    groups = {}
    for file in files:
        name = str(file.get('name') or '')
        length = _seconds(file.get('length'))
        if not name.lower().endswith(VIDEO) or length < 60 or str(file.get('private')).lower() == 'true':
            continue
        source, seen = name, set()
        while source in known and known[source].get('original') and source not in seen:
            seen.add(source)
            source = str(known[source]['original'])
        # A film inside a torrent or an archive: that container is not a recording.
        if source.lower().endswith(('.torrent', '.zip')):
            source = name
        group = groups.setdefault(_stem(source), {'name': _stem(source), 'seconds': 0, 'files': []})
        group['files'].append({**file, 'seconds': length})
        group['seconds'] = max(group['seconds'], length)
    longest = max((group['seconds'] for group in groups.values()), default=0)
    return sorted((group for group in groups.values() if group['seconds'] >= longest * 0.2),
                  key=lambda group: [int(part) if part.isdigit() else part.lower()
                                     for part in re.split(r'(\d+)', group['name'])])


def _episode_title(name, code):
    text = re.sub(r'[_.]+', ' ', name[code.end():] or name[:code.start()])
    text = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', text)
    return ' '.join(text.strip(' -–:').split())


def contents(groups, television):
    """('film', files) or ('series', {season: [(number, title, group, certain), ..]})."""
    coded = [(group, CODE.search(group['name'])) for group in groups]
    seasons = {}
    if sum(1 for _, code in coded if code) >= 2:
        extras = 0
        for group, code in coded:
            if code:
                season, number = int(code[1] or code[3]), int(code[2] or code[4])
            else:
                extras += 1
                season, number = 0, extras
            entries = seasons.setdefault(season, {})
            if number in entries:  # The same episode in another quality
                entries[number][2]['files'].extend(group['files'])
            else:
                entries[number] = (number, _episode_title(group['name'], code) if code else group['name'], group, bool(code))
        return 'series', {season: [entries[number] for number in sorted(entries)] for season, entries in sorted(seasons.items())}

    marked = [(group, MARKED.search(group['name'])) for group in groups]
    pieces = [(int(mark[2]), group, mark) for group, mark in marked if mark]
    whole = max((group['seconds'] for group, mark in marked if not mark), default=0)
    if (len(pieces) >= 2 and len({number for number, *_ in pieces}) == len(pieces)
            and whole < 0.9 * sum(group['seconds'] for _, group, _ in pieces)):
        return 'series', {1: [(number, _episode_title(group['name'], mark), group, True)
                              for number, group, mark in sorted(pieces, key=lambda piece: piece[0])]}

    if television and len(groups) >= 2:
        plain = [(group, re.search(r'(?<!\d)\d{1,3}(?!\d)', group['name'])) for group in groups]
        numbers = [int(found[0]) for _, found in plain if found]
        if len(numbers) == len(set(numbers)) == len(groups):
            return 'series', {1: sorted(((int(found[0]), _episode_title(group['name'], found), group, True)
                                         for group, found in plain), key=lambda entry: entry[0])}
        # Only the order of the files is known, which says nothing about the real episode number.
        return 'series', {1: [(number, group['name'], group, False) for number, group in enumerate(groups, 1)]}

    longest = max((group['seconds'] for group in groups), default=0)
    return 'film', [file for group in groups if group['seconds'] >= longest * 0.97 for file in group['files']]


def versions(files):
    """One file per height, best first: MP4 before others, and nothing too heavy to stream."""
    longest = max((file['seconds'] for file in files), default=0)
    files = [file for file in files if file['seconds'] >= longest * 0.97]  # Not the pieces of a disc
    light = [file for file in files if _number(file.get('size')) * 8 <= MAX_RATE * file['seconds']] or files
    best = {}
    for file in sorted(light, key=lambda file: (file['name'].lower().endswith(('.mp4', '.m4v')), _number(file.get('size')))):
        best[_number(file.get('height'))] = file
    return [best[height] for height in sorted(best, reverse=True)]


class Archive(Provider):
    id = 'archive'
    name = 'Internet Archive'
    about = 'Older films and series, free to share, with the subtitles you choose'
    features = frozenset(('categories', 'subtitles', 'discover'))
    anime = False
    base_url = SITE
    popular, best = '@popular', '@best'
    decades = tuple((f'Films of the {address[1:]}', address) for address in LISTS if address[1].isdigit())
    categories = (
        ('Popular this month', popular), ('Best rated', best),
        ('Comedy', 'Comedy_Films'), ('Film noir', 'Film_Noir'), ('Science fiction and horror', 'SciFi_Horror'),
        ('Silent films', 'silent_films'), ('Cartoons', 'classic_cartoons'), ('Series of the 1950s', 'classic_tv_1950s'),
        ('Series of the 1960s', 'classic_tv_1960s'), ('Free modern films', 'open-film-trust'),
    ) + decades

    def __init__(self, folder=None):
        self.folder = folder or CONFIG_DIR / 'archive'
        remove_old(self.folder)

    @classmethod
    def owns(cls, url):
        try:
            parts = urlsplit(str(url))
        except ValueError:
            return False
        return cls.accepts_host(parts.hostname) and re.match(r'/details/[^/]', parts.path) is not None

    @staticmethod
    def is_anime(details, url=''):
        return False

    @classmethod
    def accepts_host(cls, host):
        return (host or '').lower() in ('archive.org', 'www.archive.org')

    # --- Requests ---

    def _json(self, url, max_age=DAY):
        try:
            return cached_json(url, self.folder, max_age, SLOW)
        except Exception as exc:
            raise ProviderProblem('Internet Archive did not answer', 'It can be slow or busy. Wait a moment, then retry.') from exc

    def _listing(self, query, page, max_age=DAY, order='downloads desc'):
        """Usable items, each title once, and whether there is another page."""
        address = f'{SITE}/advancedsearch.php?' + urlencode(
            [('q', query)] + [('fl[]', field) for field in FIELDS]
            + [('rows', ROWS), ('page', page), ('output', 'json'), ('sort[]', order)])
        answer = self._json(address, max_age).get('response') or {}
        results, seen = [], set()
        # Copies made for small old devices come after the others.
        for item in sorted(answer.get('docs') or (), key=lambda item: bool(SMALL.search(str(item.get('identifier'))))):
            title, year = name_and_year(item)
            shelves = [str(shelf) for shelf in _list(item.get('collection'))]
            if not title or not item.get('identifier') or not accepted_licence(item) or 'movie_trailers' in shelves:
                continue
            key = re.sub(r'[\W_]+', '', title.casefold()), year
            if key in seen:  # Popular films were uploaded many times; the most used copy comes first.
                continue
            seen.add(key)
            series = not CODE.search(title) and any(shelf.startswith(('classic_tv', 'television')) for shelf in shelves)
            results.append({'title': title, 'type': 'series' if series else 'movie', 'provider': self.id,
                            'url': f"{SITE}/details/{quote(str(item['identifier']))}", 'metadata': {'year': year}})
        return results, page * ROWS < _number(answer.get('numFound'))

    def _item(self, url):
        """(identifier, file or '', wanted season, metadata, recordings) of a page address."""
        parts = urlsplit(str(url))
        identifier, _, file = unquote(parts.path)[len('/details/'):].strip('/').partition('/')
        data = self._json(f'{SITE}/metadata/{quote(identifier)}')
        about = data.get('metadata') or {}
        if not about or data.get('is_dark') or about.get('mediatype') not in (None, 'movies'):
            return None
        if not accepted_licence(about):
            raise ProviderProblem('This item does not state a license that allows sharing',
                                  'cenima-cli only offers items that are free to share. Another copy may state one.')
        groups = recordings(data.get('files') or [])
        if not groups or str(about.get('access-restricted-item')).lower() == 'true':
            raise ProviderProblem('This item has no video that can be played', 'Another copy of it may work.')
        season = parse_qs(parts.query).get('season', [''])[0]
        shelves = [str(shelf) for shelf in _list(about.get('collection'))]
        kind, found = contents(groups, any(shelf.startswith(('classic_tv', 'television')) for shelf in shelves))
        return {'id': identifier, 'file': file, 'season': _number(season) if season else None, 'about': about,
                'files': data['files'], 'kind': kind, 'found': found}

    @staticmethod
    def _entry(item):
        """(files of the film or episode this address names, its recording's name)."""
        if item['kind'] == 'film':
            return item['found'], ''
        entries = [entry for season in item['found'].values() for entry in season]
        for _, _, group, _ in entries:
            if any(file['name'] == item['file'] for file in group['files']):
                return group['files'], group['name']
        return [], ''

    # --- What every provider offers ---

    def search_page(self, query, page=1, content_type=None, quick=False):
        words = re.findall(r'\w+', re.sub(r"['’`]s?\b", ' ', str(query).lower()))
        words = [word for word in words if len(word) > 1 or word.isdigit()] or words
        if not words:
            return {'results': [], 'more': False}
        year = words.pop() if len(words) > 1 and re.fullmatch(r'(?:18|19|20)\d\d', words[-1]) else ''
        if quick:  # Looking for similar spellings: a piece of a word is enough.
            words = [word + '*' if len(word) > 3 else word for word in words]
        wanted = f"title:({' AND '.join(words)})" + (f' AND (year:{year} OR title:{year})' if year else '')
        results, more = self._listing(f"{wanted} AND mediatype:movies AND collection:({' OR '.join(SHELVES)})", page)
        return {'results': [item for item in results if content_type in (None, item['type'])], 'more': more}

    def get_category(self, address):
        shelf, _, page = str(address).partition('?page=')
        page = _number(page) or 1
        more_wanted, order = LISTS.get(shelf, ('', 'downloads desc'))
        query = f'collection:{FILMS if shelf in LISTS else shelf} AND mediatype:movies{more_wanted}'
        if shelf != 'open-film-trust':
            query += ' AND licenseurl:(' + ' OR '.join(f'"{licence}"' for licence in PUBLIC_DOMAIN) + ')'
        # These lists hardly change and are slow to make.
        results, more = self._listing(query, page, DAY if shelf == self.popular else 7 * DAY, order)
        return {'results': results, 'next': f'{shelf}?page={page + 1}' if more else None}

    def surprise(self, known=()):
        """A film that viewers liked, chosen at random, not one of the ``known`` addresses; None when all were shown."""
        for page in random.sample(range(1, GOOD_PAGES + 1), GOOD_PAGES):  # One part is enough, and much faster.
            films = [film for film in self.get_category(f'@good?page={page}')['results'] if film['url'] not in known]
            if films:
                return random.choice(films)
        return None

    def get_show_details(self, url):
        item = self._item(url)
        if item is None:
            return None
        about, page = item['about'], f"{SITE}/details/{quote(item['id'])}"
        title, year = name_and_year(about)
        details = {'title': title or item['id'], 'url': page, 'year': year, 'provider': self.id,
                   'licence': accepted_licence(about), 'source': page.replace('https://', ''),
                   'language': [NAMES[code] for code in map(normalize_language, _list(about.get('language'))) if code in NAMES]}
        if item['kind'] == 'film':
            seconds = max(file['seconds'] for file in item['found'])
            return {**details, 'type': 'movie', 'duration': f'{round(seconds / 60)} min', 'servers': self._servers(item)}
        return {**details, 'type': 'series', 'seasons': [
            {'season_number': season, 'display_label': f'Season {season}' if season else 'Extras', 'provider': self.id,
             'url': f'{page}?season={season}'} for season in sorted(item['found'], key=lambda number: number or 999)]}

    def fetch_season_episodes(self, season):
        item = self._item(season['url'])
        if item is None or item['kind'] == 'film':
            return []
        wanted = item['season'] if item['season'] is not None else season.get('season_number')
        entries = item['found'].get(wanted) or next(iter(item['found'].values()))
        return [{'episode_number': str(number), 'display_number': str(number), 'title': title, 'provider': self.id,
                 'unnumbered': not certain,
                 'url': f"{SITE}/details/{quote(item['id'])}/{quote(versions(group['files'])[0]['name'])}"}
                for number, title, group, certain in entries]

    def fetch_episode_servers(self, item):
        found = self._item(item['url'])
        return self._servers(found) if found else []

    def _servers(self, item):
        servers = []
        for number, file in enumerate(versions(self._entry(item)[0]), 1):
            height = _number(file.get('height'))
            servers.append({
                'name': self.name + (f' ({height}p)' if height else ''), 'server_number': number, 'provider': self.id,
                'embed_url': '', 'size': _size(_number(file.get('size'))),
                'video_url': StreamURL(f"{SITE}/download/{quote(item['id'])}/{quote(file['name'])}", height=height or None)})
        return servers

    def included_subtitles(self, url):
        """Subtitle files uploaded with this film or episode; ``automatic`` ones were made by a computer."""
        item = self._item(url)
        if item is None:
            return []
        files, name = self._entry(item)
        stems = {_stem(file['name']) for file in files} | ({name} if name else set())
        spoken = next((code for code in map(normalize_language, _list(item['about'].get('language'))) if code in NAMES), 'und')
        found = []
        for file in item['files']:
            path = str(file.get('name') or '')
            if not path.lower().endswith(SUBTITLE) or not files or str(file.get('private')).lower() == 'true':
                continue
            own = [stem for stem in stems if re.match(re.escape(stem) + r'(?![a-z0-9])', _stem(path), re.I)]
            if not own and item['kind'] != 'film':
                continue
            rest = _stem(path)[len(max(own, key=len)):] if own else (re.findall(r'[._-][a-z]+$', _stem(path), re.I) or [''])[0]
            automatic = bool(re.search(r'\.(?:asr|autogenerated)\b', path, re.I))
            code = next((normalize_language(word) for word in re.findall('[A-Za-z]+', rest)
                         if normalize_language(word) in NAMES), spoken if automatic else 'und')
            found.append({'url': f"{SITE}/download/{quote(item['id'])}/{quote(path)}", 'language': code,
                          'name': PurePosixPath(path).name, 'automatic': automatic})
        return found
