"""Screens that help people find their way: /menu, /help, /browse, /doctor and the first-run setup."""
import subprocess

from rich.markup import escape

from .config import __author__, __license__, __version__
from .models import canonical_content_url
from .providers.topcinema import COLLECTIONS
from .setup_tools import TOOLS, install_command, installed, manual_steps, refresh_path

MENU = (
    ('/provider', 'Provider', 'Choose where films and series come from'),
    ('/browse', 'Find something to watch', 'Lists of the provider you use, without searching'),
    ('/popular', 'Popular this month', 'What most people watch there now'),
    ('/best', 'Best rated', 'Films with the best ratings of viewers'),
    ('/surprise', 'Surprise me', 'A film that viewers liked, chosen at random'),
    ('/decades', 'Films by decade', 'From the 1910s to the 1970s'),
    ('/collections', 'Movie collections', 'Every film of a series together, in order'),
    ('/continue', 'Continue watching', 'Your latest title, or its next episode'),
    ('/last-eps', 'Latest episodes', 'Newly added to the site'),
    ('/last-mv', 'Latest movies', 'Newly added to the site'),
    ('/watch-later', 'Watch Later', 'Titles you saved'),
    ('/history', 'Watch history', 'What you watched, and where you stopped'),
    ('/library', 'Library', 'Play what you downloaded, also without internet'),
    ('/downloads', 'Downloads', 'Progress, retry, cancel and clean up'),
    ('/folder', 'Open the media folder', 'Your downloaded files'),
    ('/settings', 'Settings', 'Quality, player, downloads, privacy and backup'),
    ('/theme', 'Colors', 'Change the color theme'),
    ('/doctor', 'Check for problems', 'See if everything needed is installed'),
    ('/setup', 'Setup assistant', 'Install missing programs, choose quality and folder'),
    ('/update', 'Update', 'See if a newer version is available'),
    ('/help', 'Help', 'Every command and key'),
    ('exit', 'Exit', 'Downloads continue next time'),
)
OTHER_COMMANDS = (
    ('/menu', 'Show every action in one list'),
    ('/archive', 'Use Internet Archive, and show its lists'),
    ('/videos', 'Use your own video files, and show them'),
    ('/1 /2 /3', 'Continue a title listed on the home screen'),
    ('/export', 'Save your settings to a file'),
    ('/import', 'Load settings from a file'),
    ('/version', 'Version and license'),
)
KEYS = (
    ('↑ ↓', 'Move through a list. On the search line, ↑ recalls earlier searches'),
    ('Enter', 'Select'),
    ('Esc', 'Go back'),
    ('Type', 'Filter a list (press / first where letters are shortcuts)'),
    ('PgUp PgDn', 'Move one page'),
    ('o', 'More actions for the selected episode or library item'),
    ('d', 'Download the selected episode'),
    ('w', 'Mark the selected episode or season as watched, or not watched'),
    ('m', 'Choose several episodes to download; Tab marks one, a marks all'),
    ('F6 F7', 'In the player: mark where an intro starts and ends. Later episodes skip it'),
    ('F5', 'In the player: skip the intro now, or go back after a skip'),
)
QUALITY_CHOICES = (
    ('best', 'Best available', 'Uses the most data'),
    ('1080p', '1080p', 'Full HD, for a fast connection'),
    ('720p', '720p', 'HD, a good choice for most people'),
    ('480p', '480p', 'Uses much less data'),
)


