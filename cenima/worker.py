"""A dedicated asyncio thread keeps transfers alive while the TUI reads keys."""
import asyncio
import logging
import threading
import time
from .download import download_catalog_item, redact_reason

logger = logging.getLogger(__name__)


class DownloadWorker:
    def __init__(self, store, scraper_factory, notifications_enabled=False, notify=None,
                 max_concurrent=1, keep_partials=False, subtitles=None):
        """``subtitles(job, path, stopped)`` adds subtitles to a finished video and returns a note or ''."""
        self.store, self.scraper_factory = store, scraper_factory
        self.notifications_enabled = notifications_enabled
        self.notify = notify
        self.keep_partials = keep_partials
        self.subtitles = subtitles
        self.max_concurrent = max(1, min(3, int(max_concurrent)))
        self._batch = {'completed': 0, 'failed': 0}
        self.thread = None
        self.loop = None
        self.active = {}
        self.stopping = threading.Event()
        self.settled = threading.Event()
        self.cancelled = set()
        self._cancel_sent = set()
        self.error = ''
        self._lock = threading.Lock()

    def start(self, retry_failed=False):
        with self._lock:
            if retry_failed:
                self.store.retry()
            if self.is_running():
                return
            self.stopping.clear()
            self.settled.clear()
            self.error = ''
            self.thread = threading.Thread(target=self._main, daemon=True, name='cenima-downloads')
            self.thread.start()

    def is_running(self):
        return bool(self.thread and self.thread.is_alive())

    def startup_error(self, timeout=2):
        """Wait briefly until the queue is owned, or say why this session cannot run it."""
        self.settled.wait(timeout)
        return self.error

    def retry(self, identity=None):
        """Atomically requeue failed work and ensure a worker is available."""
        changed = self.store.retry(identity)
        if not changed:
            return False
        if identity is None:
            self.cancelled.clear()
        else:
            self.cancelled.discard(identity)
        self.start()
        return True

    def _main(self):
        try:
            asyncio.run(self._run())
        except Exception as exc:
            self.error = redact_reason(str(exc))
        finally:
            self.loop = None
            self.settled.set()

    async def _run(self):
        self.loop = asyncio.get_running_loop()
        with self.store.worker_lock():
            self.store.recover()
            self.settled.set()
            try:
                while not self.stopping.is_set():
                    limit = max(1, min(3, int(self.max_concurrent)))
                    while len(self.active) < limit and not self.stopping.is_set():
                        job = self.store.next_pending()
                        # A finished video whose subtitles are still being added keeps its place.
                        if job is None or job['id'] in self.active or not self.store.claim(job['id']):
                            break
                        self.active[job['id']] = asyncio.create_task(self._process(job))
                        # A cancel request can arrive between the claim and the task.
                        if job['id'] in self.cancelled:
                            self._cancel_once(job['id'])

                    if self.active:
                        await asyncio.wait(tuple(self.active.values()), timeout=0.2,
                                           return_when=asyncio.FIRST_COMPLETED)
                        for identity, task in tuple(self.active.items()):
                            if task.done():
                                self._settle(identity)
                        continue

                    self._announce_batch()
                    # Remain available for jobs added while browsing; no network work.
                    await asyncio.sleep(0.2)
            finally:
                tasks = tuple(self.active.values())
                for identity in tuple(self.active):
                    self._cancel_once(identity)
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                for identity in tuple(self.active):
                    self._settle(identity)

    def _cancel_once(self, identity):
        """A second cancel would interrupt the cleanup that stops the downloader process."""
        task = self.active.get(identity)
        if task is not None and identity not in self._cancel_sent:
            self._cancel_sent.add(identity)
            task.cancel()

    def _settle(self, identity):
        """A task cancelled before its first step cannot record its own outcome."""
        self.active.pop(identity, None)
        self.cancelled.discard(identity)
        self._cancel_sent.discard(identity)
        if self.stopping.is_set():
            self.store.settle(identity, 'pending', 'Paused on exit')
        else:
            self.store.settle(identity, 'cancelled', 'Cancelled; partial files retained')

    def _announce_batch(self):
        """Report only what finished since the queue was last idle."""
        batch, self._batch = self._batch, {'completed': 0, 'failed': 0}
        if any(batch.values()) and self.notifications_enabled and self.notify:
            try:
                self.notify('Cinema CLI downloads', f"{batch['completed']} completed · {batch['failed']} failed")
            except OSError:
                pass

    async def _process(self, job):
        last = [0.0]

        def update(message):
            # Rapid percentage updates are limited; every stage change is shown.
            stage = message.startswith('100%') or '%' not in message
            if stage or time.monotonic() - last[0] >= 0.5:
                self.store.progress(job['id'], message)
                last[0] = 0.0 if stage else time.monotonic()

        try:
            # A scraper per active job avoids sharing mutable HTTP sessions
            # between concurrent transfers.
            update('Finding servers')
            scraper = await asyncio.to_thread(self.scraper_factory)
            result = await download_catalog_item(
                scraper,
                {'url': job['catalog_url'], 'provider': job.get('provider'), 'manager': job.get('manager') or 'builtin',
                 'quality': job.get('quality') or 'best',
                 'speed': job.get('speed') or 'unlimited',
                 'recover_existing': bool(job.get('recover')),
                 'keep_partials': self.keep_partials},
                job['directory'], job['download_title'], update,
            )
            if result.path is None:
                self.store.status(job['id'], 'delegated')
                self.store.progress(job['id'], 'Handed to IDM; completion is managed externally'
                                    + (' · without subtitles' if job.get('subtitles') else ''))
            else:
                self.store.complete(job, result.path, (result.integrity or {}).get('quality'))
                done = '100% · Already present' if result.skipped else '100% · Complete'
                self.store.progress(job['id'], done)
                self._batch['completed'] += 1
                await self._add_subtitles(job, result.path, done)
        except asyncio.CancelledError:
            stopping = self.stopping.is_set()
            self.store.settle(job['id'], 'pending' if stopping else 'cancelled',
                              'Paused on exit' if stopping else 'Cancelled; partial files retained')
            raise
        except Exception as exc:
            self.store.status(job['id'], 'failed', redact_reason(str(exc)))
            self.store.progress(job['id'], 'Failed · press Enter for details or r to retry')
            self._batch['failed'] += 1

    async def _add_subtitles(self, job, path, done):
        """The video is already in the library, so a problem here is only a note."""
        if self.subtitles is None or not job.get('subtitles'):
            return
        note = 'Subtitles were not added'
        try:
            self.store.progress(job['id'], done + ' · Adding subtitles')
            note = await asyncio.to_thread(self.subtitles, job, path, self.stopping.is_set)
        except Exception as exc:
            logger.warning('Subtitles were not added: %s', redact_reason(str(exc)))
        finally:
            self.store.progress(job['id'], done + (f' · {note}' if note else ''))

    def cancel(self, identity):
        """Cancel active, queued or interrupted work; False if another session runs it."""
        self.cancelled.add(identity)
        loop = self.loop
        if identity in self.active and loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel_once, identity)
                return True
            except RuntimeError:
                pass  # The queue finished between the two checks.
        if not self.is_running():
            self.release_interrupted()
        if self.store.cancel_pending(identity):
            self.cancelled.discard(identity)
            return True
        # Claimed a moment ago: the queue loop sees the request before it transfers.
        if self.is_running():
            return True
        self.cancelled.discard(identity)
        return False

    def release_interrupted(self):
        """Requeue jobs still marked active by a session that no longer exists."""
        if self.is_running():
            return
        try:
            with self.store.worker_lock():
                self.store.recover()
        except RuntimeError:
            pass

    def shutdown(self):
        # The queue loop notices within 0.2 seconds and stops its own transfers.
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=15)
