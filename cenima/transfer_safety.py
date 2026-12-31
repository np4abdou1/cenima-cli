"""Disk budgeting, entity checks and finite media validation for supervised transfers."""
import asyncio
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


class DownloadError(RuntimeError):
    pass


class LocalTransferError(DownloadError):
    """A local problem must not retry every CDN as though it were a network fault."""


class IntegrityError(DownloadError):
    pass


DISK_RESERVE = 256 * 1024 * 1024


def check_space(directory, remaining=0, reserve=DISK_RESERVE):
    free = shutil.disk_usage(directory).free
    required = max(0, int(remaining)) + reserve
    if free < required:
        raise LocalTransferError(f'Not enough disk space: {free // 1024**2} MiB free; '
                                 f'{required // 1024**2} MiB required including headroom. '
                                 'Free space or change the media folder in /settings.')
    return free


def ffprobe_command():
    command = shutil.which('ffprobe')
    if not command:
        ffmpeg = shutil.which('ffmpeg')
        sibling = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe') if ffmpeg else None
        command = str(sibling) if sibling and sibling.is_file() else None
    if not command:
        raise LocalTransferError('FFprobe is required to validate downloads. Install the full FFmpeg build and add its bin directory to PATH; run cinema-cli doctor.')
    return command


def _ranged_headers(local_url):
    with urlopen(Request(local_url, headers={'Range': 'bytes=0-0'}), timeout=20) as response:
        return response.headers


def _read_playlist(url):
    with urlopen(url, timeout=20) as playlist:
        body = playlist.read(8 * 1024 * 1024 + 1)
    if len(body) > 8 * 1024 * 1024:
        raise DownloadError('HLS playlist is unexpectedly large.')
    return body.decode('utf-8', errors='replace')


def probe_source(local_url):
    """Read headers through the existing TLS proxy, without saving signed URLs."""
    try:
        try:
            with urlopen(Request(local_url, method='HEAD'), timeout=20) as response:
                headers = response.headers
            # Some servers describe HEAD requests as a page although GET is a video.
            if 'text/html' in headers.get('Content-Type', '').lower():
                headers = _ranged_headers(local_url)
        except HTTPError as exc:
            exc.close()
            if exc.code not in (403, 404, 405, 501):
                raise
            headers = _ranged_headers(local_url)
        content_type = headers.get('Content-Type', '').lower()
        if 'text/html' in content_type:
            raise DownloadError('The server returned a web page instead of a video.')
        kind = 'hls' if 'mpegurl' in content_type or local_url.split('?')[0].endswith('.m3u8') else 'direct'
        size = headers.get('Content-Length') or '0'
        if headers.get('Content-Range'):
            size = headers['Content-Range'].rsplit('/', 1)[-1]
        size = int(size) if size.strip().isdigit() else 0
        etag = headers.get('ETag', '')
        etag = etag if etag and not etag.startswith('W/') else ''
        modified = headers.get('Last-Modified', '')
        try:
            parsedate_to_datetime(modified)
        except (ValueError, TypeError):
            modified = ''
        # Only finite playlists can complete. A master playlist lists qualities and
        # never carries the end marker itself, so check one of its variants.
        if kind == 'hls':
            text = _read_playlist(local_url)
            if '#EXT-X-STREAM-INF' in text:
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                start = next(i for i, line in enumerate(lines) if line.startswith('#EXT-X-STREAM-INF'))
                variant = next((line for line in lines[start:] if not line.startswith('#')), None)
                if variant is None:
                    raise DownloadError('HLS playlist lists no playable quality.')
                text = _read_playlist(urljoin(local_url, variant))
            if '#EXT-X-ENDLIST' not in text:
                raise DownloadError('Live or unbounded HLS streams are not supported; only finite VOD playlists can be downloaded.')
        return {'kind': kind, 'size': size if kind == 'direct' else 0,
                'etag': etag, 'last_modified': modified}
    except Exception as exc:
        raise DownloadError(f'Upstream preflight failed: {exc}') from exc


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def process_options():
    return ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
            if os.name == 'nt' else {'start_new_session': True})


