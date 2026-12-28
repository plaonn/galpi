"""Unified recovery quarantine and explicit confirmation state for Galpi.

Every restored database starts quarantined (confirmed=0):
- No webhook outbox writes, retries, or deliveries.
- No new-work link (`counted`) writes or sequence increases.
- No background watch settlement side effects.
- All pre-restore keys (`assigned`, `finished`, `message`, `due`, pre-restore `outbox`, and pre-restore live watch runs)
  are held in `recovery_old` / `recovery_runs` so old notifications never replay after confirmation.

Explicit confirmation (`confirm_restore`) is idempotent, records durable evidence, and allows at most one bounded
meaningful notification per actor for currently waiting restored work.

A restored database is an exercise unless the restore was asked for as a real recovery. An exercise never writes to a journal in use, only to a
marked copy of it (`exercise_id`), and cannot be confirmed, so it wakes no assistant.

If a restore was performed with `--journal-copy --quarantine-files`, `files_quarantined=1` stays latched independently
of `confirmed` until a trusted current live journal and independent signed checkpoint are verified.

Who the owner had hidden goes back with the records, so nothing of how assistants look is told to an assistant until the
owner has said on the screen, after this restore, who stays hidden (`looks_checked`) and the restore is confirmed. Every
restore also gets an identity of its own (`restore_id`), so that what was proposed before it can never be applied after.
"""

from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
import time


