"""Review v2. Capture the possible targets when the user writes, before any
assistant can take, answer, move or register that message as something else.
A candidate is a routing question for the assistant, never a review request.
"""
import hashlib
import json

from store import USER, Refused, stamp

TERM = "검수 조건"
SHIFTED = "대화 옮김"  # in the history of a task: it belongs to another conversation from here on
# The moves of tasks that are borne out: by the event of the task's history each one names and by both messages of the program.
# A row without them says nothing.
MOVES = f"""SELECT v.* FROM task_moves v
 JOIN events e ON e.id=v.event AND e.ref='T-'||v.task AND e.action='{SHIFTED}' AND e.actor=v.actor
      AND json_extract(e.data,'$.from')='H-'||v.was AND json_extract(e.data,'$.to')='H-'||v.chat
 JOIN messages g ON g.id=v.gone AND g.chat=v.was AND g.sender='system' AND g.task=v.task
 JOIN messages a ON a.id=v.come AND a.chat=v.chat AND a.sender='system' AND a.task=v.task AND a.id>g.id"""
LINE = 100  # messages of one reply thread that are followed
SCHEMA = """
CREATE TABLE IF NOT EXISTS review_epoch(
 v INTEGER PRIMARY KEY CHECK(v=2), through_message INTEGER NOT NULL, through_event INTEGER NOT NULL,
 actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS review_inputs(
 task INTEGER NOT NULL REFERENCES tasks(id), message INTEGER NOT NULL REFERENCES messages(id),
 route TEXT NOT NULL CHECK(route IN ('direct','reply','request','unassigned','command')),
 PRIMARY KEY(task,message));
CREATE INDEX IF NOT EXISTS review_message ON review_inputs(message);
CREATE INDEX IF NOT EXISTS reply_answered ON reply_edges(parent);
CREATE TABLE IF NOT EXISTS review_snapshot(
 id INTEGER PRIMARY KEY, task INTEGER NOT NULL REFERENCES tasks(id), turn INTEGER NOT NULL,
 position INTEGER NOT NULL, evidence TEXT NOT NULL, basis TEXT NOT NULL UNIQUE,
 actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS review_snapshot_task ON review_snapshot(task);
CREATE TABLE IF NOT EXISTS review_cleanup(
 v INTEGER PRIMARY KEY CHECK(v=2), actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL,
 approval INTEGER NOT NULL REFERENCES messages(id), receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_batches(
 id INTEGER PRIMARY KEY, actor TEXT NOT NULL CHECK(actor='system'), at INTEGER NOT NULL,
 decided INTEGER NOT NULL UNIQUE REFERENCES events(id), manifest_hash TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_retired(basis TEXT PRIMARY KEY, batch INTEGER NOT NULL REFERENCES review_batches(id));
"""


for table in ("review_epoch", "review_snapshot", "review_cleanup", "review_batches", "review_retired", "review_inputs"):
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


