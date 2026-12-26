"""The offline cutover to review terms v2, run by hand. The server never imports this.

Nothing here can tell whether the server is stopped or a backup exists, and `--writes-stopped` is only your word for
the first. The order of the steps is in docs/review-boundary.md. No original words are printed."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys

import review_migration as migration
from store import Refused, Store


def _write(files):
    """New private files, all of them or none. One that is there is never written over."""
    made = []
    try:
        for path, value in files:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            made.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(value, out, ensure_ascii=False, indent=1)
    except BaseException:
        for path in made:
            os.unlink(path)
        raise


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def _look(path):
    """A Galpi database as it is, in one transaction that cannot write. Anything else, a blank file too, is refused
    before anything is made in it. Not `mode=ro`: that cannot open a WAL database whose -wal file is gone, which is
    how a server that stopped cleanly leaves it."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not {"chats", "messages", "tasks", "events"} <= {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            raise Refused(f"갈피 데이터베이스가 아닙니다: {path}")
        yield db


def freeze(path, args):
    with _look(path):
        pass
    store = Store(path, set)
    migration.Snapshot(store).freeze()
    with closing(store._connect()) as db:
        return dict(db.execute("SELECT through_message,through_event FROM review_epoch").fetchone()) | dict(
            db.execute("SELECT COUNT(*) holds,COUNT(DISTINCT task) tasks FROM review_snapshot").fetchone())


def eligible(path, args):
    with _look(path) as db:
        migration.cut_over(db)
        rows = list(migration.eligible(db))
        words = [row | {"text": db.execute("SELECT text FROM messages WHERE id=?", (row["message"],)).fetchone()[0]}
                 for row in rows] if args.review else None
    _write([(args.manifest, rows)] + ([(args.review, words)] if args.review else []))
    return {"candidates": len(rows)}


def approval(path, args):
    rows = _read(args.manifest)
    with _look(path) as db:
        migration.check(db, rows)
    return {"items": len(rows), "approval_command": migration.approval_command(rows)}


def apply(path, args):
    rows = _read(args.manifest)
    with _look(path) as db:
        migration.cut_over(db)  # before the store is opened, which would make its tables
    receipt = migration.apply_once(Store(path, set), rows, args.approval)
    return {"applied": len(receipt["manifest"]), "approval": receipt["message"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="directory with the database")
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("freeze", help="once, before the first v2 server: keep what the old rules held")
    one.add_argument("--writes-stopped", action="store_true", required=True)
    one.set_defaults(run=freeze)
    one = sub.add_parser("eligible", help="list the frozen holds that may be retired; reads only")
    one.add_argument("--manifest", type=Path, required=True, help="new file for the list")
    one.add_argument("--review", type=Path, help="new file for the list with the original words, to read before approving")
    one.set_defaults(run=eligible)
    one = sub.add_parser("approval", help="the exact words the user sends to approve a list")
    one.add_argument("--manifest", type=Path, required=True)
    one.set_defaults(run=approval)
    one = sub.add_parser("apply", help="once: retire the holds of the approved list")
    one.add_argument("--manifest", type=Path, required=True)
    one.add_argument("--approval", type=int, required=True, help="number of the user's message with those words")
    one.add_argument("--writes-stopped", action="store_true", required=True)
    one.set_defaults(run=apply)
    args = parser.parse_args(argv)
    path = args.data / "handoff.sqlite3"
    if not path.is_file():
        sys.exit(f"no database at {path}")
    try:
        print(json.dumps(args.run(path, args), ensure_ascii=False))
    except (Refused, OSError, ValueError, sqlite3.Error) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
