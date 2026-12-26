import copy
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import reconciler_fixture as r
import reconciler as core
import version_info

A, B, C = 'a'*40, 'b'*40, 'c'*40

def seed(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    version_info.append_history_record(root / 'history.jsonl',
        core.history('old-build', A, None, [], '2026-01-01T00:00:00Z',
                     '2026-01-01T00:00:01Z', 'succeeded'))

def fixture():
    return {'maintenance': False, 'service': 'healthy', 'idle': True, 'running_sha': A, 'main_sha': B,
        'running_build': 'old-build', 'previous_artifact_intact': True,
        'comparison': {'base': A, 'head': B, 'complete': True, 'prs': [
            {'number': 12, 'gate_base_sha': A, 'gate_target_sha': B, 'authority': 'synthetic-owner', 'valid': True, 'paths': ['runtime/chat.py'], 'gate': {'schema_version': 1, 'pr': 12,
             'deploy_gate': 'auto', 'risk_classes': [], 'schema_change': 'none',
             'rollback_mode': 'code_only', 'blocked': False}}]},
        'ci': {'sha': B, 'name': 'regression', 'status': 'completed', 'conclusion': 'success', 'issuer': 'synthetic-ci'},
        'prepare_ok': True, 'activate_ok': True, 'verify_ok': True, 'rollback_ok': True, 'rollback_verified': True}

class TestReconciler(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.f = fixture()
        seed(self.root)

    def test_same_sha(self):
        self.f['main_sha'] = A
        del self.f['comparison'], self.f['ci']
        self.assertEqual(r.tick(self.root, self.f)['status'], 'same_sha')
        self.assertEqual(len((self.root / 'history.jsonl').read_text().splitlines()), 1)

    def test_fail_closed(self):
        for change in ('maintenance', 'unhealthy', 'partial', 'protected', 'manual', 'stale_gate', 'untrusted_owner', 'untrusted_ci', 'stale_ci', 'failed_ci'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                seed(tmp)
                f = fixture()
                if change == 'maintenance': f['maintenance'] = True
                if change == 'unhealthy': f['service'] = 'restarting'
                if change == 'partial': f['comparison']['complete'] = False
                if change == 'protected': f['comparison']['prs'][0]['paths'] = ['runtime/oauth.py']
                if change == 'manual': f['comparison']['prs'][0]['gate']['deploy_gate'] = 'manual'
                if change == 'stale_gate': f['comparison']['prs'][0]['gate_target_sha'] = C
                if change == 'untrusted_owner': f['comparison']['prs'][0]['authority'] = 'other'
                if change == 'untrusted_ci': f['ci']['issuer'] = 'other'
                if change == 'stale_ci': f['ci']['sha'] = C
                if change == 'failed_ci': f['ci']['conclusion'] = 'failure'
                self.assertIn(r.tick(tmp, f)['status'], ('skipped', 'blocked'))
                self.assertEqual(len((Path(tmp) / 'history.jsonl').read_text().splitlines()), 1)

    def test_explicit_promotion_and_history(self):
        pr = copy.deepcopy(self.f['comparison']['prs'][0])
        pr['number'] = pr['gate']['pr'] = 13
        self.f['comparison']['prs'].append(pr)
        self.assertEqual(r.tick(self.root, self.f)['included_prs'], [12, 13])
        entry = json.loads((self.root / 'history.jsonl').read_text().splitlines()[-1])
        self.assertEqual(entry['personal']['full_sha'], B)
        self.assertEqual(entry['personal']['previous_sha'], A)
        self.assertEqual(entry['personal']['included_prs'], [12, 13])
        self.f.update(running_sha=B, main_sha=B)
        self.assertEqual(r.tick(self.root, self.f)['status'], 'same_sha')
        self.assertEqual(len((self.root / 'history.jsonl').read_text().splitlines()), 2)

    def test_intermediate_pr_cannot_be_skipped(self):
        pr = copy.deepcopy(self.f['comparison']['prs'][0])
        pr['number'] = pr['gate']['pr'] = 13
        self.f['comparison']['prs'].append(pr)
        self.f['comparison']['prs'][0]['gate']['deploy_gate'] = 'manual'
        self.assertEqual(r.tick(self.root, self.f)['reason'], 'gate_or_protected_path')
        self.assertEqual(len((self.root / 'history.jsonl').read_text().splitlines()), 1)

    def test_history_mismatch_blocks_before_preparation(self):
        self.f['running_build'] = 'other-build'
        adapter = r.Fixture(self.f)
        result = core.reconcile(self.root, adapter, adapter, adapter, adapter,
                                core.Trust('synthetic-owner', 'synthetic-ci'), self.root / 'history.jsonl')
        self.assertEqual(result['reason'], 'history_unverified')
        self.assertNotIn('prepare', adapter.calls)

    def test_incomplete_history_blocks_before_preparation(self):
        path = self.root / 'history.jsonl'
        path.write_bytes(path.read_bytes().rstrip(b'\n'))
        self.assertEqual(r.tick(self.root, self.f)['reason'], 'history_unverified')

    def test_failure_rollback_and_no_retry(self):
        self.f['verify_ok'] = False
        self.assertEqual(r.tick(self.root, self.f)['status'], 'rolled_back')
        entries = [json.loads(x) for x in (self.root / 'history.jsonl').read_text().splitlines()]
        self.assertEqual([x['deployed']['outcome'] for x in entries], ['succeeded', 'failed', 'succeeded'])
        self.assertIsNone(entries[1]['deployed']['ended_at'])
        self.assertTrue(entries[2]['rollback']['is_rollback'])
        self.assertEqual(entries[2]['personal']['full_sha'], A)
        self.assertEqual(r.tick(self.root, self.f)['reason'], 'previous_failure')
        self.assertEqual(len((self.root / 'history.jsonl').read_text().splitlines()), 3)
        self.f['main_sha'] = C
        self.f['comparison']['head'] = C
        self.f['comparison']['prs'][0]['gate_target_sha'] = C
        self.f['ci']['sha'] = C
        self.f['verify_ok'] = True
        self.assertEqual(r.tick(self.root, self.f)['status'], 'succeeded')
        entries2 = [json.loads(x) for x in (self.root / 'history.jsonl').read_text().splitlines()]
        self.assertEqual(entries2[:3], entries)
        self.assertEqual(entries2[3]['personal']['full_sha'], C)

    def test_stale_running_receipt_after_success_pauses(self):
        self.assertEqual(r.tick(self.root, self.f)['status'], 'succeeded')
        self.assertEqual(r.tick(self.root, self.f)['reason'], 'running_receipt_disagrees')

    def test_restart_pause(self):
        (self.root / 'state.json').write_text(json.dumps({'schema': 1, 'failed': [], 'status': 'deploying'}))
        self.assertEqual(r.tick(self.root, self.f)['status'], 'paused_manual')
        self.assertEqual(r.tick(self.root, self.f)['status'], 'paused_manual')

    def test_ambiguous_timeout_pauses_and_never_rolls_back(self):
        self.f['timeout_at'] = 'activate'
        adapter = r.Fixture(self.f)
        import reconciler as core
        result = core.reconcile(self.root, adapter, adapter, adapter, adapter,
                                core.Trust('synthetic-owner', 'synthetic-ci'), self.root / 'history.jsonl')
        self.assertEqual(result['reason'], 'effect_unknown')
        self.assertNotIn('rollback', adapter.calls)
        self.assertEqual(r.tick(self.root, self.f)['status'], 'paused_manual')

    def test_failed_rollback_is_latched(self):
        self.f['verify_ok'] = False
        self.f['rollback_verified'] = False
        self.assertEqual(r.tick(self.root, self.f)['reason'], 'rollback_unverified')
        self.assertEqual(r.tick(self.root, self.f)['status'], 'paused_manual')

    def test_changed_approval_at_switch_is_not_promoted(self):
        import reconciler as core
        class Changing(r.Fixture):
            def approval(self, base, target, pr, timeout_seconds):
                value = super().approval(base, target, pr, timeout_seconds)
                if self.calls.count('approval') > 1:
                    return core.Approval(base, C, pr, value.gate, value.authority, True)
                return value
        adapter = Changing(self.f)
        result = core.reconcile(self.root, adapter, adapter, adapter, adapter,
                                core.Trust('synthetic-owner', 'synthetic-ci'), self.root / 'history.jsonl')
        self.assertEqual(result['reason'], 'pre_switch_failure')
        self.assertNotIn('activate', adapter.calls)
        self.assertNotIn('rollback', adapter.calls)
    def test_lock(self):
        fd = os.open(self.root / 'deploy.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(r.tick(self.root, self.f)['status'], 'locked')
        finally:
            os.close(fd)
        self.assertEqual(r.tick(self.root, self.f)['status'], 'succeeded')

    def test_cli(self):
        path = self.root / 'fixture.json'
        path.write_text(json.dumps(self.f))
        cli = Path(r.__file__).with_name('reconciler_cli.py')
        seed(self.root / 'state')
        run = subprocess.run([sys.executable, str(cli), '--fixture', str(path), '--state-dir', str(self.root / 'state')], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(run.stdout)['status'], 'succeeded')
        run = subprocess.run([sys.executable, str(cli), '--state-dir', str(self.root / 'disabled')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stdout)['reason'], 'production_adapters_not_configured')

if __name__ == '__main__': unittest.main()
