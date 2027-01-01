"""Small, cached requests to public services that need no key. Nothing personal is ever sent."""
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from curl_cffi import requests

from .config import __version__
from .validation import validate_http_url

DAY = 24 * 3600
MAX_JSON = 8 * 1024 * 1024
KEEP_SECONDS = 60 * DAY


def fetch(url, limit, timeout=10):
    """The body of an https address. Too large, too slow or refused raises an error."""
    if not validate_http_url(url).startswith('https://'):
        raise ValueError('Only secure addresses are used.')
    response = requests.get(url, timeout=timeout, stream=True, headers={'User-Agent': f'cenima-cli/{__version__}'})
    try:
        if response.status_code != 200:
            raise ConnectionError(f'HTTP {response.status_code}')
        body = bytearray()
        for chunk in response.iter_content():
            if len(chunk) > limit - len(body):
                raise ValueError('The answer is too large.')
            body.extend(chunk)
        return bytes(body)
    finally:
        response.close()


def write_file(path, body):
    """Another window never sees a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), suffix='.tmp')
    try:
        with os.fdopen(handle, 'wb') as output:
            output.write(body)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


def cached_json(url, folder, max_age=DAY, timeout=10):
    """Ask once a day; an older answer is better than none when the service is down."""
    path = Path(folder) / (hashlib.sha256(url.encode()).hexdigest()[:32] + '.json')
    try:
        saved, age = json.loads(path.read_text(encoding='utf-8')), time.time() - path.stat().st_mtime
    except (OSError, ValueError):
        saved, age = None, None
    if saved is not None and age < max_age:
        return saved
    try:
        body = fetch(url, MAX_JSON, timeout)
        value = json.loads(body.decode('utf-8'))
    except Exception:
        if saved is not None:
            return saved
        raise
    try:
        write_file(path, body)
    except OSError:
        pass  # A full disk must not hide the answer.
    return value


def remove_old(folder, keep=KEEP_SECONDS):
    """Drop cached answers and subtitles that were not used for a long time."""
    try:
        paths = list(Path(folder).iterdir())
    except OSError:
        return
    for path in paths:
        try:
            if path.suffix in ('.json', '.srt', '.vtt', '.ass', '.tmp') and time.time() - path.stat().st_mtime > keep:
                path.unlink()
        except OSError:
            continue
