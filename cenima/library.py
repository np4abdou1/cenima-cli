"""Atomic local queue and managed media index; catalog metadata only, no CDN tokens."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from .models import canonical_content_url
from .providers import DEFAULT, provider_id

SCHEMA_VERSION = 3
FIELDS = ('provider', 'catalog_url', 'show_url', 'show_title', 'download_title', 'content_type',
          'season_number', 'season_label', 'season_part', 'episode_number', 'episode_title',
          'manager', 'quality', 'speed', 'subtitles', 'subtitle_video')
STATUSES = ('pending', 'running', 'failed', 'completed', 'cancelled', 'delegated')


def same_item(one, two):
    """One catalog page, or one episode whose page address was reworded by the site."""
    if canonical_content_url(one['catalog_url']) == canonical_content_url(two['catalog_url']):
        return True

    def episode(item):
        values = (item.get('season_number'), item.get('episode_number'))
        if None in values or not item.get('show_url'):
            return None
        return (canonical_content_url(item['show_url']), str(item.get('download_title')).casefold(),
                str(values[0]), str(values[1]),
                (item.get('season_part') or '').strip().casefold())
    return episode(one) is not None and episode(one) == episode(two)


def media_state(row):
    """ready, changed, missing (deleted) or offline (its whole folder is unavailable)."""
    path, directory = Path(row['path']), Path(row['directory'])
    try:
        if path.is_file():
            intact = (path.resolve().parent == directory.resolve()
                      and path.stat().st_size == row['bytes'])
            return 'ready' if intact else 'changed'
        return 'missing' if directory.is_dir() else 'offline'
    except OSError:
        return 'offline'


class MediaStore:
    def __init__(self, path):
        self.path = Path(path)
        self._ready = False

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute('PRAGMA busy_timeout=10000')
            connection.execute('PRAGMA synchronous=FULL')
            if not self._ready or not connection.execute('PRAGMA user_version').fetchone()[0]:
                connection.execute('PRAGMA journal_mode=WAL')
                self._prepare(connection)
                self._ready = True
            with connection:
                yield connection
        finally:
            connection.close()

    def _prepare(self, connection):
        connection.executescript('''
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS media (
                id TEXT PRIMARY KEY, metadata TEXT NOT NULL, directory TEXT NOT NULL,
                path TEXT NOT NULL, bytes INTEGER NOT NULL, updated REAL NOT NULL);
        ''')
        if connection.execute('PRAGMA user_version').fetchone()[0] >= SCHEMA_VERSION:
            return
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            # Another session may have upgraded while this one waited.
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version >= SCHEMA_VERSION:
                return
            if connection.execute('SELECT 1 FROM jobs UNION ALL SELECT 1 FROM media LIMIT 1').fetchone():
                self._backup(max(version, 1) + 1)
            columns = {row[1] for row in connection.execute('PRAGMA table_info(jobs)')}
            if 'progress' not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN progress TEXT NOT NULL DEFAULT ''")
            if 'recover' not in columns:
                connection.execute('ALTER TABLE jobs ADD COLUMN recover INTEGER NOT NULL DEFAULT 0')
            if version < 2:
                self._merge_mirror_duplicates(connection)
            self._name_providers(connection)
            connection.execute(f'PRAGMA user_version={SCHEMA_VERSION}')

    @staticmethod
    def _name_providers(db):
        """Everything saved before there were several providers came from the first one."""
        for table in ('jobs', 'media'):
            for row in db.execute(f'SELECT id,metadata FROM {table}').fetchall():
                metadata = json.loads(row['metadata'])
                if not metadata.get('provider'):
                    db.execute(f'UPDATE {table} SET metadata=? WHERE id=?', (
                        json.dumps({**metadata, 'provider': DEFAULT}, ensure_ascii=False), row['id']))

    def _backup(self, version):
        """Keep the queue exactly as it was before a one-time change."""
        target = self.path.with_name(f'{self.path.stem}.before-v{version}.sqlite3')
        if target.exists():
            return
        source, copy = sqlite3.connect(str(self.path)), sqlite3.connect(str(target))
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()

    @staticmethod
    def _merge_mirror_duplicates(db):
        """Fold jobs that a site address change queued twice into one entry."""
        media = {row['id']: row for row in db.execute('SELECT * FROM media')}
        groups = {}
        for row in db.execute('SELECT * FROM jobs ORDER BY created, id'):
            url = json.loads(row['metadata'])['catalog_url']
            groups.setdefault((os.path.normcase(row['directory']), canonical_content_url(url)), []).append(row)
        for rows in groups.values():
            if len(rows) < 2:
                continue
            ready = [row for row in rows if row['id'] in media and media_state(media[row['id']]) == 'ready']
            keep = (ready or [row for row in rows if row['id'] in media] or rows)[0]
            extra = [row for row in rows if row['id'] != keep['id'] and row not in ready]
            newest = json.loads(rows[-1]['metadata'])
            metadata = json.loads(keep['metadata'])
            metadata.update(catalog_url=newest['catalog_url'], show_url=newest.get('show_url'))
            statuses = {row['status'] for row in rows}
            if ready:
                status, error, progress, recover = 'completed', '', '100% · Complete', 0
            elif statuses & {'pending', 'running'}:
                status, error, progress, recover = 'pending', '', 'Queued for retry', 1
            else:
                last = max(rows, key=lambda row: row['updated'])
                status, error, progress, recover = last['status'], last['error'], last['progress'], 0
            db.execute('UPDATE jobs SET metadata=?,status=?,error=?,progress=?,recover=? WHERE id=?',
                       (json.dumps(metadata, ensure_ascii=False), status, error, progress, recover, keep['id']))
            for row in extra:
                db.execute('DELETE FROM jobs WHERE id=?', (row['id'],))
                db.execute('DELETE FROM media WHERE id=?', (row['id'],))
        # Different titles that share a filename could never both finish.
        for row in db.execute("SELECT * FROM jobs WHERE status NOT IN ('completed','delegated')").fetchall():
            metadata = json.loads(row['metadata'])
            title = MediaStore._unique_title(db, metadata, row['directory'], row['id'])
            if title != metadata.get('download_title'):
                metadata['download_title'] = title
                db.execute('UPDATE jobs SET metadata=? WHERE id=?',
                           (json.dumps(metadata, ensure_ascii=False), row['id']))

    @staticmethod
    def _unique_title(db, metadata, directory, identity=None):
        title = metadata.get('download_title')
        if not title:
            return title
        used = set()
        for table in ('jobs', 'media'):
            for row in db.execute(f'SELECT id,metadata,directory FROM {table}'):
                other = json.loads(row['metadata'])
                if (row['id'] != identity and not same_item(other, metadata)
                        and os.path.normcase(row['directory']) == os.path.normcase(directory)):
                    used.add(str(other.get('download_title')).casefold())
        candidate, number = title, 2
        while candidate.casefold() in used:
            suffix = f' ({number})'
            candidate = title[:120 - len(suffix)].rstrip(' .') + suffix
            number += 1
        return candidate

    @contextmanager
    def worker_lock(self):
        """Only the active worker can recover interrupted jobs or change statuses."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix('.worker.lock').open('a+b') as handle:
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError('The download queue is active in another session.') from exc
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def enqueue(self, metadata, directory):
        return self.request(metadata, directory)[0]

    def request(self, metadata, directory):
        """Queue an item once; return its id and 'queued', 'active' or 'available'."""
        clean = {key: metadata.get(key) for key in FIELDS}
        clean['provider'] = clean['provider'] or provider_id(clean['catalog_url'])
        directory = str(Path(directory).expanduser().resolve())
        now = time.time()
        with self.connect() as db:
            def matches(table):
                return [row for row in db.execute(f'SELECT * FROM {table} ORDER BY updated DESC').fetchall()
                        if same_item(json.loads(row['metadata']), clean)]
            jobs, media = matches('jobs'), matches('media')
            ready = next((row for row in media if media_state(row) == 'ready'), None)
            if ready:
                db.execute("UPDATE jobs SET status='completed',error='',progress='100% · Complete',recover=0 "
                           "WHERE id=? AND status<>'running'", (ready['id'],))
                return ready['id'], 'available'
            active = next((row for row in jobs if row['status'] in ('running', 'pending')), None)
            job = active or next(iter(jobs), None)
            if job is not None and job['status'] == 'running':
                return job['id'], 'active'
            if job is None:
                identity = media[0]['id'] if media else hashlib.sha256(
                    (canonical_content_url(clean['catalog_url']) + '\0' + os.path.normcase(directory)).encode()).hexdigest()
                clean['download_title'] = self._unique_title(db, clean, directory, identity)
                db.execute('INSERT INTO jobs (id,metadata,directory,status,error,created,updated,recover) '
                           "VALUES (?,?,?,'pending','',?,?,?)",
                           (identity, json.dumps(clean, ensure_ascii=False), directory, now, now, int(bool(media))))
                return identity, 'queued'
            # The newest request wins for settings and page address; a corrected title is kept.
            saved = json.loads(job['metadata'])
            saved.update({key: clean[key] for key in ('catalog_url', 'show_url', 'manager', 'quality', 'speed',
                                                     'subtitles', 'subtitle_video')
                          if clean[key] is not None})
            saved['download_title'] = self._unique_title(db, saved, directory, job['id'])
            payload = json.dumps(saved, ensure_ascii=False)
            if active is not None:
                db.execute('UPDATE jobs SET metadata=? WHERE id=?', (payload, job['id']))
                return job['id'], 'active'
            db.execute("UPDATE jobs SET metadata=?,directory=?,status='pending',error='',progress='',"
                       'recover=1,updated=? WHERE id=?', (payload, directory, now, job['id']))
            return job['id'], 'queued'

    def jobs(self):
        """Work in progress first, then items needing attention, then newest finished."""
        with self.connect() as db:
            return [dict(row, **json.loads(row['metadata'])) for row in db.execute('''
                SELECT * FROM jobs ORDER BY
                    CASE status WHEN 'running' THEN 0 WHEN 'pending' THEN 1 WHEN 'failed' THEN 2
                                WHEN 'cancelled' THEN 3 WHEN 'delegated' THEN 4 ELSE 5 END,
                    CASE WHEN status='completed' THEN -updated ELSE created END, id''')]

    def next_pending(self):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY created, id LIMIT 1").fetchone()
        return dict(row, **json.loads(row['metadata'])) if row else None

    def counts(self):
        with self.connect() as db:
            return {row[0]: row[1] for row in db.execute('SELECT status,COUNT(*) FROM jobs GROUP BY status')}

    def recover(self, retry_failed=False):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='pending', error='', updated=? WHERE status='running'",
                       (time.time(),))
            if retry_failed:
                db.execute("UPDATE jobs SET status='pending', error='', recover=1, updated=? WHERE status='failed'",
                           (time.time(),))

    def status(self, identity, status, error=''):
        if status not in STATUSES:
            raise ValueError('Invalid download state')
        with self.connect() as db:
            db.execute('UPDATE jobs SET status=?, error=?, updated=? WHERE id=?',
                       (status, error, time.time(), identity))

    def settle(self, identity, status, progress):
        """Finish a job only if nothing else already recorded its outcome."""
        with self.connect() as db:
            db.execute("UPDATE jobs SET status=?,progress=?,updated=? WHERE id=? AND status='running'",
                       (status, progress, time.time(), identity))

    def claim(self, identity):
        with self.connect() as db:
            return db.execute("UPDATE jobs SET status='running',error='',updated=? WHERE id=? AND status='pending'",
                              (time.time(), identity)).rowcount == 1

    def progress(self, identity, message):
        with self.connect() as db:
            db.execute('UPDATE jobs SET progress=?, updated=? WHERE id=?', (message, time.time(), identity))

    def cancel_pending(self, identity):
        with self.connect() as db:
            return db.execute("UPDATE jobs SET status='cancelled',progress='Cancelled',updated=? "
                              "WHERE id=? AND status='pending'", (time.time(), identity)).rowcount == 1

    def retry(self, identity=None):
        with self.connect() as db:
            return db.execute(
                "UPDATE jobs SET status='pending',error='',progress='Queued for retry',recover=1,updated=? "
                "WHERE status IN ('failed','cancelled') AND (? IS NULL OR id=?)",
                (time.time(), identity, identity)).rowcount

    def complete(self, job, path, quality=None):
        """Record a verified file, with the quality it really has when that is known."""
        path = Path(path).resolve()
        directory = Path(job['directory']).resolve()
        if path.parent != directory or not path.is_file() or not path.stat().st_size:
            raise ValueError('Completed output must be a nonempty file inside the managed destination')
        metadata = job['metadata']
        if quality:
            metadata = json.dumps({**json.loads(metadata), 'quality': quality}, ensure_ascii=False)
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO media VALUES (?, ?, ?, ?, ?, ?)',
                       (job['id'], metadata, str(directory), str(path), path.stat().st_size, time.time()))
            db.execute("UPDATE jobs SET status='completed', error='', recover=0, updated=? WHERE id=?",
                       (time.time(), job['id']))

    def remove_job(self, identity):
        """Forget a queue entry; a transfer in progress must be cancelled first."""
        with self.connect() as db:
            return db.execute("DELETE FROM jobs WHERE id=? AND status<>'running'", (identity,)).rowcount == 1

    def clear_finished(self):
        """Tidy the queue list. Library entries and files are not affected."""
        with self.connect() as db:
            return db.execute("DELETE FROM jobs WHERE status IN ('completed','cancelled','delegated')").rowcount

    def media(self):
        with self.connect() as db:
            rows = [dict(row, **json.loads(row['metadata'])) for row in db.execute('SELECT * FROM media ORDER BY updated DESC')]
        for row in rows:
            row['state'] = media_state(row)
            row['available'] = row['state'] == 'ready'
        return rows

    def forget_media(self, identities):
        """Remove library entries only; files on disk are never touched."""
        with self.connect() as db:
            for identity in identities:
                db.execute('DELETE FROM media WHERE id=?', (identity,))
                db.execute("DELETE FROM jobs WHERE id=? AND status='completed'", (identity,))

    def delete_media(self, identity):
        """Delete one unchanged managed file and its subtitles, then its library entry."""
        row = next((row for row in self.media() if row['id'] == identity), None)
        if row is None or not row['available']:
            raise FileNotFoundError('The file is missing or has changed; it was not deleted.')
        Path(row['path']).unlink()
        from .subtitles import sidecar
        sidecar.remove(row['path'])
        self.forget_media([identity])

    def library_status(self):
        """Canonical page address to 'available' or 'active', for catalog badges."""
        result = {canonical_content_url(row['catalog_url']): 'active' for row in self.jobs()
                  if row['status'] in ('pending', 'running')}
        result.update({canonical_content_url(row['catalog_url']): 'available'
                       for row in self.media() if row['available']})
        return result
