"""The welcome screen, its search line, continue watching, history, Watch Later and themes."""
import platform
import shutil
import threading
from difflib import get_close_matches

from rich.console import Group
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from .accent import get_auto_theme
from .config import ASCII_ART, COMPLETED_THRESHOLD, GOODBYE_ART, THEMES, __version__
from .formatting import format_seconds
from .guide_ui import MENU, OTHER_COMMANDS
from .models import NavigationOutcome, WatchStatus
from .providers import DEFAULT, provider_id
from .search import RecentSearches


class HomeScreens:
    """Mixed into CinemaCLI."""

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
            self.github_stars = cli.get_github_stars(allow_network=False)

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
        latest = "     /last-eps   /last-mv" if self._offers('/last-eps') else (
            "     /popular    /surprise" if self._offers('/popular') else "")
        info_text.append(f"    /continue   /history{latest}\n", style="dim")
        info_text.append("    /downloads  /library     /watch-later /settings\n", style="dim")
        info_text.append("    /theme      /doctor      /help       exit (Esc)", style="dim")

        grid.add_row(art, info_text)
        if cli.CONSOLE.width >= 110 and available_height >= 17:
            return grid

        # Use the same information without the reel when space is limited.
        compact = [Text(f'cenima-cli v{__version__} · {engine_tag}',
                        style=f"bold {theme['primary']}", no_wrap=True)]
        if available_height >= 3:
            compact.append(Text(f'{watched_movies} movies · {watched_eps} episodes · {hours} hours watched',
                                style='dim', no_wrap=True))
        commands = ['/menu', '/browse', '/continue', '/history', '/last-eps', '/last-mv',
                    '/popular', '/best', '/surprise', '/decades', '/downloads',
                    '/library', '/watch-later', '/settings', '/theme', '/doctor', '/help', 'exit']
        commands = [command for command in commands if self._offers(command)]
        columns = max(1, min(4, cli.CONSOLE.width // 15))
        command_rows = [' '.join(command.ljust(14) for command in commands[i:i + columns]).rstrip()
                        for i in range(0, len(commands), columns)]
        slots = max(0, available_height - len(compact))
        compact.extend(Text(row, style='dim', no_wrap=True) for row in command_rows[:slots])
        return Group(*compact)

    def banner(self, reserve=0):
        """Draw the header, leaving room for ``reserve`` more lines below it."""
        cli.CONSOLE.clear()
        cli.CONSOLE.print(self._banner_renderable(max(1, cli.CONSOLE.height - 6 - reserve)))
        cli.CONSOLE.print('')

    def goodbye(self):
        cli.CONSOLE.clear()
        theme = self.theme
        cli.CONSOLE.print(Text(GOODBYE_ART, style=theme['primary']))
        cli.CONSOLE.print("[dim]Thanks for watching with cenima-cli![/dim]\n")

    async def search_flow(self):
        if getattr(self, '_first_run', False):
            self._first_run = False
            self.show_setup()
        if not getattr(self, '_address_checked', False):
            self._address_checked = True
            threading.Thread(target=self.check_site_address, daemon=True).start()
        while True:
            # Given on the command line; it runs once, then the home screen opens as usual.
            query, self.first_query = getattr(self, 'first_query', ''), ''
            if query:
                await self._run_query(query)
                continue
            self._find_next_episodes()
            unfinished = self._continue_lines() if cli.CONSOLE.height >= 24 else []
            self.banner(reserve=len(unfinished) + bool(unfinished) + 1)
            theme = self.theme
            for line in unfinished:
                cli.CONSOLE.print(line, no_wrap=True, overflow='ellipsis')
            if unfinished:
                cli.CONSOLE.print('')
            cli.CONSOLE.print(f"[{theme['primary']}]Search {self.source.name} [dim]• /provider changes it • /menu shows everything[/dim][/{theme['primary']}]",
                          no_wrap=True, overflow='ellipsis')
            if self._preference('check_updates'):
                self.updates.check_in_background()
            latest = self._new_version()
            for notice in (self._download_notice(), latest and f'Version {latest} is available · /update shows how to get it'):
                if notice:
                    cli.CONSOLE.print(f"[dim]{notice}[/dim]", no_wrap=True, overflow='ellipsis')
            custom_prompt = cli.CustomPrompt(cli.CONSOLE, theme, blink=self._motion())

            self._load_search_history()
            if self.search_history:
                cli.CONSOLE.print("[dim]↑ recent searches[/dim]")

            query = custom_prompt.ask(
                f"[{theme['accent']}]❯[/{theme['accent']}]",
                history=self.search_history,
            )

            if not query:
                continue

            await self._run_query(query.strip())

    async def _run_query(self, query):
        """What was typed on the search line: a command or a title."""
        if not query:
            return
        if query.lower() in ('exit', 'quit', '/exit', '/quit'):
            self.leave()
        elif query.startswith('/'):
            if not await self.handle_command(query):
                self._unknown_command(query)
        else:
            self._load_search_history()
            self.search_history = [item for item in self.search_history
                                   if item.casefold() != query.casefold()] + [query]
            if self._preference('remember_searches'):
                RecentSearches().add(query)
            await self.search_titles(query)

    def _load_search_history(self):
        if not hasattr(self, 'search_history'):
            self.search_history = RecentSearches().load() if self._preference('remember_searches') else []

    def _unknown_command(self, query):
        known = [row[0] for row in MENU + OTHER_COMMANDS if row[0].startswith('/') and ' ' not in row[0]
                 and self._offers(row[0])]
        close = get_close_matches(query.lower().split()[0], known, n=1, cutoff=0.5)
        self.run_fzf(['Back'], title=escape(f'Unknown command: {query}'),
                     subtitle=f"Did you mean {close[0]}? " if close else '/menu lists everything')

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
            lines.append(f"  [bold]/{number}[/] {escape(item.show_title[:50] + label)} [dim]{state}[/]{self._from(item.provider)}")
        return ["[dim]Continue watching[/]"] + lines if lines else []

    async def _continue_entry(self, entry):
        item, following = entry
        if not following:
            return await self.resume_progress(item)
        self.current_show_title, self.current_show_url = item.show_title, item.show_url
        self.current_details = {}
        return await self.handle_season_episodes(dict(following['season']), start_url=following['url'])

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
                await self._search_default(progress.show_title)
            return
        metadata['catalog_url'] = catalog
        self._restore_media_context(metadata)
        servers = await self._load_with_retry(
            'Resolving saved title', cli.scraper.fetch_episode_servers,
            {'url': catalog, **({} if progress.provider == DEFAULT else {'provider': progress.provider})},
            empty_message='Saved title has no available servers.',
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

    async def _search_default(self, title):
        """Old entries have no page, and the main site moves: find the title there, whatever provider is in use."""
        if self.source.id == DEFAULT:
            return await self.search_and_open(title)
        return await self.search_titles(title, open_exact=True, source=cli.scraper.provider(DEFAULT))

    async def show_watch_later(self):
        while True:
            items = self.watch_later.list()
            if not items:
                self.run_fzf(["Back"], title="Watch Later", subtitle="No saved titles yet")
                return
            selected = self.run_fzf_objects(
                items,
                lambda item: f"{escape(item.get('title') or item.get('show_title') or 'Untitled')} ({item.get('episode_number') or 'Movie'})"
                + self._from(item.get('provider') or provider_id(item.get('show_url') or item.get('url'))),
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
                [self._history_label(item) + self._from(item.provider) if item else '[dim]Show older entries…[/]' for item in entries],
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
                # A search would look for the name on the main site and could open another title.
                if await (self._search_default(selected.show_title) if selected.provider == DEFAULT else self.show_details_flow(
                        {'title': selected.show_title, 'url': selected.show_url, 'type': selected.content_type})) \
                        == NavigationOutcome.SEARCH:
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


from . import cli  # noqa: E402  (last, because cli imports the class above)
