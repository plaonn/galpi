"""The unbound production adapters against synthetic GitHub answers, a synthetic host and temporary files."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import reconciler as core
import reconciler_approval
import reconciler_github as gh
import reconciler_release as rel
import reconciler_scoped_approval as scoped
import version_info

A, B, C, SIDE = 'a'*40, 'b'*40, 'c'*40, 'd'*40
REPO = 'example/galpi'


def gate(pr):
    return {'schema_version': 1, 'pr': pr, 'deploy_gate': 'auto', 'risk_classes': [], 'schema_change': 'none',
            'rollback_mode': 'code_only', 'blocked': False}


def body(pr):
    return f'Synthetic change.\n\n```galpi-deploy-gate\n{json.dumps(gate(pr))}\n```\n'


def answers():
    """main is A, then merge B (PR 12), then merge C (PR 13)."""
    base = f'repos/{REPO}/'
    out = {base + 'git/ref/heads/main': {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': C}}}
    for sha, parent, pr in ((B, A, 12), (C, B, 13)):
        out[base + f'commits/{sha}'] = {'sha': sha, 'parents': [{'sha': parent}, {'sha': SIDE}],
                                        'files': [{'filename': 'runtime/chat.py'}]}
        out[base + f'commits/{sha}/pulls?per_page=100'] = [{
            'number': pr, 'merge_commit_sha': sha, 'merged_at': '2026-01-01T00:00:00Z', 'base': {'ref': 'main'},
            'body': body(pr)}]
    out[base + f'actions/workflows/regression.yml/runs?head_sha={C}&event=push&branch=main&per_page=100'] = {
        'total_count': 1, 'workflow_runs': [{'id': 7, 'head_sha': C, 'event': 'push', 'head_branch': 'main',
                                             'path': gh.WORKFLOW, 'status': 'completed', 'conclusion': 'success'}]}
    out[base + 'actions/runs/7/jobs?filter=latest&per_page=100'] = {
        'total_count': 1, 'jobs': [{'name': 'regression', 'head_sha': C, 'status': 'completed', 'conclusion': 'success'}]}
    return out


class FakeHost:
    def __init__(self, root, data):
        self.root, self.data = root, data
        self.calls, self.served = [], None
        self.backup_ok = True
        self.unhealthy_shas, self.migrates_shas = set(), set()

    def fetch(self, sha, destination, timeout_seconds):
        self.calls.append('fetch')
        (destination / 'app.py').write_text(sha)
        return True

    def install(self, release, timeout_seconds):
        return True

    def backup(self, timeout_seconds):
        self.calls.append('backup')
        return self.backup_ok

    def restart(self, timeout_seconds):
        self.calls.append('restart')
        self.served = version_info.load_current_file(self.root / 'current' / 'version.json')
        if self.served['personal']['full_sha'] in self.migrates_shas:
            db = sqlite3.connect(self.data / 'handoff.sqlite3')
            db.execute('CREATE TABLE added (x)')
            db.commit()
            db.close()
        return True

    def receipt(self, timeout_seconds):
        return {'status': 'ok', 'build_id': self.served['build_id'], 'personal': self.served['personal']}

    def healthy(self, timeout_seconds):
        return self.served['personal']['full_sha'] not in self.unhealthy_shas

    def idle(self, timeout_seconds):
        return True


class Base(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.data, self.state = tmp / 'deploy', tmp / 'data', tmp / 'state'
        for folder in (self.data, self.state, self.root / 'releases' / 'old', self.root / 'manifests'):
            folder.mkdir(parents=True)
        db = sqlite3.connect(self.data / 'handoff.sqlite3')
        db.executescript("CREATE TABLE kept (x); INSERT INTO kept VALUES ('synthetic')")
        db.close()
        old = self.root / 'releases' / 'old'
        (old / 'app.py').write_text(A)
        version_info.write_current_file(old / 'version.json', {
            'schema_version': 1, 'build_id': 'old', 'channel': 'personal', 'oci': None,
            'personal': {'full_sha': A, 'previous_sha': None, 'included_prs': []}})
        (self.root / 'manifests' / 'old.sha256').write_text(rel.tree_digest(old))
        os.symlink('releases/old', self.root / 'current')
        self.history = self.state / 'history.jsonl'
        version_info.append_history_record(self.history, core.history(
            'old', A, None, [], '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z', 'succeeded'))
        self.host = FakeHost(self.root, self.data)
        self.host.restart(1)
        self.host.calls.clear()
        self.answers = answers()
        self.ledger = self.state / 'approvals.jsonl'
        self.record = {'type': 'approve', 'schema_version': 1, 'approval_id': 'one', 'repository': REPO, 'base': A,
                       'target': C, 'gates': [gate(12), gate(13)], 'source': 'synthetic',
                       'approved_at': '2026-01-01T00:00:00Z'}
        self.write_ledger(self.record)

    def write_ledger(self, *records):
        self.ledger.write_text(''.join(json.dumps(r) + '\n' for r in records))
        self.ledger.chmod(0o600)

    def github(self):
        return gh.GitHub(REPO, lambda path, timeout: self.answers[path])

    def tick(self):
        release = rel.Release(self.root, self.data, self.host)
        return core.reconcile(self.state, self.github(),
                              reconciler_approval.Ledger(self.ledger, REPO, 'synthetic-owner'), release, release,
                              core.Trust('synthetic-owner', gh.ISSUER), self.history)

    def assert_untouched(self, result, reason):
        self.assertEqual(result['reason'], reason)
        self.assertEqual(os.readlink(self.root / 'current'), 'releases/old')
        self.assertEqual(self.host.calls, [])


class Transaction(Base):
    def test_success_switches_records_and_keeps_data(self):
        result = self.tick()
        self.assertEqual((result['status'], result['included_prs']), ('succeeded', [12, 13]))
        self.assertEqual(self.host.calls, ['fetch', 'backup', 'restart'])
        meta = version_info.load_current_file(self.root / 'current' / 'version.json')
        self.assertEqual((meta['personal']['full_sha'], meta['personal']['previous_sha'],
                          meta['personal']['included_prs']), (C, A, [12, 13]))
        self.assertEqual(version_info.load_history_file(self.history)[-1]['build_id'], meta['build_id'])
        db = sqlite3.connect(self.data / 'handoff.sqlite3')
        self.assertEqual(db.execute('SELECT x FROM kept').fetchall(), [('synthetic',)])
        db.close()
        self.assertEqual(self.tick()['status'], 'same_sha')

    def test_unhealthy_release_returns_to_the_previous_one(self):
        self.host.unhealthy_shas.add(C)
        self.assertEqual(self.tick()['status'], 'rolled_back')
        self.assertEqual(os.readlink(self.root / 'current'), 'releases/old')
        meta = version_info.load_current_file(self.root / 'current' / 'version.json')
        self.assertTrue(meta['rollback']['is_rollback'])
        self.assertEqual([e['deployed']['outcome'] for e in version_info.load_history_file(self.history)],
                         ['succeeded', 'failed', 'succeeded'])

    def test_no_code_rollback_over_a_changed_schema(self):
        self.host.unhealthy_shas.add(C)
        self.host.migrates_shas.add(C)
        self.assertEqual(self.tick()['status'], 'paused_manual')
        self.assertNotEqual(os.readlink(self.root / 'current'), 'releases/old')
        self.assertEqual(self.host.calls.count('restart'), 1)

    def test_no_switch_without_a_backup(self):
        self.host.backup_ok = False
        self.assertEqual(self.tick()['reason'], 'pre_switch_failure')
        self.assertEqual(os.readlink(self.root / 'current'), 'releases/old')
        self.assertNotIn('restart', self.host.calls)

    def test_changed_previous_release_blocks(self):
        (self.root / 'releases' / 'old' / 'app.py').write_text('changed')
        self.assert_untouched(self.tick(), 'previous_artifact_unknown')

    def test_maintenance_pause_and_its_expiry(self):
        pause = self.root / 'maintenance.pause'
        pause.write_text('not json')
        self.assert_untouched(self.tick(), 'maintenance_or_unhealthy')
        pause.write_text(json.dumps({'expires_at': '2000-01-01T00:00:00Z'}))
        self.assertEqual(self.tick()['status'], 'succeeded')

    def test_process_disagreeing_with_the_link_blocks(self):
        self.host.served = self.host.served | {'build_id': 'other'}
        self.assert_untouched(self.tick(), 'observation_unavailable')


class Approvals(Base):
    def test_blocks_without_an_exact_live_approval(self):
        revoke = {'type': 'revoke', 'schema_version': 1, 'approval_id': 'one', 'source': 'synthetic',
                  'revoked_at': '2026-01-02T00:00:00Z'}
        for records in ([], [self.record | {'target': B}], [self.record | {'base': B}],
                        [self.record | {'repository': 'example/other'}], [self.record | {'gates': [gate(12)]}],
                        [self.record, revoke], [self.record, self.record | {'approval_id': 'two'}]):
            with self.subTest(records=records):
                self.write_ledger(*records)
                self.assert_untouched(self.tick(), 'gate_or_protected_path')

    def test_unsafe_ledger_is_unreadable(self):
        self.ledger.chmod(0o644)
        self.assert_untouched(self.tick(), 'observation_unavailable')
        self.write_ledger(self.record, self.record)
        self.assert_untouched(self.tick(), 'observation_unavailable')
        self.ledger.unlink()
        self.assert_untouched(self.tick(), 'observation_unavailable')


class Reading(Base):
    def test_ranges_that_cannot_be_fully_accounted_for(self):
        commit, pulls = f'repos/{REPO}/commits/{B}', f'repos/{REPO}/commits/{B}/pulls?per_page=100'
        for key, value in ((commit, self.answers[commit] | {'parents': [{'sha': A}]}),
                           (commit, self.answers[commit] | {'files': [{'filename': 'x'}] * gh.FILE_LIMIT}),
                           (pulls, []),
                           (pulls, [self.answers[pulls][0] | {'merge_commit_sha': SIDE}])):
            with self.subTest(key=key):
                self.answers = answers() | {key: value}
                self.assert_untouched(self.tick(), 'incomplete_range')

    def test_missing_declaration_and_renamed_protected_file(self):
        commit, pulls = f'repos/{REPO}/commits/{B}', f'repos/{REPO}/commits/{B}/pulls?per_page=100'
        self.answers[pulls][0]['body'] = 'No declaration.'
        self.assert_untouched(self.tick(), 'gate_or_protected_path')
        self.answers = answers()
        self.answers[commit]['files'] = [{'filename': 'runtime/moved.py', 'previous_filename': 'runtime/oauth.py'}]
        self.assert_untouched(self.tick(), 'gate_or_protected_path')

    def test_the_deployer_and_ci_cannot_deploy_themselves(self):
        for path in ('runtime/reconciler.py', 'runtime/reconciler_release.py', 'runtime/version_info.py',
                     'runtime/requirements.txt', 'scripts/check.py'):
            with self.subTest(path=path):
                self.answers = answers()
                self.answers[f'repos/{REPO}/commits/{B}']['files'] = [{'filename': path}]
                self.assert_untouched(self.tick(), 'gate_or_protected_path')

    def test_only_a_successful_push_run_of_the_exact_commit_counts(self):
        runs = f'repos/{REPO}/actions/workflows/regression.yml/runs?head_sha={C}&event=push&branch=main&per_page=100'
        run = self.answers[runs]['workflow_runs'][0]
        for change in ({'head_sha': B}, {'event': 'pull_request'}, {'status': 'in_progress', 'conclusion': None},
                       {'conclusion': 'failure'}, {'path': '.github/workflows/other.yml'}):
            with self.subTest(change=change):
                self.answers = answers() | {runs: {'total_count': 1, 'workflow_runs': [run | change]}}
                self.assert_untouched(self.tick(), 'ci_not_exact_success')
        self.answers = answers() | {runs: {'total_count': 0, 'workflow_runs': []}}
        self.assert_untouched(self.tick(), 'ci_not_exact_success')

    def test_one_deadline_covers_every_request(self):
        now = [0]

        def slow(path, timeout):
            now[0] += 20
            return self.answers[path]
        with self.assertRaises(TimeoutError):
            gh.GitHub(REPO, slow, clock=lambda: now[0]).compare(A, C, 30)

    def test_backup_hook_never_prunes(self):
        with mock.patch.object(rel.backup_job, 'run_job', return_value={'backup': {'made': 1}}) as job:
            self.assertTrue(rel.existing_backup('data', 'repo', 'recipients'))
        job.assert_called_once_with('data', 'repo', 'recipients', apply_prune=False)


class ScopedPolicy(Base):
    def setUp(self):
        super().setUp()
        self.comparison = self.github().compare(A, C, 30)
        self.approved = {'schema_version': 1, 'repository': REPO, 'base': A, 'target': C,
                         'manifest_sha256': scoped.manifest_digest(self.comparison),
                         'scope': dict(scoped.SCOPE), 'gates': [gate(12), gate(13)]}

    def tick_with_record(self, reader):
        release = rel.Release(self.root, self.data, self.host)
        approvals = scoped.ScopedApprovals(REPO, 'synthetic-owner', reader)
        return core.reconcile(self.state, self.github(), approvals, release, release,
                              core.Trust('synthetic-owner', gh.ISSUER), self.history)

    def test_authenticated_manifest_drives_the_existing_transaction(self):
        self.assertEqual(self.tick_with_record(lambda *args: self.approved)['status'], 'succeeded')
        self.assertEqual(self.tick_with_record(lambda *args: self.approved)['status'], 'same_sha')

    def test_scope_and_manifest_mismatches_stop_before_effects(self):
        for change in ({'target': B}, {'repository': 'other/repo'}, {'manifest_sha256': '0' * 64},
                       {'scope': dict(scoped.SCOPE, permissions='changed')}, {'gates': [gate(12)]}):
            with self.subTest(change=change):
                self.assert_untouched(self.tick_with_record(lambda *args: self.approved | change),
                                      'gate_or_protected_path')

    def test_revocation_between_prepare_and_switch_blocks(self):
        calls = [0]
        def reader(*args):
            calls[0] += 1
            if calls[0] > 2:
                raise ValueError('revoked')
            return self.approved
        self.assertEqual(self.tick_with_record(reader)['status'], 'paused_manual')
        self.assertEqual(os.readlink(self.root / 'current'), 'releases/old')
        self.assertNotIn('restart', self.host.calls)

    def test_manifest_covers_paths_and_order(self):
        c = self.comparison
        changed = core.Comparison(A, C, True, (core.PullRequest(12, ('other.py',), gate(12)), c.prs[1]))
        reordered = core.Comparison(A, C, True, tuple(reversed(c.prs)))
        self.assertNotEqual(scoped.manifest_digest(c), scoped.manifest_digest(changed))
        self.assertNotEqual(scoped.manifest_digest(c), scoped.manifest_digest(reordered))


if __name__ == '__main__':
    unittest.main()
