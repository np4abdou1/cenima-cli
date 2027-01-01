"""The programs cenima-cli relies on, and how to install each one."""
import importlib.util
import os
import shutil
import sys
from pathlib import Path
from typing import NamedTuple


class Tool(NamedTuple):
    name: str
    purpose: str
    needed: bool
    winget: str = ''
    package: str = ''
    website: str = ''


TOOLS = (
    Tool('mpv', 'Plays the videos', True, 'shinchiro.mpv', 'mpv', 'https://mpv.io/installation/'),
    Tool('ffmpeg', 'Needed for downloads', True, 'Gyan.FFmpeg', 'ffmpeg', 'https://ffmpeg.org/download.html'),
    Tool('yt-dlp', 'Needed for downloads', True),
    Tool('fzf', 'Optional: faster lists', False, 'junegunn.fzf', 'fzf', 'https://github.com/junegunn/fzf'),
)
LINUX = (('apt', 'sudo apt install'), ('dnf', 'sudo dnf install'), ('pacman', 'sudo pacman -S'),
         ('zypper', 'sudo zypper install'), ('apk', 'sudo apk add'))


def installed(tool):
    if tool.name == 'yt-dlp' and importlib.util.find_spec('yt_dlp'):
        return True
    if tool.name == 'ffmpeg' and not shutil.which('ffprobe'):
        return False
    return bool(shutil.which(tool.name))


def install_command(tool):
    """A command that can run here and now, or None."""
    if tool.name == 'yt-dlp':
        return [sys.executable, '-m', 'pip', 'install', 'yt-dlp']
    if os.name == 'nt' and shutil.which('winget'):
        return ['winget', 'install', '--id', tool.winget, '--exact', '--source', 'winget']
    if sys.platform == 'darwin' and shutil.which('brew'):
        return ['brew', 'install', tool.package]
    return None


def manual_steps(tool):
    if sys.platform.startswith('linux'):
        for manager, command in LINUX:
            if shutil.which(manager):
                return f'Run this in another terminal: {command} {tool.package}'
    return f'Download it from {tool.website}, then make sure its folder is on PATH.'


def refresh_path():
    """See programs installed a moment ago; Windows only updates PATH for new windows."""
    if os.name != 'nt':
        return
    import winreg
    folders = [str(Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Links')]
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
                      (winreg.HKEY_CURRENT_USER, 'Environment')):
        try:
            with winreg.OpenKey(root, key) as handle:
                folders += os.path.expandvars(winreg.QueryValueEx(handle, 'Path')[0]).split(';')
        except OSError:
            continue
    # The mpv installer never adds its own folder to PATH.
    folders += [str(Path(base) / 'MPV Player') for base in (
        os.environ.get('ProgramFiles'), os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs'))
        if base and (Path(base) / 'MPV Player' / 'mpv.exe').is_file()]
    current = os.environ.get('PATH', '').split(';')
    known = {folder.casefold().rstrip('\\') for folder in current}
    for folder in folders:
        if folder and folder.casefold().rstrip('\\') not in known:
            known.add(folder.casefold().rstrip('\\'))
            current.append(folder)
    os.environ['PATH'] = ';'.join(current)
