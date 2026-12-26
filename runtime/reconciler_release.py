"""Service and deploy adapter over `releases/<build_id>` and a `current` symlink. Bound to nothing.

The host's own steps (fetch, install, backup, restart, receipt) are injected. They must be taken from the reviewed
manual procedure, which is not in this repository, and each must raise when its effect is unknown.
This adapter never writes to the data directory and never restores a database.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Protocol

import backup_job
import reconciler as core
import version_info

DATABASES = ('handoff.sqlite3', 'oauth.sqlite3', 'looks.sqlite3')


class Host(Protocol):
    def fetch(self, sha: str, destination: Path, timeout_seconds: float) -> bool: ...
    def install(self, release: Path, timeout_seconds: float) -> bool: ...
    def backup(self, timeout_seconds: float) -> bool: ...
    def restart(self, timeout_seconds: float) -> bool: ...
    # The /api/version answer of the running process. That route needs the owner's session.
    def receipt(self, timeout_seconds: float) -> dict: ...
    def healthy(self, timeout_seconds: float) -> bool: ...
    def idle(self, timeout_seconds: float) -> bool: ...


def existing_backup(data, repo, recipient_file) -> bool:
    """The reviewed backup job with pruning off: an automatic deploy must not delete old copies."""
    result = backup_job.run_job(data, repo, recipient_file, apply_prune=False)
    return bool(result.get('backup'))


def schema_fingerprint(data):
    """Table and index definitions only; no rows are read. A rewrite of rows does not show here."""
    found = {}
    for name in DATABASES:
        path = Path(data) / name
        if not path.is_file():
            found[name] = None
            continue
        # Not mode=ro: that cannot open a cleanly closed WAL database.
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=5)) as db:
            db.execute('PRAGMA query_only=ON')
            found[name] = (db.execute('PRAGMA user_version').fetchone()[0], tuple(db.execute(
                "SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()))
    return found


def tree_digest(release):
    """Everything in a release except its launch metadata and Python's caches."""
    digest = hashlib.sha256()
    for folder, names, files in os.walk(release):
        names[:] = sorted(n for n in names if n != '__pycache__')
        links = [n for n in names if os.path.islink(os.path.join(folder, n))]
        for name in sorted(files + links):
            path = Path(folder, name)
            relative = path.relative_to(release).as_posix()
            if relative == 'version.json':
                continue
            if path.is_symlink():
                entry = ['link', relative, os.readlink(path)]
            elif path.is_file():
                with path.open('rb') as handle:
                    entry = ['file', relative, path.stat().st_mode & 0o777,
                             hashlib.file_digest(handle, 'sha256').hexdigest()]
            else:
                raise ValueError('unexpected file type in release')
            digest.update(json.dumps(entry).encode() + b'\n')
    return digest.hexdigest()


