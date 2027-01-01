"""Adds a subtitle to a video that is already playing, so searching never delays the start."""
import logging
import threading
import time
from typing import NamedTuple

from .languages import language_name, track_in

logger = logging.getLogger(__name__)
RAISED = 82  # Percent of the picture height: above two lines of text inside the picture.


class Found(NamedTuple):
    path: str
    language: str
    key: str            # Names this subtitle, so that a delay is only reused for the same one
    delay: float = 0.0


class SubtitleProblem(Exception):
    """Its text is shown in the player."""


class SubtitleLoader:
    """Runs beside one playback; the watcher calls it with its player connection.

    ``find(fps)`` runs in its own thread and returns Found or raises SubtitleProblem.
    """

    pauses = (5, 15)  # Seconds. While the video fills its buffer, a slow connection has no room for the search.

    def __init__(self, find, languages=(), raised=False, save_delay=None):
        self.find, self.languages, self.raised, self.save_delay = find, tuple(languages), raised, save_delay
        self._thread = None
        self._answer = None
        self._done = False
        self._loaded = None
        self._delay = self._changed = 0.0

    @classmethod
    def follow(cls, found, save_delay):
        """For subtitles the player opened itself: only remembers their delay."""
        loader = cls(None, save_delay=save_delay)
        loader._loaded, loader._delay, loader._changed = found, found.delay, found.delay
        return loader

    def connected(self, player):
        pass

    def message(self, player, args):
        pass

    def position(self, player, seconds):
        if self._loaded:
            self._follow_delay(player)
        elif self._done:
            return
        elif self._thread is None:
            self._start(player)
        elif self._answer is not None:
            self._done = True
            self._show(player, self._answer)

    def _start(self, player):
        # A track inside the video fits it best. Without languages the user chose one file, which wins.
        for language in self.languages[:1]:
            track = track_in(player.get_property('track-list'), language)
            if track:
                self._done = True
                player.command(['set_property', 'sid', track.get('id')])
                return
        fps = player.get_property('container-fps')
        self._thread = threading.Thread(target=self._search, args=(fps,), daemon=True, name='subtitles')
        self._thread.start()

    def _search(self, fps):
        answer = 'Subtitles could not be loaded'
        for pause in self.pauses + (None,):
            try:
                answer = self.find(fps if isinstance(fps, (int, float)) else None) or 'No subtitles were found'
            except SubtitleProblem as exc:
                answer = str(exc)
            except Exception as exc:
                logger.warning('Subtitles failed: %s', exc)
                if pause is not None:
                    time.sleep(pause)
                    continue
            break
        self._answer = answer

    def _show(self, player, answer):
        if not isinstance(answer, Found):
            player.command(['show-text', answer, 4000])
            return
        name = language_name(answer.language) if answer.language else 'Your'
        reply = player.command(['sub-add', str(answer.path), 'select', f'{name} subtitles', answer.language or 'und'])
        if not reply or reply.get('error') != 'success':
            player.command(['show-text', 'The subtitles could not be opened', 4000])
            return
        if self.raised:
            player.command(['set_property', 'sub-pos', RAISED])
        player.command(['set_property', 'sub-delay', answer.delay])
        self._loaded, self._delay, self._changed = answer, answer.delay, answer.delay
        player.command(['show-text', f'{name} subtitles · too early or late? Press z or Z', 5000])

    def _follow_delay(self, player):
        """Remember a delay set in the player once it stays the same for a moment."""
        delay = player.get_property('sub-delay')
        if not isinstance(delay, (int, float)) or self.save_delay is None:
            return
        settled, self._changed = abs(delay - self._changed) < 0.001, delay
        if settled and abs(delay - self._delay) >= 0.01:
            self._delay = delay
            self.save_delay(self._loaded.key, delay)
