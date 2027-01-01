"""Choosing subtitles for a film or an episode, while it plays, for downloads and in the library."""
import asyncio
import hashlib
import logging
from collections import Counter
from pathlib import Path

from rich.markup import escape

from .identity import Candidate, parse_episode_code, whole_number
from .models import canonical_content_url, content_identity
from .providers import provider_of
from .subtitles import MAIN, language_name, normalize_language
from .subtitles import online, sidecar

logger = logging.getLogger(__name__)
PRIVACY = "Searching sends only the title's name and number to public services, never anything about you."


class SubtitleScreens:
    """Mixed into CinemaCLI."""

    @property
    def subtitle_choices(self):
        if not hasattr(self, '_subtitle_choices'):
            self._subtitle_choices = online.SubtitleChoices(cli.CONFIG_DIR / 'subtitle_choices.json')
        return self._subtitle_choices

    @property
    def title_ids(self):
        if not hasattr(self, '_title_ids'):
            from .identity import TitleIds
            self._title_ids = TitleIds(cli.CONFIG_DIR / 'title_ids.json')
        return self._title_ids

    @property
    def subtitle_folder(self):
        return cli.CONFIG_DIR / 'subtitles'

    def _subtitle_finder(self, asked=False, complete=None):
        """``asked``: the user is choosing, so the match is kept even when history is off."""
        from .identity import TitleFinder
        from .public_data import remove_old
        from .subtitles.finder import SubtitleFinder
        if not hasattr(self, '_subtitles_tidied'):
            self._subtitles_tidied = True
            remove_old(self.subtitle_folder)
        return SubtitleFinder(TitleFinder(self.subtitle_folder), self.title_ids, self.subtitle_choices,
                              self.subtitle_folder, complete or self._complete_video, asked or self._preference('remember_history'),
                              self._included_subtitles)

    @staticmethod
    def _included_subtitles(url):
        return cli.background_catalogue().included_subtitles(url) if 'subtitles' in provider_of(url).features else []

    def _takes_subtitles(self, page=None):
        """Whether subtitles are offered for a page, by default the open one. Some providers have them in the picture."""
        return provider_of(page or getattr(self, 'current_show_url', None)).extra_subtitles

    def _burned(self):
        """Language of the text in the picture of the open title: '' for none, None when unknown."""
        return provider_of(getattr(self, 'current_show_url', None)).burned_language(
            (getattr(self, 'current_details', None) or {}).get('title'), getattr(self, 'current_show_url', None) or '')

    def _subtitle_video(self, season_num=None, ep_num=None, episode=None):
        """What is about to play, or None when it has no page."""
        from .subtitles.finder import Video
        page = getattr(self, 'current_show_url', None)
        season = (self.current_season or {}) if ep_num is not None else {}
        item = content_identity(page, season_num, ep_num, season.get('season_part'))
        if not item:
            return None
        video = Video(canonical_content_url(page), item, self.current_show_title or '', series=ep_num is not None,
                      season=season_num, part=season.get('season_part'), episode=ep_num,
                      special=bool((episode or {}).get('is_special') or (episode or {}).get('unnumbered')),
                      url=(episode or {}).get('url') or ('' if ep_num is not None else page))
        return self._with_details(video, getattr(self, 'current_details', None) or {})

    @staticmethod
    def _with_details(video, details):
        """The year and seasons from the title's page. A film keeps words such as "Part 2" in its name."""
        if not details:
            return video
        raw = str(details.get('title') or '')
        names = provider_of(video.page)
        title = names.clean_title(raw) if video.series else names.film_name(raw)
        return video._replace(
            title=title or video.title, year=details.get('year') if isinstance(details.get('year'), int) else None,
            seasons=tuple(season['season_number'] for season in details.get('seasons') or ()
                          if isinstance(season.get('season_number'), int)),
            quality=str(details.get('quality') or ''))

    def _complete_video(self, video):
        """History entries have no year; the page has. Its own session, because this can run beside the screens."""
        url = getattr(self, 'current_show_url', None)
        if not url or canonical_content_url(url) != video.page:
            return video
        return self._with_details(video, cli.background_catalogue().get_show_details(url) or {})

    def _automatic_languages(self, page):
        """Languages to look for without being asked; empty leaves the video as it is."""
        if not self._takes_subtitles(page) or not self._preference('subtitles'):
            return ()
        show = self.subtitle_choices.show(page)
        if show:
            return (show['language'],) if show['mode'] == 'language' and show.get('language') else ()
        wanted = normalize_language(self._preference('subtitle_language'))
        # Not needed in a language that is already in the picture.
        drawn = provider_of(page).drawn(page)
        if not self._preference('online_subtitles') or wanted in ('', drawn):
            return ()
        second = normalize_language(self._preference('subtitle_second_language'))
        return (wanted,) + ((second,) if second not in ('', drawn, wanted) else ())

    def subtitle_loader(self, season_num=None, ep_num=None):
        """Adds subtitles beside the next playback, or None. Never a reason not to play."""
        if not self._takes_subtitles():
            return None
        try:
            episode = self.current_episodes[self.current_episode_index] if ep_num is not None and self.current_episodes else None
            video = self._subtitle_video(season_num, ep_num, episode)
            if video is None:
                return None
            chosen = self.subtitle_choices.item(video.item)
            chosen = bool(chosen.get('path') or chosen.get('file'))
            languages = self._automatic_languages(video.page)
            if not chosen and not languages:
                return None
            from .subtitles.player import SubtitleLoader, SubtitleProblem
            show = self.subtitle_choices.show(video.page)
            finder, like = self._subtitle_finder(), show.get('release') or ''
            # The user picked subtitles inside a file and never allowed the app to search online.
            inside = show.get('inside') and not self._preference('online_subtitles')

            def find(fps):
                if inside and not chosen:
                    raise SubtitleProblem(f'No {language_name(languages[0])} subtitles in this file')
                return (finder.open_choice(video) if chosen else None) or (
                    finder.automatic(video, languages, like, fps) if languages else None)
            raised = self._burned() != ''
            return SubtitleLoader(find, () if chosen else languages, raised,
                                  lambda key, delay: self.subtitle_choices.save_delay(video.item, key, delay))
        except Exception:
            logger.warning('Subtitles were left out', exc_info=True)
            return None

    def own_file_subtitles(self, path, season_num=None, ep_num=None):
        """(mpv options, companion) for a file of the user. mpv itself opens what is inside it and beside it."""
        options = ['--sub-auto=exact']
        video = self._subtitle_video(season_num, ep_num)
        item = self.subtitle_choices.item(video.item) if video else {}
        if isinstance(item.get('track'), int) and item.get('of') == Path(path).name:
            return options + [f"--sid={item['track']}"], None
        return options, self.subtitle_loader(season_num, ep_num)

    def _subtitles_off(self):
        page = getattr(self, 'current_show_url', None)
        return bool(page) and self.subtitle_choices.show(canonical_content_url(page)).get('mode') == 'off'

    # --- Downloads and the library ---

    def _saved_video(self, record):
        """The video of a queue or library entry. It can be long gone from the screens."""
        from .subtitles.finder import Video
        page, number = record.get('show_url') or record.get('catalog_url'), record.get('episode_number')
        series = number is not None
        season, part = (record.get('season_number'), record.get('season_part')) if series else (None, None)
        video = Video(canonical_content_url(page), content_identity(page, season, number, part),
                      record.get('show_title') or record.get('download_title') or '', series=series,
                      season=season, part=part, episode=number, url=record.get('catalog_url') or '')
        saved = record.get('subtitle_video')
        if not isinstance(saved, dict):
            return video
        return video._replace(title=saved.get('title') or video.title, year=saved.get('year'),
                              seasons=tuple(saved.get('seasons') or ()), quality=saved.get('quality') or '',
                              special=bool(saved.get('special')))

    def _download_details(self, record, item):
        """What the page says now, kept with the download so that it needs no second visit."""
        video = self._with_details(self._saved_video(record), getattr(self, 'current_details', None) or {})
        return {'title': video.title, 'year': video.year, 'seasons': list(video.seasons), 'quality': video.quality,
                'special': bool(item.get('is_special') or item.get('unnumbered'))}

    def pick_download_subtitles(self):
        """Languages to save beside the next downloads, [] for none, or None when the user goes back."""
        mode = self._preference('download_subtitles')
        if mode == 'no' or not self._takes_subtitles() or not self._preference('subtitles') or not self._preference('online_subtitles'):
            return []
        mine = list(self._automatic_languages(canonical_content_url(getattr(self, 'current_show_url', None) or '')))
        if mode == 'mine':
            return mine
        rows = ['No subtitles'] + ([self._language_list(mine)] if mine else []) + ['Choose languages']
        while True:
            choice = self.run_fzf(rows, title='Subtitles beside the video?', initial_index=1 if mine else 0,
                                  subtitle='They also work offline · change this question under Downloads in /settings')
            if choice is None:
                return None
            if choice < len(rows) - 1:
                return mine if choice else []
            languages = self._pick_languages(mine)
            if languages:
                return languages

    @staticmethod
    def _language_list(codes):
        names = [language_name(code) for code in codes]
        return ' and '.join([', '.join(names[:-1]), names[-1]] if len(names) > 1 else names)

    def _pick_languages(self, first=()):
        codes = list(dict.fromkeys(list(first) + list(MAIN)))
        chosen = self.run_fzf([language_name(code) for code in codes], title='Subtitle languages', multi=True,
                              subtitle='Tab: select several · Enter: confirm · Esc: back')
        return [codes[index] for index in chosen or ()]

    def _add_beside(self, record, path, languages, stopped=lambda: False):
        def complete(video):
            url = record.get('show_url') or record.get('catalog_url')
            return self._with_details(video, cli.background_catalogue().get_show_details(url) or {})
        video = self._saved_video(record)
        return self._subtitle_finder(asked=True, complete=complete).add_beside(
            video, path, languages, self.subtitle_choices.show(video.page).get('release') or '', stopped)

    def add_download_subtitles(self, job, path, stopped):
        """Called by the download queue, outside the screens. Returns a note for the queue."""
        from .subtitles.player import SubtitleProblem
        if not self._takes_subtitles(job.get('catalog_url')):
            return ''  # Asked for by an earlier version of the app.
        try:
            added, missing = self._add_beside(job, path, job['subtitles'], stopped)
        except SubtitleProblem as exc:
            return str(exc)
        return f'No {self._language_list(missing)} subtitles were found' if missing else (
            f'{self._language_list(added)} subtitles' if added else '')

    def saved_subtitles(self, path, season_num=None, ep_num=None):
        """(mpv options, companion) for a downloaded video. Works offline; never a reason not to play."""
        # Only files named exactly like the video: "Film" must not get the subtitles of "Film 2".
        options = ['--sub-auto=exact']
        if not self._takes_subtitles():
            return ['--sub-auto=no'], None
        try:
            there = dict(sidecar.beside(path))
            if not there or self._subtitles_off():
                return options, None
            video = self._subtitle_video(season_num, ep_num)
            wanted = [self.subtitle_choices.show(video.page).get('language') if video else '',
                      self._preference('subtitle_language'), self._preference('subtitle_second_language')]
            order = [code for code in map(normalize_language, wanted) if code in there] + list(there)
            options += [f"--slang={','.join(dict.fromkeys(order))}"]
            if self._burned() != '':
                from .subtitles.player import RAISED
                options.append(f'--sub-pos={RAISED}')
            if video is None:
                return options, None
            from .subtitles.player import Found, SubtitleLoader
            # The key changes with the text, so a replaced file starts without the old delay.
            key = f"{order[0]}-{hashlib.sha256(there[order[0]].read_bytes()).hexdigest()[:16]}"
            delay = self.subtitle_choices.delay(video.item, key)
            if delay:
                options.append(f'--sub-delay={delay:g}')
            return options, SubtitleLoader.follow(
                Found(str(there[order[0]]), order[0], key, delay),
                lambda key, delay: self.subtitle_choices.save_delay(video.item, key, delay))
        except Exception:
            logger.warning('Subtitles beside the video were left out', exc_info=True)
            return options, None

    async def library_subtitles(self, row):
        """The Subtitles page of one downloaded video."""
        self._restore_media_context(row)
        video, index = self._saved_video(row), 0
        while True:
            there = sidecar.beside(row['path'])
            saved = self.title_ids.get(video.page)
            rows = (['Find subtitles online', 'Use a file on this computer',
                     'Wrong title or episode?' + (f" · {escape(saved['title'])}" if saved else '')]
                    + [f'Delete the {language_name(code)} subtitles' for code, _ in there] + ['Back'])
            choice = self.run_fzf(
                rows, title=f"Subtitles · {escape(row['download_title'])}", initial_index=min(index, len(rows) - 1),
                subtitle='Beside the video: ' + (self._language_list([code for code, _ in there]) if there else 'none'),
                details=self._wrapped('They are saved beside the video and also work offline. ' + PRIVACY))
            if choice is None or choice == len(rows) - 1:
                return
            index = choice
            try:
                if choice == 0:
                    if await self._pick_online(video):
                        file = online.saved_file(self.subtitle_choices.item(video.item).get('file'))
                        self._place(row, online.download(file, self.subtitle_folder), file.language)
                elif choice == 1:
                    path = self.ask_text('Subtitle file')
                    language = path and self.run_fzf([language_name(code) for code in MAIN],
                                                     title='Which language is this file?')
                    if path and language is not None:
                        self._place(row, online.local_copy(path, MAIN[language], self.subtitle_folder), MAIN[language])
                elif choice == 2:
                    if await self._confirm_title(video) and video.series:
                        await self._confirm_episode(video)
                else:
                    there[choice - 3][1].unlink()
            except (OSError, ValueError) as exc:
                self.run_fzf(['Back'], title='This could not be done', subtitle=escape(str(exc)))

    def _place(self, row, subtitle, language):
        old = next((path for code, path in sidecar.beside(row['path']) if code == language), None)
        if old and old.read_bytes() != subtitle.read_bytes() and self.run_fzf(
                ['Replace them', 'Keep the ones I have'], title=f'Replace the {language_name(language)} subtitles?',
                subtitle=escape(old.name)) != 0:
            return
        sidecar.place(subtitle, row['path'], language, replace=True)

    async def series_subtitles(self, name, rows):
        """The same languages for every downloaded episode of a show. Files already there stay."""
        from .subtitles.player import SubtitleProblem
        self._restore_media_context(rows[0])
        page = self._saved_video(rows[0]).page
        languages = self._pick_languages(self._automatic_languages(page))
        if not languages:
            return
        # Unclear titles are asked before the work starts.
        for row in {self._saved_video(row).page: row for row in reversed(rows)}.values():
            self._restore_media_context(row)
            video = self._saved_video(row)
            found = await self._load_with_retry('Looking up the title', self._subtitle_finder(asked=True).identify, video)
            if not found or not (found[0] or await self._confirm_title(video, found[1])):
                return
        added, notes = 0, []
        for number, row in enumerate(rows, 1):
            self.banner()
            try:
                with self._working(f'Finding subtitles · episode {number} of {len(rows)}'):
                    new, missing = await asyncio.to_thread(self._add_beside, row, row['path'], languages)
                added += len(new)
                if missing:
                    notes.append(f"{row['download_title']}: no {self._language_list(missing)} subtitles")
            except SubtitleProblem as exc:
                notes.append(f"{row['download_title']}: {exc}")
            except Exception as exc:
                logger.warning('Subtitle search stopped: %s', exc)
                notes.append(f"{row['download_title']}: stopped, because the subtitles could not be loaded")
                break
        self.run_fzf([escape(note) for note in notes] + ['Back'], title=f'Subtitles · {escape(name)}',
                     initial_index=len(notes), subtitle=f"{added} {'file' if added == 1 else 'files'} added"
                     + (f' · {len(notes)} to look at' if notes else ''))

    # --- Screens ---

    def subtitle_summary(self, season_num=None, ep_num=None):
        video = self._subtitle_video(season_num, ep_num)
        if video is None:
            return 'not available'
        item, show = self.subtitle_choices.item(video.item), self.subtitle_choices.show(video.page)
        file = online.saved_file(item.get('file'))
        if item.get('path'):
            return f"your file {Path(item['path']).name}"
        if item.get('track'):
            return f"{language_name(item.get('language'))}, inside the video"
        if file:
            return f'{language_name(file.language)}, chosen by you'
        if show.get('mode') == 'off':
            return 'off'
        languages = self._automatic_languages(video.page)
        return language_name(languages[0]) if languages else 'only what the video has'

    async def choose_subtitles(self, season_num=None, ep_num=None, episode=None):
        """The Subtitles page of the open film or one episode."""
        video = self._subtitle_video(season_num, ep_num, episode)
        if video is None:
            return
        burned = self._burned()
        own = (['Subtitles that came with this video']
               if self._is_own(video.page) or 'subtitles' in provider_of(video.page).features else [])
        picture = ('This video has Arabic text in the picture. It cannot be removed, so other subtitles are shown above it. '
                   if burned == 'ar' else 'Many videos have Arabic text in the picture, which cannot be removed. '
                   if burned is None else '')
        name = f'{self.current_show_title} · Episode {ep_num}' if video.series else self.current_show_title
        index = 0
        while True:
            saved = self.title_ids.get(video.page)
            choice = self.run_fzf(
                ['Find subtitles online', 'Use a file on this computer', 'Automatic, as in /settings',
                 'Off for this ' + ('show' if video.series else 'film'),
                 'Wrong title or episode?' + (f" · {escape(saved['title'])}" if saved else '')] + own + ['Back'],
                title=f'Subtitles · {escape(name)}', initial_index=index,
                subtitle='Now: ' + escape(self.subtitle_summary(season_num, ep_num)),
                details=self._wrapped(picture + PRIVACY))
            if choice in (None, 5 + len(own)):
                return
            index = choice
            try:
                if choice == 5:
                    if await self._pick_included(video):
                        return
                elif choice == 0:
                    if await self._pick_online(video):
                        return
                elif choice == 1:
                    path = self.ask_text('Subtitle file')
                    if path:
                        online.local_copy(path, '', self.subtitle_folder)
                        self.subtitle_choices.choose_path(video.item, Path(path).expanduser().resolve())
                        return
                elif choice == 2:
                    self.subtitle_choices.automatic(video.page, video.item)
                elif choice == 3:
                    self.subtitle_choices.turn_off(video.page, video.item)
                elif await self._confirm_title(video) and video.series:
                    await self._confirm_episode(video)
            except (OSError, ValueError) as exc:
                self.run_fzf(['Back'], title='These subtitles cannot be used', subtitle=escape(str(exc)))

    async def _pick_included(self, video):
        """A file the uploader added, or one that a computer wrote while listening."""
        if self._is_own(video.page):
            return await self._pick_own(video)
        files = await self._load_with_retry('Looking for subtitles', self._subtitle_finder(asked=True).included, video,
                                            empty_message='This video came without subtitles.')
        return bool(files) and await self._pick_release(video, files, 'Subtitles that came with this video')

    async def _pick_own(self, video):
        """Subtitles inside a file of the user, or beside it."""
        from .providers.folders import subtitles_of
        from .streams import rank_servers

        def look():
            servers = cli.scraper.fetch_episode_servers({'url': video.url})
            path = str(rank_servers(servers, self._preference('stream_quality'))[0]['video_url'])
            return [(path, entry) for entry in subtitles_of(path)]
        found = await self._load_with_retry('Looking inside the video', look,
                                            empty_message='This video has no subtitles inside it or beside it.')
        if not found:
            return False
        choice = self.run_fzf([f"{language_name(entry['language'])} · {escape(entry['name'])}" for _, entry in found],
                              title='Subtitles that came with this video')
        if choice is None:
            return False
        path, entry = found[choice]
        if 'track' in entry:
            self.subtitle_choices.choose_track(video.page, video.item, Path(path).name, entry['track'], entry['language'])
        else:
            online.local_copy(entry['path'], entry['language'], self.subtitle_folder)
            self.subtitle_choices.choose_path(video.item, entry['path'])
        return True

    async def _pick_online(self, video):
        """Language, then release. True once a file was chosen and downloaded."""
        finder = self._subtitle_finder(asked=True)
        found = await self._load_with_retry('Looking up the title', finder.identify, video)
        if not found:
            return False
        imdb = found[0] or await self._confirm_title(video, found[1])
        if not imdb:
            return False
        episode = None
        if video.series:
            # A list, because "no certain answer" is not a failure to retry.
            answer = await self._load_with_retry('Looking up the episode', lambda: [finder.episode(video, imdb)])
            if not answer:
                return False
            episode = answer[0] or await self._confirm_episode(video)
            if not episode:
                return False
        files = await self._load_with_retry('Searching for subtitles', finder.files, video, imdb, episode,
                                            empty_message='Nobody has shared subtitles for this video yet.')
        if not files:
            return False
        counts = Counter(file.language for file in files)
        first = [normalize_language(self.subtitle_choices.show(video.page).get('language')),
                 normalize_language(self._preference('subtitle_language')),
                 normalize_language(self._preference('subtitle_second_language')), 'en', 'ar']
        languages = sorted(counts, key=lambda code: (first.index(code) if code in first else len(first), language_name(code)))
        position = 0
        while True:
            row = self.run_fzf([f'{language_name(code).ljust(14)}[dim]{counts[code]}[/]' for code in languages],
                               title='Subtitle language', initial_index=position,
                               subtitle=(f'S{episode[0]:02d}E{episode[1]:02d} · ' if episode else '')
                               + escape((self.title_ids.get(video.page) or {}).get('title') or video.title))
            if row is None:
                return False
            position = row
            matching = online.rank([file for file in files if file.language == languages[row]], video.quality,
                                   self.subtitle_choices.show(video.page).get('release') or '')
            if await self._pick_release(video, matching):
                return True

    async def _pick_release(self, video, files, title=None):
        index = 0
        while True:
            choice = self.run_fzf(
                [(f'{language_name(file.language)} · ' if title else '') + escape(file.release or f'Subtitle {number}')
                 + ('  [dim]made by a computer, with mistakes[/]' if file.origin == 'automatic' else '') + (f'  [dim]{file.fps:g} fps[/]' if file.fps else '')
                 for number, file in enumerate(files, 1)],
                title=title or f'{language_name(files[0].language)} subtitles', initial_index=index,
                subtitle='Most likely first · if the timing is wrong, try another one' + (
                    f' · video: {escape(video.quality)}' if video.quality else ''))
            if choice is None:
                return False
            index = choice
            try:
                with self._working('Getting the subtitles'):
                    await asyncio.to_thread(online.download, files[choice], self.subtitle_folder)
            except Exception as exc:
                logger.warning('Subtitle download failed: %s', exc)
                self.run_fzf(['Back'], title='This subtitle could not be used', subtitle='Choose another one')
                continue
            self.subtitle_choices.choose_file(video.page, video.item, files[choice])
            return True

    async def _confirm_title(self, video, candidates=None):
        """Let the user say which title this is; returns its IMDb number."""
        finder = self._subtitle_finder()
        query = video
        while True:
            if candidates is None:
                found = await self._load_with_retry(
                    'Looking up the title', lambda: [finder.titles.search(query.title, query.year, query.series)])
                if not found:
                    return None
                match, candidates = found[0]
            rows = candidates[:15]
            choice = self.run_fzf(
                [escape(item.label) for item in rows] + ['Type another name or an IMDb number', 'None of these'],
                title='Which title is this?', subtitle=escape(f"{video.title}{f' · {video.year}' if video.year else ''}"))
            if choice is None or choice == len(rows) + 1:
                return None
            if choice < len(rows):
                self.title_ids.save(video.page, rows[choice])
                return rows[choice].imdb
            text = self.ask_text('Name in English, or an IMDb number like tt1160419')
            if not text:
                continue
            from .identity import IMDB
            number = IMDB.search(text)
            if number:
                meta = await self._load_with_retry('Looking up the title', finder.titles.meta, number[0], video.series,
                                                   empty_message='No title has this number.')
                if not meta:
                    continue
                candidates = [Candidate(number[0], str(meta.get('name') or number[0]))]
            else:
                query, candidates = video._replace(title=text, year=None), None

    async def _confirm_episode(self, video):
        """The site can number seasons differently; the answer is used for the whole season."""
        if whole_number(video.episode) is None:
            self.run_fzf(['Back'], title='Extras have no episode number',
                         subtitle='Use a file on this computer for this one')
            return None
        while True:
            text = self.ask_text(f'Episode {video.episode} is which season and episode on IMDb? For example S04E17')
            if not text:
                return None
            try:
                season, episode = parse_episode_code(text)
            except ValueError as exc:
                self.run_fzf(['Try again'], title=escape(str(exc)))
                continue
            self.title_ids.correct_episodes(video.page, video.season, video.part, video.episode, season, episode)
            return season, episode


from . import cli  # noqa: E402  (last, because cli imports the class above)