def home(chat):
    """SQL, over a task `t` and its `placed` row `p`: conversation `chat` is one of the task's, or was one before a move that is borne out.
    A past one counts only while it is a conversation of the one who does the task. Which words are asked about is all this decides:
    it grants nothing."""
    return f"""({chat} IN (t.chat,p.source,p.chat) OR EXISTS({MOVES} JOIN chats h ON h.id={chat} AND h.who=t.worker
                 WHERE v.task=t.id AND {chat} IN (v.was,v.chat)))"""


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
    if parent and not targets:
        # Only a single answer to one user-tagged message carries that exact
        # target forward. A shared or ambiguous answer remains unassigned.
        edges = db.execute("""SELECT o.task FROM messages a JOIN reply_edges r ON r.message=a.id
                              JOIN messages u ON u.id=r.parent
                              LEFT JOIN own_tasks o ON o.message=u.id
                              WHERE a.id=? AND a.chat=? AND a.sender=r.owner AND u.sender=?""",
                           (parent, chat, USER)).fetchall()
        total = db.execute("SELECT count(*) FROM reply_edges WHERE message=?", (parent,)).fetchone()[0]
        sources = db.execute("SELECT parent FROM reply_sources WHERE message=? ORDER BY position", (parent,)).fetchall()
        if total == 1 and len(sources) == 1 and len(edges) == 1 and edges[0][0] is not None:
            targets = {edges[0][0]}
    # The exact command names its own task, also when it is written as a reply.
    commanded = command and db.execute(f"""SELECT 1 FROM tasks t LEFT JOIN placed p ON p.task=t.id
                                           WHERE t.id=:task AND t.state='open' AND t.requester=:user AND {home(':chat')}""",
                                       dict(task=command, user=USER, chat=chat)).fetchone()
    if commanded:
        db.execute("INSERT INTO review_inputs VALUES(?,?,'command')", (command, message))
    if targets:
        db.executemany("INSERT OR IGNORE INTO review_inputs VALUES(?,?,'reply')", [(i, message) for i in targets])
        _also_named(db, message, chat, named)
    elif not commanded:
        db.execute(f"""INSERT INTO review_inputs SELECT t.id,:message,'unassigned'
                       FROM tasks t LEFT JOIN placed p ON p.task=t.id
                       WHERE t.state='open' AND t.requester=:user AND {home(':chat')}""",
                   dict(message=message, user=USER, chat=chat))
    if parent and not commanded:
        _ask_up_the_thread(db, message, chat, parent)


def _narrowed(db, message):
    """The user's own words put on one task, or given as the whole command for one."""
    return db.execute("""SELECT 1 FROM own_tasks WHERE message=?1
                         UNION ALL SELECT 1 FROM review_inputs WHERE message=?1 AND route='command'""", (message,)).fetchone()


def _thread(db, start, up):
    """`start` and what it answers (`up`), or what answers it, along the reply edges, which never leave a chat.
    It does not go on past narrowed words; going down, the request it starts from does not count as such.
    None when there is more than is followed: the caller then asks all that the thread could have reached."""
    here, there = ("message", "parent") if up else ("parent", "message")
    seen, todo = set(), [start]
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        if len(seen) >= LINE:
            return None
        seen.add(m)
        if (up or m != start) and _narrowed(db, m):
            continue
        todo += [r[0] for r in db.execute(f"SELECT {there} FROM reply_edges WHERE {here}=?", (m,))]
    return seen


def _ask_up_the_thread(db, message, chat, parent):
    """Besides what the parent itself is about: the tasks of everything it answers, however far up, so that a
    request shared by several tasks still asks all of them. Only ever a routing question."""
    thread = _thread(db, parent, True)
    if thread is None:
        # Too long to follow. Every task anything in this conversation could belong to is asked instead.
        which = f"""t.id IN (SELECT a.task FROM asked a JOIN messages m ON m.id=a.message WHERE m.chat=:chat
                   UNION SELECT i.task FROM review_inputs i JOIN messages m ON m.id=i.message
                         WHERE m.chat=:chat AND i.route IN ('request','direct','command')
                   UNION SELECT task FROM messages WHERE chat=:chat AND task IS NOT NULL
                   UNION SELECT o.task FROM own_tasks o JOIN messages m ON m.id=o.message WHERE m.chat=:chat)
                   OR EXISTS(SELECT 1 FROM (SELECT t.id AS self) LEFT JOIN placed p ON p.task=self WHERE {home(':chat')})"""
    else:
        ids = ",".join(str(int(i)) for i in thread)
        which = f"""t.id IN (SELECT task FROM asked WHERE message IN ({ids})
                    UNION SELECT task FROM messages WHERE id IN ({ids}) AND task IS NOT NULL
                    UNION SELECT task FROM own_tasks WHERE message IN ({ids})
                    UNION SELECT task FROM review_inputs WHERE message IN ({ids}) AND route IN ('request','direct','command'))"""
    db.execute(f"""INSERT OR IGNORE INTO review_inputs SELECT t.id,:message,'unassigned' FROM tasks t
                   WHERE t.state='open' AND t.requester=:user AND ({which})""",
               dict(message=message, chat=chat, user=USER))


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
    db.executemany(f"""INSERT OR IGNORE INTO review_inputs SELECT t.id,:message,'unassigned'
                       FROM tasks t LEFT JOIN placed p ON p.task=t.id
                       WHERE t.id=:task AND t.state='open' AND t.requester=:user AND {home(':chat')}""",
                   [dict(message=message, task=i, user=USER, chat=chat) for i in named if 0 < i < 1 << 63])


