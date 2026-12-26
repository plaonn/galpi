"""Fail-closed reconciliation engine; adapters must be trusted and deadline-bound.

No network or production deploy adapter is included. See docs/reconciler.md.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Protocol
from uuid import uuid4

import version_info

SHA = re.compile(r'[0-9a-f]{40}\Z')
# Includes the deployer's own code, the records it trusts and what CI runs: none of these may deploy itself.
PROTECTED = re.compile(r'(?:runtime/(?:oauth|grants|admin|store|journal|version_info|pull_backups|backup[^/]*|recovery[^/]*|reconciler[^/]*)\.py'
                       r'|runtime/requirements[^/]*|(?:\.github|scripts)/.*)\Z')
RISK_PATH = re.compile(r'(?:^|[/_.-])(?:auth|oauth|schema|migration|migrations|backup|recovery|deploy|deployment)(?:[/_.-]|$)', re.I)


@dataclass(frozen=True)
class Running:
    sha: str
    build_id: str
    healthy: bool
    idle: bool
    previous_artifact_intact: bool


@dataclass(frozen=True)
class PullRequest:
    number: int
    paths: tuple[str, ...]
    gate: dict


@dataclass(frozen=True)
class Comparison:
    base: str
    target: str
    complete: bool
    prs: tuple[PullRequest, ...]


@dataclass(frozen=True)
class Check:
    sha: str
    name: str
    status: str
    conclusion: str
    issuer: str


@dataclass(frozen=True)
class Approval:
    base: str
    target: str
    pr: int
    gate: dict
    authority: str
    valid: bool


class GitHubReader(Protocol):
    # All calls enforce timeout_seconds in the adapter and raise on uncertainty.
    def main_sha(self, timeout_seconds: int) -> str: ...
    def compare(self, base: str, target: str, timeout_seconds: int) -> Comparison: ...
    def check(self, target: str, timeout_seconds: int) -> Check: ...


class ApprovalReader(Protocol):
    # Must authenticate a configured authority; PR-provided text is not authority.
    def approval(self, base: str, target: str, pr: int, timeout_seconds: int) -> Approval: ...


class ServiceReader(Protocol):
    def running(self, timeout_seconds: int) -> Running: ...
    def maintenance(self, timeout_seconds: int) -> bool: ...


class Deployer(Protocol):
    # Implements the independently reviewed local deployment procedure, never shell text.
    # Timeout or loss of acknowledgement means unknown effects and must raise.
    # activate=False certifies that no switch occurred; otherwise it must raise.
    def prepare(self, target: str, build: str, prs: list[int], timeout_seconds: int) -> bool: ...
    def activate(self, target: str, build: str, timeout_seconds: int) -> bool: ...
    def verify(self, target: str, build: str, timeout_seconds: int) -> bool: ...
    def rollback(self, previous: Running, failed_build: str, timeout_seconds: int) -> bool: ...
    def verify_rollback(self, previous: Running, timeout_seconds: int) -> bool: ...


@dataclass(frozen=True)
class Trust:
    approval_authority: str
    ci_issuer: str


class KnownFailure(Exception):
    pass


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_state(path, state):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.reconciler-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(state, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def history(build, sha, previous, prs, start, end, outcome, rollback=None):
    return {'schema_version': 1, 'record_id': uuid4().hex, 'build_id': build,
            'channel': 'personal', 'personal': {'full_sha': sha, 'previous_sha': previous, 'included_prs': prs},
            'oci': None, 'deployed': {'outcome': outcome, 'started_at': start,
              'succeeded_at': end if outcome == 'succeeded' else None, 'ended_at': end},
            'rollback': rollback or {'is_rollback': False}}


def _gate(pr, base, target, approvals, trust, comparison=None):
    if type(pr.number) is not int or pr.number < 1 or not pr.paths:
        return False
    if any(not isinstance(p, str) or not p or p.startswith('/') or '..' in p.split('/') or PROTECTED.fullmatch(p) or RISK_PATH.search(p) for p in pr.paths):
        return False
    gate = {'schema_version': 1, 'pr': pr.number, 'deploy_gate': 'auto', 'risk_classes': [],
            'schema_change': 'none', 'rollback_mode': 'code_only', 'blocked': False}
    if (not isinstance(pr.gate, dict) or type(pr.gate.get('schema_version')) is not int
        or type(pr.gate.get('pr')) is not int or type(pr.gate.get('blocked')) is not bool or pr.gate != gate):
        return False
    if comparison is not None and hasattr(approvals, 'approval_for_comparison'):
        a = approvals.approval_for_comparison(comparison, pr.number, 10)
    else:
        a = approvals.approval(base, target, pr.number, 10)
    return (isinstance(a, Approval) and a.valid is True and a.authority == trust.approval_authority
            and a.base == base and a.target == target and type(a.pr) is int and a.pr == pr.number
            and isinstance(a.gate, dict) and type(a.gate.get('schema_version')) is int
            and type(a.gate.get('pr')) is int and type(a.gate.get('blocked')) is bool and a.gate == gate)


def reconcile(root: Path, github: GitHubReader, approvals: ApprovalReader,
              service: ServiceReader, deployer: Deployer, trust: Trust, history_path: Path) -> dict:
    """Execute one serialized tick; all mutable effects are delegated to trusted adapters."""
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = version_info._open_lock_file(root / 'deploy.lock')
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'status': 'locked'}
        state_path = root / 'state.json'
        if state_path.exists():
            state = json.loads(state_path.read_text())
            if not isinstance(state, dict) or state.get('schema') != 1 or not isinstance(state.get('failed'), list):
                raise ValueError('invalid state')
        else:
            state = {'schema': 1, 'failed': []}
        def finish(status, reason=None, **kwargs):
            state.update(status=status, reason=reason, **kwargs)
            write_state(state_path, state)
            return dict(state)
        if state.get('status') in ('deploying', 'paused_manual'):
            return finish('paused_manual', 'unfinished_or_uncertain_attempt')
        if not trust.approval_authority or not trust.ci_issuer:
            return finish('blocked', 'trust_not_configured')
        try:
            current = service.running(10)
            if service.maintenance(10) is not False or not isinstance(current, Running) or current.healthy is not True or current.idle is not True:
                return finish('skipped', 'maintenance_or_unhealthy')
            target = github.main_sha(10)
            if not isinstance(target, str) or not SHA.fullmatch(target) or not isinstance(current.sha, str) or not SHA.fullmatch(current.sha):
                return finish('blocked', 'unknown_version_or_main')
            if target == current.sha:
                return finish('same_sha')
            if state.get('last_success_sha') == target:
                return finish('paused_manual', 'running_receipt_disagrees', target=target)
            if target in state['failed']:
                return finish('blocked', 'previous_failure', target=target)
            comp = github.compare(current.sha, target, 30)
            if (not isinstance(comp, Comparison) or comp.complete is not True or comp.base != current.sha
                    or comp.target != target or not comp.prs or any(not isinstance(p, PullRequest) for p in comp.prs)):
                return finish('blocked', 'incomplete_range', target=target)
            prs = [p.number for p in comp.prs]
            if len(set(prs)) != len(prs) or any(not _gate(p, current.sha, target, approvals, trust, comp) for p in comp.prs):
                return finish('blocked', 'gate_or_protected_path', target=target)
            ci = github.check(target, 10)
            if ci != Check(target, 'regression', 'completed', 'success', trust.ci_issuer):
                return finish('blocked', 'ci_not_exact_success', target=target)
            if current.previous_artifact_intact is not True or not version_info.RE_BUILD_ID.fullmatch(current.build_id):
                return finish('blocked', 'previous_artifact_unknown', target=target)
            handle, stat_result = version_info._open_regular_readonly(history_path, 'history_file')
            with handle:
                if stat_result.st_size == 0:
                    return finish('blocked', 'history_unverified', target=target)
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b'\n':
                    return finish('blocked', 'history_unverified', target=target)
            entries = version_info.load_history_file(history_path)
            latest = next((entry for entry in entries if entry['interval']['is_latest_active']), None)
            if (latest is None or latest['build_id'] != current.build_id
                    or not latest['personal'] or latest['personal']['full_sha'] != current.sha
                    or any(entry['deployed']['outcome'] == 'failed' and entry['_ended_dt'] is None
                           and entry['sequence'] > latest['sequence'] for entry in entries)):
                return finish('blocked', 'history_unverified', target=target)
        except Exception:
            return finish('blocked', 'observation_unavailable')
        start, build = utc(), 'reconcile-' + uuid4().hex
        # Journal before invoking any effect. Interrupted or uncertain attempts never auto-retry.
        finish('deploying', target=target, build=build, started_at=start)
        switched = False
        try:
            if deployer.prepare(target, build, prs, 600) is not True:
                raise KnownFailure('prepare_failed')
            # Invalidate stale observations immediately before switching.
            if (github.main_sha(10) != target or service.maintenance(10) is not False
                or service.running(10) != current or github.check(target, 10) != ci
                or github.compare(current.sha, target, 30) != comp
                or any(not _gate(p, current.sha, target, approvals, trust, comp) for p in comp.prs)):
                raise KnownFailure('pre_switch_recheck_failed')
            if deployer.activate(target, build, 60) is not True:
                raise KnownFailure('activation_failed')
            switched = True
            if deployer.verify(target, build, 30) is not True:
                raise KnownFailure('health_failed')
            end = utc()
            version_info.append_history_record(history_path, history(build, target, current.sha, prs, start, end, 'succeeded'))
            return finish('succeeded', target=target, last_success_sha=target, included_prs=prs)
        except Exception as error:
            # A timeout or exception may conceal an in-flight operation: never guess or retry.
            state['failed'].append(target)
            if not isinstance(error, KnownFailure):
                return finish('paused_manual', 'effect_unknown', target=target)
            end = utc()
            try:
                # A post-switch failure remains uncertain until a later verified
                # rollback record; a crash must not claim the old build is serving.
                version_info.append_history_record(history_path, history(build, target, current.sha, prs, start, None if switched else end, 'failed'))
                if not switched:
                    return finish('failed', 'pre_switch_failure', target=target)
                # For a known failure, rollback still needs the adapter's verified receipt.
                if deployer.rollback(current, build, 60) is not True or deployer.verify_rollback(current, 30) is not True:
                    return finish('paused_manual', 'rollback_unverified', target=target)
                rollback = {'is_rollback': True, 'from_build_id': build, 'to_build_id': current.build_id, 'reason_code': 'deploy_failed'}
                version_info.append_history_record(history_path, history(current.build_id, current.sha, target, [], end, utc(), 'succeeded', rollback))
                return finish('rolled_back', 'deployment_failed', target=target)
            except Exception:
                return finish('paused_manual', 'rollback_or_history_uncertain', target=target)
    finally:
        os.close(fd)