HANDED = "('요청','끝냄','다시 맡김','승계','종료 보고로 이어 씀')"

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_state(
 id INTEGER PRIMARY KEY CHECK(id=1),
 epoch INTEGER NOT NULL DEFAULT 1,
 confirmed INTEGER NOT NULL CHECK(confirmed IN (0,1)),
 restored_at INTEGER NOT NULL DEFAULT 0,
 confirmed_at INTEGER,
 snapshot TEXT NOT NULL DEFAULT '',
 journal_ident TEXT NOT NULL DEFAULT '',
 journal_n INTEGER NOT NULL DEFAULT 0,
 journal_mac TEXT NOT NULL DEFAULT '',
 files_quarantined INTEGER NOT NULL DEFAULT 0 CHECK(files_quarantined IN (0,1)),
 quarantine_reason TEXT NOT NULL DEFAULT '',
 purpose TEXT NOT NULL DEFAULT 'exercise',
 exercise_id TEXT NOT NULL DEFAULT '',
 link_generation INTEGER NOT NULL DEFAULT 0,
 restore_id TEXT NOT NULL DEFAULT '',
 looks_checked INTEGER NOT NULL DEFAULT 0 CHECK(looks_checked IN (0,1))
);
CREATE TABLE IF NOT EXISTS recovery_old(
 who TEXT NOT NULL,
 ref INTEGER NOT NULL,
 turn INTEGER NOT NULL,
 reason TEXT NOT NULL,
 PRIMARY KEY(who, ref, turn, reason)
);
CREATE TABLE IF NOT EXISTS recovery_runs(
 run_id INTEGER PRIMARY KEY,
 owner TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_notice(
 who TEXT PRIMARY KEY,
 status TEXT NOT NULL,
 reason TEXT,
 ref TEXT,
 event_id TEXT,
 sub TEXT,
 decided_at INTEGER,
 link_status TEXT NOT NULL DEFAULT 'pending',
 link_at INTEGER,
 gone TEXT NOT NULL DEFAULT '[]',
 tries INTEGER NOT NULL DEFAULT 0,
 due INTEGER
);
CREATE TABLE IF NOT EXISTS recovery_subs(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS recovery_counts(who TEXT PRIMARY KEY, n INTEGER NOT NULL, base INTEGER NOT NULL);
"""


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _ensure_columns(db):
    """Upgrade an older recovery_* schema in place if a legacy snapshot is restored."""
    db.executescript(SCHEMA)
    state_cols = {r[1] for r in db.execute("PRAGMA table_info(recovery_state)")}
    for name, ddl in (
        ("epoch", "INTEGER NOT NULL DEFAULT 1"),
        ("restored_at", "INTEGER NOT NULL DEFAULT 0"),
        ("confirmed_at", "INTEGER"),
        ("snapshot", "TEXT NOT NULL DEFAULT ''"),
        ("journal_ident", "TEXT NOT NULL DEFAULT ''"),
        ("journal_n", "INTEGER NOT NULL DEFAULT 0"),
        ("journal_mac", "TEXT NOT NULL DEFAULT ''"),
        ("files_quarantined", "INTEGER NOT NULL DEFAULT 0"),
        ("quarantine_reason", "TEXT NOT NULL DEFAULT ''"),
        ("purpose", "TEXT NOT NULL DEFAULT 'exercise'"),
        ("exercise_id", "TEXT NOT NULL DEFAULT ''"),
        ("link_generation", "INTEGER NOT NULL DEFAULT 0"),
        ("restore_id", "TEXT NOT NULL DEFAULT ''"),
        ("looks_checked", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in state_cols:
            db.execute(f"ALTER TABLE recovery_state ADD COLUMN {name} {ddl}")
            if name == "purpose":  # confirmed before there were exercises: those records are in use
                db.execute("UPDATE recovery_state SET purpose='recovery' WHERE confirmed=1")
    notice_cols = {r[1] for r in db.execute("PRAGMA table_info(recovery_notice)")}
    for name, ddl in (
        ("reason", "TEXT"),
        ("ref", "TEXT"),
        ("decided_at", "INTEGER"),
        ("link_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("link_at", "INTEGER"),
        ("gone", "TEXT NOT NULL DEFAULT '[]'"),
        ("tries", "INTEGER NOT NULL DEFAULT 0"),
        ("due", "INTEGER"),
    ):
        if name not in notice_cols:
            db.execute(f"ALTER TABLE recovery_notice ADD COLUMN {name} {ddl}")


def ensure_schema(db):
    _ensure_columns(db)


def is_quarantined(db):
    """True while a restored database is awaiting explicit confirmation."""
    if "recovery_state" not in _tables(db):
        return False
    row = db.execute("SELECT confirmed FROM recovery_state WHERE id=1").fetchone()
    return row is not None and row[0] == 0


def files_quarantined(db):
    """True while attached files are quarantined pending verification of a trusted current journal + checkpoint."""
    if "recovery_state" not in _tables(db):
        return False
    cols = {r[1] for r in db.execute("PRAGMA table_info(recovery_state)")}
    if "files_quarantined" not in cols:
        return False
    row = db.execute("SELECT files_quarantined FROM recovery_state WHERE id=1").fetchone()
    return bool(row and row[0])


def _state(db):
    """The restore as it is recorded, by column; None for records never put back."""
    if "recovery_state" not in _tables(db):
        return None
    cursor = db.execute("SELECT * FROM recovery_state WHERE id=1")
    row = cursor.fetchone()
    return None if row is None else dict(zip([c[0] for c in cursor.description], row))


def restore_key(db):
    """What tells the latest restore of these records from every other; None for records never put back."""
    state = _state(db)
    return None if state is None else f"{state.get('link_generation', 0)}:{state.get('restore_id', '')}"


def looks_held(db):
    """Why assistants may not be told how others look: "owner" until the owner has said who stays hidden, then "confirm" while
    the restore itself is not confirmed. None once both are done, and for records never put back."""
    state = _state(db)
    if state is None:
        return None
    if not state.get("looks_checked"):
        return "owner"
    return None if state["confirmed"] else "confirm"


def mark_looks_checked(db):
    """In the caller's transaction. Records an earlier program put back have no place for it yet."""
    if "looks_checked" not in {r[1] for r in db.execute("PRAGMA table_info(recovery_state)")}:
        db.execute("ALTER TABLE recovery_state ADD COLUMN looks_checked INTEGER NOT NULL DEFAULT 0")
    db.execute("UPDATE recovery_state SET looks_checked=1 WHERE id=1")


def exercise_mark(db):
    """None for records in use; for a restore exercise the mark of the one journal copy it may use ("" when it has none, which no journal carries)."""
    if "recovery_state" not in _tables(db) or "purpose" not in {r[1] for r in db.execute("PRAGMA table_info(recovery_state)")}:
        return None
    row = db.execute("SELECT purpose,exercise_id FROM recovery_state WHERE id=1").fetchone()
    return None if row is None or row[0] == "recovery" else row[1]


def bind_exercise(db, mark):
    db.execute("UPDATE recovery_state SET exercise_id=? WHERE id=1 AND purpose='exercise'", (mark,))


def link_number(db, who, count, wrap):
    """What /new/<key> answers for a count. After a confirmed restore the first new thing moves it into a range of that restore alone, so that it
    cannot come out equal to a number the assistant saw before the records went back. Until then it stays where the copy left it."""
    state = db.execute("SELECT confirmed,link_generation FROM recovery_state WHERE id=1").fetchone()
    if not state:
        return count % wrap
    kept = db.execute("SELECT n,base FROM recovery_counts WHERE who=?", (who,)).fetchone() or (0, 0)
    return (state[1] * wrap if state[0] and count > kept[0] else kept[1]) + count % wrap


def prepare_restore(
    path,
    *,
    snapshot="",
    journal_ident="",
    journal_n=0,
    journal_mac="",
    files_quarantined=False,
    quarantine_reason="",
    real_recovery=False,
    exercise_id="",
    now=None,
):
    """Freeze all pre-restore notification keys and live watches before any runtime process opens the database."""
    at = int(time.time()) if now is None else int(now)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        _ensure_columns(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            prev = db.execute("SELECT epoch,link_generation FROM recovery_state WHERE id=1").fetchone()
            epoch = (int(prev[0]) + 1) if prev else 1
            shown = []
            if "counted" in _tables(db):
                for who, n in db.execute("SELECT who,COUNT(*) FROM counted GROUP BY who").fetchall():
                    shown.append((who, n, link_number(db, who, n, 1000) - n % 1000))
            db.execute("DELETE FROM recovery_counts")
            db.executemany("INSERT INTO recovery_counts VALUES(?,?,?)", shown)
            generation = max(at, int(prev[1]) + 1 if prev else 1)
            db.execute("DELETE FROM recovery_state")
            db.execute("DELETE FROM recovery_old")
            db.execute("DELETE FROM recovery_runs")
            db.execute("DELETE FROM recovery_notice")
            db.execute(
                "INSERT INTO recovery_state(id,epoch,confirmed,restored_at,confirmed_at,snapshot,journal_ident,journal_n,journal_mac,"
                "files_quarantined,quarantine_reason,purpose,exercise_id,link_generation,restore_id) VALUES(1,?,0,?,NULL,?,?,?,?,?,?,?,?,?,?)",
                (epoch, at, snapshot, journal_ident, int(journal_n), journal_mac, int(bool(files_quarantined)), quarantine_reason if files_quarantined else "",
                 "recovery" if real_recovery else "exercise", "" if real_recovery else exercise_id, generation, secrets.token_hex(16)),
            )
            tables = _tables(db)
            actors = set()

            if "tasks" in tables:
                # 1. Open tasks: assigned turns (whether acked or unacked)
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT holder,id,turn,'assigned' FROM tasks WHERE state='open' AND holder IS NOT NULL AND holder<>'user'"
                )
                # 2. Open acked tasks already due at restore time (future next_check is evaluated at confirm_restore boundary, never suppressed indefinitely)
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT holder,id,next_check,'due' FROM tasks"
                    " WHERE state='open' AND holder IS NOT NULL AND holder<>'user'"
                    " AND acked_at IS NOT NULL AND next_check IS NOT NULL AND next_check<=?",
                    (at,),
                )
                # 3. Closed tasks finished by somebody other than the requester
                if "events" in tables:
                    last_actor = f"(SELECT actor FROM events WHERE ref='T-'||tasks.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
                    db.execute(
                        "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                        f" SELECT requester,id,turn,'finished' FROM tasks WHERE state='closed' AND requester<>'user'"
                        f" AND (requester<>worker OR COALESCE({last_actor}, '')<>requester)"
                    )
                else:
                    db.execute(
                        "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                        " SELECT requester,id,turn,'finished' FROM tasks WHERE state='closed' AND requester<>'user' AND requester<>worker"
                    )
                for (who,) in db.execute("SELECT DISTINCT holder FROM tasks WHERE state='open' AND holder IS NOT NULL AND holder<>'user'"):
                    actors.add(who)
                if "events" in tables:
                    seen_expr = "COALESCE((SELECT event FROM seen WHERE who=tasks.requester), 0)" if "seen" in tables else "0"
                    last_id = f"(SELECT id FROM events WHERE ref='T-'||tasks.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
                    last_actor = f"(SELECT actor FROM events WHERE ref='T-'||tasks.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
                    for (who,) in db.execute(
                        f"SELECT DISTINCT requester FROM tasks WHERE state='closed' AND requester<>'user'"
                        f" AND COALESCE({last_actor}, '')<>requester AND COALESCE({last_id}, 0)>{seen_expr}"
                    ):
                        actors.add(who)

            if {"chats", "messages"} <= tables:
                # 4. Unhandled user messages waiting for an assistant
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT c.who,m.id,0,'message' FROM messages m JOIN chats c ON c.id=m.chat"
                    " WHERE m.sender='user' AND m.handled_at IS NULL AND c.who<>'user'"
                )
                for (who,) in db.execute(
                    "SELECT DISTINCT c.who FROM messages m JOIN chats c ON c.id=m.chat"
                    " WHERE m.sender='user' AND m.handled_at IS NULL AND c.who<>'user'"
                ):
                    actors.add(who)

            if {"chats", "tasks", "events", "steps", "step_log"} <= tables:
                # Leftover steps of branches (branches.Branch.orphans) are told of under the time of one of these records:
                # none of the times there now is told of again.
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT c.who,c.id,l.at,'orphan' FROM step_log l JOIN chats c ON c.id=l.chat"
                    " UNION SELECT c.who,c.id,e.at,'orphan' FROM chats c"
                    " JOIN (SELECT chat,id task FROM tasks UNION SELECT chat,task FROM steps WHERE task IS NOT NULL) t ON t.chat=c.id"
                    " JOIN events e ON e.ref='T-'||t.task AND e.action='끝냄'"
                )

            if "runs" in tables:
                # 5. Live watch runs: held from settling while quarantined, and any downtime task spawned on post-confirm settle
                #    is folded into recovery_old so it never bursts individual notifications.
                db.execute("INSERT OR IGNORE INTO recovery_runs(run_id,owner) SELECT id,owner FROM runs WHERE ended_at IS NULL")
                for (who,) in db.execute("SELECT DISTINCT owner FROM runs WHERE ended_at IS NULL AND owner<>'user'"):
                    actors.add(who)

            # Subscriptions may have been ended or given another secret since: held until made again, or kept knowingly at confirm.
            db.execute("DELETE FROM recovery_subs")
            if "subs" in tables:
                db.execute("INSERT INTO recovery_subs(id) SELECT id FROM subs")

            if {"subs", "outbox"} <= tables:
                # 6. Pre-restore outbox entries: record every key and disarm stale due times so nothing replays.
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT s.who,o.ref,o.turn,o.reason FROM outbox o JOIN subs s ON s.id=o.sub"
                )
                db.execute("UPDATE outbox SET due=NULL WHERE due IS NOT NULL")
                if "reminders" in tables:
                    db.execute("UPDATE reminders SET due=NULL WHERE due IS NOT NULL")

            for who in sorted(actors):
                db.execute(
                    "INSERT INTO recovery_notice(who,status,link_status) VALUES(?,'pending','pending')",
                    (who,),
                )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def confirm_restore(path, *, now=None, keep_webhooks=False):
    """Explicitly and idempotently confirm a restored database. Does NOT lift file quarantine.
    keep_webhooks: go on using the subscriptions the copy holds, instead of waiting for each assistant to subscribe again."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("restored database does not exist")
    at = int(time.time()) if now is None else int(now)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        if "recovery_state" not in _tables(db):
            raise ValueError("no restoration recorded")
        _ensure_columns(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT * FROM recovery_state WHERE id=1").fetchone()
            if row is None:
                raise ValueError("no restoration recorded")
            if row["purpose"] != "recovery":
                raise ValueError("this is a restore exercise: confirming would wake the real assistants; restore with --real-recovery for a real recovery")
            if keep_webhooks:
                db.execute("DELETE FROM recovery_subs")
            held_webhooks = db.execute("SELECT COUNT(*) FROM recovery_subs").fetchone()[0]
            if row["confirmed"] == 1:
                db.execute("COMMIT")
                return {
                    "confirmed": True,
                    "already_confirmed": True,
                    "held_webhooks": held_webhooks,
                    "confirmed_at": row["confirmed_at"],
                    "epoch": row["epoch"],
                    "files_quarantined": bool(row["files_quarantined"]),
                }
            boundary = max(int(row["restored_at"] or 0), at)
            tables = _tables(db)
            if "tasks" in tables:
                # Hold only due notifications already reached by confirm time; future next_check remains live after confirm.
                db.execute(
                    "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason)"
                    " SELECT holder,id,next_check,'due' FROM tasks"
                    " WHERE state='open' AND holder IS NOT NULL AND holder<>'user'"
                    " AND acked_at IS NOT NULL AND next_check IS NOT NULL AND next_check<=?",
                    (boundary,),
                )
                db.execute(
                    "INSERT OR IGNORE INTO recovery_notice(who,status,link_status)"
                    " SELECT DISTINCT holder,'pending','pending' FROM tasks"
                    " WHERE state='open' AND holder IS NOT NULL AND holder<>'user'"
                    " AND acked_at IS NOT NULL AND next_check IS NOT NULL AND next_check<=?",
                    (boundary,),
                )
            # Settle only pre-restore watch runs already expired/unhealthy by confirm time, then clear recovery_runs
            # so healthy runs notify normally on any future post-confirm failure or expiry.
            from store import Store
            Store.settle_pre_restore(db, boundary)
            db.execute("UPDATE recovery_state SET confirmed=1, confirmed_at=? WHERE id=1 AND confirmed=0", (at,))
            db.execute("COMMIT")
            return {
                "confirmed": True,
                "already_confirmed": False,
                "held_webhooks": held_webhooks,
                "confirmed_at": at,
                "epoch": row["epoch"],
                "files_quarantined": bool(row["files_quarantined"]),
            }
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def clear_file_quarantine(db, *, journal_ident, journal_n, journal_mac):
    """Clear file quarantine inside the caller's transaction after a trusted live journal + checkpoint is verified."""
    if not db.in_transaction:
        _ensure_columns(db)
    if db.execute("SELECT 1 FROM recovery_state WHERE id=1").fetchone():
        db.execute(
            "UPDATE recovery_state SET files_quarantined=0, quarantine_reason='',"
            " journal_ident=?, journal_n=?, journal_mac=? WHERE id=1",
            (journal_ident, int(journal_n), journal_mac),
        )


