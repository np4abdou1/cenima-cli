"""Adding downloads, the queue and the live progress view."""
import re
import sqlite3
import textwrap
from pathlib import Path

from rich.cells import cell_len, set_cell_size
from rich.markup import escape

from .formatting import format_size
from .models import canonical_content_url
from .picker import PickerAction
from .streams import quality_label


def download_engine_labels(manager_keys):
    labels = {
        'builtin': 'Built-in downloader (recommended)',
        'aria2c': 'aria2c for direct files',
        'idm': 'Internet Download Manager',
    }
    return [labels.get(key, key) for key in manager_keys]


class DownloadScreens:
    """Mixed into CinemaCLI."""

    async def download_episode_batch(self, episodes, season):
        """Let the user choose episodes without assuming the whole season."""
        badge = self._download_badges()
        formatted = [self._format_episode_label(episode) + badge(episode) for episode in episodes]
        chosen = self.run_fzf(
            formatted,
            prompt="Episodes ❯ ",
            title="Batch download episodes",
            subtitle="Tab: select · a: select all · Enter: download · Esc: back",
            multi=True,
            shortcuts={'a': 'toggle-all'},
        )
        if not chosen:
            return
        quality = quality_label(self._preference('download_quality'))
        decision = 1 if self._preference('ask_download_quality') else self.run_fzf(
            [f"Download · {quality}", "Choose another quality", "Back"],
            title=f"{len(chosen)} {'episode' if len(chosen) == 1 else 'episodes'} selected")
        if decision in (0, 1):
            await self.download_items([episodes[index] for index in chosen], season,
                                      **({'pick_quality': True} if decision == 1 else {}))

    async def download_items(self, items, season=None, pick_quality=False):
        quality = None
        if items and (pick_quality or self._preference('ask_download_quality')):
            servers = await self._load_with_retry(
                "Loading servers", cli.scraper.fetch_episode_servers, items[0],
                empty_message="No download servers are listed for this title.")
            quality = servers and await self._choose_quality(
                servers, "Download quality", self._preference('download_quality'),
                note=f"Sizes are for the first of {len(items)} episodes. The nearest lower quality "
                     "is used where this one is missing" if len(items) > 1 else None)
            if not quality:
                return
        await self._queue_download_entries([(item, season) for item in items], quality)

    async def _queue_download_entries(self, entries, quality=None):
        from .download import check_download_tools, media_title
        from .managers import detected_managers
        if not entries:
            return
        try:
            check_download_tools()
        except RuntimeError as exc:
            self.run_fzf(["Back"], title="Download tools required", subtitle=str(exc))
            return

        managers = list(detected_managers())
        manager = managers[0]
        if len(managers) > 1:
            choice = self.run_fzf(download_engine_labels(managers), title='Download engine')
            if choice is None:
                return
            manager = managers[choice]
        languages = self.pick_download_subtitles()
        if languages is None:
            return
        records = []
        for item, season in entries:
            ep_num = self._normalize_episode_number(item.get('episode_number') or item.get('display_number')) if season else None
            records.append({
                'catalog_url': item['url'],
                'show_url': getattr(self, 'current_show_url', None) or item.get('url'),
                'show_title': self.current_show_title,
                'download_title': media_title(
                    self.current_show_title,
                    (season or {}).get('season_number'),
                    ep_num,
                    (season or {}).get('season_part'),
                ),
                'content_type': 'series' if season else 'movie',
                'season_number': (season or {}).get('season_number'),
                'season_part': (season or {}).get('season_part'),
                'season_label': (season or {}).get('display_label'),
                'episode_number': ep_num,
                'episode_title': item.get('title') if season else None,
                'manager': manager,
                'subtitles': languages,
            })
            if languages:
                records[-1]['subtitle_video'] = self._download_details(records[-1], item)
        self._request_downloads(records, quality)

    def _request_downloads(self, records, quality=None):
        """Queue records with current preferences and report what really happened."""
        directory = Path(self._preference('download_dir')).expanduser()
        chosen, speed = quality, self._preference('download_speed')
        quality = quality or self._preference('download_quality')
        totals = {'queued': 0, 'active': 0, 'available': 0}
        for record in records:
            _, outcome = self.media_store.request({**record, 'quality': quality, 'speed': speed}, directory)
            totals[outcome] += 1
        parts = [text for text in (
            f"{totals['queued']} added" if totals['queued'] else '',
            f"{totals['active']} already in the queue" if totals['active'] else '',
            f"{totals['available']} already in your library" if totals['available'] else '',
        ) if text]
        if not totals['queued'] and not totals['active']:
            self.run_fzf(['Back'], title='Already downloaded', subtitle=' · '.join(parts) + (
                             ' · to replace it in another quality, delete the file there first' if chosen else
                             ' · add subtitles in /library (o)' if any(record.get('subtitles') for record in records) else
                             ' · /library'))
            return
        self.download_worker.start()
        parts.append(self._worker_error(wait=True) or '/downloads shows live progress')
        choice = self.run_fzf(
            ['Keep browsing', 'Open Downloads'],
            title='Queued in background' if totals['queued'] else 'Already in the queue',
            subtitle=' · '.join(parts),
        )
        if choice == 1:
            self.show_live_downloads()

    def _worker_error(self, wait=False):
        worker = getattr(self, '_download_worker', None)
        error = worker.startup_error() if worker is not None and wait else getattr(worker, 'error', '')
        if not isinstance(error, str) or not error:
            return ''
        if 'another session' in error:
            return 'Another cenima-cli window is running the queue and will download these'
        return error

    async def run_download_queue(self, retry_failed=False):
        self.download_worker.start(retry_failed=retry_failed)

    def _download_badges(self):
        """Mark catalog episodes that are already downloaded or waiting in the queue."""
        try:
            known = self.media_store.library_status()
        except (OSError, sqlite3.Error):
            known = {}
        labels = {'available': ' [green]✓ Downloaded[/]', 'active': ' [cyan]In queue[/]'}
        return lambda episode: labels.get(known.get(canonical_content_url(str(episode.get('url') or ''))), '')

    async def show_download_queue(self):
        # A closed or crashed session can leave jobs marked as active.
        self.download_worker.release_interrupted()
        while True:
            counts = self.media_store.counts()
            active, waiting = counts.get('running', 0), counts.get('pending', 0)
            failed = counts.get('failed', 0) + counts.get('cancelled', 0)
            finished = counts.get('completed', 0) + counts.get('cancelled', 0) + counts.get('delegated', 0)
            running = self.download_worker.is_running()
            choice = self.run_fzf(
                [
                    f'Open live downloads ({active} active · {waiting} waiting)',
                    'Queue is running' if running else f'Start/resume queue ({active + waiting})',
                    f'Retry failed/cancelled ({failed})',
                    f'Clear finished from this list ({finished})',
                    'Clean up leftover download data',
                    'Back',
                ],
                title='Downloads',
                subtitle=self._worker_error(), header='Enter: open · r: retry failed · Esc: back',
                shortcuts={'r': 2},
            )
            if choice in (None, 5):
                return
            if choice == 0:
                self.show_live_downloads()
            elif choice == 1 and not running:
                if active + waiting:
                    self.download_worker.start()
                    self._worker_error(wait=True)
                    self.show_live_downloads()
                else:
                    self.run_fzf(['Back'], title='Nothing is waiting to download')
            elif choice == 2:
                if failed:
                    self.download_worker.retry()
                    self.show_live_downloads()
                else:
                    self.run_fzf(['Back'], title='No failed downloads')
            elif choice == 3 and finished:
                removed = self.media_store.clear_finished()
                self.run_fzf(['Back'], title=f'{removed} entries cleared',
                             subtitle='Your files and library are unchanged.')
            elif choice == 4:
                self._clean_leftovers()

    def _clean_leftovers(self):
        from .storage import leftover_files, remove_leftovers
        with cli.CONSOLE.status('Looking for leftover download data…'):
            files = leftover_files(self.media_store, self.config.download_dir)
            size = sum(path.stat().st_size for path in files if path.exists())
        if not files:
            self.run_fzf(['Back'], title='Nothing to clean up')
            return
        if self.run_fzf(
            ['Keep', f'Delete leftovers ({format_size(size)})'],
            title='Clean up leftover download data?',
            subtitle='Only fragments of finished downloads. Videos, unfinished downloads and recovered copies are kept.',
        ) == 1:
            self.run_fzf(['Back'], title=f'{format_size(remove_leftovers(files))} freed')

    def _retry_download(self, identity):
        latest = next((job for job in self.media_store.jobs() if job['id'] == identity), None)
        if latest and latest['status'] in ('failed', 'cancelled'):
            return self.download_worker.retry(identity)
        return False

    def _cancel_download(self, identity):
        if self.download_worker.cancel(identity) is False:
            self.run_fzf(['Back'], title='This download could not be cancelled here',
                         subtitle='It has finished, or another cenima-cli window is running it.')

    def show_live_downloads(self):
        while True:
            jobs = self.media_store.jobs()
            if not jobs:
                self.run_fzf(['Back'], title='No queued downloads')
                return
            selected = cli.RichPicker(cli.CONSOLE, self.theme).pick(
                jobs,
                format_func=self._download_row,
                title='Live downloads',
                details=self._key_lines(['Enter: actions', 'r: retry', 'c: cancel', 'x: remove', 'Esc: back']) + [' '],
                header=self._download_row,
                initial_index=next((i for i, job in enumerate(jobs)
                                    if job['status'] == 'running'),
                                   next((i for i, job in enumerate(jobs)
                                         if job['status'] == 'pending'), 0)),
                shortcuts={'r': 'retry', 'c': 'cancel', 'x': 'remove', 'q': 'back'},
                refresh_items=self.media_store.jobs,
                item_key=lambda job: job['id'],
            )
            if selected is None:
                return
            shortcut = selected.action if isinstance(selected, PickerAction) else None
            if shortcut == 'back':
                return
            if shortcut:
                selected = selected.item
                if selected is None:
                    continue
            elif isinstance(selected, int):
                selected = jobs[selected]
            latest = next((job for job in self.media_store.jobs() if job['id'] == selected['id']), None)
            if latest is None:
                continue
            status = latest['status']
            retryable = status in ('failed', 'cancelled')
            cancellable = status in ('pending', 'running')
            if shortcut:
                if shortcut == 'retry':
                    self._retry_download(latest['id'])
                elif shortcut == 'cancel' and cancellable:
                    self._cancel_download(latest['id'])
                elif shortcut == 'remove' and status != 'running':
                    self.media_store.remove_job(latest['id'])
                continue
            actions = (
                ['Retry item'] + (['View error'] if latest['error'] else []) if retryable
                else ['Cancel item'] if cancellable
                else ['Download here instead'] if status == 'delegated'
                else []
            )
            if status != 'running':
                actions.append('Remove from this list')
            actions.append('Back')
            detail = latest['error'] or latest.get('progress') or status
            decision = self.run_fzf(
                actions,
                title=escape(latest['download_title']),
                subtitle=detail[:200],
                shortcuts={'r': 0} if retryable else None,
            )
            action = actions[decision] if decision is not None else 'Back'
            if action == 'Retry item':
                self._retry_download(latest['id'])
            elif action == 'Cancel item':
                self._cancel_download(latest['id'])
            elif action == 'Download here instead':
                self.media_store.request({**latest, 'manager': 'builtin'}, latest['directory'])
                self.download_worker.start()
            elif action == 'Remove from this list':
                self.media_store.remove_job(latest['id'])
            elif action == 'View error':
                lines = [
                    part
                    for line in latest['error'].splitlines()
                    for part in textwrap.wrap(line, width=max(20, cli.CONSOLE.width - 8))
                ]
                result = self.run_fzf(
                    lines or ['No diagnostics'],
                    title='Transfer failure',
                    header='r: retry · Esc: back',
                    shortcuts={'r': 'retry'},
                )
                if isinstance(result, PickerAction):
                    self._retry_download(latest['id'])

    @staticmethod
    def _download_row(job=None):
        """Fixed cell-width columns; no job renders the matching column header."""
        # Panel borders/padding, selection marker and optional scrollbar.
        width = max(1, cli.CONSOLE.width - 8)
        title_width = max(1, min(40, width // 3))
        show_bar = width >= 82
        bar_width = 10 if width >= 92 else 6
        progress_width = bar_width + 9 if show_bar else 6
        status_width = 9
        detail_width = max(0, width - title_width - status_width - progress_width - 6)
        if job is None:
            columns = [set_cell_size('Title', title_width),
                       set_cell_size('Status', status_width),
                       set_cell_size('Progress', progress_width)]
            if detail_width >= 8:
                columns.append(set_cell_size('Speed / ETA / Detail', detail_width))
            return escape(set_cell_size('  '.join(columns), width))
        progress = str(job.get('progress') or '')
        match = re.search(r'(\d+(?:\.\d+)?)%', progress)
        percentage = min(100, max(0, float(match[1]))) if match else None
        if job['status'] == 'completed':
            percentage = 100
        amount = f'{percentage:5.1f}%' if percentage is not None else '     —'
        if show_bar:
            filled = int(percentage / 100 * bar_width) if percentage is not None else 0
            amount = '[' + '#' * filled + '-' * (bar_width - filled) + '] ' + amount
        status = {'pending': 'Queued', 'running': 'Active', 'delegated': 'In IDM'}.get(job['status'], job['status'].title())
        title = ''.join(ch if ch.isprintable() else ' ' for ch in str(job['download_title']))
        if cell_len(title) > title_width:
            title = set_cell_size(title, title_width - 1) + '…'
        detail = re.sub(r'^\s*\d+(?:\.\d+)?%\s*(?:[·|]\s*)?', '', progress).strip()
        if job['status'] == 'completed':
            # What follows is a note, for example about subtitles.
            detail = detail if detail.startswith(('Already present', 'Complete')) else 'Complete'
        elif job['status'] == 'pending' and not detail:
            detail = 'Waiting'
        detail = ''.join(ch if ch.isprintable() else ' ' for ch in detail)
        columns = [set_cell_size(title, title_width), set_cell_size(status, status_width), amount]
        if detail_width >= 8:
            columns.append(set_cell_size(detail, detail_width))
        return escape(set_cell_size('  '.join(columns), width))


from . import cli  # noqa: E402  (last, because cli imports the class above)