class Release:
    def __init__(self, root, data, host: Host, clock=time.monotonic):
        self.root, self.data, self.host, self.clock = Path(root), Path(data), host, clock
        self.schema = None
        self.restarted = False

    def _left(self, timeout_seconds):
        deadline = self.clock() + timeout_seconds

        def left():
            value = deadline - self.clock()
            if value <= 0:
                raise TimeoutError('deploy deadline')
            return value
        return left

    def _release(self, build):
        if not version_info.RE_BUILD_ID.fullmatch(build) or build in ('.', '..'):
            raise ValueError('invalid build id')
        return self.root / 'releases' / build

    def _manifest(self, build):
        return self.root / 'manifests' / f'{build}.sha256'

    def _current(self):
        parts = os.readlink(self.root / 'current').split('/')
        if len(parts) != 2 or parts[0] != 'releases':
            raise ValueError('unexpected current link')
        meta = version_info.load_current_file(self._release(parts[1]) / 'version.json')
        if meta['build_id'] != parts[1] or not meta['personal']:
            raise ValueError('release metadata disagrees')
        return meta

    def _intact(self, build):
        """A release this adapter did not prepare has no manifest and is not assumed usable."""
        try:
            return self._manifest(build).read_text() == tree_digest(self._release(build))
        except (OSError, ValueError):
            return False

    def _serving(self, build, sha, timeout_seconds):
        receipt = self.host.receipt(timeout_seconds)
        return (receipt.get('status') == 'ok' and receipt.get('build_id') == build
                and (receipt.get('personal') or {}).get('full_sha') == sha)

    def running(self, timeout_seconds):
        left = self._left(timeout_seconds)
        meta = self._current()
        build, sha = meta['build_id'], meta['personal']['full_sha']
        if not self._serving(build, sha, left()):
            raise ValueError('running process disagrees with the current link')
        return core.Running(sha, build, self.host.healthy(left()) is True, self.host.idle(left()) is True,
                            self._intact(build))

    def maintenance(self, timeout_seconds):
        try:
            text = (self.root / 'maintenance.pause').read_text()
        except FileNotFoundError:
            return False
        try:
            expires = datetime.fromisoformat(json.loads(text)['expires_at'].replace('Z', '+00:00'))
            return expires > datetime.now(timezone.utc)
        except (ValueError, KeyError, TypeError, AttributeError):
            return True  # unreadable or without an expiry: paused until the file is removed

    def prepare(self, target, build, prs, timeout_seconds):
        left = self._left(timeout_seconds)
        previous = self._current()
        release = self._release(build)
        release.mkdir(mode=0o700, parents=True)  # never reuse a directory
        if self.host.fetch(target, release, left()) is not True or self.host.install(release, left()) is not True:
            return False
        version_info.write_current_file(release / 'version.json', {
            'schema_version': 1, 'build_id': build, 'channel': 'personal', 'oci': None,
            'personal': {'full_sha': target, 'previous_sha': previous['personal']['full_sha'], 'included_prs': prs}})
        self._manifest(build).parent.mkdir(mode=0o700, exist_ok=True)
        self._manifest(build).write_text(tree_digest(release))
        if self.host.backup(left()) is not True:
            return False
        self.schema = schema_fingerprint(self.data)
        return True

    def _switch(self, build):
        temporary = self.root / '.current.next'
        temporary.unlink(missing_ok=True)
        os.symlink(f'releases/{build}', temporary)
        os.replace(temporary, self.root / 'current')
        fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def activate(self, target, build, timeout_seconds):
        left = self._left(timeout_seconds)
        if self.schema is None or not self._intact(build):
            return False  # nothing has been switched
        self._switch(build)
        self.restarted = self.host.restart(left()) is True
        return True  # switched; a failed restart is found by verify

    def verify(self, target, build, timeout_seconds):
        left = self._left(timeout_seconds)
        return (self.restarted and self._current()['build_id'] == build and self._serving(build, target, left())
                and self.host.healthy(left()) is True)

    def rollback(self, previous, failed_build, timeout_seconds):
        left = self._left(timeout_seconds)
        # Old code over a changed database is not a code-only rollback: raising leaves it to a person.
        if self.schema is None or schema_fingerprint(self.data) != self.schema:
            raise RuntimeError('database schema changed or unknown')
        if not self._intact(previous.build_id):
            return False
        path = self._release(previous.build_id) / 'version.json'
        meta = version_info.load_current_file(path)
        if meta['personal']['full_sha'] != previous.sha:
            return False
        version_info.write_current_file(path, {
            'schema_version': 1, 'build_id': previous.build_id, 'channel': 'personal', 'oci': None,
            'personal': {key: meta['personal'][key] for key in ('full_sha', 'previous_sha', 'included_prs')},
            'rollback': {'is_rollback': True, 'from_build_id': failed_build, 'to_build_id': previous.build_id,
                         'reason_code': 'deploy_failed'}})
        self._switch(previous.build_id)
        return self.host.restart(left()) is True

    def verify_rollback(self, previous, timeout_seconds):
        left = self._left(timeout_seconds)
        return (self._current()['build_id'] == previous.build_id
                and self._serving(previous.build_id, previous.sha, left())
                and self.host.healthy(left()) is True)
