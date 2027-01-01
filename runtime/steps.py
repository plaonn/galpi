"""Branch progress. step_homes is the only membership relation. steps.task is a reference,
including after a move. Neither can write a task. Untouched one-task defaults follow the
task until the assistant records progress. All list edits use the conversation's version.
"""

import hashlib
import json
import time

from store import USER, Refused, clean, number, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS step_lists(chat INTEGER PRIMARY KEY REFERENCES chats(id), version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS steps(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL REFERENCES chats(id), position INTEGER NOT NULL, text TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','doing','done')), evidence TEXT NOT NULL DEFAULT '',
 task INTEGER REFERENCES tasks(id), linked_chat INTEGER REFERENCES chats(id), removed_at INTEGER);
CREATE INDEX IF NOT EXISTS steps_chat ON steps(chat);
CREATE INDEX IF NOT EXISTS live_positions ON steps(chat,position) WHERE removed_at IS NULL;
CREATE TABLE IF NOT EXISTS step_log(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL REFERENCES chats(id), version INTEGER NOT NULL, step INTEGER NOT NULL REFERENCES steps(id),
 actor TEXT NOT NULL, at INTEGER NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, was TEXT, now TEXT NOT NULL, request TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS step_log_chat ON step_log(chat, version);
CREATE TRIGGER IF NOT EXISTS step_log_stays BEFORE UPDATE ON step_log BEGIN SELECT RAISE(ABORT, 'what was changed stays written'); END;
CREATE TRIGGER IF NOT EXISTS step_log_kept BEFORE DELETE ON step_log BEGIN SELECT RAISE(ABORT, 'what was changed stays written'); END;
"""

AT_ONCE = 30  # limit requests, never the number of steps or tasks
TEXT, WHY = 200, 300
SHOWN, SHORT = 3, 80  # what read_chat carries along: so many steps being done, and so much of each
# What each change takes besides `do`, and what it cannot do without.
TAKES = {"add": ({"text", "status", "evidence", "task", "after", "sequence"}, ("text",)), "edit": ({"step", "text"}, ("step", "text")),
         "status": ({"step", "status", "evidence"}, ("step", "status")), "move": ({"step", "after", "sequence"}, ("step",)),
         "own": ({"step", "task"}, ("step", "task")), "link": ({"step", "task"}, ("step", "task")), "remove": ({"step"}, ("step",))}
NO_BASE = "기본 대화에는 걸음 목록을 두지 않습니다. 갈래에서 쓰세요."
STALE = "그 사이 걸음 목록이 바뀌었습니다(지금 version {}). read_steps로 다시 읽고 고쳐 주세요."


def line(name, text, required=True, limit=TEXT):
    """One line: a list is read at a glance."""
    return clean(name, " ".join((text or "").split()), required, limit)


def prepare_homes(db):
    """Inside chat.prepare's IMMEDIATE transaction, after the oldest chat backfill.
    An old reference, even in this chat, says nothing about ownership.
    """
    if "mode" not in {r["name"] for r in db.execute("PRAGMA table_info(steps)")}:
        db.execute("ALTER TABLE steps ADD COLUMN mode TEXT NOT NULL DEFAULT 'plain' CHECK(mode IN ('plain','auto','managed','dropped'))")
    if any(r["name"] == "steps_one_link" and r["unique"] for r in db.execute("PRAGMA index_list(steps)")):
        db.execute("DROP INDEX steps_one_link")
    # Keep the index name so older startup scripts cannot reinstate uniqueness.
    db.execute("CREATE INDEX IF NOT EXISTS steps_one_link ON steps(chat,task) WHERE task IS NOT NULL AND removed_at IS NULL")
    db.execute("CREATE TABLE IF NOT EXISTS step_homes(task INTEGER PRIMARY KEY REFERENCES tasks(id), step INTEGER NOT NULL REFERENCES steps(id))")
    db.execute("CREATE INDEX IF NOT EXISTS home_step ON step_homes(step)")
    now = int(time.time())
    for row in db.execute("""SELECT t.id FROM tasks t LEFT JOIN chats c ON c.id=t.chat
            LEFT JOIN step_homes h ON h.task=t.id LEFT JOIN steps s ON s.id=h.step
            WHERE (c.base=0 AND (s.chat IS NOT t.chat OR s.removed_at IS NOT NULL))
               OR (coalesce(c.base,1) AND h.task IS NOT NULL) ORDER BY t.id""").fetchall():
        place_task(db, row["id"], now)


def _membership(db, chat, step, task, now, entering):
    db.execute("INSERT INTO step_lists VALUES(?,1) ON CONFLICT(chat) DO UPDATE SET version=version+1", (chat,))
    value = json.dumps({"task": f"T-{task}"})
    db.execute("""INSERT INTO step_log(chat,version,step,actor,at,action,reason,was,now,request)
                  SELECT chat,version,?,'system',?,'home','작업 소속 변경',?,?,'' FROM step_lists WHERE chat=?""",
               (step, now, None if entering else value, value if entering else '{}', chat))


def place_task(db, task, now):
    """Synchronize the home with tasks.chat in the same transaction as creation or movement."""
    t = db.execute("SELECT t.chat,t.title,c.base FROM tasks t LEFT JOIN chats c ON c.id=t.chat WHERE t.id=?", (task,)).fetchone()
    old = db.execute("SELECT s.* FROM step_homes h JOIN steps s ON s.id=h.step WHERE h.task=?", (task,)).fetchone()
    if old and old["chat"] == t["chat"] and not t["base"] and old["removed_at"] is None:
        return
    db.execute("DELETE FROM step_homes WHERE task=?", (task,))
    if old:
        if old["mode"] == "auto":
            db.execute("UPDATE steps SET removed_at=? WHERE id=?", (now, old["id"]))
        _membership(db, old["chat"], old["id"], task, now, False)
    if t["base"] != 0:
        return
    # No ordering was requested between tasks arriving together. Never infer a dependency.
    step = db.execute("""INSERT INTO steps(chat,position,text,mode)
        SELECT ?,coalesce(max(position),0),?,'auto' FROM steps WHERE chat=? AND removed_at IS NULL""",
        (t["chat"], " ".join(t["title"].split())[:TEXT], t["chat"])).lastrowid
    db.execute("INSERT INTO step_homes VALUES(?,?)", (task, step))
    _membership(db, t["chat"], step, task, now, True)


class Steps:
    """Part of Chats: the same file, transaction and conversations."""

    def _list_version(self, db, chat):
        row = db.execute("SELECT version FROM step_lists WHERE chat=?", (chat,)).fetchone()
        return row["version"] if row else 0

    def _listed(self, db, chat):
        homes = {}
        for r in db.execute("""SELECT h.step,h.task FROM step_homes h JOIN steps s ON s.id=h.step
                               JOIN tasks t ON t.id=h.task WHERE s.chat=? AND t.chat=s.chat ORDER BY h.task""", (chat,)):
            homes.setdefault(r["step"], []).append(r["task"])
        rows = db.execute("SELECT * FROM steps WHERE chat=? AND removed_at IS NULL ORDER BY position,id", (chat,)).fetchall()
        return [dict(s, owned=homes.get(s["id"], [])) for s in rows]

    def _progress(self, db, s):
        """Unedited defaults and legacy references are projections. A recorded status stands on its own."""
        if s["mode"] == "dropped":
            return "dropped", False
        auto = s["mode"] == "auto"
        if not auto and (s["task"] is None or s["mode"] == "managed"):
            return s["status"], False
        t = self.s._task(db, s["owned"][0] if auto else s["task"])
        if t["state"] == "closed":
            if t["result"] in ("accepted", "completed"):
                return "done", False
            return ("dropped" if auto else "stopped"), False
        begun = t["role"] == "worker" and t["acked_at"] is not None and t["worker"] in self.s.members()
        return ("doing" if begun else "todo"), t["holder"] == USER

    def _begun(self, db, s):
        """`doing` can mean only that the turn was taken. Begun: recorded on the step, or a note with evidence in this turn."""
        if s["mode"] != "auto" and (s["task"] is None or s["mode"] == "managed"):
            return True  # the step's own record of doing, which took evidence
        t = self.s._task(db, s["owned"][0] if s["mode"] == "auto" else s["task"])
        return bool(db.execute("SELECT 1 FROM events WHERE ref=? AND turn=? AND actor=? AND action='기록' AND json_extract(data,'$.evidence') IS NOT NULL",
                               (f"T-{t['id']}", t["turn"], t["worker"])).fetchone())

    def _progress_list(self, db, chat):
        rows = self._listed(db, chat)
        for s in rows:
            s["progress"], s["awaits"] = self._progress(db, s)
        return rows

    def _steps_sum(self, rows):
        found = [s["progress"] for s in rows]
        doing, remaining, awaits = found.count("doing"), found.count("todo"), sum(s["awaits"] for s in rows)
        counts = {"state": "doing" if doing else "remaining" if remaining else "none",
                  "doing": doing, "remaining": remaining, "done": found.count("done")}
        if awaits:
            counts["awaits_user"] = awaits
        if "dropped" in found:
            counts["dropped"] = found.count("dropped")
        return counts

    def _stepped(self, db, row):
        """steps: default homes already have task badges, so they are not counted a second time.
        walk: the one state of the whole list, over every live step; a step that only stopped still remains. No live step, no walk.
        Recorded doing with every linked task closed is a remaining step in the sidebar.
        Stored status and scheduling projections are unchanged."""
        chat = number(row["id"], "H")
        if not self._list_version(db, chat):
            return {}
        rows = self._progress_list(db, chat)
        # A recorded doing step with only closed linked tasks is left, not
        # active. Project that distinction for the sidebar without changing records.
        closed = {r["id"] for r in db.execute("""SELECT t.id FROM
            (SELECT h.task FROM steps s JOIN step_homes h ON h.step=s.id WHERE s.chat=? AND s.removed_at IS NULL
             UNION SELECT s.task FROM steps s WHERE s.chat=? AND s.removed_at IS NULL AND s.task IS NOT NULL) linked
            JOIN tasks t ON t.id=linked.task WHERE t.state='closed'""", (chat, chat))}
        for s in rows:
            linked = set(s["owned"]) | ({s["task"]} if s["task"] is not None else set())
            if s["progress"] == "doing" and linked and linked <= closed:
                s["progress"] = "todo"
        found = {s["progress"] for s in rows}
        rows = [s for s in rows if s["mode"] != "auto"]
        walk = "doing" if "doing" in found else "todo" if found - {"done", "dropped"} else "done" if found else None
        return {"steps": self._steps_sum(rows)} | ({"walk": walk} if walk else {})

    def _current_sequence(self, rows):
        return next((s["position"] + 1 for s in rows if s["progress"] in ("todo", "doing")), None)

    def _steps_label(self, db, chat):
        version = self._list_version(db, chat)
        if not version:
            return None
        rows = self._progress_list(db, chat)
        current = self._current_sequence(rows)
        def short(s):
            text = s["text"]
            return {"step": s["id"], "text": text if len(text) <= SHORT else text[:SHORT].strip() + "…"}
        doing = [short(s) for s in rows if s["progress"] == "doing"]
        ahead = [short(s) for s in rows if s["progress"] == "todo" and not s["awaits"] and s["position"] + 1 == current]
        return {"version": version, "current_sequence": current} | self._steps_sum(rows) | {"doing": doing[:SHOWN], "doing_count": len(doing)} | (
            {"next_step": ahead[0]} if ahead else {}) | {"next": "전체 걸음은 read_steps로 읽고, 진행이 달라졌으면 change_steps로 고치세요."}

    def _step_view(self, db, chat, s, now):
        out = {"step": s["id"], "text": s["text"], "status": s["progress"], "sequence": s["position"] + 1,
               "owned_tasks": [f"T-{task}" for task in s["owned"]]}
        if s["mode"] == "auto":
            out["automatic"] = True
        if s["evidence"]:
            out["evidence"] = s["evidence"]
        if s["awaits"]:
            out["awaits"] = USER
        if s["progress"] == "doing":
            out["begun"] = self._begun(db, s)
        if s["task"] is None:
            return out
        t = self.s._task(db, s["task"])
        brief = self.s._brief(t, now)
        out |= {"task": brief["id"], "reference": True, "derived": s["mode"] == "plain",
                "task_now": {k: brief[k] for k in ("title", "state", "worker", "holder", "role", "acked", "stalled", "result") if k in brief}}
        if brief.get("result") == "cancelled":  # replacing and turning into a standing role close a task the same way as stopping it
            closed = self._spoken(db, t, "끝냄")
            data = json.loads(closed["data"]) if closed else {}
            if data.get("replacement") or data.get("standing"):
                out["task_now"]["closed_as"] = "replaced" if data.get("replacement") else "standing"
        if t["chat"] and t["chat"] != chat:
            out["task_chat"] = f"H-{t['chat']}"
        if s["linked_chat"] and s["linked_chat"] != t["chat"]:
            out["linked_in"] = f"H-{s['linked_chat']}"
        return out

    def _steps_view(self, db, c, now):
        version = self._list_version(db, c["id"])
        if not version:
            return None
        rows = self._progress_list(db, c["id"])
        counts = self._steps_sum(rows)
        removed = db.execute("SELECT s.id step,s.text,l.reason,l.at FROM steps s JOIN step_log l ON l.step=s.id AND l.action='remove' WHERE s.chat=? AND s.removed_at IS NOT NULL ORDER BY l.id",
                             (c["id"],)).fetchall()
        return {"version": version, "state": counts.pop("state"), "counts": counts, "current_sequence": self._current_sequence(rows),
                "steps": [self._step_view(db, c["id"], s, now) for s in rows],
                "removed": [{"step": r["step"], "text": r["text"], "reason": r["reason"], "at": stamp(r["at"])} for r in removed]}

    def _mine_to_list(self, db, me, ref):
        c = self._chat(db, ref)
        if c["who"] != me:
            raise Refused(f"이 대화는 {c['who']}의 대화입니다.")
        return c

    def steps(self, me, chat):
        """For the assistant whose conversation it is. version 0: there is no list."""
        def work(db, now):
            c = self._mine_to_list(db, me, chat)
            return {"chat": f"H-{c['id']}", "version": 0, "exists": False} if not self._list_version(db, c["id"]) else {"chat": f"H-{c['id']}", "exists": True} | self._steps_view(db, c, now)

        return self.s._look(work)

    def change_steps(self, me, chat, version, reason, changes):
        """All of the changes or none, in the order given, on the version the writer saw (0: there was no list yet).
        The same call again right after it was taken, as when its answer got lost, changes nothing and is not refused."""
        reason = line("바꾸는 이유", reason, limit=WHY)
        if type(version) is not int:
            raise Refused("version을 확인해 주세요.")
        if not isinstance(changes, list) or not 1 <= len(changes) <= AT_ONCE:
            raise Refused(f"바꿀 것을 1~{AT_ONCE}개 적어 주세요.")
        changes = [self._asked_change(one) for one in changes]
        request = hashlib.sha256(json.dumps([version, reason, changes], ensure_ascii=False, sort_keys=True).encode()).hexdigest()

        def work(db, now):
            c = self._mine_to_list(db, me, chat)
            if c["base"]:
                raise Refused(NO_BASE)
            current = self._list_version(db, c["id"])
            answer = lambda changed: {"chat": f"H-{c['id']}", "exists": True} | self._steps_view(db, c, now) | {"changed": changed}
            if version != current:
                if current and db.execute("SELECT 1 FROM step_log WHERE chat=? AND version=? AND actor=? AND request=?", (c["id"], current, me, request)).fetchone():
                    return answer(False)
                raise Refused(STALE.format(current), {"version": current})
            written = []
            for one in changes:
                written += self._change_one(db, now, me, c, one)
            if not written:
                return answer(False) if current else {"chat": f"H-{c['id']}", "exists": False, "version": 0, "changed": False}
            db.execute("INSERT INTO step_lists VALUES(?,?) ON CONFLICT(chat) DO UPDATE SET version=excluded.version", (c["id"], current + 1))
            said = lambda value: None if value is None else json.dumps(value, ensure_ascii=False)
            db.executemany("INSERT INTO step_log(chat,version,step,actor,at,action,reason,was,now,request) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           [(c["id"], current + 1, step, me, now, action, reason, said(was), said(after), request) for step, action, was, after in written])
            return answer(True)

        return self._run(work)

    def _asked_change(self, one):
        """What was asked, with nothing in it that this kind of change would pass over in silence."""
        given = {k: v for k, v in one.items() if v is not None and k != "do" and not (v == "" and k in ("text", "evidence"))}
        takes = TAKES.get(one.get("do"))
        if not takes:
            raise Refused(f"do는 {' / '.join(TAKES)} 중 하나입니다.")
        extra, missing = sorted(set(given) - takes[0]), [k for k in takes[1] if k not in given]
        if extra or missing:
            raise Refused(f"{one['do']}에는 " + (f"{', '.join(missing)}를 적어 주세요." if missing else f"{', '.join(extra)}를 함께 쓸 수 없습니다."))
        for key in ("step", "after"):
            if key in given and type(given[key]) is not int:
                raise Refused(f"{key}은(는) 걸음 번호입니다.")
        if "sequence" in given:
            if type(given["sequence"]) is not int or not 1 <= given["sequence"] <= 2**31 - 1 or "after" in given:
                raise Refused("sequence는 양의 정수이며 after와 함께 쓸 수 없습니다.")
        elif one["do"] == "move" and "after" not in given:
            raise Refused("move에는 sequence 또는 after를 적어 주세요.")
        if given.get("status") not in (None, "todo", "doing", "done", "dropped"):
            raise Refused("status는 todo / doing / done / dropped 중 하나입니다.")
        if "text" in given or "text" in takes[1]:
            given["text"] = line("걸음", given.get("text"))
        if "evidence" in given:
            given["evidence"] = line("근거", given["evidence"], False, WHY)
        return {"do": one["do"]} | given

    def _position(self, db, chat, one, step=None):
        """An explicit sequence joins a parallel group. Legacy after inserts a new group."""
        if "sequence" in one:
            return one["sequence"] - 1
        after = one.get("after")
        if after is None:
            return db.execute("SELECT coalesce(max(position)+1,0) FROM steps WHERE chat=? AND removed_at IS NULL", (chat,)).fetchone()[0]
        position = 0
        if after:
            prev = db.execute("SELECT position FROM steps WHERE id=? AND chat=? AND removed_at IS NULL", (after, chat)).fetchone()
            if not prev or after == step:
                raise Refused("after에는 이 목록의 다른 걸음 번호나 0을 적어 주세요.")
            position = prev["position"] + 1
        if step and db.execute("SELECT 1 FROM steps WHERE id=? AND position=?", (step, position)).fetchone():
            return position
        if db.execute("SELECT 1 FROM steps WHERE chat=? AND position=? AND removed_at IS NULL AND id IS NOT ?",
                      (chat, position, step)).fetchone():
            db.execute("UPDATE steps SET position=position+1 WHERE chat=? AND position>=? AND removed_at IS NULL AND id IS NOT ?",
                       (chat, position, step))
        return position

    def _check_sequence(self, db, chat, position, status):
        # Only manual progress is gated. A task turn, a review, or a legacy projection
        # is always authoritative on its own timeline.
        if status in ("doing", "done") and position > 0:
            current = self._current_sequence(self._progress_list(db, chat))
            if current is not None and current <= position:
                raise Refused(f"먼저 {current}순번의 걸음을 마치거나 포기해 주세요. 병렬이면 같은 sequence를 쓰세요.")

    def _change_one(self, db, now, me, c, one):
        do, chat = one["do"], c["id"]
        if do == "add":
            position = self._position(db, chat, one)
            status, evidence, mode = self._told(one)
            self._check_sequence(db, chat, position, status)
            ident = db.execute("INSERT INTO steps(chat,position,text,status,evidence,mode) VALUES(?,?,?,?,?,?)",
                               (chat, position, one["text"], status, evidence, mode)).lastrowid
            linked = self._point(db, me, ident, one["task"]) if one.get("task") else {}
            return [(ident, do, None, {"text": one["text"], "status": one.get("status", "todo"), "sequence": position + 1}
                     | ({"evidence": evidence} if evidence else {}) | linked)]
        s = next((s for s in self._listed(db, chat) if s["id"] == one["step"]), None)
        if not s:
            raise Refused(f"이 목록에 없는 걸음입니다: {one['step']}. read_steps로 다시 읽어 주세요.")
        ident = s["id"]
        if do == "own":
            t = self.s._row(db, "tasks", one["task"], "T")
            if t["chat"] != chat or t["worker"] != me:
                raise Refused("이 갈래에서 내가 맡은 작업만 소속을 바꿀 수 있습니다.")
            old = db.execute("SELECT s.* FROM steps s JOIN step_homes h ON h.step=s.id WHERE h.task=?", (t["id"],)).fetchone()
            if old["id"] == ident:
                return []
            self._keep_default(db, s)
            db.execute("UPDATE step_homes SET step=? WHERE task=?", (ident, t["id"]))
            if old["mode"] == "auto":
                db.execute("UPDATE steps SET removed_at=? WHERE id=?", (now, old["id"]))
            return [(ident, do, {"task": one["task"], "step": old["id"]}, {"task": one["task"], "step": ident})]
        if do == "edit":
            if one["text"] == s["text"]:
                return []
            self._keep_default(db, s)
            db.execute("UPDATE steps SET text=? WHERE id=?", (one["text"], ident))
            return [(ident, do, {"text": s["text"]}, {"text": one["text"]})]
        if do == "status":
            status, evidence, mode = self._told(one)
            was = {"status": self._progress(db, s)[0], "evidence": s["evidence"], "mode": s["mode"]}
            if mode == s["mode"] and status == s["status"] and evidence in ("", s["evidence"]):
                return []
            self._check_sequence(db, chat, s["position"], status)
            db.execute("UPDATE steps SET status=?,evidence=?,mode=? WHERE id=?", (status, evidence, mode, ident))
            return [(ident, do, was, {"status": one["status"], "evidence": evidence})]
        if do == "move":
            position = self._position(db, chat, one, ident)
            if s["position"] == position:
                return []
            db.execute("UPDATE steps SET position=? WHERE id=?", (position, ident))
            if s["mode"] == "managed" and s["status"] == "doing":
                self._check_sequence(db, chat, position, "doing")
            return [(ident, do, {"sequence": s["position"] + 1}, {"sequence": position + 1})]
        if do == "link":
            was = {"task": f"T-{s['task']}" if s["task"] else None, "status": s["status"], "evidence": s["evidence"]}
            if (number(one["task"], "T") if one["task"] else None) == s["task"]:
                return []
            self._keep_default(db, s)
            linked = self._point(db, me, ident, one["task"])
            return [(ident, do, was, linked or {"task": None})]
        if s["owned"]:
            raise Refused("소속 작업을 own으로 다른 걸음에 먼저 옮기세요. 걸음을 포기하면 dropped로 남길 수 있습니다.")
        was = {"text": s["text"], "status": self._progress(db, s)[0], "sequence": s["position"] + 1} | ({"task": f"T-{s['task']}"} if s["task"] else {})
        db.execute("UPDATE steps SET removed_at=? WHERE id=?", (now, ident))
        return [(ident, do, was, {"removed": True})]

    def _keep_default(self, db, s):
        # After customization the step has its own life, even if its original task moves away.
        if s["mode"] == "auto":
            status = self._progress(db, s)[0]
            mode = "dropped" if status == "dropped" else "managed"
            evidence = {"doing": "작업을 맡음", "done": "작업 완료", "dropped": "작업 중단"}
            why = f"T-{s['owned'][0]} {evidence[status]}" if status in evidence else ""
            db.execute("UPDATE steps SET status=?,mode=?,evidence=? WHERE id=?",
                       ("todo" if mode == "dropped" else status, mode, why, s["id"]))

    def _told(self, one):
        status, evidence = one.get("status", "todo"), one.get("evidence", "")
        if status in ("doing", "done") and not evidence:
            raise Refused("doing·done에는 evidence에 실제로 시작하거나 끝낸 근거를 적어 주세요.")
        if status == "dropped":
            return "todo", evidence, "dropped"
        return status, evidence, "managed" if "status" in one else "plain"

    def _point(self, db, me, step, task):
        db.execute("UPDATE steps SET status='todo',evidence='' WHERE id=? AND mode='plain'", (step,))
        if not task:
            db.execute("UPDATE steps SET task=NULL,linked_chat=NULL WHERE id=?", (step,))
            return {}
        t = self.s._row(db, "tasks", task, "T")
        if me not in (t["worker"], t["requester"]):
            raise Refused("내가 맡았거나 맡긴 작업만 걸음에 연결할 수 있습니다.")
        db.execute("UPDATE steps SET task=?,linked_chat=? WHERE id=?", (t["id"], t["chat"], step))
        return {"task": f"T-{t['id']}", "chat": f"H-{t['chat']}" if t["chat"] else None}
