"""Unbound exact-manifest approval adapter. No production trust source is installed.

The injected reader must authenticate an independent policy authority, including
revocation, before returning a record. PR bodies and owner-writable files alone
are not such an authority. No reader, key, credential, or writer is provided.
"""
import hashlib
import json

import reconciler as core

SCOPE = {'data_format': 'unchanged', 'permissions': 'unchanged', 'rollback': 'code_only'}
KEYS = {'schema_version', 'repository', 'base', 'target', 'manifest_sha256', 'scope', 'gates'}


def manifest_digest(comparison):
    if (not isinstance(comparison, core.Comparison) or comparison.complete is not True
            or not core.SHA.fullmatch(comparison.base) or not core.SHA.fullmatch(comparison.target)
            or not comparison.prs):
        raise ValueError('incomplete comparison')
    prs = []
    seen = set()
    for pr in comparison.prs:
        if (not isinstance(pr, core.PullRequest) or type(pr.number) is not int or pr.number < 1
                or pr.number in seen or not pr.paths or any(not isinstance(p, str) or not p for p in pr.paths)
                or not isinstance(pr.gate, dict)):
            raise ValueError('invalid manifest')
        seen.add(pr.number)
        prs.append({'number': pr.number, 'paths': list(pr.paths), 'gate': pr.gate})
    manifest = {'base': comparison.base, 'target': comparison.target, 'prs': prs}
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class ScopedApprovals:
    def __init__(self, repository, authority, read_authenticated):
        if not repository or not authority or not callable(read_authenticated):
            raise ValueError('trust is not configured')
        self.repository, self.authority, self.read_authenticated = repository, authority, read_authenticated

    def approval_for_comparison(self, comparison, pr, timeout_seconds):
        digest = manifest_digest(comparison)
        # The reader must authenticate the complete record and fail on revocation,
        # ambiguity, expiry or unavailable authority, within the given deadline.
        record = self.read_authenticated(comparison.base, comparison.target, digest, timeout_seconds)
        invalid = core.Approval(comparison.base, comparison.target, pr, {}, '', False)
        if (not isinstance(record, dict) or set(record) != KEYS
                or type(record['schema_version']) is not int or record['schema_version'] != 1
                or record['repository'] != self.repository or record['base'] != comparison.base
                or record['target'] != comparison.target or record['manifest_sha256'] != digest
                or record['scope'] != SCOPE or not isinstance(record['gates'], list)):
            return invalid
        gates = record['gates']
        expected = [p.gate for p in comparison.prs]
        if gates != expected or len([g for g in gates if isinstance(g, dict) and g.get('pr') == pr]) != 1:
            return invalid
        gate = next(g for g in gates if g['pr'] == pr)
        return core.Approval(comparison.base, comparison.target, pr, gate, self.authority, True)
