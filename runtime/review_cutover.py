"""The offline cutover to review terms v2, run by hand. The server never imports this.

Nothing here can tell whether the server is stopped or a backup exists, and `--writes-stopped` is only your word for
the first. The order of the steps is in docs/review-boundary.md. No original words are printed."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import review_migration as migration
from store import Refused, Store


class _Reading(Store):
    """What the list needs of a store while nothing may be written: its lookups, with no connection and no schema of its own."""
    def __init__(self):
        pass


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
    return {"items": len(rows), "card": migration.approval_card(rows)}


def apply(path, args):
    rows = _read(args.manifest)
    with _look(path) as db:
        migration.cut_over(db)  # before the store is opened, which would make its tables
    receipt = migration.apply_once(Store(path, set), rows, args.decision)
    return {"applied": len(receipt["manifest"]), "decision": receipt["decision"]}


def status(path, args):
    with _look(path) as db:
        return migration.remaining(db)


def form_list(path, args):
    """Reads only. The list has what can be moved as it is and, of the rest, why it stays."""
    with _look(path) as db:
        found = [x for x in migration.forms(_Reading(), db)
                 if args.owner in (None, x["owner"]) and (not args.task or x["task"] in args.task)]
        words = [x | {"text": json.loads(db.execute("SELECT evidence FROM review_snapshot WHERE basis=?", (x["basis"],)).fetchone()[0])["text"]}
                 for x in found] if args.review else None
        left = migration.remaining(db)
    _write([(args.manifest, found)] + ([(args.review, words)] if args.review else []))
    stays = Counter(x["why"] for x in found if x["kind"] == "stays")
    return {"items": len(found) - sum(stays.values()), "owners": sorted({x["owner"] for x in found}), "stays": dict(stays), "remaining": left}


def form_approval(path, args):
    rows = _read(args.manifest)
    with _look(path) as db:
        migration.check_forms(_Reading(), db, rows)
    return {"items": sum(x["kind"] != "stays" for x in rows), "card": migration.form_card(rows)}


def _apart(path, backup):
    """A backup is a file of its own. The database under another name, or a name SQLite uses beside it, is refused:
    either would leave no copy of the records as they were while the command went on as if there were one."""
    db = path.resolve()
    for own in [db] + [db.with_name(db.name + end) for end in ("-journal", "-wal", "-shm")]:
        if (str(backup.resolve()).casefold() == str(own).casefold()  # one file on a disk that ignores case
                or backup.exists() and own.exists() and os.path.samefile(backup, own)):
            raise Refused(f"백업 경로가 지금 데이터베이스나 그 보조 파일입니다. 따로 둘 파일 경로를 쓰세요: {backup}")


def _copy(source, target):
    with closing(sqlite3.connect(source)) as one, closing(sqlite3.connect(target)) as other:
        one.backup(other)


def _keep(path, backup):
    """The file as it is now, at `backup`: whole or not there, so a command that died leaves nothing half made. One that
    is there already is taken only if it holds exactly these records, as an earlier try that changed nothing left it."""
    if backup.exists():
        with _look(path) as now, _look(backup) as kept:
            if migration.rows(now) != migration.rows(kept):
                raise Refused(f"지금 파일과 다른 백업이 이미 있습니다. 덮어쓰지 않으니 다른 경로를 쓰세요: {backup}")
        return False
    fd, temp = tempfile.mkstemp(prefix=".keep-", dir=backup.parent)  # 0600
    os.close(fd)
    try:
        _copy(path, temp)
        with open(temp, "rb+") as done:
            os.fsync(done.fileno())
        os.link(temp, backup)  # never over a file that is there
    finally:
        os.unlink(temp)
    return True


def _restorable(path, backup):
    if not backup.is_file():
        return False
    with _look(path) as now, _look(backup) as before:
        return migration.only_that_move(now, before)


def form_apply(path, args):
    _apart(path, args.backup)
    rows = _read(args.manifest)
    if migration.has_non_message(rows) and not getattr(args, "readers_upgraded", False):
        raise Refused("비원문(작업 칸·결정·사건) 이관은 이전 서버(8c67a236)가 순서 위치를 (0,0,0)으로 다르게 읽습니다. "
                      "모든 서버를 새 버전으로 교체하고 쓰기를 멈춘 뒤 --readers-upgraded와 함께 실행하세요.")
    with _look(path) as db:
        migration.cut_over(db)
        done = (db.execute("SELECT 1 FROM sqlite_master WHERE name='review_batches'").fetchone()
                and db.execute("SELECT 1 FROM review_batches WHERE manifest_hash=?", (migration.rv.digest(migration.canonical(rows)),)).fetchone())
    made = not done and _keep(path, args.backup)  # the file as it is now, before anything of this command touches it
    try:
        receipt = migration.apply_forms(Store(path, set), rows, args.decision)
    except Refused:  # said before anything was committed, so this copy is of no use; after any other end it stays
        if made:
            os.unlink(args.backup)
        raise
    return {"applied": sum(x["kind"] != "stays" for x in receipt["manifest"]), "decision": receipt["decision"], "already": bool(done),
            "restorable": _restorable(path, args.backup)}


def form_restore(path, args):
    """Puts back the copy `form-apply` made, only while the file is that copy and the one committed move. What was written
    since is never written over. Nothing but the two files is needed, so it works however the apply ended."""
    _apart(path, args.backup)
    if not args.backup.is_file():
        raise Refused("백업 파일이 없습니다.")
    with _look(path) as now, _look(args.backup) as before:
        if migration.rows(now) == migration.rows(before):
            return {"restored": False, "already": True}
        if not migration.only_that_move(now, before):
            raise Refused("이 백업 뒤에 이행 말고도 바뀐 기록이 있거나 이 백업의 이행이 아니어서 되돌리지 않았습니다. 지금 파일을 보존하고 별도 복구 계획을 검토하세요.")
    _copy(args.backup, path)
    return {"restored": True}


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
    one = sub.add_parser("approval", help="the decision card the assistant puts to the user for a list")
    one.add_argument("--manifest", type=Path, required=True)
    one.set_defaults(run=approval)
    one = sub.add_parser("apply", help="retire the holds of one approved list, once")
    one.add_argument("--manifest", type=Path, required=True)
    one.add_argument("--decision", required=True, help="D-number of the card the user answered")
    one.add_argument("--writes-stopped", action="store_true", required=True)
    one.set_defaults(run=apply)
    one = sub.add_parser("status", help="what still needs an old reader of the server; reads only")
    one.set_defaults(run=status)
    one = sub.add_parser("form-list", help="once: list the old-form records that can be moved to the present form; reads only")
    one.add_argument("--manifest", type=Path, required=True, help="new file for the list")
    one.add_argument("--review", type=Path, help="new file with the original words and why the others stay")
    one.add_argument("--owner", help="the list of one assistant: a card approves only its own")
    one.add_argument("--task", action="append", help="only this piece of work, whole; may be given again")
    one.set_defaults(run=form_list)
    one = sub.add_parser("form-approval", help="the decision card for such a list")
    one.add_argument("--manifest", type=Path, required=True)
    one.set_defaults(run=form_approval)
    one = sub.add_parser("form-apply", help="move one approved list, once")
    one.add_argument("--manifest", type=Path, required=True)
    one.add_argument("--decision", required=True, help="D-number of the card the user answered")
    one.add_argument("--backup", type=Path, required=True, help="new file for the database as it is before")
    one.add_argument("--writes-stopped", action="store_true", required=True)
    one.add_argument("--readers-upgraded", action="store_true", help="confirm no pre-upgrade server (e.g. 8c67a236) will open this file after non-message migration")
    one.set_defaults(run=form_apply)
    one = sub.add_parser("form-restore", help="put that file back, if nothing was written since")
    one.add_argument("--backup", type=Path, required=True)
    one.add_argument("--writes-stopped", action="store_true", required=True)
    one.set_defaults(run=form_restore)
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
