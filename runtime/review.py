"""Review v2. Capture the possible targets when the user writes, before any
assistant can take, answer, move or register that message as something else.
A candidate is a routing question for the assistant, never a review request.
"""
import hashlib
import json

from store import USER, Refused, stamp

TERM = "검수 조건"
SCHEMA = """
CREATE TABLE IF NOT EXISTS review_epoch(
 v INTEGER PRIMARY KEY CHECK(v=2), through_message INTEGER NOT NULL, through_event INTEGER NOT NULL,
 actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS review_inputs(
 task INTEGER NOT NULL REFERENCES tasks(id), message INTEGER NOT NULL REFERENCES messages(id),
 route TEXT NOT NULL CHECK(route IN ('direct','reply','request','unassigned','command')),
 PRIMARY KEY(task,message));
CREATE INDEX IF NOT EXISTS review_message ON review_inputs(message);
CREATE TABLE IF NOT EXISTS review_snapshot(
 id INTEGER PRIMARY KEY, task INTEGER NOT NULL REFERENCES tasks(id), turn INTEGER NOT NULL,
 position INTEGER NOT NULL, evidence TEXT NOT NULL, basis TEXT NOT NULL UNIQUE,
 actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS review_snapshot_task ON review_snapshot(task);
CREATE TABLE IF NOT EXISTS review_cleanup(
 v INTEGER PRIMARY KEY CHECK(v=2), actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL,
 approval INTEGER NOT NULL REFERENCES messages(id), receipt TEXT NOT NULL);
"""


for table in ("review_epoch", "review_snapshot", "review_cleanup", "review_inputs"):
    for action in ("UPDATE", "DELETE"):
        SCHEMA += f"""CREATE TRIGGER IF NOT EXISTS {table}_{action} BEFORE {action} ON {table}
                      BEGIN SELECT RAISE(ABORT, 'immutable review record'); END;
                      """


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def initialize(db, now):
    db.execute("BEGIN IMMEDIATE")
    try:
        if not db.execute("SELECT 1 FROM review_epoch WHERE v=2").fetchone():
            if db.execute("SELECT 1 FROM tasks WHERE requester=?", (USER,)).fetchone():
                raise Refused("기존 작업은 검수 조건 v2 스냅샷을 먼저 만들어야 합니다.")
            db.execute("INSERT INTO review_epoch VALUES(2,0,0,'system',?)", (now,))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def route(db, message, chat, task=None, parent=None, command=None, named=()):
    task = task or (not parent and _asked_about(db, message)) or None
    if task:
        db.execute("INSERT INTO review_inputs VALUES(?,?,'direct')", (task, message))
        _also_named(db, message, chat, named)
        return
    # A direct reply to an identifiable task belongs there. A shared
    # request keeps every candidate, even if reply(task=...) picks one.
    targets = parent and {r[0] for r in db.execute(
        "SELECT task FROM asked WHERE message=?1 UNION SELECT task FROM messages WHERE id=?1 AND task IS NOT NULL",
        (parent,))}
    if targets:
        db.executemany("INSERT INTO review_inputs VALUES(?,?,'reply')", [(i, message) for i in targets])
        _also_named(db, message, chat, named)
    elif command and db.execute("""SELECT 1 FROM tasks t LEFT JOIN placed p ON p.task=t.id
                                   WHERE t.id=? AND t.state='open' AND t.requester=? AND ? IN (t.chat,p.source,p.chat)""",
                                (command, USER, chat)).fetchone():
        db.execute("INSERT INTO review_inputs VALUES(?,?,'command')", (command, message))
    else:
        db.execute("""INSERT INTO review_inputs SELECT t.id,?,'unassigned'
                      FROM tasks t LEFT JOIN placed p ON p.task=t.id
                      WHERE t.state='open' AND t.requester=? AND ? IN (t.chat,p.source,p.chat)""",
                   (message, USER, chat))
    if parent and not command:
        # The parent may be the answer to a request shared by several tasks: ask those too. One step along
        # the reply edges, which never leave a chat.
        db.execute("""INSERT OR IGNORE INTO review_inputs
                      SELECT t.id,:message,'unassigned' FROM reply_edges up
                      JOIN (SELECT task,message FROM asked
                            UNION SELECT task,message FROM review_inputs WHERE route='request') i ON i.message=up.parent
                      JOIN tasks t ON t.id=i.task AND t.state='open' AND t.requester=:user
                      WHERE up.message=:parent""", dict(message=message, parent=parent, user=USER))


