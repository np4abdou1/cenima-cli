#!/usr/bin/env python3
import sys
import re
import os
import json
import logging
import shutil
import subprocess
import asyncio
import argparse
import sqlite3
import textwrap
import threading
import time
import platform
import urllib.request
from difflib import get_close_matches
from pathlib import Path
from urllib.parse import unquote
from typing import List, Any, Optional, Dict
from rich.console import Console, Group
from rich.text import Text
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn
from rich.table import Table
from rich.markup import escape
from rich.cells import cell_len, set_cell_size

from .scraper import TopCinemaScraper, clean_show_title
from .history import HistoryManager
from .models import WatchStatus, NavigationOutcome, PlaybackOutcome, canonical_content_url, content_identity
from .mpv import run_mpv_monitored
from .search import RecentSearches
from .picker import RichPicker, CustomPrompt, PickerAction
from .accent import get_auto_theme
from .health import ServerHealthChecker, LIVE, SLOW, OFFLINE
from .processor import ServerProcessor
from .config import (
    __version__, __author__, __license__,
    CONFIG_DIR, CONFIG_FILE,
    ASCII_ART, GOODBYE_ART,
    THEMES, DEFAULT_THEME
)


class _LazyScraper:
    def __init__(self):
        self._instance = None
        self._lock = threading.Lock()

    @property
    def base_url(self):
        # Drawing the interface must not start a network-backed provider.
        return self._instance.base_url if self._instance is not None else ''

    def _get_instance(self):
        with self._lock:
            if self._instance is None:
                from .provider import ProviderFallback
                self._instance = ProviderFallback()
            return self._instance

    def __getattr__(self, name):
        return getattr(self._get_instance(), name)


scraper = _LazyScraper()

CONSOLE = Console()
logger = logging.getLogger(__name__)
GITHUB_REPO_URL = "https://github.com/np4abdou1/cenima-cli"
GITHUB_API_URL = "https://api.github.com/repos/np4abdou1/cenima-cli"


def download_engine_labels(manager_keys):
    labels = {
        'builtin': 'Built-in downloader (recommended)',
        'aria2c': 'aria2c for direct files',
        'idm': 'Internet Download Manager',
    }
    return [labels.get(key, key) for key in manager_keys]


def configure_utf8_terminal():
    for stream in (getattr(sys, 'stdout', None), getattr(sys, 'stderr', None)):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure:
            try:
                reconfigure(encoding='utf-8', errors='replace')
            except (AttributeError, OSError):
                pass
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except (AttributeError, OSError):
            pass
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')


def format_seconds(secs: float) -> str:
    if not secs or secs < 0:
        return "00:00"
    m, s = divmod(int(secs), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def parse_number(value) -> float:
    match = re.search(r'\d+(?:\.\d+)?', str(value if value is not None else ''))
    return float(match.group()) if match else float('inf')


def format_size(size) -> str:
    size = float(size or 0)
    for unit in ('B', 'KB', 'MB'):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def get_github_stars(allow_network: bool = True) -> int:
    cache_file = CONFIG_DIR / "stars_cache.json"
    cache_duration = 3600

    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text())
            if not allow_network or (time.time() - data.get('timestamp', 0) < cache_duration):
                return data.get('stars', 0)
        except Exception:
            pass

    if not allow_network:
        return 0

    try:
        req = urllib.request.Request(GITHUB_API_URL)
        req.add_header('Accept', 'application/vnd.github.v3+json')
        with urllib.request.urlopen(req, timeout=3) as response:
            data = json.loads(response.read().decode())
            stars = data.get('stargazers_count', 0)
            try:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps({
                    'stars': stars,
                    'timestamp': time.time()
                }))
            except Exception:
                pass
            return stars
    except Exception:
        if cache_file.exists():
            try:
                data = json.loads(cache_file.read_text())
                return data.get('stars', 0)
            except Exception:
                pass
        return 0


class Config:

    def __init__(self):
        self.theme = DEFAULT_THEME
        self.mpv_args: List[str] = []
        self.simple_mode = True
        self.send_headers = False
        self.referer = ""
        self.user_agent = ""
        self.fullscreen = True
        self.hwdec = False
        self.cache_pause = False
        self.download_dir = str(Path.home() / "Downloads" / "cenima-cli")
        self.download_quality = "best"
        self.download_speed = "unlimited"
        self.download_concurrency = 1
        self.subtitle_language = "ar"
        self.notifications = False
        self.user_name = ""
        self.welcome_theme = "midnight"
        self.welcome_motion = False
        self.load()

    def load(self):
        try:
            if CONFIG_FILE.exists():
                try:
                    data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("Config root is not an object")
                except (json.JSONDecodeError, ValueError, OSError):
                    backup = CONFIG_FILE.with_name(CONFIG_FILE.name + ".corrupt.bak")
                    backup.write_bytes(CONFIG_FILE.read_bytes())
                    data = {}
                self.theme = data.get("theme", DEFAULT_THEME)
                raw_args = data.get("mpv_args", [])
                self.mpv_args = [str(a) for a in raw_args if isinstance(a, str)] if isinstance(raw_args, list) else []
                self.simple_mode = bool(data.get("simple_mode", True))
                self.send_headers = bool(data.get("send_headers", False))
                self.referer = data.get("referer", "")
                self.user_agent = data.get("user_agent", "")
                self.fullscreen = bool(data.get("fullscreen", True))
                self.hwdec = bool(data.get("hwdec", False))
                self.cache_pause = bool(data.get("cache_pause", False))
                self.download_dir = data.get("download_dir") or self.download_dir
                self.download_quality = data.get("download_quality") or "best"
                self.download_speed = data.get("download_speed") or "unlimited"
                concurrency = data.get("download_concurrency", 1)
                self.download_concurrency = (concurrency if isinstance(concurrency, int)
                                             and not isinstance(concurrency, bool)
                                             and 1 <= concurrency <= 3 else 1)
                language = data.get("subtitle_language", "ar")
                self.subtitle_language = language if isinstance(language, str) else "ar"
                self.notifications = bool(data.get("notifications", False))
                self.user_name = str(data.get("user_name", "")).strip()
                self.welcome_theme = data.get("welcome_theme", "midnight")
                self.welcome_motion = bool(data.get("welcome_motion", False))
        except Exception:
            pass

    def save(self):
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            existing = {}
            if CONFIG_FILE.exists():
                try:
                    loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}
            data = dict(existing)
            data.update(self.to_dict())
            from .atomic import atomic_write_json
            atomic_write_json(CONFIG_FILE, data)
            return True
        except Exception:
            return False

    def to_dict(self) -> Dict:
        return {
            "theme": self.theme,
            "mpv_args": self.mpv_args,
            "simple_mode": self.simple_mode,
            "send_headers": self.send_headers,
            "referer": self.referer,
            "user_agent": self.user_agent,
            "fullscreen": self.fullscreen,
            "hwdec": self.hwdec,
            "cache_pause": self.cache_pause,
            "download_dir": self.download_dir,
            "download_quality": self.download_quality,
            "download_speed": self.download_speed,
            "download_concurrency": self.download_concurrency,
            "subtitle_language": self.subtitle_language,
            "notifications": self.notifications,
            "user_name": self.user_name,
            "welcome_theme": self.welcome_theme,
            "welcome_motion": self.welcome_motion,
        }

    def get_theme(self) -> Dict:
        if self.theme == "auto":
            if not getattr(self, "_auto_theme", None):
                self._auto_theme = get_auto_theme()
            return self._auto_theme
        theme = THEMES.get(self.theme)
        if not theme:
            return get_auto_theme()
        return theme


