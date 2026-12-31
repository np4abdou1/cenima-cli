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
from contextlib import nullcontext
from difflib import get_close_matches
from pathlib import Path
from urllib.parse import unquote
from typing import List, Any, Optional, Dict
from rich.console import Console, Group
from rich.text import Text
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn
from rich.table import Table
from rich.markup import MarkupError, escape
from rich.cells import cell_len, set_cell_size

from .scraper import TopCinemaScraper, clean_show_title
from .history import HistoryManager
from .models import WatchStatus, NavigationOutcome, PlaybackOutcome, canonical_content_url, content_identity
from .mpv import run_mpv_monitored
from .search import RecentSearches
from .settings_ui import SettingsScreens
from .guide_ui import MENU, OTHER_COMMANDS, GuideScreens
from .details import fact_lines
from .errors import explain
from .picker import RichPicker, CustomPrompt, PickerAction
from .accent import get_auto_theme
from .health import ServerHealthChecker, LIVE, SLOW, OFFLINE
from .streams import (
    ResolvedStream, can_play, height_of, is_fresh, pick_height, quality_label, quality_options,
    rank_servers, resolve_stream, server_heights, server_name, stream_referer,
)
from .config import (
    __version__,
    CONFIG_DIR, CONFIG_FILE, COMPLETED_THRESHOLD,
    ASCII_ART, GOODBYE_ART,
    THEMES
)
from .preferences import PREFERENCES, SETTINGS_VERSION, check, default, load_values, player_args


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
        for key in PREFERENCES:
            setattr(self, key, default(key))
        self.load()

    def load(self):
        try:
            if not CONFIG_FILE.exists():
                return
            try:
                data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Config root is not an object")
            except ValueError:
                backup = CONFIG_FILE.with_name(CONFIG_FILE.name + ".corrupt.bak")
                backup.write_bytes(CONFIG_FILE.read_bytes())
                return
            for key, value in load_values(data).items():
                setattr(self, key, value)
        except OSError as exc:
            logger.warning("Could not read settings: %s", exc)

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
        return {"settings_version": SETTINGS_VERSION, **{key: getattr(self, key) for key in PREFERENCES}}

    def get_theme(self) -> Dict:
        if self.theme == "auto":
            if not getattr(self, "_auto_theme", None):
                self._auto_theme = get_auto_theme()
            return self._auto_theme
        theme = THEMES.get(self.theme)
        if not theme:
            return get_auto_theme()
        return theme