def _asked_about(db, message):
    """A question recorded without a message of its own (Store.contact_user alone) still names its task. That link
    is taken only for the question of the assistant who holds the task."""
    row = db.execute(
        """SELECT t.id FROM messages m JOIN contacts q ON q.id=COALESCE(m.contact,
             CASE WHEN m.about LIKE 'C-%' THEN CAST(substr(m.about,3) AS INTEGER) END)
           JOIN tasks t ON q.ref='T-'||t.id
           WHERE m.id=? AND t.state='open' AND t.requester=? AND t.worker=q.actor
           AND NOT EXISTS(SELECT 1 FROM messages s WHERE s.contact=q.id AND s.sender<>?)""",
        (message, USER, USER)).fetchone()
    return row and row[0]


def _also_named(db, message, chat, named):
    """A task written by number is asked too: whoever the user was talking to cannot answer for it."""
    db.executemany("""INSERT OR IGNORE INTO review_inputs SELECT t.id,?,'unassigned'
                      FROM tasks t LEFT JOIN placed p ON p.task=t.id
                      WHERE t.id=? AND t.state='open' AND t.requester=? AND ? IN (t.chat,p.source,p.chat)""",
                   [(message, i, USER, chat) for i in named if 0 < i < 1 << 63])


def attach(db, task, messages):
    """Also capture intervening words, including in a destination branch
    created before the task. Never use second-resolution timestamps."""
    db.executemany("INSERT OR IGNORE INTO review_inputs VALUES(?,?,'request')", [(task, i) for i in messages])
    db.execute("""INSERT OR IGNORE INTO review_inputs
                  SELECT t.id,m.id,'unassigned' FROM tasks t LEFT JOIN placed p ON p.task=t.id
                  JOIN messages m ON m.chat IN (t.chat,p.source,p.chat)
                  WHERE t.id=? AND m.sender=? AND m.id>? AND m.task IS NULL
                  AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id)
                  AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND route IN ('reply','command'))""",
               (task, USER, min(messages)))
    # Words said before this task was registered, in reply to its request or to the answer linked to that:
    # they were routed to the tasks there were, and `route` could not yet ask this one.
    db.executemany("""INSERT OR IGNORE INTO review_inputs
                      SELECT :task,m.id,'unassigned' FROM reply_edges up JOIN messages m ON m.id=up.message
                      WHERE (up.parent=:request OR up.parent IN (SELECT message FROM reply_edges WHERE parent=:request))
                      AND m.sender=:user AND m.id>:first AND m.task IS NULL
                      AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id)
                      AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND route='command')""",
                   [dict(task=task, request=i, user=USER, first=min(messages)) for i in messages])


def snapshots(db, task):
    cleanup = db.execute("SELECT receipt FROM review_cleanup WHERE v=2").fetchone()
    retired = {x["basis"] for x in json.loads(cleanup[0])["manifest"]} if cleanup else set()
    for r in db.execute("SELECT * FROM review_snapshot WHERE task=? ORDER BY id", (task,)):
        if r["basis"] in retired:
            continue
        e = json.loads(r["evidence"])
        src = None
        if e["kind"] == "message":
            src = dict(chat=e["chat"], message=e["id"], quote=e["text"][:160],
                       full_text=e["text"], source_hash=e["hash"])
        yield dict(pos=(r["position"], 0, 0), scope="task", origin="legacy_snapshot", by="system",
                   event=None, reason="이전 버전에서 보류한 검수 조건입니다.", source=src,
                   alarm=r["basis"], result_event=None)


def sources(db, t):
    for m in db.execute("""SELECT m.*,i.route,c.who FROM review_inputs i JOIN messages m ON m.id=i.message
                            JOIN chats c ON c.id=m.chat WHERE i.task=? AND m.sender=? ORDER BY m.id""", (t["id"], USER)):
        yield dict(source_message=m["id"], chat=f"H-{m['chat']}", route=m["route"], text=m["text"],
                   source_hash=digest(m["text"]), boundary=m["id"], accessible=m["who"] == t["worker"])
    for e in db.execute("""SELECT * FROM events WHERE ref=? AND actor=? AND id>(SELECT through_event FROM review_epoch)
                           AND (action IN ('다시 엶','결정') OR action='끝냄' AND json_extract(data,'$.outcome')='returned')
                           ORDER BY id""", (f"T-{t['id']}", USER)):
        d = json.loads(e["data"])
        text = d.get("choice", d.get("text", d.get("summary")))
        yield dict(source_event=e["id"], route=e["action"], text=text, source_hash=digest(text),
                   boundary=d["messages_through"], accessible=True)


