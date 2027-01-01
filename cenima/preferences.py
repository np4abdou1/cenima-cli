"""Every saved preference: its default value and what counts as valid."""
import re
import shlex
from pathlib import Path
from typing import Any, Callable, NamedTuple

from .config import DEFAULT_THEME, THEMES
from .providers import DEFAULT, PROVIDERS
from .streams import ACCEPTED_QUALITIES

# Version 2 is the first whose player options really reach mpv. Values saved by
# earlier releases were never applied or chosen, so they must not start acting now.
SETTINGS_VERSION = 2
NEVER_APPLIED = ('fullscreen', 'hwdec')

SERVERS = ('auto', 'VideoTube', 'UpDown', 'OkStream')
SPEEDS = ('unlimited', '10MB/s', '5MB/s', '2MB/s')
SUBTITLE_SCALE = {'small': 0.75, 'normal': 1.0, 'large': 1.4}
# cenima-cli needs these itself to follow playback and to reach the servers.
RESERVED_MPV_OPTIONS = ('input-ipc-server', 'terminal', 'no-terminal', 'ytdl', 'no-ytdl', 'referrer',
                        'user-agent', 'http-header-fields', 'start', 'idle', 'keep-open', 'loop-file')


def _choice(*allowed):
    def check(value):
        if not isinstance(value, str) or value not in allowed:
            raise ValueError('must be one of: ' + ', '.join(item or '(none)' for item in allowed))
        return value
    return check


def _flag(value):
    if not isinstance(value, bool):
        raise ValueError('must be true or false')
    return value


def _whole(low, high):
    def check(value):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f'must be a whole number from {low} to {high}')
        return value
    return check


def _name(value):
    if not isinstance(value, str) or len(value.strip()) > 40 or not value.strip().isprintable():
        raise ValueError('must be text of at most 40 characters')
    return value.strip()


def _folder(value):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError('must be a folder path')
    return value


def _language(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z]{2,3}|', value):
        raise ValueError('must be a language code such as ar or en')
    return value.lower()


def check_mpv_option(option):
    match = re.fullmatch(r'--([a-z0-9][a-z0-9-]*)(=.*)?', str(option), re.S)
    if not match or not str(option).isprintable():
        raise ValueError(f'{option}: write options like --speed=1.25')
    if match[1] in RESERVED_MPV_OPTIONS:
        raise ValueError(f'--{match[1]} is managed by cenima-cli')
    return option


def _mpv_options(value):
    if not isinstance(value, list):
        raise ValueError('must be a list of mpv options')
    return [check_mpv_option(option) for option in value]


def parse_mpv_options(text):
    """Split what the user typed, keeping quoted values and Windows paths intact."""
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split, lexer.escape, lexer.commenters = True, '', ''
    return _mpv_options(list(lexer))


class Preference(NamedTuple):
    default: Any
    check: Callable


PREFERENCES = {
    'provider': Preference(DEFAULT, _choice(*(provider.id for provider in PROVIDERS))),
    # Streaming
    'stream_quality': Preference('best', _choice(*ACCEPTED_QUALITIES)),
    'ask_stream_quality': Preference(False, _flag),
    'preferred_server': Preference('auto', _choice(*SERVERS)),
    'auto_server': Preference(True, _flag),
    'autoplay_next': Preference(False, _flag),
    'skip_intro': Preference(True, _flag),
    'anime_intros': Preference(False, _flag),
    'intros_asked': Preference(False, _flag),  # The question was shown once, whatever the answer was
    # Player
    'fullscreen': Preference(False, _flag),
    'hwdec': Preference(False, _flag),
    'buffering': Preference('normal', _choice('normal', 'large')),
    'volume': Preference(100, _whole(0, 100)),
    'mpv_args': Preference([], _mpv_options),
    # Subtitles
    'subtitles': Preference(True, _flag),
    'subtitle_language': Preference('ar', _language),
    'subtitle_second_language': Preference('', _language),
    'online_subtitles': Preference(False, _flag),
    'subtitles_asked': Preference(False, _flag),  # The question was shown once, whatever the answer was
    'subtitle_size': Preference('normal', _choice(*SUBTITLE_SCALE)),
    # Downloads
    'download_dir': Preference(str(Path.home() / 'Downloads' / 'cenima-cli'), _folder),
    'download_quality': Preference('best', _choice(*ACCEPTED_QUALITIES)),
    'ask_download_quality': Preference(False, _flag),
    'download_subtitles': Preference('ask', _choice('ask', 'mine', 'no')),
    'download_speed': Preference('unlimited', _choice(*SPEEDS)),
    'download_concurrency': Preference(1, _whole(1, 3)),
    'clean_partials': Preference(True, _flag),
    # Appearance and general
    'theme': Preference(DEFAULT_THEME, _choice(*THEMES)),
    'animations': Preference(True, _flag),
    'user_name': Preference('', _name),
    'notifications': Preference(False, _flag),
    'check_updates': Preference(True, _flag),
    # Privacy
    'remember_history': Preference(True, _flag),
    'remember_searches': Preference(True, _flag),
}


def default(key):
    value = PREFERENCES[key].default
    return list(value) if isinstance(value, list) else value


def check(key, value):
    try:
        return PREFERENCES[key].check(value)
    except ValueError as exc:
        raise ValueError(f"Setting {key} {exc}.") from exc


def load_values(data):
    """Read a saved file; one damaged value falls back to its default without losing the others."""
    version = data.get('settings_version')
    current = isinstance(version, int) and version >= SETTINGS_VERSION
    values = {}
    for key in PREFERENCES:
        values[key] = default(key)
        if key not in data or (key in NEVER_APPLIED and not current):
            continue
        if key == 'mpv_args' and isinstance(data[key], list):
            for option in data[key]:
                try:
                    values[key].append(check_mpv_option(option))
                except ValueError:
                    continue
            continue
        try:
            values[key] = check(key, data[key])
        except ValueError:
            continue
    return values


def player_args(config, local_file=False):
    """mpv options for the saved preferences. Defaults add nothing, so mpv.conf still applies."""
    def value(key):
        found = getattr(config, key, None)
        try:
            return check(key, found)
        except ValueError:
            return default(key)
    args = []
    if value('fullscreen'):
        args.append('--fullscreen')
    if value('hwdec'):
        args.append('--hwdec=auto-safe')
    if value('volume') != default('volume'):
        args.append(f"--volume={value('volume')}")
    if value('buffering') == 'large' and not local_file:
        args += ['--cache=yes', '--demuxer-max-bytes=400MiB', '--demuxer-readahead-secs=300']
    if not value('subtitles'):
        args.append('--sid=no')
    if value('subtitle_size') != 'normal':
        args.append(f"--sub-scale={SUBTITLE_SCALE[value('subtitle_size')]}")
    return args + value('mpv_args')
