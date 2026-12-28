"""The order of an assistant's work, leaf branches first, and what is left of a branch. It only reads.

The inbox keeps what it says and only lists it in this order (`prioritized`). Nothing is marked
read or seen, and nothing listed here is a permission to act, to close work or to put a
conversation away. Only recorded facts decide; no free text is read for that.
"""

from steps import Steps
from store import REPLY_STALL, USER, ended_after, number, stamp

SHOWN_UNCONFIRMED = 2 * REPLY_STALL  # leftover steps reach the screen this long after their signal even where no delivery can be shown
NOT_PERMISSION = "남은 걸음의 기록일 뿐 실행 허가가 아닙니다."
UNFINISHED = ("todo", "doing")


class Branch(Steps):
    """What the records say is left of one branch. `left`, the wake for leftover steps and the
    refusal to put a branch away all read it from here. It needs only the store, and writes nothing."""

    def __init__(self, store):
        self.s = store

    def _unfinished(self, db, chat):
        """(all unfinished steps, those of the current group). Later groups wait for the current one."""
        rows = self._progress_list(db, chat)
        current = self._current_sequence(rows)
        found = [s for s in rows if s["progress"] in UNFINISHED]
        return found, [s for s in found if s["position"] + 1 == current]

    def _open_work(self, db, step):
        """The open tasks a step owns or refers to, whoever does them."""
        rows = (self.s._task(db, ident) for ident in dict.fromkeys([*step["owned"], step["task"]]) if ident)
        return [t for t in rows if t["state"] == "open"]

    def _timely(self, db, t):
        """Will something bring somebody back to this open task: it is the user's turn, the user was asked about it and has not
        answered, or a registered assistant took it and named a time."""
        return (t["holder"] == USER or (t["acked_at"] is not None and t["next_check"] is not None and t["holder"] in self.s.members())
                or self._awaits_answer(db, t))

    def _awaits_answer(self, db, t):
        """A decision or question about this task still waits for the user. It says nothing about any other task or step."""
        ref = f"T-{t['id']}"
        if db.execute("SELECT 1 FROM decisions WHERE task=? AND choice IS NULL AND gone_at IS NULL", (t["id"],)).fetchone():
            return True
        return any(not (self.s._superseded(db, q) or ended_after(db, ref, q["at"], f"C-{q['id']}")) for q in db.execute(
            "SELECT * FROM contacts WHERE ref=? AND kind='question' AND status='open' AND gone_at IS NULL", (ref,)).fetchall())

    def _uncovered(self, db, chat):
        """Step ids of the current group that nothing will bring anybody back to. Each step stands on its own: other work,
        an open question or a message elsewhere in the branch covers none of it. A default step follows its own task."""
        return [s["id"] for s in self._unfinished(db, chat)[1]
                if s["mode"] != "auto" and not any(self._timely(db, t) for t in self._open_work(db, s))]

    def _generation(self, db, chat):
        """(epoch, when it is to be told) read from what changed the branch's steps or ended work of theirs. Records less than
        an hour after the first of a group share its epoch. Told at once after the user accepted work, else after a quiet hour."""
        rows = db.execute(
            "SELECT at,0 accepted FROM step_log WHERE chat=?1 UNION ALL"
            " SELECT e.at,e.actor=?2 AND COALESCE(json_extract(e.data,'$.outcome'),'')='accepted' FROM events e WHERE e.action='끝냄' AND e.ref IN"
            " (SELECT 'T-'||id FROM tasks WHERE chat=?1 UNION SELECT 'T-'||task FROM steps WHERE chat=?1 AND task IS NOT NULL)"
            " ORDER BY 1", (chat, USER)).fetchall()
        epoch, last, accepted = 0, 0, None
        for r in rows:
            if not epoch or r["at"] - epoch >= REPLY_STALL:
                epoch, accepted = r["at"], None
            last = r["at"]
            if r["accepted"] and accepted is None:
                accepted = r["at"]
        return epoch, accepted if accepted is not None else last + REPLY_STALL

    def orphans(self, db, who=None):
        """Branches with written steps left to nobody: chat, who, title, steps, event (the epoch) and at (when to tell)."""
        rows = db.execute(
            "SELECT c.id,c.who,c.title FROM chats c WHERE NOT c.base AND c.archived_at IS NULL AND (?1 IS NULL OR c.who=?1)"
            " AND EXISTS(SELECT 1 FROM steps s WHERE s.chat=c.id AND s.removed_at IS NULL AND s.mode IN ('plain','managed') AND s.status<>'done')"
            " ORDER BY c.id", (who,)).fetchall()
        found = []
        for c in rows:
            if steps := self._uncovered(db, c["id"]):
                epoch, at = self._generation(db, c["id"])
                found.append({"chat": c["id"], "who": c["who"], "title": c["title"], "steps": steps, "event": epoch, "at": at})
        return found