def restore_status(path):
    """Return structured durable recovery status for a restored database."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("restored database does not exist")
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        if "recovery_state" not in _tables(db):
            raise ValueError("no restoration recorded")
        _ensure_columns(db)
        state = db.execute("SELECT * FROM recovery_state WHERE id=1").fetchone()
        if state is None:
            raise ValueError("no restoration recorded")
        held = db.execute("SELECT COUNT(*) FROM recovery_old").fetchone()[0]
        runs = db.execute("SELECT COUNT(*) FROM recovery_runs").fetchone()[0]
        notices = [
            {
                "who": r["who"],
                "status": r["status"],
                "reason": r["reason"],
                "ref": r["ref"],
                "event_id": r["event_id"],
                "sub": r["sub"],
                "decided_at": r["decided_at"],
                "link_status": r["link_status"],
                "link_at": r["link_at"],
                "tries": r["tries"],
                "due": r["due"],
            }
            for r in db.execute("SELECT * FROM recovery_notice ORDER BY who")
        ]
        return {
            "state": "confirmed" if state["confirmed"] else "awaiting confirmation",
            "confirmed": bool(state["confirmed"]),
            "epoch": state["epoch"],
            "restored_at": state["restored_at"],
            "confirmed_at": state["confirmed_at"],
            "snapshot": state["snapshot"],
            "journal_ident": state["journal_ident"],
            "journal_n": state["journal_n"],
            "journal_mac": state["journal_mac"],
            "files_quarantined": bool(state["files_quarantined"]),
            "quarantine_reason": state["quarantine_reason"],
            "purpose": state["purpose"],
            "looks_checked": bool(state["looks_checked"]),
            "held_webhooks": db.execute("SELECT COUNT(*) FROM recovery_subs WHERE id IN (SELECT id FROM subs)").fetchone()[0] if "subs" in _tables(db) else 0,
            "held_keys": held,
            "pre_restore_runs": runs,
            "notices": notices,
        }
