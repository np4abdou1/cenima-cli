"""The pages of one title: movie, seasons and episodes."""
import re

from rich.markup import escape

from .formatting import format_seconds
from .models import NavigationOutcome, PlaybackOutcome, WatchStatus, canonical_content_url
from .picker import PickerAction
from .providers import item_title
from .streams import quality_label


class TitleScreens:
    """Mixed into CinemaCLI."""

    async def handle_movie(self, details):
        """The movie page stays open until the user goes back."""
        url = details.get('url') or getattr(self, 'current_show_url', None)
        title = self.current_show_title or item_title(details)
        watch_item = {'title': details.get('title'), 'show_title': self.current_show_title,
                      'show_url': url, 'url': url, 'content_type': 'movie'}

        async def play(**options):
            servers = details.get('servers') or await self._load_with_retry(
                "Loading servers", cli.scraper.fetch_episode_servers, details,
                empty_message="No streaming servers available for this movie.")
            if not servers:
                return PlaybackOutcome.CANCELLED
            return await self._play_with_retry(servers, title, **options)

        index = 0
        while True:
            saved = getattr(self, 'watch_later', None) and self.watch_later.contains(watch_item)
            mark = {'show_title': title, 'show_url': url, 'content_type': 'movie'}
            watched = self._is_watched(mark)
            rows = self._play_rows(url) + self._subtitle_row() + [
                (6, "Remove from Watch Later" if saved else "Add to Watch Later"),
                (7, "Mark as not watched" if watched else "Mark as watched"),
                (8, self._page_label(url)),
                (9, "Back"),
            ]
            choice = self.run_fzf(
                [label for _, label in rows],
                title=escape(title) + ("  ✓ Watched" if watched else ""), initial_index=index,
                details=self._title_facts(),
            )
            action = None if choice is None else rows[choice][0]
            if action in (None, 9):
                return NavigationOutcome.BACK
            index = choice
            if action in (0, 1, 2):
                await self._play_until_done(play, **({}, {'pick_quality': True}, {'choose_server': True})[action])
            elif action == 3:
                await self.download_items([details])
            elif action == 4:
                await self.download_items([details], pick_quality=True)
            elif action == 5:
                await self.choose_subtitles()
            elif action == 7:
                self.history.set_watched([mark], not watched)
            elif action == 8:
                self.show_page(url)
            elif saved:
                self.watch_later.remove(watch_item)
            else:
                self.watch_later.add(watch_item)

    def _play_rows(self, url):
        """(number, label) of the ways to play and download. The user's own files need no server or download."""
        if self._is_own(url):
            return [(0, "Play"), (2, "Choose which file to play")]
        return [
            (0, f"Play · {quality_label(self._preference('stream_quality'))}"),
            (1, "Play with another quality"),
            (2, "Choose server"),
            (3, f"Download · {quality_label(self._preference('download_quality'))}"),
            (4, "Download with another quality"),
        ]

    def _subtitle_row(self, *episode):
        return [(5, f"Subtitles · {escape(self.subtitle_summary(*episode))}")] if self._takes_subtitles() else []

    def _page_label(self, url):
        return "Show in folder" if self._is_own(url) else "Open page in browser"

    def open_in_browser(self, url):
        """Show the title's page, with its story, where Arabic text displays correctly."""
        import webbrowser
        from urllib.parse import urlsplit
        opened = urlsplit(str(url or '')).scheme in ('http', 'https') and webbrowser.open(url)
        self._keep_screen()
        if not opened:
            self.run_fzf(['Back'], title='No browser could be opened', details=self._wrapped(url or ''))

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
                watched = self._watched_numbers(seasons)

                def fmt_season(s):
                    return (s.get("display_label") or f"Season {s.get('season_number', '?')}") + self._season_mark(s, watched)

                mark_all = {'display_label': 'Mark the whole series as watched, or not watched'}
                page = {'display_label': self._page_label(getattr(self, 'current_show_url', None))}
                selected = self.run_fzf_objects(
                    seasons + [mark_all, page],
                    fmt_season,
                    details=self._title_facts(),
                    prompt="Season ❯ ",
                    title=escape(self.current_show_title),
                    subtitle="Select a season",
                    header="Enter: open · w: watched · Esc: back",
                    initial_index=season_index,
                    shortcuts={'w': 'watched'},
                )
                if selected is None:
                    return NavigationOutcome.BACK
                wants_mark = isinstance(selected, PickerAction)
                if wants_mark:
                    selected = selected.item
                if selected is mark_all or (wants_mark and selected in seasons):
                    season_index = len(seasons) if selected is mark_all else seasons.index(selected)
                    await self.toggle_seasons(seasons if selected is mark_all else [selected])
                    continue
                if selected is None or (wants_mark and selected is page):
                    continue
                if selected is page:
                    season_index = len(seasons) + 1
                    self.show_page(getattr(self, 'current_show_url', None))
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
            "Loading episodes", cli.scraper.fetch_season_episodes, selected_season,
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
        self._remember_size(selected_season, episodes)
        self.current_episode_index = next(
            (i for i, episode in enumerate(episodes) if episode.get("url") == previous_url), 0
        )

        own = self._is_own()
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
                header="Enter: play · o: options · w: watched · " + (
                    "" if own else "d: download · m: select several · ") + "Esc: back",
                initial_index=self.current_episode_index,
                shortcuts={**({} if own else {'d': 'download', 'm': 'batch-download'}), 'w': 'watched', 'o': 'options'},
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
        rows = self._play_rows(episode.get('url')) + self._subtitle_row(season.get('season_number'), number) + [
            (6, "Mark as watched or not watched"),
            (7, f"Skip intro · {self._intro_summary()}"),
            (8, self._page_label(episode.get('url'))),
            (9, "Back"),
        ]
        choice = self.run_fzf([label for _, label in rows], title=escape(f"{self.current_show_title} · Episode {number}"))
        choice = None if choice is None else rows[choice][0]
        if choice == 5:
            await self.choose_subtitles(season.get('season_number'), number, episode)
        elif choice == 6:
            self._choose_marks(episode, season)
        elif choice == 7:
            await self.edit_intro(season.get('season_number'), number, episode)
        elif choice == 8:
            self.show_page(episode.get('url'))
        if choice in (3, 4):
            await self.download_items([episode], season, **({'pick_quality': True} if choice == 4 else {}))
        return {0: {}, 1: {'pick_quality': True}, 2: {'choose_server': True}}.get(choice)

    async def play_episode(self, episode, season_label, **options):
        episode_num = self._normalize_episode_number(episode.get("episode_number") or episode.get("display_number"))
        episode_title = self._clean_episode_title(episode.get("title", ""), episode_num)
        self._ask_anime_intros()
        servers = await self._load_with_retry(
            "Loading servers", cli.scraper.fetch_episode_servers, episode,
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

    def _use_title(self, details):
        """Make one title current; its facts are shown above its menus."""
        self.current_show_title = item_title(details) or details.get("title", "Untitled")
        self.current_details = details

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


from . import cli  # noqa: E402  (last, because cli imports the class above)
