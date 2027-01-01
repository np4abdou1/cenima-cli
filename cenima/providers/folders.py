"""The user's own videos. Files are only read: nothing in these folders is moved, renamed or deleted.

An address names the title and not the file, so history and subtitle choices survive a renamed
folder or a disk that gets another letter: folders:/film/dune-2021, folders:/show/dark-2017/1/2.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from .. import config
from ..file_names import read_folder
from ..subtitles.languages import NAMES, normalize_language
from .base import Provider, ProviderProblem, StreamURL

logger = logging.getLogger(__name__)
SCHEME = 'folders:'
VIDEO = ('.mkv', '.mp4', '.m4v', '.avi', '.mov', '.wmv', '.webm', '.ts', '.m2ts', '.mpg', '.mpeg', '.flv', '.ogv')
SMALLEST = 1_000_000        # Bytes. Smaller files are samples, or not videos at all
MAX_FILES = 50_000
FRESH = 300                 # Seconds until a search looks at the disk again
NOT_TITLES = re.compile(r'(?:[.$].*|extras?|featurettes?|samples?|trailers?|deleted scenes|behind the scenes|'
                        r'system volume information)', re.I)
EXTRA = re.compile(r'(?:^|[ ._-])(?:sample|trailer)$', re.I)


def slug(text):
    return re.sub(r'[\W_]+', '-', str(text).casefold()).strip('-') or 'untitled'


class FolderList:
    """Which folders the user chose, saved in the settings folder. Each has ``path`` and ``arabic``."""

    def __init__(self, path=None):
        self._path = path

    @property
    def path(self):
        return self._path or config.CONFIG_DIR / 'folders.json'

    def all(self):
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return []
        return [{'path': item['path'], 'arabic': item.get('arabic') is True} for item in saved
                if isinstance(item, dict) and isinstance(item.get('path'), str)] if isinstance(saved, list) else []

    def _save(self, folders):
        from ..atomic import atomic_write_json
        atomic_write_json(self.path, folders)
        scan.forget()

    def add(self, text):
        path = Path(text).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError('This is not a folder on this computer. Write the whole path, for example D:\\Movies.')
        path = path.resolve()
        system = Path(os.environ.get('SystemRoot') or '/').resolve()
        if path == Path(path.anchor) and path.anchor == system.anchor:
            raise ValueError('Choose the folder with your videos, not the whole system disk.')
        folders = self.all()
        if any(os.path.normcase(item['path']) == os.path.normcase(str(path)) for item in folders):
            raise ValueError('This folder was already added.')
        self._save(folders + [{'path': str(path), 'arabic': False}])

    def remove(self, path):
        self._save([item for item in self.all() if item['path'] != path])

    def mark(self, path, arabic):
        self._save([{**item, 'arabic': arabic} if item['path'] == path else item for item in self.all()])


class Scan:
    """What is in the folders now, shared by the screens and the background threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._titles, self._at, self._list = {}, None, None

    def forget(self):
        self._at = None

    def titles(self, max_age=FRESH):
        """{address: title}. Each title has its name, year and files, or seasons of episodes with files."""
        with self._lock:
            chosen = folder_list.all()
            if self._at is None or self._list != chosen or time.monotonic() - self._at > max_age:
                self._titles = look(chosen)
                self._at, self._list = time.monotonic(), chosen
            return self._titles


def _files(root):
    """{folder: [video names]} below one chosen folder."""
    found, count = {}, 0
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(name for name in folders if not NOT_TITLES.fullmatch(name))
        for name in sorted(name for name in names if name.lower().endswith(VIDEO)):
            stem, ending = os.path.splitext(name)
            if name.startswith('.') or EXTRA.search(stem):
                continue
            try:
                size = os.stat(os.path.join(folder, name)).st_size
            except OSError:
                continue
            if size >= SMALLEST:
                found.setdefault(folder, []).append((name, size))
                count += 1
                if count >= MAX_FILES:
                    logger.warning('Only the first %s videos are shown', MAX_FILES)
                    return found
    return found


