"""Supervised transfers of freshly resolved streams with isolated partial files."""
import asyncio
from dataclasses import dataclass
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import sys
import signal
import subprocess
import json
import time
from collections import deque
from typing import Optional
from urllib.parse import urlsplit

from .models import catalog_owner, owns_catalog_item
from .mpv import StreamProxy
from .transfer_safety import DownloadError, IntegrityError, LocalTransferError


def downloader_command():
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    executable = shutil.which("yt-dlp")
    if executable:
        return [executable]
    raise LocalTransferError('Install download support: python -m pip install ".[download]"')


def check_download_tools():
    command = downloader_command()
    if not shutil.which("ffmpeg"):
        raise LocalTransferError("Install ffmpeg and add it to PATH before downloading.")
    if not shutil.which("ffprobe"):
        ffmpeg = shutil.which("ffmpeg")
        sibling = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if not sibling.is_file():
            raise LocalTransferError("Install FFprobe with FFmpeg and add it to PATH before downloading.")
    return command


def safe_name(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", str(value)).strip(" .")
    value = value[:120].rstrip(' .') or 'Untitled'
    if re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', value):
        value = '_' + value
    return value


def available_download_qualities(quality_labels):
    qualities = set()
    for label in quality_labels:
        qualities.update(value + 'p' for value in
                         re.findall(r'(?<!\d)(240|360|480|720|1080)p', str(label), re.I))
    return sorted(qualities, key=lambda value: int(value[:-1]), reverse=True)


def order_servers(servers, quality):
    """Closest quality first, never above the preference while a lower one exists; file hosts last."""
    from .streams import rank_servers
    return rank_servers(servers, quality)


def download_stem(title, catalog_url):
    return safe_name(title)


def media_title(show_title, season_number=None, episode_number=None, season_part=None):
    if episode_number is None:
        return safe_name(show_title)
    try:
        season = f'{int(season_number):02d}'
    except (TypeError, ValueError):
        season = str(season_number or '?')
    try:
        number = float(str(episode_number))
        episode = f'{int(number):02d}' if number.is_integer() else str(episode_number)
    except ValueError:
        episode = str(episode_number)
    part = ' ' + str(season_part).strip() if season_part else ''
    suffix = f' S{season}E{episode}{part}'
    return safe_name(safe_name(show_title)[:max(1, 120 - len(suffix))] + suffix)


MEDIA_EXTENSIONS = ('mp4', 'mkv', 'webm', 'm4v', 'ts', 'mov')


def redact_reason(message):
    message = ''.join(ch for ch in message if ch.isprintable() or ch in '\n\t')
    return re.sub(r'https?://[^\s\]\[<>"\']+',
                  lambda match: f'{urlsplit(match.group()).scheme}://{urlsplit(match.group()).hostname}/<redacted>',
                  message)


def partial_root(directory, title):
    return Path(directory) / '.partial' / hashlib.sha256(safe_name(title).casefold().encode()).hexdigest()[:16]


@dataclass
class DownloadResult:
    path: Optional[Path]
    skipped: bool = False
    integrity: Optional[dict] = None


async def download_stream(url, directory, title, catalog_url, on_progress=None, *, stall_timeout=90, manager='builtin',
                          quality='best', speed='unlimited', recover_existing=False, keep_partials=False):
    """Reject concurrent writers to the same catalog item, across processes."""
    directory = Path(directory).expanduser().resolve()
    lock_dir = partial_root(directory, title)
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / "download.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LocalTransferError("This item is already downloading in another session.") from exc
        try:
            owner = lock_dir / 'owner.json'
            identity = catalog_owner(catalog_url)
            try:
                state = json.loads(owner.read_text(encoding='utf-8'))
                state['identity']
            except (OSError, ValueError, KeyError, TypeError):
                state = {'identity': identity}
            # The queue gives different titles different names, so an explicit retry
            # here means the site reworded this item's page address.
            if not owns_catalog_item(state['identity'], catalog_url) and not recover_existing:
                raise LocalTransferError('A different catalog item uses this filename. Choose a separate destination.')
            state['identity'] = identity
            temporary = owner.with_suffix('.tmp')
            temporary.write_text(json.dumps(state), encoding='utf-8')
            temporary.replace(owner)
            result = await _download_stream(url, directory, title, catalog_url, on_progress, stall_timeout, manager,
                                            quality, speed, recover_existing)
            completed = {'name': result.path.name, 'bytes': result.path.stat().st_size}
            if result.integrity:
                completed.update(result.integrity)
            state['completed'] = completed
            temporary.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            temporary.replace(owner)
            if not result.skipped and not keep_partials:
                clean_partials(lock_dir)
            return result
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def clean_partials(root):
    """After a verified download, drop its fragments; recovered copies always stay."""
    for entry in list(root.iterdir()):
        if entry.is_dir() and entry.name != 'recovered':
            shutil.rmtree(entry, ignore_errors=True)


def staged_media(staging, stem):
    return next((path for path in (staging / f'{stem}.{ext}' for ext in MEDIA_EXTENSIONS)
                 if path.is_file() and path.stat().st_size), None)


def is_processing(message):
    """FFmpeg merge/repair steps are silent for minutes; that is not a stall."""
    return message.startswith(('[Merger]', '[Fixup', '[MoveFiles]', '[ffmpeg]', '[VideoRemuxer]'))


async def _download_stream(url, directory, title, catalog_url, on_progress=None, stall_timeout=90, manager='builtin',
                           quality='best', speed='unlimited', recover_existing=False):
    """Delegate transfer/fragment resume to yt-dlp; never rename partials ourselves.

    Finished output is verified in a hidden staging folder and only then moved to
    the media folder, so a rejected file can never block the next server.

    A hidden catalog identity protects a clean output name. Each upstream resource gets
    its own partial directory so alternate servers cannot append incompatible data.
    No signed URL or request header is persisted by this module.
    """
    command = check_download_tools()
    from .validation import validate_http_url, safe_output_path
    try:
        url_text = validate_http_url(str(url), allow_loopback=True)
    except ValueError as exc:
        raise DownloadError(str(exc)) from exc
    directory = safe_output_path(directory, '.')
    directory.mkdir(parents=True, exist_ok=True)
    from .transfer_safety import check_space
    check_space(directory)
    stem = download_stem(title, catalog_url)
    owner_path = partial_root(directory, title) / 'owner.json'
    # Only recognize media outputs, never .part, .ytdl or empty files.
    for ext in MEDIA_EXTENSIONS:
        path = directory / (stem + "." + ext)
        if path.is_file() and path.stat().st_size:
            try:
                state = json.loads(owner_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                state = {}
            expected = state.get('completed') or {}
            matches = expected.get('name') == path.name and expected.get('bytes') == path.stat().st_size
            if not matches and not recover_existing:
                raise LocalTransferError('Existing file is unverified or has changed. Move it before downloading again.')
            if matches:
                from .transfer_safety import validate_media
                if on_progress:
                    on_progress('Checking the existing file')
                try:
                    await validate_media(path, expected_size=path.stat().st_size,
                                         expected_duration=expected.get('duration') or 0,
                                         expected_hash=expected.get('sha256'))
                    return DownloadResult(path, skipped=True)
                except Exception:
                    if not recover_existing:
                        raise
            recovery = partial_root(directory, title) / 'recovered'
            recovery.mkdir(parents=True, exist_ok=True)
            preserved = recovery / f'{time.time_ns()}-{path.name}'
            path.replace(preserved)
            if on_progress:
                on_progress('Preserved conflicting file; starting a clean retry')
    resource = urlsplit(str(url))
    # Include the query: it may select different bytes/quality, not just a token.
    # Only a hash is persisted. Cross-URL resume needs upstream validators.
    source_id = hashlib.sha256((resource.netloc + resource.path +
        ('?' + resource.query if resource.query else '')).encode()).hexdigest()[:16]
    partial_dir = partial_root(directory, title) / source_id
    partial_dir.mkdir(parents=True, exist_ok=True)
    headers = dict(getattr(url, "headers", {}) or {})
    referer = getattr(url, "referer", "") or headers.get("Referer", "")
    proxy = StreamProxy(str(url), referer=referer,
                        user_agent=headers.get("User-Agent", ""), headers=headers)
    process = None
    final_path = None
    diagnostics = deque(maxlen=20)
    try:
        local_url = proxy.start()
        from .transfer_safety import probe_source, validate_media
        # Blocking network I/O must not freeze the other downloads or cancellation.
        entity = await asyncio.to_thread(probe_source, local_url)
        trusted = entity['kind'] == 'direct' and entity.get('size', 0) > 0
        entity_file = partial_dir / 'entity.json'
        previous = json.loads(entity_file.read_text(encoding='utf-8')) if entity_file.exists() else None
        reusable = trusted and (previous is None or previous == entity)
        if entity['kind'] == 'hls' or not reusable:
            for suffix in ('.part', '.ytdl'):
                for partial in partial_dir.glob('*' + suffix):
                    partial.unlink(missing_ok=True)
        entity_file.write_text(json.dumps(entity), encoding='utf-8')
        staging = partial_dir / 'ready'
        staging.mkdir(exist_ok=True)

        async def publish(path):
            if on_progress:
                on_progress('100% · Verifying file')
            try:
                media = await validate_media(path, expected_size=entity.get('size') or 0)
            except IntegrityError:
                path.unlink(missing_ok=True)
                raise
            target = directory / path.name
            if target.exists():
                raise LocalTransferError('A file with this name appeared during the download. Move it, then retry.')
            path.rename(target)
            return DownloadResult(target, integrity=media)

        # The app may have closed while a finished transfer was being verified.
        waiting = staged_media(staging, stem)
        if waiting is not None:
            if reusable and waiting.stat().st_size == entity['size']:
                return await publish(waiting)
            waiting.unlink()
        started = sum(path.stat().st_size for path in partial_dir.glob('*.part'))
        check_space(directory, max(0, (entity.get('size') or 0) - started))
        # Escape literal percent signs in the directory/title, which yt-dlp
        # otherwise interprets as output-template expressions.
        template = stem.replace("%", "%%") + ".%(ext)s"
        format_sort = {
            '1080p': 'res:1080',
            '720p': 'res:720',
            '480p': 'res:480',
            '360p': 'res:360',
            '240p': 'res:240',
        }.get(quality)
        speed_bytes = {
            '2MB/s': '2M',
            '5MB/s': '5M',
            '10MB/s': '10M',
            'unlimited': None,
        }.get(speed)
        command += ["--ignore-config", "--no-playlist", "--no-simulate",
                    "--force-generic-extractor",
                    *([] if format_sort is None else ["--format-sort", format_sort]),
                    *([] if speed_bytes is None else ["--limit-rate", speed_bytes]),
                    "--continue", "--no-overwrites", "--no-colors", "--newline", "--encoding", "utf-8",
                    "--socket-timeout", "15", "--retries", "3", "--fragment-retries", "3",
                    # Native fragment workers each have their own rate limiter.
                    # Keep limited jobs serial so the saved cap stays aggregate.
                    "--abort-on-unavailable-fragments", "--concurrent-fragments",
                    "4" if speed_bytes is None else "1",
                    "--downloader", "dash,m3u8:native",
                    "--paths", "home:" + str(staging),
                    "--paths", "temp:" + str(partial_dir), "--output", template,
                    "--print", "after_move:CINEMA_FILE:%(filepath)s",
                    "--progress", "--progress-template",
                    "download:CINEMA_PROGRESS:%(progress._percent_str)s %(progress._speed_str)s ETA %(progress._eta_str)s",
                    "--", local_url]
        if manager == 'aria2c':
            from .managers import detected_managers, direct_file
            if 'aria2c' in detected_managers() and direct_file(url):
                command[-2:-2] = ['--downloader', 'http,https:aria2c', '--downloader-args',
                                  'aria2c:--max-connection-per-server=4 --split=4 --summary-interval=1']
                if on_progress:
                    on_progress('Delegated direct transfer to aria2c through the protected proxy')
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            limit=1024 * 1024, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
               if os.name == "nt" else {"start_new_session": True}))
        processing = False
        while True:
            try:
                line = await asyncio.wait_for(process.stdout.readline(),
                                              timeout=max(stall_timeout, 900) if processing else stall_timeout)
            except asyncio.TimeoutError as exc:
                raise DownloadError("Transfer stalled without progress; partial files were retained.") from exc
            if not line:
                break
            message = line.decode("utf-8", errors="replace").strip()
            processing = is_processing(message)
            if processing and on_progress:
                on_progress('100% · Processing video')
            if message.startswith("CINEMA_FILE:"):
                final_path = Path(message.partition(":")[2]).resolve()
            elif message.startswith("CINEMA_PROGRESS:") and on_progress:
                check_space(directory)
                on_progress(message.partition(":")[2])
            elif message:
                diagnostics.append(redact_reason(message))
                if manager == 'aria2c' and on_progress:
                    match = re.search(r'\((\d+)%\)', message)
                    if match:
                        on_progress(match[1] + '% · aria2c ' + redact_reason(message))
        returncode = await process.wait()
        if returncode:
            reason = '\n'.join(line for line in diagnostics if 'ERROR' in line.upper()) or '\n'.join(list(diagnostics)[-4:])
            if proxy.last_error:
                reason += '\nUpstream proxy: ' + redact_reason(proxy.last_error)
            from .diagnostics import log_event
            log_event('download', 'yt-dlp transfer failed', 'error',
                      title=title, reason=reason)
            if re.search(r'No space left|Errno 28|not enough space', reason, re.I):
                raise LocalTransferError('The disk is full. Free space or change the media folder in /settings.')
            raise DownloadError(f"yt-dlp exited with code {returncode}: {reason or 'No diagnostic output.'}")
        if (not final_path or final_path.parent != staging.resolve() or
                not final_path.name.startswith(stem + ".") or
                not final_path.is_file() or not final_path.stat().st_size):
            raise DownloadError("Downloader did not report a completed media file.")
        return await publish(final_path)
    finally:
        # asyncio cancellation (including Ctrl+C) must finish the child before
        # stopping the proxy; partial files remain available for a later retry.
        if process and process.returncode is None:
            from .transfer_safety import terminate_tree
            await terminate_tree(process)
        await asyncio.to_thread(proxy.stop)


