"""inbox(view='work'): everything an assistant has in front of it as one short list, in the order to take it. It only reads:
it runs where SQLite refuses any write, so an overdue watch is shown as something to look at and is not settled here.

Three lanes: `do`, `wait`, `info`. Replies come first in `do`, leaf branches first. Nothing is marked read, seen or
taken up, and nothing listed is a permission to act. Only recorded facts decide; no free text is read for that. A task
carries its title and next action cut short, from the brief the assistant already sees; no message and no conversation title is given.
"""

import hashlib
import json
import re

from cards import WAITS
from recovery import HANDED
from store import REPLY_STALL, UNACKED_STALL, USER, number, stamp

LANES = ("do", "wait", "info")  # the order of the list
PAGE, MOST_PAGE, AGAIN_PAGE = 15, 200, 100  # AGAIN_PAGE: at least this many when reading has to start over
TITLE, NEXT = 60, 80
CURSOR = re.compile(r"([0-9]{1,9}):([0-9a-f]{32})")


def short(text, most):
    text = " ".join((text or "").split())
    return text if len(text) <= most else text[:most - 1] + "…"


def fingerprint(items):
    """Of which rows these are and in what order: (ref, turn, act), and the lane, since a `look` that waited may be due
    now without changing place. Other fields may change without reading again."""
    return hashlib.sha256(json.dumps([(i["ref"], i["turn"], i["act"], i["lane"]) for i in items]).encode()).hexdigest()[:32]


def page(items, after, limit):
    """(the items from the cursor on, the next cursor or None, whether the list had to be read from its head again).
    A cursor names how many rows were read and which: if one of them left, moved or changed its turn, act or lane, or one
    came in among them, reading starts over. A row may then be given twice; none is passed over."""
    start, restarted = 0, False
    if after:
        found = CURSOR.fullmatch(after)
        count = int(found[1]) if found else 0
        if found and 0 < count <= len(items) and fingerprint(items[:count]) == found[2]:
            start = count
        else:
            restarted, limit = True, max(limit, AGAIN_PAGE)
    end = start + limit
    return items[start:end], f"{end}:{fingerprint(items[:end])}" if end < len(items) else None, restarted


