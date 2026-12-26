"""Synthetic adapters and one-shot CLI for the generic reconciler; never touches a service."""
import argparse
import json
from pathlib import Path
import reconciler as core


class Fixture:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def main_sha(self, timeout_seconds):
        self.calls.append('main')
        return self.value['main_sha']

    def running(self, timeout_seconds):
        self.calls.append('running')
        return core.Running(self.value['running_sha'], self.value['running_build'],
                            self.value['service'] == 'healthy', self.value.get('idle') is True,
                            self.value.get('previous_artifact_intact') is True)

    def maintenance(self, timeout_seconds):
        return self.value['maintenance']

    def compare(self, base, target, timeout_seconds):
        self.calls.append('compare')
        c = self.value['comparison']
        return core.Comparison(c['base'], c['head'], c['complete'],
            tuple(core.PullRequest(p['number'], tuple(p['paths']), p['gate']) for p in c['prs']))

    def check(self, target, timeout_seconds):
        self.calls.append('check')
        c = self.value['ci']
        return core.Check(c['sha'], c['name'], c['status'], c['conclusion'], c['issuer'])

    def approval(self, base, target, pr, timeout_seconds):
        self.calls.append('approval')
        p = next(p for p in self.value['comparison']['prs'] if p['number'] == pr)
        return core.Approval(p['gate_base_sha'], p['gate_target_sha'], pr, p['gate'],
                             p['authority'], p.get('valid') is True)

    def prepare(self, target, build, prs, timeout_seconds):
        self.calls.append('prepare')
        if self.value.get('timeout_at') == 'prepare': raise TimeoutError()
        return self.value.get('prepare_ok') is True

    def activate(self, target, build, timeout_seconds):
        self.calls.append('activate')
        if self.value.get('timeout_at') == 'activate': raise TimeoutError()
        return self.value.get('activate_ok') is True

    def verify(self, target, build, timeout_seconds):
        self.calls.append('verify')
        if self.value.get('timeout_at') == 'verify': raise TimeoutError()
        return self.value.get('verify_ok') is True

    def rollback(self, previous, failed_build, timeout_seconds):
        self.calls.append('rollback')
        if self.value.get('timeout_at') == 'rollback': raise TimeoutError()
        return self.value.get('rollback_ok') is True

    def verify_rollback(self, previous, timeout_seconds):
        self.calls.append('verify_rollback')
        return self.value.get('rollback_verified') is True


def tick(root, fixture):
    adapter = Fixture(fixture)
    return core.reconcile(Path(root), adapter, adapter, adapter, adapter,
                          core.Trust('synthetic-owner', 'synthetic-ci'), Path(root) / 'history.jsonl')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(tick(args.state_dir, json.loads(args.fixture.read_text())), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, core.version_info.VersionMetadataError):
        print(json.dumps({'status': 'error', 'reason': 'invalid_or_unavailable_fixture_state'}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