def exclusions(db, t):
    """Project message-side decisions without exposing neighbouring task IDs."""
    for row in db.execute("""SELECT e.id,e.actor,e.at,e.data,m.id mid,m.chat,m.text FROM review_inputs i
                             JOIN messages m ON m.id=i.message JOIN chats c ON c.id=m.chat
                             JOIN events e ON e.ref='message-'||i.message
                             WHERE i.task=? AND i.route='unassigned' AND e.actor=c.who
                             AND e.action='검수 대상 제외' AND m.sender=?""", (t["id"], USER)):
        d = json.loads(row["data"])
        if (d["v"] == 2 and d["term"] == "no_effect" and d["source_message"] == row["mid"]
                and d["chat"] == f"H-{row['chat']}" and digest(row["text"]) == d["source_hash"]
                and f"T-{t['id']}" in d["targets"]):
            yield dict(v=2, event=row["id"], at=stamp(row["at"]), actor=row["actor"], term="no_effect",
                       scope="task", origin="assistant_interpreted", source_actor=USER, reason=d["reason"],
                       source=dict(chat=d["chat"], message=row["mid"], quote=row["text"], full_text=row["text"],
                                   quote_start=0, quote_end=len(row["text"]), source_hash=d["source_hash"]),
                       active=False, result_event=None, alarm=None)


def pending(db, t, terms, plan):
    if t["state"] != "open":
        return []
    done = set()
    for e in terms["entries"]:
        s = e["source"]
        if not s or e["actor"] != t["worker"] or e["origin"] != "assistant_interpreted" or e["source_actor"] != USER:
            continue
        if e["term"] == "hold" or (e["v"] == 2 and e["term"] in ("no_effect", "aside") and s["quote"] == s["full_text"]):
            done.add((s.get("message"), s.get("event"), s["source_hash"]))
    # A later, verified user release covers earlier review requirements only.
    # An expired result release never covers a new cycle.
    through = terms["_pos"] if terms["state"] == "released" else (-1, 0, 0)
    out = []
    for s in sources(db, t):
        mid, eid = s.get("source_message"), s.get("source_event")
        if plan and plan["plan"]["review"] == "required" and mid in plan["sources"]:
            continue
        if (mid, eid, s["source_hash"]) in done or (s["boundary"], int(bool(eid)), eid or 0) <= through:
            continue
        if not s.pop("accessible"):
            out.append({"route": "inaccessible"})
        else:
            s.pop("boundary")
            out.append(s)
    return out


def unrelated(store, db, now, me, source, targets, reason):
    """A single message-side routing receipt, never a blanket chat exemption."""
    mid = source["source_message"]
    for ref, turn in targets.items():
        t = store._row(db, "tasks", ref, "T")
        if (ref != f"T-{t['id']}" or type(turn) is not int or turn != t["turn"] or t["worker"] != me
                or t["state"] != "open" or t["requester"] != USER or not db.execute(
                    "SELECT 1 FROM review_inputs WHERE task=? AND message=? AND route='unassigned'",
                    (t["id"], mid)).fetchone()):
            raise Refused("같은 담당자의 미지정 메시지와 작업별 현재 차례를 확인하세요.")
    name = f"message-{mid}"
    data = dict(v=2, term="no_effect", source_message=mid, source_hash=source["source_hash"],
                chat=source["chat"], targets=targets, reason=reason)
    for e in db.execute("SELECT id,data FROM events WHERE ref=? AND actor=? AND action='검수 대상 제외'", (name, me)):
        if json.loads(e["data"]) == data:
            return {"already_recorded": True, "event": e["id"]}
    store._log(db, now, me, name, "검수 대상 제외", **data)
    return {"recorded": True, "event": db.execute("SELECT last_insert_rowid()").fetchone()[0]}
