"""Screens that help people find their way: /menu, /help, /browse, /doctor and the first-run setup."""
import subprocess

from rich.markup import escape

from .config import __author__, __license__, __version__
from .setup_tools import TOOLS, install_command, installed, manual_steps, refresh_path

MENU = (
    ('/browse', 'Find something to watch', 'Top rated, Netflix, movies, series, anime'),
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
    ('/help', 'Help', 'Every command and key'),
    ('exit', 'Exit', 'Downloads continue next time'),
)
OTHER_COMMANDS = (
    ('/menu', 'Show every action in one list'),
    ('/1 /2 /3', 'Continue a title listed on the home screen'),
    ('/export', 'Save your settings to a file'),
    ('/import', 'Load settings from a file'),
    ('/version', 'Version and license'),
)
KEYS = (
    ('↑ ↓', 'Move through a list. On the search line, ↑ recalls earlier searches'),
    ('Enter', 'Select'),
    ('Esc', 'Go back'),
    ('Type', 'Filter a list (press / first when fzf is not installed)'),
    ('PgUp PgDn', 'Move one page'),
    ('Ctrl+O', 'More actions for the selected episode or library item'),
    ('d', 'Download the selected episode'),
    ('m', 'Choose several episodes to download; Tab marks one, a marks all'),
)
CATEGORIES = (
    ('⭐ Top rated movies', '/top-rating-imdb/'),
    ('⭐ Top rated series', '/top-rating-imdb-series/'),
    ('🎬 Movies', '/category/افلام-اجنبي-8/'),
    ('📺 Series', '/category/مسلسلات-اجنبي/'),
    ('🔴 Netflix movies', '/netflix-movies/'),
    ('🔴 Netflix series', '/netflix-series/?cat=7'),
    ('🌏 Asian movies', '/category/افلام-اسيوي/'),
    ('🌏 Asian series', '/category/مسلسلات-اسيوية/'),
    ('🎌 Anime movies', '/category/افلام-انمي-2/'),
    ('🎌 Anime series', '/category/anime-series/'),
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
        choice = self.run_fzf(self._described([(name, text) for _, name, text in MENU], 25),
                              title='Menu', subtitle='Enter: open · Esc: back to search')
        if choice is not None:
            await self._run_menu_command(MENU[choice][0])

    async def _run_menu_command(self, command):
        if command == 'exit':
            self.leave()
        else:
            await self.handle_command(command)

    async def show_help(self):
        commands = [(command, f'{name} · {text}') for command, name, text in MENU if command != '/help']
        rows = commands + list(OTHER_COMMANDS) + list(KEYS)
        index = 0
        while True:
            index = self.run_fzf(self._described(rows, 14), title='Help', initial_index=index,
                                 subtitle='To search, type a title on the home screen · Enter runs a command · Esc: back')
            if index is None:
                return
            if index < len(commands):
                await self._run_menu_command(commands[index][0])
                return

    def show_version(self):
        self.run_fzf(['Back'], title=f'cenima-cli v{__version__}', details=[f'Author: {__author__} · License: {__license__}'])

    async def show_browse(self):
        from . import cli
        index = 0
        while True:
            choice = self.run_fzf([name for name, _ in CATEGORIES], title='Browse', initial_index=index,
                                  subtitle='Enter: open · Esc: back')
            if choice is None:
                return
            index = choice
            name, path = CATEGORIES[choice]
            page = await self._load_with_retry(f'Loading {name[2:].strip()}', cli.scraper.get_category, path,
                                               empty_message='This list is empty right now.')
            if not page:
                continue
            position = {'next': page['next']}

            def load(known):
                from .search import new_titles
                fresh = []
                while position['next'] and not fresh:
                    following = cli.scraper.get_category(position['next'])
                    position['next'] = following['next']
                    fresh = new_titles(following['results'], known)
                return fresh, bool(position['next'])
            outcome = await self._browse_titles(page['results'], bool(page['next']), name, load, 'Esc: back to the lists')
            if outcome == cli.NavigationOutcome.SEARCH:
                return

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
            'Three quick steps: programs, video quality and download folder.',
            'You can change everything later in /settings.'])
        if begin == 0:
            if not all(installed(tool) for tool in TOOLS if tool.needed):
                self.show_tools()
            self._setup_quality()
            self._setup_folder()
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

    def _setup_folder(self):
        while self.run_fzf(['Use this folder', 'Choose another folder'], title='Where should downloads go?',
                           details=[escape(self.config.download_dir)]) == 1:
            try:
                self._change_media_folder()
            except (OSError, ValueError, RuntimeError) as exc:
                self.run_fzf(['Back'], title='This folder cannot be used', subtitle=escape(str(exc)))