class CinemaCLI:
    def __init__(self):
        self.config = Config()
        self.history = HistoryManager()
        from .watch_later import WatchLaterStore
        self.watch_later = WatchLaterStore()
        self.picker_hint = "↑↓ navigate • Enter select • Esc back"
        self.current_show_title = ""
        self.current_overview_panel = None
        self.current_episodes = []
        self.current_episode_index = 0
        self.current_season = None
        self.github_stars = get_github_stars(allow_network=False)
        threading.Thread(target=self._refresh_stars_background, daemon=True).start()
        self.check_deps()

    def _refresh_stars_background(self):
        try:
            stars = get_github_stars(allow_network=True)
            if stars:
                self.github_stars = stars
        except Exception:
            pass

    @staticmethod
    def check_site_address():
        """Follow a moved site before the first search needs it."""
        try:
            scraper.check_address()
        except Exception as exc:
            logger.debug('Address check failed: %s', exc)

    @property
    def media_store(self):
        if not hasattr(self, '_media_store'):
            from .library import MediaStore
            self._media_store = MediaStore(CONFIG_DIR / 'media.sqlite3')
        return self._media_store

    @property
    def download_worker(self):
        if not hasattr(self, '_download_worker'):
            from .worker import DownloadWorker
            from .notifications import notify
            self._download_worker = DownloadWorker(
                self.media_store, TopCinemaScraper,
                notifications_enabled=bool(getattr(self.config, 'notifications', False)),
                notify=notify,
                max_concurrent=getattr(self.config, 'download_concurrency', 1))
        return self._download_worker

    def _sync_worker_preferences(self):
        """Apply saved preferences to a queue that is already running."""
        if hasattr(self, '_download_worker'):
            self._download_worker.max_concurrent = self.config.download_concurrency
            self._download_worker.notifications_enabled = bool(self.config.notifications)

    def _download_notice(self):
        """One line about background work, or None. Never creates an empty queue file."""
        if not hasattr(self, '_media_store') and not (CONFIG_DIR / 'media.sqlite3').exists():
            return None
        try:
            counts = self.media_store.counts()
        except (OSError, sqlite3.Error):
            return None
        waiting, active = counts.get('pending', 0), counts.get('running', 0)
        if not waiting + active:
            return None
        if hasattr(self, '_download_worker') and self._download_worker.is_running():
            return f'⬇ {active} downloading · {waiting} waiting · /downloads'
        return f'⏸ {waiting + active} unfinished downloads · /downloads to resume'

    def confirm_exit(self):
        """Quitting pauses downloads, so say so before it happens."""
        worker = getattr(self, '_download_worker', None)
        if worker is None or not worker.is_running() or not worker.active:
            return True
        try:
            return self.run_fzf(
                ['Keep downloading', 'Pause downloads and exit'],
                title=f'{len(worker.active)} downloads in progress',
                subtitle='Paused downloads continue from where they stopped next time',
            ) == 1
        except KeyboardInterrupt:
            return True

    @property
    def theme(self) -> Dict:
        return self.config.get_theme()

    def check_deps(self):
        if not shutil.which("mpv"):
            CONSOLE.print("[bold red]✗ Missing dependency:[/bold red] mpv")
            CONSOLE.print("[dim]Install mpv (and optionally fzf) using your package manager.[/dim]")
            sys.exit(1)

    def log(self, emoji: str, message: str, style: str = "dim"):
        CONSOLE.print(f"[{style}]{emoji} {message}[/{style}]")

    def _banner_renderable(self, available_height):
        theme = self.theme

        grid = Table.grid(padding=(0, 2))
        grid.add_column()
        grid.add_column(justify="left", vertical="middle")

        art = Text(ASCII_ART.strip('\n'), style=theme["primary"], no_wrap=True)

        info_text = Text()
        fzf_ready = bool(shutil.which("fzf"))
        engine_tag = "mpv + fzf" if fzf_ready else "mpv"
        header_inner = f"  cenima-cli  v{__version__}  •  {engine_tag}  "
        border_line = "─" * len(header_inner)

        info_text.append(f"╭{border_line}╮\n", style=theme["accent"])
        info_text.append("│  ", style=theme["accent"])
        info_text.append("cenima-cli", style=f"bold {theme['primary']}")
        info_text.append(f"  v{__version__}", style="dim")
        info_text.append("  •  ", style=theme["accent"])
        info_text.append(engine_tag, style=f"bold {theme['secondary']}")
        info_text.append("  │\n", style=theme["accent"])
        info_text.append(f"╰{border_line}╯\n", style=theme["accent"])
        info_text.append("\n")

        history_items = self.history.get_recent_history(limit=5000)
        watched_eps = sum(1 for i in history_items if i.episode_number and (i.status == WatchStatus.COMPLETED or i.progress_pct >= 85.0))
        watched_movies = sum(1 for i in history_items if i.content_type == "movie" and (i.status == WatchStatus.COMPLETED or i.progress_pct >= 85.0))
        total_watch_time = sum(i.time_pos for i in history_items)
        hours = int(total_watch_time // 3600)

        try:
            os_label = f"{platform.system()} {platform.release()}"
        except Exception:
            os_label = "Unknown"

        if self.config.theme == "auto":
            theme_label = f"Auto ({theme.get('source', 'System')})"
        else:
            theme_label = self.config.theme.title()

        if getattr(self, "github_stars", None) is None:
            self.github_stars = get_github_stars(allow_network=False)

        rows = [
            ("Movies", f"{watched_movies} watched", None),
            ("Episodes", f"{watched_eps} watched", None),
            ("Watch Time", f"{hours} hours", None),
            ("System", os_label, None),
            ("Theme", theme_label, None),
        ]
        for label, value, val_style in rows:
            info_text.append(f"  {label:<11} ", style=f"bold {theme['secondary']}")
            info_text.append("│ ", style=theme["accent"])
            info_text.append(f"{value}\n", style=val_style or "")

        info_text.append(f"  {'GitHub':<11} ", style=f"bold {theme['secondary']}")
        info_text.append("│ ", style=theme["accent"])
        if self.github_stars > 0:
            info_text.append(f"★ {self.github_stars}", style="bold #daa520")
            info_text.append(" (Thank you!)\n", style="dim")
        else:
            info_text.append("★ 0", style="#daa520")
            info_text.append(" (Star us!)\n", style="dim")

        info_text.append("\n")
        info_text.append("  Commands\n", style=f"bold {theme['primary']}")
        info_text.append("    /continue   /history     /last-eps   /last-mv\n", style="dim")
        info_text.append("    /downloads  /library     /watch-later /settings\n", style="dim")
        info_text.append("    /theme      /doctor      /help       exit (Esc)", style="dim")

        grid.add_row(art, info_text)
        if CONSOLE.width >= 110 and available_height >= 17:
            return grid

        # Use the same information without the reel when space is limited.
        compact = [Text(f'cenima-cli v{__version__} · {engine_tag}',
                        style=f"bold {theme['primary']}", no_wrap=True)]
        if available_height >= 3:
            compact.append(Text(f'{watched_movies} movies · {watched_eps} episodes · {hours} hours watched',
                                style='dim', no_wrap=True))
        commands = ['/continue', '/history', '/last-eps', '/last-mv', '/downloads',
                    '/library', '/watch-later', '/settings', '/theme', '/doctor', '/help', 'exit']
        columns = max(1, min(4, CONSOLE.width // 15))
        command_rows = [' '.join(command.ljust(14) for command in commands[i:i + columns]).rstrip()
                        for i in range(0, len(commands), columns)]
        slots = max(0, available_height - len(compact))
        compact.extend(Text(row, style='dim', no_wrap=True) for row in command_rows[:slots])
        return Group(*compact)

    def banner(self):
        CONSOLE.clear()
        CONSOLE.print(self._banner_renderable(max(1, CONSOLE.height - 6)))
        CONSOLE.print('')

    def goodbye(self):
        CONSOLE.clear()
        theme = self.theme
        CONSOLE.print(Text(GOODBYE_ART, style=theme['primary']))
        CONSOLE.print("[dim]Thanks for watching with cenima-cli! 🎬[/dim]\n")

    def _print_focus_panel(self, title: str, subtitle: Optional[str] = None):
        theme = self.theme
        CONSOLE.print(f"[bold {theme['primary']}]{escape(title)}[/bold {theme['primary']}]")
        if subtitle:
            CONSOLE.print(f"[dim]{escape(subtitle)}[/dim]")
        CONSOLE.print("")

    def run_fzf(
        self,
        items: List[str],
        prompt: str = "❯ ",
        header: Optional[str] = None,
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        initial_index: int = 0,
        shortcuts: Optional[Dict] = None,
        notice: Any = None,
        multi: bool = False,
    ) -> Any:
        if not items:
            return [] if multi else None

        CONSOLE.clear()

        if shutil.which("fzf"):
            try:
                cmd = [
                    "fzf",
                    "--height=100%",
                    "--layout=reverse",
                    "--border",
                    "--prompt=" + prompt,
                    "--pointer=❯",
                    "--info=inline",
                    "--ansi",
                ]
                if multi:
                    cmd.append("--multi")
                if initial_index:
                    position = max(0, min(initial_index, len(items) - 1)) + 1
                    cmd.append(f"--bind=load:pos({position})")
                expected_shortcuts = {
                    key: action for key, action in (shortcuts or {}).items()
                    if action != 'toggle-all'
                }
                if shortcuts:
                    if expected_shortcuts:
                        cmd.append("--expect=" + ",".join(expected_shortcuts))
                    for key, action in shortcuts.items():
                        if multi and action == 'toggle-all':
                            cmd.append(f"--bind={key}:toggle-all")

                def to_plain(text_str: str) -> str:
                    try:
                        return Text.from_markup(str(text_str)).plain
                    except Exception:
                        return str(text_str)

                def to_ansi(text_str: str) -> str:
                    try:
                        temp_c = Console(force_terminal=True, color_system="truecolor")
                        with temp_c.capture() as capture:
                            temp_c.print(Text.from_markup(str(text_str)), end="")
                        return capture.get()
                    except Exception:
                        return to_plain(text_str)

                header_parts = []
                if title:
                    header_parts.append(to_plain(title))
                if subtitle:
                    header_parts.append(to_plain(subtitle))
                if header:
                    header_parts.append(to_plain(header))
                if notice is not None:
                    notice_text = getattr(notice, "renderable", notice)
                    if isinstance(notice_text, Text):
                        header_parts.append(notice_text.plain.replace("\n", " · "))
                    elif isinstance(notice_text, str):
                        header_parts.append(to_plain(notice_text))

                if header_parts:
                    cmd.append(f"--header={' · '.join(p for p in header_parts if p)}")

                ansi_items = [to_ansi(str(item)) for item in items]
                input_data = "\n".join([f"{i+1}. {item}" for i, item in enumerate(ansi_items)])

                with subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=None,
                    text=True,
                    encoding="utf-8",
                ) as proc:
                    try:
                        out, _ = proc.communicate(input=input_data)
                    except BaseException:
                        # A failed transfer or Ctrl+C must not leave an fzf
                        # screen competing with the fallback picker.
                        if proc.poll() is None:
                            proc.kill()
                        proc.communicate()
                        raise

                if proc.returncode == 0 and out.strip():
                    lines = out.splitlines()
                    pressed = lines.pop(0) if expected_shortcuts else ""
                    indices = []
                    for selected_line in lines:
                        match = re.match(r"^(\d+)\.", selected_line)
                        if match:
                            idx = int(match.group(1)) - 1
                            if 0 <= idx < len(items):
                                indices.append(idx)
                    if pressed in expected_shortcuts:
                        action = expected_shortcuts[pressed]
                        if isinstance(action, int):
                            return action
                        index = indices[0] if indices else None
                        return PickerAction(action, items[index] if index is not None else None, index)
                    if multi:
                        return indices
                    return indices[0] if indices else None
                elif proc.returncode == 130:
                    return [] if multi else None
            except Exception:
                logger.warning("fzf failed; using the built-in picker", exc_info=True)

        picker = RichPicker(CONSOLE, self.theme)
        return picker.pick(
            items,
            format_func=lambda x: str(x),
            title=title or "",
            subtitle=" · ".join(part for part in (subtitle, header) if part),
            initial_index=initial_index,
            shortcuts=shortcuts,
            multi=multi,
        )

    def run_fzf_objects(
        self,
        items: List[Any],
        format_func,
        prompt: str = "❯ ",
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        header: Optional[str] = None,
        initial_index: int = 0,
        shortcuts: Optional[Dict] = None,
        notice: Any = None,
    ) -> Optional[Any]:
        if not items:
            return None

        formatted_items = [format_func(item) for item in items]
        idx = self.run_fzf(
            formatted_items,
            prompt=prompt,
            header=header,
            title=title,
            subtitle=subtitle,
            initial_index=initial_index,
            shortcuts=shortcuts,
            notice=notice,
        )
        if isinstance(idx, PickerAction):
            item = items[idx.index] if idx.index is not None and 0 <= idx.index < len(items) else None
            return PickerAction(idx.action, item, idx.index)
        if idx is not None and 0 <= idx < len(items):
            return items[idx]
        return None

    async def handle_command(self, query: str) -> bool:
        cmd = query.strip().lower()
        command_aliases = {
            '/d': '/downloads', '/do': '/doctor', '/doctor': '/doctor',
            '/ds': '/downloads', '/downloads': '/downloads',
            '/le': '/last-eps', '/lasteps': '/last-eps', '/last-eps': '/last-eps',
            '/lm': '/last-mv', '/lastmv': '/last-mv', '/last-mv': '/last-mv',
            '/h': '/history', '/history': '/history', '/recent': '/history',
            '/c': '/continue', '/continue': '/continue', '/resume': '/continue',
            '/l': '/library', '/library': '/library',
            '/s': '/settings', '/settings': '/settings',
            '/w': '/watch-later', '/wl': '/watch-later', '/watch-later': '/watch-later',
            '/x': '/export-settings', '/export': '/export-settings',
            '/i': '/import-settings', '/import': '/import-settings',
            '/t': '/last-mv', '/trending': '/last-mv',
            '/theme': '/theme', '/v': '/version', '/help': '/help',
            '/f': '/folder', '/folder': '/folder',
        }
        cmd = command_aliases.get(cmd, cmd)

        if cmd == "/doctor":
            from .doctor import run_doctor
            run_doctor(CONSOLE, self.config)
            return True
        elif cmd == "/export-settings":
            from .settings_io import write_settings_export
            path = Path.home() / 'cenima-settings.json'
            write_settings_export(self.config, path)
            self.run_fzf(['Back'], title='Settings exported', subtitle=str(path))
            return True
        elif cmd == "/import-settings":
            path = CustomPrompt(CONSOLE, self.theme).ask("Import settings path ❯ ")
            if path:
                try:
                    from .settings_io import read_settings_import
                    settings = read_settings_import(path)
                    for key, value in settings.items():
                        setattr(self.config, key, value)
                    if not self.config.save():
                        raise OSError('Could not save imported settings.')
                    self._sync_worker_preferences()
                    self.run_fzf(['Back'], title='Settings imported', subtitle='Sensitive credentials are never imported.')
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    self.run_fzf(['Back'], title='Settings import failed', subtitle=str(exc))
            return True
        elif cmd in ('/watch-later', '/watchlater'):
            await self.show_watch_later()
            return True
        elif cmd == "/theme":
            self.theme_selector()
            return True
        elif cmd == '/settings':
            self.show_settings()
            return True
        elif cmd in ('/last-eps', '/last-mv'):
            await self.show_latest('episode' if cmd == '/last-eps' else 'movie')
            return True
        elif cmd == '/folder':
            from .storage import open_media_folder
            try:
                open_media_folder(self.config.download_dir)
            except (OSError, ValueError) as exc:
                self.run_fzf(['Back'], title='Cannot open media folder', subtitle=str(exc))
            return True
        elif cmd in ("/history", "/recent"):
            await self.show_history_menu()
            return True
        elif cmd in ('/continue', '/resume'):
            recent = [p for p in self.history.get_recent_history(limit=100)
                      if p.time_pos > 0 and p.status != WatchStatus.COMPLETED]
            if recent:
                await self.resume_progress(recent[0])
            else:
                self.run_fzf(['Back'], title='No unfinished titles yet')
            return True
        elif cmd == '/library':
            self.show_library()
            return True
        elif cmd == '/downloads':
            await self.show_download_queue()
            return True
        elif cmd == "/help":
            self.show_help()
            return True
        elif cmd == "/version":
            self.banner()
            CONSOLE.print(f"[bold]cenima-cli[/bold] v{__version__}")
            CONSOLE.print(f"[dim]Author: {__author__} • License: {__license__}[/dim]")
            input("\nPress Enter to continue...")
            return True
        elif cmd == "/back":
            return True

        return False

    async def show_watch_later(self):
        while True:
            items = self.watch_later.list()
            if not items:
                self.run_fzf(["Back"], title="Watch Later", subtitle="No saved titles yet")
                return
            selected = self.run_fzf_objects(
                items,
                lambda item: f"📌 {escape(item.get('title') or item.get('show_title') or 'Untitled')} ({item.get('episode_number') or 'Movie'})",
                prompt="📌 Watch Later ❯ ",
                title="📌 Watch Later",
                subtitle="Enter opens saved catalog page",
            )
            if selected is None:
                return
            choice = self.run_fzf(
                ["Open", "Remove", "Back"],
                title=selected.get('title') or selected.get('show_title') or 'Watch Later',
            )
            if choice == 0:
                await self.show_details_flow({
                    'title': selected.get('title') or selected.get('show_title'),
                    'url': selected.get('show_url') or selected.get('url'),
                    'type': selected.get('content_type') or 'movie',
                })
            elif choice == 1:
                self.watch_later.remove(selected)

    async def show_history_menu(self):
        self.banner()
        theme = self.theme
        history_items = self.history.get_recent_history(limit=30)

        if not history_items:
            self.log("ℹ️", "No watch history yet", theme['secondary'])
            input("\nPress Enter to continue...")
            return

        def fmt_history_item(item):
            badge = "👁️" if item.status == WatchStatus.COMPLETED or item.progress_pct >= 85 else "⏳" if item.status == WatchStatus.IN_PROGRESS else "📺"
            title = escape(item.show_title)

            detail = ""
            if item.season_number or item.episode_number:
                s_str = f"S{item.season_number}" if item.season_number else ""
                e_str = f"E{item.episode_number}" if item.episode_number else ""
                detail = f" — {s_str}{e_str}".strip()
                if item.episode_title:
                    detail += f" ({item.episode_title})"

            prog_str = ""
            if item.duration > 0:
                pos_fmt = format_seconds(item.time_pos)
                dur_fmt = format_seconds(item.duration)
                prog_str = f" [yellow][{int(item.progress_pct)}% · {pos_fmt}/{dur_fmt}][/]"
            elif item.status == WatchStatus.COMPLETED:
                prog_str = " [green][Watched][/]"

            return f"{badge} [b]{title}[/]{detail}{prog_str}"

        header = f"📊 {len(history_items)} items in history"
        selected = self.run_fzf_objects(
            history_items,
            fmt_history_item,
            prompt="🕒 History ❯ ",
            title="🕒 Recent Watch History",
            subtitle=header,
            header=header
        )

        if selected:
            options = [
                f"🔍 Search '{selected.show_title}'",
                "▶️ Resume if available",
                "🗑️ Clear Watch History",
                "⬅️ Back"
            ]
            choice_idx = self.run_fzf(
                options,
                prompt="❯ ",
                title=f"🕒 {selected.show_title}",
                header="Action for selected history item"
            )
            if choice_idx == 0:
                await self.search_and_open(selected.show_title)
            elif choice_idx == 1:
                await self.resume_progress(selected)
            elif choice_idx == 2:
                self.history.clear_history()
                self.log("✓", "History cleared", theme['primary'])
                time.sleep(1)

    async def show_latest(self, kind):
        from .download import media_title
        label = 'Latest added episodes' if kind == 'episode' else 'Latest added movies'
        self.current_show_title = ''
        operation = scraper.get_latest_episodes if kind == 'episode' else scraper.get_latest_movies
        items = await self._load_with_retry(label, operation, empty_message=f'No {label.lower()} are listed right now.')
        if not items:
            return
        index = 0
        while True:
            def format_item(item):
                if kind == 'movie':
                    clean_t = clean_show_title(item['title'])
                    year = (item.get('metadata') or {}).get('year')
                    year_str = f" ({year})" if year and str(year).lower() != 'n/a' else ""
                    quality = (item.get('metadata') or {}).get('quality')
                    q_str = f" [{quality}]" if quality else ""
                    return f"🎬 {escape(clean_t)}{year_str}{q_str}"
                season = str(item.get('season_number') or '?').zfill(2)
                episode = self._normalize_episode_number(item['episode_number']).zfill(2)
                quality = (item.get('metadata') or {}).get('quality') or 'Unknown'
                return f"📺 {escape(item['show_title'])} · S{season}E{episode} [{escape(str(quality))}]"

            selected = self.run_fzf_objects(
                items, format_item, title=label,
                subtitle=('Newest added episode per show' if kind == 'episode' else 'Provider added order') +
                         ' · Enter actions · Esc back',
                initial_index=index,
            )
            if selected is None:
                return
            index = items.index(selected)
            if kind == 'movie':
                await self.show_details_flow(selected)
                continue
            context = await self._load_with_retry('Loading episode context', scraper.get_episode_context, selected,
                                                 empty_message='Episode details are unavailable.')
            if not context:
                continue
            self.current_show_title = context['show_title']
            self.current_show_url = context['show_url']
            self.current_season = {
                'season_number': context.get('season_number'),
                'season_part': context.get('season_part'),
                'display_label': f"Season {context.get('season_number', '?')}",
            }
            self.current_episodes, self.current_episode_index = [context], 0
            action = self.run_fzf(
                ['Play', 'Download', 'Open show page', 'Back'],
                title=media_title(
                    self.current_show_title,
                    context.get('season_number'),
                    context['episode_number'],
                    context.get('season_part'),
                ),
            )
            if action == 0:
                await self.play_episode(context, self.current_season['display_label'])
            elif action == 1:
                await self.download_items([context], self.current_season)
            elif action == 2:
                show_url = context.get('show_url')
                if not show_url or canonical_content_url(show_url) == canonical_content_url(context['url']):
                    self.run_fzf(['Back'], title='Show page unavailable',
                                 subtitle='The provider did not supply a parent show link for this episode.')
                    continue
                outcome = await self.show_details_flow({
                    'title': context['show_title'],
                    'url': show_url,
                    'type': context.get('show_type') or 'series',
                })
                if outcome == NavigationOutcome.SEARCH:
                    return

    def set_download_folder(self, value, imports=()):
        from .storage import media_folder, consolidate
        target = media_folder(value)
        resume = hasattr(self, '_download_worker') and self._download_worker.is_running()
        if resume:
            self._download_worker.shutdown()
            if self._download_worker.is_running():
                raise RuntimeError('Downloads are still stopping. Try changing the folder again in a moment.')
        try:
            return self._move_media_folder(target, imports, consolidate)
        finally:
            # Whether or not the move worked, interrupted downloads carry on.
            if resume:
                self._download_worker.start()

    def _move_media_folder(self, target, imports, consolidate):
        with self.media_store.worker_lock():
            previous = self.config.download_dir
            self.config.download_dir = str(target)
            if not self.config.save():
                self.config.download_dir = previous
                raise OSError('Could not save the media folder setting.')
            try:
                result = consolidate(self.media_store, target, imports)
            except BaseException:
                self.config.download_dir = previous
                self.config.save()
                raise
        return result

    def show_settings(self):
        from .storage import open_media_folder
        while True:
            folder = Path(self.config.download_dir).expanduser().resolve()
            choice = self.run_fzf(
                [
                    'Change media folder and consolidate',
                    'Open media folder',
                    'Download preferences',
                    'Subtitle preferences',
                    'Completion notifications',
                    'Back',
                ],
                title='Settings',
                subtitle=f'Media folder: {folder}',
            )
            if choice in (None, 5):
                return
            try:
                if choice == 1:
                    open_media_folder(folder)
                elif choice == 2:
                    self._edit_download_preferences()
                elif choice == 3:
                    languages = ['Arabic', 'English', 'French', 'German', 'No preference']
                    values = ['ar', 'en', 'fr', 'de', '']
                    selected = self.run_fzf(languages, title='Preferred subtitle language')
                    if selected is not None:
                        self.config.subtitle_language = values[selected]
                        if not self.config.save():
                            raise OSError('Could not save subtitle preference.')
                elif choice == 4:
                    selected = self.run_fzf(
                        ['Enable completion notifications', 'Disable completion notifications'],
                        title='Completion notifications',
                    )
                    if selected is not None:
                        self.config.notifications = selected == 0
                        if not self.config.save():
                            raise OSError('Could not save notification preference.')
                        self._sync_worker_preferences()
                elif choice == 0:
                    CONSOLE.clear()
                    value = CustomPrompt(CONSOLE, self.theme).ask(f"Media folder [{folder}] ❯ ")
                    if not value or value in ('/exit', '/continue', '/library'):
                        continue
                    with CONSOLE.status('Consolidating completed media…'):
                        result = self.set_download_folder(value)
                    self.run_fzf(
                        ['Back'],
                        title='Media folder saved',
                        subtitle=f"{result['moved']} moved · {result['deduplicated']} identical copies consolidated · {result['folder']}",
                    )
            except (OSError, ValueError, RuntimeError) as exc:
                self.run_fzf(['Back'], title='Folder change could not complete', subtitle=str(exc))

    def _edit_download_preferences(self):
        """Current values are preselected; Esc leaves the remaining values unchanged."""
        config = self.config
        questions = [
            ('download_quality', ['Best available', '1080p', '720p', '480p', '360p'],
             ['best', '1080p', '720p', '480p', '360p'], 'Preferred download quality',
             'If a server does not offer it, the closest available quality is used'),
            ('download_speed', ['Unlimited', '10 MB/s', '5 MB/s', '2 MB/s'],
             ['unlimited', '10MB/s', '5MB/s', '2MB/s'], 'Download speed limit',
             'Applies to each download separately'),
            ('download_concurrency', ['1 download (recommended)', '2 downloads', '3 downloads'],
             [1, 2, 3], 'Simultaneous downloads',
             'Higher values share your connection and use more CPU and disk bandwidth'),
        ]
        for name, labels, values, title, subtitle in questions:
            current = getattr(config, name, values[0])
            selected = self.run_fzf(labels, title=title, subtitle=subtitle,
                                    initial_index=values.index(current) if current in values else 0)
            if selected is None:
                break
            setattr(config, name, values[selected])
        if not config.save():
            raise OSError('Could not save download preferences.')
        self._sync_worker_preferences()

    def _restore_media_context(self, metadata):
        self.current_overview_panel = None
        self.current_show_title = metadata['show_title']
        self.current_show_url = metadata.get('show_url') or metadata.get('catalog_url')
        self.current_episode_index = 0
        number = metadata.get('episode_number')
        self.current_season = (
            {
                'season_number': metadata.get('season_number'),
                'display_label': metadata.get('season_label'),
                'season_part': metadata.get('season_part'),
            }
            if number is not None
            else None
        )
        self.current_episodes = (
            [{'url': metadata.get('episode_url') or metadata.get('catalog_url'), 'episode_number': number}]
            if number is not None
            else []
        )

    async def resume_progress(self, progress):
        metadata = progress.model_dump()
        catalog = progress.episode_url if progress.episode_number is not None else progress.show_url
        if not catalog:
            if self.run_fzf(['Search for this title', 'Back'], title='Legacy history has no catalog page') == 0:
                await self.search_and_open(progress.show_title)
            return
        metadata['catalog_url'] = catalog
        self._restore_media_context(metadata)
        servers = await self._load_with_retry(
            'Resolving saved title', scraper.fetch_episode_servers,
            {'url': catalog}, empty_message='Saved title has no available servers.',
        )
        if servers:
            self._resume_direct = True
            try:
                await self.select_and_play(
                    servers, progress.show_title,
                    is_episode=progress.episode_number is not None,
                    season_num=progress.season_number,
                    ep_num=progress.episode_number,
                    ep_title=progress.episode_title,
                )
            finally:
                self._resume_direct = False

    @staticmethod
    def _library_entries(rows):
        """Movies stay single rows; episodes are grouped by show. Playable items come first."""
        entries, shows = [], {}
        for row in rows:
            if row.get('episode_number') is None:
                entries.append(row)
                continue
            key = str(row.get('show_title') or row['download_title']).casefold()
            if key not in shows:
                shows[key] = {'group': row.get('show_title') or row['download_title'], 'key': key, 'episodes': []}
                entries.append(shows[key])
            shows[key]['episodes'].append(row)
        for show in shows.values():
            show['episodes'].sort(key=lambda row: (
                parse_number(row.get('season_number')), str(row.get('season_part') or ''),
                parse_number(row.get('episode_number')), str(row.get('episode_number'))))

        def playable(entry):
            return any(row['available'] for row in entry.get('episodes', [entry]))
        # The store lists newest first, and sorting is stable.
        return sorted(entries, key=lambda entry: not playable(entry))

    def _watched_lookup(self):
        history = getattr(self, 'history', None)
        progress = {item.content_id: item for item in history.get_recent_history(limit=100000)} if history else {}

        def find(row):
            return progress.get(content_identity(
                row.get('show_url') or row.get('catalog_url'), row.get('season_number'),
                row.get('episode_number'), row.get('season_part'), row.get('content_type') or 'movie'))
        return find

    @staticmethod
    def _library_state(row):
        return {'missing': '[red]✗ File deleted[/]', 'changed': '[yellow]⚠ File changed[/]',
                'offline': '[yellow]⚠ Drive or folder not connected[/]'}.get(row.get('state'), '[red]✗ Unavailable[/]')

    def _library_label(self, row, watched, title=None):
        title = escape(title or row['download_title'])
        if not row['available']:
            return f"{title} · {self._library_state(row)}"
        details = [format_size(row.get('bytes'))]
        quality = row.get('quality')
        if quality and quality != 'best':
            details.append(str(quality))
        if row.get('updated'):
            details.append(time.strftime('%Y-%m-%d', time.localtime(row['updated'])))
        progress = watched(row)
        if progress and (progress.status == WatchStatus.COMPLETED or progress.progress_pct >= 85):
            details.append('[green]👁 Watched[/]')
        elif progress and progress.status == WatchStatus.IN_PROGRESS:
            details.append(f'[yellow]⏳ {int(progress.progress_pct)}%[/]')
        return f"{title} · " + ' · '.join(details)

    def _library_entry_label(self, entry, watched):
        if 'forget' in entry:
            return f"🧹 Remove {len(entry['forget'])} entries whose files were deleted"
        if 'episodes' not in entry:
            return ('🎬 ' if entry.get('content_type') != 'series' else '📺 ') + self._library_label(entry, watched)
        ready = [row for row in entry['episodes'] if row['available']]
        total = len(entry['episodes'])
        text = f"📺 {escape(entry['group'])} · {len(ready)}/{total} episodes"
        return text + (f" · {format_size(sum(row.get('bytes') or 0 for row in ready))}" if ready
                       else ' · [red]✗ No files available[/]')

    def show_library(self):
        index = 0
        while True:
            rows = self.media_store.media()
            if not rows:
                self.run_fzf(
                    ['Back'],
                    title='Your library is empty',
                    subtitle='Completed downloads appear here automatically.',
                )
                return
            entries = self._library_entries(rows)
            deleted = [row['id'] for row in rows if row.get('state') == 'missing']
            if deleted:
                entries.append({'forget': deleted})
            watched = self._watched_lookup()
            ready = [row for row in rows if row['available']]
            selected = self.run_fzf_objects(
                entries,
                lambda entry: self._library_entry_label(entry, watched),
                prompt="📁 Library ❯ ",
                title='Library',
                subtitle=f"{len(ready)} ready to play · {format_size(sum(row.get('bytes') or 0 for row in ready))}",
                header='Enter: open/play · Ctrl+O: options · Esc: back',
                initial_index=min(index, len(entries) - 1),
                shortcuts={'ctrl-o': 'options'},
            )
            options = isinstance(selected, PickerAction)
            if options:
                selected = selected.item
            if selected is None:
                if options:
                    continue
                return
            index = entries.index(selected) if selected in entries else 0
            if 'forget' in selected:
                self._forget_library_entries(selected['forget'])
            elif 'episodes' in selected:
                if options:
                    self._show_series_options(selected)
                else:
                    self._show_library_series(selected['key'])
            elif options or not selected['available']:
                self._show_library_options(selected)
            else:
                self._play_library_item(selected)

    def _show_library_series(self, key):
        index = None
        while True:
            show = next((entry for entry in self._library_entries(self.media_store.media())
                         if entry.get('key') == key), None)
            if show is None:
                return
            episodes, watched = show['episodes'], self._watched_lookup()
            if index is None:
                # Open on the first episode that is ready and not finished.
                index = next((i for i, row in enumerate(episodes) if row['available'] and not (
                    watched(row) and watched(row).status == WatchStatus.COMPLETED)), 0)

            selected = self.run_fzf_objects(
                episodes,
                lambda row: self._library_label(row, watched),
                prompt="🎬 Episode ❯ ",
                title=escape(show['group']),
                subtitle=f"{sum(row['available'] for row in episodes)}/{len(episodes)} episodes ready",
                header='Enter: play · Ctrl+O: options · Esc: back',
                initial_index=min(index, len(episodes) - 1),
                shortcuts={'ctrl-o': 'options'},
            )
            options = isinstance(selected, PickerAction)
            if options:
                selected = selected.item
            if selected is None:
                if options:
                    continue
                return
            index = episodes.index(selected)
            if options or not selected['available']:
                self._show_library_options(selected)
            else:
                last = self._play_library_item(selected, episodes)
                index = episodes.index(last)

    def _play_library_item(self, row, episodes=()):
        """Play one file and offer the next downloaded episode; return the last one played."""
        while True:
            self._restore_media_context(row)
            result = self.play_video(
                row['path'],
                local_file=True,
                title=row['download_title'],
                season_num=row.get('season_number'),
                ep_num=row.get('episode_number'),
                ep_title=row.get('episode_title'),
                content_type=row.get('content_type') or 'movie',
            )
            if result == PlaybackOutcome.FAILED:
                self.run_fzf(['Back'], title='Playback failed', subtitle='mpv could not play this file.')
                return row
            position = next((i for i, item in enumerate(episodes) if item is row), None)
            following = (None if position is None else
                         next((item for item in episodes[position + 1:] if item['available']), None))
            if result != PlaybackOutcome.FINISHED or following is None:
                return row
            if self.run_fzf([f"Play next · {escape(following['download_title'])}", 'Back to library'],
                            title='Playback finished') != 0:
                return row
            row = following

    def _show_library_options(self, row):
        from .storage import show_in_folder
        actions = (['Play', 'Show in folder', 'Delete file from disk'] if row['available']
                   else ['Download again'])
        # A disconnected drive can come back, so forgetting it needs the explicit action below.
        actions += ['Remove from library (keep file)' if row.get('state') != 'missing' else 'Remove from library', 'Back']
        hints = {'missing': 'The file was deleted or moved.',
                 'changed': 'The file differs from the verified download. Downloading again keeps the changed copy aside.',
                 'offline': f"Connect the drive that contains {row.get('directory')}, or download again."}
        choice = self.run_fzf(actions, title=escape(row['download_title']),
                              subtitle=hints.get(row.get('state'), str(row.get('path'))))
        action = actions[choice] if isinstance(choice, int) else 'Back'
        try:
            if action == 'Play':
                self._play_library_item(row)
            elif action == 'Show in folder':
                show_in_folder(row['path'])
            elif action == 'Download again':
                self._download_again([row])
            elif action == 'Delete file from disk':
                if self.run_fzf(['Keep file', f"Delete permanently ({format_size(row.get('bytes'))})"],
                                title=f"Delete {escape(row['download_title'])}?",
                                subtitle='This cannot be undone.') == 1:
                    self.media_store.delete_media(row['id'])
            elif action.startswith('Remove from library'):
                self.media_store.forget_media([row['id']])
        except (OSError, ValueError) as exc:
            self.run_fzf(['Back'], title='Action could not complete', subtitle=str(exc))

    def _show_series_options(self, show):
        absent = [row for row in show['episodes'] if not row['available']]
        deleted = [row['id'] for row in absent if row.get('state') == 'missing']
        actions = (['Open episodes']
                   + ([f'Download {len(absent)} unavailable episodes again'] if absent else [])
                   + ([f'Remove {len(deleted)} entries whose files were deleted'] if deleted else [])
                   + ['Back'])
        choice = self.run_fzf(actions, title=escape(show['group']))
        action = actions[choice] if isinstance(choice, int) else 'Back'
        if action == 'Open episodes':
            self._show_library_series(show['key'])
        elif action.startswith('Download'):
            self._download_again(absent)
        elif action.startswith('Remove'):
            self._forget_library_entries(deleted)

    def _forget_library_entries(self, identities):
        if self.run_fzf(['Remove from library', 'Keep them'],
                        title=f'Remove {len(identities)} entries?',
                        subtitle='Their files are already gone. Watch history is kept.') == 0:
            self.media_store.forget_media(identities)

    def _download_again(self, rows):
        from .download import check_download_tools
        try:
            check_download_tools()
        except RuntimeError as exc:
            self.run_fzf(['Back'], title='Download tools required', subtitle=str(exc))
            return
        self._request_downloads([
            {**row, 'manager': 'builtin' if row.get('manager') == 'idm' else row.get('manager')} for row in rows])

    async def show_download_queue(self):
        # A closed or crashed session can leave jobs marked as active.
        self.download_worker.release_interrupted()
        while True:
            counts = self.media_store.counts()
            active, waiting = counts.get('running', 0), counts.get('pending', 0)
            failed = counts.get('failed', 0) + counts.get('cancelled', 0)
            finished = counts.get('completed', 0) + counts.get('cancelled', 0) + counts.get('delegated', 0)
            running = self.download_worker.is_running()
            choice = self.run_fzf(
                [
                    f'Open live downloads ({active} active · {waiting} waiting)',
                    'Queue is running' if running else f'Start/resume queue ({active + waiting})',
                    f'Retry failed/cancelled ({failed})',
                    f'Clear finished from this list ({finished})',
                    'Clean up leftover download data',
                    'Back',
                ],
                title='Downloads',
                subtitle=self._worker_error() or 'r: retry failed/cancelled · Esc: back',
                shortcuts={'r': 2},
            )
            if choice in (None, 5):
                return
            if choice == 0:
                self.show_live_downloads()
            elif choice == 1 and not running:
                if active + waiting:
                    self.download_worker.start()
                    self._worker_error(wait=True)
                    self.show_live_downloads()
                else:
                    self.run_fzf(['Back'], title='Nothing is waiting to download')
            elif choice == 2:
                if failed:
                    self.download_worker.retry()
                    self.show_live_downloads()
                else:
                    self.run_fzf(['Back'], title='No failed downloads')
            elif choice == 3 and finished:
                removed = self.media_store.clear_finished()
                self.run_fzf(['Back'], title=f'{removed} entries cleared',
                             subtitle='Your files and library are unchanged.')
            elif choice == 4:
                self._clean_leftovers()

    def _clean_leftovers(self):
        from .storage import leftover_files, remove_leftovers
        with CONSOLE.status('Looking for leftover download data…'):
            files = leftover_files(self.media_store, self.config.download_dir)
            size = sum(path.stat().st_size for path in files if path.exists())
        if not files:
            self.run_fzf(['Back'], title='Nothing to clean up')
            return
        if self.run_fzf(
            ['Keep', f'Delete leftovers ({format_size(size)})'],
            title='Clean up leftover download data?',
            subtitle='Only fragments of finished downloads. Videos, unfinished downloads and recovered copies are kept.',
        ) == 1:
            self.run_fzf(['Back'], title=f'{format_size(remove_leftovers(files))} freed')

    def _retry_download(self, identity):
        latest = next((job for job in self.media_store.jobs() if job['id'] == identity), None)
        if latest and latest['status'] in ('failed', 'cancelled'):
            return self.download_worker.retry(identity)
        return False

    def _cancel_download(self, identity):
        if self.download_worker.cancel(identity) is False:
            self.run_fzf(['Back'], title='This download could not be cancelled here',
                         subtitle='It has finished, or another cenima-cli window is running it.')

    def show_live_downloads(self):
        while True:
            jobs = self.media_store.jobs()
            if not jobs:
                self.run_fzf(['Back'], title='No queued downloads')
                return
            selected = RichPicker(CONSOLE, self.theme).pick(
                jobs,
                format_func=self._download_row,
                title='Live downloads',
                subtitle='Enter: actions · r: retry · c: cancel · x: remove · Esc: back',
                header=self._download_row,
                initial_index=next((i for i, job in enumerate(jobs)
                                    if job['status'] == 'running'),
                                   next((i for i, job in enumerate(jobs)
                                         if job['status'] == 'pending'), 0)),
                shortcuts={'r': 'retry', 'c': 'cancel', 'x': 'remove', 'q': 'back'},
                refresh_items=self.media_store.jobs,
                item_key=lambda job: job['id'],
            )
            if selected is None:
                return
            shortcut = selected.action if isinstance(selected, PickerAction) else None
            if shortcut == 'back':
                return
            if shortcut:
                selected = selected.item
                if selected is None:
                    continue
            elif isinstance(selected, int):
                selected = jobs[selected]
            latest = next((job for job in self.media_store.jobs() if job['id'] == selected['id']), None)
            if latest is None:
                continue
            status = latest['status']
            retryable = status in ('failed', 'cancelled')
            cancellable = status in ('pending', 'running')
            if shortcut:
                if shortcut == 'retry':
                    self._retry_download(latest['id'])
                elif shortcut == 'cancel' and cancellable:
                    self._cancel_download(latest['id'])
                elif shortcut == 'remove' and status != 'running':
                    self.media_store.remove_job(latest['id'])
                continue
            actions = (
                ['Retry item'] + (['View error'] if latest['error'] else []) if retryable
                else ['Cancel item'] if cancellable
                else ['Download here instead'] if status == 'delegated'
                else []
            )
            if status != 'running':
                actions.append('Remove from this list')
            actions.append('Back')
            detail = latest['error'] or latest.get('progress') or status
            decision = self.run_fzf(
                actions,
                title=escape(latest['download_title']),
                subtitle=detail[:200],
                shortcuts={'r': 0} if retryable else None,
            )
            action = actions[decision] if decision is not None else 'Back'
            if action == 'Retry item':
                self._retry_download(latest['id'])
            elif action == 'Cancel item':
                self._cancel_download(latest['id'])
            elif action == 'Download here instead':
                self.media_store.request({**latest, 'manager': 'builtin'}, latest['directory'])
                self.download_worker.start()
            elif action == 'Remove from this list':
                self.media_store.remove_job(latest['id'])
            elif action == 'View error':
                lines = [
                    part
                    for line in latest['error'].splitlines()
                    for part in textwrap.wrap(line, width=max(20, CONSOLE.width - 8))
                ]
                result = self.run_fzf(
                    lines or ['No diagnostics'],
                    title='Transfer failure',
                    subtitle='r: retry · Enter / Esc: return',
                    shortcuts={'r': 'retry'},
                )
                if isinstance(result, PickerAction):
                    self._retry_download(latest['id'])

    @staticmethod
    def _download_row(job=None):
        """Fixed cell-width columns; no job renders the matching column header."""
        # Panel borders/padding, selection marker and optional scrollbar.
        width = max(1, CONSOLE.width - 8)
        title_width = max(1, min(40, width // 3))
        show_bar = width >= 82
        bar_width = 10 if width >= 92 else 6
        progress_width = bar_width + 9 if show_bar else 6
        status_width = 9
        detail_width = max(0, width - title_width - status_width - progress_width - 6)
        if job is None:
            columns = [set_cell_size('Title', title_width),
                       set_cell_size('Status', status_width),
                       set_cell_size('Progress', progress_width)]
            if detail_width >= 8:
                columns.append(set_cell_size('Speed / ETA / Detail', detail_width))
            return escape(set_cell_size('  '.join(columns), width))
        progress = str(job.get('progress') or '')
        match = re.search(r'(\d+(?:\.\d+)?)%', progress)
        percentage = min(100, max(0, float(match[1]))) if match else None
        if job['status'] == 'completed':
            percentage = 100
        amount = f'{percentage:5.1f}%' if percentage is not None else '     —'
        if show_bar:
            filled = int(percentage / 100 * bar_width) if percentage is not None else 0
            amount = '[' + '#' * filled + '-' * (bar_width - filled) + '] ' + amount
        status = {'pending': 'Queued', 'running': 'Active', 'delegated': 'In IDM'}.get(job['status'], job['status'].title())
        title = ''.join(ch if ch.isprintable() else ' ' for ch in str(job['download_title']))
        if cell_len(title) > title_width:
            title = set_cell_size(title, title_width - 1) + '…'
        detail = re.sub(r'^\s*\d+(?:\.\d+)?%\s*(?:[·|]\s*)?', '', progress).strip()
        if job['status'] == 'completed':
            detail = 'Already present' if 'Already present' in progress else 'Complete'
        elif job['status'] == 'pending' and not detail:
            detail = 'Waiting'
        detail = ''.join(ch if ch.isprintable() else ' ' for ch in detail)
        columns = [set_cell_size(title, title_width), set_cell_size(status, status_width), amount]
        if detail_width >= 8:
            columns.append(set_cell_size(detail, detail_width))
        return escape(set_cell_size('  '.join(columns), width))

    async def search_and_open(self, query: str):
        """Open the title with exactly this name, or let the user pick from the results."""
        return await self.search_titles(query, open_exact=True)

    def theme_selector(self):
        theme_names = list(THEMES.keys())

        def fmt_theme(name):
            if name == "auto":
                auto_theme = get_auto_theme(refresh=True)
                indicator = " ★" if name == self.config.theme else ""
                return f"[{auto_theme['primary']}]● Auto Detect ({auto_theme['source']}){indicator}[/]"
            colors = THEMES[name]
            indicator = " ★" if name == self.config.theme else ""
            return f"[{colors['primary']}]● {name.title()}{indicator}[/]"

        idx = self.run_fzf(
            [fmt_theme(t) for t in theme_names],
            prompt="🎨 Theme ❯ ",
            title="🎨 Select Theme",
            header="Current theme marked with ★"
        )

        if idx is not None:
            self.config.theme = theme_names[idx]
            self.config.save()
            self.log("✓", f"Theme changed to {theme_names[idx].title()}", f"bold {self.theme['primary']}")
            time.sleep(0.5)

    def show_help(self):
        self.banner()
        theme = self.theme

        CONSOLE.print(f"[bold {theme['primary']}]📚 Commands[/bold {theme['primary']}]")
        CONSOLE.print("[dim]/history     - View recent watch history & continue watching[/dim]")
        CONSOLE.print("[dim]/continue    - Resume your most recent unfinished title[/dim]")
        CONSOLE.print("[dim]/last-eps    - Browse latest added episodes[/dim]")
        CONSOLE.print("[dim]/last-mv     - Browse latest added movies[/dim]")
        CONSOLE.print("[dim]/watch-later - Open your saved Watch Later list[/dim]")
        CONSOLE.print("[dim]/downloads   - Live progress, retry, cancel, and clean up downloads[/dim]")
        CONSOLE.print("[dim]/library     - Play, re-download, or remove downloaded shows and movies[/dim]")
        CONSOLE.print("[dim]/settings    - Configure media folder, quality, subtitles[/dim]")
        CONSOLE.print("[dim]/doctor      - Run environment diagnostics[/dim]")
        CONSOLE.print("[dim]/theme       - Change color theme[/dim]")
        CONSOLE.print("[dim]/help        - Show this help[/dim]")
        CONSOLE.print("[dim]/version     - Show version info[/dim]")
        CONSOLE.print("[dim]exit         - Quit the application[/dim]")
        CONSOLE.print("")
        CONSOLE.print(f"[bold {theme['primary']}]🎮 Controls[/bold {theme['primary']}]")
        CONSOLE.print("[dim]↑/↓ (j/k) - Navigate item lists[/dim]")
        CONSOLE.print("[dim]/         - Live filter list items[/dim]")
        CONSOLE.print("[dim]PgUp/PgDn - Page scroll up / down[/dim]")
        CONSOLE.print("[dim]Home/End  - Jump to top / bottom[/dim]")
        CONSOLE.print("[dim]Enter     - Select item[/dim]")
        CONSOLE.print("[dim]Esc (b)   - Go back / Clear filter[/dim]")
        CONSOLE.print("[dim]Type      - Filter results[/dim]")
        CONSOLE.print("")
        input("Press Enter to continue...")

    def _unknown_command(self, query):
        known = ['/history', '/continue', '/last-eps', '/last-mv', '/watch-later', '/downloads', '/library',
                 '/settings', '/doctor', '/theme', '/help', '/version', '/export', '/import', '/folder']
        close = get_close_matches(query.lower().split()[0], known, n=1, cutoff=0.5)
        self.run_fzf(['Back'], title=escape(f'Unknown command: {query}'),
                     subtitle=f"Did you mean {close[0]}? " if close else '/help lists every command')

    async def search_flow(self):
        if not getattr(self, '_address_checked', False):
            self._address_checked = True
            threading.Thread(target=self.check_site_address, daemon=True).start()
        while True:
            self.banner()
            theme = self.theme
            CONSOLE.print(f"[{theme['primary']}]Search [dim]• movies • series • anime[/dim][/{theme['primary']}]")
            notice = self._download_notice()
            if notice:
                CONSOLE.print(f"[dim]{notice}[/dim]")
            custom_prompt = CustomPrompt(CONSOLE, theme)

            recent = RecentSearches()
            remember = getattr(self.config, 'remember_searches', True)
            if not hasattr(self, 'search_history'):
                self.search_history = recent.load() if remember else []
            if self.search_history:
                CONSOLE.print("[dim]↑ recent searches[/dim]")

            query = custom_prompt.ask(
                f"[{theme['accent']}]❯[/{theme['accent']}]",
                history=self.search_history,
            )

            if not query:
                continue

            query = query.strip()
            if not query:
                continue

            if query.lower() in ('exit', 'quit', '/exit', '/quit'):
                if not self.confirm_exit():
                    continue
                self.goodbye()
                sys.exit(0)

            if query.startswith('/'):
                if not await self.handle_command(query):
                    self._unknown_command(query)
                continue

            self.search_history = [item for item in self.search_history
                                   if item.casefold() != query.casefold()] + [query]
            if remember:
                recent.add(query)

            await self.search_titles(query)

    async def search_titles(self, query, open_exact=False):
        """Search, then browse the results until the user goes back."""
        from .search import find_titles, relevance
        found = await self._load_with_retry(f"Searching for {query}", find_titles, scraper, query)
        if found is None:
            return NavigationOutcome.BACK
        if not found.results:
            self.run_fzf(['Back to search'], title=escape(f'No titles match "{query}"'),
                         subtitle='Check the spelling, or try fewer words')
            return NavigationOutcome.BACK
        if open_exact and found.exact:
            exact = [item for item in found.results if relevance(item, query)[0] == 0]
            if len(exact) == 1:
                return await self.show_details_flow(exact[0])
        return await self._browse_results(query, found)

    @staticmethod
    def _result_label(item):
        if item.get('load_more'):
            return "[dim]⤓ Load more results…[/]"
        icon, color = {'movie': ('🎬', 'blue'), 'series': ('📺', 'magenta')}.get(item['type'], ('🎌', 'cyan'))
        metadata = item.get('metadata') or {}
        year = metadata.get('year')
        year_text = f" ({escape(str(year))})" if year and str(year).lower() != 'n/a' else ""
        rating = metadata.get('rating') or metadata.get('imdb_rating')
        rating_text = f" [gold1]★{rating}[/]" if rating else ""
        quality_text = ""
        if metadata.get('quality'):
            name = str(metadata['quality']).upper()
            shade = 'red' if 'CAM' in name else 'cyan' if 'BLURAY' in name else 'green' if 'WEB' in name else 'white'
            quality_text = f" [{shade}]· {escape(str(metadata['quality']))}[/]"
        return (f"{icon} [{color}]{item['type'].title().ljust(8)}[/]│ "
                f"{escape(clean_show_title(item['title']))}{year_text}{rating_text}{quality_text}")

    async def _browse_results(self, query, found):
        from .search import load_more
        results, page, more, index = list(found.results), 1, found.more, 0
        while True:
            entries = results + ([{'load_more': True}] if more else [])
            count = f"{len(results)} {'match' if len(results) == 1 else 'matches'}"
            selected = self.run_fzf_objects(
                entries, self._result_label, prompt="🎯 Select ❯ ",
                title=escape(f'🔍 Results for "{query}"' if found.exact
                             else f'🔍 No exact match for "{query}" · similar titles'),
                header=f"{count} · Enter: open · Esc: back to search",
                initial_index=index,
            )
            if selected is None:
                return NavigationOutcome.BACK
            if selected.get('load_more'):
                loaded = await self._load_with_retry("Loading more results", load_more, scraper, query, results, page)
                if loaded is None:
                    continue
                fresh, page, more = loaded
                index = len(results) if fresh else max(0, len(results) - 1)
                results += fresh
                continue
            index = next(i for i, item in enumerate(entries) if item is selected)
            if await self.show_details_flow(selected) == NavigationOutcome.SEARCH:
                return NavigationOutcome.SEARCH

    @staticmethod
    def _fetch_details(show):
        """Extra search pages list single episodes; open the show they belong to."""
        url = show['url']
        if show.get('type') in ('series', 'anime') and re.search(r'الحلقة|episode', unquote(url), re.I):
            parent = scraper.get_episode_context({'url': url, 'show_title': clean_show_title(show.get('title', ''))})
            url = (parent or {}).get('show_url') or url
        return scraper.get_show_details(url)

    async def show_details_flow(self, show):
        details = await self._load_with_retry(
            "Loading title", self._fetch_details, show,
            empty_message="This title's page could not be loaded. Check your connection, then retry.")
        if not details:
            return NavigationOutcome.BACK

        self.current_show_url = details.get('url') or show.get('url')
        self._display_show_overview(details)

        show_type = details.get('type')
        if show_type == 'movie':
            return await self.handle_movie(details)
        return await self.handle_series(details)

    async def handle_movie(self, details):
        watch_item = {
            'title': details.get('title'),
            'show_title': self.current_show_title,
            'show_url': details.get('url') or getattr(self, 'current_show_url', None),
            'url': details.get('url') or getattr(self, 'current_show_url', None),
            'content_type': 'movie',
        }
        saved = getattr(self, 'watch_later', None) and self.watch_later.contains(watch_item)
        action = self.run_fzf(
            [
                "Play",
                "Download",
                "Remove from Watch Later" if saved else "Add to Watch Later",
                "Back",
            ],
            title=self.current_show_title,
        )
        if action in (None, 3):
            return NavigationOutcome.BACK
        if action == 1:
            await self.download_items([details])
            return NavigationOutcome.BACK
        if action == 2:
            if saved:
                self.watch_later.remove(watch_item)
            else:
                self.watch_later.add(watch_item)
            return NavigationOutcome.BACK

        servers = details.get('servers', [])
        if not servers:
            servers = await self._load_with_retry(
                "Loading servers", scraper.fetch_episode_servers, details,
                empty_message="No streaming servers available for this movie.",
            )
            if not servers:
                return NavigationOutcome.BACK

        while True:
            try:
                result = await self.select_and_play(servers, self.current_show_title or clean_show_title(details.get('title', '')))
            except Exception as exc:
                self.log("⚠", escape(f"Playback failed: {exc}"), self.theme["error"])
                result = PlaybackOutcome.FAILED
            if result != PlaybackOutcome.FAILED:
                return NavigationOutcome.BACK
            if self.run_fzf(["Retry playback", "Back"], title="Playback unavailable") != 0:
                return NavigationOutcome.BACK

    def _episode_sort_key(self, episode):
        num = episode.get('episode_number') or episode.get('display_number')
        try:
            return float(str(num).strip())
        except Exception:
            return float('inf')

    def _normalize_episode_number(self, value):
        if value is None:
            return "?"
        try:
            num = float(str(value).strip())
            if num.is_integer():
                return str(int(num))
            return str(num).rstrip('0').rstrip('.')
        except Exception:
            return str(value).strip() or "?"

    def _clean_episode_title(self, title, num_label):
        if not title:
            return ""
        t = title.strip()
        junk_patterns = [
            r'\b(?:1080p|720p|480p|360p)\b',
            r'\b(?:WEB-DL|BluRay|HDTV|CAM)\b',
            r'\b(?:x264|x265|HEVC)\b',
            r'\b\d+\.\d*\b',
            r'\b\.\d+\b',
            r'\b\d+\.\b',
            r'[★⭐]\s*\d+\.?\d*',
            r'\[\s*\d+\.?\d*\s*\]',
            r'\b(?:Season|الموسم)\s*\d+',
            r'\b(?:Episode|الحلقة)\s*\d+',
        ]
        for pat in junk_patterns:
            t = re.sub(pat, '', t, flags=re.IGNORECASE)
        patterns = [
            rf'^(?:Episode\s+)?0*{re.escape(str(num_label))}\s*[\.\-:]\s*',
            r'^[\s\.\-:]*\d+\s*[\.\-:]\s*'
        ]
        for pat in patterns:
            t = re.sub(pat, '', t, flags=re.IGNORECASE)
        if hasattr(self, 'current_show_title') and self.current_show_title:
            t = re.sub(re.escape(self.current_show_title), '', t, flags=re.IGNORECASE)
        return t.strip(' .-_:')

    def _format_episode_label(self, episode):
        num_raw = episode.get('display_number') or episode.get('episode_number')
        num_label = self._normalize_episode_number(num_raw)

        season_num = self.current_season.get('season_number') if self.current_season else None
        prog = self.history.get_progress(
            self.current_show_title,
            season_num,
            num_label,
            show_url=getattr(self, "current_show_url", None),
            season_part=(self.current_season or {}).get("season_part"),
        )

        badge = "📺"
        status_str = ""
        if prog:
            if prog.status == WatchStatus.COMPLETED or prog.progress_pct >= 85.0:
                badge = "👁️ "
                status_str = " [green][Watched][/]"
            elif prog.status == WatchStatus.IN_PROGRESS and prog.progress_pct > 0:
                badge = "⏳"
                pos_fmt = format_seconds(prog.time_pos)
                status_str = f" [yellow][{int(prog.progress_pct)}% · {pos_fmt}][/]"

        if str(num_label).lower().startswith(("episode", "ep")):
            ep_text = num_label
        elif str(num_label).replace('.', '', 1).isdigit():
            ep_text = f"Episode {num_label}"
        else:
            ep_text = str(num_label)

        return f"{badge} {ep_text}{status_str}"

    def _display_show_overview(self, details):
        title = clean_show_title(details.get("title", ""))
        if not title:
            title = details.get("title", "Untitled")

        self.current_show_title = title
        theme = self.theme

        metadata = details.get('metadata', {}) or {}
        year = metadata.get('year') or details.get('year')
        rating = metadata.get('rating') or metadata.get('imdb_rating')
        show_type = details.get('type', 'unknown').title()
        quality = metadata.get('quality')
        seasons = len(details.get('seasons', [])) if details.get('seasons') else None

        type_emoji = "🎬" if show_type.lower() == 'movie' else "📺" if show_type.lower() == 'series' else "🎌"

        parts = [f"[bold {theme['primary']}]{escape(title)}[/bold {theme['primary']}]"]

        if year and str(year).lower() not in ('unknown', 'n/a'):
            parts.append(f"📅 {year}")

        if rating:
            parts.append(f"[#daa520]⭐ {rating}[/#daa520]")

        if quality:
            parts.append(f"📀 {quality}")

        parts.append(f"{type_emoji} {show_type}")

        if seasons is not None and show_type.lower() != "movie":
            parts.append(f"📂 {seasons} Seasons")

        info = " • ".join(parts)
        CONSOLE.print(info)

        description = (details.get('description') or details.get('story') or "").strip()
        if description:
            CONSOLE.print(Text(description[:200] + "..." if len(description) > 200 else description, style="dim"))
        CONSOLE.print("")

        self.current_overview_panel = Group(
            Text.from_markup(info),
            Text(description[:200] + "..." if len(description) > 200 else description, style="dim") if description else Text("")
        )

    async def _load_with_retry(self, label, operation, *args, empty_message=None):
        """Retry a recoverable operation without losing the current screen."""
        while True:
            error = None
            try:
                self.banner()
                with CONSOLE.status(Text(label + " …", style=self.theme.get("primary", "cyan")), spinner="dots"):
                    result = await asyncio.to_thread(operation, *args)
                if result:
                    return result
            except Exception as exc:
                error = str(exc)
            message = f"{label}: {error}" if error else (empty_message or "Nothing available.")
            if self.run_fzf(["Retry", "Back"], title=label, subtitle=message,
                            header="Retry this step or return to the previous screen") != 0:
                return None

    async def handle_series(self, details):
        seasons = details.get("seasons", [])
        if not seasons:
            self.run_fzf(["Back"], title="No seasons available")
            return NavigationOutcome.BACK

        season_index = 0
        while True:
            if len(seasons) == 1:
                selected = seasons[0]
            else:
                def fmt_season(s):
                    return s.get("display_label") or f"Season {s.get('season_number', '?')}"

                selected = self.run_fzf_objects(
                    seasons,
                    fmt_season,
                    prompt="📂 Season ❯ ",
                    title=escape(self.current_show_title),
                    header="Select a season · Esc: back",
                    initial_index=season_index,
                )
                if selected is None:
                    return NavigationOutcome.BACK
                season_index = seasons.index(selected)

            outcome = await self.handle_season_episodes(selected, seasons)
            if outcome == NavigationOutcome.SEARCH:
                return outcome
            if len(seasons) == 1:
                return NavigationOutcome.BACK

    async def handle_season_episodes(self, selected_season, all_seasons=None):
        season_label = selected_season.get("display_label") or f"Season {selected_season.get('season_number', '?')}"
        episodes = await self._load_with_retry(
            "Loading episodes", scraper.fetch_season_episodes, selected_season,
            empty_message=f"No episodes available for {season_label}.",
        )
        if not episodes:
            return NavigationOutcome.BACK

        episodes = sorted(episodes, key=self._episode_sort_key)
        previous_url = None
        if self.current_season and self.current_season.get("url") == selected_season.get("url") and self.current_episodes:
            previous_url = self.current_episodes[self.current_episode_index].get("url")
        self.current_season = selected_season
        self.current_episodes = episodes
        self.current_episode_index = next(
            (i for i, episode in enumerate(episodes) if episode.get("url") == previous_url), 0
        )

        while True:
            badge = self._download_badges()
            selected = self.run_fzf_objects(
                episodes,
                lambda episode: self._format_episode_label(episode) + badge(episode),
                prompt="🎬 Episode ❯ ",
                title=escape(f"{self.current_show_title} — {season_label}"),
                header=f"{len(episodes)} episodes · Enter: play · d: download · m: multi-select · Esc: back",
                initial_index=self.current_episode_index,
                shortcuts={'d': 'download', 'm': 'batch-download'},
            )
            if selected is None:
                return NavigationOutcome.BACK
            if isinstance(selected, PickerAction):
                if selected.action == 'download' and selected.item is not None:
                    await self.download_items([selected.item], selected_season)
                elif selected.action == 'batch-download':
                    await self.download_episode_batch(episodes, selected_season)
                continue

            self.current_episode_index = episodes.index(selected)
            while True:
                episode = episodes[self.current_episode_index]
                result = await self.play_episode(episode, season_label)
                if result != PlaybackOutcome.FINISHED:
                    break
                outcome = await self.prompt_next_episode()
                if outcome == NavigationOutcome.SEARCH:
                    return outcome
                if outcome != NavigationOutcome.NEXT:
                    break
                self.current_episode_index += 1

    async def play_episode(self, episode, season_label):
        episode_num = self._normalize_episode_number(episode.get("episode_number") or episode.get("display_number"))
        episode_title = self._clean_episode_title(episode.get("title", ""), episode_num)
        self.banner()
        self._print_focus_panel(self.current_show_title, f"{season_label} · Episode {episode_num}")

        servers = await self._load_with_retry(
            "Loading servers", scraper.fetch_episode_servers, episode,
            empty_message="No streaming servers available for this episode.",
        )
        if not servers:
            return PlaybackOutcome.CANCELLED

        while True:
            try:
                result = await self.select_and_play(
                    servers,
                    f"{season_label} · Episode {episode_num}",
                    is_episode=True,
                    season_num=self.current_season.get("season_number"),
                    ep_num=episode_num,
                    ep_title=episode_title,
                )
            except Exception as exc:
                self.log("⚠", escape(f"Playback failed: {exc}"), self.theme["error"])
                result = PlaybackOutcome.FAILED
            if result != PlaybackOutcome.FAILED:
                return result
            if self.run_fzf(["Retry playback", "Back to Episodes"], title="Playback unavailable") != 0:
                return PlaybackOutcome.CANCELLED

    def _download_badges(self):
        """Mark catalog episodes that are already downloaded or waiting in the queue."""
        try:
            known = self.media_store.library_status()
        except (OSError, sqlite3.Error):
            known = {}
        labels = {'available': ' [green]✓ Downloaded[/]', 'active': ' [cyan]⬇ In queue[/]'}
        return lambda episode: labels.get(known.get(canonical_content_url(str(episode.get('url') or ''))), '')

    async def download_episode_batch(self, episodes, season):
        """Let the user choose episodes without assuming the whole season."""
        badge = self._download_badges()
        formatted = [self._format_episode_label(episode) + badge(episode) for episode in episodes]
        chosen = self.run_fzf(
            formatted,
            prompt="⬇️ Episodes ❯ ",
            title="Batch download episodes",
            subtitle="Tab: toggle episode · a: select/clear all · Enter: queue · Esc: back",
            multi=True,
            shortcuts={'a': 'toggle-all'},
        )
        if not chosen:
            return
        await self.download_items([episodes[index] for index in chosen], season)

    async def download_items(self, items, season=None):
        await self._queue_download_entries([(item, season) for item in items])

    async def _queue_download_entries(self, entries):
        from .download import check_download_tools, media_title
        from .managers import detected_managers
        if not entries:
            return
        try:
            check_download_tools()
        except RuntimeError as exc:
            self.run_fzf(["Back"], title="Download tools required", subtitle=str(exc))
            return

        managers = list(detected_managers())
        manager = managers[0]
        if len(managers) > 1:
            choice = self.run_fzf(download_engine_labels(managers), title='Download engine')
            if choice is None:
                return
            manager = managers[choice]
        records = []
        for item, season in entries:
            ep_num = self._normalize_episode_number(item.get('episode_number') or item.get('display_number')) if season else None
            records.append({
                'catalog_url': item['url'],
                'show_url': getattr(self, 'current_show_url', None) or item.get('url'),
                'show_title': self.current_show_title,
                'download_title': media_title(
                    self.current_show_title,
                    (season or {}).get('season_number'),
                    ep_num,
                    (season or {}).get('season_part'),
                ),
                'content_type': 'series' if season else 'movie',
                'season_number': (season or {}).get('season_number'),
                'season_part': (season or {}).get('season_part'),
                'season_label': (season or {}).get('display_label'),
                'episode_number': ep_num,
                'episode_title': item.get('title') if season else None,
                'manager': manager,
            })
        self._request_downloads(records)

    def _request_downloads(self, records):
        """Queue records with current preferences and report what really happened."""
        def preference(name, default):
            value = getattr(self.config, name, None)
            return value if isinstance(value, str) and value else default
        directory = Path(preference('download_dir', str(Path.home() / 'Downloads' / 'cenima-cli'))).expanduser()
        quality, speed = preference('download_quality', 'best'), preference('download_speed', 'unlimited')
        totals = {'queued': 0, 'active': 0, 'available': 0}
        for record in records:
            _, outcome = self.media_store.request({**record, 'quality': quality, 'speed': speed}, directory)
            totals[outcome] += 1
        parts = [text for text in (
            f"{totals['queued']} added" if totals['queued'] else '',
            f"{totals['active']} already in the queue" if totals['active'] else '',
            f"{totals['available']} already in your library" if totals['available'] else '',
        ) if text]
        if not totals['queued'] and not totals['active']:
            self.run_fzf(['Back'], title='Already downloaded', subtitle=' · '.join(parts) + ' · /library')
            return
        self.download_worker.start()
        parts.append(self._worker_error(wait=True) or '/downloads shows live progress')
        choice = self.run_fzf(
            ['Keep browsing', 'Open Downloads'],
            title='Queued in background' if totals['queued'] else 'Already in the queue',
            subtitle=' · '.join(parts),
        )
        if choice == 1:
            self.show_live_downloads()

    def _worker_error(self, wait=False):
        worker = getattr(self, '_download_worker', None)
        error = worker.startup_error() if worker is not None and wait else getattr(worker, 'error', '')
        if not isinstance(error, str) or not error:
            return ''
        if 'another session' in error:
            return 'Another cenima-cli window is running the queue and will download these'
        return error

    async def run_download_queue(self, retry_failed=False):
        self.download_worker.start(retry_failed=retry_failed)

    async def select_and_play(self, servers, title_context, is_episode=False, season_num=None, ep_num=None, ep_title=None):
        theme = self.theme

        if not servers:
            self.log("✗", "No servers available", theme['error'])
            await asyncio.sleep(1)
            return PlaybackOutcome.CANCELLED

        primary_color = theme.get('primary', 'cyan')

        def is_vidtube_server(s):
            url_str = str(s.get('embed_url') or '').lower()
            name_str = str(s.get('name') or '').lower()
            return any(k in url_str for k in ['vidtube', 'cdn-video', 'serv-stream']) or 'videotube' in name_str

        vidtube_server = next((s for s in servers if is_vidtube_server(s)), None)
        if vidtube_server and not is_episode:
            selected_server = vidtube_server
            video_url = selected_server.get('video_url')
            srv_url = selected_server.get('embed_url') or scraper.base_url

            if not video_url:
                with Progress(
                    SpinnerColumn("star"),
                    TextColumn("[progress.description]{task.description}"),
                    console=CONSOLE,
                    transient=True
                ) as progress:
                    progress.add_task(f"[{primary_color}]Resolving VidTube stream...", total=None)
                    proc = ServerProcessor()
                    video_url = await asyncio.to_thread(proc.extract, srv_url, scraper.base_url)

            if video_url:
                if hasattr(video_url, "referer") and video_url.referer:
                    referer = video_url.referer
                else:
                    referer = "https://down.vidtube.one/"

                self.log("▶️", f"Launching player with {selected_server.get('name')}...")
                await asyncio.sleep(0.1)

                return self.play_video(
                    video_url,
                    referer=referer,
                    title=title_context,
                    season_num=season_num,
                    ep_num=ep_num,
                    ep_title=ep_title,
                    content_type="series" if is_episode else "movie"
                )

        checker = ServerHealthChecker(referer=scraper.base_url)
        loop = asyncio.get_running_loop()

        with Progress(
            SpinnerColumn("dots2"),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=25),
            TextColumn(f"[bold {primary_color}]{{task.completed}}/{{task.total}}[/]"),
            console=CONSOLE,
            transient=True
        ) as progress:
            ptask = progress.add_task(f"[{primary_color}]Checking servers...", total=len(servers))

            def advance():
                loop.call_soon_threadsafe(progress.advance, ptask, 1)

            servers = await asyncio.to_thread(checker.probe_all, servers, 16, advance)
            await asyncio.sleep(0)

        total_servers = len(servers)
        live_count = sum(1 for s in servers if s.get("health") == LIVE)
        slow_count = sum(1 for s in servers if s.get("health") == SLOW)

        if total_servers == 1 and live_count == 1:
            selected_server = servers[0]
        else:
            def fmt_server(s):
                name = escape(str(s.get('name') or 'Server'))
                health = s.get('health', OFFLINE)
                if health == LIVE:
                    return f"[green]🟢[/] [green]Online [/] {name}"
                if health == SLOW:
                    return f"[yellow]🟡[/] [yellow]Slow   [/] {name}"
                return f"[red]🔴[/] [dim red]Offline[/] {name}"

            summary = []
            if live_count:
                summary.append(f"🟢 {live_count}/{total_servers} online")
            if slow_count:
                summary.append(f"🟡 {slow_count} slow")
            if not summary:
                summary.append(f"⚠️  No server online ({total_servers} checked)")
            subtitle = " · ".join(summary) + f" · {title_context}"

            selected_server = self.run_fzf_objects(
                servers,
                fmt_server,
                prompt="📡 Server ❯ ",
                title="📡 Select Streaming Server",
                subtitle=subtitle,
                header=None
            )
        if not selected_server:
            return PlaybackOutcome.CANCELLED

        video_url = selected_server.get('video_url')
        srv_url = selected_server.get('embed_url') or scraper.base_url

        if not video_url:
            name = selected_server.get('name', 'Server')
            if selected_server.get('health') == OFFLINE:
                self.log("⚠️", f"{name} was marked offline — retrying anyway...", f"bold {theme['error']}")
            else:
                self.log("🔄", f"Resolving {name}...")
            with Progress(
                SpinnerColumn("star"),
                TextColumn("[progress.description]{task.description}"),
                console=CONSOLE,
                transient=True
            ) as progress:
                progress.add_task(f"[{primary_color}]Extracting stream...", total=None)
                proc = ServerProcessor()
                video_url = await asyncio.to_thread(proc.extract, srv_url, scraper.base_url)

        if not video_url:
            self.log("✗", f"Server offline: {selected_server.get('name')}", theme['error'])
            await asyncio.sleep(2)
            return PlaybackOutcome.FAILED

        if hasattr(video_url, "referer") and video_url.referer:
            referer = video_url.referer
        elif any(k in str(video_url).lower() for k in ["cdn-video", "serv-stream", "vidtube"]):
            referer = "https://down.vidtube.one/"
        elif any(k in str(video_url).lower() for k in ["gamescdn", "updown"]):
            referer = "https://updown.cam/"
        elif "uqload" in str(video_url).lower():
            referer = "https://uqload.net/"
        else:
            referer = srv_url

        self.log("▶️", f"Launching player with {selected_server.get('name')}...")
        await asyncio.sleep(0.3)

        return self.play_video(
            video_url,
            referer=referer,
            title=title_context,
            season_num=season_num,
            ep_num=ep_num,
            ep_title=ep_title,
            content_type="series" if is_episode else "movie"
        )

    async def prompt_next_episode(self):
        has_next = self.current_episode_index + 1 < len(self.current_episodes)
        options = (["Play Next Episode"] if has_next else []) + ["Back to Episodes", "Back to Search"]
        choice = self.run_fzf(
            options,
            title="Playback finished" if has_next else "End of season",
            header="Esc: back to episodes",
        )
        if choice is None:
            return NavigationOutcome.EPISODES
        return {
            "Play Next Episode": NavigationOutcome.NEXT,
            "Back to Search": NavigationOutcome.SEARCH,
            "Back to Episodes": NavigationOutcome.EPISODES,
        }[options[choice]]

    def _build_mpv_command(self, url, referer=None, title=None, sock=None):
        cmd = ["mpv"]
        if sock:
            cmd.append(f"--input-ipc-server={sock}")
        if title:
            cmd.append(f"--title={title}")
        req_referer = referer or getattr(url, "referer", None)
        is_vidtube = any(k in str(url).lower() for k in ["cdn-video", "serv-stream", "vidtube"]) or \
                     bool(req_referer and any(k in str(req_referer).lower() for k in ["vidtube", "cdn-video"]))
        if is_vidtube:
            if not req_referer or not any(k in str(req_referer).lower() for k in ["vidtube", "down.vidtube.one"]):
                req_referer = "https://down.vidtube.one/"
            cmd.append(f"--referrer={req_referer}")
            cmd.append("--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        elif req_referer:
            cmd.append(f"--referrer={req_referer}")
        cmd.append(str(url))
        return cmd

    def play_video(
        self,
        url: str,
        referer: str = "",
        title: str = "",
        season_num: Optional[int] = None,
        ep_num: Optional[str] = None,
        ep_title: Optional[str] = None,
        content_type: str = "movie",
        local_file: bool = False,
    ):
        theme = self.theme
        season = (self.current_season or {}) if ep_num is not None else {}
        prog = self.history.get_progress(
            self.current_show_title,
            season_num,
            ep_num,
            show_url=getattr(self, "current_show_url", None),
            season_part=season.get("season_part"),
        )
        start_time = 0.0

        if prog and prog.time_pos > 10.0 and prog.status != WatchStatus.COMPLETED:
            start_time = prog.time_pos if getattr(self, '_resume_direct', False) else 0.0
            pos_fmt = format_seconds(prog.time_pos)
            pct_int = int(prog.progress_pct)
            options = [
                f"▶️  Resume from {pos_fmt} ({pct_int}%)",
                "🔄  Start from beginning (00:00)"
            ]
            choice = 0 if getattr(self, '_resume_direct', False) else self.run_fzf(
                options,
                prompt="▶️ Playback ❯ ",
                title=f"▶️ Saved Progress: {pos_fmt}",
                header=f"Resume {title} at {pos_fmt}?"
            )
            if choice is None:
                return PlaybackOutcome.CANCELLED
            if choice == 0:
                start_time = prog.time_pos

        self.banner()
        self.log("🎬", f"Playing {title}...", f"bold {theme['primary']}")

        rc, mpv_state = run_mpv_monitored(
            url=url,
            title=title or self.current_show_title or "cenima-cli",
            start_time=start_time,
            referer=referer,
            subtitle_language=getattr(self.config, "subtitle_language", "ar"),
            local_file=local_file,
        )

        if mpv_state and mpv_state.time_pos and mpv_state.time_pos > 5:
            saved_prog = self.history.update_progress(
                show_title=self.current_show_title or title,
                season_number=season_num,
                episode_number=ep_num,
                time_pos=mpv_state.time_pos,
                duration=mpv_state.duration or (prog.duration if prog else 0.0),
                content_type=content_type,
                episode_title=ep_title,
                show_url=getattr(self, "current_show_url", None),
                season_label=season.get("display_label"),
                season_part=season.get("season_part"),
                episode_url=(
                    self.current_episodes[self.current_episode_index].get("url")
                    if ep_num is not None and self.current_episodes
                    else None
                ),
            )
            if saved_prog.status == WatchStatus.COMPLETED:
                self.log("👁️", f"Marked as Watched ({int(saved_prog.progress_pct)}%)", f"bold {theme['primary']}")
            else:
                pos_fmt = format_seconds(saved_prog.time_pos)
                self.log("💾", f"Saved progress at {pos_fmt} ({int(saved_prog.progress_pct)}%)", theme['secondary'])

        if rc == 130:
            raise KeyboardInterrupt()
        if rc in (0, None):
            self.log("✓", "Playback finished", f"bold {theme['primary']}")
            return PlaybackOutcome.FINISHED
        else:
            self.log("⚠️", f"MPV exited with code {rc}", theme["error"])
            return PlaybackOutcome.FAILED


def main(argv=None):
    configure_utf8_terminal()
    parser = argparse.ArgumentParser(description="Browse, play and download movies, series and anime.")
    parser.add_argument("--version", action="version", version=f"cenima-cli {__version__}")
    parser.add_argument("--doctor", action="store_true", help="Check the local environment and exit")
    parser.add_argument("--no-animation", action="store_true", help="Disable welcome-screen motion")
    parser.add_argument("--export-settings", metavar="PATH", help="Export redacted settings as JSON")
    parser.add_argument("--import-settings", metavar="PATH", help="Import and validate settings JSON")
    args = parser.parse_args(argv)
    if args.doctor:
        from .doctor import run_doctor
        run_doctor(CONSOLE, Config())
        return
    if args.export_settings:
        from .settings_io import write_settings_export
        path = write_settings_export(Config(), args.export_settings)
        CONSOLE.print(f"Settings exported to {path}")
        return
    if args.import_settings:
        from .settings_io import read_settings_import
        try:
            settings = read_settings_import(args.import_settings)
            config = Config()
            for key, value in settings.items():
                setattr(config, key, value)
            if not config.save():
                raise OSError("Could not save imported settings.")
            CONSOLE.print("Settings imported")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            parser.error(str(exc))
        return

    if not CONSOLE.is_terminal:
        parser.error(
            "Interactive mode needs terminal output. Run cinema-cli directly "
            "in PowerShell or a terminal, without rtk proxy, pipes, or output capture."
        )

    with CONSOLE.screen():
        cli = CinemaCLI()
        cli.no_animation = bool(args.no_animation or os.environ.get('CINEMA_REDUCED_MOTION') == '1')
        try:
            while True:
                try:
                    asyncio.run(cli.search_flow())
                    break
                except KeyboardInterrupt:
                    if cli.confirm_exit():
                        cli.goodbye()
                        break
        finally:
            if hasattr(cli, '_download_worker'):
                if cli._download_worker.active:
                    CONSOLE.print('[dim]Pausing downloads…[/dim]')
                cli._download_worker.shutdown()


if __name__ == "__main__":
    main()