class Branches(Branch):
    """Part of Chats: the same file, transaction and conversations."""

    def left(self, me, ref):
        """What is left in my conversation after a call that changed it. None where the conversation is not mine."""
        def work(db, now):
            c = db.execute("SELECT * FROM chats WHERE id=?", (number(ref, "H"),)).fetchone()
            if not c or c["who"] != me:
                return None
            found, current = ([], []) if c["base"] else self._unfinished(db, c["id"])
            tasks = {t["id"]: t for t in (self.s._task(db, r["id"]) for r in self._in(db, c["id"]) if r["state"] == "open")}
            user = []
            for card in self._cards(db, c["id"]):
                t = card["task"] and self.s._task(db, card["task"])
                if card["kind"] == "question":
                    if db.execute("SELECT actor FROM contacts WHERE id=?", (number(card["id"], "C"),)).fetchone()[0] == me:
                        user.append(card["id"])
                elif t and me in (t["worker"], t["requester"]):
                    user.append(card["id"] if card["kind"] == "decision" else f"T-{t['id']}")
            mine = [i for i, t in tasks.items() if t["holder"] == me]
            referred = {s["task"] for s in found if s["mode"] != "auto"}
            auto = {ident for s in found if s["mode"] == "auto" for ident in s["owned"]}
            return {"version": self._list_version(db, c["id"]), "now": [s["id"] for s in current], "later": len(found) - len(current),
                    "mine": [f"T-{i}" for i in mine], "user": list(dict.fromkeys(user)),
                    "one_step": [f"T-{i}" for i in mine if i in auto and i not in referred], "note": NOT_PERMISSION}

        return self.s._look(work)

    def with_left(self, me, answer, chat=None, task=None):
        """The answer as it was, with `left` of the branch the call was about."""
        if task and not chat:
            found = self.s._look(lambda db, now: db.execute("SELECT chat FROM tasks WHERE id=?", (number(task, "T"),)).fetchone())
            chat = found and found["chat"] and f"H-{found['chat']}"
        left = chat and self.left(me, chat)
        return answer | {"left": left} if left else answer

    def prioritized(self, me, inbox):
        """The full inbox with my turns listed in the order of work: the same entries, nothing added or left out."""
        def work(db, now):
            out = dict(inbox)
            for key in ("to_receive", "holding"):
                entries = {int(e["id"][2:]): e for e in out[key]}
                rows = [t for t in (self.s._task(db, ident) for ident in entries) if t]
                ranked = [t["id"] for t in self._in_priority(db, me, now, rows)]
                out[key] = [entries[i] for i in ranked] + [e for i, e in entries.items() if i not in ranked]
            if left := [{"chat": f"H-{o['chat']}", "steps": o["steps"]} for o in self.orphans(db, me) if o["at"] <= now]:
                out["orphans"] = left
            return out

        return self.s.read(work)

    def _my_chats(self, db, me):
        return {c["id"]: c for c in db.execute("SELECT * FROM chats WHERE who=?", (me,))}

    def _in_priority(self, db, me, now, tasks):
        """Late ones first, oldest first. Then by branch (`_post_order`) and step; work without a branch of mine
        follows in the order it came in. Nothing comes before work listed here that it waits for."""
        rank = {c["id"]: i for i, c in enumerate(self._post_order(db, self._my_chats(db, me)))}
        lists, homes = {}, {}
        for t in tasks:
            chat = t["chat"] if t["chat"] in rank and t["worker"] == me else None
            if chat is not None and chat not in lists:
                lists[chat] = self._progress_list(db, chat)
                homes.update((ident, (lists[chat], s)) for s in lists[chat] for ident in s["owned"])

        def key(t):
            if self.s._stalled(t, now):
                return (0, t["next_check"] or t["handed_at"])
            if t["chat"] in lists and t["worker"] == me:
                return (1, rank[t["chat"]], homes[t["id"]][1]["position"] if t["id"] in homes else -1, t["handed_at"])
            return (2, t["handed_at"])

        ordered = sorted(tasks, key=lambda t: (key(t), t["id"]))
        listed, done, out = {t["id"]: t for t in ordered}, set(), []

        def first(t):
            """What `t` waits for, then `t`."""
            if t["id"] in done:
                return
            done.add(t["id"])
            before = {r["id"] for r in db.execute("SELECT id FROM tasks WHERE parent=? AND state='open'", (t["id"],))}
            if t["id"] in homes:
                for s in self._arranged_later(db, *homes[t["id"]]):
                    before |= {*s["owned"], s["task"]}
            for other in ordered:
                if other["id"] in before and other["id"] in listed:
                    first(other)
            out.append(t)

        for t in ordered:
            first(t)
        return out

    def _post_order(self, db, chats):
        """Children before their parent, siblings in the order of the user's screen. Where a branch
        hangs is no dependency, and a branch that was put away is still walked through."""
        children = {}
        for parent in {c["parent"] for c in chats.values() if c["parent"] in chats}:
            children[parent] = [i for i in self._siblings(db, parent)[0] if i in chats and chats[i]["parent"] == parent]
        roots = sorted((c for c in chats.values() if c["parent"] not in chats), key=lambda c: (c["base"], c["id"]))
        stack = [(c["id"], False) for c in reversed(roots)]
        while stack:
            ident, below_done = stack.pop()
            if below_done:
                yield chats[ident]
                continue
            stack.append((ident, True))
            stack.extend((child, False) for child in reversed(children.get(ident, ())))

    def _arranged_later(self, db, rows, step):
        """The steps a home step has to wait for. Only a step somebody added or moved says an order:
        one the program made for an arriving task just joins the last group (steps.place_task)."""
        current = self._current_sequence(rows)
        if current is None or step["position"] + 1 <= current or not db.execute(
                "SELECT 1 FROM step_log WHERE step=? AND action IN ('add','move')", (step["id"],)).fetchone():
            return []
        return [s for s in rows if s["position"] + 1 == current and s["progress"] in ("todo", "doing")]