class ProcessGuard:
    """Windows kill-on-close Job Object also catches children after parent exit."""
    def __init__(self, process):
        self.handle = None
        if os.name != 'nt':
            return
        import ctypes
        from ctypes import wintypes as w
        class Basic(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                ('flags', w.DWORD), ('min_working', ctypes.c_size_t), ('max_working', ctypes.c_size_t),
                ('active', w.DWORD), ('affinity', ctypes.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]
        class Extended(ctypes.Structure):
            _fields_ = [('basic', Basic), ('io', ctypes.c_ulonglong * 6),
                ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [w.LPVOID, w.LPCWSTR], w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
        kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        handle = kernel.CreateJobObjectW(None, None)
        information = Extended()
        information.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        child = None
        try:
            if not handle or not kernel.SetInformationJobObject(handle, 9, ctypes.byref(information), ctypes.sizeof(information)):
                raise ctypes.WinError(ctypes.get_last_error())
            child = kernel.OpenProcess(0x0100 | 0x0001, False, process.pid)
            if not child or not kernel.AssignProcessToJobObject(handle, child):
                # A very short-lived version/probe process may already be gone.
                if process.returncode is not None:
                    kernel.CloseHandle(handle)
                    return
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle, self.kernel = handle, kernel
        except BaseException:
            if handle:
                kernel.CloseHandle(handle)
            raise
        finally:
            if child:
                kernel.CloseHandle(child)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


async def spawn_owned(*command, **kwargs):
    process = await asyncio.create_subprocess_exec(*command, **kwargs, **process_options())
    try:
        return process, ProcessGuard(process)
    except BaseException:
        await terminate_tree(process)
        raise


async def terminate_tree(process):
    """Reap the owned child and its descendants, even if the parent exits first."""
    import signal
    if os.name == 'nt':
        if process.returncode is None:
            killer = await asyncio.create_subprocess_exec('taskkill', '/PID', str(process.pid), '/T', '/F',
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                await asyncio.wait_for(killer.wait(), 5)
            except asyncio.TimeoutError:
                killer.kill()
                await killer.wait()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), 5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
    if os.name != 'nt':
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    # Close the output pipe while the loop still runs; otherwise Python prints
    # "unclosed transport" warnings over the terminal on exit.
    transport = getattr(process, '_transport', None)
    if transport is not None:
        transport.close()
        await asyncio.sleep(0)


def frame_quality(stream):
    """Name the quality from the frame; widescreen films are shorter than their label (1920x800 is 1080p)."""
    lines = max(int(stream.get('height') or 0), int(stream.get('width') or 0) * 9 / 16)
    return f'{min((2160, 1440, 1080, 720, 480, 360, 240), key=lambda height: abs(height - lines))}p'


async def validate_media(path, expected_size=0, expected_duration=0, expected_hash=None):
    path = Path(path)
    size = path.stat().st_size
    if size <= 0 or (expected_size and size != expected_size):
        raise IntegrityError(f'Media size mismatch: expected {expected_size} bytes, found {size}.')
    process, guard = await spawn_owned(ffprobe_command(), '-v', 'error', '-count_packets',
        '-show_entries', 'format=duration,size:stream=codec_type,codec_name,width,height,channels,nb_read_packets',
        '-of', 'json', str(path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, error = await asyncio.wait_for(process.communicate(), timeout=300)
        if process.returncode or error.strip():
            raise IntegrityError('FFprobe rejected media: ' + error.decode('utf-8', errors='replace')[-1500:])
        data = json.loads(output)
        duration = float(data.get('format', {}).get('duration') or 0)
        streams = data.get('streams') or []
        video = [s for s in streams if s.get('codec_type') == 'video' and s.get('codec_name')
                 and int(s.get('width') or 0) > 0 and int(s.get('height') or 0) > 0
                 and int(s.get('nb_read_packets') or 0) > 0]
        if not math.isfinite(duration) or duration <= 0 or not video:
            raise IntegrityError('Media has no finite duration or readable video packets.')
        if expected_duration and abs(duration - expected_duration) > max(2, expected_duration * 0.03):
            raise IntegrityError(f'Media duration mismatch: expected {expected_duration:.1f}s, found {duration:.1f}s.')
        checksum = await asyncio.to_thread(file_sha256, path)
        if expected_hash and checksum != expected_hash:
            raise IntegrityError('Media checksum changed; the completed output is damaged or modified.')
        return {'sha256': checksum, 'duration': duration, 'quality': frame_quality(video[0]), 'streams': sorted({s['codec_type'] for s in streams})}
    except asyncio.TimeoutError as exc:
        raise IntegrityError('Media verification timed out; output was not accepted.') from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise IntegrityError('FFprobe returned invalid media metadata.') from exc
    finally:
        guard.close()
        await terminate_tree(process)