class WorkView:
    """Part of Chats: the same file and conversations."""

    def work_view(self, me, after="", limit=PAGE):
        def work(db, now):
            items, times = self._work_items(db, me, now)
            shown, ahead, restarted = page(items, after, max(1, min(limit, MOST_PAGE)))
            active = [i for i in items if i["lane"] != "info" and "since" in i]
            later = [t for t in times if t > now]
            out = {"me": me, "now": stamp(now), "view": "work", "items": shown, "next": ahead, "total": len(items),
                   "remaining": len(items) - (int(ahead.partition(":")[0]) if ahead else len(items)),
                   "counts": {lane: sum(i["lane"] == lane for i in items) for lane in LANES}}
            if active:
                out["oldest"] = min(active, key=lambda i: i["since"])  # also when it is not on this page
            if later:
                out["wake"] = stamp(min(later))  # the next recorded time at which something here changes
            return out | ({"restarted": True} if restarted else {})

        return self.s._look(work)

    def _asks(self, db, t, me):
        """The decisions of a task and my own questions about it that the user has not answered, as in `left`
        (branches.py). It does not say the whole task is held up."""
        ref = f"T-{t['id']}"
        asks = [d["id"] for d in self._decisions(db, t["id"]) if d["status"] in WAITS]
        asks += [f"C-{q['id']}" for q in db.execute("SELECT * FROM contacts WHERE ref=? AND actor=? AND kind='question' AND status='open' ORDER BY id", (ref, me)).fetchall()
                 if not self._over(db, q)]
        return asks

    def _work_items(self, db, me, now):
        """(all rows in order, the recorded times ahead)."""
        chats = self._my_chats(db, me)
        rank = {c["id"]: i for i, c in enumerate(self._post_order(db, chats))}
        tasks = db.execute("SELECT * FROM tasks WHERE state='open' AND (worker=?1 OR holder=?1 OR requester=?1) ORDER BY id", (me,)).fetchall()
        lists, homes, rows, waits, info, times, asked = {}, {}, {}, [], [], [], set()

        def at(t):
            return {"chat": f"H-{t['chat']}"} if t["chat"] in chats else {}

        def when(seconds):
            if seconds is None:
                return {}
            times.append(seconds)
            return {"wake": stamp(seconds)}

        def brief(t):
            return {"title": short(t["title"], TITLE)} | ({"next": short(t["next_action"], NEXT)} if t["state"] == "open" and t["next_action"] else {})

        def row(lane, act, ref, turn, **more):
            return {"lane": lane, "act": act, "ref": ref, "turn": turn} | more

        for t in tasks:
            mine, held = t["worker"] == me, t["holder"] == me
            late = bool(self.s._stalled(t, now))
            asks = self._asks(db, t, me)
            asked.update(asks)
            more = at(t) | brief(t) | {"since": stamp(t["handed_at"])} | ({"asks": asks} if asks else {}) | ({"late": True} if late else {})
            ref, turn = f"T-{t['id']}", t["turn"]
            if t["acked_at"] is not None:
                more |= when(t["next_check"])
            elif not held and t["holder"] != USER:
                more |= when(t["handed_at"] + (REPLY_STALL if t["requester"] == USER else UNACKED_STALL))
            if held and t["acked_at"] is None:
                rows[t["id"]] = row("do", "receive", ref, turn, **more)
                continue
            if not mine and not held:  # asked of another assistant
                if late:
                    rows[t["id"]] = row("do", "unstick", ref, turn, **more)
                else:
                    waits.append(row("wait", "look", ref, turn, **more, on="user" if t["holder"] == USER else "assistant",
                                     **({} if t["holder"] == USER else {"by": [t["holder"]]})))
                continue
            if mine and t["chat"] in chats and t["chat"] not in lists and not chats[t["chat"]]["base"]:
                lists[t["chat"]] = self._progress_list(db, t["chat"])
                homes.update((ident, (lists[t["chat"]], s)) for s in lists[t["chat"]] for ident in s["owned"])
            if held and mine and self._tracks(db, t):
                if late:
                    rows[t["id"]] = row("do", "look", ref, turn, **more)
                else:
                    waits.append(row("wait", "look", ref, turn, **more, on="time"))
                continue
            found = self._waiting_for(db, t, me, homes.get(t["id"]))
            if not found:
                act = "review" if not mine else "check" if late else "continue"
                rows[t["id"]] = row("do", act, ref, turn, **more)
                continue
            on, by = found
            if (t["holder"] == USER and mine and t["requester"] == USER and t["role"] == "reviewer"
                    and (self._rests(db, t) or self._over_result(db, t) or not self._review_card(db, t))):
                rows[t["id"]] = row("do", "ask_again", ref, turn, **more)
            elif on == "assistant" and late:
                rows[t["id"]] = row("do", "unstick", ref, turn, **more)
            else:
                waits.append(row("wait", "look", ref, turn, **more, on=on, **({"by": by} if by else {})))

        # replies: nothing comes before them, and among them only the order of the branches counts
        said = db.execute("SELECT m.chat,COUNT(*) n,MIN(m.at) since,MAX(m.id) latest FROM messages m JOIN chats c ON c.id=m.chat"
                          " WHERE c.who=? AND m.sender=? AND m.handled_at IS NULL GROUP BY m.chat", (me, USER)).fetchall()
        reply = [row("do", "reply", f"H-{r['chat']}", r["latest"], messages=r["n"], since=stamp(r["since"]),
                     **({"late": True} if now - r["since"] > REPLY_STALL else {})) for r in sorted(said, key=lambda r: rank[r["chat"]])]

        # what stands where its branch does, among the tasks: steps nobody is coming back to, and watches to look at
        among = []
        for o in self.orphans(db, me):
            since = {"since": stamp(o["event"])} if o["event"] else {}
            among.append((rank[o["chat"]], row("do", "step", f"H-{o['chat']}", self._list_version(db, o["chat"]),
                                               chat=f"H-{o['chat']}", steps=o["steps"], **since, **when(o["at"]))))
        for r in db.execute("SELECT * FROM runs WHERE ended_at IS NULL AND owner=? ORDER BY watch", (me,)).fetchall():
            ref, next_check = f"W-{r['watch']}", (r["last_ok"] or r["started_at"]) + r["every"]
            failing = not self.s._healthy(r, now) and not self.s._known(db, r, self.s._open_failure(db, r["id"]))
            more = {"since": stamp(r["started_at"])}
            if r["until"] <= now or failing or next_check <= now:
                why = "expired" if r["until"] <= now else "failing" if failing else "due"
                among.append((len(rank), row("do", "look", ref, r["id"], **more, why=why, **when(min(next_check, r["until"])))))
            else:
                waits.append(row("wait", "look", ref, r["id"], **more, on="time", **when(min(next_check, r["until"]))))

        do = []
        ordered = self._in_priority(db, me, now, [t for t in tasks if t["id"] in rows])
        among.sort(key=lambda item: item[0])
        after_late = max((n for n, t in enumerate(ordered) if self.s._stalled(t, now)), default=-1)
        for n, t in enumerate(ordered):
            if n > after_late:
                while among and among[0][0] < rank.get(t["chat"] if me in (t["worker"], t["requester"]) else None, len(rank)):
                    do.append(among.pop(0)[1])
            do.append(rows[t["id"]])
        do += [item for _, item in among]

        for q in db.execute("SELECT * FROM contacts WHERE actor=? AND kind='question' AND status='open' AND gone_at IS NULL ORDER BY id", (me,)).fetchall():
            if f"C-{q['id']}" not in asked and not self._over(db, q):
                waits.append(row("wait", "look", f"C-{q['id']}", 0, since=stamp(q["at"]), on="user"))
        waits.sort(key=lambda i: rank.get(number(i["chat"], "H"), len(rank)) if "chat" in i else len(rank))

        # results the full inbox has not shown me stay new: only reading that inbox marks them seen
        seen = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='seen'").fetchone():
            found = db.execute("SELECT event FROM seen WHERE who=?", (me,)).fetchone()
            seen = found["event"] if found else 0
        for t in self.s._inbox_rows(db, me, now)["recent_results"]:
            last = db.execute(f"SELECT id,actor FROM events WHERE ref=? AND action IN {HANDED} ORDER BY id DESC LIMIT 1", (f"T-{t['id']}",)).fetchone()
            info.append(row("info", "look", f"T-{t['id']}", t["turn"], **at(t), **brief(t), since=stamp(t["closed_at"]),
                            **({"new": True} if last and last["actor"] != me and last["id"] > seen else {})))
        return reply + do + waits + info, times

    def _my_chats(self, db, me):
        return {c["id"]: c for c in db.execute("SELECT * FROM chats WHERE who=?", (me,))}

    def _in_priority(self, db, me, now, tasks):
        """Late ones first, oldest first. Then by branch (`_post_order`) and step; work without a branch of mine
        follows in the order it came in. Nothing comes before work listed here that it waits for."""
        chats = self._my_chats(db, me)
        rank = {c["id"]: i for i, c in enumerate(self._post_order(db, chats))}
        lists, homes = {}, {}
        for t in tasks:
            chat = t["chat"] if t["chat"] in rank and t["worker"] == me else None
            if chat is not None and chat not in lists and not chats[chat]["base"]:
                lists[chat] = self._progress_list(db, chat)
                homes.update((ident, (lists[chat], s)) for s in lists[chat] for ident in s["owned"])

        def key(t):
            if self.s._stalled(t, now):
                return (0, t["next_check"] or t["handed_at"])
            if t["chat"] in rank and me in (t["worker"], t["requester"]):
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

    def _waiting_for(self, db, t, me, steps):
        """Why a task cannot go on now: (on, by), or None. Another holds its turn, or an open subtask or an earlier placed step is ahead."""
        if t["holder"] != me:
            return ("user", []) if t["holder"] == USER else ("assistant", [t["holder"]])
        if t["worker"] != me:
            return None  # a result to look at
        below = db.execute("SELECT id FROM tasks WHERE parent=? AND state='open' ORDER BY id", (t["id"],)).fetchall()
        if below:
            return "subtask", [f"T-{r['id']}" for r in below]
        ahead = steps and self._arranged_later(db, *steps)
        return ("step", [s["id"] for s in ahead]) if ahead else None
