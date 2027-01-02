"""Shared record between personal assistants: tasks, memos, watches and user contacts.

Tasks carry responsibility. Every turn is ack -> done, and a task closes when no turn is left.
Memos and watches are long-lived and create a task only when somebody has to act.
Nothing here pushes: expiry and missed checks are derived on every call. hooks.py tells assistants what is waiting.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import sqlite3
import time

from changes import Changes
import latency
from reader import Reader
import recovery

USER = "user"  # takes part as a requester and reviewer; never a registered assistant
SUCCESSION_SOURCE = "web_ui"
SUCCESSION_ONCE = re.compile(r"[0-9a-f]{32}")
SUCCESSION_BASIS = re.compile(r"[0-9a-f]{64}")
KST = timezone(timedelta(hours=9))
UNACKED_STALL = 24 * 3600  # provisional: no usage data yet
REPLY_STALL = 3600  # provisional: what the user asked for and nobody took or answered
CONTACT_WINDOW = 30 * 86400  # provisional: no usage data yet
RESULT_WINDOW = 7 * 86400  # provisional: no usage data yet
SHORT = 100  # letters: what a reviewer reads first has to fit in a glance
LOOK = "결과를 확인하고 수락하거나 돌려보내기"  # what anybody does with any result: assistants are told, the user has the buttons
REPAIR = "조회 실패 원인을 확인하고 복구"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, goal TEXT NOT NULL, done_when TEXT NOT NULL,
 requester TEXT NOT NULL, worker TEXT NOT NULL, review INTEGER NOT NULL, parent INTEGER REFERENCES tasks(id),
 state TEXT NOT NULL CHECK(state IN ('open','closed')), result TEXT,
 turn INTEGER NOT NULL, holder TEXT, role TEXT CHECK(role IN ('worker','reviewer')),
 handed_at INTEGER, acked_at INTEGER, next_check INTEGER, next_action TEXT NOT NULL DEFAULT '',
 summary TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, closed_at INTEGER,
 run INTEGER REFERENCES runs(id), cause TEXT, UNIQUE(run, cause));
CREATE TABLE IF NOT EXISTS memos(
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, tags TEXT NOT NULL,
 owner TEXT NOT NULL, version INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS watches(
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, target TEXT NOT NULL, condition TEXT NOT NULL, key TEXT NOT NULL UNIQUE,
 target_key TEXT NOT NULL, requester TEXT NOT NULL, review INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY AUTOINCREMENT, watch INTEGER NOT NULL REFERENCES watches(id), owner TEXT NOT NULL,
 every INTEGER NOT NULL, allowed_gap INTEGER NOT NULL, started_at INTEGER NOT NULL, until INTEGER NOT NULL,
 last_ok INTEGER, last_try INTEGER, last_error TEXT, gaps TEXT NOT NULL DEFAULT '[]',
 ended_at INTEGER, end_reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_run ON runs(watch) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS runs_by_watch ON runs(watch, id DESC);
CREATE TABLE IF NOT EXISTS contacts(
 id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('question','notice')),
 about TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL, ref TEXT, actor TEXT NOT NULL, at INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('open','answered','sent','not_delivered')), answer TEXT, answered_at INTEGER,
 gone_at INTEGER, gone_why TEXT);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, actor TEXT NOT NULL, ref TEXT NOT NULL,
 action TEXT NOT NULL, turn INTEGER, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_ref ON events(ref, id);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append-only'); END;
"""

# First actual close after a card was created. A result handed in for
# review is also a 끝냄 event, but does not close that turn's task.
# Only old decisions without a creation event need a timestamp fallback.
ENDED = """(SELECT f.at FROM events f
            WHERE f.ref={0} AND f.action='끝냄' AND {3} AND COALESCE(
              f.id > (SELECT MIN(e.id) FROM events e WHERE e.ref={2} AND e.action IN ('질문','카드')),
              f.at>={1})
            AND (EXISTS (SELECT 1 FROM tasks z WHERE 'T-'||z.id=f.ref AND z.state='closed' AND z.turn=f.turn)
              OR EXISTS (SELECT 1 FROM events r WHERE r.ref=f.ref AND r.action='다시 엶' AND r.turn=f.turn))
            ORDER BY f.id LIMIT 1)"""
CONTACT_END = ENDED.format("c.ref", "c.at", "'C-'||c.id", "1")


def ended_after(db, task, at, card, before_turn=None):
    return db.execute("SELECT " + ENDED.format("?1", "?2", "?3", "(?4 IS NULL OR f.turn<?4)"), (task, at, card, before_turn)).fetchone()[0] is not None


def message_boundary(db):
    # The standalone handoff store need not have a conversation schema.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone():
        return db.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]


# What becomes of one asking of the user, in the events of its own ID (cards.py): over without an answer, taken back, followed by a new one, what it was said to be,
# and that what it asked about was not done.
EXPIRED, TOOK, SUCCEEDED, CARD, NOT_DONE = "응답 만료", "거둠", "새 카드", "카드", "실행 안 함"

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:sk|rk)-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{15,}|\bAKIA[0-9A-Z]{16}\b|\bntn_[A-Za-z0-9]{30,}|\bBearer\s+[A-Za-z0-9._~+/-]{24,}"
)


class Refused(ValueError):
    """The request conflicts with the current record. The message says what to do instead. left: what stands in the way, counted, for a page to show."""

    def __init__(self, message, left=None):
        super().__init__(message)
        self.left = left


def norm(text):
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def stamp(value):
    return None if value is None else datetime.fromtimestamp(value, KST).isoformat(timespec="minutes")


def seconds(value):
    if value is None:
        return None
    if value.tzinfo is None:
        raise Refused("시각에는 시간대를 붙여 주세요. 예: 2026-12-19T18:00:00+09:00")
    return int(value.timestamp())


def number(ref, prefix):
    match = re.fullmatch(prefix + r"-(\d+)", str(ref).strip().upper())
    if not match:
        raise Refused(f"{prefix}-번호 형식의 ID가 필요합니다: {ref}")
    return int(match.group(1))


def task_ref(ref):
    """The record a question is about. Older code stored it as it was typed, and T-02 is T-2. Read so only where that holds a permission back:
    what is unsettled, what may still be granted, and what it is asked anew in the place of. Everything else takes the row as it is."""
    kind, _, digits = (ref or "").partition("-")
    return f"{kind}-{int(digits)}" if kind in ("T", "W", "M") and digits.isdecimal() else ref


def clean(name, text, required=True, limit=20000):
    text = (text or "").strip()
    if required and not text:
        raise Refused(f"{name}을(를) 적어 주세요.")
    if len(text) > limit:
        raise Refused(f"{name}이(가) 너무 깁니다(최대 {limit}자). 원문은 링크로 남겨 주세요.")
    if SECRET.search(text):
        raise Refused(f"{name}에 비밀번호나 토큰으로 보이는 값이 있습니다. 값은 빼고 보관 위치만 적어 주세요.")
    return text


WRITE_WAIT = 15  # seconds a write waits for its turn, behind this server and any other together, before it is refused as busy


