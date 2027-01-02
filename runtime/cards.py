"""What the user is asked to answer, choose or look at: one card for each asking, and what ends it.

A card is one asking and is used once. New words of the user in the very conversation of a card end the cards they are about (`_aim`): the asking is over without
an answer. That chooses, permits, accepts, returns and cancels nothing, and the task, its result, turn, holder and steps stay as they are. A card that ended is
never opened again. Whoever still needs the answer asks anew, and the new card names the one it came after.
No words end or rest the card of a result: only the user's buttons on it, or its assistant taking the result back (`review_action` verify or revise), change
a review. Words aimed at its work as they were sent (`_targets`) and not answered yet are shown beside it, and accepting over them is confirmed first. Cards of
results that ended by words before stay as they are.
What was asked and got no answer of the user stays unresolved until a new card is answered, or the assistant takes it back. Where it was a permission, or nobody
said that it was none, taking it back is not enough: the assistant also has to state that the thing was not done (`no_action`). Nothing here gives a permission.
All of it is written down in the events of the card itself (`D-`, `C-`), of the task for a result, and of the message. A version from before reads a card that
ended as one that was taken back, so it cannot be pressed there either.
"""

import json

from store import CARD, EXPIRED, NOT_DONE, SUCCEEDED, USER, Refused, ended_after, message_boundary, number, stamp

SYSTEM = "system"
WAITS = ("open", "asking")  # a decision nobody made yet
AGAIN = "검수 다시 요청"  # a new card for the same result
AIMED = "카드 지정"  # on a message: the cards it ended, when that is known
KINDS = ("choice", "permission")
EFFECTS = ("grant", "deny")  # what a button of a permission card does; only the user's press of one permits or refuses
NO_KIND = "kind를 적어 주세요. 실행·공개·비용·삭제처럼 허락이 필요하면 permission(effects도 적기), 허락과 관계없는 선택이면 choice입니다."
NO_EFFECTS = ("권한을 묻는 결정에는 effects를 적어 주세요. options와 같은 순서로, 고르면 허락이면 grant, 허락하지 않는 것이면 deny입니다. "
              "도구 정의에 effects가 없으면 contact_user(kind=question, asks=permission, ref=T-번호)로 물으세요. 그 질문에는 사용자가 누를 ‘허용’·‘허용하지 않음’ 버튼이 붙습니다.")
OVER = "사용자가 새 메시지를 보내 이 요청은 답 없이 끝났습니다. 답이나 승인이 아닙니다."
TOO_LATE = "새 메시지를 보낸 뒤라 이 요청은 끝났습니다. {}은 기록하지 않았습니다. 아직 필요하면 비서가 새 카드로 다시 묻습니다."
UNSETTLED = ("사용자가 {} 요청이 남아 있습니다: {}. 아직 답이 필요하면 새 카드로 다시 물으세요(결정은 withdraw_decision에 options, 질문은 contact_user에 replaces). "
             "필요 없어졌으면 withdraw_decision이나 withdraw_request로 거두세요. 권한을 물은 것이거나 종류를 적지 않은 것은 그 일을 실행하지 않았을 때만 no_action=true로 거둘 수 있습니다. "
             "대화의 말, record_answer, 전달 실패, 만료, 거두기는 권한이 되지 않습니다.")
DENIED = " ‘허용하지 않음’은 답이 끝난 것이라 다시 묻지 않아도 되지만 권한은 아닙니다. 그 일을 실행하지 않고 withdraw_decision이나 withdraw_request에 no_action=true로 남기세요."
NOT_PRESSED = ("사용자가 아직 누르지 않은 권한 카드가 남아 있어 완료로 끝낼 수 없습니다: {}. 글로 온 말은 허락도 거절도 아니니 버튼을 누를 때까지 기다리세요. "
               "필요 없어졌으면 withdraw_decision이나 withdraw_request로 거두고, 그 일을 실행하지 않았을 때만 no_action=true를 적으세요.")
