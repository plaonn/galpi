"""Read-only GitHub adapter for the reconciler. Not bound to any transport, credential or entry point.

`get(path, timeout_seconds)` is supplied by a later, separately reviewed binding. It must return parsed JSON for a
2xx answer and raise for anything else, within the deadline. Every doubt here raises or reads as incomplete.
"""
import json
import re
import time
from urllib.parse import quote

import reconciler as core

WORKFLOW = '.github/workflows/regression.yml'
CHECK_NAME = 'regression'
# Name of the only CI evidence accepted: this workflow, run for a push of the exact commit to main.
ISSUER = f'github-actions:{WORKFLOW}:push:main'
GATE_BLOCK = re.compile(r'^```galpi-deploy-gate[ \t]*\r?\n(.*?)\r?\n```[ \t]*\r?$', re.M | re.S)
MAX_COMMITS = 30
# GitHub returns at most this many changed files on one commit page; reaching it may mean some are missing.
FILE_LIMIT = 300


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError('duplicate key')
    return out


def declared_gate(body):
    """The author's declaration in the PR body. It can only narrow: authority comes from the approval source."""
    blocks = GATE_BLOCK.findall(body) if isinstance(body, str) else []
    if len(blocks) != 1:
        return {}
    try:
        value = json.loads(blocks[0], object_pairs_hook=_unique)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class GitHub:
    def __init__(self, repository, get, clock=time.monotonic):
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', repository):
            raise ValueError('invalid repository')
        self.root, self.get, self.clock = f'repos/{repository}', get, clock

    def _reader(self, timeout_seconds):
        """One wall-clock deadline shared by every request of a call."""
        deadline = self.clock() + timeout_seconds

        def read(path):
            left = deadline - self.clock()
            if left <= 0:
                raise TimeoutError('github deadline')
            value = self.get(f'{self.root}/{path}', left)
            if self.clock() > deadline:
                raise TimeoutError('github deadline')
            return value
        return read

    def main_sha(self, timeout_seconds):
        ref = self._reader(timeout_seconds)('git/ref/heads/main')
        if ref['ref'] != 'refs/heads/main' or ref['object']['type'] != 'commit':
            raise ValueError('unexpected ref')
        return ref['object']['sha']

    def compare(self, base, target, timeout_seconds):
        """Walk main's first parents from target down to base; each step must be exactly one merged PR."""
        if not core.SHA.fullmatch(base) or not core.SHA.fullmatch(target):
            raise ValueError('invalid sha')
        read = self._reader(timeout_seconds)
        incomplete = core.Comparison(base, target, False, ())
        sha, prs = target, []
        while sha != base:
            if len(prs) >= MAX_COMMITS:
                return incomplete
            commit = read(f'commits/{sha}')
            files = commit['files']
            if commit['sha'] != sha or len(commit['parents']) != 2 or not files or len(files) >= FILE_LIMIT:
                return incomplete
            found = read(f'commits/{sha}/pulls?per_page=100')
            if len(found) >= 100:
                return incomplete
            merged = [p for p in found if p['merge_commit_sha'] == sha and p['merged_at']
                      and p['base']['ref'] == 'main']
            if len(merged) != 1:
                return incomplete
            # A rename moves a protected file away too, so both of its names count.
            paths = tuple(name for f in files for name in (f['filename'], f.get('previous_filename')) if name)
            prs.append(core.PullRequest(merged[0]['number'], paths, declared_gate(merged[0]['body'])))
            sha = commit['parents'][0]['sha']
        return core.Comparison(base, target, True, tuple(reversed(prs)))

    def check(self, target, timeout_seconds):
        if not core.SHA.fullmatch(target):
            raise ValueError('invalid sha')
        read = self._reader(timeout_seconds)
        missing = core.Check(target, CHECK_NAME, 'missing', 'none', ISSUER)
        listed = read(f'actions/workflows/{quote(WORKFLOW.rsplit("/", 1)[1])}/runs'
                      f'?head_sha={target}&event=push&branch=main&per_page=100')
        runs = listed['workflow_runs']
        if listed['total_count'] != 1 or len(runs) != 1:
            return missing
        run = runs[0]
        if (run['head_sha'], run['event'], run['head_branch'], run['path']) != (target, 'push', 'main', WORKFLOW):
            return missing
        if (run['status'], run['conclusion']) != ('completed', 'success'):
            return core.Check(target, CHECK_NAME, run['status'], run['conclusion'] or 'none', ISSUER)
        listed = read(f'actions/runs/{int(run["id"])}/jobs?filter=latest&per_page=100')
        jobs = [j for j in listed['jobs'] if j['name'] == CHECK_NAME]
        if listed['total_count'] != len(listed['jobs']) or len(jobs) != 1 or jobs[0]['head_sha'] != target:
            return missing
        return core.Check(target, CHECK_NAME, jobs[0]['status'], jobs[0]['conclusion'] or 'none', ISSUER)