class Store:
    def __init__(self, path, members, clock=time.time):
        """members: callable returning the currently registered assistant names."""
        self.path, self.members, self.clock = str(path), members, clock
        self.on_reassign = None  # Chats binds placement when conversation support is present
        self.on_succeed = None  # Chats keeps retired conversations untouched on succession
        self.changes = Changes()  # that something was committed: what a waiting screen is told
        self.reader = Reader(self)  # one connection for looking, opened at the first look and kept
        self.watcher = None  # optional TEMP-trigger change tracker attached by Chats; keeps records schema untouched
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if "title" not in {c["name"] for c in db.execute("PRAGMA table_info(watches)")}:  # files made before 2026-12-20
                db.executescript("BEGIN; ALTER TABLE watches ADD COLUMN title TEXT NOT NULL DEFAULT ''; UPDATE watches SET title=target; COMMIT;")
            for name, kind in (("gone_at", "INTEGER"), ("gone_why", "TEXT")):  # files made before 2026-12-25. A question taken back stays 'open' there: the version before asks it again
                if name not in {c["name"] for c in db.execute("PRAGMA table_info(contacts)")}:
                    db.execute(f"ALTER TABLE contacts ADD COLUMN {name} {kind}")

    def _connect(self, **how):
        db = sqlite3.connect(self.path, isolation_level=None, **({"timeout": WRITE_WAIT} | how))
        db.row_factory = sqlite3.Row
        db.create_function("task_ref", 1, task_ref, deterministic=True)  # for finding an unsettled permission by its work
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")  # what is deleted or shortened is overwritten, not left in free space
        return db

    def _apart(self):
        """Connection context for writes to tables outside conversation views (e.g. webhooks)."""
        return self.watcher.apart() if self.watcher is not None else closing(self._connect())

    def _run(self, work, told=None, *, quiet=False, settle=True):
        """One write transaction per call; overdue watches are normally settled first, even if the call is refused.
        told: called with the versions before and after and the number of rows, if anything was committed.
        quiet: when True, only bump the screen wait version if overdue watches settled or a visible view key was marked.
        settle=False is for user completion, which must not change unrelated work."""
        now, kept, notify = int(self.clock()), 0, False  # kept: rows changed by what is committed; a call that only reads changes none
        if self.watcher is not None:
            ctx = self.watcher.write()
        else:
            with latency.stage("db_open"):
                opened = self._connect()
            ctx = closing(opened)
        with ctx as target:
            db, watcher = target if self.watcher is not None else (target, None)
            base = db.total_changes
            begin = watcher.begin if watcher is not None else lambda db: db.execute("BEGIN IMMEDIATE")
            if watcher is not None:
                watcher.begin_tx()
            with latency.stage("db_lock"):
                begin(db)
            try:
                if settle:
                    with latency.stage("db_exec"):
                        self._settle(db, now)
                with latency.stage("db_commit"):
                    db.execute("COMMIT")
                settled = kept = db.total_changes - base
                if settled:
                    notify = True
                if watcher is not None:
                    if settled:
                        watcher.committed(db)
                    else:
                        watcher.discard()
                    watcher.begin_tx()
                with latency.stage("db_lock"):
                    begin(db)
                with latency.stage("db_exec"):
                    result = work(db, now)
                with latency.stage("db_commit"):
                    db.execute("COMMIT")
                kept = db.total_changes - base
                marked = False
                if watcher is not None:
                    if kept > settled:
                        marked = bool(watcher.committed(db))
                    else:
                        watcher.discard()
                if kept > settled and (not quiet or marked):
                    notify = True
                latency.wal(self.path)
                return result
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if watcher is not None:
                    watcher.discard()
                raise
            finally:
                if notify:  # only after the commit, so that whoever is woken can read it
                    before, after = self.changes.bump()
                    if told:
                        told(before, after, kept)

    def _look(self, work):
        """Only reading, and SQLite holds it to that. Overdue watches are left to the next write or minute."""
        with latency.stage("db_open"):
            opened = self.reader.borrow()
        with closing(opened) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")  # one view of the file for the whole answer
            with latency.stage("db_read"):
                result = work(db, int(self.clock()))
            latency.wal(self.path)
            return result

    def read(self, work, astray=None, settled=None):
        """What the owner's screens ask for, over and over: one view of the file, without keeping anybody from writing or waiting for whoever is.
        It holds everything that was answered as saved before this was asked, and nothing of a write still under way: that one is told of when it is done
        (changes.py). Only when something is due by now that a write would settle first is it made as a write, by `settled`.
        astray: says, looking alone, whether more than the overdue watches is due."""
        def look(db, now):
            return (True, None) if self._unsettled(db, now) or astray and astray(db) else (False, work(db, now))

        due, out = self._look(look)
        return (settled or self._run)(work) if due else out

    def settle(self):
        self._run(lambda db, now: None)
        self.reader.empty_log()

    def close(self):
        """For whoever stops serving. The last connection to close folds the write-ahead log into the file and removes it."""
        self.reader.close()
        if self.watcher is not None:
            self.watcher.close()

    # shared helpers

    def _log(self, db, now, actor, ref, action, turn=None, **data):
        data = {k: v for k, v in data.items() if v not in (None, "", [])}
        db.execute(
            "INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)",
            (now, actor, ref, action, turn, json.dumps(data, ensure_ascii=False)),
        )

    def _member(self, name):
        if name not in self.members():
            raise Refused(f"등록되지 않은 비서입니다: {name}. 등록된 비서: {', '.join(sorted(self.members()))}")
        return name

    def _row(self, db, table, ref, prefix):
        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (number(ref, prefix),)).fetchone()
        if not row:
            raise Refused(f"없는 기록입니다: {ref}")
        return row

    def _stalled(self, t, now):
        if t["state"] != "open":
            return None
        if t["holder"] == USER:
            return None  # the user's own turn is shown as such, not as something stuck
        if t["holder"] not in self.members():
            return "맡은 비서의 등록이 해제됨"
        if t["acked_at"] is None:
            return "아직 받지 않음" if now - t["handed_at"] > (REPLY_STALL if t["requester"] == USER else UNACKED_STALL) else None
        return "다음 확인 시각이 지남" if t["next_check"] is not None and t["next_check"] < now else None

    def _brief(self, t, now):
        out = {
            "id": f"T-{t['id']}", "title": t["title"], "state": t["state"], "requester": t["requester"],
            "worker": t["worker"], "review": bool(t["review"]), "summary": t["summary"],
        }
        if t["parent"]:
            out["parent"] = f"T-{t['parent']}"
        if t["state"] == "open":
            out.update(
                turn=t["turn"], holder=t["holder"], role=t["role"], handed_at=stamp(t["handed_at"]),
                acked=t["acked_at"] is not None, next_action=t["next_action"], next_check=stamp(t["next_check"]),
            )
            if self._stalled(t, now):
                out["stalled"] = self._stalled(t, now)
        else:
            out.update(result=t["result"], closed_at=stamp(t["closed_at"]))
        return out

    def _events(self, db, ref):
        return [
            {"at": stamp(e["at"]), "actor": e["actor"], "action": e["action"]} | {k: stamp(v) if k == "closed" else v for k, v in json.loads(e["data"]).items()}
            for e in db.execute("SELECT * FROM events WHERE ref=? ORDER BY id", (ref,))
        ]

    # tasks

    def _new_task(self, db, now, actor, title, goal, done_when, requester, worker, review, parent=None,
                  next_action="", summary="", run=None, cause=None):
        cur = db.execute(
            "INSERT INTO tasks(title,goal,done_when,requester,worker,review,parent,state,turn,holder,role,handed_at,"
            "next_action,summary,created_at,run,cause) VALUES(?,?,?,?,?,?,?,'open',1,?,'worker',?,?,?,?,?,?)",
            (title, goal, done_when, requester, worker, int(review), parent, worker, now, next_action, summary, now, run, cause),
        )
        self._log(db, now, actor, f"T-{cur.lastrowid}", "요청", 1, to=worker, summary=summary, messages_through=message_boundary(db) if requester == USER else None)
        return cur.lastrowid

    def _task(self, db, ident):
        return db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()

    def _give(self, db, now, t, holder, role, next_action=""):
        db.execute(
            "UPDATE tasks SET turn=turn+1,holder=?,role=?,handed_at=?,acked_at=NULL,next_check=NULL,next_action=? WHERE id=?",
            (holder, role, now, next_action, t["id"]),
        )

    def _close(self, db, now, t, result):
        db.execute(
            "UPDATE tasks SET state='closed',result=?,closed_at=?,holder=NULL,role=NULL,next_check=NULL,next_action='' WHERE id=?",
            (result, now, t["id"]),
        )

    def _my_turn(self, t, me, turn):
        ref = f"T-{t['id']}"
        if t["state"] != "open":
            raise Refused(f"{ref}은(는) 이미 닫혔습니다({t['result']}).")
        if t["turn"] != turn:
            raise Refused(f"{ref}의 차례가 바뀌었습니다. 지금은 {t['turn']}번째 차례이고 {t['holder']}이(가) 맡습니다. 다시 읽어 주세요.")
        if t["holder"] != me:
            raise Refused(f"{ref}은(는) 지금 {t['holder']}의 차례입니다.")

    def create_task(self, me, title, goal, done_when, worker, review=False, parent=None, context="",
                    next_action="", next_check=None):
        title, goal = clean("제목", title, limit=200), clean("목적", goal)
        done_when, context = clean("완료 기준", done_when), clean("지금까지의 맥락", context, False)
        next_action = clean("다음 행동", next_action, False, 1000)
        check = seconds(next_check)

        if review and worker == me:  # nobody would look at it: the turn after mine would be mine again
            raise Refused("자신에게 맡긴 일은 검수해 줄 사람이 없습니다. 사용자가 부탁한 일이면 user_messages에 그 말의 번호를 적어 주세요. 사용자가 검수합니다. "
                          "스스로 하는 일이면 review 없이 만드세요.")

        def work(db, now):
            self._member(worker)
            up = self._row(db, "tasks", parent, "T")["id"] if parent else None
            same = db.execute(
                "SELECT * FROM tasks WHERE state='open' AND requester=? AND worker=? AND title=? AND goal=?",
                (me, worker, title, goal),
            ).fetchone()
            if same:
                return {"created": False, "reason": "같은 요청이 이미 열려 있습니다.", "task": self._brief(same, now)}
            ident = self._new_task(db, now, me, title, goal, done_when, me, worker, review, up, next_action, context)
            if worker == me and check:
                self._ack(db, now, self._task(db, ident), me, check, next_action)
            return {"created": True, "task": self._brief(self._task(db, ident), now)}

        return self._run(work)

    def _ack(self, db, now, t, me, check, next_action):
        if check <= now:
            raise Refused("다음 확인 시각은 지금보다 뒤여야 합니다.")
        db.execute(
            "UPDATE tasks SET acked_at=COALESCE(acked_at,?),next_check=?,next_action=? WHERE id=?",
            (now, check, next_action or t["next_action"], t["id"]),
        )
        if t["acked_at"] is None:
            self._log(db, now, me, f"T-{t['id']}", "맡음", t["turn"], next_check=stamp(check), next_action=next_action)

    def ack(self, me, task, turn, next_check, next_action=""):
        next_action, check = clean("다음 행동", next_action, False, 1000), seconds(next_check)

        def work(db, now):
            t = self._row(db, "tasks", task, "T")
            self._my_turn(t, me, turn)
            self._ack(db, now, t, me, check, next_action)
            return self._brief(self._task(db, t["id"]), now)

        return self._run(work)

    def note(self, me, task, text, evidence=(), summary="", next_action="", next_check=None):
        text, summary = clean("내용", text), clean("현재 상황 요약", summary, False)
        next_action, check = clean("다음 행동", next_action, False, 1000), seconds(next_check)
        evidence = [clean("근거", e, limit=2000) for e in evidence]

        def work(db, now):
            t = self._row(db, "tasks", task, "T")
            if summary or next_action or check:
                self._my_turn(t, me, t["turn"])
                if t["acked_at"] is None:
                    raise Refused("먼저 ack로 차례를 맡아 주세요.")
                if check and check <= now:
                    raise Refused("다음 확인 시각은 지금보다 뒤여야 합니다.")
                db.execute(
                    "UPDATE tasks SET summary=?,next_action=?,next_check=? WHERE id=?",
                    (summary or t["summary"], next_action or t["next_action"], check or t["next_check"], t["id"]),
                )
            self._log(db, now, me, f"T-{t['id']}", "기록", t["turn"], text=text, evidence=evidence,
                      summary=summary, next_action=next_action, next_check=stamp(check), messages_through=message_boundary(db) if evidence and summary else None)
            return self._brief(self._task(db, t["id"]), now)

        return self._run(work)

    def done(self, me, task, turn, outcome, summary, evidence=(), check=(), accept_if="", then=None, review_boundary=None, contract=None, validate=None, instead=None):
        """instead: asked first, in the same transaction; what it returns is the answer and nothing else is done.
        check, accept_if: what whoever reviews it should look at, in few words. Kept with the result as given; nothing is made up if left out.
        then: called in the same transaction when this handed a result to the user."""
        summary = clean("결과 요약", summary)
        check, accept_if = [" ".join(c.split()) for c in check if c.strip()], " ".join(accept_if.split())
        if len(check) > 3 or any(len(c) > SHORT for c in [*check, accept_if]):
            raise Refused(f"check는 3개까지, check의 각 항목과 accept_if는 {SHORT}자까지입니다. 자세한 내용은 summary와 evidence에 적어 주세요.")
        check, accept_if = [clean("확인할 것", c) for c in check], clean("수락 기준", accept_if, False)
        if (check or accept_if) and outcome not in ("completed", "not_completed"):
            raise Refused("check와 accept_if는 결과를 낼 때(completed, not_completed)만 적습니다.")
        evidence = [clean("근거", e, limit=2000) for e in evidence]

        def work(db, now):
            if instead and (out := instead(db, now, summary, evidence, check, accept_if)) is not None:
                return out
            out = self._done(db, now, me, task, turn, outcome, summary, evidence, check, accept_if, review_boundary, contract, validate)
            if then and not out.get("already_done") and out["task"].get("holder") == USER:
                then(db, self._row(db, "tasks", task, "T"))
            return out

        return self._run(work)

    def _done(self, db, now, me, task, turn, outcome, summary, evidence=(), check=(), accept_if="", review_boundary=None, contract=None, validate=None):
        t = self._row(db, "tasks", task, "T")
        ref = f"T-{t['id']}"
        before = db.execute(
            "SELECT data FROM events WHERE ref=? AND turn=? AND actor=? AND action='끝냄'", (ref, turn, me)
        ).fetchone()
        if before:
            data = json.loads(before[0])
            if contract or data.get("contract"):
                if (data.get("report_message") or data.get("contract") != contract or
                        (data.get("outcome"), data.get("summary"), data.get("evidence", []), data.get("check", []), data.get("accept_if", ""))
                        != (outcome, summary, list(evidence), list(check), accept_if)):
                    raise Refused("이미 다른 결과가 있습니다.")
            return {"already_done": True, "task": self._brief(t, now)}
        self._my_turn(t, me, turn)
        if validate:
            validate(db, now, t, evidence)
        elif contract or (me != USER and db.execute("SELECT 1 FROM events WHERE ref=? AND action='업무 범위'", (ref,)).fetchone()):
            raise Refused("이 작업의 업무 계약을 검증할 수 없습니다.")
        allowed = ("completed", "not_completed") if t["role"] == "worker" else ("accepted", "returned", "cancelled")
        if outcome not in allowed:
            raise Refused(f"이 차례({t['role']})의 outcome은 {' / '.join(allowed)} 중 하나입니다.")
        # A clean run may have acquired a gap after a legitimate handover. Never choose a
        # substitute, or let a reassignment make the runner a judge of the same report.
        if t["run"] and t["review"] and self._has_worked(db, t, t["requester"]):
            raise Refused(f"{ref}은(는) 추적 결과를 별도로 검수해야 합니다. 사용자가 갈피 화면의 {t['requester']} 비서 메뉴에서 "
                          "이 일을 맡지 않은 다른 비서에게 검수를 넘긴 뒤 다시 시도해 주세요.")
        db.execute("UPDATE tasks SET summary=? WHERE id=?", (summary, t["id"]))
        # Bind a review to subsequent messages even within the same second.
        boundary = review_boundary(db, t) if review_boundary and t["requester"] == USER and t["role"] == "worker" else None
        self._log(db, now, me, ref, "끝냄", turn, outcome=outcome, summary=summary, evidence=list(evidence), check=list(check), accept_if=accept_if, review_after=boundary, contract=contract,
                  messages_through=message_boundary(db) if boundary is not None or outcome in ("accepted", "returned") else None)
        if outcome == "returned":
            self._give(db, now, t, t["worker"], "worker", "요청자가 돌려보낸 내용을 반영")
        elif t["role"] == "worker" and t["requester"] != me and (t["review"] or outcome == "not_completed"):
            self._give(db, now, t, t["requester"], "reviewer",
                       LOOK if outcome == "completed" else "끝내지 못한 이유를 보고 다음을 결정")
        else:
            self._close(db, now, t, outcome)
        out = {"task": self._brief(self._task(db, t["id"]), now)}
        children = [f"T-{c[0]}" for c in db.execute("SELECT id FROM tasks WHERE parent=? AND state='open'", (t["id"],))]
        if out["task"].get("holder") == USER and not check:
            out["unclear"] = "사용자에게 확인 기준이 없는 결과로 보입니다. 다음부터 check에 사용자가 볼 것 1~3개, accept_if에 수락 기준을 짧게 적어 주세요. 도구에 그 칸이 없으면 사용자에게 갈피 앱의 ‘도구 새로 고침’을 부탁하세요."
        if out["task"]["state"] == "closed" and children:
            out["open_children"] = children
        return out

    def reassign(self, me, task, to, reason, summary):
        reason, summary = clean("이유", reason, limit=2000), clean("현재 상황 요약", summary)

        def work(db, now):
            self._member(to)
            t = self._row(db, "tasks", task, "T")
            if t["state"] != "open":
                raise Refused("이미 닫힌 작업입니다.")
            if me not in (t["holder"], t["requester"]):
                raise Refused("지금 차례인 비서나 요청자만 다시 맡길 수 있습니다.")
            if to == t["holder"] and t["role"] == "worker":
                raise Refused(f"이미 {to}의 차례입니다.")
            if t["run"] and t["review"] and to == t["requester"]:
                raise Refused("검수가 필요한 추적 작업은 검수할 비서에게 맡길 수 없습니다.")
            db.execute("UPDATE tasks SET worker=?,summary=? WHERE id=?", (to, summary, t["id"]))
            self._log(db, now, me, f"T-{t['id']}", "다시 맡김", t["turn"], **{"from": t["holder"]}, to=to, reason=reason, summary=summary)
            self._give(db, now, t, to, "worker", t["next_action"] if t["role"] == "worker" else "")
            if self.on_reassign:
                self.on_reassign(db, now)
            return self._brief(self._task(db, t["id"]), now)

        return self._run(work)

    def nudge(self, me, task, turn, text):
        """Hand the same turn over again, so the holder is told again and has to take it again."""
        text = clean("다시 요청하는 말", text, limit=2000)

        def work(db, now):
            t = self._row(db, "tasks", task, "T")
            if t["state"] != "open" or t["turn"] != turn or t["requester"] != me or t["holder"] == me:
                raise Refused("그 사이 상황이 바뀌었습니다. 다시 확인해 주세요.")
            self._member(t["holder"])
            self._log(db, now, me, f"T-{t['id']}", "다시 맡김", t["turn"], **{"from": t["holder"]}, to=t["holder"], reason=text)
            self._give(db, now, t, t["holder"], t["role"], t["next_action"])
            return self._brief(self._task(db, t["id"]), now)

        return self._run(work)

    def _reopen(self, db, now, t, me, turn, text):
        """The requester wants something changed in what was accepted: the same work, with one more turn. Its result, who accepted it and when stay in the history."""
        ref = f"T-{t['id']}"
        if db.execute("SELECT 1 FROM events WHERE ref=? AND turn=? AND actor=? AND action='다시 엶' AND json_extract(data,'$.text')=?", (ref, turn, me, text)).fetchone():
            return  # the same words sent twice
        if t["requester"] != me:
            raise Refused("요청자만 다시 열 수 있습니다.")
        if t["state"] != "closed" or t["turn"] != turn:
            raise Refused("그 사이 상황이 바뀌었습니다. 고쳐 달라는 말은 보내지 않았습니다.")
        if t["result"] != "accepted" and not (me == USER and t["result"] == "completed"):
            raise Refused("수락한 작업만 다시 고쳐 달라고 할 수 있습니다.")
        if t["worker"] not in self.members():
            raise Refused(f"{t['worker']}의 연결이 끊겨 있어 다시 열지 않았습니다. 다른 비서에게 새 작업으로 맡겨 주세요.")
        self._log(db, now, me, ref, "다시 엶", turn, to=t["worker"], text=text, closed=t["closed_at"], messages_through=message_boundary(db), reported=True if t["result"] == "completed" else None)
        db.execute("UPDATE tasks SET state='open',result=NULL,closed_at=NULL,summary=? WHERE id=?", (text, t["id"]))
        self._give(db, now, t, t["worker"], "worker", "요청자가 돌려보낸 내용을 반영")

    def _end(self, db, now, t, me, turn, outcome, reason):
        """The requester ends it without waiting for the holder."""
        if t["state"] != "open" or t["turn"] != turn or t["requester"] != me:
            raise Refused("그 사이 상황이 바뀌었습니다. 다시 확인해 주세요.")
        self._log(db, now, me, f"T-{t['id']}", "끝냄", t["turn"], outcome=outcome, summary=reason)
        self._close(db, now, t, outcome)

    def _resume(self, db, now, t, me, text, messages, check, next_action):
        """The worker goes on with work that is over, because the user said in its conversation that something about it is not right. The same work with one more turn:
        its results, and who accepted them, stay in the history. Who may, and on which words, is for the caller to see to."""
        self._log(db, now, me, f"T-{t['id']}", "다시 엶", t["turn"], to=me, text=text, closed=t["closed_at"],
                  reported=True if t["result"] == "completed" else None, messages=messages, messages_through=message_boundary(db))
        db.execute("UPDATE tasks SET state='open',result=NULL,closed_at=NULL,summary=? WHERE id=?", (text, t["id"]))
        self._give(db, now, t, me, "worker", next_action)
        self._ack(db, now, self._task(db, t["id"]), me, check, next_action)

    # memos

    def save_memo(self, me, title, body, tags, memo=None, version=None):
        title, body = clean("제목", title, limit=200), clean("본문", body)
        tags = sorted({clean("태그", t, limit=50).lstrip("#") for t in tags} - {""})
        if not tags:
            raise Refused("태그를 하나 이상 적어 주세요.")

        def work(db, now):
            if memo is None:
                same = db.execute("SELECT * FROM memos WHERE title=?", (title,)).fetchone()
                if same:
                    return {"saved": False, "reason": "같은 제목의 메모가 있습니다. 고치거나 담당에게 제안해 주세요.", "memo": self._memo(same)}
                ident = db.execute(
                    "INSERT INTO memos(title,body,tags,owner,version,updated_at) VALUES(?,?,?,?,1,?)",
                    (title, body, json.dumps(tags, ensure_ascii=False), me, now),
                ).lastrowid
            else:
                m = self._row(db, "memos", memo, "M")
                ident = m["id"]
                if m["owner"] != me:
                    raise Refused(f"이 메모는 {m['owner']}이(가) 관리합니다. suggest_memo_change로 제안해 주세요.")
                if m["version"] != version:
                    raise Refused(f"메모가 바뀌었습니다. 지금 버전은 {m['version']}입니다. 다시 읽고 고쳐 주세요.")
                db.execute(
                    "UPDATE memos SET title=?,body=?,tags=?,version=version+1,updated_at=? WHERE id=?",
                    (title, body, json.dumps(tags, ensure_ascii=False), now, ident),
                )
            m = db.execute("SELECT * FROM memos WHERE id=?", (ident,)).fetchone()
            self._log(db, now, me, f"M-{ident}", "저장", version=m["version"], title=title, body=body, tags=tags)
            return {"saved": True, "memo": self._memo(m)}

        return self._run(work)

    def _memo(self, m, body=True):
        out = {"id": f"M-{m['id']}", "title": m["title"], "tags": json.loads(m["tags"]), "owner": m["owner"],
               "version": m["version"], "updated_at": stamp(m["updated_at"])}
        return out | ({"body": m["body"]} if body else {})

    def suggest_memo_change(self, me, memo, change, evidence):
        change = clean("바꿀 내용", change)
        evidence = [clean("근거", e, limit=2000) for e in evidence]
        if not evidence:
            raise Refused("근거를 하나 이상 적어 주세요.")

        def work(db, now):
            m = self._row(db, "memos", memo, "M")
            if m["owner"] == me:
                raise Refused("직접 관리하는 메모입니다. save_memo로 고쳐 주세요.")
            goal = f"M-{m['id']} (버전 {m['version']}) 수정 제안 검토: {change}"
            same = db.execute("SELECT * FROM tasks WHERE state='open' AND requester=? AND goal=?", (me, goal)).fetchone()
            if same:
                return {"created": False, "reason": "같은 제안이 이미 열려 있습니다.", "task": self._brief(same, now)}
            ident = self._new_task(
                db, now, me, f"메모 검토: {m['title']}"[:200], goal, "제안을 반영했거나, 반영하지 않은 이유를 남김", me,
                self._member(m["owner"]), False, next_action="제안과 근거를 확인", summary="근거: " + " / ".join(evidence),
            )
            return {"created": True, "task": self._brief(self._task(db, ident), now)}

        return self._run(work)

    # watches

    def _live(self, db, watch):
        return db.execute("SELECT * FROM runs WHERE watch=? AND ended_at IS NULL", (watch,)).fetchone()

    def _healthy(self, r, now):
        """Only recent successful checks count. A declaration that a watch exists proves nothing."""
        return r["ended_at"] is None and now - (r["last_ok"] or r["started_at"]) <= r["allowed_gap"]

    def _watch(self, db, w, now):
        out = {"id": f"W-{w['id']}", "title": w["title"], "target": w["target"], "condition": w["condition"], "requester": w["requester"],
               "review": bool(w["review"])}
        r = db.execute("SELECT * FROM runs WHERE watch=? ORDER BY id DESC LIMIT 1", (w["id"],)).fetchone()
        out["run"] = {
            "id": f"R-{r['id']}", "owner": r["owner"], "running": r["ended_at"] is None, "healthy": self._healthy(r, now),
            "every_minutes": r["every"] // 60, "allowed_gap_minutes": r["allowed_gap"] // 60,
            "started_at": stamp(r["started_at"]), "until": stamp(r["until"]), "last_success": stamp(r["last_ok"]),
            "last_error": r["last_error"], "ended_at": stamp(r["ended_at"]), "end_reason": r["end_reason"],
            "unseen": [[stamp(a), stamp(b)] for a, b in json.loads(r["gaps"])],
        }
        out["open_tasks"] = [
            f"T-{t[0]}" for t in db.execute(
                "SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run WHERE r.watch=? AND t.state='open' ORDER BY t.id", (w["id"],))
        ]
        return out

    def _open_failure(self, db, run):
        return db.execute("SELECT * FROM tasks WHERE run=? AND state='open' AND cause LIKE 'failure:%'", (run,)).fetchone()

    @staticmethod
    def _cause(r):
        """The failure a watch is in, by the last check that succeeded."""
        return f"failure:{r['last_ok'] or 0}"

    def _known(self, db, r, opened):
        """This failure has its task already, open or over."""
        return opened["cause"] == self._cause(r) if opened else bool(db.execute("SELECT 1 FROM tasks WHERE run=? AND cause=?", (r["id"], self._cause(r))).fetchone())

    def _unsettled(self, db, now):
        """Whether _settle would write anything now. A watch that goes on failing has been told of, and is nothing new."""
        if recovery.is_quarantined(db):
            return False
        return any(r["until"] <= now or not self._healthy(r, now) and not self._known(db, r, self._open_failure(db, r["id"]))
                   for r in db.execute("SELECT * FROM runs WHERE ended_at IS NULL").fetchall())

    def _settle(self, db, now, *, only_runs=None):
        if only_runs is None and recovery.is_quarantined(db):
            return
        has_rec = "recovery_runs" in {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        pre_runs = set(only_runs) if only_runs is not None else ({r[0] for r in db.execute("SELECT run_id FROM recovery_runs")} if has_rec else set())
        rows = db.execute("SELECT * FROM runs WHERE ended_at IS NULL").fetchall()
        for r in rows:
            if only_runs is not None and r["id"] not in pre_runs:
                continue
            if r["until"] <= now:
                tid = self._end_run(db, now, r, r["until"], "기간 만료", "system")
                if r["id"] in pre_runs:
                    t = self._task(db, tid)
                    if t and t["holder"] and t["holder"] != USER:
                        db.execute(
                            "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason) VALUES(?,?,?,'assigned')",
                            (t["holder"], t["id"], t["turn"]),
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO recovery_notice(who,status,link_status) VALUES(?,'pending','pending')",
                            (t["holder"],),
                        )
                    if has_rec:
                        db.execute("DELETE FROM recovery_runs WHERE run_id=?", (r["id"],))
            elif not self._healthy(r, now):
                w = db.execute("SELECT * FROM watches WHERE id=?", (r["watch"],)).fetchone()
                cause = self._cause(r)
                seen = stamp(r["last_ok"]) or "한 번도 성공하지 않음"
                summary = f"마지막 성공: {seen}. 마지막 오류: {r['last_error'] or '보고 없음'}"
                opened = self._open_failure(db, r["id"])
                if self._known(db, r, opened):
                    continue
                if opened:  # recovered and failed again: same open task
                    db.execute("UPDATE tasks SET cause=?,summary=?,next_action=? WHERE id=?", (cause, summary, REPAIR, opened["id"]))
                    self._log(db, now, "system", f"T-{opened['id']}", "다시 실패", opened["turn"], summary=summary)
                else:
                    tid = self._new_task(
                        db, now, "system", f"추적 조치 필요: {w['title']}"[:200],
                        f"W-{w['id']} ‘{w['condition']}’ 추적이 허용 공백을 넘겨 조회되지 않았습니다.",
                        "조회를 복구했거나, 추적을 끝내고 이유를 남김", w["requester"], r["owner"], bool(w["review"]),
                        next_action=REPAIR,
                        summary=summary, run=r["id"], cause=cause,
                    )
                    if r["id"] in pre_runs and r["owner"] != USER:
                        db.execute(
                            "INSERT OR IGNORE INTO recovery_old(who,ref,turn,reason) VALUES(?,?,1,'assigned')",
                            (r["owner"], tid),
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO recovery_notice(who,status,link_status) VALUES(?,'pending','pending')",
                            (r["owner"],),
                        )

    @classmethod
    def settle_pre_restore(cls, db, now):
        """At explicit confirmation time, settle only pre-restore runs already expired/unhealthy during downtime,
        fold those downtime tasks into recovery_old, and clear recovery_runs so future post-confirm failures/expiries notify normally."""
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"runs", "watches", "tasks", "events", "recovery_runs"} <= tables:
            return
        pre_runs = {r[0] for r in db.execute("SELECT run_id FROM recovery_runs")}
        if pre_runs:
            cls.__new__(cls)._settle(db, now, only_runs=pre_runs)
            db.execute("DELETE FROM recovery_runs")

    @staticmethod
    def _report_status(r, at, review, *, ending=False):
        """Use the same review trigger at handover and at run end. A first check is
        still possible while a new run is within its allowance, never after it ends."""
        gaps, last = json.loads(r["gaps"]), r["last_ok"] or r["started_at"]
        if (ending and r["last_ok"] is None) or at - last > r["allowed_gap"]:
            gaps.append([last, at])
        return gaps, bool(review or gaps or r["last_error"])

    def _end_run(self, db, now, r, end, reason, actor):
        """The run end and its report task are written together, so no run can end without a follow-up."""
        w = db.execute("SELECT * FROM watches WHERE id=?", (r["watch"],)).fetchone()
        gaps, review = self._report_status(r, end, w["review"], ending=True)
        db.execute("UPDATE runs SET ended_at=?,end_reason=?,gaps=? WHERE id=?", (end, reason, json.dumps(gaps), r["id"]))
        lines = [f"실행 종료: {stamp(end)} ({reason})", f"마지막 성공: {stamp(r['last_ok']) or '없음'}"]
        if gaps:
            lines.append("미확인 구간: " + ", ".join(f"{stamp(a)} ~ {stamp(b)}" for a, b in gaps) + ". 이 구간은 ‘변경 없음’으로 보고할 수 없습니다.")
        if r["last_error"]:
            lines.append(f"해결되지 않은 오류: {r['last_error']}")
        summary = "\n".join(lines)
        self._log(db, now, actor, f"W-{w['id']}", "실행 종료", run=f"R-{r['id']}", reason=reason, summary=summary)
        failure = self._open_failure(db, r["id"])
        if failure:  # same problem: keep one open task
            review = review or failure["role"] == "reviewer"
            db.execute("UPDATE tasks SET summary=?,review=?,done_when=? WHERE id=?",
                       (summary, int(review), "추적 결과와 미확인 구간을 남김", failure["id"]))
            # The repair's outstanding ack, submission or judgment cannot cover a new report.
            self._give(db, now, failure, failure["worker"], "worker", "결과를 정리해 done")
            self._log(db, now, actor, f"T-{failure['id']}", "종료 보고로 이어 씀", failure["turn"], summary=summary)
            return failure["id"]
        return self._new_task(
            db, now, actor, f"추적 종료 보고: {w['title']}"[:200], f"W-{w['id']} ‘{w['condition']}’ 추적의 결과 보고",
            "추적 결과(변경 없음 포함)와 미확인 구간을 남김", w["requester"], r["owner"], review,
            next_action="결과를 정리해 done", summary=summary, run=r["id"], cause="end",
        )

    def start_watch(self, me, title, target, condition, every_minutes, until, allowed_gap_minutes=None, requester=None,
                    review=False, take_over_reason=""):
        title = clean("제목", title, limit=200)
        target, condition = clean("대상", target, limit=300), clean("조건", condition, limit=500)
        take_over = clean("이어받는 이유", take_over_reason, False, 1000)
        every, end = int(every_minutes) * 60, seconds(until)
        gap = int(allowed_gap_minutes) * 60 if allowed_gap_minutes else every * 2
        if every <= 0 or gap < every:
            raise Refused("조회 간격은 1분 이상이고, 허용 공백은 조회 간격보다 짧을 수 없습니다.")
        target_key, key = norm(target), norm(target) + "|" + norm(condition)

        def work(db, now):
            if end <= now:
                raise Refused("종료 시각은 지금보다 뒤여야 합니다.")
            w = db.execute("SELECT * FROM watches WHERE key=?", (key,)).fetchone()
            if w:
                live = self._live(db, w["id"])
                if live and not take_over:
                    healthy = self._healthy(live, now)
                    return {
                        "started": False,
                        "reason": "같은 대상과 조건을 이미 추적 중입니다." if healthy else
                        "같은 추적이 있지만 최근 조회 성공이 없습니다. 이어받으려면 take_over_reason을 적어 다시 호출해 주세요.",
                        "watch": self._watch(db, w, now),
                    }
                if live:
                    self._end_run(db, now, live, now, f"{me}이(가) 이어받음: {take_over}", me)
                if requester and self._member(requester) != w["requester"]:
                    raise Refused(f"이 추적의 요청자는 {w['requester']}입니다.")
                if review and not w["review"]:
                    db.execute("UPDATE watches SET review=1 WHERE id=?", (w["id"],))
                ident = w["id"]
                db.execute("UPDATE watches SET title=? WHERE id=?", (title, ident))
            else:
                ident = db.execute(
                    "INSERT INTO watches(title,target,condition,key,target_key,requester,review) VALUES(?,?,?,?,?,?,?)",
                    (title, target, condition, key, target_key, self._member(requester or me), int(review)),
                ).lastrowid
            run = db.execute(
                "INSERT INTO runs(watch,owner,every,allowed_gap,started_at,until) VALUES(?,?,?,?,?,?)",
                (ident, me, every, gap, now, end),
            ).lastrowid
            self._log(db, now, me, f"W-{ident}", "실행 시작", run=f"R-{run}", until=stamp(end))
            w = db.execute("SELECT * FROM watches WHERE id=?", (ident,)).fetchone()
            others = db.execute("SELECT * FROM watches WHERE target_key=? AND id<>?", (target_key, ident)).fetchall()
            return {"started": True, "watch": self._watch(db, w, now),
                    "same_target": [{"id": f"W-{o['id']}", "title": o["title"], "condition": o["condition"]} for o in others]}

        return self._run(work)

    def report_check(self, me, watch, ok, note="", event="", action_needed="", covers_since=None, finished=False):
        note, event = clean("내용", note, not ok, 4000), clean("발생한 일", event, False, 2000)
        action_needed, since = clean("필요한 조치", action_needed, False, 2000), seconds(covers_since)
        if (action_needed or finished) and not event:
            raise Refused("무슨 일이 있었는지 event에 적어 주세요.")
        if event and not ok:
            raise Refused("조회에 실패했으면 발생한 일을 확정할 수 없습니다.")

        def work(db, now):
            w = self._row(db, "watches", watch, "W")
            r = self._live(db, w["id"])
            if not r:
                raise Refused("실행이 끝난 추적입니다. 열린 종료 보고 작업에 남기거나 start_watch로 다시 시작해 주세요.")
            if r["owner"] != me:
                raise Refused(f"이 추적은 {r['owner']}이(가) 실행합니다.")
            if not ok:
                db.execute("UPDATE runs SET last_try=?,last_error=? WHERE id=?", (now, note, r["id"]))
                self._log(db, now, me, f"W-{w['id']}", "조회 실패", text=note)
                return {"watch": self._watch(db, w, now)}
            gaps, last = json.loads(r["gaps"]), r["last_ok"] or r["started_at"]
            seen_from = min(since, now) if since else now
            if now - last > r["allowed_gap"] and seen_from > last:
                gaps.append([last, seen_from])
            db.execute("UPDATE runs SET last_ok=?,last_try=?,last_error=NULL,gaps=? WHERE id=?", (now, now, json.dumps(gaps), r["id"]))
            if "recovery_runs" in {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                db.execute("DELETE FROM recovery_runs WHERE run_id=?", (r["id"],))
            failure = self._open_failure(db, r["id"])
            if failure and now - last > r["allowed_gap"]:  # recovery is recorded; the holder still closes the task
                seen = f"{stamp(now)}에 조회가 복구됨. " + (
                    f"미확인 구간: {stamp(last)} ~ {stamp(seen_from)}" if seen_from > last else "끊긴 동안의 변화까지 확인함")
                db.execute("UPDATE tasks SET summary=?,next_action=? WHERE id=?",
                           (seen, "끊긴 원인과 미확인 구간을 적고 done", failure["id"]))
                self._log(db, now, me, f"T-{failure['id']}", "조회 복구", failure["turn"], summary=seen)
            out = {}
            if event:  # routine successes only move last_ok; they are not logged one by one
                self._log(db, now, me, f"W-{w['id']}", "발생", text=event, note=note)
            if action_needed:
                cause = "event:" + norm(event)
                same = [t for t in db.execute("SELECT * FROM tasks WHERE run=? ORDER BY id", (r["id"],))
                        if t["cause"].split("#")[0] == cause]
                task = next((t for t in same if t["state"] == "open"), None)
                if task:
                    self._log(db, now, me, f"T-{task['id']}", "같은 일이 다시 보고됨", task["turn"], text=note)
                elif same:
                    cause += f"#{len(same) + 1}"
                ident = task["id"] if task else self._new_task(
                    db, now, me, f"추적 발생: {w['title']}"[:200], action_needed, "필요한 조치를 했거나, 하지 않은 이유를 남김",
                    w["requester"], me, bool(w["review"]), next_action=action_needed[:1000], summary=event, run=r["id"], cause=cause)
                out["task"] = self._brief(self._task(db, ident), now)
            if finished:
                r = self._live(db, w["id"])
                ident = self._end_run(db, now, r, now, f"조건 발생: {event}"[:500], me)
                out["end_report"] = self._brief(self._task(db, ident), now)
            return out | {"watch": self._watch(db, w, now)}

        return self._run(work)

    def end_watch(self, me, watch, reason):
        reason = clean("이유", reason, limit=500)

        def work(db, now):
            w = self._row(db, "watches", watch, "W")
            r = self._live(db, w["id"])
            if not r:
                raise Refused("이미 실행이 끝난 추적입니다.")
            if me not in (r["owner"], w["requester"]):
                raise Refused("추적을 실행하는 비서나 요청자만 끝낼 수 있습니다.")
            ident = self._end_run(db, now, r, now, reason, me)
            return {"watch": self._watch(db, w, now), "end_report": self._brief(self._task(db, ident), now)}

        return self._run(work)

    # what the user has already been asked or told

    def _answerer(self, db, c):
        """Who left the answer that stands: the user, on the page, or the assistant that passed it on."""
        said = db.execute("SELECT actor FROM events WHERE ref=? AND action='답' ORDER BY id DESC LIMIT 1", (f"C-{c['id']}",)).fetchone()
        return said["actor"] if said and c["status"] == "answered" else None

    def _effect(self, db, c):
        """What the user's button said to a permission question: "grant" or "deny". None for words, and for what an assistant passed on."""
        said = db.execute("SELECT actor,data FROM events WHERE ref=? AND action='답' ORDER BY id DESC LIMIT 1", (f"C-{c['id']}",)).fetchone()
        return json.loads(said["data"]).get("effect") if said and said["actor"] == USER and c["status"] == "answered" else None

    def _permission(self, db, ref):
        """Was this question asked as one for a permission? Said on its card, or inherited from the one before it."""
        return bool(db.execute("SELECT 1 FROM events WHERE ref=? AND action=? AND json_extract(data,'$.kind')='permission'", (ref, CARD)).fetchone())

    def _ended_card(self, db, ref):
        """Is this asking over because the user talked on, and did nobody take it back since?"""
        last = db.execute("SELECT action FROM events WHERE ref=? AND action IN (?,?) ORDER BY id DESC LIMIT 1", (ref, EXPIRED, TOOK)).fetchone()
        return bool(last) and last["action"] == EXPIRED

    def _contact(self, db, c):
        by, gone = self._answerer(db, c), c["status"] == "open" and c["gone_at"]
        return {"id": f"C-{c['id']}", "kind": c["kind"], "about": c["about"], "text": c["text"], "by": c["actor"],
                "at": stamp(c["at"]), "status": ("expired" if self._ended_card(db, f"C-{c['id']}") else "withdrawn") if gone else c["status"], "answer": c["answer"], "ref": c["ref"]} | ({"answered_by": by} if by else {}) | (
            {"effect": self._effect(db, c)} | ({"permission": True} if self._permission(db, f"C-{c['id']}") else {}) if c["kind"] == "question" else {}) | (
            {"why": c["gone_why"], "withdrawn_at": stamp(c["gone_at"])} if gone else {})

    def contact_user(self, me, kind, about, text, ref="", repeat_reason="", then=None, run=None):
        """then: called in the same transaction when it may go out, so a question is never recorded without being sent."""
        about, text = clean("주제", about, limit=200), clean("내용", text, limit=4000)
        ref, repeat = clean("관련 기록", ref, False, 50).upper(), clean("다시 알리는 이유", repeat_reason, False, 1000)
        key, words = norm(about), set(norm(about).split())
        if not key:
            raise Refused("주제를 알아볼 수 있게 적어 주세요.")
        if ref[:1] in ("T", "W", "M"):
            ref = f"{ref[0]}-{number(ref, ref[0])}"  # T-02 is T-2: what is looked up by it has to find it

        def work(db, now):
            if ref:
                tables = {"T": "tasks", "W": "watches", "M": "memos"}
                if ref[0] not in tables:
                    raise Refused("관련 기록은 T-, W-, M-로 시작하는 ID입니다.")
                self._row(db, tables[ref[0]], ref, ref[0])
            recent = db.execute(
                f"SELECT * FROM contacts c WHERE NOT (status='open' AND {CONTACT_END} IS NOT NULL) AND NOT (status='open' AND gone_at IS NOT NULL) AND status<>'not_delivered' AND (status='open' OR MAX(at,COALESCE(answered_at,0))>?) ORDER BY id DESC",
                (now - CONTACT_WINDOW,),
            ).fetchall()
            same = [self._contact(db, c) for c in recent if c["key"] == key]
            if same and not repeat and same[0]["by"] == me and same[0]["text"] == text:
                return {"proceed": False, "reason": "같은 내용을 이미 직접 기록했습니다. 아직 보내지 않았다면 이 기록으로 한 번만 보내 주세요. 보냈다면 다시 보내지 마세요.", "existing": same}
            if same and not repeat:
                return {"proceed": False, "reason": "같은 주제로 이미 묻거나 알렸습니다. 아래 답을 쓰고, 새 사정이 있을 때만 repeat_reason을 적어 다시 호출해 주세요.", "existing": same}
            ident = db.execute(
                "INSERT INTO contacts(kind,about,key,text,ref,actor,at,status) VALUES(?,?,?,?,?,?,?,?)",
                (kind, about, key, text, ref or None, me, now, "open" if kind == "question" else "sent"),
            ).lastrowid
            self._log(db, now, me, f"C-{ident}", "질문" if kind == "question" else "알림", about=about, text=text, repeat_reason=repeat)
            if ref:
                self._log(db, now, me, ref, "사용자에게 " + ("질문" if kind == "question" else "알림"), contact=f"C-{ident}", text=text)
            sent = then(db, now, ident) if then else None
            related = [self._contact(db, c) for c in recent
                       if c["key"] != key and ((ref and c["ref"] == ref) or len(words & set(c["key"].split())) >= 2)][:5]
            return {"proceed": True, "contact": f"C-{ident}", "related": related} | (sent or {})

        return (run or self._run)(work)

    def _superseded(self, db, q):
        return db.execute("SELECT 1 FROM events WHERE ref=? AND action IN (?,?)", (f"C-{q['id']}", SUCCEEDED, NOT_DONE)).fetchone()

    def record_answer(self, me, contact, answer="", not_delivered=False):
        """Any assistant that heard the user may pass on the first answer. An answer that is there stays: the user's own always,
        a passed-on one unless the same assistant sets right what it passed on. Refusals say nothing of what the answer is."""
        answer = clean("사용자의 답", answer, not not_delivered, 4000)

        def work(db, now):
            c = self._row(db, "contacts", contact, "C")
            if c["kind"] == "question" and ended_after(db, c["ref"], c["at"], f"C-{c['id']}"):
                raise Refused("이미 끝난 일의 질문입니다.")
            if self._superseded(db, c):
                raise Refused("이미 새로 묻거나 실행하지 않았다고 정리한 질문입니다.")
            answered = c["status"] == "answered"
            if c["status"] == "open" and c["gone_at"]:
                raise Refused("이미 끝났거나 비서가 거둔 질문이라 답이나 전달 실패를 남기지 않았습니다. 아직 답이 필요하면 새로 물으세요.")
            if not not_delivered and self._permission(db, f"C-{c['id']}"):
                raise Refused("권한을 묻는 질문의 답은 사용자가 갈피의 카드에서 직접 합니다. 들은 말을 대신 적을 수 없습니다.")
            if answered and not not_delivered and c["answer"] == answer:
                return self._contact(db, c)
            own = db.execute("SELECT 1 FROM events WHERE ref=? AND action='답' AND actor=?", (f"C-{c['id']}", USER)).fetchone()  # whatever was done to it since
            if own or answered and (not_delivered or self._answerer(db, c) != me):
                raise Refused("이미 답이 있는 기록이라 바꾸지 않았습니다. 사용자가 답을 바꿨으면 contact_user에 repeat_reason을 적어 다시 확인해 주세요.")
            if not_delivered and c["actor"] != me:
                raise Refused("보낸 비서만 전달 실패로 남길 수 있습니다.")
            status = "not_delivered" if not_delivered else "answered"
            db.execute("UPDATE contacts SET status=?,answer=?,answered_at=? WHERE id=?", (status, answer or None, now, c["id"]))
            self._log(db, now, me, f"C-{c['id']}", "전달 실패" if not_delivered else "답", text=answer, corrects=c["answer"] if answered else None)
            if c["ref"] and not not_delivered:
                self._log(db, now, me, c["ref"], "사용자의 답", contact=f"C-{c['id']}", text=answer, corrects=c["answer"] if answered else None)
            return self._contact(db, db.execute("SELECT * FROM contacts WHERE id=?", (c["id"],)).fetchone())

        return self._run(work)

    # succession

    def _succession_snapshot(self, db, retired, now):
        tasks = []
        memos = db.execute("SELECT * FROM memos WHERE owner=? ORDER BY id", (retired,)).fetchall()
        watches = []
        pending = set()
        for w in db.execute(
            "SELECT w.id,w.title,w.review,w.requester,r.id AS run_id,r.owner,r.gaps,r.last_error,r.last_ok,r.started_at,r.until,r.allowed_gap"
            " FROM watches w LEFT JOIN runs r ON r.watch=w.id AND r.ended_at IS NULL"
            " WHERE w.requester=?1 OR r.id IN (SELECT run FROM tasks WHERE state='open' AND worker=?1 AND cause LIKE 'failure:%')"
            " ORDER BY w.id", (retired,),
        ):
            needs_review = False
            if w["run_id"] is not None:
                _, needs_review = self._report_status(w, min(now, w["until"]), w["review"], ending=now >= w["until"])
                if needs_review:
                    pending.add(w["run_id"])
            if w["requester"] == retired:
                watches.append(dict(w, needs_review=needs_review))
        # An open repair becomes the report on the same task ID. If the two roles
        # already coincide, the user must explicitly see that only review will move.
        for t in db.execute("SELECT * FROM tasks WHERE state='open' AND ? IN (requester,worker,holder) ORDER BY id", (retired,)):
            checked = bool(t["review"] or t["role"] == "reviewer"
                           or (t["run"] in pending and t["cause"].startswith("failure:")))
            requester_only = bool(t["run"] and checked and t["requester"] == t["worker"])
            tasks.append(dict(t, checked=checked, requester_only=requester_only))
        running = db.execute(
            "SELECT r.id AS run_id, r.watch, w.title FROM runs r JOIN watches w ON w.id=r.watch"
            " WHERE r.owner=? AND r.ended_at IS NULL ORDER BY r.watch",
            (retired,),
        ).fetchall()
        connected = retired in self.members()
        payload = {
            "v": 2,
            "retired": retired,
            "connected": connected,
            "tasks": [[t["id"], t["title"], t["requester"], t["worker"], t["holder"], t["role"], t["turn"],
                       t["acked_at"] is not None, t["checked"], t["requester_only"]] for t in tasks],
            "memos": [[m["id"], m["title"], m["owner"], m["version"]] for m in memos],
            "watches": [[w["id"], w["title"], w["run_id"], w["owner"], w["needs_review"]] for w in watches],
            "running": [[r["watch"], r["run_id"], r["title"]] for r in running],
        }
        basis = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return tasks, memos, watches, running, connected, basis

    def succession_counts(self):
        """Count movable items (open tasks, memos, watch requests) per assistant name, excluding USER."""
        def work(db, now):
            counts = {}

            def add(who):
                if who and who != USER:
                    counts[who] = counts.get(who, 0) + 1

            for t in db.execute("SELECT requester,worker,holder FROM tasks WHERE state='open'").fetchall():
                for who in {t["requester"], t["worker"], t["holder"]}:
                    add(who)
            for m in db.execute("SELECT owner FROM memos").fetchall():
                add(m["owner"])
            for w in db.execute("SELECT requester FROM watches").fetchall():
                add(w["requester"])
            return counts

        return self._look(work)

    def succession_preview(self, retired):
        retired = clean("넘기는 비서", retired, limit=200)
        if retired == USER:
            raise Refused("사용자의 일은 넘길 수 없습니다.")

        def work(db, now):
            tasks, memos, watches, running, connected, basis = self._succession_snapshot(db, retired, now)
            candidates = sorted(name for name in self.members() if name not in (retired, USER))
            return {
                "retired": retired,
                "connected": connected,
                "candidates": candidates,
                "basis": basis,
                "tasks": [
                    {
                        "id": f"T-{t['id']}", "title": t["title"], "turn": t["turn"],
                        "requester": t["requester"], "worker": t["worker"], "holder": t["holder"], "role": t["role"],
                        "requester_only": t["requester_only"],
                    }
                    for t in tasks
                ],
                "memos": [{"id": f"M-{m['id']}", "title": m["title"], "version": m["version"]} for m in memos],
                "watches": [{"id": f"W-{w['id']}", "title": w["title"], "needs_review": w["needs_review"]} for w in watches],
                "still_run_by_retired": [{"id": f"W-{r['watch']}", "title": r["title"]} for r in running],
                "counts": {
                    "tasks": len(tasks),
                    "memos": len(memos),
                    "watches": len(watches),
                    "total": len(tasks) + len(memos) + len(watches),
                    "still_run_by_retired": len(running),
                },
            }

        return self._look(work)

    def _has_worked(self, db, t, who):
        """Has this assistant been the one doing the task, now or ever? Read from its history: successions move the names on the task."""
        if t["worker"] == who or (t["run"] and db.execute(
                "SELECT 1 FROM runs WHERE id=? AND owner=?", (t["run"], who)).fetchone()):
            return True
        worker = None
        for e in db.execute("SELECT action,data FROM events WHERE ref=? ORDER BY id", (f"T-{t['id']}",)):
            d = json.loads(e["data"])
            if e["action"] in ("요청", "다시 맡김") or (e["action"] == "승계" and not d.get("requester_only") and d.get("from") == worker):
                worker = d.get("to")
                if worker == who:
                    return True
        return False

    def _self_checked(self, db, tasks, watches, retired, successor):
        """Only watch reports require separation in both directions. Ordinary work
        still permits the asker to take over from the worker."""
        out = [f"T-{t['id']}" for t in tasks
               if t["checked"] and ((t["requester"] == retired and self._has_worked(db, t, successor))
                                    or (t["run"] and t["worker"] == retired and t["requester"] == successor))]
        return out + [f"W-{w['id']}" for w in watches if w["needs_review"] and w["owner"] == successor]

    def succeed(self, me, retired, successor, user_quote=None, *, basis=None, once=None, source=None):
        if me != USER or source != SUCCESSION_SOURCE:
            raise Refused("비서 승계는 로그인한 사용자가 갈피 화면에서 직접 실행할 때만 가능합니다.")
        retired = clean("넘기는 비서", retired, limit=200)
        successor = clean("받는 비서", successor, limit=200)
        if retired == USER:
            raise Refused("사용자의 일은 넘길 수 없습니다.")
        if successor == USER:
            raise Refused("사용자에게는 승계할 수 없습니다.")
        if retired == successor:
            raise Refused("서로 다른 비서여야 합니다.")
        if not (isinstance(basis, str) and SUCCESSION_BASIS.fullmatch(basis)):
            raise Refused("화면 목록 기준을 확인해 주세요. 화면을 새로 고친 뒤 다시 시도해 주세요.")
        if not (isinstance(once, str) and SUCCESSION_ONCE.fullmatch(once)):
            raise Refused("요청 번호를 확인해 주세요.")

        def work(db, now):
            prev = db.execute(
                "SELECT ref,data FROM events WHERE action='승계' AND actor=? AND json_extract(data,'$.once')=? ORDER BY id",
                (USER, once),
            ).fetchall()
            if prev:
                first = json.loads(prev[0]["data"])
                if (first.get("from") != retired or first.get("to") != successor
                        or first.get("basis") != basis or first.get("source") != SUCCESSION_SOURCE):
                    raise Refused("이미 다른 승계 요청에 쓴 요청 번호입니다.")
                return {
                    "retired": retired,
                    "successor": successor,
                    "moved": [r["ref"] for r in prev],
                    "still_run_by_retired": list(first.get("still_run_by_retired") or []),
                    "once": once,
                    "basis": basis,
                }
            self._member(successor)
            tasks, memos, watches, running, _, current_basis = self._succession_snapshot(db, retired, now)
            own = self._self_checked(db, tasks, watches, retired, successor)
            if own:
                raise Refused(f"{', '.join(own)}에서 {successor}이(가) 스스로 검수하게 되어 아무것도 넘기지 않았습니다. "
                              "다른 비서를 받는 비서로 골라 주세요. 고를 비서가 없으면 새 비서를 먼저 연결해 주세요.")
            if current_basis != basis:
                raise Refused("그 사이 옮길 목록이 바뀌었습니다. 목록을 다시 확인한 뒤 시도해 주세요.")
            if not (tasks or memos or watches):
                raise Refused("옮길 열린 작업, 메모, 추적 요청이 없습니다.")
            still_running = [f"W-{r['watch']}" for r in running]
            moved = []
            for t in tasks:
                ref = f"T-{t['id']}"
                db.execute(
                    "UPDATE tasks SET requester=CASE requester WHEN ? THEN ? ELSE requester END,"
                    "worker=CASE worker WHEN ? THEN ? ELSE worker END WHERE id=?",
                    (retired, successor, retired, t["worker"] if t["requester_only"] else successor, t["id"]),
                )
                if t["holder"] == retired and (not t["requester_only"] or t["role"] == "reviewer"):
                    self._give(db, now, t, successor, t["role"], t["next_action"])
                self._log(
                    db, now, USER, ref, "승계", t["turn"],
                    **{"from": retired}, to=successor, source=SUCCESSION_SOURCE,
                    requester_only=t["requester_only"] or None,
                    once=once, basis=basis, still_run_by_retired=still_running,
                )
                moved.append(ref)
            for m in memos:
                ref = f"M-{m['id']}"
                db.execute("UPDATE memos SET owner=? WHERE id=?", (successor, m["id"]))
                self._log(
                    db, now, USER, ref, "승계",
                    **{"from": retired}, to=successor, source=SUCCESSION_SOURCE,
                    once=once, basis=basis, still_run_by_retired=still_running,
                )
                moved.append(ref)
            for w in watches:
                ref = f"W-{w['id']}"
                db.execute("UPDATE watches SET requester=? WHERE id=?", (successor, w["id"]))
                self._log(
                    db, now, USER, ref, "승계",
                    **{"from": retired}, to=successor, source=SUCCESSION_SOURCE,
                    once=once, basis=basis, still_run_by_retired=still_running,
                )
                moved.append(ref)
            if self.on_succeed:
                self.on_succeed(db, now)
            return {
                "retired": retired,
                "successor": successor,
                "moved": moved,
                "still_run_by_retired": still_running,
                "once": once,
                "basis": basis,
            }

        return self._run(work)

    # reading

    def _inbox_rows(self, db, me, now):
        """The rows behind the inbox, so that its views count the same things."""
        mine = db.execute("SELECT * FROM tasks WHERE state='open' AND holder=? ORDER BY handed_at", (me,)).fetchall()
        asked = db.execute("SELECT * FROM tasks WHERE state='open' AND requester=? AND holder<>? ORDER BY handed_at", (me, me)).fetchall()
        return {
            "mine": mine,
            "stalled_requests": [t for t in asked if self._stalled(t, now)],
            "recent_results": db.execute("SELECT * FROM tasks WHERE state='closed' AND requester=? AND worker<>? AND closed_at>? ORDER BY closed_at DESC",
                                         (me, me, now - RESULT_WINDOW)).fetchall(),
            "watches_i_run": db.execute("SELECT w.* FROM watches w JOIN runs r ON r.watch=w.id WHERE r.ended_at IS NULL AND r.owner=? ORDER BY w.id",
                                        (me,)).fetchall(),
            "my_open_questions": db.execute("SELECT * FROM contacts c WHERE status='open' AND gone_at IS NULL AND actor=? "
                                            f"AND {CONTACT_END} IS NULL ORDER BY id", (me,)).fetchall(),
        }

    def inbox(self, me):
        def work(db, now):
            rows = self._inbox_rows(db, me, now)
            mine = rows["mine"]
            return {
                "me": me, "now": stamp(now),
                "to_receive": [self._brief(t, now) for t in mine if t["acked_at"] is None],
                "holding": [self._brief(t, now) for t in mine if t["acked_at"] is not None],
                "stalled_requests": [self._brief(t, now) for t in rows["stalled_requests"]],
                "recent_results": [self._brief(t, now) for t in rows["recent_results"]],
                "watches_i_run": [self._watch(db, w, now) for w in rows["watches_i_run"]],
                "my_open_questions": [self._contact(db, c) for c in rows["my_open_questions"]],
            }

        return self._run(work)

    def get(self, ref):
        ref = str(ref).strip().upper()

        def work(db, now):
            if ref.startswith("T-"):
                t = self._row(db, "tasks", ref, "T")
                out = self._brief(t, now) | {"now": stamp(now), "goal": t["goal"], "done_when": t["done_when"], "created_at": stamp(t["created_at"])}
                if t["run"]:
                    out["watch"] = "W-%d" % db.execute("SELECT watch FROM runs WHERE id=?", (t["run"],)).fetchone()[0]
                above, up = [], t["parent"]
                while up:
                    p = self._task(db, up)
                    above.append({k: v for k, v in self._brief(p, now).items() if k in ("id", "title", "state", "worker", "summary")} | {"goal": p["goal"]})
                    up = p["parent"]
                out["above"] = above
                out["below"] = [self._brief(c, now) for c in db.execute("SELECT * FROM tasks WHERE parent=? ORDER BY id", (t["id"],))]
            elif ref.startswith("M-"):
                out = self._memo(self._row(db, "memos", ref, "M"))
            elif ref.startswith("W-"):
                out = self._watch(db, self._row(db, "watches", ref, "W"), now)
            elif ref.startswith("C-"):
                out = self._contact(db, self._row(db, "contacts", ref, "C"))
            else:
                raise Refused("T-(작업), M-(메모), W-(추적), C-(사용자 질문·알림) 중 하나의 ID가 필요합니다.")
            return out | {"history": self._events(db, ref)}

        return self._look(work)

    def search(self, query="", tag="", include_closed=False, limit=20):
        words, limit = norm(query).split(), max(1, min(int(limit), 50))
        tag = tag.strip().lstrip("#")

        def hit(*texts):
            blob = norm(" ".join(x or "" for x in texts))
            return all(w in blob for w in words)

        def work(db, now):
            out = {"memos": [self._memo(m) for m in db.execute("SELECT * FROM memos ORDER BY updated_at DESC")
                             if hit(m["title"], m["body"], m["tags"]) and (not tag or tag in json.loads(m["tags"]))][:limit]}
            if tag:
                return out
            out["tasks"] = [self._brief(t, now) for t in db.execute("SELECT * FROM tasks ORDER BY state DESC, id DESC")
                            if (include_closed or t["state"] == "open") and hit(t["title"], t["goal"], t["summary"])][:limit]
            watches = [self._watch(db, w, now) for w in db.execute("SELECT * FROM watches ORDER BY id DESC") if hit(w["title"], w["target"], w["condition"])]
            out["watches"] = [w for w in watches if include_closed or w["run"]["running"] or w["open_tasks"]][:limit]
            out["user_contacts"] = [self._contact(db, c) for c in db.execute("SELECT * FROM contacts ORDER BY id DESC")
                                    if hit(c["about"], c["text"], c["answer"])][:limit]
            return out

        return self._look(work)

    def overview(self):
        """Everything the web page lists. Open work comes as trees; a tree stays whole until every task in it is closed."""
        def work(db, now):
            moved = {e["ref"]: e["at"] for e in db.execute("SELECT ref,MAX(at) AS at FROM events WHERE ref LIKE 'T-%' GROUP BY ref")}
            tasks, below = db.execute("SELECT * FROM tasks ORDER BY id").fetchall(), {}
            for t in tasks:
                below.setdefault(t["parent"], []).append(t)

            def tree(t):
                return self._brief(t, now) | {"below": [tree(c) for c in below.get(t["id"], [])]}

            def flat(node):
                return [node] + [n for c in node["below"] for n in flat(c)]

            groups = []
            for root in below.get(None, []):
                node = tree(root)
                nodes = flat(node)
                if any(n["state"] == "open" for n in nodes):
                    groups.append((not any("stalled" in n for n in nodes), -max(moved[n["id"]] for n in nodes), node))
            groups.sort(key=lambda g: g[:2])
            today = datetime.fromtimestamp(now, KST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            stalled = sum(bool(self._stalled(t, now)) for t in tasks)
            watches = [self._watch(db, w, now) for w in db.execute("SELECT * FROM watches ORDER BY id DESC LIMIT 100")]
            return {
                "now": stamp(now), "groups": [g[2] for g in groups],
                "stalled": stalled, "moving": sum(t["state"] == "open" for t in tasks) - stalled,
                "closed_today": sum(t["state"] == "closed" and t["closed_at"] >= today for t in tasks),
                "closed": [self._brief(t, now) for t in db.execute("SELECT * FROM tasks WHERE state='closed' ORDER BY closed_at DESC, id DESC LIMIT 100")],
                "watches": watches, "broken": sum(w["run"]["running"] and not w["run"]["healthy"] for w in watches),
                "memos": [self._memo(m, False) for m in db.execute("SELECT * FROM memos ORDER BY updated_at DESC LIMIT 100")],
                "contacts": [self._contact(db, c) for c in db.execute("SELECT * FROM contacts ORDER BY id DESC LIMIT 100")],
            }

        return self._run(work)
