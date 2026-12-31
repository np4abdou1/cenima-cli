"""Search ranking, misspelling recovery and remembered searches."""
import json
import logging
import math
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Dict, List

from .config import CONFIG_DIR
from .scraper import clean_show_title

logger = logging.getLogger(__name__)
CLOSE_ENOUGH = 0.78
MAX_RECENT = 50


@dataclass
class SearchResults:
    results: List[Dict] = field(default_factory=list)
    more: bool = False
    exact: bool = True


def _words(text):
    return re.sub(r'[\W_]+', ' ', str(text).lower()).strip()


def relevance(result, query):
    """Sort key: exact title, then prefix, contained, all words, similar, everything else."""
    title = _words(clean_show_title(result.get('title', '')))
    wanted = _words(query)
    metadata = result.get('metadata') or {}
    rating = float(metadata.get('rating') or metadata.get('imdb_rating') or 0)
    similarity = SequenceMatcher(None, title, wanted).ratio()
    tokens = set(wanted.split())
    if wanted and title == wanted:
        return (0, -rating, -similarity)
    if wanted and title.startswith(wanted):
        group = 1
    elif wanted and wanted in title:
        group = 2
    elif tokens and tokens.issubset(title.split()):
        group = 3
    elif similarity >= 0.72:
        group = 4
    else:
        group = 5
    return (group, -similarity, -rating)


def closeness(query, title):
    """How well a misspelled query matches the best part of a title, from 0 to 1."""
    wanted = _words(query).replace(' ', '')
    text = _words(clean_show_title(title)).replace(' ', '')
    if not wanted or not text:
        return 0.0
    if wanted in text:
        return 1.0
    spans = {text}
    for width in (len(wanted), len(wanted) + 1):
        spans.update(text[start:start + width] for start in range(max(1, len(text) - width + 1)))
    return max(SequenceMatcher(None, wanted, span).ratio() for span in spans)


def spelling_variants(query, limit=5):
    """Shorter pieces of the query that the site may still recognise."""
    words = _words(query).split()
    variants = [' '.join(words)]
    longest_first = sorted((word for word in words if len(word) >= 3), key=len, reverse=True)
    if len(words) > 1:
        variants += [''.join(words)] + longest_first[:2]
    if longest_first and len(longest_first[0]) >= 5:
        word = longest_first[0]
        size = max(4, math.ceil(len(word) * 0.6))
        variants += [word[:size], word[-size:]]
    original = str(query).lower().strip()
    return [item for item in dict.fromkeys(variants) if item and item != original][:limit]


def find_titles(scraper, query):
    """Search the site; when nothing matches, look for similar spellings."""
    page = scraper.search_page(query)
    if page['results']:
        return SearchResults(sorted(page['results'], key=lambda item: relevance(item, query)), page['more'])
    for variant in spelling_variants(query):
        try:
            candidates = scraper.search_page(variant, quick=True)['results']
        except Exception as exc:
            # The exact search did answer, so "no results" is still a truthful outcome.
            logger.debug('Spelling search failed for %r: %s', variant, exc)
            break
        scored = [(closeness(query, item.get('title', '')), item) for item in candidates]
        close = [(score, item) for score, item in scored if score >= CLOSE_ENOUGH]
        if close:
            close.sort(key=lambda pair: -pair[0])
            return SearchResults([item for _, item in close], exact=False)
    return SearchResults()


class RecentSearches:
    """Searches remembered between sessions, oldest first."""

    def __init__(self, path=None):
        self.path = path or CONFIG_DIR / 'searches.json'

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return []
        return [item for item in data if isinstance(item, str) and item][-MAX_RECENT:] if isinstance(data, list) else []

    def add(self, query):
        from .atomic import atomic_write_json
        items = [item for item in self.load() if item.casefold() != query.casefold()] + [query]
        try:
            atomic_write_json(self.path, items[-MAX_RECENT:])
        except OSError as exc:
            logger.warning('Could not remember the search: %s', exc)
        return items[-MAX_RECENT:]

    def clear(self):
        self.path.unlink(missing_ok=True)


def _title_key(item):
    return item.get('type'), _words(clean_show_title(item.get('title', '')))


def new_titles(items, known):
    """Items whose title is not in the list yet, without repeats."""
    seen, fresh = {_title_key(item) for item in known}, []
    for item in items:
        if _title_key(item) not in seen:
            seen.add(_title_key(item))
            fresh.append(item)
    return fresh


def load_more(scraper, query, known, page, attempts=3):
    """Titles from the next listing pages that are not shown yet, as (new, page, more)."""
    fresh, more = [], True
    for _ in range(attempts):
        page += 1
        batch = scraper.search_page(query, page)
        more = batch['more']
        fresh += new_titles(batch['results'], list(known) + fresh)
        if not more or len(fresh) >= 10:
            break
    return sorted(fresh, key=lambda item: relevance(item, query)), page, more