class GuideScreens:
    """Mixed into CinemaCLI, which provides the picker, the configuration and the commands."""

    @staticmethod
    def _described(rows, width):
        return [f'{name.ljust(width)}[dim]{escape(text)}[/]' for name, text in rows]

    async def show_menu(self):
        rows = [row for row in MENU if self._offers(row[0])]
        choice = self.run_fzf(self._described([(name, text) for _, name, text in rows], 25),
                              title='Menu', subtitle='Enter: open · Esc: back to search')
        if choice is not None:
            await self._run_menu_command(rows[choice][0])

    async def _run_menu_command(self, command):
        if command == 'exit':
            self.leave()
        else:
            await self.handle_command(command)

    async def show_help(self):
        commands = [(command, f'{name} · {text}') for command, name, text in MENU
                    if command != '/help' and self._offers(command)]
        rows = commands + list(OTHER_COMMANDS) + list(KEYS)
        index = 0
        while True:
            index = self.run_fzf(self._described(rows, 14), title='Help', initial_index=index,
                                 subtitle='To search, type a title on the home screen · Enter: run a command · Esc: back')
            if index is None:
                return
            if index < len(commands):
                await self._run_menu_command(commands[index][0])
                return

    def show_version(self):
        self.run_fzf(['Back'], title=f'cenima-cli v{__version__}', details=[f'Author: {__author__} · License: {__license__}'])

    async def show_browse(self):
        """The lists of the provider in use; for the user's own files that is everything."""
        from . import cli
        if self.source.local:
            return await self.show_videos()
        lists, index = self.source.categories, 0
        while True:
            choice = self.run_fzf([name for name, _ in lists], title=f'Browse · {self.source.name}', initial_index=index,
                                  subtitle='Enter: open · Esc: back')
            if choice is None:
                return
            index = choice
            if await self._show_category(*lists[choice], 'Esc: back to the lists') == cli.NavigationOutcome.SEARCH:
                return

    async def _show_category(self, name, path, back):
        from . import cli

        def fetch(address):
            return (cli.scraper.get_collections if path == COLLECTIONS else cli.scraper.get_category)(address)
        page = await self._load_with_retry(f'Loading {name}', fetch, path,
                                           empty_message='This list is empty right now.')
        if not page:
            return None
        position = {'next': page['next']}

        def load(known):
            from .search import new_titles
            fresh = []
            while position['next'] and not fresh:
                following = fetch(position['next'])
                position['next'] = following['next']
                fresh = new_titles(following['results'], known)
            return fresh, bool(position['next'])
        return await self._browse_titles(page['results'], bool(page['next']), name, load, back)

    async def show_collections(self):
        await self._show_category('Movie collections', COLLECTIONS, 'Esc: back to search')

    async def _open_collection(self, collection):
        from . import cli
        movies = await self._load_with_retry(f"Loading {collection['title']}", cli.scraper.get_collection,
                                             collection['url'], empty_message='This collection is empty right now.')
        if not movies:
            return cli.NavigationOutcome.BACK

        def label(movie):
            watched = self._is_watched({'show_title': movie['title'], 'show_url': movie['url']})
            return self._result_label(movie) + (' [green]✓ Watched[/]' if watched else '')
        return await self._browse_titles(movies, False, f"{collection['title']}", None,
                                         'Esc: back to collections', label)

    # --- Watched marks and intros ---

    def _is_watched(self, entry):
        saved = self.history.get_progress(
            entry['show_title'], entry.get('season_number'), entry.get('episode_number'),
            show_url=entry.get('show_url'), season_part=entry.get('season_part'),
            content_type=entry.get('content_type', 'movie'))
        return bool(saved and (saved.status == 'completed' or saved.progress_pct >= 85))

    def _episode_entry(self, episode, season):
        return {
            'show_title': self.current_show_title, 'show_url': getattr(self, 'current_show_url', None),
            'content_type': 'series', 'season_number': season.get('season_number'),
            'season_part': season.get('season_part'), 'season_label': season.get('display_label'),
            'episode_number': self._normalize_episode_number(
                episode.get('episode_number') or episode.get('display_number')),
            'episode_url': episode.get('url')}

    def mark_episodes(self, episodes, season, watched):
        self._save_marks([self._episode_entry(episode, season) for episode in episodes], watched,
                         season, self.current_episodes)

    def _save_marks(self, entries, watched, season, season_episodes):
        """``season`` holds the last entry; its episodes tell which one comes next."""
        try:
            self.history.set_watched(entries, watched)
            recent = self.history.get_recent_history(limit=5000)
        except (OSError, ValueError) as exc:
            self.run_fzf(['Back'], title='The watched mark could not be saved', subtitle=escape(str(exc)))
            return
        if watched and recent:
            self.next_up.remember(recent[0], season, season_episodes)
        else:
            self.next_up.keep_only(recent)

    @staticmethod
    def _season_key(season):
        return season.get('season_number'), (season.get('season_part') or '').casefold()

    def _watched_numbers(self, seasons):
        """Watched episode numbers of the open show, for each of these seasons."""
        show = canonical_content_url(getattr(self, 'current_show_url', None) or '')
        found = {self._season_key(season): set() for season in seasons}
        for item in self.history.get_recent_history(limit=100000) if show else ():
            key = (item.season_number, (item.season_part or '').casefold())
            if key in found and (item.status == 'completed' or item.progress_pct >= 85) \
                    and canonical_content_url(item.show_url or '') == show:
                found[key].add(item.episode_number)
        return found

    def _remember_size(self, season, episodes):
        self._season_sizes = {**getattr(self, '_season_sizes', {}), season.get('url'): len(episodes)}

    def _season_mark(self, season, watched):
        """The site lists episodes only inside a season, so the total is known once it was opened."""
        count = len(watched.get(self._season_key(season), ()))
        size = getattr(self, '_season_sizes', {}).get(season.get('url')) if season.get('url') else None
        if not count:
            return ''
        if size and count >= size:
            return '   [green]✓ Watched[/]'
        return f'   [yellow]{count}{f" of {size}" if size else ""} watched[/]'

    async def toggle_seasons(self, seasons):
        """Mark every episode of these seasons as watched, or as not watched when all of them already are."""
        from . import cli
        loaded = []
        for season in seasons:
            name = season.get('display_label') or f"Season {season.get('season_number', '?')}"
            episodes = await self._load_with_retry(
                f'Loading {name}', cli.scraper.fetch_season_episodes, season,
                empty_message=f'No episodes available for {name}.')
            if not episodes:
                return  # Nothing is marked unless everything could be loaded.
            episodes = sorted(episodes, key=self._episode_sort_key)
            self._remember_size(season, episodes)
            loaded.append((season, episodes))
        entries = [self._episode_entry(episode, season) for season, episodes in loaded for episode in episodes]
        watched = self._watched_numbers(seasons)
        everything = all(entry['episode_number'] in watched[self._season_key(entry)] for entry in entries)
        if everything and self.run_fzf(
                ['Keep as watched', 'Mark as not watched'], title=f'{len(entries)} episodes are marked as watched',
                subtitle='Not watched also forgets the saved positions') != 1:
            return
        self._save_marks(entries, not everything, *loaded[-1])

    def _choose_marks(self, episode, season):
        """Mark one episode, everything up to it, or the whole season."""
        episodes = self.current_episodes
        until = episodes[:episodes.index(episode) + 1]
        number = self._normalize_episode_number(episode.get('episode_number') or episode.get('display_number'))
        watched = self._is_watched(self._episode_entry(episode, season))
        rows = [(f"Episode {number}: {'not watched' if watched else 'watched'}", [episode], not watched),
                (f'Episodes up to {number}: watched', until, True),
                (f'Whole season: watched ({len(episodes)} episodes)', episodes, True),
                ('Whole season: not watched', episodes, False)]
        choice = self.run_fzf([label for label, _, _ in rows] + ['Back'], title='Mark as',
                              subtitle='Not watched also forgets the saved position')
        if choice is not None and choice < len(rows):
            self.mark_episodes(rows[choice][1], season, rows[choice][2])

    @property
    def intros(self):
        if not hasattr(self, '_intros'):
            from . import cli
            from .intro import IntroStore
            self._intros = IntroStore(cli.CONFIG_DIR / 'intros.json')
        return self._intros

    def _intro_summary(self):
        from .intro import MODES, clock
        saved = self.intros.get(getattr(self, 'current_show_url', None))
        return f"{clock(saved['start'])} to {clock(saved['end'])} · {MODES[saved['mode']].lower()}" if saved else (
            'found online when possible' if self._finds_intros() else 'not set')

    def _anime(self):
        """True, False, or None when the provider of the open show does not say."""
        from .providers import provider_of
        url = getattr(self, 'current_show_url', None)
        return provider_of(url).is_anime(getattr(self, 'current_details', None), url)

    def _finds_intros(self):
        return self._preference('skip_intro') and self._preference('anime_intros') and self._anime() is not False

    def _ask_anime_intros(self):
        """Once, when the first anime episode is opened."""
        from .settings_io import apply_settings
        if self._anime() is not True or self._preference('intros_asked') or not self._preference('skip_intro'):
            return
        choice = self.run_fzf(['Skip them', 'No'], title='Skip the intros of anime automatically?',
                              subtitle='You can change this under Streaming in /settings',
                              details=self._wrapped('The times come from AniSkip, where viewers share them. Only the title and the '
                                                    'episode are sent, never anything about you. F5 brings an intro back.'))
        try:
            apply_settings(self.config, {'intros_asked': True, 'anime_intros': choice == 0})
        except OSError as exc:
            self.run_fzf(['Continue'], title='The choice could not be saved', subtitle=escape(str(exc)))

    def intro_finder(self, season_num, ep_num):
        """Looks up the intro of the episode about to play, or None. Called with the length of the video."""
        if not self._finds_intros():
            return None
        from .anime import AnimeIntros
        episode = self.current_episodes[self.current_episode_index] if self.current_episodes else None
        video, finder = self._subtitle_video(season_num, ep_num, episode), self._subtitle_finder()

        return (lambda duration: AnimeIntros(self.subtitle_folder).find(video, finder, duration)) if video else None

    async def edit_intro(self, season_num=None, ep_num=None, episode=None):
        """The intro of the current show: when to skip it, and its times."""
        from .intro import MODES, parse_span
        url = self.current_show_url
        while True:
            saved = self.intros.get(url)
            modes = list(MODES) if saved else []
            rows = [f'Skip it: {MODES[mode]}' + ('  ✓' if mode == saved['mode'] else '') for mode in modes]
            known = self.title_ids.get(url) if self._finds_intros() and ep_num is not None else None
            match = [] if not self._finds_intros() or ep_num is None else [
                'Wrong title or episode?' + (f" · {escape(known['title'])}" if known else '')]
            actions = ['Type the times'] + (['Forget this intro'] if saved else []) + match + ['Back']
            choice = self.run_fzf(
                rows + actions, title=f'Intro of {escape(self.current_show_title)}', subtitle=self._intro_summary(),
                details=self._wrapped('Easiest: while watching, press F6 where the intro starts and F7 where it ends. '
                                      'If the intro starts at a different time in each episode, choose F5.'))
            if choice is None or choice == len(rows + actions) - 1:
                return
            try:
                if choice < len(modes):
                    self.intros.save(url, saved['start'], saved['end'], modes[choice])
                elif actions[choice - len(modes)] == 'Forget this intro':
                    self.intros.forget(url)
                elif match and actions[choice - len(modes)] == match[0]:
                    video = self._subtitle_video(season_num, ep_num, episode)
                    if await self._confirm_title(video):
                        await self._confirm_episode(video)
                else:
                    text = self.ask_text('Start and end, like 0:45-2:15')
                    if text:
                        self.intros.save(url, *parse_span(text), saved['mode'] if saved else 'auto')
            except (OSError, ValueError) as exc:
                self.run_fzf(['Back'], title='The intro was not saved', subtitle=escape(str(exc)))

    # --- Checking and installing programs ---

    def show_doctor(self):
        from .diagnostics import log_path
        from .doctor import collect_doctor
        tools, index = {tool.name: tool for tool in TOOLS}, 0
        while True:
            results = collect_doctor(self.config)
            rows = []
            for result in results:
                mark = '[green]✓[/]' if result['ok'] else '[yellow]–[/]' if result.get('optional') else '[red]✗[/]'
                rows.append(f"{mark} {result['name'].ljust(20)}[dim]{escape(str(result['detail']))}[/]")
            missing = [result for result in results if not result['ok'] and not result.get('optional')]
            index = self.run_fzf(
                rows + ['Back'], title='Check for problems', initial_index=index,
                subtitle=f'{len(missing)} to fix · Enter shows how' if missing else 'Everything needed is ready',
                details=[f'[dim]Log file: {escape(str(log_path()))}[/]'])
            if index is None or index >= len(results):
                return
            result = results[index]
            if result['ok']:
                continue
            tool = tools.get('ffmpeg' if result['name'] == 'ffprobe' else result['name'])
            if tool:
                self.install_tool(tool)
            else:
                self.run_fzf(['Back'], title=escape(result['name']), details=self._wrapped(result['fix']))

    def _new_version(self):
        return self.updates.available if self._preference('check_updates') else ''

    def show_update(self):
        """Asks GitHub now, also when the automatic check is turned off."""
        from .updates import RELEASE_PAGE, update_command
        with self._working('Looking for a new version'):
            answered = self.updates.check()
        latest = self.updates.available
        if not latest:
            self.run_fzf(['Back'], title='You have the latest version' if answered else 'GitHub did not answer',
                         subtitle=f'Installed: {__version__}' + ('' if answered else ' · try again later'))
            return
        while self.run_fzf(
                ['Back', 'See what changed in the browser'], title=f'Version {latest} is available',
                subtitle=f'Installed: {__version__}',
                details=['Close cenima-cli, then run this in the terminal:', ' ',
                         f'[bold]{escape(update_command())}[/]', ' ',
                         'Your settings, history, library and downloads are kept.']) == 1:
            self.open_in_browser(RELEASE_PAGE)

    def show_tools(self, done='Continue'):
        """Every program with its state; returns when the user moves on."""
        while True:
            missing = [tool for tool in TOOLS if not installed(tool)]
            rows = [f"{'[yellow]✗ Missing  [/]' if tool in missing else '[green]✓ Installed[/]'}  "
                    f"{tool.name.ljust(10)}[dim]{tool.purpose}[/]" for tool in TOOLS]
            first = next((position for position, tool in enumerate(TOOLS) if tool in missing and tool.needed), len(TOOLS))
            choice = self.run_fzf(rows + [done], title='Programs cenima-cli uses', initial_index=first,
                                  subtitle='Enter on a missing one installs it' if missing else 'Everything is ready')
            if choice is None or choice >= len(TOOLS):
                return
            if TOOLS[choice] in missing:
                self.install_tool(TOOLS[choice])

    def install_tool(self, tool):
        """Install one program after the user agreed to the exact command. True when it is ready."""
        from . import cli
        command = install_command(tool)
        if command is None:
            self.run_fzf(['Back'], title=f'Install {tool.name}', subtitle=tool.purpose,
                         details=self._wrapped(manual_steps(tool)))
        elif self.run_fzf(
                ['Install now', 'Not now'], title=f'Install {tool.name}?', subtitle=tool.purpose,
                details=self._wrapped('This runs: ' + subprocess.list2cmdline(command))
                + ['It may ask you to accept its terms or to allow changes.']) == 0:
            cli.CONSOLE.clear()
            cli.CONSOLE.print(f'Installing {tool.name}…\n')
            try:
                code = subprocess.run(command).returncode
            except OSError as exc:
                code = exc
            except KeyboardInterrupt:
                code = 'cancelled'
            self._keep_screen()
            refresh_path()
            if installed(tool):
                self.run_fzf(['Continue'], title=f'{tool.name} is ready')
            elif code == 0:
                self.run_fzf(['Back'], title=f'{tool.name} was installed',
                             details=['Close this window and open a new one, so that it can be found.'])
            else:
                self.run_fzf(['Back'], title=f'{tool.name} was not installed',
                             subtitle=escape(f'The installer reported: {code}'),
                             details=self._wrapped(manual_steps(tool) if tool.website else ''))
        refresh_path()
        return installed(tool)

    def player_ready(self):
        """Offer to install mpv when a video is about to open without it."""
        if self.check_deps():
            return True
        refresh_path()
        return self.check_deps() or self.install_tool(TOOLS[0])

    # --- First run ---

    def show_setup(self):
        """A few questions; every step can be skipped with Esc and changed later."""
        begin = self.run_fzf(['Start', 'Skip'], title='Welcome to cenima-cli', details=[
            'A few quick steps: programs, provider, video quality and download folder.',
            'You can change everything later in /settings.'])
        if begin == 0:
            if not all(installed(tool) for tool in TOOLS if tool.needed):
                self.show_tools()
            picked = self._pick_provider('Where should films and series come from?')
            if picked:
                self.use_provider(picked, ask_subtitles=False)
            self._setup_quality()
            self._setup_folder()
            if self.source.extra_subtitles:
                self._setup_subtitles()
        # A saved settings file is what tells the next start that this was done.
        self.config.save()
        if begin == 0:
            self.run_fzf(['Start watching'], title="You're ready", details=[
                'Type a title and press Enter to search.',
                '/browse shows popular titles, and /menu lists everything.'])

    def _setup_quality(self):
        from .settings_io import apply_settings
        values = [value for value, _, _ in QUALITY_CHOICES]
        current = self._preference('stream_quality')
        choice = self.run_fzf(self._described([(name, text) for _, name, text in QUALITY_CHOICES], 18),
                              title='Which video quality do you prefer?',
                              subtitle='For watching and downloading · if a title lacks it, the nearest one is used',
                              initial_index=values.index(current) if current in values else 0)
        if choice is not None:
            try:
                apply_settings(self.config, {'stream_quality': values[choice], 'download_quality': values[choice]})
            except OSError as exc:
                self.run_fzf(['Continue'], title='The quality could not be saved', subtitle=escape(str(exc)))

    def _setup_subtitles(self):
        """Asked once, for providers that take subtitles; nothing is searched online unless the user picks a language here or in the settings."""
        from .settings_io import apply_settings
        from .subtitles import MAIN, language_name
        languages = list(MAIN)
        current = self._preference('subtitle_language') if self._preference('online_subtitles') else ''
        choice = self.run_fzf(['Only what the video has'] + [language_name(code) for code in languages],
                              title='Which subtitles do you want?',
                              initial_index=languages.index(current) + 1 if current in languages else 0,
                              details=self._wrapped('A language is searched online while the video opens. You can also choose '
                                                    'for one video on its own page. Only the title is sent, never anything about you.'))
        answer = {} if choice is None else (
            {'online_subtitles': True, 'subtitle_language': languages[choice - 1]} if choice else {'online_subtitles': False})
        try:
            apply_settings(self.config, {'subtitles_asked': True, **answer})
        except OSError as exc:
            self.run_fzf(['Continue'], title='The choice could not be saved', subtitle=escape(str(exc)))

    def _setup_folder(self):
        while self.run_fzf(['Use this folder', 'Choose another folder'], title='Where should downloads go?',
                           details=[escape(self.config.download_dir)]) == 1:
            try:
                self._change_media_folder()
            except (OSError, ValueError, RuntimeError) as exc:
                self.run_fzf(['Back'], title='This folder cannot be used', subtitle=escape(str(exc)))