def look(chosen):
    titles, seen = {}, set()
    # A folder inside another chosen folder comes first, so its own mark counts.
    for item in sorted(chosen, key=lambda item: -len(Path(item['path']).parts)):
        root = Path(item['path'])
        for folder, videos in _files(root).items():
            videos = [(name, size) for name, size in videos
                      if os.path.normcase(os.path.join(folder, name)) not in seen]
            seen.update(os.path.normcase(os.path.join(folder, name)) for name, _ in videos)
            below = Path(folder).relative_to(root)
            names = read_folder([name for name, _ in videos], [root.name, *below.parts])
            for name, size in videos:
                _add(titles, names[name], {'path': os.path.join(folder, name), 'size': size, 'height': names[name].height,
                                           'quality': names[name].quality, 'arabic': item['arabic']}, str(below))
    for title in titles.values():
        for season, episodes in title.get('seasons', {}).items():
            title['seasons'][season] = dict(sorted(episodes.items()))
    return titles


def _add(titles, name, file, below):
    key = slug(f'{name.title} {name.year or ""}')
    if name.episode is None:
        if not name.year:
            # Two films called "video" in two folders are not the same film.
            key += '-' + hashlib.sha256(below.casefold().encode()).hexdigest()[:6]
        title = titles.setdefault(f'{SCHEME}/film/{key}', {'title': name.title, 'year': name.year, 'files': []})
        title['files'].append(file)
        return
    title = titles.setdefault(f'{SCHEME}/show/{key}', {'title': name.title, 'year': name.year, 'seasons': {}})
    label = name.episode_title or (f'Episodes {name.episode} and {name.last}' if name.last else '')
    episode = title['seasons'].setdefault(name.season, {}).setdefault(name.episode, {'title': label, 'files': []})
    episode['files'].append(file)


folder_list = FolderList()
scan = Scan()


