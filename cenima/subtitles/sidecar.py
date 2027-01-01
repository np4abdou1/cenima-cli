"""Subtitle files beside a downloaded video, named like it: "Title S01E01.en.srt"."""
import json
import logging
import os
import subprocess
from pathlib import Path

from ..public_data import write_file
from .languages import NAMES, normalize_language

logger = logging.getLogger(__name__)
ENDINGS = ('.srt', '.vtt', '.ass', '.ssa')


def beside(video):
    """[(language, path)] of the subtitle files that belong to exactly this video."""
    video, found = Path(video), []
    start = os.path.normcase(video.stem + '.')
    try:
        entries = sorted(video.parent.iterdir())
    except OSError:
        return []
    for path in entries:
        if path.suffix.lower() not in ENDINGS or not os.path.normcase(path.name).startswith(start):
            continue
        # "Film.2.en.srt" belongs to "Film.2", not to "Film".
        language = normalize_language(path.name[len(start):-len(path.suffix)])
        if language in NAMES and '.' not in path.name[len(start):-len(path.suffix)] and path.is_file():
            found.append((language, path))
    return found


def place(subtitle, video, language, replace=False):
    """Copy a checked subtitle beside its video. A file that is already there stays unless ``replace``."""
    subtitle, video, language = Path(subtitle), Path(video), normalize_language(language)
    if language not in NAMES:
        raise ValueError('The language of this subtitle is not known.')
    if not video.is_file():
        raise ValueError('The video is no longer there.')
    old = [path for code, path in beside(video) if code == language]
    if old and not replace:
        return old[0]
    target = write_file(video.parent / f'{video.stem}.{language}{subtitle.suffix.lower()}', subtitle.read_bytes())
    for path in old:
        if os.path.normcase(path.name) != os.path.normcase(target.name):
            path.unlink()
    return target


def follow(source, destination):
    """After a video was moved or renamed, bring its subtitles along. Never replaces another file."""
    source, destination = Path(source), Path(destination)
    if source == destination or _shared(source):
        return
    for _, path in beside(source):
        target = destination.parent / (destination.stem + path.name[len(source.stem):])
        try:
            if not target.exists():
                write_file(target, path.read_bytes())
            elif target.read_bytes() != path.read_bytes():
                continue
            path.unlink()
        except OSError as exc:
            logger.warning('A subtitle file stayed behind: %s', exc)


def remove(video):
    """Delete the subtitles of a video that was just deleted."""
    if _shared(video):
        return
    for _, path in beside(video):
        try:
            path.unlink()
        except OSError as exc:
            logger.warning('A subtitle file was not deleted: %s', exc)


def _shared(video):
    """Another video with the same name still uses these files, for example "Film.mkv" beside "Film.mp4"."""
    from ..download import MEDIA_EXTENSIONS
    video = Path(video)
    return any(path.is_file() for path in (video.with_name(f'{video.stem}.{ending}') for ending in MEDIA_EXTENSIONS))


def frame_rate(video):
    """Pictures per second, which helps to choose a subtitle; None when it cannot be read."""
    from ..transfer_safety import ffprobe_command
    try:
        answer = subprocess.run(
            [ffprobe_command(), '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=avg_frame_rate',
             '-of', 'json', str(video)], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
            **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
        top, _, bottom = json.loads(answer.stdout)['streams'][0]['avg_frame_rate'].partition('/')
        return float(top) / float(bottom or 1) or None
    except Exception:
        return None
