"""From the page of a video to its subtitles."""
from typing import NamedTuple, Optional, Tuple

from ..identity import real_episode
from . import online, sidecar
from .languages import language_name
from .player import Found, SubtitleProblem


class Video(NamedTuple):
    page: str                          # The title's page: names the show or film
    item: str                          # Names this film or episode
    title: str
    year: Optional[int] = None
    series: bool = False
    season: Optional[int] = None
    part: Optional[str] = None
    episode: Optional[str] = None
    special: bool = False
    seasons: Tuple[int, ...] = ()      # Every season number on the page
    quality: str = ''
    url: str = ''                      # The page of this very film or episode


class SubtitleFinder:
    def __init__(self, titles, ids, choices, folder, complete=None, remember=True, included=None):
        """``complete(video)`` adds the year when a video was opened from the history."""
        self.titles, self.ids, self.choices, self.folder = titles, ids, choices, folder
        self.complete, self.remember = complete, remember
        self._included = included  # included(url) -> subtitles the provider has for that video

    def identify(self, video):
        """(IMDb number or None, candidates to choose from)."""
        saved = self.ids.get(video.page)
        if saved:
            return saved['imdb'], []
        if not video.year and self.complete:
            video = self.complete(video)
        match, candidates = self.titles.search(video.title, video.year, video.series)
        if match and self.remember:
            self.ids.save(video.page, match)
        return (match.imdb if match else None), candidates

    def episode(self, video, imdb):
        """The (season, episode) of a series, or None when it is not certain."""
        if video.special and not self._corrected(video):
            return None
        if video.season is not None and video.season >= 100 and not video.seasons and self.complete:
            video = self.complete(video)
        return real_episode(self.ids.get(video.page), self.titles.meta(imdb, True).get('videos'),
                            video.season, video.part, video.episode, video.seasons)

    def _corrected(self, video):
        from ..identity import season_key
        return season_key(video.season, video.part) in ((self.ids.get(video.page) or {}).get('episodes') or {})

    def included(self, video):
        """Subtitles that came with the video, those made by a computer last."""
        if not self._included or not video.url:
            return []
        files = [online.SubtitleFile(entry['url'], entry['url'], entry['language'], entry['name'], None,
                                     'automatic' if entry['automatic'] else 'included')
                 for entry in self._included(video.url)]
        return online.rank([file for file in files if online.usable_url(file.url)])

    def _all(self, video, languages, where):
        """Included and online subtitles. A title nobody can name still has its own files."""
        own = [file for file in self.included(video) if file.origin == 'included']
        if own and set(languages) <= {file.language for file in own}:
            return own
        try:
            return own + self.matching(video, where)
        except Exception:
            if any(file.language in languages for file in own):
                return own
            raise

    def files(self, video, imdb, episode=None):
        return online.search(imdb, episode, self.folder)

    def open_choice(self, video):
        """The file the user picked for this very video, or None."""
        saved = self.choices.item(video.item)
        if saved.get('path'):
            try:
                path = online.local_copy(saved['path'], '', self.folder)
            except (OSError, ValueError) as exc:
                raise SubtitleProblem('Your subtitle file could not be opened') from exc
            return Found(str(path), '', path.name, self.choices.delay(video.item, path.name))
        file = online.saved_file(saved.get('file'))
        return self._found(video, file) if file else None

    def _found(self, video, file):
        path = online.download(file, self.folder)
        return Found(str(path), file.language, path.name, self.choices.delay(video.item, path.name))

    def matching(self, video, where):
        """Every subtitle of this film or episode; ``where`` tells the user how to help when it is unclear."""
        imdb, _ = self.identify(video)
        if not imdb:
            raise SubtitleProblem(f'No subtitles yet: confirm the title once under Subtitles in {where}')
        episode = self.episode(video, imdb) if video.series else None
        if video.series and not episode:
            raise SubtitleProblem(f'No subtitles yet: confirm the episode once under Subtitles in {where}')
        return self.files(video, imdb, episode)

    def best(self, video, files, language, like='', fps=None):
        """The most likely subtitle in one language, or None."""
        matching = online.rank([file for file in files if file.language == language], video.quality, like, fps)
        for file in matching[:3]:  # One damaged file must not leave the video without subtitles.
            try:
                return self._found(video, file)
            except ValueError:
                continue
        return None

    def automatic(self, video, languages, like='', fps=None):
        """The best subtitle in the first of these languages that has one."""
        files = self._all(video, languages, 'the options (o) of this episode' if video.series else "the film's page")
        for language in languages:
            found = self.best(video, files, language, like, fps)
            if found:
                return found
        raise SubtitleProblem(f"No {' or '.join(map(language_name, languages))} subtitles were found")

    def add_beside(self, video, path, languages, like='', stopped=lambda: False):
        """Save each language beside a downloaded video; returns (added, not found). Existing files stay."""
        there = {language for language, _ in sidecar.beside(path)}
        languages = [language for language in languages if language not in there]
        added, missing = [], []
        if languages:
            files, fps = self._all(video, languages, 'the options (o) of this video in the library'), sidecar.frame_rate(path)
        for language in languages:
            if stopped():
                break
            found = self.best(video, files, language, like, fps)
            if found:
                sidecar.place(found.path, path, language)
            (added if found else missing).append(language)
        return added, missing