class Folders(Provider):
    id = 'folders'
    name = 'My videos'
    about = 'Files you already have, with the subtitles you choose'
    local = True

    @classmethod
    def owns(cls, url):
        return str(url).startswith((f'{SCHEME}/film/', f'{SCHEME}/show/'))

    @classmethod
    def drawn(cls, url):
        files = cls._all_files(url, needed=False)
        return 'ar' if any(file['arabic'] for file in files) else ''

    @classmethod
    def burned_language(cls, title, url=''):
        return cls.drawn(url)

    # --- Addresses ---

    @staticmethod
    def _find(url, needed=True):
        """(title, its address, season number or None, episode number or None)."""
        parts = str(url).split('/')
        page, rest = '/'.join(parts[:3]), [int(part) for part in parts[3:5] if part.isdigit()]
        # Without need, an older look is enough: drawing a menu must not wait for a slow disk.
        title = scan.titles(FRESH if needed else float('inf')).get(page)
        if title is None and needed:
            title = scan.titles(max_age=5).get(page)  # Perhaps its disk was connected a moment ago.
        if title is None and needed:
            raise ProviderProblem('This video is not in your folders now',
                                  'Connect the disk that has it, or check the folders under /videos.')
        return title, page, rest[0] if rest else None, rest[1] if len(rest) > 1 else None

    @classmethod
    def _all_files(cls, url, needed=True):
        title, _, season, number = cls._find(url, needed)
        if title is None:
            return []
        if 'files' in title:
            return title['files']
        seasons = title['seasons']
        if number is None:
            return [file for episodes in seasons.values() for episode in episodes.values() for file in episode['files']]
        return seasons.get(season, {}).get(number, {}).get('files') or []

    @classmethod
    def files(cls, url):
        """The paths of one film or episode that can be played now."""
        return [file['path'] for file in cls._all_files(url) if os.path.isfile(file['path'])]

    # --- What every provider offers ---

    @classmethod
    def titles(cls, max_age=FRESH):
        """Every title as a search result, by name."""
        return sorted(({'title': title['title'], 'url': page, 'type': 'movie' if 'files' in title else 'series',
                        'provider': cls.id, 'metadata': {'year': title['year']}}
                       for page, title in scan.titles(max_age).items()), key=lambda item: item['title'].casefold())

    def search_page(self, query, page=1, content_type=None, quick=False):
        words = slug(query).split('-')
        return {'more': False, 'results': [
            item for item in self.titles() if content_type in (None, item['type'])
            and all(word in slug(f"{item['title']} {item['metadata']['year'] or ''}") for word in words)]}

    def get_show_details(self, url):
        title, page, _, _ = self._find(url)
        files = self._all_files(page)
        place = os.path.commonpath([os.path.dirname(file['path']) for file in files]) if len(
            {os.path.splitdrive(file['path'])[0].casefold() for file in files}) == 1 else ''
        details = {'title': title['title'], 'url': page, 'year': title['year'], 'provider': self.id, 'source': place,
                   'quality': next((file['quality'] for file in files if file['quality']), '')}
        if 'files' in title:
            return {**details, 'type': 'movie'}
        return {**details, 'type': 'series', 'seasons': [
            {'season_number': season, 'display_label': f'Season {season}' if season else 'Extras',
             'url': f'{page}/{season}', 'provider': self.id}
            for season in sorted(title['seasons'], key=lambda number: number or 999)]}

    def fetch_season_episodes(self, season):
        title, page, number, _ = self._find(season['url'])
        number = season.get('season_number') if number is None else number
        return [{'episode_number': str(episode), 'display_number': str(episode), 'title': found['title'],
                 'url': f'{page}/{number}/{episode}', 'provider': self.id}
                for episode, found in title.get('seasons', {}).get(number, {}).items()]

    def fetch_episode_servers(self, item):
        """One "server" for each copy of the video."""
        there = {file['path']: file for file in self._all_files(item['url'])}
        paths = self.files(item['url'])
        if not paths:
            raise ProviderProblem('This video is not in your folders now',
                                  'Connect the disk that has it, or check the folders under /videos.')
        return [{'name': os.path.basename(path), 'server_number': number, 'provider': self.id, 'embed_url': '',
                 'video_url': StreamURL(path, height=there[path]['height'])} for number, path in enumerate(paths, 1)]


def subtitles_of(path):
    """[{'name', 'language', 'track' or 'path'}]. ``track`` counts the subtitles inside the file from 1, as mpv does."""
    from ..subtitles.sidecar import ENDINGS, beside
    path, found = Path(path), []
    for number, stream in enumerate(_tracks(path), 1):
        tags = {str(key).lower(): value for key, value in (stream.get('tags') or {}).items()}
        language = normalize_language(tags.get('language'))
        forced = (stream.get('disposition') or {}).get('forced')
        label = ' · '.join(part for part in (
            'inside the video', str(tags.get('title') or '').strip()[:60],
            'only signs and foreign speech' if forced else '') if part)
        found.append({'name': label, 'language': language if language in NAMES else 'und', 'track': number})
    named = beside(path)
    plain = [('und', path.with_suffix(ending)) for ending in ENDINGS if path.with_suffix(ending).is_file()]
    return found + [{'name': file.name, 'language': language, 'path': str(file)} for language, file in named + plain]


def _tracks(path):
    from ..transfer_safety import ffprobe_command
    try:
        answer = subprocess.run(
            [ffprobe_command(), '-v', 'error', '-select_streams', 's', '-show_entries',
             'stream=index:stream_disposition=forced:stream_tags=language,title', '-of', 'json', str(path)],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
            **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
        return json.loads(answer.stdout.decode('utf-8', 'replace')).get('streams') or []
    except Exception as exc:
        logger.warning('The subtitles inside a video could not be listed: %s', exc)
        return []
