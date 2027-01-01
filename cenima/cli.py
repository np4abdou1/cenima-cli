#!/usr/bin/env python3
import argparse
import asyncio
import json
import logging
import os
import shutil
import sqlite3
import subprocess  # noqa: F401
import sys
import threading
import time
import urllib.request
from typing import Dict

from rich.console import Console
from rich.markup import escape

from .accent import get_auto_theme
from .config import CONFIG_DIR, CONFIG_FILE, THEMES, __version__
from .downloads_ui import DownloadScreens, download_engine_labels
from .formatting import format_size
from .guide_ui import GuideScreens
from .history import HistoryManager
from .home_ui import HomeScreens
from .library_ui import LibraryScreens
from .lists_ui import ListScreens
from .playback_ui import PlaybackScreens
from .preferences import PREFERENCES, SETTINGS_VERSION, check, default, load_values
from .provider_ui import ProviderScreens
from .providers import Catalogue
from .search_ui import SearchScreens
from .settings_ui import SettingsScreens
from .subtitles_ui import SubtitleScreens
from .titles_ui import TitleScreens
from .videos_ui import VideoScreens

# Not used here: the screens reach these through this module, so tests can replace them in one place.
from .health import ServerHealthChecker  # noqa: F401
from .models import NavigationOutcome, PlaybackOutcome  # noqa: F401
from .mpv import run_mpv_monitored  # noqa: F401
from .picker import CustomPrompt, RichPicker  # noqa: F401
from .streams import quality_options, resolve_stream  # noqa: F401


# Starts a provider on its first request.
scraper = Catalogue()


def background_catalogue():
    """Its own connections, for work that runs beside the screens."""
    return Catalogue(background=True)


CONSOLE = Console()
logger = logging.getLogger(__name__)
GITHUB_REPO_URL = "https://github.com/np4abdou1/cenima-cli"
GITHUB_API_URL = "https://api.github.com/repos/np4abdou1/cenima-cli"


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


class CinemaCLI(ListScreens, HomeScreens, SearchScreens, TitleScreens, PlaybackScreens,
                LibraryScreens, DownloadScreens, SettingsScreens, SubtitleScreens, VideoScreens,
                ProviderScreens, GuideScreens):
    def __init__(self):
        self.config = Config()
        scraper.chosen = lambda: self._preference('provider')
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
            self.title_ids, self.subtitle_choices  # Created here, before two threads can ask for them.
            self._download_worker = DownloadWorker(
                self.media_store, background_catalogue,
                notifications_enabled=bool(getattr(self.config, 'notifications', False)),
                notify=notify,
                max_concurrent=getattr(self.config, 'download_concurrency', 1),
                keep_partials=not self._preference('clean_partials'),
                subtitles=self.add_download_subtitles)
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
            '/p': '/provider', '/provider': '/provider', '/providers': '/provider', '/decade': '/decades', '/random': '/surprise', '/vi': '/videos', '/videos': '/videos', '/a': '/archive', '/archive': '/archive', '/m': '/menu', '/b': '/browse', '/collection': '/collections', '/version': '/version', '/?': '/help',
        }
        cmd = command_aliases.get(cmd, cmd)

        if not self._offers(cmd) and not self._not_offered(cmd):
            return True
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
        elif cmd in ('/popular', '/best', '/decades', '/surprise'):
            await self.show_discover(cmd)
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
        elif cmd == '/archive':
            await self.open_provider('archive')
            return True
        elif cmd == '/videos':
            await self.open_provider('folders')
            return True
        elif cmd == '/provider':
            self.choose_provider()
            return True
        elif cmd == '/library':
            await self.show_library()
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
        elif cmd == '/update':
            self.show_update()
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

    @property
    def next_up(self):
        if not hasattr(self, '_next_up'):
            from .next_up import NextUp
            self._next_up = NextUp(CONFIG_DIR / 'next_up.json', background_catalogue)
        return self._next_up

    @property
    def updates(self):
        if not hasattr(self, '_updates'):
            from .updates import UpdateChecker
            self._updates = UpdateChecker(CONFIG_DIR / 'update.json')
        return self._updates

    def leave(self):
        """Close the app, unless the user prefers to keep downloading."""
        if self.confirm_exit():
            self.goodbye()
            sys.exit(0)

    def _preference(self, name):
        """A valid saved preference, or its default when the value is missing or unusable."""
        try:
            return check(name, getattr(self.config, name, None))
        except (AttributeError, ValueError):
            return default(name)


def main(argv=None):
    configure_utf8_terminal()
    parser = argparse.ArgumentParser(description="Browse, play and download movies, series and anime.")
    parser.add_argument("title", nargs="*", help="Search for this title at once, for example: cenima dune")
    parser.add_argument("--continue", dest="resume", action="store_true",
                        help="Continue the latest title, or its next episode")
    parser.add_argument("--version", action="version", version=f"cenima-cli {__version__}")
    parser.add_argument("--doctor", action="store_true", help="Check the local environment and exit")
    parser.add_argument("--no-animation", action="store_true", help="Disable spinners and the blinking cursor")
    parser.add_argument("--export-settings", metavar="PATH", help="Export redacted settings as JSON")
    parser.add_argument("--import-settings", metavar="PATH", help="Import and validate settings JSON")
    args = parser.parse_args(argv)
    title = " ".join(args.title).strip()
    if args.resume and title:
        parser.error("Use either a title or --continue")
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
        cli.first_query = "/continue" if args.resume else title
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
    # "python -m cenima.cli" must share one module with the screens.
    from cenima.cli import main as start
    start()
