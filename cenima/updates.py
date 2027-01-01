"""Tells the user when a newer release is available. Nothing is installed from here."""
import json
import logging
import os
import re
import threading
import time
import urllib.request

from .atomic import atomic_write_json
from .config import __version__

logger = logging.getLogger(__name__)
LATEST_RELEASE = 'https://api.github.com/repos/np4abdou1/cenima-cli/releases/latest'
RELEASE_PAGE = 'https://github.com/np4abdou1/cenima-cli/releases/latest'
CHECK_EVERY = 12 * 3600
SCRIPTS = 'https://raw.githubusercontent.com/np4abdou1/cenima-cli/main/'


def version_numbers(text):
    """'v0.2.1' -> (0, 2, 1); None for anything else, such as a test release."""
    match = re.fullmatch(r'v?(\d+(?:\.\d+){0,3})', str(text).strip())
    if not match:
        return None
    numbers = [int(part) for part in match[1].split('.')]
    return tuple(numbers + [0] * (4 - len(numbers)))


def update_command():
    """The install script also updates an existing installation."""
    if os.name == 'nt':
        return f'irm {SCRIPTS}install.ps1 | iex'
    return f'curl -fsSL {SCRIPTS}install.sh | bash'


def fetch_latest():
    request = urllib.request.Request(LATEST_RELEASE, headers={'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode('utf-8'))['tag_name']


class UpdateChecker:
    """Remembers the latest release, so that the home screen never waits for the network."""

    def __init__(self, path, fetch=fetch_latest, current=__version__):
        self.path, self.fetch, self.current = path, fetch, current
        self._thread = None
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            self.latest, self.checked = str(data['latest']), float(data['checked'])
        except (OSError, ValueError, KeyError, TypeError):
            self.latest, self.checked = '', 0.0

    @property
    def available(self):
        """The newer version as text, or ''."""
        latest, current = version_numbers(self.latest), version_numbers(self.current)
        return self.latest.strip().lstrip('v') if latest and current and latest > current else ''

    def check(self):
        """Ask GitHub now. Returns False when it could not be reached."""
        try:
            latest = self.fetch()
        except Exception as exc:  # No connection, a rate limit or an unexpected answer.
            logger.debug('Update check failed: %s', type(exc).__name__)
            return False
        if version_numbers(latest) is None:
            return False
        self.latest, self.checked = str(latest), time.time()
        try:
            atomic_write_json(self.path, {'latest': self.latest, 'checked': self.checked})
        except OSError as exc:
            logger.debug('Could not remember the latest version: %s', exc)
        return True

    def check_in_background(self):
        if self._thread or 0 <= time.time() - self.checked < CHECK_EVERY:
            return
        self._thread = threading.Thread(target=self.check, daemon=True)
        self._thread.start()
