"""Choosing a server and quality, playing, resuming and moving to the next episode."""
import asyncio
import logging
from typing import Optional

from rich.markup import escape
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

from .config import COMPLETED_THRESHOLD
from .errors import explain
from .formatting import format_seconds
from .health import LIVE, OFFLINE, SLOW
from .models import NavigationOutcome, PlaybackOutcome, WatchStatus
from .preferences import player_args
from .providers import prepare_stream
from .streams import (
    ResolvedStream, can_play, height_of, is_fresh, pick_height, rank_servers, server_heights,
    server_name,
)

logger = logging.getLogger(__name__)


class PlaybackScreens:
    """Mixed into CinemaCLI."""

    async def select_and_play(self, servers, title_context, is_episode=False, season_num=None, ep_num=None,
                              ep_title=None, quality=None, pick_quality=False, choose_server=False, start_at=None):
        """Play in the wanted quality, moving on to the next server when one fails."""
        self._failed_servers = []
        playable = [server for server in servers or [] if can_play(server)]
        if not playable:
            self.run_fzf(['Back'], title='Nothing to play',
                         subtitle='This title only lists file hosts that cannot be streamed.')
            return PlaybackOutcome.CANCELLED
        own = self._is_own()
        if not own and (pick_quality or (quality is None and self._preference('ask_stream_quality'))):
            quality = await self._choose_quality(playable, "Playback quality",
                                                 quality or self._preference('stream_quality'))
            if quality is None:
                return PlaybackOutcome.CANCELLED
        quality = quality or self._preference('stream_quality')
        # Known links are only used right after a check; otherwise each server is resolved when its turn comes.
        if choose_server or not (own or self._preference('auto_server')):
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

    async def _choose_quality(self, servers, title, current=None, note=None):
        """Let the user pick from the qualities this title really has; None when cancelled."""
        options = await self._load_with_retry(
            "Checking available qualities", cli.quality_options, servers, cli.scraper.base_url,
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

    async def _open_server(self, server, quality):
        if is_fresh(server):
            url = server['video_url']
            height = getattr(url, 'height', None) or pick_height(server_heights(server), height_of(quality))
            return ResolvedStream(url, LIVE, height, server)
        with self._working(f"Opening {server_name(server)}"):
            return await asyncio.to_thread(cli.resolve_stream, server, quality, cli.scraper.base_url)

    def _play_stream(self, stream, quality, title, start_at, **details):
        actual = f"{stream.height}p" if stream.height else ''
        message = ' · '.join(part for part in (actual, server_name(stream.server)) if part)
        if actual and height_of(quality) and stream.height != height_of(quality):
            message = f"{quality} is not available · playing {message}"
        self._now_playing = message
        url = prepare_stream(stream.url, stream.server, cli.scraper.base_url)
        result = self.play_video(
            url,
            referer=url.referer,
            title=title,
            **({'local_file': True} if self._is_own() else {}),
            start_at=start_at,
            **details,
        )
        last = getattr(self, '_last_playback', None)
        if last is not None:
            last['quality'] = quality
        return result

    async def _choose_server(self, servers, title_context, quality):
        """Check every server that can stream and let the user pick one."""
        checker = cli.ServerHealthChecker(referer=cli.scraper.base_url, quality=quality)
        loop = asyncio.get_running_loop()
        color = self.theme.get('primary', 'cyan')
        with Progress(
            *([SpinnerColumn("dots2")] if self._motion() else []),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=25),
            TextColumn(f"[bold {color}]{{task.completed}}/{{task.total}}[/]"),
            console=cli.CONSOLE,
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
            title="Select a file" if self._is_own() else "Select Streaming Server",
            subtitle=escape(title_context if self._is_own() else f"{online} of {len(servers)} online · {title_context}"),
        )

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
            companion = IntroSkipper(self.intros, show_url, self._preference('skip_intro'),
                                     self.intro_finder(season_num, ep_num))
            if self.intros.empty:
                self.log("In the player: F6 where the intro starts, F7 where it ends. Later episodes skip it.")
                playing = " · ".join(part for part in (playing, "F6 / F7: mark the intro") if part)
        beside = []
        if local_file and self._is_own():
            beside, loader = self.own_file_subtitles(url, season_num, ep_num)
        elif local_file:
            beside, loader = self.saved_subtitles(url, season_num, ep_num)
        else:
            loader = self.subtitle_loader(season_num, ep_num)
        if loader is not None:
            from .mpv import Companions
            companion = Companions(companion, loader) if companion else loader
        # The user's own mpv options come later, so they win.
        extra_args = beside + player_args(self.config, local_file)
        if any(option.startswith('--sid=') for option in beside):
            # Picked for this very video, so it wins over "off" for the show or for every video.
            extra_args = [option for option in extra_args if option != '--sid=no']
        elif self._subtitles_off():
            extra_args.append('--sid=no')
        second = self._preference('subtitle_second_language')
        if playing:
            extra_args.insert(0, f"--osd-playing-msg={playing}")

        rc, mpv_state = cli.run_mpv_monitored(
            url=url,
            title=title or self.current_show_title or "cenima-cli",
            start_time=start_time,
            referer=referer,
            subtitle_language=getattr(self.config, "subtitle_language", "ar"),
            local_file=local_file,
            extra_args=extra_args,
            companion=companion,
            **({"second_language": second} if second else {}),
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

    def _continue_options(self):
        """Choices for a video closed before its end, as (label, playback options)."""
        position = self._stopped_early()
        if position is None:
            return []
        at, quality = format_seconds(position), self._last_playback.get('quality')
        same = {'start_at': position, 'quality': quality}
        if self._is_own():
            return [(f"Continue from {at}", same)]
        return [(f"Continue from {at}", same),
                (f"Change quality · continue from {at}", {**same, 'pick_quality': True}),
                (f"Change server · continue from {at}", {**same, 'choose_server': True})]

    def _autoplay(self):
        last = getattr(self, '_last_playback', None)
        return bool(last and last['completed'] and self._preference('autoplay_next'))

    def _stopped_early(self):
        """Position of a video that was closed before its end, or None."""
        last = getattr(self, '_last_playback', None)
        return last['position'] if last and not last['completed'] and last['position'] > 10 else None


from . import cli  # noqa: E402  (last, because cli imports the class above)