async def download_catalog_item(scraper, item, directory, title, on_progress=None):
    """Fresh catalog resolution, transfer fallback, then one bounded link refresh.

    Queue records contain catalog pages only. Never cache a signed stream as a job.
    Each transfer retains its own host/path partial directory.
    """
    from .processor import ServerProcessor, StreamURL
    quality = item.get('quality') or 'best'
    attempts = 0
    reasons = []
    failures = []
    for refresh in range(2):
        servers = await asyncio.to_thread(scraper.fetch_episode_servers, {"url": item["url"]})
        for server in order_servers(servers or [], quality):
            try:
                if on_progress:
                    on_progress(("Resolving " if not refresh else "Refreshing ") + str(server.get('name') or 'server'))
                processor = ServerProcessor()
                try:
                    video = server.get("video_url") or await asyncio.to_thread(
                        processor.extract, server.get("embed_url"), scraper.base_url, quality)
                finally:
                    processor.session.close()
                if not video:
                    reasons.append(redact_reason(f"{server.get('name', 'Server')}: {processor.last_error or 'extractor did not find a media URL'}"))
                    continue
                manager = item.get('manager') or 'builtin'
                if manager == 'idm':
                    from .managers import idm_eligible, send_to_idm
                    if idm_eligible(video):
                        await asyncio.to_thread(send_to_idm, video, directory, title)
                        return DownloadResult(None)
                    if on_progress:
                        on_progress('IDM ineligible (HLS, headers or signed URL); using built-in transfer')
                if not getattr(video, "referer", ""):
                    address = str(video).lower()
                    referer = ("https://down.vidtube.one/" if any(key in address for key in
                        ("vidtube", "cdn-video", "serv-stream")) else
                        "https://updown.cam/" if "gamescdn" in address or "updown" in address else
                        "https://uqload.net/" if "uqload" in address else server.get("embed_url") or scraper.base_url)
                    video = StreamURL(str(video), referer, getattr(video, "headers", {}))
                attempts += 1
                return await download_stream(video, directory, title, item["url"], on_progress, manager=manager,
                                             quality=quality,
                                             speed=item.get('speed') or 'unlimited',
                                             recover_existing=bool(item.get('recover_existing')),
                                             **({'keep_partials': True} if item.get('keep_partials') else {}))
            except LocalTransferError:
                # Disk, tool and filename problems are the same for every server.
                raise
            except Exception as exc:
                failures.append(redact_reason(f"{server.get('name', 'Server')}: {exc}"))
                from .diagnostics import log_event
                log_event('scraper', 'Provider resolution or transfer failed', 'warning',
                          server=server.get('name', 'Server'), error=str(exc))
                if on_progress:
                    on_progress("Server failed; trying another source")
                continue
    if not failures and not reasons:
        raise DownloadError('No download servers were found for this title. '
                            'Its page may be unavailable right now; check your connection and retry later.')
    raise DownloadError(f"No server could deliver this title ({attempts} transfer attempts).\n" + '\n'.join((failures + reasons)[-4:]))
