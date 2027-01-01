"""Skipping a show's intro: the user marks it once in the player, later episodes skip it."""
import json
import logging
import re
import threading
import time

from .models import canonical_content_url

logger = logging.getLogger(__name__)
MESSAGE = 'cenima-intro'
LONGEST = 300  # A longer "intro" is almost certainly a mistake.
USUAL = 85     # Used by F5 while the show has no marked intro.
UNDO_SECONDS = 15
KEYS = ''.join(f'{key} script-message {MESSAGE} {action} ${{=time-pos}}\n'
               for key, action in (('F5', 'skip'), ('F6', 'start'), ('F7', 'end')))
MODES = {'auto': 'Automatically', 'key': 'Only when I press F5', 'off': 'Never'}


def clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes}:{seconds:02d}'


def parse_span(text):
    """'0:45-2:15' -> (45, 135)."""
    match = re.fullmatch(r'\s*(\d{1,3}):([0-5]\d)\s*(?:-|–|to)\s*(\d{1,3}):([0-5]\d)\s*', str(text))
    if not match:
        raise ValueError('Write the two times like 0:45-2:15')
    first, second, third, fourth = map(int, match.groups())
    return check_span(first * 60 + second, third * 60 + fourth)


def check_span(start, end):
    if end - start < 3:
        raise ValueError('The intro must end after it starts')
    if end - start > LONGEST:
        raise ValueError(f'An intro can be at most {LONGEST // 60} minutes long')
    return float(start), float(end)


class IntroStore:
    """One intro per show: {"start": s, "end": s, "mode": "auto" | "key" | "off"}."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, show_url):
        saved = self._load().get(canonical_content_url(show_url)) if show_url else None
        try:
            start, end = check_span(float(saved['start']), float(saved['end']))
            return {'start': start, 'end': end, 'mode': saved['mode'] if saved.get('mode') in MODES else 'auto'}
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def empty(self):
        return not self._load()

    def save(self, show_url, start, end, mode='auto'):
        self._change(show_url, {'start': round(start, 1), 'end': round(end, 1), 'mode': mode})

    def forget(self, show_url):
        self._change(show_url, None)

    def _change(self, show_url, value):
        from .atomic import atomic_write_json
        with self._lock:
            data = self._load()
            data.pop(canonical_content_url(show_url), None)
            if value:
                data[canonical_content_url(show_url)] = value
            atomic_write_json(self.path, data)


class IntroSkipper:
    """Runs beside one playback. The watcher calls it with its player connection."""

    pauses = (8,)  # Seconds. While the video fills its buffer, a slow connection has no room for the search.

    def __init__(self, store, show_url, automatic=True, find=None):
        """``find(duration)`` looks up (start, end) in its own thread, for a show without a marked intro."""
        self.store, self.show_url, self.automatic, self._find = store, show_url, automatic, find
        self.intro = store.get(show_url)
        self._marked_start = None
        self._skipped = None  # (position before the skip, position after it)
        self._done = False

    def connected(self, player):
        # "default" keeps a key the user has bound in input.conf.
        player.command(['define-section', MESSAGE, KEYS, 'default'])
        player.command(['enable-section', MESSAGE])

    def position(self, player, seconds):
        """Called with every new position; skips a known intro once per playback."""
        if self._find and self.automatic and not self.intro:
            self._look_up(player)
        intro = self.intro
        if self._done or not self.automatic or not intro or intro['mode'] != 'auto':
            return
        if intro['start'] <= seconds < intro['end'] - 2:
            self._done = True
            self._jump(player, seconds, intro['end'], 'Intro skipped · F5 to watch it')

    def _look_up(self, player):
        duration = player.get_property('duration')
        if isinstance(duration, (int, float)) and duration > 0:
            find, self._find = self._find, None
            threading.Thread(target=self._search, args=(find, duration), daemon=True, name='intro').start()

    def _search(self, find, duration):
        for pause in self.pauses + (None,):
            try:
                span = find(duration)
            except Exception as exc:
                logger.warning('The intro could not be looked up: %s', exc)
                if pause is not None:
                    time.sleep(pause)
                    continue
                return
            # The user may have marked the intro in the meantime.
            if span and not self.intro:
                self.intro = {'start': span[0], 'end': span[1], 'mode': 'auto'}
            return

    def message(self, player, args):
        if len(args) < 3 or args[0] != MESSAGE:
            return
        try:
            seconds = float(args[2])
        except ValueError:
            return  # Nothing is playing yet.
        if args[1] == 'start':
            self._marked_start = seconds
            self._show(player, f'Intro starts at {clock(seconds)} · press F7 where it ends')
        elif args[1] == 'end':
            self._mark_end(player, seconds)
        elif args[1] == 'skip':
            self._skip_or_undo(player, seconds)

    def _mark_end(self, player, seconds):
        if self._marked_start is None:
            self._show(player, 'Press F6 where the intro starts, then F7 where it ends')
            return
        try:
            start, end = check_span(self._marked_start, seconds)
            self.store.save(self.show_url, start, end)
        except (OSError, ValueError) as exc:
            self._show(player, f'Not saved: {exc}')
            return
        self.intro, self._marked_start, self._done = self.store.get(self.show_url), None, True
        self._show(player, f'Saved · {clock(start)} to {clock(end)} is skipped in every episode of this show')

    def _skip_or_undo(self, player, seconds):
        if self._skipped and 0 <= seconds - self._skipped[1] <= UNDO_SECONDS:
            before, self._skipped = self._skipped[0], None
            player.command(['set_property', 'time-pos', before])
            self._show(player, 'Intro not skipped')
            return
        length = self.intro['end'] - self.intro['start'] if self.intro else USUAL
        self._done = True
        self._jump(player, seconds, seconds + length, f'Skipped {clock(length)} · F5 to go back')

    def _jump(self, player, before, after, text):
        self._skipped = (before, after)
        player.command(['set_property', 'time-pos', after])
        self._show(player, text)

    @staticmethod
    def _show(player, text):
        player.command(['show-text', text, 4000])