class CinemaCLI(SettingsScreens, GuideScreens):
    def __init__(self):
        self.config = Config()
        self.history = HistoryManager()
        from .watch_later import WatchLaterStore
        self.watch_later = WatchLaterStore()
        self.current_show_title = ""
        self.current_details = {}
        self.current_episodes = []
        self.current_episode_index = 0
        self.current_season = None
        self.github_stars = get_github_stars(allow_network=False)
        threading.Thread(target=self._refresh_stars_background, daemon=True).start()
        self._first_run = not CONFIG_FILE.exists()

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
                max_concurrent=getattr(self.config, 'download_concurrency', 1),
                keep_partials=not self._preference('clean_partials'))
        return self._download_worker

    def _sync_worker_preferences(self):
        """Apply saved preferences to a queue that is already running."""
        if hasattr(self, '_download_worker'):
            self._download_worker.max_concurrent = self.config.download_concurrency
            self._download_worker.notifications_enabled = bool(self.config.notifications)
            self._download_worker.keep_partials = not self._preference('clean_partials')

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
            return f'{active} downloading · {waiting} waiting · /downloads'
        return f'{waiting + active} unfinished downloads · /downloads to resume'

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
        return bool(shutil.which("mpv"))

    def log(self, message: str, style: str = "dim"):
        CONSOLE.print(f"[{style}]{message}[/{style}]")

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

        name = self._preference('user_name')
        rows = ([("Welcome", name, None)] if name else []) + [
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
        info_text.append("    /menu       /browse      (start here)\n", style="dim")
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
        commands = ['/menu', '/browse', '/continue', '/history', '/last-eps', '/last-mv', '/downloads',
                    '/library', '/watch-later', '/settings', '/theme', '/doctor', '/help', 'exit']
        columns = max(1, min(4, CONSOLE.width // 15))
        command_rows = [' '.join(command.ljust(14) for command in commands[i:i + columns]).rstrip()
                        for i in range(0, len(commands), columns)]
        slots = max(0, available_height - len(compact))
        compact.extend(Text(row, style='dim', no_wrap=True) for row in command_rows[:slots])
        return Group(*compact)

    def banner(self, reserve=0):
        """Draw the header, leaving room for ``reserve`` more lines below it."""
        CONSOLE.clear()
        CONSOLE.print(self._banner_renderable(max(1, CONSOLE.height - 6 - reserve)))
        CONSOLE.print('')

    def goodbye(self):
        CONSOLE.clear()
        theme = self.theme
        CONSOLE.print(Text(GOODBYE_ART, style=theme['primary']))
        CONSOLE.print("[dim]Thanks for watching with cenima-cli![/dim]\n")

    @staticmethod
    def _keep_screen():
        """Stay on the app's own full-screen page.

        Another program may leave it when it ends, and everything drawn after
        that would pile up in the terminal's scrollback.
        """
        if CONSOLE.is_alt_screen:
            CONSOLE.set_alt_screen(True)

    @staticmethod
    def _wrapped(text):
        return [escape(line) for line in textwrap.wrap(str(text), width=max(20, CONSOLE.width - 8))]

    def _title_facts(self):
        return fact_lines(getattr(self, 'current_details', None), CONSOLE.height >= 30)

    def _color(self, name):
        return self.theme.get(name, 'cyan') if getattr(self, 'config', None) else 'cyan'

    @staticmethod
    def _roomy():
        """Blank lines are only worth it when the list still has space."""
        return CONSOLE.height >= 24

    def _key_lines(self, hints):
        """'Enter: play' style hints side by side, continued on a new line instead of being cut."""
        lines, used, room = [], 0, max(20, CONSOLE.width - 12)
        for hint in hints:
            key, _, action = hint.partition(': ')
            size = cell_len(f'{key} {action}') + 4
            if not lines or used + size > room:
                lines.append('')
                used = 0
            lines[-1] += ('    ' if lines[-1] else '') + f"[bold {self._color('secondary')}]{escape(key)}[/] {escape(action)}"
            used += size
        return lines

    def _above_list(self, subtitle, header, notice, details, filterable):
        """Information, facts and keys as separate blocks of markup lines."""
        def plain(text):
            text = getattr(text, 'renderable', text)
            try:
                return text.plain if isinstance(text, Text) else Text.from_markup(str(text)).plain
            except MarkupError:
                return str(text)
        parts = [part for text in (subtitle, header, notice) if text for part in plain(text).replace('\n', ' ').split(' · ')]
        keys = [part for part in parts if re.match(r'(?:Enter|Esc|Tab|[a-z]): ', part)]
        info = ' · '.join(part for part in parts if part not in keys)
        if not any(part.startswith('Enter') for part in keys):
            keys.insert(0, 'Enter: select')
        if not any(part.startswith('Esc') for part in keys):
            keys.append('Esc: back')
        if filterable:
            keys.insert(len(keys) - keys[-1].startswith('Esc'), '/: filter')
        height, roomy = CONSOLE.height, self._roomy()
        blocks = [self._wrapped(info)[:3], list(details or [])[:max(0, height - 14)],
                  self._key_lines(keys) if height >= 12 else []]
        lines = []
        for block in blocks:
            if block:
                lines += block + ([' '] if roomy else [])
        return lines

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
        details: Optional[List[str]] = None,
    ) -> Any:
        """Pick one row. ``details`` are extra lines of markup shown above the list."""
        if not items:
            return [] if multi else None

        CONSOLE.clear()
        letters = [key for key in shortcuts or {} if len(key) == 1]
        above = self._above_list(subtitle, header, notice, details, bool(letters))

        if shutil.which("fzf"):
            try:
                cmd = [
                    "fzf",
                    # At 100% fzf closes the app's full-screen page when it ends.
                    "--height=99%",
                    "--layout=reverse",
                    "--border",
                    "--prompt=" + prompt,
                    "--pointer=❯",
                    "--info=inline",
                    "--ansi",
                ]
                if self._roomy():
                    cmd.append("--padding=1,2")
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
                    for key, action in shortcuts.items():
                        does = "toggle-all" if action == 'toggle-all' else f"print({key})+accept-non-empty"
                        # Capital letters do the same, so Caps Lock is not a trap.
                        for name in dict.fromkeys((key, key.upper() if len(key) == 1 else key)):
                            cmd.append(f"--bind={name}:{does}")
                if letters:
                    # Typing (or "/") turns the letters back into text, so "house" does not
                    # press "o"; an arrow key ends the typing.
                    names = ",".join(dict.fromkeys(letters + [key.upper() for key in letters]))
                    cmd += [f"--bind=/:unbind({names},/)+change-prompt(Filter ❯ )",
                            f"--bind=change:unbind({names},/)",
                            f"--bind=down:down+rebind({names},/)", f"--bind=up:up+rebind({names},/)"]
                cmd += ["--bind=enter:accept-non-empty", "--color=header:-1"]

                def to_plain(text_str: str) -> str:
                    try:
                        return Text.from_markup(str(text_str)).plain
                    except Exception:
                        return str(text_str)

                def to_ansi(text_str: str) -> str:
                    try:
                        temp_c = Console(force_terminal=True, color_system="truecolor", width=1000)
                        with temp_c.capture() as capture:
                            temp_c.print(Text.from_markup(str(text_str)), end="")
                        return capture.get()
                    except Exception:
                        return to_plain(text_str)

                header_lines = ([f"[bold {self._color('primary')}]{escape(to_plain(title))}[/]"] if title else []) + above
                if self._roomy():
                    header_lines.insert(0, ' ')
                if header_lines:
                    cmd.append("--header=" + "\n".join(to_ansi(line) for line in header_lines))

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
                    finally:
                        self._keep_screen()

                if proc.returncode == 0 and out.strip():
                    lines = [line for line in out.splitlines() if line.strip()]
                    pressed = lines.pop(0) if lines[0] in expected_shortcuts else ""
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
            initial_index=initial_index,
            shortcuts=shortcuts,
            multi=multi,
            details=above,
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
        details: Optional[List[str]] = None,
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
            details=details,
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
            '/m': '/menu', '/b': '/browse', '/collection': '/collections', '/version': '/version', '/?': '/help',
        }
        cmd = command_aliases.get(cmd, cmd)

        if cmd in ('/1', '/2', '/3'):
            entries = self._home_entries()
            position = int(cmd[1]) - 1
            if position < len(entries):
                await self._continue_entry(entries[position])
            else:
                self.run_fzf(['Back'], title='Nothing to continue here')
            return True
        elif cmd == "/doctor":
            self.show_doctor()
            return True
        elif cmd in ("/export-settings", "/import-settings"):
            try:
                (self.export_settings if cmd == "/export-settings" else self.import_settings)()
            except OSError as exc:
                self.run_fzf(['Back'], title='The file could not be written', subtitle=escape(str(exc)))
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
            entries = self._home_entries(limit=1)
            if entries:
                await self._continue_entry(entries[0])
            else:
                self.run_fzf(['Back'], title='Nothing to continue yet',
                             subtitle='Titles you start appear here · /browse helps you find one')
            return True
        elif cmd == '/library':
            self.show_library()
            return True
        elif cmd == '/downloads':
            await self.show_download_queue()
            return True
        elif cmd == "/menu":
            await self.show_menu()
            return True
        elif cmd == "/browse":
            await self.show_browse()
            return True
        elif cmd == "/collections":
            await self.show_collections()
            return True
        elif cmd == "/setup":
            self.show_setup()
            return True
        elif cmd == "/help":
            await self.show_help()
            return True
        elif cmd == "/version":
            self.show_version()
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
                lambda item: f"{escape(item.get('title') or item.get('show_title') or 'Untitled')} ({item.get('episode_number') or 'Movie'})",
                prompt="Watch Later ❯ ",
                title="Watch Later",
                header="Enter: open · Esc: back",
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
        limit, index = 30, 0
        while True:
            items = self.history.get_recent_history(limit=limit + 1)
            if not items:
                self.run_fzf(['Back'], title='No watch history yet')
                return
            more, items = len(items) > limit, items[:limit]
            entries = items + ([None] if more else [])
            choice = self.run_fzf(
                [self._history_label(item) if item else '[dim]Show older entries…[/]' for item in entries],
                prompt="History ❯ ",
                title="Recent Watch History",
                header="Enter: actions · Esc: back",
                initial_index=min(index, len(entries) - 1),
            )
            if choice is None:
                return
            index = choice
            selected = entries[choice]
            if selected is None:
                limit += 100
                continue
            action = self.run_fzf(
                [
                    "Watch again" if selected.status == WatchStatus.COMPLETED
                    else f"Resume from {format_seconds(selected.time_pos)}",
                    "Open the title's page",
                    "Remove from history",
                    "Clear all watch history",
                    "Back",
                ],
                title=f"{escape(selected.show_title)}",
            )
            if action == 0:
                await self.resume_progress(selected)
            elif action == 1:
                if await self.search_and_open(selected.show_title) == NavigationOutcome.SEARCH:
                    return
            elif action == 2:
                self.history.remove(selected)
                self.next_up.keep_only(self.history.get_recent_history(limit=5000))
            elif action == 3:
                self.confirm_clear_history()

    @staticmethod
    def _history_label(item):
        watched = item.status == WatchStatus.COMPLETED or item.progress_pct >= COMPLETED_THRESHOLD * 100
        detail = ""
        if item.season_number or item.episode_number:
            detail = " — " + (f"S{item.season_number}" if item.season_number else "") + (
                f"E{item.episode_number}" if item.episode_number else "")
            if item.episode_title:
                detail += f" ({item.episode_title})"
        progress = " [green]Watched[/]" if watched else ""
        if item.duration > 0 and not watched:
            progress = (f" [yellow]{int(item.progress_pct)}% · {format_seconds(item.time_pos)}"
                        f"/{format_seconds(item.duration)}[/]")
        return f"[b]{escape(item.show_title)}[/]{escape(detail)}{progress}"

    @property
    def next_up(self):
        if not hasattr(self, '_next_up'):
            from .next_up import NextUp
            self._next_up = NextUp(CONFIG_DIR / 'next_up.json', TopCinemaScraper)
        return self._next_up

    def _home_entries(self, limit=3):
        """Latest item of each title as (item, next episode), newest first.

        The next episode is None for a title that was stopped before its end.
        """
        entries, seen = [], set()
        for item in self.history.get_recent_history(limit=200):
            key = item.show_title.casefold()
            if key in seen:
                continue
            seen.add(key)
            following = self.next_up.get(item)
            if following or (item.time_pos > 0 and item.status != WatchStatus.COMPLETED):
                entries.append((item, following))
            if len(entries) >= limit:
                break
        return entries

    def _find_next_episodes(self):
        """Look up what follows recently finished episodes, for the next time home is shown."""
        latest = {}
        for item in self.history.get_recent_history(limit=200):
            latest.setdefault(item.show_title.casefold(), item)
        if latest:
            self.next_up.refresh(list(latest.values()))

    def _continue_lines(self):
        lines = []
        for number, (item, following) in enumerate(self._home_entries(), 1):
            season = following['season'].get('season_number') if following else item.season_number
            episode = following['episode_number'] if following else item.episode_number
            label = f" · S{season or '?'}E{episode}" if episode else ""
            state = "next episode" if following else f"{int(item.progress_pct)}% · {format_seconds(item.time_pos)}"
            lines.append(f"  [bold]/{number}[/] {escape(item.show_title[:50] + label)} [dim]{state}[/]")
        return ["[dim]Continue watching[/]"] + lines if lines else []

    async def _continue_entry(self, entry):
        item, following = entry
        if not following:
            return await self.resume_progress(item)
        self.current_show_title, self.current_show_url = item.show_title, item.show_url
        self.current_details = {}
        return await self.handle_season_episodes(dict(following['season']), start_url=following['url'])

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
                    return f"{escape(clean_t)}{year_str}{q_str}"
                season = str(item.get('season_number') or '?').zfill(2)
                episode = self._normalize_episode_number(item['episode_number']).zfill(2)
                quality = (item.get('metadata') or {}).get('quality') or 'Unknown'
                return f"{escape(item['show_title'])} · S{season}E{episode} [{escape(str(quality))}]"

            selected = self.run_fzf_objects(
                items, format_item, title=label,
                subtitle=('Newest added episode per show' if kind == 'episode' else 'Provider added order') +
                         ' · Enter: actions · Esc: back',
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
            self.current_details = {}
            self.current_season = {
                'season_number': context.get('season_number'),
                'season_part': context.get('season_part'),
                'display_label': f"Season {context.get('season_number', '?')}",
            }
            self.current_episodes, self.current_episode_index = [context], 0
            action = self.run_fzf(
                ['Play', 'Play with another quality', 'Choose server', 'Download',
                 'Download with another quality', 'Open show page', 'Back'],
                title=media_title(
                    self.current_show_title,
                    context.get('season_number'),
                    context['episode_number'],
                    context.get('season_part'),
                ),
            )
            if action in (0, 1, 2):
                await self._play_until_done(
                    lambda **options: self.play_episode(context, self.current_season['display_label'], **options),
                    **({}, {'pick_quality': True}, {'choose_server': True})[action])
            elif action in (3, 4):
                await self.download_items([context], self.current_season,
                                          **({'pick_quality': True} if action == 4 else {}))
            elif action == 5:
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

    def _restore_media_context(self, metadata):
        self.current_details = {}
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
            async def play(**options):
                return await self._play_with_retry(
                    servers, progress.show_title,
                    is_episode=progress.episode_number is not None,
                    season_num=progress.season_number,
                    ep_num=progress.episode_number,
                    ep_title=progress.episode_title,
                    **options,
                )
            finished = progress.status == WatchStatus.COMPLETED
            await self._play_until_done(play, start_at=0.0 if finished else progress.time_pos)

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
        return {'missing': '[red]✗ File deleted[/]', 'changed': '[yellow]File changed[/]',
                'offline': '[yellow]Drive or folder not connected[/]'}.get(row.get('state'), '[red]✗ Unavailable[/]')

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
            details.append('[green]Watched[/]')
        elif progress and progress.status == WatchStatus.IN_PROGRESS:
            details.append(f'[yellow]{int(progress.progress_pct)}%[/]')
        return f"{title} · " + ' · '.join(details)

    def _library_entry_label(self, entry, watched):
        if 'forget' in entry:
            return f"Remove {len(entry['forget'])} entries whose files were deleted"
        if 'episodes' not in entry:
            return self._library_label(entry, watched)
        ready = [row for row in entry['episodes'] if row['available']]
        total = len(entry['episodes'])
        text = f"{escape(entry['group'])} · {len(ready)}/{total} episodes"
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
                prompt="Library ❯ ",
                title='Library',
                subtitle=f"{len(ready)} ready to play · {format_size(sum(row.get('bytes') or 0 for row in ready))}",
                header='Enter: open · o: options · Esc: back',
                initial_index=min(index, len(entries) - 1),
                shortcuts={'o': 'options'},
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
                prompt="Episode ❯ ",
                title=escape(show['group']),
                subtitle=f"{sum(row['available'] for row in episodes)}/{len(episodes)} episodes ready",
                header='Enter: play · o: options · Esc: back',
                initial_index=min(index, len(episodes) - 1),
                shortcuts={'o': 'options'},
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
            if not self._autoplay() and self.run_fzf([f"Play next · {escape(following['download_title'])}", 'Back to library'],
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
                subtitle=self._worker_error(), header='Enter: open · r: retry failed · Esc: back',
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
                details=self._key_lines(['Enter: actions', 'r: retry', 'c: cancel', 'x: remove', 'Esc: back']) + [' '],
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
                    header='r: retry · Esc: back',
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
        names = list(THEMES)

        def label(name):
            colors = get_auto_theme() if name == "auto" else THEMES[name]
            text = f"Automatic ({colors.get('source', 'System')})" if name == "auto" else name.title()
            return f"[{colors['primary']}]● {text}{'  ✓' if name == self.config.theme else ''}[/]"

        choice = self.run_fzf([label(name) for name in names], prompt="Theme ❯ ", title="Theme",
                              initial_index=names.index(self.config.theme) if self.config.theme in names else 0)
        if choice is not None:
            self.save_setting('theme', names[choice])

    def _unknown_command(self, query):
        known = [row[0] for row in MENU + OTHER_COMMANDS if row[0].startswith('/') and ' ' not in row[0]]
        close = get_close_matches(query.lower().split()[0], known, n=1, cutoff=0.5)
        self.run_fzf(['Back'], title=escape(f'Unknown command: {query}'),
                     subtitle=f"Did you mean {close[0]}? " if close else '/menu lists everything')

    def leave(self):
        """Close the app, unless the user prefers to keep downloading."""
        if self.confirm_exit():
            self.goodbye()
            sys.exit(0)

    async def search_flow(self):
        if getattr(self, '_first_run', False):
            self._first_run = False
            self.show_setup()
        if not getattr(self, '_address_checked', False):
            self._address_checked = True
            threading.Thread(target=self.check_site_address, daemon=True).start()
        while True:
            self._find_next_episodes()
            unfinished = self._continue_lines() if CONSOLE.height >= 24 else []
            self.banner(reserve=len(unfinished) + bool(unfinished) + 1)
            theme = self.theme
            for line in unfinished:
                CONSOLE.print(line, no_wrap=True, overflow='ellipsis')
            if unfinished:
                CONSOLE.print('')
            CONSOLE.print(f"[{theme['primary']}]Search [dim]• movies • series • anime • /menu shows everything[/dim][/{theme['primary']}]",
                          no_wrap=True, overflow='ellipsis')
            notice = self._download_notice()
            if notice:
                CONSOLE.print(f"[dim]{notice}[/dim]", no_wrap=True, overflow='ellipsis')
            custom_prompt = CustomPrompt(CONSOLE, theme, blink=self._motion())

            recent = RecentSearches()
            remember = self._preference('remember_searches')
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
                self.leave()
                continue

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
            return "[dim]Load more results…[/]"
        if item['type'] == 'collection':
            count, rating = item.get('count'), (item.get('metadata') or {}).get('rating')
            return (f"{escape(item['title'])}" + (f" [dim]· {count} movies[/]" if count else "")
                    + (f" [gold1]★{rating}[/]" if rating else ""))
        color = {'movie': 'blue', 'series': 'magenta'}.get(item['type'], 'cyan')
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
        return (f"[{color}]{item['type'].title().ljust(8)}[/]│ "
                f"{escape(clean_show_title(item['title']))}{year_text}{rating_text}{quality_text}")

    async def _browse_results(self, query, found):
        from .search import load_more
        position = {'page': 1}

        def load(known):
            fresh, position['page'], more = load_more(scraper, query, known, position['page'])
            return fresh, more
        title = f'Results for "{query}"' if found.exact else f'No exact match for "{query}" · similar titles'
        return await self._browse_titles(found.results, found.more, title, load, 'Esc: back to search')

    async def _browse_titles(self, results, more, title, load, back, label=None):
        """A list of titles that can grow; ``load(known)`` returns (new titles, more to come)."""
        results, index = list(results), 0
        while True:
            entries = results + ([{'load_more': True}] if more else [])
            count = f"{len(results)} {'title' if len(results) == 1 else 'titles'}"
            selected = self.run_fzf_objects(
                entries, label or self._result_label, prompt="Select ❯ ",
                title=escape(title),
                header=f"{count} · Enter: open · {back}",
                initial_index=index,
            )
            if selected is None:
                return NavigationOutcome.BACK
            if selected.get('load_more'):
                loaded = await self._load_with_retry("Loading more titles", load, results)
                if loaded is None:
                    continue
                fresh, more = loaded
                index = len(results) if fresh else max(0, len(results) - 1)
                results += fresh
                continue
            index = next(i for i, item in enumerate(entries) if item is selected)
            is_collection = selected.get('type') == 'collection'
            if await (self._open_collection if is_collection else self.show_details_flow)(selected) \
                    == NavigationOutcome.SEARCH:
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
        self._use_title(details)

        show_type = details.get('type')
        if show_type == 'movie':
            return await self.handle_movie(details)
        return await self.handle_series(details)

    def _preference(self, name):
        """A valid saved preference, or its default when the value is missing or unusable."""
        try:
            return check(name, getattr(self.config, name, None))
        except (AttributeError, ValueError):
            return default(name)

    async def handle_movie(self, details):
        """The movie page stays open until the user goes back."""
        url = details.get('url') or getattr(self, 'current_show_url', None)
        title = self.current_show_title or clean_show_title(details.get('title', ''))
        watch_item = {'title': details.get('title'), 'show_title': self.current_show_title,
                      'show_url': url, 'url': url, 'content_type': 'movie'}

        async def play(**options):
            servers = details.get('servers') or await self._load_with_retry(
                "Loading servers", scraper.fetch_episode_servers, details,
                empty_message="No streaming servers available for this movie.")
            if not servers:
                return PlaybackOutcome.CANCELLED
            return await self._play_with_retry(servers, title, **options)

        index = 0
        while True:
            saved = getattr(self, 'watch_later', None) and self.watch_later.contains(watch_item)
            mark = {'show_title': title, 'show_url': url, 'content_type': 'movie'}
            watched = self._is_watched(mark)
            action = self.run_fzf(
                [
                    f"Play · {quality_label(self._preference('stream_quality'))}",
                    "Play with another quality",
                    "Choose server",
                    f"Download · {quality_label(self._preference('download_quality'))}",
                    "Download with another quality",
                    "Remove from Watch Later" if saved else "Add to Watch Later",
                    "Mark as not watched" if watched else "Mark as watched",
                    "Open page in browser",
                    "Back",
                ],
                title=escape(title) + ("  ✓ Watched" if watched else ""), initial_index=index,
                details=self._title_facts(),
            )
            if action in (None, 8):
                return NavigationOutcome.BACK
            index = action
            if action in (0, 1, 2):
                await self._play_until_done(play, **({}, {'pick_quality': True}, {'choose_server': True})[action])
            elif action == 3:
                await self.download_items([details])
            elif action == 4:
                await self.download_items([details], pick_quality=True)
            elif action == 6:
                self.history.set_watched([mark], not watched)
            elif action == 7:
                self.open_in_browser(url)
            elif saved:
                self.watch_later.remove(watch_item)
            else:
                self.watch_later.add(watch_item)

    def open_in_browser(self, url):
        """Show the title's page, with its story, where Arabic text displays correctly."""
        import webbrowser
        from urllib.parse import urlsplit
        opened = urlsplit(str(url or '')).scheme in ('http', 'https') and webbrowser.open(url)
        self._keep_screen()
        if not opened:
            self.run_fzf(['Back'], title='No browser could be opened', details=self._wrapped(url or ''))

    async def _play_with_retry(self, servers, title, **options):
        while True:
            problem = None
            try:
                result = await self.select_and_play(servers, title, **options)
            except Exception as exc:
                logger.warning("Playback failed", exc_info=True)
                problem = explain(exc)
                result = PlaybackOutcome.FAILED
            if result != PlaybackOutcome.FAILED:
                return result
            tried = getattr(self, '_failed_servers', [])
            choice = self.run_fzf(["Try again", "Choose server", "Back"], title=problem[0] if problem else "This video could not be played",
                                  subtitle=f"Tried {', '.join(tried)}" if tried else None,
                                  details=self._wrapped(problem[1] if problem else
                                                        "The servers may be busy. Try again, or choose another one."))
            if choice not in (0, 1):
                return PlaybackOutcome.CANCELLED
            options = {**options, 'choose_server': choice == 1}

    def _autoplay(self):
        last = getattr(self, '_last_playback', None)
        return bool(last and last['completed'] and self._preference('autoplay_next'))

    def _stopped_early(self):
        """Position of a video that was closed before its end, or None."""
        last = getattr(self, '_last_playback', None)
        return last['position'] if last and not last['completed'] and last['position'] > 10 else None

    def _continue_options(self):
        """Choices for a video closed before its end, as (label, playback options)."""
        position = self._stopped_early()
        if position is None:
            return []
        at, quality = format_seconds(position), self._last_playback.get('quality')
        same = {'start_at': position, 'quality': quality}
        return [(f"Continue from {at}", same),
                (f"Change quality · continue from {at}", {**same, 'pick_quality': True}),
                (f"Change server · continue from {at}", {**same, 'choose_server': True})]

    async def _play_until_done(self, play, **options):
        """Play one title, offering to continue it in another quality or on another server."""
        while True:
            result = await play(**options)
            choices = self._continue_options() if result == PlaybackOutcome.FINISHED else []
            if not choices:
                return result
            choice = self.run_fzf([label for label, _ in choices] + ["Done"], title="Playback stopped")
            if choice is None or choice >= len(choices):
                return result
            options = choices[choice][1]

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

        status_str = ""
        if prog:
            if prog.status == WatchStatus.COMPLETED or prog.progress_pct >= 85.0:
                status_str = "[green]Watched[/]"
            elif prog.status == WatchStatus.IN_PROGRESS and prog.progress_pct > 0:
                pos_fmt = format_seconds(prog.time_pos)
                status_str = f"[yellow]{int(prog.progress_pct)}% at {pos_fmt}[/]"

        if str(num_label).lower().startswith(("episode", "ep")):
            ep_text = num_label
        elif str(num_label).replace('.', '', 1).isdigit():
            ep_text = f"Episode {num_label}"
        else:
            ep_text = str(num_label)

        return f"{ep_text.ljust(14)}{status_str}" if status_str else ep_text

    def _use_title(self, details):
        """Make one title current; its facts are shown above its menus."""
        self.current_show_title = clean_show_title(details.get("title", "")) or details.get("title", "Untitled")
        self.current_details = details

    def _motion(self):
        return self._preference('animations') and not getattr(self, 'no_animation', False)

    def _working(self, label):
        """Show that work is going on; without animations the text just stays still."""
        text = Text(label + " …", style=self.theme.get("primary", "cyan"))
        if self._motion():
            return CONSOLE.status(text, spinner="dots")
        CONSOLE.print(text)
        return nullcontext()

    async def _load_with_retry(self, label, operation, *args, empty_message=None):
        """Retry a recoverable operation without losing the current screen."""
        while True:
            error = None
            try:
                self.banner()
                with self._working(label):
                    result = await asyncio.to_thread(operation, *args)
                if result:
                    return result
            except Exception as exc:
                logger.warning("%s failed: %s", label, exc)
                error = explain(exc)
            what, advice = error or (empty_message or "Nothing is listed here right now.", "")
            if self.run_fzf(["Retry", "Back"], title=escape(what), details=self._wrapped(advice)) != 0:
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

                page = {'display_label': 'Open page in browser'}
                selected = self.run_fzf_objects(
                    seasons + [page],
                    fmt_season,
                    details=self._title_facts(),
                    prompt="Season ❯ ",
                    title=escape(self.current_show_title),
                    subtitle="Select a season",
                    initial_index=season_index,
                )
                if selected is None:
                    return NavigationOutcome.BACK
                if selected is page:
                    season_index = len(seasons)
                    self.open_in_browser(getattr(self, 'current_show_url', None))
                    continue
                season_index = seasons.index(selected)

            outcome = await self.handle_season_episodes(selected, seasons)
            if outcome == NavigationOutcome.SEARCH:
                return outcome
            if len(seasons) == 1:
                return NavigationOutcome.BACK

    async def handle_season_episodes(self, selected_season, all_seasons=None, start_url=None):
        """The episode list of one season. ``start_url`` plays that episode first."""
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

        wanted = canonical_content_url(start_url) if start_url else None
        start = next((episode for episode in episodes
                      if wanted and canonical_content_url(episode.get("url") or "") == wanted), None)
        while True:
            badge = self._download_badges()
            selected, start = start, None
            selected = selected or self.run_fzf_objects(
                episodes,
                lambda episode: self._format_episode_label(episode) + badge(episode),
                prompt="Episode ❯ ",
                title=escape(f"{self.current_show_title} — {season_label}"),
                subtitle=f"{len(episodes)} episodes",
                header="Enter: play · o: options · w: watched · d: download · m: select several · Esc: back",
                initial_index=self.current_episode_index,
                shortcuts={'d': 'download', 'm': 'batch-download', 'w': 'watched', 'o': 'options'},
                details=self._title_facts(),
            )
            if selected is None:
                return NavigationOutcome.BACK
            options = {}
            if isinstance(selected, PickerAction):
                if selected.action == 'batch-download':
                    await self.download_episode_batch(episodes, selected_season)
                elif selected.action == 'download' and selected.item is not None:
                    await self.download_items([selected.item], selected_season)
                elif selected.action == 'watched' and selected.item is not None:
                    self.current_episode_index = episodes.index(selected.item)
                    self.mark_episodes([selected.item], selected_season,
                                       not self._is_watched(self._episode_entry(selected.item, selected_season)))
                if selected.action != 'options' or selected.item is None:
                    continue
                selected = selected.item
                options = await self._episode_options(selected, selected_season)
                if options is None:
                    self.current_episode_index = episodes.index(selected)
                    continue

            self.current_episode_index = episodes.index(selected)
            while True:
                episode = episodes[self.current_episode_index]
                result = await self.play_episode(episode, season_label, **options)
                if result != PlaybackOutcome.FINISHED:
                    break
                outcome = await self.prompt_next_episode()
                if outcome == NavigationOutcome.SEARCH:
                    return outcome
                if outcome == NavigationOutcome.REPLAY:
                    options = self._replay
                    continue
                if outcome != NavigationOutcome.NEXT:
                    break
                # A quality chosen for this episode stays in use for the next one.
                quality = (getattr(self, '_last_playback', None) or {}).get('quality')
                options = {'quality': quality} if quality else {}
                self.current_episode_index += 1

    async def _episode_options(self, episode, season):
        """Actions for one episode; returns playback options, or None when nothing should play."""
        number = self._normalize_episode_number(episode.get('episode_number') or episode.get('display_number'))
        choice = self.run_fzf(
            [
                f"Play · {quality_label(self._preference('stream_quality'))}",
                "Play with another quality",
                "Choose server",
                f"Download · {quality_label(self._preference('download_quality'))}",
                "Download with another quality",
                "Mark as watched or not watched",
                f"Skip intro · {self._intro_summary()}",
                "Open page in browser",
                "Back",
            ],
            title=escape(f"{self.current_show_title} · Episode {number}"),
        )
        if choice == 5:
            self._choose_marks(episode, season)
        elif choice == 6:
            self.edit_intro()
        elif choice == 7:
            self.open_in_browser(episode.get('url'))
        if choice in (3, 4):
            await self.download_items([episode], season, **({'pick_quality': True} if choice == 4 else {}))
        return {0: {}, 1: {'pick_quality': True}, 2: {'choose_server': True}}.get(choice)

    async def play_episode(self, episode, season_label, **options):
        episode_num = self._normalize_episode_number(episode.get("episode_number") or episode.get("display_number"))
        episode_title = self._clean_episode_title(episode.get("title", ""), episode_num)
        servers = await self._load_with_retry(
            "Loading servers", scraper.fetch_episode_servers, episode,
            empty_message="No streaming servers available for this episode.",
        )
        if not servers:
            return PlaybackOutcome.CANCELLED
        return await self._play_with_retry(
            servers,
            f"{season_label} · Episode {episode_num}",
            is_episode=True,
            season_num=self.current_season.get("season_number"),
            ep_num=episode_num,
            ep_title=episode_title,
            **options,
        )

    def _download_badges(self):
        """Mark catalog episodes that are already downloaded or waiting in the queue."""
        try:
            known = self.media_store.library_status()
        except (OSError, sqlite3.Error):
            known = {}
        labels = {'available': ' [green]✓ Downloaded[/]', 'active': ' [cyan]In queue[/]'}
        return lambda episode: labels.get(known.get(canonical_content_url(str(episode.get('url') or ''))), '')

    async def download_episode_batch(self, episodes, season):
        """Let the user choose episodes without assuming the whole season."""
        badge = self._download_badges()
        formatted = [self._format_episode_label(episode) + badge(episode) for episode in episodes]
        chosen = self.run_fzf(
            formatted,
            prompt="Episodes ❯ ",
            title="Batch download episodes",
            subtitle="Tab: select · a: select all · Enter: download · Esc: back",
            multi=True,
            shortcuts={'a': 'toggle-all'},
        )
        if not chosen:
            return
        quality = quality_label(self._preference('download_quality'))
        decision = 1 if self._preference('ask_download_quality') else self.run_fzf(
            [f"Download · {quality}", "Choose another quality", "Back"],
            title=f"{len(chosen)} {'episode' if len(chosen) == 1 else 'episodes'} selected")
        if decision in (0, 1):
            await self.download_items([episodes[index] for index in chosen], season,
                                      **({'pick_quality': True} if decision == 1 else {}))

    async def download_items(self, items, season=None, pick_quality=False):
        quality = None
        if items and (pick_quality or self._preference('ask_download_quality')):
            servers = await self._load_with_retry(
                "Loading servers", scraper.fetch_episode_servers, items[0],
                empty_message="No download servers are listed for this title.")
            quality = servers and await self._choose_quality(
                servers, "Download quality", self._preference('download_quality'),
                note=f"Sizes are for the first of {len(items)} episodes. The nearest lower quality "
                     "is used where this one is missing" if len(items) > 1 else None)
            if not quality:
                return
        await self._queue_download_entries([(item, season) for item in items], quality)

    async def _queue_download_entries(self, entries, quality=None):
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
        self._request_downloads(records, quality)

    def _request_downloads(self, records, quality=None):
        """Queue records with current preferences and report what really happened."""
        directory = Path(self._preference('download_dir')).expanduser()
        chosen, speed = quality, self._preference('download_speed')
        quality = quality or self._preference('download_quality')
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
            self.run_fzf(['Back'], title='Already downloaded', subtitle=' · '.join(parts) + (
                             ' · to replace it in another quality, delete the file there first' if chosen else ' · /library'))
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

    async def _choose_quality(self, servers, title, current=None, note=None):
        """Let the user pick from the qualities this title really has; None when cancelled."""
        options = await self._load_with_retry(
            "Checking available qualities", quality_options, servers, scraper.base_url,
            empty_message="No server states a quality for this title. Use Play or Choose server instead.")
        if not options:
            return None
        nearest = pick_height([option.height for option in options], height_of(current))
        choice = self.run_fzf(
            [escape(option.label) for option in options], title=title,
            subtitle=note or f"{len(options)} available for this title",
            initial_index=next(i for i, option in enumerate(options) if option.height == nearest),
        )
        return None if choice is None else options[choice].quality

    async def select_and_play(self, servers, title_context, is_episode=False, season_num=None, ep_num=None,
                              ep_title=None, quality=None, pick_quality=False, choose_server=False, start_at=None):
        """Play in the wanted quality, moving on to the next server when one fails."""
        self._failed_servers = []
        playable = [server for server in servers or [] if can_play(server)]
        if not playable:
            self.run_fzf(['Back'], title='Nothing to play',
                         subtitle='This title only lists file hosts that cannot be streamed.')
            return PlaybackOutcome.CANCELLED
        if pick_quality or (quality is None and self._preference('ask_stream_quality')):
            quality = await self._choose_quality(playable, "Playback quality",
                                                 quality or self._preference('stream_quality'))
            if quality is None:
                return PlaybackOutcome.CANCELLED
        quality = quality or self._preference('stream_quality')
        # Known links are only used right after a check; otherwise each server is resolved when its turn comes.
        if choose_server or not self._preference('auto_server'):
            server = await self._choose_server(playable, title_context, quality)
            if server is None:
                return PlaybackOutcome.CANCELLED
            candidates = [server]
        else:
            candidates = rank_servers(playable, quality, self._preference('preferred_server'))

        slow = []
        for attempt, server in enumerate(candidates + [None]):
            batch = [server] if server is not None else slow
            for item in batch:
                stream = item if isinstance(item, ResolvedStream) else await self._open_server(item, quality)
                name = server_name(stream.server if stream else item)
                if stream is None:
                    self._failed_servers.append(name)
                    self.log(escape(f"{name} is not working"
                                          + (", trying the next server" if attempt + 1 < len(candidates) else "")))
                    continue
                if stream.health == SLOW and server is not None and len(candidates) > 1:
                    slow.append(stream)  # It may still play, so it comes after the healthy servers.
                    continue
                result = self._play_stream(stream, quality, title_context, start_at, season_num=season_num,
                                           ep_num=ep_num, ep_title=ep_title,
                                           content_type="series" if is_episode else "movie")
                if result != PlaybackOutcome.FAILED:
                    return result
                self._failed_servers.append(name)
                # Continue where the failed server stopped, without asking again.
                position = self._stopped_early()
                start_at = position if position is not None else getattr(self, '_last_start', start_at)
        return PlaybackOutcome.FAILED

    async def _open_server(self, server, quality):
        if is_fresh(server):
            url = server['video_url']
            height = getattr(url, 'height', None) or pick_height(server_heights(server), height_of(quality))
            return ResolvedStream(url, LIVE, height, server)
        with self._working(f"Opening {server_name(server)}"):
            return await asyncio.to_thread(resolve_stream, server, quality, scraper.base_url)

    def _play_stream(self, stream, quality, title, start_at, **details):
        actual = f"{stream.height}p" if stream.height else ''
        message = ' · '.join(part for part in (actual, server_name(stream.server)) if part)
        if actual and height_of(quality) and stream.height != height_of(quality):
            message = f"{quality} is not available · playing {message}"
        self._now_playing = message
        result = self.play_video(
            stream.url,
            referer=stream_referer(stream.url, stream.server, scraper.base_url),
            title=title,
            start_at=start_at,
            **details,
        )
        last = getattr(self, '_last_playback', None)
        if last is not None:
            last['quality'] = quality
        return result

    async def _choose_server(self, servers, title_context, quality):
        """Check every server that can stream and let the user pick one."""
        checker = ServerHealthChecker(referer=scraper.base_url, quality=quality)
        loop = asyncio.get_running_loop()
        color = self.theme.get('primary', 'cyan')
        with Progress(
            *([SpinnerColumn("dots2")] if self._motion() else []),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=25),
            TextColumn(f"[bold {color}]{{task.completed}}/{{task.total}}[/]"),
            console=CONSOLE,
            transient=True
        ) as progress:
            task = progress.add_task(f"[{color}]Checking servers...", total=len(servers))

            def advance():
                loop.call_soon_threadsafe(progress.advance, task, 1)

            servers = await asyncio.to_thread(checker.probe_all, servers, 16, advance)
            await asyncio.sleep(0)

        states = {LIVE: '[green]Online [/]', SLOW: '[yellow]Slow   [/]', OFFLINE: '[red]Offline[/]'}
        online = sum(1 for server in servers if server.get('health') == LIVE)
        return self.run_fzf_objects(
            servers,
            lambda server: f"{states.get(server.get('health'), states[OFFLINE])} "
                           f"{escape(str(server.get('name') or 'Server').lstrip('⚡ '))}",
            prompt="Server ❯ ",
            title="Select Streaming Server",
            subtitle=escape(f"{online} of {len(servers)} online · {title_context}"),
        )

    async def prompt_next_episode(self):
        has_next = self.current_episode_index + 1 < len(self.current_episodes)
        replays = self._continue_options()
        if has_next and self._autoplay():
            return NavigationOutcome.NEXT
        options = ([label for label, _ in replays] + (["Play Next Episode"] if has_next else [])
                   + ["Back to Episodes", "Back to Search"])
        choice = self.run_fzf(
            options,
            title="Playback stopped" if replays else "Playback finished" if has_next else "End of season",
            header="Esc: back to episodes",
        )
        if choice is None:
            return NavigationOutcome.EPISODES
        if choice < len(replays):
            self._replay = replays[choice][1]
            return NavigationOutcome.REPLAY
        return {
            "Play Next Episode": NavigationOutcome.NEXT,
            "Back to Search": NavigationOutcome.SEARCH,
            "Back to Episodes": NavigationOutcome.EPISODES,
        }[options[choice]]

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
        start_at: Optional[float] = None,
    ):
        """Play one file or link. ``start_at`` skips the resume question."""
        theme = self.theme
        self._last_playback = None
        if not self.player_ready():
            return PlaybackOutcome.CANCELLED
        season = (self.current_season or {}) if ep_num is not None else {}
        prog = self.history.get_progress(
            self.current_show_title,
            season_num,
            ep_num,
            show_url=getattr(self, "current_show_url", None),
            season_part=season.get("season_part"),
        )
        start_time = start_at or 0.0

        if start_at is None and prog and prog.time_pos > 10.0 and prog.status != WatchStatus.COMPLETED:
            pos_fmt = format_seconds(prog.time_pos)
            pct_int = int(prog.progress_pct)
            options = [
                f"Resume from {pos_fmt} ({pct_int}%)",
                "Start from beginning (00:00)"
            ]
            choice = self.run_fzf(
                options,
                prompt="Playback ❯ ",
                title=f"Saved Progress: {pos_fmt}",
                subtitle=escape(str(title))
            )
            if choice is None:
                return PlaybackOutcome.CANCELLED
            if choice == 0:
                start_time = prog.time_pos

        self._last_start = start_time
        playing, self._now_playing = getattr(self, '_now_playing', ''), ''
        self.banner()
        self.log(escape(f"Playing {title}" + (f" · {playing}" if playing else "")), f"bold {theme['primary']}")
        companion, show_url = None, getattr(self, "current_show_url", None)
        if ep_num is not None and show_url:
            from .intro import IntroSkipper
            companion = IntroSkipper(self.intros, show_url, self._preference('skip_intro'))
            if self.intros.empty:
                self.log("In the player: F6 where the intro starts, F7 where it ends. Later episodes skip it.")
                playing = " · ".join(part for part in (playing, "F6 / F7: mark the intro") if part)
        extra_args = player_args(self.config, local_file)
        if playing:
            extra_args.insert(0, f"--osd-playing-msg={playing}")

        rc, mpv_state = run_mpv_monitored(
            url=url,
            title=title or self.current_show_title or "cenima-cli",
            start_time=start_time,
            referer=referer,
            subtitle_language=getattr(self.config, "subtitle_language", "ar"),
            local_file=local_file,
            extra_args=extra_args,
            companion=companion,
        )

        if mpv_state and mpv_state.time_pos:
            length = mpv_state.duration or (prog.duration if prog else 0.0)
            self._last_playback = {
                'position': mpv_state.time_pos,
                'completed': bool(length) and mpv_state.time_pos >= length * COMPLETED_THRESHOLD,
            }

        if mpv_state and mpv_state.time_pos and mpv_state.time_pos > 5 and self._preference('remember_history'):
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
                self.next_up.remember(saved_prog, self.current_season, self.current_episodes or [])
                self.log(f"Marked as Watched ({int(saved_prog.progress_pct)}%)", f"bold {theme['primary']}")
            else:
                pos_fmt = format_seconds(saved_prog.time_pos)
                self.log(f"Saved progress at {pos_fmt} ({int(saved_prog.progress_pct)}%)", theme['secondary'])

        if rc == 130:
            raise KeyboardInterrupt()
        if rc in (0, None):
            self.log("Playback finished", f"bold {theme['primary']}")
            return PlaybackOutcome.FINISHED
        else:
            self.log(f"MPV exited with code {rc}", theme["error"])
            return PlaybackOutcome.FAILED


def main(argv=None):
    configure_utf8_terminal()
    parser = argparse.ArgumentParser(description="Browse, play and download movies, series and anime.")
    parser.add_argument("--version", action="version", version=f"cenima-cli {__version__}")
    parser.add_argument("--doctor", action="store_true", help="Check the local environment and exit")
    parser.add_argument("--no-animation", action="store_true", help="Disable spinners and the blinking cursor")
    parser.add_argument("--export-settings", metavar="PATH", help="Export redacted settings as JSON")
    parser.add_argument("--import-settings", metavar="PATH", help="Import and validate settings JSON")
    args = parser.parse_args(argv)
    from .setup_tools import refresh_path
    refresh_path()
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
        from .settings_io import apply_settings, read_settings_import
        try:
            apply_settings(Config(), read_settings_import(args.import_settings))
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
