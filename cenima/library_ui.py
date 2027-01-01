"""The offline library and the media folder."""
import time

from rich.markup import escape

from .formatting import format_size, parse_number
from .models import PlaybackOutcome, WatchStatus, content_identity
from .picker import PickerAction


class LibraryScreens:
    """Mixed into CinemaCLI."""

    async def show_library(self):
        index = 0
        while True:
            rows = self.media_store.media()
            if not rows:
                self.run_fzf(
                    ['Back'],
                    title='Your library is empty',
                    subtitle='Completed downloads appear here automatically.',
                )
                return
            entries = self._library_entries(rows)
            deleted = [row['id'] for row in rows if row.get('state') == 'missing']
            if deleted:
                entries.append({'forget': deleted})
            watched = self._watched_lookup()
            ready = [row for row in rows if row['available']]
            selected = self.run_fzf_objects(
                entries,
                lambda entry: self._library_entry_label(entry, watched),
                prompt="Library ❯ ",
                title='Library',
                subtitle=f"{len(ready)} ready to play · {format_size(sum(row.get('bytes') or 0 for row in ready))}",
                header='Enter: open · o: options · Esc: back',
                initial_index=min(index, len(entries) - 1),
                shortcuts={'o': 'options'},
            )
            options = isinstance(selected, PickerAction)
            if options:
                selected = selected.item
            if selected is None:
                if options:
                    continue
                return
            index = entries.index(selected) if selected in entries else 0
            if 'forget' in selected:
                self._forget_library_entries(selected['forget'])
            elif 'episodes' in selected:
                if options:
                    await self._show_series_options(selected)
                else:
                    await self._show_library_series(selected['key'])
            elif options or not selected['available']:
                await self._show_library_options(selected)
            else:
                self._play_library_item(selected)

    async def _show_library_series(self, key):
        index = None
        while True:
            show = next((entry for entry in self._library_entries(self.media_store.media())
                         if entry.get('key') == key), None)
            if show is None:
                return
            episodes, watched = show['episodes'], self._watched_lookup()
            if index is None:
                # Open on the first episode that is ready and not finished.
                index = next((i for i, row in enumerate(episodes) if row['available'] and not (
                    watched(row) and watched(row).status == WatchStatus.COMPLETED)), 0)

            selected = self.run_fzf_objects(
                episodes,
                lambda row: self._library_label(row, watched),
                prompt="Episode ❯ ",
                title=escape(show['group']),
                subtitle=f"{sum(row['available'] for row in episodes)}/{len(episodes)} episodes ready",
                header='Enter: play · o: options · Esc: back',
                initial_index=min(index, len(episodes) - 1),
                shortcuts={'o': 'options'},
            )
            options = isinstance(selected, PickerAction)
            if options:
                selected = selected.item
            if selected is None:
                if options:
                    continue
                return
            index = episodes.index(selected)
            if options or not selected['available']:
                await self._show_library_options(selected)
            else:
                last = self._play_library_item(selected, episodes)
                index = episodes.index(last)

    def _play_library_item(self, row, episodes=()):
        """Play one file and offer the next downloaded episode; return the last one played."""
        while True:
            self._restore_media_context(row)
            result = self.play_video(
                row['path'],
                local_file=True,
                title=row['download_title'],
                season_num=row.get('season_number'),
                ep_num=row.get('episode_number'),
                ep_title=row.get('episode_title'),
                content_type=row.get('content_type') or 'movie',
            )
            if result == PlaybackOutcome.FAILED:
                self.run_fzf(['Back'], title='Playback failed', subtitle='mpv could not play this file.')
                return row
            position = next((i for i, item in enumerate(episodes) if item is row), None)
            following = (None if position is None else
                         next((item for item in episodes[position + 1:] if item['available']), None))
            if result != PlaybackOutcome.FINISHED or following is None:
                return row
            if not self._autoplay() and self.run_fzf([f"Play next · {escape(following['download_title'])}", 'Back to library'],
                                                     title='Playback finished') != 0:
                return row
            row = following

    async def _show_library_options(self, row):
        from .storage import show_in_folder
        from .subtitles.sidecar import beside
        actions = (['Play'] + (['Subtitles'] if self._takes_subtitles(row.get('catalog_url') or row.get('show_url')) else [])
                   + ['Show in folder', 'Delete file from disk'] if row['available']
                   else ['Download again'])
        # A disconnected drive can come back, so forgetting it needs the explicit action below.
        actions += ['Remove from library (keep file)' if row.get('state') != 'missing' else 'Remove from library', 'Back']
        hints = {'missing': 'The file was deleted or moved.',
                 'changed': 'The file differs from the verified download. Downloading again keeps the changed copy aside.',
                 'offline': f"Connect the drive that contains {row.get('directory')}, or download again."}
        choice = self.run_fzf(actions, title=escape(row['download_title']),
                              subtitle=hints.get(row.get('state'), str(row.get('path'))))
        action = actions[choice] if isinstance(choice, int) else 'Back'
        try:
            if action == 'Play':
                self._play_library_item(row)
            elif action == 'Subtitles':
                await self.library_subtitles(row)
            elif action == 'Show in folder':
                show_in_folder(row['path'])
            elif action == 'Download again':
                self._download_again([row])
            elif action == 'Delete file from disk':
                if self.run_fzf(['Keep file', f"Delete permanently ({format_size(row.get('bytes'))})"],
                                title=f"Delete {escape(row['download_title'])}?",
                                subtitle=('Its subtitle files are deleted too. ' if beside(row['path']) else '')
                                + 'This cannot be undone.') == 1:
                    self.media_store.delete_media(row['id'])
            elif action.startswith('Remove from library'):
                self.media_store.forget_media([row['id']])
        except (OSError, ValueError) as exc:
            self.run_fzf(['Back'], title='Action could not complete', subtitle=str(exc))

    async def _show_series_options(self, show):
        absent = [row for row in show['episodes'] if not row['available']]
        deleted = [row['id'] for row in absent if row.get('state') == 'missing']
        ready = [row for row in show['episodes'] if row['available']]
        actions = (['Open episodes'] + (['Find subtitles for all episodes'] if ready and self._takes_subtitles(ready[0].get('catalog_url')) else [])
                   + ([f'Download {len(absent)} unavailable episodes again'] if absent else [])
                   + ([f'Remove {len(deleted)} entries whose files were deleted'] if deleted else [])
                   + ['Back'])
        choice = self.run_fzf(actions, title=escape(show['group']))
        action = actions[choice] if isinstance(choice, int) else 'Back'
        if action == 'Open episodes':
            await self._show_library_series(show['key'])
        elif action.startswith('Find subtitles'):
            await self.series_subtitles(show['group'], ready)
        elif action.startswith('Download'):
            self._download_again(absent)
        elif action.startswith('Remove'):
            self._forget_library_entries(deleted)

    def _forget_library_entries(self, identities):
        if self.run_fzf(['Remove from library', 'Keep them'],
                        title=f'Remove {len(identities)} entries?',
                        subtitle='Their files are already gone. Watch history is kept.') == 0:
            self.media_store.forget_media(identities)

    def _download_again(self, rows):
        from .download import check_download_tools
        try:
            check_download_tools()
        except RuntimeError as exc:
            self.run_fzf(['Back'], title='Download tools required', subtitle=str(exc))
            return
        self._request_downloads([
            {**row, 'manager': 'builtin' if row.get('manager') == 'idm' else row.get('manager')} for row in rows])

    @staticmethod
    def _library_entries(rows):
        """Movies stay single rows; episodes are grouped by show. Playable items come first."""
        entries, shows = [], {}
        for row in rows:
            if row.get('episode_number') is None:
                entries.append(row)
                continue
            key = str(row.get('show_title') or row['download_title']).casefold()
            if key not in shows:
                shows[key] = {'group': row.get('show_title') or row['download_title'], 'key': key, 'episodes': []}
                entries.append(shows[key])
            shows[key]['episodes'].append(row)
        for show in shows.values():
            show['episodes'].sort(key=lambda row: (
                parse_number(row.get('season_number')), str(row.get('season_part') or ''),
                parse_number(row.get('episode_number')), str(row.get('episode_number'))))

        def playable(entry):
            return any(row['available'] for row in entry.get('episodes', [entry]))
        # The store lists newest first, and sorting is stable.
        return sorted(entries, key=lambda entry: not playable(entry))

    def _watched_lookup(self):
        history = getattr(self, 'history', None)
        progress = {item.content_id: item for item in history.get_recent_history(limit=100000)} if history else {}

        def find(row):
            return progress.get(content_identity(
                row.get('show_url') or row.get('catalog_url'), row.get('season_number'),
                row.get('episode_number'), row.get('season_part'), row.get('content_type') or 'movie'))
        return find

    @staticmethod
    def _library_state(row):
        return {'missing': '[red]✗ File deleted[/]', 'changed': '[yellow]File changed[/]',
                'offline': '[yellow]Drive or folder not connected[/]'}.get(row.get('state'), '[red]✗ Unavailable[/]')

    def _library_label(self, row, watched, title=None):
        title = escape(title or row['download_title'])
        if not row['available']:
            return f"{title} · {self._library_state(row)}"
        details = [format_size(row.get('bytes'))]
        quality = row.get('quality')
        if quality and quality != 'best':
            details.append(str(quality))
        if row.get('updated'):
            details.append(time.strftime('%Y-%m-%d', time.localtime(row['updated'])))
        progress = watched(row)
        if progress and (progress.status == WatchStatus.COMPLETED or progress.progress_pct >= 85):
            details.append('[green]Watched[/]')
        elif progress and progress.status == WatchStatus.IN_PROGRESS:
            details.append(f'[yellow]{int(progress.progress_pct)}%[/]')
        return f"{title} · " + ' · '.join(details)

    def _library_entry_label(self, entry, watched):
        if 'forget' in entry:
            return f"Remove {len(entry['forget'])} entries whose files were deleted"
        if 'episodes' not in entry:
            return self._library_label(entry, watched)
        ready = [row for row in entry['episodes'] if row['available']]
        total = len(entry['episodes'])
        text = f"{escape(entry['group'])} · {len(ready)}/{total} episodes"
        return text + (f" · {format_size(sum(row.get('bytes') or 0 for row in ready))}" if ready
                       else ' · [red]✗ No files available[/]')

    def set_download_folder(self, value, imports=()):
        from .storage import media_folder, consolidate
        target = media_folder(value)
        resume = hasattr(self, '_download_worker') and self._download_worker.is_running()
        if resume:
            self._download_worker.shutdown()
            if self._download_worker.is_running():
                raise RuntimeError('Downloads are still stopping. Try changing the folder again in a moment.')
        try:
            return self._move_media_folder(target, imports, consolidate)
        finally:
            # Whether or not the move worked, interrupted downloads carry on.
            if resume:
                self._download_worker.start()

    def _move_media_folder(self, target, imports, consolidate):
        with self.media_store.worker_lock():
            previous = self.config.download_dir
            self.config.download_dir = str(target)
            if not self.config.save():
                self.config.download_dir = previous
                raise OSError('Could not save the media folder setting.')
            try:
                result = consolidate(self.media_store, target, imports)
            except BaseException:
                self.config.download_dir = previous
                self.config.save()
                raise
        return result
