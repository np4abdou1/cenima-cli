"""/provider: the one place that films and series come from, chosen by the user."""
from rich.markup import escape

from .models import NavigationOutcome
from .providers import PROVIDERS, UnknownProvider, provider_class
from .providers.folders import Folders, folder_list

# Commands that only work when the chosen provider has such lists.
NEEDS = {'/last-eps': ('latest', 'list of the latest episodes'), '/last-mv': ('latest', 'list of the latest movies'),
         '/collections': ('collections', 'movie collections'),
         '/popular': ('discover', 'list of popular films'), '/best': ('discover', 'list of the best rated films'),
         '/decades': ('discover', 'lists by decade'), '/surprise': ('discover', 'random films')}


class ProviderScreens:
    """Mixed into CinemaCLI."""

    @property
    def source(self):
        """The provider class that searches, lists, streams and downloads use now."""
        return provider_class(self._preference('provider'))

    def _offers(self, command):
        return command not in NEEDS or NEEDS[command][0] in self.source.features

    def _pick_provider(self, title='Provider'):
        ids = [provider.id for provider in PROVIDERS]
        width = max(len(provider.name) for provider in PROVIDERS) + 3
        choice = self.run_fzf(
            [f"{provider.name.ljust(width)}[dim]{escape(provider.about)}[/]" + ('  ✓' if provider is self.source else '')
             for provider in PROVIDERS],
            title=title, initial_index=ids.index(self.source.id),
            subtitle='Searches, lists, streams and downloads use only this one',
            details=self._wrapped('What you saved before stays: history, Watch Later and the library still open '
                                  'each title where it came from.'))
        return None if choice is None else ids[choice]

    def choose_provider(self):
        """True when another provider is in use afterwards."""
        picked = self._pick_provider()
        return picked not in (None, self.source.id) and self.use_provider(picked)

    def use_provider(self, identity, ask_subtitles=True):
        """Switch. False when the provider cannot be used yet, so the old one stays."""
        if identity == Folders.id and not folder_list.all():
            self.manage_folders()
            if not folder_list.all():
                return False
        try:
            self.save_setting('provider', identity)
        except OSError as exc:
            self.run_fzf(['Back'], title='The provider could not be changed', subtitle=escape(str(exc)))
            return False
        if ask_subtitles and self.source.extra_subtitles and not self._preference('subtitles_asked'):
            self._setup_subtitles()
        return True

    async def open_provider(self, identity):
        """/archive and /videos: switch after asking, then show what is there."""
        wanted = provider_class(identity)
        if self.source is not wanted:
            if self.run_fzf([f'Use {wanted.name}', 'Not now'], title=f'Change the provider to {wanted.name}?',
                            subtitle=f'Now: {self.source.name}', details=self._wrapped(wanted.about)) != 0 \
                    or not self.use_provider(identity):
                return
        await self.show_browse()

    async def show_discover(self, command):
        """/popular, /best, /decades and /surprise."""
        if command == '/surprise':
            return await self._surprise()
        if command != '/decades':
            address = self.source.popular if command == '/popular' else self.source.best
            name = next(name for name, listed in self.source.categories if listed == address)
            return await self._show_category(name, address, 'Esc: back to search')
        decades, index = self.source.decades, 0
        while True:
            index = self.run_fzf([name for name, _ in decades], title='Films by decade', initial_index=index,
                                 subtitle=self.source.name)
            if index is None or await self._show_category(
                    *decades[index], 'Esc: back to the decades') == NavigationOutcome.SEARCH:
                return

    async def _surprise(self):
        from . import cli
        known = []
        while True:
            film = await self._load_with_retry('Choosing a film', cli.scraper.surprise, known,
                                               empty_message='You have seen every film of this list.')
            if not film:
                return
            known.append(film['url'])
            if await self.show_details_flow(film) == NavigationOutcome.SEARCH or self.run_fzf(
                    ['Another film', 'Back'], title='Surprise me', subtitle='Films that viewers liked') != 0:
                return

    def _not_offered(self, command):
        """Say what is missing. True when the user switched to a provider that has it."""
        return self.run_fzf(['Back', 'Change provider'], title=f'{self.source.name} has no {NEEDS[command][1]}',
                            subtitle='/browse shows what it has') == 1 and self.choose_provider() and self._offers(command)

    def _from(self, identity):
        """A mark for saved titles that do not come from the provider in use."""
        try:
            provider = provider_class(identity)
        except UnknownProvider:
            return f' [dim]· {escape(str(identity))}[/]'
        return '' if provider is self.source else f' [dim]· {provider.name}[/]'
