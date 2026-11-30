"""A dedicated asyncio thread keeps transfers alive while the TUI reads keys."""
import asyncio
import threading
import time
from .download import download_catalog_item, redact_reason


class DownloadWorker:
    def __init__(self, store, scraper_factory, notifications_enabled=False, notify=None,
                 max_concurrent=1):
        self.store, self.scraper_factory = store, scraper_factory
        self.notifications_enabled = notifications_enabled
        self.notify = notify
        self.max_concurrent = max(1, min(3, int(max_concurrent)))
        self._batch_processed = False
        self._batch_notified = False
        self.thread = None
        self.loop = None
        self.active = {}
        self.stopping = threading.Event()
        self.cancelled = set()
        self.error = ''
        self._lock = threading.Lock()

    def start(self, retry_failed=False):
        with self._lock:
            if retry_failed:
                self.store.retry()
            if self.thread and self.thread.is_alive():
                return
            self.stopping.clear()
            self.error = ''
            self.thread = threading.Thread(target=self._main, daemon=True, name='cenima-downloads')
            self.thread.start()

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

    async def _run(self):
        self.loop = asyncio.get_running_loop()
        with self.store.worker_lock():
            self.store.recover()
            try:
                while not self.stopping.is_set():
                    limit = max(1, min(3, int(self.max_concurrent)))
                    while len(self.active) < limit and not self.stopping.is_set():
                        job = next((j for j in self.store.jobs() if j['status'] == 'pending'), None)
                        if job is None or not self.store.claim(job['id']):
                            break
                        self.active[job['id']] = asyncio.create_task(self._process(job))

                    if self.active:
                        done, _ = await asyncio.wait(
                            tuple(self.active.values()), timeout=0.2,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in done:
                            identity = next((key for key, value in self.active.items() if value is task), None)
                            if identity is not None:
                                self.active.pop(identity, None)
                        continue

                    if self._batch_processed and not self._batch_notified:
                        jobs = self.store.jobs()
                        completed = sum(j['status'] == 'completed' for j in jobs)
                        failed = sum(j['status'] == 'failed' for j in jobs)
                        if self.notifications_enabled and self.notify:
                            if completed or failed:
                                self.notify('Cinema CLI downloads', f'{completed} completed · {failed} failed')
                        self._batch_notified = True
                        self._batch_processed = False
                    # Remain available for jobs added while browsing; no network work.
                    await asyncio.sleep(0.2)
            finally:
                tasks = tuple(self.active.values())
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                self.active.clear()
        self.loop = None

    async def _process(self, job):
        last = [0.0]

        def update(message):
            if time.monotonic() - last[0] >= 0.5:
                self.store.progress(job['id'], message)
                last[0] = time.monotonic()

        try:
            # A scraper per active job avoids sharing mutable HTTP sessions
            # between concurrent transfers.
            scraper = await asyncio.to_thread(self.scraper_factory)
            result = await download_catalog_item(
                scraper,
                {'url': job['catalog_url'], 'manager': job.get('manager') or 'builtin',
                 'quality': job.get('quality') or 'best',
                 'speed': job.get('speed') or 'unlimited',
                 'recover_existing': job.get('progress') == 'Queued for retry'},
                job['directory'], job['download_title'], update,
            )
            if result.path is None:
                self.store.status(job['id'], 'delegated')
                self.store.progress(job['id'], 'Handed to IDM; completion is managed externally')
            else:
                self.store.complete(job, result.path)
                self.store.progress(job['id'], '100% · Already present' if result.skipped else '100% · Complete')
        except asyncio.CancelledError:
            self.store.status(job['id'], 'pending' if self.stopping.is_set() else 'cancelled')
            self.store.progress(job['id'], 'Paused on exit' if self.stopping.is_set() else 'Cancelled; partial files retained')
            raise
        except Exception as exc:
            self.store.status(job['id'], 'failed', redact_reason(str(exc)))
            self.store.progress(job['id'], 'Failed · press Enter to view details or r to retry')
        finally:
            self._batch_processed = True
            self._batch_notified = False
            self.cancelled.discard(job['id'])

    def cancel(self, identity):
        task = self.active.get(identity)
        if task is not None:
            self.cancelled.add(identity)
            if self.loop:
                self.loop.call_soon_threadsafe(task.cancel)
        else:
            self.store.cancel_pending(identity)

    def shutdown(self):
        self.stopping.set()
        if self.loop and self.active:
            self.loop.call_soon_threadsafe(
                lambda: [task.cancel() for task in tuple(self.active.values())]
            )
        if self.thread:
            self.thread.join(timeout=10)
