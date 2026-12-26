"""For tests: a restore, a verification and a confirmation asked for as a real recovery, with everything the tools insist on."""

import json
from pathlib import Path

import backup_files


def outside(repo):
    """What someone would have kept elsewhere from this repository's last backup."""
    return backup_files.head_line(json.loads(json.loads((Path(repo) / "head.json").read_text())["body"]))


def recover(repo, into, identity=None, **said):
    if not said.get("head_pin"):
        said.setdefault("expect_head", outside(repo))
    return backup_files.restore(repo, into, identity, real_recovery=True, **said)


def verify(data, journal, checkpoint, **said):
    """Look first, then do exactly that."""
    if not said.get("head_pin"):
        said.setdefault("expect_head", outside(said["repo"]))
    seen = backup_files.verify_journal(data, journal, checkpoint, **said)
    return backup_files.verify_journal(data, journal, checkpoint, real_recovery=True, plan=seen["plan"], **said)


def confirm(data, **said):
    return backup_files.confirm(data, keep_webhooks=True, **said)
