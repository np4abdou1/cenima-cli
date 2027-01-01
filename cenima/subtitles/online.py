"""Subtitles from the public OpenSubtitles services made for Stremio, with a second one as backup. No key is needed."""
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

from ..public_data import cached_json, fetch, write_file
from .adverts import without_adverts
from .languages import MAIN, normalize_language

logger = logging.getLogger(__name__)
SERVICE = 'https://opensubtitles-v3.strem.io/subtitles'
FILE_HOST = 'strem.io'
BACKUP = 'https://opensubtitles.stremio.homes/'  # Other people, the same files and numbers
BACKUP_CODES = {'pt': ('pt-br', 'pt-pt')}         # Its own names for languages
INCLUDED = 'https://archive.org/download/'  # Files that came with the video
MAX_SUBTITLE = 3 * 1024 * 1024
# Older files in these languages often use the Windows encoding of their region.
OLD_ENCODINGS = {'ar': 'cp1256', 'fa': 'cp1256', 'tr': 'cp1254', 'el': 'cp1253', 'he': 'cp1255', 'ru': 'cp1251',
                 'uk': 'cp1251', 'bg': 'cp1251', 'pl': 'cp1250', 'cs': 'cp1250', 'hu': 'cp1250', 'ro': 'cp1250',
                 'hr': 'cp1250'}


class SubtitleFile(NamedTuple):
    id: str
    url: str
    language: str
    release: str = ''
    fps: Optional[float] = None
    origin: str = ''  # 'included' with the video, or made by a computer: 'automatic'


def usable_url(url):
    """The service only hands out files on its own secure hosts."""
    if str(url or '').startswith((INCLUDED, BACKUP + 'sub.vtt/?')):
        return True
    parts = urlsplit(str(url or ''))
    host = (parts.hostname or '').lower()
    return parts.scheme == 'https' and (host == FILE_HOST or host.endswith('.' + FILE_HOST))


def search(imdb, episode, cache):
    """Every subtitle of a film, or of one ``(season, episode)``, in the order of the service."""
    path = f'series/{imdb}:{episode[0]}:{episode[1]}' if episode else f'movie/{imdb}'
    try:
        files = _files(cached_json(f'{SERVICE}/{path}.json', cache))
    except Exception as exc:
        logger.warning('The subtitle service failed, so the backup is asked: %s', exc)
        return _backup(path, cache)
    if not files:
        try:
            return _backup(path, cache)
        except Exception as exc:
            logger.debug('The backup subtitle service failed: %s', exc)
    return files


def _backup(path, cache):
    # It accepts at most ten languages.
    codes = '%7C'.join(code for language in MAIN for code in BACKUP_CODES.get(language, (language,)))
    return _files(cached_json(f'{BACKUP}{codes}/ai-translated=false%7Cfrom=all%7Cauto-adjustment=false/subtitles/{path}.json',
                              cache))


def _files(answer):
    files, seen = [], set()
    for entry in answer.get('subtitles') or []:
        language, url = normalize_language(entry.get('lang')), entry.get('url')
        if not language or not usable_url(url) or url in seen:
            continue
        seen.add(url)
        rate = entry.get('fpsMilli')
        release = ' '.join(str(entry.get('movieReleaseName') or entry.get('subtitleFileName') or entry.get('title') or '').split())
        files.append(SubtitleFile(str(entry.get('sub_id') or entry.get('id') or url), url, language, release[:150],
                                  rate / 1000 if isinstance(rate, (int, float)) and rate > 0 else None))
    return files


def source_kind(text):
    """Releases from one kind of source usually have the same timing."""
    for kind, pattern in (('cam', r'\b(?:hd)?cam(?:rip)?\b|\bhd-?ts\b|telesync'),
                          ('bluray', r'blu-?ray|\bb[dr]-?rip\b|\bbdremux\b'),
                          ('web', r'\bweb\b|web-?dl|web-?rip|\b(?:amzn|nf|hmax|dsnp|atvp)\b'), ('tv', r'hdtv'), ('dvd', r'dvd')):
        if re.search(pattern, str(text or ''), re.I):
            return kind
    return None


def _group(release):
    match = re.search(r'-([A-Za-z0-9]{2,20})(?:\[[^\]]*\])?(?:\.\w{2,4})?$', str(release or ''))
    return match[1].casefold() if match else None


def rank(files, quality='', like='', fps=None):
    """Likely matching timing first: the release used before, the same source, then the frame rate."""
    source, group = source_kind(quality), _group(like)

    def key(item):
        same_rate = abs(item.fps - fps) < 0.05 if item.fps and fps else None
        # Files of the video itself have its timing; those of a computer have many mistakes.
        return ({'included': 0, '': 1}.get(item.origin, 2), not (group and _group(item.release) == group),
                {True: 0, None: 1, False: 2}[None if not source or not source_kind(item.release)
                                             else source_kind(item.release) == source],
                {True: 0, None: 1, False: 2}[same_rate])
    return sorted(files, key=key)


