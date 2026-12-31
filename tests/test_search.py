"""Searching after an address change, misspellings, paging and remembered searches."""
import asyncio
import io
from unittest.mock import AsyncMock, Mock, patch

import pytest
from rich.console import Console

import cenima.cli as cli_module
from cenima.models import NavigationOutcome
from cenima.provider import ProviderFallback
from cenima.scraper import SiteUnavailable, TopCinemaScraper
from cenima.search import RecentSearches, closeness, find_titles, load_more, relevance

OLD, NEW = 'https://topcineema.info', 'https://topcineema.cc'


def cards(*names, kind='movie'):
    return ''.join(f'<div class="Small--Box"><a href="{NEW}/{kind}/{name.replace(" ", "-")}/">'
                   f'<h3 class="title">{name}</h3></a></div>' for name in names)


class Reply:
    def __init__(self, text='', url='', status=200):
        self.text, self.url, self.status_code = text, url, status


def scraper_at(address):
    scraper = TopCinemaScraper(base_url=address, auto_discover=False)
    scraper._save_domain_cache = Mock()
    return scraper


def test_first_search_after_the_site_moved_repeats_the_query_at_the_new_address():
    scraper, sent = scraper_at(OLD), []

    def post(url, **kwargs):
        sent.append((url, kwargs['data']['query'], kwargs['headers']['Origin']))
        if url.startswith(OLD):
            # What the live site does: 301, the form is lost, the homepage list comes back.
            return Reply(cards('Finding Emily', 'Other Mommy'), url.replace(OLD, NEW))
        return Reply(cards('Suits'), url)
    scraper.session.post = post
    assert [item['title'] for item in scraper.search('suits')] == ['Suits']
    assert [entry[1:] for entry in sent] == [('suits', OLD), ('suits', NEW)]
    assert scraper.base_url == NEW


def test_homepage_is_never_shown_as_results():
    scraper = scraper_at(NEW)
    home = Reply(cards('Finding Emily') + 'movies2023', NEW + '/')
    scraper.session.post = scraper.session.get = lambda *args, **kwargs: home
    with pytest.raises(SiteUnavailable):
        scraper.search('suits')


def test_an_unanswered_search_is_an_error_and_an_empty_one_is_not():
    scraper = scraper_at(NEW)
    scraper._last_failover_at = float('inf')
    scraper.session.post = lambda url, **kwargs: Reply('', url)
    scraper.session.get = Mock(side_effect=OSError('offline'))
    assert scraper.search('zzz') == []
    scraper.session.post = Mock(side_effect=OSError('offline'))
    with pytest.raises(SiteUnavailable):
        scraper.search('zzz')


def test_empty_result_does_not_ask_every_mirror():
    providers = {f'https://{n}.test': Mock(base_url=f'https://{n}.test') for n in 'abc'}
    for provider in providers.values():
        provider.search.return_value = []
    fallback = ProviderFallback(list(providers))
    fallback._providers = providers
    assert fallback.search('zzz') == []
    assert sum(provider.search.call_count for provider in providers.values()) == 1


def test_mirrors_sharing_one_address_are_asked_once_and_the_working_one_is_kept():
    a, b, c = (Mock(base_url=url) for url in (OLD, OLD, NEW))
    a.get_show_details.side_effect = OSError('offline')
    c.get_show_details.return_value = {'title': 'ok'}
    fallback = ProviderFallback(['https://a.test', 'https://b.test', 'https://c.test'])
    fallback._providers = {'https://a.test': a, 'https://b.test': b, 'https://c.test': c}
    assert fallback.get_show_details('x') == {'title': 'ok'}
    b.get_show_details.assert_not_called()
    assert fallback.base_url == NEW
    fallback.get_show_details('y')
    assert a.get_show_details.call_count == 1


def test_check_address_replaces_a_dead_one_and_rejects_a_bad_candidate():
    scraper = scraper_at(OLD)
    scraper._probe_candidate = lambda url, own=False: NEW if NEW in url else None
    assert scraper.check_address() == NEW == scraper.base_url
    assert scraper.check_address('https://parked.test') is None
    assert scraper.base_url == NEW


class Catalogue:
    def __init__(self, titles, pages=()):
        self.titles, self.pages, self.asked = titles, list(pages), []

    def search_page(self, query, page=1, quick=False):
        self.asked.append((query, page))
        if page > 1:
            names = self.pages[page - 2]
            more = page - 1 < len(self.pages)
        else:
            names, more = [name for name in self.titles if query.lower() in name.lower()], bool(self.pages)
        return {'results': [{'title': name, 'type': 'movie', 'url': name} for name in names], 'more': more}


@pytest.mark.parametrize('typed, expected', [
    ('yelowstone', 'Yellowstone'), ('spiderman', 'Spider-Man: No Way Home'),
    ('spider-man no way home', 'Spider-Man: No Way Home'), ('Stranger Thngs', 'Stranger Things')])
def test_misspelled_titles_are_found_and_marked_as_similar(typed, expected):
    found = find_titles(Catalogue(['Yellowstone', 'Spider-Man: No Way Home', 'Spider', 'Stranger Things', 'Dune']), typed)
    assert found.results[0]['title'] == expected
    assert found.exact is (typed.lower() in expected.lower())


def test_nonsense_finds_nothing_and_unrelated_titles_are_not_offered():
    assert find_titles(Catalogue(['Yellowstone', 'Dune']), 'zzqqxxww').results == []
    assert closeness('yelowstone', 'Finding Emily') < 0.5


