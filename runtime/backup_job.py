"""Server-side unified daily backup job: incremental encrypted snapshots + 30-day retention into a private repo.

Local operational conventions (0700 checks, non-blocking flock with EX_TEMPFAIL=75, stale stage sweep,
public recipient only, no private age key on server, DATA opened read-only) on top of backup_files.py.
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import time

from backup_files import (
    Failed,
    InterruptedBackup,
    KEEP_DAYS,
    STAGE_PREFIX,
    backup,
    default_checkpoint,
    default_journal,
    prune,
    redact_secrets,
)


STALE_STAGE_SECONDS = 600
LOCK_NAME = ".backup-job.lock"
EX_TEMPFAIL = 75


def check_private_dir(path, label):
    """Ensure a private directory exists, is owned by current user, and is closed to group/others (0700)."""
    try:
        info = os.lstat(path)
    except OSError:
        raise Failed(f"{label} does not exist") from None
    if not stat.S_ISDIR(info.st_mode):
        raise Failed(f"{label} is not a directory")
    if info.st_uid != os.getuid():
        raise Failed(f"{label} is not owned by the current user")
    if info.st_mode & 0o077:
        raise Failed(f"{label} must not be accessible to group or others (use mode 0700)")


def sweep_stale_stages(repo, now=None):
    """Remove plaintext staging dirs left behind by a SIGKILLed run. Only our own, old, 0700 stage dirs."""
    now = time.time() if now is None else now
    swept = 0
    for entry in os.scandir(repo):
        if not entry.name.startswith(STAGE_PREFIX) or not entry.is_dir(follow_symlinks=False):
            continue
        info = entry.stat(follow_symlinks=False)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or now - info.st_mtime < STALE_STAGE_SECONDS:
            continue
        shutil.rmtree(entry.path)
        swept += 1
    return swept


def run_job(
    data,
    repo,
    recipient_file,
    *,
    journal=None,
    journal_key=None,
    checkpoint=None,
    age_bin=None,
    keep_days=KEEP_DAYS,
    apply_prune=True,
    now=None,
):
    os.umask(0o077)
    data, repo = Path(data), Path(repo)
    journal_dir = Path(journal) if journal else default_journal(data)
    checkpoint_path = Path(checkpoint) if checkpoint else default_checkpoint(data)
    check_private_dir(repo, "repo")
    if journal_dir.exists():
        check_private_dir(journal_dir, "journal")
    if checkpoint_path.parent.exists():
        check_private_dir(checkpoint_path.parent, "checkpoint parent")
    lock = os.open(repo / LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("another backup run is active") from None
        swept = sweep_stale_stages(repo, now=now)
        made = backup(
            data,
            repo,
            recipient_file=recipient_file,
            journal=journal_dir,
            journal_key=journal_key,
            checkpoint=checkpoint_path,
            age=age_bin,
        )
        pruned = None
        if apply_prune and keep_days is not None:
            pruned = prune(
                repo,
                journal_dir,
                journal_key=journal_key,
                checkpoint=checkpoint_path,
                keep_days=keep_days,
                apply=True,
                now=now,
            )
        return {"swept": swept, "backup": made, "prune": pruned}
    finally:
        os.close(lock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--recipient-file", type=Path, required=True)
    parser.add_argument("--journal", type=Path, help="external file-journal dir (default: sibling outside data/)")
    parser.add_argument("--journal-key", type=Path, help="journal key path (default: inside journal dir)")
    parser.add_argument("--checkpoint", type=Path, help="independent signed checkpoint outside data/ and repo/")
    parser.add_argument("--age-bin", type=Path, help="existing age >= 1.3 binary path")
    parser.add_argument("--keep-days", type=int, default=KEEP_DAYS, help="retention days on server repo (default: 30)")
    parser.add_argument("--no-prune", action="store_true", help="skip retention pruning after backup")
    args = parser.parse_args(argv)
    try:
        report = run_job(
            args.data,
            args.repo,
            args.recipient_file,
            journal=args.journal,
            journal_key=args.journal_key,
            checkpoint=args.checkpoint,
            age_bin=args.age_bin,
            keep_days=args.keep_days,
            apply_prune=not args.no_prune,
        )
    except InterruptedBackup as exc:
        print(f"backup_job: {redact_secrets(exc)}", file=sys.stderr)
        return 128 + exc.signum
    except BlockingIOError as exc:
        print(f"backup_job: {exc}", file=sys.stderr)
        return EX_TEMPFAIL
    except (Failed, OSError, ValueError) as exc:
        print(f"backup_job: {redact_secrets(exc)}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