def attach(db, task, messages):
    """Also capture intervening words, including in a destination branch
    created before the task. Never use second-resolution timestamps."""
    db.executemany("INSERT OR IGNORE INTO review_inputs VALUES(?,?,'request')", [(task, i) for i in messages])
    db.execute(f"""INSERT OR IGNORE INTO review_inputs
                  SELECT t.id,m.id,'unassigned' FROM tasks t LEFT JOIN placed p ON p.task=t.id
                  JOIN messages m ON m.chat IN (SELECT c.id FROM chats c WHERE {home('c.id')})
                  WHERE t.id=? AND m.sender=? AND m.id>? AND m.task IS NULL
                  AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id)
                  AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND route IN ('reply','command'))""",
               (task, USER, min(messages)))
    _ask_down_the_threads(db, task, messages)


def arrive(db, task, chat, since, wrote, named=(), request=None):
    """A task came to conversation `chat` by a move. Words said there after `since`, when it was asked for, were routed to the tasks
    that were there then, so they are asked about it now: all but those the user put on other work (chosen, commanded or answered),
    unless they name it (`named`). `request`: the user's words that asked for the move. `wrote`: what the program wrote there after a
    button, which is never asked about here: a row in `review_inputs`, which stays for good, would pass it off as typed."""
    if not db.execute("SELECT 1 FROM tasks WHERE id=? AND state='open' AND requester=?", (task, USER)).fetchone():
        return
    db.execute("""INSERT OR IGNORE INTO review_inputs SELECT :task,m.id,'unassigned' FROM messages m
                  WHERE m.chat=:chat AND m.sender=:user AND m.id>:since AND m.id NOT IN (SELECT value FROM json_each(:wrote))
                  AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id AND task<>:task)
                  AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND task<>:task AND route IN ('direct','reply','command'))""",
               dict(task=task, chat=chat, user=USER, since=since, wrote=json.dumps(wrote)))
    db.executemany("INSERT OR IGNORE INTO review_inputs VALUES(?,?,'unassigned')",
                   [(task, i) for i in [*named, *([request] if request else ())]])


def _ask_down_the_threads(db, task, requests):
    """Words said before this task was registered, anywhere in the replies below its requests: they were routed
    to the tasks there were, and `route` could not yet ask this one. The other side of `_ask_up_the_thread`."""
    threads = [_thread(db, i, False) for i in requests]
    asked = ",".join(str(int(i)) for i in requests)
    if None in threads:  # too long to follow: everything the user said there since
        where = f"m.chat IN (SELECT chat FROM messages WHERE id IN ({asked}))"
    else:
        where = f"m.id IN ({','.join(str(int(i)) for i in set().union(*threads))})"
    db.execute(f"""INSERT OR IGNORE INTO review_inputs SELECT :task,m.id,'unassigned' FROM messages m
                   WHERE m.sender=:user AND m.id>:first AND {where}
                   AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id)
                   AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND route='command')""",
               dict(task=task, user=USER, first=min(requests)))


def retired(db):
    """The frozen holds that an approved cleanup has set aside: of the one receipt of the first form and of every batch."""
    have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('review_cleanup','review_retired')")}
    out = set()
    if "review_cleanup" in have:
        for r in db.execute("SELECT receipt FROM review_cleanup"):
            out |= {x["basis"] for x in json.loads(r[0])["manifest"]}
    if "review_retired" in have:  # not yet there in a database no newer program has opened
        out |= {r[0] for r in db.execute("SELECT basis FROM review_retired")}
    return out


def snapshots(db, task):
    gone = retired(db)
    for r in db.execute("SELECT * FROM review_snapshot WHERE task=? ORDER BY id", (task,)):
        if r["basis"] in gone:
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