SETTLE = "이 요청들은 사용자가 답하지 않고 이야기를 이어 가서 끝났습니다. 답, 선택, 승인으로 여기지 마세요. 먼저 그 말에 답하고, 아직 필요하면 새 카드로 다시 묻고 필요 없으면 거두세요."
UNREAD = "그 사이 사용자가 한 말이 있어 다시 묻지 않았습니다. read_chat으로 읽고 다시 정해 주세요."


class Cards:
    """Part of Chats: the same file, transaction and conversations."""

    def _event(self, db, ref, *actions):
        return db.execute(f"SELECT * FROM events WHERE ref=? AND action IN ({','.join('?' * len(actions))}) ORDER BY id DESC LIMIT 1", (ref, *actions)).fetchone()

    # which cards there are

    def _review_card(self, db, t):
        """The card of the result the user is to look at now, or None where there is none any more. A result asked for again has another card."""
        if t["state"] != "open" or t["holder"] != USER or t["requester"] != USER or t["role"] != "reviewer":
            return None
        e = db.execute("SELECT id,action FROM events WHERE ref=?1 AND (action='끝냄' AND json_extract(data,'$.outcome') IN ('completed','not_completed') AND turn=?2-1"
                       " OR action IN (?3,?4) AND turn=?2 AND json_extract(data,'$.request')='review') ORDER BY id DESC LIMIT 1", (f"T-{t['id']}", t["turn"], EXPIRED, AGAIN)).fetchone()
        return None if e and e["action"] == EXPIRED else f"R-{t['id']}.{e['id'] if e else 0}"

    def _review_over(self, db, t):
        """It is the user's turn, but the card was ended by what they said and nobody asked anew."""
        return t["state"] == "open" and t["holder"] == USER and t["requester"] == USER and t["role"] == "reviewer" and not self._review_card(db, t)

    def _cards(self, db, chat):
        """What waits for the user in one conversation. The ID of a card names this one asking and never comes back."""
        out = []
        for t in self._in(db, chat):
            if t["state"] != "open":
                continue
            out += [{"id": d["id"], "kind": "decision", "task": t["id"], "title": d["title"], "at": db.execute("SELECT at FROM decisions WHERE id=?", (number(d["id"], "D"),)).fetchone()[0]}
                    for d in self._decisions(db, t["id"]) if d["status"] in WAITS]
            card = self._review_card(db, t)
            if card:
                out.append({"id": card, "kind": "review", "task": t["id"], "title": t["title"], "at": db.execute("SELECT MAX(at) FROM events WHERE id=?", (int(card.split(".")[1]),)).fetchone()[0] or t["handed_at"]})
            offer = self._consentable(db, t)
            asked = offer and self._asked_to_report(db, t, offer["basis"])
            if asked and not self._consent(db, t)[0]:
                out.append({"id": f"P-{t['id']}.{asked['event']}", "kind": "consent", "task": t["id"], "title": t["title"], "at": asked["when"]})
        for q in db.execute("SELECT q.* FROM contacts q JOIN messages m ON m.contact=q.id AND m.sender<>? WHERE m.chat=? AND q.kind='question' AND q.status='open' ORDER BY q.id", (USER, chat)).fetchall():
            if not self._over(db, q):
                out.append({"id": f"C-{q['id']}", "kind": "question", "task": number(q["ref"], "T") if (q["ref"] or "").startswith("T-") else None, "title": q["about"], "at": q["at"]})
        return out

    def _cards_view(self, db, chat):
        return [c | {"task": f"T-{c['task']}" if c["task"] else None, "at": stamp(c["at"])} for c in self._cards(db, chat)]

    # new words end them

    def _aim(self, db, now, message, cards=None):
        """Ends the cards these new words of the user are about. cards: the ones their screen named, none of them included; another one that came up meanwhile is
        left alone. None: a page that knows nothing of it, or words said on the page of a task. Then it is only the task they named, the question they
        replied to, or all that waits when that is a single card or belongs to one task. Where it is not plain, nothing ends."""
        live = self._cards(db, message["chat"])
        if not live or db.execute("SELECT who FROM chats WHERE id=?", (message["chat"],)).fetchone()[0] not in self.s.members():
            return []  # and once the assistant is gone nobody is left to ask anew
        if cards is not None:
            named = set(cards)
            ends = [c for c in live if c["id"] in named and message["task"] in (None, c["task"])]
        elif message["task"]:
            ends = [c for c in live if c["task"] == message["task"]]
        else:
            parent = db.execute("SELECT p.contact,p.task FROM reply_edges r JOIN messages p ON p.id=r.parent WHERE r.message=?", (message["id"],)).fetchone()
            if parent and parent["contact"]:
                ends = [c for c in live if c["id"] == f"C-{parent['contact']}"]
            elif parent and parent["task"]:
                ends = [c for c in live if c["task"] == parent["task"]]
            else:
                ends = live if len({c["task"] or c["id"] for c in live} | self._talked_of(db, message["chat"])) == 1 else []
        ends = [c for c in ends if c["kind"] != "review"]  # words never end a result's card; it still counts as one of what waits
        mixed = not ends and not message["task"] and len({c["task"] or c["id"] for c in live}) > 1  # which of several was meant stays unsure, and a choice asks about it first
        if ends or cards is not None and not mixed:
            self.s._log(db, now, USER if cards is not None else SYSTEM, f"message-{message['id']}", AIMED, cards=[c["id"] for c in ends])
        for c in ends:
            self._end_card(db, now, c, message)
        return [c["id"] for c in ends]

    def _targets(self, db, message, task):
        """These words were aimed at this work by how they were sent, never by what they say: the work named beside the box or on its page, or a reply to a
        message of it, a notice as well, that is no question. A reply to a question is talk to that question, not aimed at a result; it is no answer to it
        either, and may end it unanswered (`_aim`)."""
        if message["task"]:
            return message["task"] == task
        parent = db.execute("SELECT p.id,p.chat,p.sender,p.task,q.kind FROM reply_edges r JOIN messages p ON p.id=r.parent LEFT JOIN contacts q ON q.id=p.contact WHERE r.message=?",
                            (message["id"],)).fetchone()
        if not parent or parent["kind"] == "question":
            return False
        if parent["task"] is not None:
            return parent["task"] == task
        # Legacy untagged answers may carry an explicit work association in their
        # recorded sources. All sources, including button messages, must agree.
        # Missing or mixed provenance never picks one work from the others.
        if parent["sender"] in (USER, SYSTEM) or parent["chat"] != message["chat"]:
            return False
        sources = db.execute("""SELECT m.task,m.chat,m.sender FROM reply_sources r
                              JOIN messages m ON m.id=r.parent WHERE r.message=?""",
                             (parent["id"],)).fetchall()
        return bool(sources) and all(s["task"] == task and s["chat"] == parent["chat"]
                                     and s["sender"] == USER for s in sources)

    def _talked_of(self, db, chat):
        """The tasks with a card that ended there and with nothing asked since: what is said next may well be about them."""
        return {t["id"] for t in self._in(db, chat) if t["state"] == "open" and (self._review_over(db, t) or any(x["status"] == "expired" for x in self._unresolved(db, t)))}

    def _aimed(self, db, message):
        """The cards these words ended, or None where nothing was said about that."""
        e = self._event(db, f"message-{message}", AIMED)
        return json.loads(e["data"]).get("cards", []) if e else None

    def _card_task(self, db, card):
        """The number of the work a card is about, or None for a question about none."""
        ident = int(card[2:].split(".")[0])
        if card[0] in "RP":
            return ident
        row = db.execute("SELECT 'T-'||task FROM decisions WHERE id=?" if card[0] == "D" else "SELECT ref FROM contacts WHERE id=?", (ident,)).fetchone()
        return number(row[0], "T") if row and (row[0] or "").startswith("T-") else None

    def _end_card(self, db, now, card, message):
        said = {"message": message["id"], "chat": f"H-{message['chat']}", "card": card["id"]}
        if card["kind"] in ("decision", "question"):
            table, prefix = ("decisions", "D") if card["kind"] == "decision" else ("contacts", "C")
            db.execute(f"UPDATE {table} SET gone_at=?,gone_why=? WHERE id=? AND gone_at IS NULL", (now, OVER, number(card["id"], prefix)))
            self.s._log(db, now, SYSTEM, card["id"], EXPIRED, **said, text=OVER)
            return
        t = self.s._task(db, card["task"])
        self.s._log(db, now, SYSTEM, f"T-{t['id']}", EXPIRED, t["turn"], **said, request=card["kind"], text=OVER)

    def _read_all(self, db, me, chat):
        """Asking anew what somebody ended by talking on: not past words the assistant did not fetch yet."""
        mark = db.execute("SELECT upto FROM reads WHERE chat=? AND who=?", (chat, me)).fetchone()
        if self._heard(db, chat) > (mark["upto"] if mark else 0) and db.execute(
                "SELECT 1 FROM messages WHERE chat=? AND sender=? AND handled_at IS NULL AND id>?", (chat, USER, mark["upto"] if mark else 0)).fetchone():
            raise Refused(UNREAD)

    # what is still unresolved

    def _kind(self, db, ref):
        """What an asking was said to be, or None. A permission stays one in every card that comes after it."""
        said, seen, unknown = None, set(), False
        while ref and ref not in seen:
            seen.add(ref)
            e = self._event(db, ref, CARD)
            data = json.loads(e["data"]) if e else {}
            if data.get("kind") == "permission":
                return "permission"
            unknown |= not data.get("kind")
            if len(seen) == 1:
                said = data.get("kind")
            before = db.execute("SELECT replaces FROM decisions WHERE id=?", (number(ref, "D"),)).fetchone() if ref.startswith("D-") else None
            ref = f"D-{before[0]}" if before and before[0] else data.get("replaces")
        return None if unknown else said

    def _effects(self, db, ref):
        """What each button of this card does: written on the card as it is made. None for a card that says nothing of it."""
        e = self._event(db, ref, CARD)
        return json.loads(e["data"]).get("effects") if e else None

    def _decided_effect(self, db, ref):
        """"grant" or "deny" of the button the user pressed, as that press recorded it. None where the press says nothing of it: older code takes
        a choice on a card with effects without showing them, and such a choice permits nothing."""
        e = db.execute("SELECT data FROM events WHERE ref=(SELECT 'T-'||task FROM decisions WHERE id=?) AND actor=? AND action='결정' AND json_extract(data,'$.decision')=? ORDER BY id DESC LIMIT 1",
                       (number(ref, "D"), USER, ref)).fetchone()
        return json.loads(e["data"]).get("effect") if e else None

    def _questions(self, db, name):
        """The questions of a work. One whose number older code stored as typed counts only if it asked for a permission."""
        return [q for q in db.execute("SELECT * FROM contacts WHERE task_ref(ref)=? AND kind='question' ORDER BY id", (name,)).fetchall()
                if q["ref"] == name or self._kind(db, f"C-{q['id']}") == "permission"]

    def _unresolved(self, db, t, hard=False):
        """What was asked for this work and never got an answer of the user, though no card waits any more. Of what was asked before the work last ended only a
        permission is left, or what nobody said was none: accepting the result and opening the work again answers no permission.
        A card with effects is answered by its grant alone: its refusal stays, as "denied", until it is said that nothing was done.
        hard: only what nobody took back since the user talked on, and what was said to be a permission."""
        # A failed child can be closed and still block its parent. Only a
        # previous lifetime (closed before this turn) ends that check.
        name, out = f"T-{t['id']}", []
        # a permission card nobody pressed before the work closed: it cannot be pressed any more, and nobody permitted anything
        left_open = lambda ref: t["state"] == "closed" and self._kind(db, ref) == "permission"
        for d in db.execute("SELECT * FROM decisions WHERE task=? AND NOT EXISTS(SELECT 1 FROM decisions n WHERE n.replaces=decisions.id) ORDER BY id", (t["id"],)).fetchall():
            before = ended_after(db, name, d["at"], f"D-{d['id']}", t["turn"])
            if d["choice"] is not None:
                effect = self._decided_effect(db, f"D-{d['id']}")
                if effect != "grant" and self._effects(db, f"D-{d['id']}"):
                    out.append((f"D-{d['id']}", d["title"], False, before, effect))
            elif d["gone_at"] or before or left_open(f"D-{d['id']}"):
                out.append((f"D-{d['id']}", d["title"], bool(d["gone_at"]), before, None))
        for q in self._questions(db, name):
            before = ended_after(db, name, q["at"], f"C-{q['id']}", t["turn"])
            answered = q["status"] == "answered" and self.s._answerer(db, q) == USER
            effect = self.s._effect(db, q) if answered else None
            if q["status"] == "open" and not q["gone_at"] and not before and not left_open(f"C-{q['id']}") or self._event(db, f"C-{q['id']}", SUCCEEDED):
                continue
            if answered and (effect == "grant" or not effect and not self._effects(db, f"C-{q['id']}")):
                continue  # granted, or answered in words on a card that never had buttons
            out.append((f"C-{q['id']}", q["about"], q["status"] == "open", before, effect))
        left = []
        for ref, title, gone, before, effect in out:
            if self._event(db, ref, NOT_DONE):
                continue
            kind, over = self._kind(db, ref), gone and self.s._ended_card(db, ref)
            if kind in ("choice", "answer") and (before or not over) or hard and kind != "permission" and not over:
                continue
            left.append({"id": ref, "title": title, "kind": kind or "unknown", "status": "denied" if effect == "deny" else "expired" if over else "no_answer"})
        return left

    def _descendants(self, db, t):
        return db.execute("WITH RECURSIVE b(id) AS (SELECT id FROM tasks WHERE parent=? UNION SELECT t.id FROM tasks t JOIN b ON t.parent=b.id) SELECT tasks.* FROM b JOIN tasks USING(id)", (t["id"],)).fetchall()

    def _unresolved_below(self, db, t):
        return [x for c in self._descendants(db, t) for x in self._unresolved(db, c, True)]

    def _not_pressed(self, db, t):
        """The permission cards still waiting, of this work and of all below it, however far down and whatever became of the work in between."""
        waiting = []
        for x in [t, *self._descendants(db, t)]:
            waiting += [d["id"] for d in self._decisions(db, x["id"]) if d["status"] in WAITS and d["permission"]]
            waiting += [f"C-{q['id']}" for q in self._questions(db, f"T-{x['id']}")
                        if q["status"] == "open" and not self._over(db, q) and self._kind(db, f"C-{q['id']}") == "permission"]
        return waiting

    def _settled_first(self, db, t, hard=False, permissions=False):
        """permissions: only what was said to be a permission."""
        left = [x for x in self._unresolved(db, t, hard) + self._unresolved_below(db, t) if not permissions or x["kind"] == "permission"]
        if left:
            denied = [x for x in left if x["status"] == "denied"]
            raise Refused(UNSETTLED.format("허용하지 않은" if len(denied) == len(left) else "답하지 않은",
                                           ", ".join(f"{x['id']} ‘{x['title']}’" + (" (허용하지 않음)" if x in denied else "") for x in left)) + (DENIED if denied else ""))
        if waiting := self._not_pressed(db, t):
            raise Refused(NOT_PRESSED.format(", ".join(waiting)))

    def _not_done(self, db, now, me, ref, why):
        """The assistant states that what was asked about was not done. Said once; it permits nothing."""
        if self._event(db, ref, NOT_DONE):
            return False
        self.s._log(db, now, me, ref, NOT_DONE, text=why)
        return True

    def _after(self, db, now, me, new, old, kind, why, effects=None, stated=False):
        """The new card says what it is and which one it came after, and why; the old one, that there is a new one. effects: of a decision, one for each
        option. A question for a permission always has the two the screen's buttons give. stated: an assistant's tool made it, which has to say them."""
        ended = old and self._event(db, old, EXPIRED)
        link = {"replaces": old, "why": why, "message": json.loads(ended["data"])["message"] if ended else None} if old else {}
        if old:
            inherited = self._kind(db, old)
            if inherited == "permission" or kind == "permission":
                kind = "permission"
            else:
                kind = inherited  # an unspecified asking stays unspecified
            self.s._log(db, now, me, old, SUCCEEDED, new=new)
        if new.startswith("C-"):
            effects = list(EFFECTS) if kind == "permission" else None
        elif effects and kind != "permission":
            raise Refused("effects는 kind=permission인 결정에만 적습니다. 허락과 관계없는 선택에는 비워 두세요.")
        elif stated and kind == "permission" and not effects:
            raise Refused(NO_EFFECTS)
        if kind or old or new.startswith("D-"):
            self.s._log(db, now, me, new, CARD, kind=kind, messages_through=message_boundary(db), effects=effects, **link)

    def _came_after(self, db, ref):
        """{"replaces": the card before this one, "why", "message": the words that ended that one}, or nothing."""
        e = self._event(db, ref, CARD)
        data = json.loads(e["data"]) if e else {}
        return {"came_after": {k: data[k] for k in ("replaces", "why") if data.get(k)} | self._words_at(db, data.get("message"))} if data.get("replaces") else {}

    def _words_at(self, db, message):
        """The user's words that ended a card and the conversation they are in, which need not be the one the work is in by now."""
        m = message and db.execute("SELECT id,chat FROM messages WHERE id=?", (message,)).fetchone()
        return {"message": m["id"], "chat": f"H-{m['chat']}"} if m else {}

    def _review_again(self, db, now, me, t, why):
        """A new card for the result that is still there. Whatever was said before it is behind it."""
        ref, last = f"T-{t['id']}", self._event(db, f"T-{t['id']}", EXPIRED)
        ended = json.loads(last["data"]) if last and last["turn"] == t["turn"] and self._review_over(db, t) else {}
        db.execute("DELETE FROM review_rests WHERE task=?", (t["id"],))
        self.s._log(db, now, me, ref, AGAIN, t["turn"], request="review", after_card=ended.get("card") or self._review_card(db, t), message=ended.get("message"), text=why,
                    review_after=db.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE chat=?", (t["chat"],)).fetchone()[0])

    def _ended_here(self, db, me, chat):
        """For the assistant reading a conversation: the askings of its own work that ended there and that nobody asked anew or took back."""
        left = [x | {"task": f"T-{t['id']}"} for t in self._in(db, chat) if t["state"] == "open" and t["worker"] == me for x in self._unresolved(db, t) if x["status"] == "expired"]
        left += self._loose_ended(db, me, chat)
        return {"ended_requests": {"requests": left, "next": SETTLE}} if left else {}

    def _loose_ended(self, db, me, chat):
        """The same for my questions there that name no work."""
        rows = db.execute("SELECT q.* FROM contacts q JOIN messages m ON m.contact=q.id AND m.sender<>? WHERE m.chat=? AND q.actor=? AND q.kind='question' AND q.status='open' AND q.gone_at IS NOT NULL"
                          " AND (q.ref IS NULL OR q.ref NOT LIKE 'T-%') ORDER BY q.id", (USER, chat, me)).fetchall()
        return [{"id": f"C-{q['id']}", "title": q["about"], "kind": self._kind(db, f"C-{q['id']}") or "unknown", "status": "expired"} for q in rows
                if self.s._ended_card(db, f"C-{q['id']}") and not self._event(db, f"C-{q['id']}", SUCCEEDED, NOT_DONE)]