def readable_subtitle(body, language=''):
    """(text, file ending) of a real SRT, VTT or ASS file; error pages and other files are refused."""
    if body[:2] in (b'\xff\xfe', b'\xfe\xff'):
        encodings = ('utf-16',)
    else:
        encodings = ('utf-8-sig', OLD_ENCODINGS.get(normalize_language(language), 'cp1252'), 'latin-1')
    text = None
    for encoding in encodings:
        try:
            text = body.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    text = (text or '').lstrip('\ufeff \r\n\t')
    if '\0' in text or re.match(r'<(?:!doctype|html|\?xml)', text, re.I):
        text = ''
    if text.startswith('WEBVTT') and '-->' in text:
        return text, 'vtt'
    if re.match(r'\[Script Info\]', text, re.I) and re.search(r'^Dialogue:', text, re.M):
        return text, 'ass'
    if re.search(r'\d+:\d\d:\d\d[,.]\d+\s*-->\s*\d+:\d\d:\d\d', text):
        return text, 'srt'
    raise ValueError('This is not a subtitle file that can be shown.')


def _store(name, body, language, folder, adverts=True):
    text, ending = readable_subtitle(body, language)
    if not adverts:
        text = without_adverts(text, ending)
    return write_file(Path(folder) / f'{name}.{ending}', text.encode('utf-8'))


def download(item, folder):
    """The local copy of one subtitle. Its name never comes from the service."""
    if not usable_url(item.url):
        raise ValueError('This subtitle has an unexpected address.')
    language = normalize_language(item.language) or 'und'
    name = f"{hashlib.sha256(item.url.encode()).hexdigest()[:32]}.{language}"
    for ending in ('srt', 'vtt', 'ass'):
        path = Path(folder) / f'{name}.{ending}'
        if path.is_file():
            path.touch()
            return path
    return _store(name, _body(item, language), language, folder, adverts=False)


def _body(item, language):
    try:
        return fetch(item.url, MAX_SUBTITLE)
    except Exception:
        if not item.id.isdigit() or item.url.startswith((BACKUP, INCLUDED)):
            raise
        code = BACKUP_CODES.get(language, (language,))[0]
        return fetch(f'{BACKUP}sub.vtt/?lang_code={code}&sub_id={item.id}', MAX_SUBTITLE)


def local_copy(path, language, folder):
    """A file of the user, as readable UTF-8. The original is never changed."""
    path = Path(path).expanduser()
    if path.suffix.lower() not in ('.srt', '.vtt', '.ass', '.ssa', '.txt'):
        raise ValueError('Choose an .srt, .vtt or .ass file.')
    if path.stat().st_size > MAX_SUBTITLE:
        raise ValueError('This file is too large to be a subtitle.')
    name = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:32] + '.local'
    return _store(name, path.read_bytes(), language, folder)


def saved_file(data):
    """A choice read from disk, or None when it is damaged."""
    try:
        item = SubtitleFile(str(data['id']), str(data['url']), normalize_language(data['language']),
                            str(data.get('release') or ''))
    except (KeyError, TypeError, AttributeError):
        return None
    return item if usable_url(item.url) and item.language else None


class SubtitleChoices:
    """What the user picked: a language per show, and a file with its delay per episode or film."""

    def __init__(self, path):
        import threading
        self.path = path
        self._lock = threading.Lock()

    def _load(self):
        from ..atomic import load_json_state
        return load_json_state(self.path, {})

    def show(self, key):
        """{'mode': 'language' | 'off', 'language': .., 'release': ..} or {}."""
        saved = self._load().get('show:' + str(key))
        return saved if isinstance(saved, dict) and saved.get('mode') in ('language', 'off') else {}

    def item(self, key):
        """{'file': {..}} or {'path': ..}, with an optional 'delay', or {}."""
        saved = self._load().get('item:' + str(key))
        return saved if isinstance(saved, dict) else {}

    def delay(self, key, subtitle):
        """Seconds the user moved this very subtitle for this video."""
        saved = self.item(key)
        value = saved.get('delay')
        known = saved.get('delay_for') == subtitle and isinstance(value, (int, float)) and abs(value) < 3600
        return float(value) if known else 0.0

    def choose_file(self, show, item, file):
        self._change({'show:' + show: {'mode': 'language', 'language': file.language, 'release': file.release},
                      'item:' + item: {'file': file._asdict()}}, keep_delay=True)

    def choose_path(self, item, path):
        self._change({'item:' + item: {'path': str(path)}}, keep_delay=True)

    def choose_track(self, show, item, video, number, language):
        """Subtitles inside one file. The next episodes use the same language."""
        self._change({'item:' + item: {'track': number, 'of': video, 'language': language},
                      **({} if language == 'und' else {
                          'show:' + show: {'mode': 'language', 'language': language, 'inside': True}})})

    def turn_off(self, show, item):
        self._change({'show:' + show: {'mode': 'off'}, 'item:' + item: None})

    def automatic(self, show, item):
        self._change({'show:' + show: None, 'item:' + item: None})

    def save_delay(self, item, subtitle, seconds):
        self._change({'item:' + item: {**self.item(item), 'delay': round(seconds, 2), 'delay_for': subtitle}})

    def _change(self, values, keep_delay=False):
        from ..atomic import atomic_write_json
        with self._lock:
            data = self._load()
            for key, value in values.items():
                old = data.pop(key, None)
                if value is None:
                    continue
                if keep_delay and key.startswith('item:') and isinstance(old, dict) and 'delay' in old:
                    value = {**value, 'delay': old['delay'], 'delay_for': old.get('delay_for')}
                data[key] = value
            atomic_write_json(self.path, data)