def test_exact_title_ranks_first():
    items = [{'title': name, 'metadata': {}} for name in ('The Dune Story', 'Dune: Part Two', 'Dune')]
    assert min(items, key=lambda item: relevance(item, 'dune'))['title'] == 'Dune'


def test_load_more_adds_only_new_titles():
    catalogue = Catalogue(['Love A'], pages=[['Love A'], ['Love B', 'Love B'], ['Love C']])
    fresh, page, more = load_more(catalogue, 'love', [{'title': 'Love A', 'type': 'movie'}], 1)
    assert [item['title'] for item in fresh] == ['Love B', 'Love C']
    assert (page, more) == (4, False)


def test_recent_searches_survive_restart_without_duplicates(tmp_path):
    store = RecentSearches(tmp_path / 'searches.json')
    for query in ('dune', 'suits', 'Dune'):
        store.add(query)
    assert RecentSearches(store.path).load() == ['suits', 'Dune']
    store.path.write_text('{broken')
    assert store.load() == []
    store.clear()
    store.clear()


@pytest.fixture
def app():
    app = object.__new__(cli_module.CinemaCLI)
    app.config = Mock(remember_searches=False)
    app.config.get_theme.return_value = cli_module.THEMES['blue']
    app.banner = Mock()
    app.history = Mock()
    app.history.get_recent_history.return_value = []
    app.run_fzf = Mock(return_value=0)
    with patch.object(cli_module, 'CONSOLE', Console(file=io.StringIO(), width=100)):
        yield app


def test_going_back_from_a_title_returns_to_the_same_results(app):
    catalogue = Catalogue(['Dune', 'Dune: Part Two'])
    shown = []

    def choose(entries, label, **kwargs):
        [label(entry) for entry in entries]
        shown.append(kwargs['initial_index'])
        return entries[1] if len(shown) == 1 else None
    app.run_fzf_objects = choose
    app.show_details_flow = AsyncMock(return_value=NavigationOutcome.BACK)
    with patch.object(cli_module, 'scraper', catalogue):
        asyncio.run(app.search_titles('dune'))
    assert shown == [0, 1]
    assert len(catalogue.asked) == 1


def test_history_search_opens_the_exact_title_or_lets_the_user_choose(app):
    app.show_details_flow = AsyncMock()
    app.run_fzf_objects = Mock(return_value=None)
    with patch.object(cli_module, 'scraper', Catalogue(['Finding Dune', 'Dune'])):
        asyncio.run(app.search_and_open('Dune'))
        assert app.show_details_flow.await_args.args[0]['title'] == 'Dune'
        app.show_details_flow.reset_mock()
        asyncio.run(app.search_and_open('Dun'))
    app.show_details_flow.assert_not_awaited()
    app.run_fzf_objects.assert_called_once()


def test_network_error_on_a_title_offers_retry(app):
    app.run_fzf = Mock(return_value=1)
    with patch.object(cli_module, 'scraper') as scraper:
        scraper.get_show_details.side_effect = OSError('network down')
        assert asyncio.run(app.show_details_flow({'url': 'u'})) == NavigationOutcome.BACK
    assert app.run_fzf.call_args.args[0] == ['Retry', 'Back']


@pytest.mark.parametrize('arguments, expected', [
    (['dune'], 'dune'), (['the', 'big', 'bang'], 'the big bang'), (['--continue'], '/continue'), ([], '')])
def test_a_title_or_continue_can_be_given_when_starting(arguments, expected):
    started = []

    class App:
        async def search_flow(self):
            started.append(self.first_query)
    console = Console(file=io.StringIO(), force_terminal=True, legacy_windows=False)
    with patch.object(cli_module, 'CONSOLE', console), patch.object(cli_module, 'CinemaCLI', App):
        cli_module.main(arguments)
    assert started == [expected]


def test_a_title_together_with_continue_is_refused(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli_module.main(['dune', '--continue'])
    assert stopped.value.code == 2 and 'either' in capsys.readouterr().err


@pytest.mark.parametrize('first', ['dune', '/continue'])
def test_the_first_query_runs_once_before_the_home_screen(app, first):
    app.search_titles = AsyncMock()
    app.handle_command = AsyncMock(return_value=True)
    app.goodbye, app.check_site_address = Mock(), Mock()
    app.first_query = first
    prompt = Mock()
    prompt.ask.side_effect = ['exit']
    with patch.object(cli_module, 'CustomPrompt', return_value=prompt), pytest.raises(SystemExit):
        asyncio.run(app.search_flow())
    used, unused = ((app.handle_command, app.search_titles) if first.startswith('/')
                    else (app.search_titles, app.handle_command))
    used.assert_awaited_once_with(first)
    unused.assert_not_awaited()
    prompt.ask.assert_called_once()


def test_mistyped_command_is_not_searched(app):
    app.search_titles = AsyncMock()
    app.handle_command = AsyncMock(return_value=False)
    app.goodbye = Mock()
    app.check_site_address = Mock()
    prompt = Mock()
    prompt.ask.side_effect = ['/setings', 'exit']
    with patch.object(cli_module, 'CustomPrompt', return_value=prompt), pytest.raises(SystemExit):
        asyncio.run(app.search_flow())
    app.search_titles.assert_not_awaited()
    app.check_site_address.assert_called_once()
    assert '/settings' in app.run_fzf.call_args.kwargs['subtitle']
