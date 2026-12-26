"""The optional list of steps of a branch: what its assistant means to do there, in what order, and where it is.

Only the assistant whose branch it is writes it. The user reads it, and says in the conversation where to go.
It shows a plan and is never a promise or a task: nothing is made, asked, accepted or finished by it, writing it posts nothing and reopens nothing.
A step is words with todo, doing or done, and the last two say what was really begun or done (`evidence`). A step may instead point at a task; then it
has no state of its own and shows what that task is by now. While the user is to look at its result it is still to do but marked (`awaits`), and is not what comes next. A step that will not be done is taken out (`removed_at`), never marked done.
Every change stays in `step_log`: who, when, why and what was there before. `step_lists.version` is what a writer has to have seen.
The list belongs to the conversation, so it goes where the branch goes, and no branch below it has any of it.
`steps.linked_chat` is the conversation the task belonged to when the step was pointed at it, which a later move of the task does not change.
"""

import hashlib
import json

from store import USER, Refused, clean, number, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS step_lists(chat INTEGER PRIMARY KEY REFERENCES chats(id), version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS steps(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL REFERENCES chats(id), position INTEGER NOT NULL, text TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','doing','done')), evidence TEXT NOT NULL DEFAULT '',
 task INTEGER REFERENCES tasks(id), linked_chat INTEGER REFERENCES chats(id), removed_at INTEGER);
CREATE INDEX IF NOT EXISTS steps_chat ON steps(chat);
CREATE UNIQUE INDEX IF NOT EXISTS steps_one_link ON steps(chat, task) WHERE task IS NOT NULL AND removed_at IS NULL;
CREATE TABLE IF NOT EXISTS step_log(
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL REFERENCES chats(id), version INTEGER NOT NULL, step INTEGER NOT NULL REFERENCES steps(id),
 actor TEXT NOT NULL, at INTEGER NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, was TEXT, now TEXT NOT NULL, request TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS step_log_chat ON step_log(chat, version);
CREATE TRIGGER IF NOT EXISTS step_log_stays BEFORE UPDATE ON step_log BEGIN SELECT RAISE(ABORT, 'what was changed stays written'); END;
CREATE TRIGGER IF NOT EXISTS step_log_kept BEFORE DELETE ON step_log BEGIN SELECT RAISE(ABORT, 'what was changed stays written'); END;
"""

MOST, AT_ONCE = 30, 30  # steps in one list, and changes in one call
TEXT, WHY = 200, 300
SHOWN, SHORT = 3, 80  # what read_chat carries along: so many steps being done, and so much of each
# What each change takes besides `do`, and what it cannot do without.
TAKES = {"add": ({"text", "status", "evidence", "task", "after"}, ("text",)), "edit": ({"step", "text"}, ("step", "text")),
         "status": ({"step", "status", "evidence"}, ("step", "status")), "move": ({"step", "after"}, ("step", "after")),
         "link": ({"step", "task"}, ("step", "task")), "remove": ({"step"}, ("step",))}
NO_BASE = "기본 대화에는 걸음 목록을 두지 않습니다. 갈래에서 쓰세요."
OF_TASK = "작업에 연결한 걸음의 상태는 그 작업에서 정해집니다. 여기서 따로 진행 중이나 완료로 바꿀 수 없습니다."
STALE = "그 사이 걸음 목록이 바뀌었습니다(지금 version {}). read_steps로 다시 읽고 고쳐 주세요."


def line(name, text, required=True, limit=TEXT):
    """One line: a list is read at a glance."""
    return clean(name, " ".join((text or "").split()), required, limit)


class Steps:
    """Part of Chats: the same file, transaction and conversations."""

    def _list_version(self, db, chat):
        row = db.execute("SELECT version FROM step_lists WHERE chat=?", (chat,)).fetchone()
        return row["version"] if row else 0

    def _listed(self, db, chat):
        return db.execute("SELECT * FROM steps WHERE chat=? AND removed_at IS NULL ORDER BY position,id", (chat,)).fetchall()

    def _step_status(self, db, s):
        """todo, doing, done, or stopped: its task ended without getting done. Of a task it is worked out each time, never kept."""
        if s["task"] is None:
            return s["status"]
        t = self.s._task(db, s["task"])
        if t["state"] == "closed":
            return "done" if t["result"] in ("accepted", "completed") else "stopped"
        begun = t["role"] == "worker" and t["acked_at"] is not None and t["worker"] in self.s.members()
        return "doing" if begun else "todo"

    def _awaits(self, db, s):
        """Its work is done as far as the assistant can, and the user is to look at the result: neither being done nor what comes next."""
        return s["task"] is not None and self.s._task(db, s["task"])["holder"] == USER

    def _steps_sum(self, db, chat):
        """None: there is no list. state: doing comes before remaining, and none means a list with nothing left."""
        if not self._list_version(db, chat):
            return None
        found = [self._step_status(db, s) for s in self._listed(db, chat)]
        doing, remaining, awaits = found.count("doing"), found.count("todo"), sum(self._awaits(db, s) for s in self._listed(db, chat))
        return ({"awaits_user": awaits} if awaits else {}) | {"state": "doing" if doing else "remaining" if remaining else "none", "doing": doing, "remaining": remaining, "done": found.count("done")}

    def _stepped(self, db, row):
        """For a row of the list of conversations: nothing where there is no list."""
        counts = self._steps_sum(db, number(row["id"], "H"))
        return {"steps": counts} if counts else {}

    def _steps_label(self, db, chat):
        """The little that comes along with read_chat: how it stands, what is being done and what is next. read_steps has the list."""
        counts = self._steps_sum(db, chat)
        if not counts:
            return None
        short = lambda text: text if len(text) <= SHORT else text[:SHORT].strip() + "…"
        found = [(s, self._step_status(db, s)) for s in self._listed(db, chat)]
        doing = [{"step": s["id"], "text": short(s["text"])} for s, status in found if status == "doing"]
        ahead = next(({"step": s["id"], "text": short(s["text"])} for s, status in found if status == "todo" and not self._awaits(db, s)), None)
        return {"version": self._list_version(db, chat)} | counts | {"doing": doing[:SHOWN], "doing_count": len(doing)} | (
            {"next_step": ahead} if ahead else {}) | {"next": "전체 걸음은 read_steps로 읽고, 진행이 달라졌으면 change_steps로 고치세요."}

    def _step_view(self, db, chat, s, now):
        out = {"step": s["id"], "text": s["text"], "status": self._step_status(db, s)}
        if s["task"] is None:
            return out | ({"evidence": s["evidence"]} if s["evidence"] else {})
        t = self.s._task(db, s["task"])
        brief = self.s._brief(t, now)
        out |= {"awaits": USER} if self._awaits(db, s) else {}
        out |= {"task": brief["id"], "task_now": {k: brief[k] for k in ("title", "state", "worker", "holder", "role", "acked", "stalled", "result") if k in brief}}
        if t["chat"] and t["chat"] != chat:  # moved away, or it was never here
            out["task_chat"] = f"H-{t['chat']}"
        if s["linked_chat"] and s["linked_chat"] != t["chat"]:
            out["linked_in"] = f"H-{s['linked_chat']}"
        return out

    def _steps_view(self, db, c, now):
        """The whole list, with the steps taken out and why."""
        counts = self._steps_sum(db, c["id"])
        if not counts:
            return None
        removed = db.execute("SELECT s.id step,s.text,l.reason,l.at FROM steps s JOIN step_log l ON l.step=s.id AND l.action='remove' WHERE s.chat=? AND s.removed_at IS NOT NULL ORDER BY l.id",
                             (c["id"],)).fetchall()
        return {"version": self._list_version(db, c["id"])} | {"state": counts["state"], "counts": {k: counts[k] for k in ("doing", "remaining", "done", "awaits_user") if k in counts}} | {
            "steps": [self._step_view(db, c["id"], s, now) for s in self._listed(db, c["id"])],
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
            order, written = [s["id"] for s in self._listed(db, c["id"])], []
            for one in changes:
                written += self._change_one(db, now, me, c, order, one)
            for position, ident in enumerate(order):
                db.execute("UPDATE steps SET position=? WHERE id=?", (position, ident))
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
        if given.get("status") not in (None, "todo", "doing", "done"):
            raise Refused("status는 todo / doing / done 중 하나입니다.")
        if "text" in given or "text" in takes[1]:
            given["text"] = line("걸음", given.get("text"))
        if "evidence" in given:
            given["evidence"] = line("근거", given["evidence"], False, WHY)
        return {"do": one["do"]} | given

    def _change_one(self, db, now, me, c, order, one):
        """Returns what to write down, as (step, action, was, now). `order` is the list as it stands, and is put in the new order here."""
        do = one["do"]
        if do == "add":
            if len(order) >= MOST:
                raise Refused(f"걸음은 한 목록에 {MOST}개까지입니다. 끝난 것을 빼거나 묶어 주세요.")
            status, evidence = self._told(one, one.get("status", "todo"), bool(one.get("task")))
            ident = db.execute("INSERT INTO steps(chat,position,text,status,evidence) VALUES(?,?,?,?,?)", (c["id"], len(order), one["text"], status, evidence)).lastrowid
            self._put_after(order, ident, one.get("after"))
            linked = self._point(db, me, c, ident, one["task"]) if one.get("task") else {}
            return [(ident, do, None, {"text": one["text"], "status": status, "after": self._before(order, ident)} | ({"evidence": evidence} if evidence else {}) | linked)]
        s = db.execute("SELECT * FROM steps WHERE id=? AND chat=? AND removed_at IS NULL", (one["step"], c["id"])).fetchone()
        if not s:
            raise Refused(f"이 목록에 없는 걸음입니다: {one['step']}. read_steps로 다시 읽어 주세요.")
        ident = s["id"]
        if do == "edit":
            if one["text"] == s["text"]:
                return []
            db.execute("UPDATE steps SET text=? WHERE id=?", (one["text"], ident))
            return [(ident, do, {"text": s["text"]}, {"text": one["text"]})]
        if do == "status":
            status, evidence = self._told(one, one["status"], s["task"] is not None)
            if status == s["status"] and evidence in ("", s["evidence"]):
                return []
            db.execute("UPDATE steps SET status=?,evidence=? WHERE id=?", (status, evidence, ident))
            return [(ident, do, {"status": s["status"], "evidence": s["evidence"]}, {"status": status, "evidence": evidence})]
        if do == "move":
            was = self._before(order, ident)
            order.remove(ident)
            self._put_after(order, ident, one["after"])
            return [] if was == self._before(order, ident) else [(ident, do, {"after": was}, {"after": self._before(order, ident)})]
        if do == "link":
            was = {"task": f"T-{s['task']}" if s["task"] else None, "status": s["status"], "evidence": s["evidence"]}
            if (number(one["task"], "T") if one["task"] else None) == s["task"]:
                return []
            linked = self._point(db, me, c, ident, one["task"])
            return [(ident, do, was, linked or {"task": None})]
        was = {"text": s["text"], "status": self._step_status(db, s), "after": self._before(order, ident)} | ({"task": f"T-{s['task']}"} if s["task"] else {})
        db.execute("UPDATE steps SET removed_at=? WHERE id=?", (now, ident))
        order.remove(ident)
        return [(ident, do, was, {"removed": True})]

    def _told(self, one, status, of_task):
        """The state to keep and what shows it. Doing and done are claims, so each says what was really begun or done."""
        evidence = one.get("evidence", "")
        if of_task and (status != "todo" or evidence or one["do"] == "status"):
            raise Refused(OF_TASK)
        if status != "todo" and not evidence:
            raise Refused(("진행 중으로 바꾸려면 evidence에 실제로 시작한 것을" if status == "doing" else "완료로 바꾸려면 evidence에 실제로 끝낸 것을") + " 적어 주세요. 하지 않기로 한 걸음은 remove로 빼세요.")
        return status, evidence

    def _point(self, db, me, c, step, task):
        """Points a step at a task, or away from any. Its own state starts over, so that taking a task off never leaves a step done."""
        if not task:
            db.execute("UPDATE steps SET task=NULL,linked_chat=NULL,status='todo',evidence='' WHERE id=?", (step,))
            return {}
        t = self.s._row(db, "tasks", task, "T")
        if me not in (t["worker"], t["requester"]):
            raise Refused("내가 맡았거나 맡긴 작업만 걸음에 연결할 수 있습니다.")
        other = db.execute("SELECT id FROM steps WHERE chat=? AND task=? AND id<>? AND removed_at IS NULL", (c["id"], t["id"], step)).fetchone()
        if other:
            raise Refused(f"이 목록에는 T-{t['id']}에 연결한 걸음이 이미 있습니다(걸음 {other['id']}).")
        db.execute("UPDATE steps SET task=?,linked_chat=?,status='todo',evidence='' WHERE id=?", (t["id"], t["chat"], step))
        return {"task": f"T-{t['id']}", "chat": f"H-{t['chat']}" if t["chat"] else None}

    def _put_after(self, order, ident, after):
        """after: the step it follows, 0 for the front, None for the end."""
        if after is None:
            at = len(order)
        elif after == 0:
            at = 0
        elif after in order and after != ident:
            at = order.index(after) + 1
        else:
            raise Refused(f"after에는 이 목록의 다른 걸음 번호나 0(맨 앞)을 적어 주세요: {after}")
        if ident in order:
            order.remove(ident)
        order.insert(at, ident)

    def _before(self, order, ident):
        at = order.index(ident)
        return order[at - 1] if at else 0
