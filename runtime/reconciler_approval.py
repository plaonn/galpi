"""Candidate approval source: one owner-only ledger of approvals bound to an exact base..target range.

Not selected, not bound to any entry point, and it has no writer. Whoever can write the file can approve, so it
records an owner's decision but does not prove who made it.
"""
import json
import os
import stat

import reconciler as core

MAX_BYTES = 1024 * 1024
APPROVE = {'type', 'schema_version', 'approval_id', 'repository', 'base', 'target', 'gates', 'source', 'approved_at'}
REVOKE = {'type', 'schema_version', 'approval_id', 'source', 'revoked_at'}


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError('duplicate key')
    return out


class Ledger:
    """Append-only NDJSON. One bad line makes the whole ledger unreadable."""

    def __init__(self, path, repository, authority):
        self.path, self.repository, self.authority = path, repository, authority

    def _records(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('ledger is not a private file of this user')
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or (data and not data.endswith(b'\n')):
            raise ValueError('ledger is too large or truncated')
        approvals, revoked = {}, set()
        for line in data.decode('utf-8').splitlines():
            record = json.loads(line, object_pairs_hook=_unique)
            kind = record.get('type') if isinstance(record, dict) else None
            keys = {'approve': APPROVE, 'revoke': REVOKE}.get(kind)
            if (keys is None or set(record) != keys or type(record['schema_version']) is not int
                    or record['schema_version'] != 1
                    or any(not isinstance(record[k], str) or not record[k] for k in ('approval_id', 'source'))):
                raise ValueError('invalid ledger record')
            number = record['approval_id']
            if kind == 'revoke':
                if number not in approvals:
                    raise ValueError('revocation of an unknown approval')
                revoked.add(number)
            elif number in approvals or not isinstance(record['gates'], list):
                raise ValueError('invalid approval')
            else:
                approvals[number] = record
        return [r for number, r in approvals.items() if number not in revoked]

    def approval(self, base, target, pr, timeout_seconds):
        # A local file read; the deadline matters only for a remote source.
        found = [r for r in self._records()
                 if (r['repository'], r['base'], r['target']) == (self.repository, base, target)]
        gates = [g for g in found[0]['gates'] if isinstance(g, dict) and g.get('pr') == pr] if len(found) == 1 else []
        if len(gates) != 1:
            return core.Approval(base, target, pr, {}, '', False)
        return core.Approval(base, target, pr, gates[0], self.authority, True)
