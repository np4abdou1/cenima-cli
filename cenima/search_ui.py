"""Search results, the latest additions and opening a title."""
import re
from urllib.parse import unquote

from rich.markup import escape

from .models import NavigationOutcome, canonical_content_url
from .providers import item_title, provider_of
from .scraper import clean_show_title


class SearchScreens:
    """Mixed into CinemaCLI."""

    async def search_and_open(self, query: str):
        """Open the title with exactly this name, or let the user pick from the results."""
        return await self.search_titles(query, open_exact=True)

    async def search_titles(self, query, open_exact=False, source=None):
        """Search, then browse the results until the user goes back. ``source`` is one provider alone."""
        from .search import find_titles, relevance
        found = await self._load_with_retry(f"Searching for {query}", find_titles,
                                            source or cli.scraper, query)
        if found is None:
            return NavigationOutcome.BACK
        if not found.results:
            choice = self.run_fzf(['Back to search'] + ([] if source else ['Try another provider']),
                                  title=escape(f'No titles match "{query}"'),
                                  subtitle=f'{(source or self.source).name} · check the spelling, or try fewer words')
            return await self.search_titles(query) if choice == 1 and self.choose_provider() else NavigationOutcome.BACK
        if open_exact and found.exact:
            exact = [item for item in found.results if relevance(item, query)[0] == 0]
            if len(exact) == 1:
                return await self.show_details_flow(exact[0])
        return await self._browse_results(query, found, source)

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
                f"{escape(item_title(item))}{year_text}{rating_text}{quality_text}")

    async def _browse_results(self, query, found, source=None):
        from .search import load_more
        position = {'page': 1}

        def load(known):
            fresh, position['page'], more = load_more(source or cli.scraper, query, known, position['page'])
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

    async def show_latest(self, kind):
        from .download import media_title
        label = 'Latest added episodes' if kind == 'episode' else 'Latest added movies'
        self.current_show_title = ''
        operation = cli.scraper.get_latest_episodes if kind == 'episode' else cli.scraper.get_latest_movies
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
            context = await self._load_with_retry('Loading episode context', cli.scraper.get_episode_context, selected,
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

    @staticmethod
    def _fetch_details(show):
        """Extra search pages list single episodes; open the show they belong to."""
        url = show['url']
        if 'latest' in provider_of(show).features and show.get('type') in ('series', 'anime') and re.search(r'الحلقة|episode', unquote(url), re.I):
            parent = cli.scraper.get_episode_context({'url': url, 'show_title': clean_show_title(show.get('title', ''))})
            url = (parent or {}).get('show_url') or url
        return cli.scraper.get_show_details(url)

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


from . import cli  # noqa: E402  (last, because cli imports the class above)
