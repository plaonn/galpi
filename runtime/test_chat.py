from contextlib import closing
import json
import sqlite3
import threading
import unittest
from chat import NAME_IT, NAME_WELL, Chats, means, owed, promises, puts_away
from hooks import Hooks
from cards import AIMED, OVER
from store import EXPIRED, Refused, Store, USER
from test_store import HOUR, Case


def ended_as_before(chats, task, message=None):
    """What a version from before wrote when words ended the card of a result, on the words given or the last ones of that conversation. This one never does."""
    def work(db, now):
        t = chats.s._row(db, "tasks", task, "T")
        card = chats._review_card(db, t)
        m = (db.execute("SELECT * FROM messages WHERE id=?", (message,)).fetchone() if message else
             db.execute("SELECT * FROM messages WHERE chat=? AND sender=? ORDER BY id DESC LIMIT 1", (t["chat"], USER)).fetchone())
        if card:
            chats.s._log(db, now, USER, f"message-{m['id']}", AIMED, cards=[card])
            chats.s._log(db, now, "system", task, EXPIRED, t["turn"], message=m["id"], chat=f"H-{m['chat']}", card=card, request="review", text=OVER)
        return m["id"]
    return chats._run(work)


class ChatCase(Case):
    def setUp(self):
        super().setUp()
        self.c = Chats(self.s)
        self.home = {c["who"]: c["id"] for c in self.c.state()["chats"]}

    def say(self, text, who="elm", chat=None):
        chat = chat or self.home[who]
        self.c.say(chat, text)
        return chat, self.c.read(chat)["waiting"][-1]["id"]

    def take(self, text="보고서 정리해 줘", hours=2, who="elm"):
        chat, m = self.say(text, who)
        return self.c.reply(who, chat, [m], "정리해서 알려드릴게요.", "taking", "보고서 정리", "표 세 개를 채움", self.at((self.now - self.at(0).timestamp()) / HOUR + hours))["task"]

    def classify(self, task, term="no_effect", *, message=None):
        """Explicit synthetic assistant processing, separate from answering."""
        view = self.c.about(task)["review_terms"]
        for item in view["pending_inputs"]:
            if message is not None and item.get("source_message") != message:
                continue
            text = item["text"]
            self.c.record_review_term("elm", task, self.s.get(task)["turn"], term, item.get("source_message"),
                                      text, 0, len(text), source_event=item.get("source_event"), reason="합성 원문 대조")

    def late(self, task):
        return dict(v=1, scope="delivery", outside="none", late=True, status="completed", pending=[], follow_up="none",
                    sources=[x["id"] for x in self.c.about(task)["asked"]])

    def kinds(self, group):
        return [i["kind"] for i in self.c.state()[group]]

    def refused(self, words, call, *args, **more):
        with self.assertRaisesRegex(Refused, words):
            call(*args, **more)

    def rows(self):
        with closing(self.s._connect()) as db:
            return list(db.iterdump())

    def historical_assistant_archive(self, ref):
        """A disposable record made by an older version, not a current assistant action."""
        def write(db, now):
            db.execute("UPDATE chats SET archived_at=? WHERE id=?", (now, int(ref[2:])))
        self.s._run(write)


class HiddenAssistants(ChatCase):
    """Hiding is where the user's sidebar lists an assistant, and nothing else."""

    def dump(self):
        with closing(self.s._connect()) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('hidden_assistants','hidden_turns')")]
            return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in names}

    def view(self):
        return {k: v for k, v in self.c.state().items() if k not in ("hidden", "assistant_order")}

    def test_hiding_and_showing_again_change_nothing_else(self):
        task = self.take()["id"]
        self.c.say(self.home["elm"], "아직 안 읽은 말")
        before, state, inbox = self.dump(), self.view(), self.s.inbox("elm")
        for _ in range(2):  # twice is once
            self.c.hide("elm", True)
        self.assertEqual((self.c.state()["hidden"], self.dump(), self.view(), self.s.inbox("elm")), (["elm"], before, state, inbox))
        self.c.hide("elm", False)
        self.c.hide("elm", False)
        self.assertEqual((self.c.state()["hidden"], self.dump(), self.view()), ([], before, state))
        self.assertEqual(self.c.task(task)["id"], task)

    def test_nothing_that_arrives_shows_it_again_and_a_new_reading_keeps_it(self):
        self.c.hide("elm", True)
        task = self.take()["id"]
        self.s.done("elm", task, 1, "completed", "끝", ["근거"])
        chat = self.home["elm"]
        self.c.say(chat, "한 번 더", cards=[])
        self.c.reply("elm", chat, [self.c.read(chat)["waiting"][-1]["id"]], "답", "answered")
        self.assertEqual(Chats(self.s).state()["hidden"], ["elm"])
        self.assertTrue(self.c.state()["mine"])  # what the user has to do is still said

    def test_one_whose_connection_ended_can_be_hidden_but_an_unknown_name_cannot(self):
        names = set(self.s.members())
        self.s.members = lambda: names - {"elm"}
        self.c.hide("elm", True)
        self.assertEqual(self.c.state()["hidden"], ["elm"])
        self.c.hide("elm", False)
        self.assertEqual(self.c.state()["hidden"], [])
        self.refused("등록되지 않은", self.c.hide, "nobody", True)


class Words(ChatCase):
    def test_what_counts_as_a_promise(self):
        for text in ("6시에 알려드릴게요.", "정리해 볼게", "확인하겠습니다", "내일 보낼 예정입니다", "곧 할께요"):
            self.assertTrue(promises(text), text)
        for text in ("알겠습니다.", "이렇게 바뀌었어요", "네, 끝났어요", "회의는 4시예요", "어떻게 할까요?"):
            self.assertFalse(promises(text), text)

    def test_wording_never_refuses_an_answer_it_only_warns(self):
        chat, m = self.say("6시에 알려줘")
        out = self.c.reply("elm", chat, [m], "네, 6시에 알려드릴게요.", "answered")
        self.assertIn("flagged", out)
        self.assertEqual(self.c.read(chat)["waiting"], [])  # delivered and recorded
        self.assertEqual(self.kinds("stalled"), ["words"])
        words = self.c.state()["stalled"][0]["message"]["id"]
        task = self.c.give_message(words)["task"]
        s = self.c.state()
        self.assertEqual((s["stalled"], s["moving"][0]["id"], s["moving"][0]["view"]), ([], task, "sent"))
        with self.assertRaises(Refused):
            self.c.give_message(words)

    def test_taking_needs_a_time(self):
        chat, m = self.say("정리해 줘")
        with self.assertRaisesRegex(Refused, "next_check"):
            self.c.reply("elm", chat, [m], "할게요", "taking", "정리", "끝")
        self.assertEqual(self.c.state()["moving"], [])

    def test_words_about_a_task_already_held_are_fine(self):
        task = self.take()
        chat, m = self.say("언제 돼?")
        self.c.reply("elm", chat, [m], "3시까지 보내드릴게요.", "answered", task=task["id"])
        self.assertEqual(self.kinds("stalled"), [])
        self.now += 3 * HOUR
        chat, m = self.say("아직이야?")
        with self.assertRaisesRegex(Refused, "시각을 고쳐"):
            self.c.reply("elm", chat, [m], "곧 할게요.", "answered", task=task["id"])


class Warnings(ChatCase):
    """Words that sound like something to come and belong to no recorded work: which are kept in sight, and how they are settled."""
    REAL = ("네, 6시에 알려드릴게요.", "찾아보고 알려드릴게요", "바로 확인하겠습니다.", "내일 보낼 예정입니다", "제가 할게요", "변화가 생기면 말씀드리겠습니다", "고치는 작업을 시작하겠습니다.", "앞으로 5분마다 살펴보겠습니다", "문제가 없으면 진행하겠습니다")

    def insist(self, text, who="elm", chat=None):
        chat, m = self.say("어때?", who, chat)
        out = self.c.reply(who, chat, [m], text, "answered", nothing_left=True)
        return chat, self.c.show(chat)["messages"][-1]["id"], out

    def one(self, message, who="elm"):
        return next(w for w in self.c.warnings(who)["warnings"] if w["message"] == message)

    def settle(self, message, how, reason="확인한 까닭", who="elm", **more):
        return self.c.settle_warning(who, message, more.pop("seen", None) or self.one(message)["seen"], how, reason, **more)

    def rest(self):
        with closing(self.s._connect()) as db:
            return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in ("tasks", "events", "decisions", "contacts", "chats", "runs", "watches", "moves", "kinds", "reads", "asked")} | {
                "messages": [tuple(r) for r in db.execute("SELECT id,chat,sender,text,at,task,contact,handled_at,how,about FROM messages ORDER BY id")]}

    def log(self):
        with closing(self.s._connect()) as db:
            return [tuple(r) for r in db.execute("SELECT message,actor,how,reason,ref FROM loose_log ORDER BY id")]

    def test_which_words_say_otherwise_although_nothing_is_left(self):
        for text in self.REAL:
            self.assertTrue(promises(text) and owed(text), text)
        for text in ("필요하시면 비교표를 만들어 드릴게요.", "말씀해 주시면 바로 고치겠습니다", "그 기준으로 이해하겠습니다.", "두 카드는 그대로 두겠습니다", "새 작업은 만들지 않겠습니다.", "앞으로 참고하겠습니다"):
            self.assertTrue(promises(text), text)  # without saying so it is still asked about
            self.assertFalse(owed(text), text)
        for text in ("이렇게 나누면 좋겠습니다.", "아직 잘 모르겠습니다", "설명을 길게 적었어요", "보관해도 알게 됩니다", "‘6시에 알려드릴게요’라고 쓰면 표시가 남아요", "> 확인하겠습니다\n이 말은 이미 처리했어요"):
            self.assertFalse(promises(text), text)
        self.assertEqual(owed("이미 고쳤어요. 필요하면 되돌릴게요. 결과는 저녁에 알려드릴게요."), ["결과는 저녁에 알려드릴게요."])

    def test_saying_that_nothing_is_left_is_believed_unless_the_words_say_otherwise(self):
        chat, m, out = self.insist("두 카드는 그대로 두겠습니다.")
        self.assertEqual((self.kinds("stalled"), "flagged" in out, self.c.warnings("elm")), ([], False, {"total": 0, "warnings": []}))
        last = self.c.show(chat)["messages"][-1]
        self.assertEqual((last["settled"]["how"], last["settled"]["by"], "loose" in last), ("declared", "elm", False))
        self.c.flag(m), self.c.flag(m)  # and the user can see it otherwise
        self.assertEqual((self.kinds("stalled"), self.c.state()["stalled"][0]["declared"], self.one(m)["user_put_it_back"]), (["words"], True, True))
        for text in self.REAL:
            chat, m, out = self.insist(text)
            self.assertEqual(out["flagged"]["message"], m, text)
            self.assertIn("settle_warning", out["flagged"]["next"])
        self.assertEqual(self.kinds("stalled"), ["words"] * (len(self.REAL) + 1))
        chat, m = self.say("또?")
        out = self.c.reply("elm", chat, [m], "두 카드는 그대로 두겠습니다.", "answered")  # not saying nothing is left: warned, not refused
        self.assertEqual((self.c.show(chat)["messages"][-1]["id"], self.kinds("stalled")), (out["flagged"]["message"], ["words"] * (len(self.REAL) + 2)))

    def test_nine_of_the_kinds_that_were_in_the_way(self):
        """Made-up words of the same kinds: three belong to work that goes on, two explain, three think aloud, one is about cards that are there."""
        handed, usb, pool = (self.take(x)["id"] for x in ("인계", "연결 감시", "추적"))
        self.c.track(usb, 1, True)
        with closing(self.s._connect()) as db:
            w = self.s.start_watch("elm", "값 추적", "값", "바뀌면", 5, self.at(48))["watch"]["id"]
        self.s.report("elm", w, True) if hasattr(self.s, "report") else self.s.report_check("elm", w, True)
        card = self.take("검수")["id"]
        self.s.done("elm", card, 1, "completed", "초안")
        words = [("담당에게 넘겼고 이어서 진행하겠습니다.", "tracked", {"work": handed}), ("5분마다 살펴보고 끊기면 알려드리겠습니다.", "tracked", {"work": usb}), ("변화가 생기면 알려드릴게요.", "tracked", {"work": w}),
                 ("보관해도 작업은 계속 이어지겠습니다.", "not_a_promise", {}), ("갈래는 정리하겠습니다. 이미 보관했어요.", "not_a_promise", {}), ("지침은 이렇게 만들겠습니다.", "not_a_promise", {}),
                 ("결정 유형마다 갈래를 만들겠습니다.", "not_a_promise", {}), ("답장 구조는 이렇게 고치겠습니다.", "not_a_promise", {}), ("검수 카드 두 장은 제가 계속 관리하겠습니다.", "tracked", {"work": card})]
        for text, how, more in words:
            with self.subTest(text):
                chat, m, _ = self.insist(text)
                self.assertEqual(self.kinds("stalled"), ["words"])
                before = self.rest()
                self.assertTrue(self.settle(m, how, f"까닭 {how}", **more)["changed"])
                self.assertEqual((self.kinds("stalled"), self.rest()), ([], before))  # the warning, and nothing else
                self.assertEqual(self.c.show(chat)["messages"][-1]["settled"] | {"at": 0}, {"how": how, "by": "elm", "at": 0, "reason": f"까닭 {how}", "ref": more.get("work")})
                self.assertEqual(self.c.show(chat)["messages"][-1]["text"], text)

    def test_a_real_promise_is_not_settled_by_saying_it_was_none(self):
        chat, m, _ = self.insist("6시에 알려드릴게요.")
        before = self.rows()
        self.refused("약속으로 읽힙니다", self.settle, m, "not_a_promise")
        self.refused("근거가 필요합니다", self.settle, m, "done")
        self.refused("추적\\(W-\\)", self.settle, m, "tracked")
        self.refused("사유", self.settle, m, "not_a_promise", " ")
        self.refused("다시 하겠다는|나중에 하겠다는", self.settle, m, "done", said=m)
        self.refused("맡은 일이 있으면", self.settle, m, "not_a_promise", work=self.take()["id"])
        self.assertEqual(self.kinds("stalled"), ["words"])
        _, again, _ = self.insist("7시에 알려드릴게요.")
        self.refused("근거가 되지", self.settle, m, "done", said=again)
        chat, there = self.say("그래서?")
        self.c.reply("elm", chat, [there], "알려드렸어요. 결과는 셋이에요.", "answered")
        proof = self.c.show(chat)["messages"][-1]["id"]
        self.refused("그 뒤에 내가 한", self.settle, m, "done", said=there)  # the user's own words prove nothing
        self.assertTrue(self.settle(m, "done", said=proof)["changed"])
        self.assertTrue(self.settle(again, "not_a_promise", said=proof)["changed"])
        self.assertNotEqual(self.rows(), before)
        self.assertEqual([x[1:3] for x in self.log()], [("elm", "declared"), ("elm", "declared"), ("elm", "done"), ("elm", "not_a_promise")])

    def test_only_work_of_mine_that_goes_on_or_ended_since_counts(self):
        _, m, _ = self.insist("이따 알려드릴게요.")
        t, theirs = self.take()["id"], self.take(who="lark")["id"]
        late = self.take(hours=1)["id"]
        sent = self.c.give("elm", "아직 받지 않은 일")["task"]
        self.s.start_watch("lark", "남의 추적", "값", "바뀌면", 5, self.at(48))
        self.now += HOUR + 60
        for work, why in ((theirs, "내가 맡은"), (late, "지금 내가 맡고"), (sent, "지금 내가 맡고"), ("W-1", "지금 내가 맡고"), ("W-9", "지금 내가 맡고"), ("T-99", "없는"), ("X-1", "번호 형식"), ("(", "번호 형식"), ("M-1", "번호 형식")):
            with self.subTest(work):
                self.refused(why, self.settle, m, "tracked", work=work)
        self.refused("근거가 필요", self.settle, m, "done", work=t)  # not over yet
        self.s.done("elm", t, 1, "completed", "결과")
        self.c.act(t, 2, "accept")
        self.refused("지금 내가 맡고", self.settle, m, "tracked", work=t)
        self.assertTrue(self.settle(m, "done", work=t)["changed"])
        _, m, _ = self.insist("이따 또 알려드릴게요.")
        self.now += 60
        _, m, _ = self.insist("이따 하나 더 알려드릴게요.")
        self.refused("근거가 필요", self.settle, m, "done", work=t)  # it was over before this was said

    def test_nobody_else_sees_or_settles_them(self):
        _, m, _ = self.insist("6시에 알려드릴게요.")
        _, hers, _ = self.insist("7시에 알려드릴게요.", "lark")
        _, mine = self.say("비밀 이야기")
        got = self.c.warnings("elm")
        self.assertEqual((got["total"], [w["message"] for w in got["warnings"]]), (1, [m]))
        self.assertEqual(set(got["warnings"][0]), {"message", "chat", "at", "text", "sounds_like", "seen", "said_nothing_left"})
        self.assertFalse([x for x in ("어때", "비밀", "7시", "lark") if x in str(got)])
        before = self.rows()
        said = set()
        for who, ident in (("lark", m), ("elm", hers), ("elm", mine), ("elm", 999), ("elm", 0)):
            with self.assertRaises(Refused) as e:
                self.c.settle_warning(who, ident, mine, "not_a_promise", "x")
            said.add(str(e.exception))
        self.assertEqual((len(said), self.rows()), (1, before))  # it cannot even be told which of them exist

    def test_a_conversation_given_away_takes_its_warnings_along(self):
        chat = self.c.start("elm", "일", title="곁")["id"]
        _, m, _ = self.insist("6시에 알려드릴게요.", chat=chat)
        seen = self.one(m)["seen"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(chat[2:]),))
        self.assertEqual([self.c.warnings(w)["total"] for w in ("elm", "lark")], [0, 0])
        self.refused("내 말에 붙은", self.c.settle_warning, "elm", m, seen, "not_a_promise", "x")
        self.assertEqual(self.kinds("stalled"), ["words"])  # the user still sees it

    def test_what_changed_meanwhile_is_read_first_and_the_same_call_counts_once(self):
        chat, m, _ = self.insist("그 부분은 정리하겠습니다.")
        w = self.one(m)
        _, new = self.say("정말 했어?")
        self.refused("그 사이 사용자가", self.settle, m, "not_a_promise", seen=w["seen"])
        self.assertEqual([x["id"] for x in self.c.read(chat)["waiting"]], [new])
        self.settle(m, "not_a_promise", "의견")
        self.assertEqual([x["id"] for x in self.c.read(chat)["waiting"]], [new])  # it still waits
        before = self.rows()
        self.assertFalse(self.settle(m, "not_a_promise", "의견", seen=w["seen"])["changed"])
        self.refused("이미 정리된", self.settle, m, "not_a_promise", "다른 까닭", seen=w["seen"])
        self.assertEqual(self.rows(), before)
        self.c.flag(m)
        self.refused("되돌린 말", self.settle, m, "not_a_promise", "의견")
        self.assertTrue(self.settle(m, "tracked", work=self.take()["id"])["changed"])
        _, m, _ = self.insist("이 부분도 정리하겠습니다.")
        seen = self.one(m)["seen"]
        self.c.dismiss(m)
        self.refused("이미 정리된", self.settle, m, "not_a_promise", seen=seen)
        self.refused("다시 표시할 수 없는", self.c.flag, m)
        _, m, _ = self.insist("저 부분도 정리하겠습니다.")
        seen = self.one(m)["seen"]
        task = self.c.give_message(m)["task"]
        self.refused("이미 정리된", self.settle, m, "tracked", work=task, seen=seen)
        self.assertEqual([x[1:3] for x in self.log()][-4:], [("elm", "declared"), ("user", "dismissed"), ("elm", "declared"), ("user", "taken")])
        with closing(self.s._connect()) as db:
            for sql in ("DELETE FROM loose_log", "UPDATE loose_log SET reason='x'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_a_put_away_branch_stays_away_and_nobody_is_woken(self):
        chat = self.c.start("elm", "일", title="곁")["id"]
        self.c.reply("elm", chat, [self.c.read(chat)["waiting"][0]["id"]], "네", "noted")
        _, m, _ = self.insist("그 부분은 정리하겠습니다.", chat=chat)
        self.c.change("user", chat, archived=True, anyway=True)
        news = Hooks(self.s, "https://x.example")._news("elm")
        self.settle(m, "not_a_promise")
        row = next(c for c in self.c.state()["chats"] if c["id"] == chat)
        self.assertEqual((row["archived"], Hooks(self.s, "https://x.example")._news("elm")), (True, news))

    DONE = "이 갈래의 작업은 검수 수락까지 끝났고 남은 일이 없으니 보관할게."

    def side(self, text=DONE, who="elm"):
        """A branch where nothing waits, with such words in it."""
        chat = self.c.start(who, "일", title="곁")["id"]
        self.c.reply(who, chat, [self.c.read(chat)["waiting"][0]["id"]], "네", "noted")
        _, m, _ = self.insist(text, who, chat)
        return chat, m

    def test_which_words_only_put_their_own_conversation_away(self):
        for text in (self.DONE, "보관할게요.", "이제 이 갈래를 보관하겠습니다.", "작업이 끝났으니 이 대화는 보관해 둘게요!", "수락하셨네요. 남은 일이 없으니 보관할게", "H-6 갈래는 다 끝났으니 보관할게요."):
            self.assertTrue(puts_away(text, "H-6"), text)
        for text in ("", "이 갈래는 끝났어요.", "결과를 정리하고 보관할게요.", "결과를 정리해서 보관할게요.", "확인한 뒤 보관할게요.", "확인 후 보관할게요.", "끝나면 보관할게요.", "내일 보관할게요.", "6시에 보관할게요.", "알려드리고 보관할게요.",
                     "보관할게요. 결과는 확인하겠습니다.", "보관하고 결과를 확인하겠습니다.", "보관할게요. 결과는 내일 드려요.", "결과는 따로 알려드리기로 했고 다 끝났으니 보관할게요.", "하위 갈래를 보관할게요.", "하위 갈래의 일은 끝났으니 보관할게요.", "여행 갈래를 보관할게요.",
                     "이 갈래들을 보관할게요.", "이 갈래도 보관할게요.", "H-7이 끝났으니 보관할게요.", "‘여행’ 보관할게요.", "이 파일을 보관할게요.", "자료 보관할게요.", "보관하지 않을게요.", "남은 건 하나밖에 없으니 보관할게요.", "검수가 아직 안 끝났고 보관할게요.",
                     "정리할게요.", "이 갈래를 닫을게요.", "작업은 남았고 이 갈래는 보관할게요.", "동의하시면 보관할게요.", "보관할게요. " + "가" * 1000, "끝났고 " * 300 + "보관할게요"):
            self.assertFalse(puts_away(text, "H-6"), text)

    def test_putting_the_branch_away_settles_only_the_words_that_said_so(self):
        """A task that was over before the words is no evidence for them, but the branch that was put away after them is."""
        for by, more in (("elm", {}), ("user", {"anyway": True})):
            with self.subTest(by=by):
                chat, m = self.side()
                self.now += 60
                self.refused(f"work에 {chat}을", self.settle, m, "done")
                self.refused("보관되어 있지 않습니다", self.settle, m, "done", work=chat)
                if by == "elm":
                    self.refused("사용자만", self.c.change, by, chat, archived=True)
                    self.historical_assistant_archive(chat)
                else:
                    self.c.change(by, chat, archived=True, **more)
                self.assertEqual(self.kinds("stalled"), ["words"])  # being away alone settles nothing
                for how in ("tracked", "not_a_promise"):
                    with self.assertRaises(Refused):
                        self.settle(m, how, work=chat)
                self.refused("바로 그 갈래", self.settle, m, "done", work="H-1")
                before, seen, news = self.rest(), self.one(m)["seen"], Hooks(self.s, "https://x.example")._news("elm")
                self.assertEqual(self.settle(m, "done", "보관함", work=chat.lower()), {"message": m, "chat": chat, "how": "done", "changed": True})
                self.assertEqual((self.kinds("stalled"), self.rest(), Hooks(self.s, "https://x.example")._news("elm")), ([], before, news))
                self.assertFalse(self.settle(m, "done", "보관함", work=chat, seen=seen)["changed"])
                self.assertEqual(self.log()[-1], (m, "elm", "done", "보관함", chat))
                self.assertEqual(next(x for x in self.c.show(chat)["messages"] if x["id"] == m)["settled"]["ref"], chat)

    def test_other_words_are_not_covered_by_a_branch_that_is_away(self):
        for text in ("6시에 알려드릴게요.", "결과를 정리하고 보관할게요.", "그 부분은 정리하겠습니다."):
            chat, m = self.side(text)
            self.now += 60
            self.c.change("user", chat, archived=True, anyway=True)
            before = self.rows()
            self.refused("바로 그 갈래", self.settle, m, "done", work=chat)
            self.assertEqual(self.rows(), before)
        chat, m = self.side()
        self.historical_assistant_archive(chat)
        _, there, _ = self.insist(self.DONE)  # the same words elsewhere
        self.refused("바로 그 갈래", self.settle, there, "done", work=chat)
        self.refused("보관되어 있지 않습니다", self.settle, there, "done", work="H-1")

    def test_only_a_branch_that_is_away_since_the_words_counts(self):
        chat, m = self.side()
        self.historical_assistant_archive(chat)
        seen = self.one(m)["seen"]
        self.c.change("user", chat, archived=False)
        self.refused("보관되어 있지 않습니다", self.settle, m, "done", work=chat)
        self.c.say(chat, "하나 더")
        self.refused("그 사이 사용자가", self.settle, m, "done", work=chat, seen=seen)
        waiting = [x["id"] for x in self.c.read(chat)["waiting"]]
        self.c.change("user", chat, archived=True, anyway=True, unanswered=waiting)
        self.refused("답하지 않은 말", self.settle, m, "done", work=chat)
        self.c.change("user", chat, archived=False)
        self.c.reply("elm", chat, waiting, "맡을게요", "taking", "새 일", "끝", self.at((self.now - self.at(0).timestamp()) / HOUR + 2))
        self.c.change("user", chat, archived=True, anyway=True)
        self.refused("끝나지 않은 작업", self.settle, m, "done", work=chat)
        chat, m = self.side()
        self.historical_assistant_archive(chat)
        with closing(self.s._connect()) as db:  # as if it had been away before the words
            db.execute("UPDATE chats SET archived_at=archived_at-1 WHERE id=?", (int(chat[2:]),))
        self.refused("보관되어 있지 않습니다", self.settle, m, "done", work=chat)

    def test_the_user_who_puts_it_back_is_not_answered_with_the_same_evidence(self):
        chat, m = self.side()
        self.historical_assistant_archive(chat)
        self.now += 60
        self.settle(m, "done", work=chat)
        self.c.flag(m)
        self.refused("되돌린 말", self.settle, m, "done", work=chat)
        self.c.change("user", chat, archived=False)
        self.now += 60
        self.c.change("user", chat, archived=True, anyway=True)
        self.assertTrue(self.settle(m, "done", work=chat)["changed"])
        self.assertEqual([x[2] for x in self.log() if x[0] == m][-3:], ["done", "again", "done"])

    def test_nobody_else_settles_it_by_the_branch(self):
        chat, m = self.side()
        self.historical_assistant_archive(chat)
        seen, before = self.one(m)["seen"], self.rows()
        self.refused("내 말에 붙은", self.c.settle_warning, "lark", m, seen, "done", "x", chat)
        self.assertEqual(self.rows(), before)

    def test_many_come_a_page_at_a_time(self):
        all_ = [self.insist(f"{n}시에 알려드릴게요. " + "가" * 700)[1] for n in range(1, 14)]
        first = self.c.warnings("elm")
        rest = self.c.warnings("elm", first["before"])
        self.assertEqual((first["total"], [w["message"] for w in first["warnings"] + rest["warnings"]], "before" in rest), (13, all_[::-1], False))
        self.assertEqual((len(first["warnings"][0]["text"]), first["warnings"][0]["cut"]), (600, True))

    def test_a_notice_about_a_watch_of_mine_that_goes_on_is_recorded_work(self):
        self.s.start_watch("elm", "값 추적", "값", "바뀌면", 5, self.at(48))
        self.assertNotIn("flagged", self.c.contact("elm", "notice", "하나", "바뀌면 알려드릴게요", ref="W-1"))
        self.s.start_watch("lark", "남의 추적", "다른 값", "바뀌면", 5, self.at(48))
        self.assertIn("flagged", self.c.contact("elm", "notice", "둘", "바뀌면 알려드릴게요", ref="W-2"))
        self.assertEqual(self.c.warnings("elm")["warnings"][0]["ref"], "W-2")

    def test_a_file_from_before_keeps_its_warnings(self):
        _, m, _ = self.insist("6시에 알려드릴게요.")
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE loose_log")
        Chats(self.s), Chats(self.s)
        self.assertEqual((self.kinds("stalled"), self.log(), "said_nothing_left" in self.one(m)), (["words"], [], False))
        self.settle(m, "tracked", work=self.take()["id"])
        self.assertEqual(self.kinds("stalled"), [])


class ChildEvidence(ChatCase):
    title = "청록 도면"
    promise = "‘청록 도면’ 갈래에서 결과를 알려드릴게요."
    final = "청록 도면 검토를 완료했습니다."

    def make(self, text=None, user_anchor=False):
        source, user = self.say("청록 도면을 검토해 줘")
        self.c.reply("elm", source, [user], text or self.promise, "answered", nothing_left=True)
        w = self.c.warnings("elm")["warnings"][0]
        child = self.c.open("elm", self.title, message=user if user_anchor else w["message"])["id"]
        return w, child

    def result(self, child, text=None, who="elm", kind="notice"):
        self.c.contact(who, kind, child + " 결과", text or self.final, chat=child, repeat_reason="새 근거")
        return self.c.show(child)["messages"][-1]["id"]

    def settle(self, w, said, how="done"):
        return self.c.settle_warning("elm", w["message"], w["seen"], how, "갈래에서 전달", said=said)

    def reject(self, w, said, how="done"):
        before = self.rows()
        with self.assertRaises(Refused):
            self.settle(w, said, how)
        self.assertEqual(before, self.rows())

    def test_archived_no_wake_audit_restore_retry(self):
        w, child = self.make()
        said = self.result(child)
        self.historical_assistant_archive(child)
        news = Hooks(self.s, "https://x.example")._news("elm")
        row = lambda: next(c for c in self.c.state()["chats"] if c["id"] == child)
        before = row()
        self.assertTrue(before["archived"])
        out = self.settle(w, said)
        self.assertEqual((out["chat"], out["message"], out["result_chat"], out["said"]), (w["chat"], w["message"], child, said))
        self.assertTrue(out["changed"])
        self.assertEqual(self.settle(w, said), out | {"changed": False})
        proof = self.c.show(w["chat"])["messages"][-1]["settled"]
        self.assertEqual((proof["result_chat"], proof["ref"]), (child, str(said)))
        self.assertEqual(self.c.show(child, said)["messages"][-1]["text"], self.final)
        self.assertEqual((row(), Hooks(self.s, "https://x.example")._news("elm")), (before, news))
        self.c.flag(w["message"])
        self.assertTrue(self.c.warnings("elm")["warnings"][0]["user_put_it_back"])
        self.reject(w, said)

    def test_immediate_user_and_real_reply(self):
        w, child = self.make(user_anchor=True)
        _, m = self.say("결론은?", chat=child)
        self.c.reply("elm", child, [m], "청록 도면 결과는 정상입니다.", "answered")
        self.assertTrue(self.settle(w, self.c.show(child)["messages"][-1]["id"])["changed"])

    def test_unrelated_or_old_anchor(self):
        source, a = self.say("청록 도면 얘기")
        self.c.reply("elm", source, [a], "네", "answered")
        w, child = self.make()
        other = self.c.open("elm", self.title, message=a)["id"]
        self.reject(w, self.result(other))
        self.reject(w, self.result(child))  # same name, ambiguous
        self.reject(w, self.result(self.c.open("elm", "독립")["id"]))
        self.reject(w, self.result(self.home["lark"], who="lark"))

    def test_exact_id_and_sibling(self):
        source, a = self.say("청록 도면 확인")
        child, sibling = [self.c.open("elm", self.title, message=a)["id"] for _ in range(2)]
        old = self.result(child)
        self.c.reply("elm", source, [a], f"청록 도면 결과를 {child}에서 알려드릴게요.", "answered", nothing_left=True)
        w = self.c.warnings("elm")["warnings"][0]
        self.reject(w, old)
        self.reject(w, self.result(sibling))
        self.assertTrue(self.settle(w, self.result(child, self.final + " 끝."))["changed"])

    def test_wrong_source(self):
        w, child = self.make("청록 도면 결과를 여기서 알려드릴게요.")
        self.reject(w, self.result(child))

    def test_moved_in_from_elsewhere(self):
        source = self.c.open("elm", "원래 대화")["id"]
        _, anchor = self.say("청록 도면", chat=source)
        child = self.c.open("elm", self.title, message=anchor)["id"]
        _, user = self.say("도면")
        self.c.reply("elm", "H-1", [user], self.promise, "answered", nothing_left=True)
        w = self.c.warnings("elm")["warnings"][0]
        self.c.move(child, "H-1", source, 0)
        self.reject(w, self.result(child))

    def test_not_a_result(self):
        w, child = self.make()
        for text in ("다른 도면 작업 완료", "청록 도면 말고 다른 도면 완료", "청록 도면 확인 중", "청록 도면 확인했나요?", "청록 도면 검토 미완료",
                     "청록 도면 확인했습니다. 내일 알려드릴게요.", "청록 도면 완료 예정", "청록 도면은 아직 완료하지 못했습니다.",
                     "청록 도면 결과는 보류입니다.", "청록 도면은 실패했습니다.", "청록 도면 검토를 완료했습니다. 추가 확인 필요"):
            with self.subTest(text=text):
                self.reject(w, self.result(child, text))
        self.reject(w, self.result(child, kind="question"))

    def test_unanswered_old_and_wrong_mode(self):
        w, child = self.make()
        proof = self.result(child)
        self.reject(w, proof, "not_a_promise")
        self.reject(w, proof, "tracked")
        _, m = self.say("다시?", chat=child)
        self.reject(w, proof)
        self.reject(w, self.result(child, "청록 도면 검토 완료"))
        self.c.reply("elm", child, [m], "다시 알아볼까요?", "answered")
        self.reject(w, proof)

    def test_move_even_back_and_stale_source(self):
        w, child = self.make()
        proof = self.result(child)
        other = self.c.open("elm", "이동")["id"]
        self.c.move(child, other, w["chat"], 0)
        self.reject(w, proof)
        self.c.move_back(child, 1)
        self.reject(w, proof)
        self.say("잠시만")
        self.refused("그 사이", self.settle, w, proof)

    def test_concurrent_and_restore(self):
        w, child = self.make()
        proof = self.result(child)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            calls = list(pool.map(lambda _: self.settle(w, proof)["changed"], range(2)))
        self.assertCountEqual(calls, [False, True])
        self.c.flag(w["message"])
        self.reject(w, proof)


class Stuck(ChatCase):
    def test_a_broken_promise_shows_and_a_nudge_hands_it_over_again(self):
        task = self.take(hours=2)
        self.assertEqual(self.c.state()["moving"][0]["view"], "doing")
        self.now += 2 * HOUR + 60
        s = self.c.state()
        self.assertEqual((s["moving"], s["stalled"][0]["task"]["stalled"]), ([], "다음 확인 시각이 지남"))
        self.c.act(task["id"], 1, "nudge")
        t = self.c.state()["moving"][0]
        self.assertEqual((t["view"], t["turn"], t["worker"]), ("sent", 2, "elm"))
        self.now += HOUR + 60  # and nobody takes it
        self.assertEqual(self.c.state()["stalled"][0]["task"]["stalled"], "아직 받지 않음")
        with self.assertRaises(Refused):  # a second tap on an old screen changes nothing
            self.c.act(task["id"], 1, "nudge")

    def test_done_elsewhere_can_be_closed_by_the_user(self):
        task = self.take(hours=1)
        self.now += 2 * HOUR
        self.c.act(task["id"], 1, "finish")
        s = self.c.state()
        self.assertEqual((s["stalled"], s["mine"], s["done"][0]["view"]), ([], [], "done"))
        self.assertIn("직접", s["done"][0]["summary"])
        with self.assertRaises(Refused):
            self.c.act(task["id"], 1, "finish")
        self.assertEqual(self.c.read(self.home["elm"])["waiting"], [])  # nothing left for the assistant to answer

    def test_taking_says_how_to_finish(self):
        chat, m = self.say("알려줘")
        out = self.c.reply("elm", chat, [m], "네", "taking", "알림", "알림", self.at(2))
        self.assertIn(out["task"]["id"] + "을 done", out["next"])

    def test_putting_it_off_is_counted(self):
        task = self.take(hours=2)
        for n in (3, 4):
            self.s.note("elm", task["id"], "조금 더 걸립니다", next_check=self.at(n))
        self.assertEqual(self.c.state()["moving"][0]["postponed"], 2)

    def test_a_message_nobody_answers_shows_after_an_hour(self):
        chat, m = self.say("택배 왔어?")
        self.assertEqual(self.c.state()["stalled"], [])
        self.now += HOUR + 1
        self.assertEqual(self.kinds("stalled"), ["silence"])
        self.c.dismiss(m)
        self.assertEqual(self.c.state()["stalled"], [])

    def test_a_revoked_assistant_leaves_its_work_stuck_and_it_can_move(self):
        task = self.take()
        self.names.discard("elm")
        self.assertEqual(self.c.state()["stalled"][0]["task"]["stalled"], "맡은 비서의 등록이 해제됨")
        self.c.act(task["id"], 1, "move", to="lark")
        t = self.c.state()["moving"][0]
        self.assertEqual((t["worker"], t["view"]), ("lark", "sent"))
        self.assertEqual(self.c.say_on_task(task["id"], "이어서 부탁해")["chat"], self.c.waiting("lark")[0]["chat"])

    def test_the_users_own_turn_is_never_stuck(self):
        task = self.take()
        self.s.done("elm", task["id"], 1, "completed", "표 세 개", [])
        self.now += 72 * HOUR
        s = self.c.state()
        self.assertEqual((s["stalled"], s["mine"][0]["task"]["view"]), ([], "review"))


class Turns(ChatCase):
    def test_only_the_user_finishes_what_the_user_asked_for(self):
        task = self.take()
        self.s.done("elm", task["id"], 1, "completed", "표 세 개를 채웠습니다", ["https://example.com/r"])
        item = self.c.state()["mine"][0]
        self.assertEqual((item["kind"], item["task"]["evidence"]), ("result", ["https://example.com/r"]))
        for who in ("elm", "lark"):
            with self.assertRaises(Refused):
                self.s.done(who, task["id"], 2, "accepted", "좋음")
        self.c.act(task["id"], 2, "return", "합계도 넣어 줘")
        self.assertEqual(self.s.inbox("elm")["to_receive"][0]["summary"], "합계도 넣어 줘")
        self.s.done("elm", task["id"], 3, "completed", "합계를 넣었습니다")
        self.c.act(task["id"], 4, "accept")
        s = self.c.state()
        self.assertEqual((s["mine"], s["done"][0]["summary"]), ([], "합계를 넣었습니다"))

    def test_a_failure_comes_to_the_user(self):
        task = self.take()
        self.s.done("elm", task["id"], 1, "not_completed", "파일을 열 수 없음")
        self.assertEqual(self.c.state()["mine"][0]["task"]["view"], "failed")
        self.c.act(task["id"], 2, "stop")
        self.assertEqual(self.c.state()["done"][0]["view"], "cancelled")

    def test_a_question_is_mine_until_answered_and_the_answer_must_be_handled(self):
        sent = self.c.contact("elm", "question", "택배 받을 사람", "내일 집에 계세요?")
        self.assertTrue(sent["proceed"])
        self.c.seen(self.home["elm"], 1 << 40)  # reading it does not make it go away
        self.assertEqual(self.kinds("mine"), ["question"])
        self.assertFalse(self.c.contact("lark", "question", "택배 받을 사람", "내일 집에 계세요?")["proceed"])
        self.assertEqual(self.c.show(self.home["lark"])["messages"], [])  # not asked twice
        self.c.answer(sent["contact"], "응, 오전엔 있어")
        self.assertEqual((self.kinds("mine"), self.s.get(sent["contact"])["answer"]), ([], "응, 오전엔 있어"))
        self.assertEqual(self.c.read(self.home["elm"])["waiting"][0]["contact"], sent["contact"])

    def test_a_decision_blocks_accepting_until_made(self):
        task = self.take()
        self.c.propose("elm", task["id"], "알림 기준", ["두 번", "세 번"], "세 번", "잦으면 번거로움")
        self.assertEqual(self.kinds("mine"), ["decision"])
        self.s.done("elm", task["id"], 1, "completed", "정리함")
        self.assertEqual([len(i["decisions"]) for i in self.c.state()["mine"]], [1])  # one card, not two
        with self.assertRaisesRegex(Refused, "먼저 정해"):
            self.c.act(task["id"], 2, "accept")
        self.c.decide("D-1", "세 번")
        self.c.act(task["id"], 2, "accept")
        self.assertEqual(self.c.about(task["id"])["decisions"][0]["choice"], "세 번")

    def test_stopping_tells_the_assistant(self):
        task = self.take()
        self.c.act(task["id"], 1, "stop")
        self.assertEqual([("그만해도 돼" in m["text"], m["task"]) for m in self.c.read(self.home["elm"])["waiting"]], [(True, task["id"])])

    def test_the_name_of_the_user_cannot_be_retired(self):
        with self.assertRaises(Refused):
            self.s.succeed("elm", USER, "lark", "넘겨")


class Apart(ChatCase):
    def test_conversations_do_not_leak_into_each_other(self):
        side = self.c.open("elm", "여행")["id"]
        _, m = self.say("CANARY-SIDE", chat=side)
        self.c.give_message(m)
        self.say("안녕")
        self.say("CANARY-MOBILE", "lark")
        self.assertNotIn("CANARY", json.dumps(self.c.read(self.home["elm"]), ensure_ascii=False))
        self.assertNotIn("CANARY", json.dumps(self.c.waiting("elm"), ensure_ascii=False))
        self.assertEqual(len(self.c.waiting("elm")), 1)

    def test_only_the_assistant_of_a_conversation_answers_in_it(self):
        chat, m = self.say("안녕")
        with self.assertRaises(Refused):
            self.c.reply("lark", chat, [m], "안녕하세요", "answered")
        with self.assertRaises(Refused):
            self.c.contact("lark", "notice", "인사", "안녕하세요", chat=chat)

    def test_the_base_conversation_stays_and_others_can_be_put_away(self):
        for change in ({"title": "새 이름"}, {"archived": True}):
            with self.assertRaises(Refused):
                self.c.change(USER, self.home["elm"], **change)
        side = self.c.open("elm", "여행")["id"]
        chat, m = self.say("바다 어때?", chat=side)
        with self.assertRaises(Refused):  # nothing unanswered disappears into the archive
            self.c.change(USER, side, archived=True)
        self.c.reply("elm", side, [m], "좋아요", "answered")
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        self.c.change(USER, side, archived=True)
        with self.assertRaises(Refused):
            self.c.say(side, "또")

    def test_reading_is_the_users_and_handling_is_the_assistants(self):
        chat, m = self.say("안녕")
        self.c.seen(chat, m)
        self.assertEqual(len(self.c.read(chat)["waiting"]), 1)


class Signals(ChatCase):
    def test_a_message_moves_the_number_once_and_a_nudge_moves_it_again(self):
        hooks = Hooks(self.s, "https://x.example")
        key = hooks.link("elm").rsplit("/", 1)[1]
        self.assertEqual(hooks.number(key), 0)
        task = self.take()
        self.assertEqual(hooks.number(key), 0)  # already taken
        self.say("하나 더")
        self.assertEqual((hooks.number(key), hooks.number(key)), (1, 1))
        self.now += 3 * HOUR
        self.c.act(task["id"], 1, "nudge")
        self.assertEqual(hooks.number(key), 2)

    def test_a_promised_time_that_came_moves_it_once_until_put_off(self):
        hooks = Hooks(self.s, "https://x.example")
        key, task = hooks.link("elm").rsplit("/", 1)[1], self.take(hours=2)
        self.now += 2 * HOUR - 60
        self.assertEqual(hooks.number(key), 0)
        self.now += 120
        self.assertEqual((hooks.number(key), hooks.number(key)), (1, 1))
        self.assertEqual([n["reason"] for n in hooks._news("elm")], ["due"])
        self.s.note("elm", task["id"], "조금 더", next_check=self.at(4))
        self.assertEqual(hooks.number(key), 1)
        self.now += 2 * HOUR
        self.assertEqual(hooks.number(key), 2)
        self.s.done("elm", task["id"], 1, "completed", "끝")
        self.assertEqual(hooks._news("elm"), [])

    def test_a_chat_can_share_an_old_file(self):
        Chats(self.s), Hooks(self.s, "https://x.example")
        self.assertEqual(len(self.c.state()["chats"]), 3)


class Shown(ChatCase):
    def test_the_last_words_and_the_task_of_a_question_are_shown(self):
        task = self.take(hours=2)
        self.s.note("elm", task["id"], "곧 시작하겠습니다")
        self.c.contact("elm", "question", "표 형식", "세로로 할까요?", task["id"])
        self.now += 3 * HOUR
        s = self.c.state()
        self.assertEqual((s["stalled"][0]["task"]["last_note"], s["mine"][0]["title"]), ("곧 시작하겠습니다", "보고서 정리"))
        self.assertEqual(sorted(self.home.values()), ["H-1", "H-2", "H-3"])


class PutDownForTheUser(ChatCase):
    """Work the user asked for, put down by the assistant with create_task and the user's words."""

    def register(self, messages, me="elm", title="오타 점검", **more):
        return self.c.register(me, messages, title, more.pop("goal", "보고서 오타를 고침"), "오타가 없음", more.pop("worker", me), next_check=more.pop("check", self.at(3)), **more)

    def test_the_user_asked_and_the_user_accepts(self):
        chat, m = self.say("이 세 가지 등록해 줘")
        made = [self.register([m], title=t)["task"] for t in ("하나", "둘", "셋")]
        self.assertEqual({(t["requester"], t["worker"], t["review"], t["acked"]) for t in made}, {(USER, "elm", True, True)})
        self.assertEqual(self.s.get(made[0]["id"])["history"][0]["actor"], "elm")  # who put it down is not hidden
        about = self.c.about(made[0]["id"])
        self.assertEqual((about["registered_by"], [(a["id"], a["chat"]) for a in about["asked"]]), ("elm", [(m, chat)]))
        self.assertEqual(len(self.c.read(chat)["waiting"]), 1)  # the words still want an answer
        self.c.reply("elm", chat, [m], "세 가지를 등록했고 3시까지 알려드릴게요.", "answered", task=made[0]["id"])
        self.assertEqual(self.c.show(chat)["messages"][0]["noted"], [t["id"] for t in made])
        self.assertEqual(self.s.done("elm", made[0]["id"], 1, "completed", "끝")["task"]["holder"], USER)
        self.assertEqual(self.kinds("mine"), ["result"])
        with self.assertRaises(Refused):
            self.s.done("elm", made[0]["id"], 2, "accepted", "내가 수락")

    def test_only_the_users_words_in_my_own_conversation_count(self):
        chat, m = self.say("등록해 줘")
        self.c.reply("elm", chat, [m], "네.", "answered")
        mine = self.c.show(chat)["messages"][-1]["id"]
        _, other = self.say("이건 나래에게", "lark")
        for messages in ([other], [mine], [m, other], [999], [], list(range(1, 30))):
            with self.assertRaises(Refused, msg=messages):
                self.register(messages)
        with self.assertRaisesRegex(Refused, "자신에게만"):
            self.register([m], worker="lark")
        with self.assertRaisesRegex(Refused, "next_check"):
            self.register([m], check=None)
        self.assertEqual(self.c.state()["moving"], [])

    def test_saying_it_again_makes_nothing_new(self):
        chat, m = self.say("오타 봐 줘")
        first = self.register([m])
        for again in (self.register([m]), self.register([m], goal="다르게 적은 목적")):
            self.assertEqual((again["created"], again["task"]["id"]), (False, first["task"]["id"]))
        with self.assertRaisesRegex(Refused, "이미 T-"):
            self.c.reply("elm", chat, [m], "맡을게요.", "taking", "오타 점검", "끝", self.at(3))
        made = []
        threads = [threading.Thread(target=lambda: made.append(self.register([m], title="동시에")["created"])) for _ in range(8)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(sorted(made), [False] * 7 + [True])
        taken = self.take("표 정리")
        self.assertFalse(self.c.register("elm", [self.c.about(taken["id"])["asked"][0]["id"]], taken["title"], "g", "d", "elm", next_check=self.at(3))["created"])

    def test_reviewing_oneself_is_refused_and_plain_own_work_is_not(self):
        with self.assertRaisesRegex(Refused, "user_messages"):
            self.s.create_task("elm", "t", "g", "d", "elm", True)
        self.assertEqual(self.s.create_task("elm", "t", "g", "d", "elm", next_check=self.at(1))["task"]["requester"], "elm")


class Adopting(ChatCase):
    def own(self, title="스스로", who="elm"):
        ref = self.s.create_task(who, title, "g", "d", who, next_check=self.at(3))["task"]["id"]
        with closing(self.s._connect()) as db:  # as the tasks made before reviewing oneself was refused
            db.execute("UPDATE tasks SET review=1 WHERE id=?", (int(ref[2:]),))
        return ref

    def raw(self, ref):
        with closing(self.s._connect()) as db:
            return dict(db.execute("SELECT * FROM tasks WHERE id=?", (int(ref[2:]),)).fetchone())

    def test_only_requester_and_review_change(self):
        ref, hooks = self.own(), Hooks(self.s, "https://x.example")
        self.assertEqual([t["id"] for t in self.c.state()["own"]], [ref])
        before, history, news = self.raw(ref), self.s.get(ref)["history"], len(hooks._news("elm"))
        self.assertEqual(self.c.adopt([{"id": ref, "turn": 1}]), {"adopted": [ref], "left": []})
        self.assertEqual(self.raw(ref), before | {"requester": USER, "review": 1})
        self.assertEqual(self.s.get(ref)["history"][:-1], history)
        self.assertEqual(len(hooks._news("elm")), news)  # nothing to wake the assistant for
        state = self.c.state()
        self.assertEqual((state["own"], [t["id"] for t in state["moving"]]), ([], [ref]))
        self.assertEqual(self.s.done("elm", ref, 1, "completed", "끝")["task"]["holder"], USER)

    def test_everything_else_is_left_alone(self):
        closed, moved, good = self.own("닫힘"), self.own("넘김"), self.own("그대로")
        self.s.done("elm", closed, 1, "completed", "끝")
        self.s.reassign("elm", moved, "lark", "바쁨", "아직")
        between = self.task("elm", True)["id"]
        self.s.start_watch("elm", "가격", "가격", "내려가면", 10, self.at(1), review=True)
        self.now += 2 * HOUR
        self.s.settle()
        watch = next(t["id"] for t in self.s.inbox("elm")["to_receive"] if t["requester"] == "elm")
        users = self.take()["id"]
        out = self.c.adopt([{"id": r, "turn": n} for r, n in ((closed, 1), (moved, 2), (between, 1), (watch, 1), (users, 1), (good, 9))])
        self.assertEqual((out["adopted"], len(out["left"])), ([], 6))
        self.assertEqual(self.c.adopt([{"id": good, "turn": 1}, {"id": good, "turn": 1}])["adopted"], [good])
        self.assertEqual(self.c.adopt([{"id": good, "turn": 1}])["left"], [good])

    def test_racing_with_done_never_loses_the_result(self):
        for i in range(20):
            ref, out = self.own(f"경합 {i}"), []
            threads = [threading.Thread(target=lambda: out.append(self.c.adopt([{"id": ref, "turn": 1}])["adopted"])),
                       threading.Thread(target=lambda: self.s.done("elm", ref, 1, "completed", "끝"))]
            [t.start() for t in threads], [t.join() for t in threads]
            t = self.raw(ref)
            self.assertIn((out[0], t["requester"], t["state"], t["holder"]), (([ref], USER, "open", USER), ([], "elm", "closed", None)))


class WhereItIsTalkedAbout(ChatCase):
    def view(self, ref):
        t = self.c.task(ref)
        return t["chat"], t["origin"]

    def test_own_conversation_then_the_users_words_and_never_a_guess(self):
        taken = self.take()["id"]
        words = self.c.about(taken)["asked"][0]
        origin = {"chat": self.home["elm"], "message": words["id"]}
        self.assertEqual(self.view(taken), (self.home["elm"], origin))
        self.assertEqual(self.c.say_on_task(taken, "이 일은 어때?")["chat"], self.home["elm"])
        chat, m = self.say("하나 더 등록해 줘")
        put = self.c.register("elm", [m], "하나 더", "g", "d", "elm", next_check=self.at(3))["task"]["id"]
        self.assertEqual(self.view(put), (chat, {"chat": chat, "message": m}))
        alone = self.s.create_task("elm", "스스로", "g", "d", "elm", next_check=self.at(3))["task"]["id"]
        self.assertEqual(self.view(alone), (None, None))
        self.c.adopt([{"id": alone, "turn": 1}])
        self.assertEqual(self.view(alone), (None, None))  # taking it over invents no words
        self.assertEqual(self.c.say_on_task(alone, "어때?")["chat"], self.home["elm"])  # talked about from here on
        self.assertEqual(self.view(alone), (self.home["elm"], None))

    def test_old_words_are_still_reached(self):
        chat, first = self.say("아주 오래된 말")
        for i in range(310):
            self.c.say(chat, f"말 {i}")
        ids = lambda **more: [m["id"] for m in self.c.show(chat, **more)["messages"]]
        self.assertEqual((len(ids()), first in ids()), (300, False))
        self.assertEqual((ids(since=first)[0], len(ids(since=first))), (first, 311))
        self.assertEqual(ids(since=ids()[-1]), ids())


class ReadMarks(ChatCase):
    def marks(self, chat):
        return [m["read"] for m in self.c.show(chat)["messages"] if m["from"] == USER]

    def test_only_fetching_the_words_counts(self):
        chat, _ = self.say("하나")
        hooks = Hooks(self.s, "https://x.example")
        hooks.read_inbox("elm"), self.c.waiting("elm"), hooks._news("elm"), self.c.show(chat)
        self.refused("내 대화가 아닙니다", self.c.read, chat, me="lark")
        self.assertEqual(self.marks(chat), [False])
        self.c.read(chat, me="elm")
        self.c.say(chat, "둘")
        self.assertEqual(self.marks(chat), [True, False])

    def test_never_backwards_and_reading_is_not_answering(self):
        chat, m = self.say("하나")
        self.c.read(chat, me="elm")
        self.c.reply("elm", chat, [m], "네", "answered")
        self.c.say(chat, "둘")
        self.c.read(chat, me="elm")
        self.c.read(chat, m, me="elm")
        self.assertEqual(self.marks(chat), [True, True])
        self.now += 2 * HOUR
        self.assertEqual(self.kinds("stalled"), ["silence"])
        self.assertIn("message", [n["reason"] for n in Hooks(self.s, "https://x.example")._news("elm")])

    def test_other_conversations_and_a_new_worker_start_unread(self):
        base, _ = self.say("기본")
        chat = self.c.start("elm", "새 일")["id"]
        ref = self.c.give_message(self.c.read(chat)["waiting"][0]["id"])["task"]
        self.c.say_on_task(ref, "일 이야기")
        self.c.read(base, me="elm")
        self.assertEqual((self.marks(base), self.marks(chat)[-1]), ([True], False))
        self.c.read(chat, me="elm")
        self.assertTrue(self.marks(chat)[-1])
        self.c.act(ref, 1, "move", to="lark")
        self.c.say_on_task(ref, "이어서 부탁해")
        self.assertEqual(set(self.marks(chat)), {False})


class Threads(ChatCase):
    def row(self, ref):
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def texts(self, chat):
        return [m["text"] for m in self.c.show(chat)["messages"]]

    def test_a_task_stays_in_the_conversation_it_was_asked_for_in(self):
        base = self.home["elm"]
        task = self.take()["id"]
        told = self.c.contact("elm", "notice", "진행", "절반 했습니다", task)
        side = self.c.open("elm", "딴 얘기")["id"]
        self.c.contact("elm", "question", "표 형식", "세로로 할까요?", task, chat=side)  # naming another one does not take it there
        self.c.propose("elm", task, "순서", ["가", "나"], "", "둘 다 됨")
        self.c.decide("D-1", "가")
        self.assertEqual((told["chat"], self.c.task(task)["chat"], len(self.c.state()["chats"]), self.texts(side)), (base, base, 4, []))
        shown = self.c.show(base)
        self.assertEqual(([(d["id"], d["choice"], d["open"]) for d in shown["decisions"]], shown["own"], shown["tasks"][task]["to_answer"]), ([("D-1", "가", False)], [task], 1))
        self.assertEqual((self.row(base)["active"], self.row(base)["turns"]), (1, 1))

    def test_any_number_of_tasks_share_one_conversation(self):
        chat = self.c.start("elm", "여행 준비")["id"]
        m = self.c.read(chat)["waiting"][0]["id"]
        made = [self.c.register("elm", [m], t, "g", "d", "elm", next_check=self.at(3))["task"]["id"] for t in ("숙소", "표", "일정")]
        for t in made:
            self.c.propose("elm", t, f"{t} 고르기", ["가", "나"], "", "이유")
        self.s.done("elm", made[2], 1, "completed", "초안")
        shown = self.c.show(chat)
        self.assertEqual((shown["own"], [d["task"] for d in shown["decisions"]], [(r["task"], r["live"]) for r in shown["results"]]), (made, made, [(made[2], True)]))
        self.assertEqual({k: self.row(chat)[k] for k in ("active", "turns", "parent")}, {"active": 3, "turns": 3, "parent": self.home["elm"]})
        read = self.c.read(chat)["tasks"]
        self.assertEqual([(t["id"], [d["id"] for d in t["decisions"]]) for t in read], [(t, [f"D-{i}"]) for i, t in enumerate(made, 1)])
        self.assertEqual(len(self.c.state()["chats"]), 4)

    def test_work_between_assistants_needs_no_conversation(self):
        task = self.task("elm", False)["id"]
        self.assertEqual((self.c.task(task)["chat"], [c["active"] for c in self.c.state()["chats"]]), (None, [0, 0, 0]))
        worker = self.c.task(task)["worker"]
        self.assertEqual(self.c.contact(worker, "notice", "소식", "왔습니다", task)["chat"], self.home[worker])
        self.assertIsNone(self.c.task(task)["chat"])  # telling the user something does not make it the user's

    def test_the_first_message_waits_and_is_read_only_where_it_was_said(self):
        base, m = self.say("여행 얘기 하자")
        side = self.c.start("elm", "바다는 어때?\n산도 좋고", m)["id"]
        self.assertEqual({w["chat"]: w["messages"] for w in self.c.waiting("elm")}, {base: 1, side: 1})
        got = self.c.read(side, me="elm")
        self.assertEqual((got["started_from"]["id"], got["started_from"]["chat"], [w["text"] for w in got["waiting"]]), (m, base, ["바다는 어때?\n산도 좋고"]))
        self.assertEqual(self.c.read(base)["waiting"][0]["threads"], [side])
        self.assertEqual([x["read"] for x in self.c.show(base)["messages"]], [False])  # reading one is not reading the other
        self.c.reply("elm", side, [got["waiting"][0]["id"]], "좋아요", "answered")
        self.assertEqual((self.row(side)["unread"], self.row(base)["unread"], [w["chat"] for w in self.c.waiting("elm")]), (1, 0, [base]))
        self.c.seen(side, 1 << 40)
        self.assertEqual(self.row(side)["unread"], 0)
        with self.assertRaises(Refused):  # it cannot be answered from the other conversation
            self.c.reply("elm", side, [m], "네", "answered")
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE text='여행 얘기 하자'").fetchone()[0], 1)

    def test_an_assistant_starts_only_from_its_own_conversations(self):
        base, m = self.say("안녕")
        _, other = self.say("비밀 이야기", "lark")
        for message in (other, 999):
            with self.assertRaisesRegex(Refused, "내 대화에 있는"):
                self.c.open("elm", message=message)
            with self.assertRaises(Refused):
                self.c.start("elm", "이어서", message)
        with self.assertRaises(Refused):
            self.c.open("elm")
        with self.assertRaises(Refused):
            self.c.open("elm", "이름", self.take()["id"], m)
        self.assertEqual({k: self.c.open("elm", message=m)[k] for k in ("title", "parent")}, {"title": "새 갈래", "parent": base})

    def test_the_user_can_branch_before_saying_anything(self):
        base, m = self.say("노트북도 사야 해")
        self.refused("메시지", self.c.start, "elm")
        side, named = self.c.start("elm", message=m)["id"], self.c.start("elm", message=m, title="노트북 고르기")["id"]
        self.assertEqual([{k: self.row(c)[k] for k in ("title", "parent", "start", "last")} for c in (side, named)],
                         [{"title": t, "parent": base, "start": m, "last": None} for t in ("노트북도 사야 해", "노트북 고르기")])  # the anchor message is meaningful, so it is the provisional title
        self.assertEqual(self.c.waiting("elm"), [{"chat": base, "messages": 1, "since": self.c.waiting("elm")[0]["since"]}])  # still waited for where it was said, once
        self.refused("사용자가 정한", self.c.change, "elm", named, "딴 이름")

    def test_the_start_never_moves(self):
        _, m = self.say("하나")
        side = self.c.start("elm", "둘", m)["id"]
        with closing(self.s._connect()) as db:
            for value in (None, m + 1):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "never moves"):
                    db.execute("UPDATE chats SET anchor=? WHERE id=?", (value, int(side[2:])))

    def test_as_deep_as_one_likes_and_always_upwards(self):
        chat, m = self.say("0")
        for i in range(1, 61):  # side conversations, each growing into a task, one below the other
            if i % 2:
                chat = self.c.start("elm", str(i), m)["id"]
                m = self.c.read(chat)["waiting"][-1]["id"]
            else:
                task = self.c.reply("elm", chat, [m], "맡을게요", "taking", f"일 {i}", "끝", self.at(3))["task"]["id"]
                self.assertEqual(self.c.say_on_task(task, str(i))["chat"], chat)
                m = self.c.read(chat)["waiting"][-1]["id"]
        up = {c["id"]: c["parent"] for c in self.c.state()["chats"]}
        depth = 0
        while up[chat]:
            self.assertLess(int(up[chat][2:]), int(chat[2:]))
            chat, depth = up[chat], depth + 1
        self.assertEqual((chat, depth), (self.home["elm"], 30))

    def test_work_asked_for_about_a_task_is_below_it_and_other_work_is_not(self):
        first = self.take()["id"]
        chat = self.c.say_on_task(first, "이것도 해 줘")["chat"]
        for tagged, title in ((True, "이것도"), (False, "저것도")):
            m = self.c.read(chat)["waiting"][-1]["id"] if tagged else self.say("저것도")[1]
            made = self.c.reply("elm", chat, [m], "맡을게요", "taking", title, "끝", self.at(3))["task"]
            self.assertEqual((made.get("parent"), self.c.task(made["id"])["chat"]), (first if tagged else None, chat))

    def test_what_the_user_says_about_one_of_them_names_it(self):
        one, two = self.take()["id"], self.take("하나 더")["id"]
        base, other = self.home["elm"], self.c.open("elm", "딴 얘기")["id"]
        self.c.say(base, "그건 언제 돼?", two)
        self.assertEqual(self.c.read(base)["waiting"][0]["task"], two)
        self.refused("다른 대화", self.c.say, other, "언제?", one)
        self.c.say(base, "참, 비 와?")
        self.assertNotIn("task", self.c.read(base)["waiting"][1])

    def test_another_worker_does_not_get_the_words_of_the_old_conversation(self):
        base, m = self.say("CANARY 둘 다 해 줘")
        task = self.c.register("elm", [m], "하나", "보고서", "끝", "elm", next_check=self.at(3))["task"]["id"]
        self.c.act(task, 1, "move", to="lark")
        chat = self.c.say_on_task(task, "이어서 부탁해")["chat"]
        got = self.c.read(chat, me="lark")
        self.assertEqual((chat, got["with"], "CANARY" in json.dumps(got, ensure_ascii=False)), (self.home["lark"], "lark", False))
        self.assertEqual(self.c.task(task)["origin"], {"chat": base, "message": m})  # the user still finds the way
        with self.assertRaises(Refused):
            self.c.open("lark", message=m)
        self.assertEqual(self.c.contact("lark", "notice", "인사", "이어받았습니다", task)["chat"], chat)

    def test_a_name_the_user_chose_stays(self):
        side = self.c.start("elm", "가을 여행 어디로 갈까? 바다도 좋아.")["id"]
        self.assertEqual(self.row(side)["title"], "가을 여행 어디로 갈까")
        self.c.change("elm", side, "가을 여행")
        self.c.change(USER, side, archived=False)  # not a name
        self.c.change("elm", side, "가을 바다 여행")
        self.c.change(USER, side, "우리 여행")
        with self.assertRaisesRegex(Refused, "사용자가 정한"):
            self.c.change("elm", side, "다시 바꿈")
        self.c.change("elm", side, "우리 여행")  # the same name is no change
        self.assertEqual(self.c.open("elm", "딴 이름", self.take()["id"])["id"], self.home["elm"])  # none is made for a task

    def test_a_promise_made_into_a_task_leads_back_to_it(self):
        chat, m = self.say("전시 있어?")
        self.c.reply("elm", chat, [m], "찾아보고 알려드릴게요", "answered", nothing_left=True)
        words = self.c.state()["stalled"][0]["message"]["id"]
        task = self.c.give_message(words)["task"]
        self.assertEqual((self.c.say_on_task(task, "언제?")["chat"], self.c.show(chat)["messages"][1]["task"], self.c.show(chat)["messages"][1]["id"]), (chat, task, words))

    def test_results_stay_with_what_the_user_said_to_them(self):
        task = self.take()["id"]
        self.s.done("elm", task, 1, "completed", "초안", check=["표"])
        self.c.act(task, 2, "return", "합계도")
        self.s.done("elm", task, 3, "completed", "합계 넣음")
        view = lambda: [(r["turn"], r["summary"], r["check"], r["verdict"], r["live"]) for r in self.c.show(self.home["elm"])["results"]]
        self.assertEqual(view(), [(1, "초안", ["표"], "returned", False), (3, "합계 넣음", [], None, True)])
        self.assertEqual(self.row(self.home["elm"])["turns"], 1)
        self.c.act(task, 4, "accept")
        self.assertEqual((view()[1][3:], self.row(self.home["elm"])["turns"], self.row(self.home["elm"])["active"]), (("accepted", False), 0, 0))


class Naming(ChatCase):
    """A branch is never left with a name that says nothing, and nobody has to remember it for that."""
    AFTER = "새 갈래"

    def name(self, ref):
        return next(c["title"] for c in self.c.state()["chats"] if c["id"] == ref)

    def auto(self, ref):
        with closing(self.s._connect()) as db:
            return db.execute("SELECT auto FROM chats WHERE id=?", (int(ref[2:]),)).fetchone()[0]

    def hint(self, ref, me="elm"):
        return self.c.read(ref, me=me).get("title_hint")

    def side(self, text="응", **more):
        return self.c.start("elm", message=self.say(text)[1], **more)["id"]

    def test_what_says_nothing_and_what_is_short_but_says_something(self):
        for text in ("응", "ㅇㅋ", "ㅇㅋ ㄱㄱ", "그거 해줘", "네. 그렇게 해 주세요", "OK!", "2번으로 해줘", "👍", "응 부탁해", "이대로 진행해 주세요", "..."):
            self.assertFalse(means(text), text)
        for text in ("이사 준비", "환율 알려줘", "운동", "AI", "아이", "네이버", "해외여행", "보자기", "진행 상황", "2026 계획", "그거 말고 숙소"):
            self.assertTrue(means(text), text)

    def test_a_good_short_name_is_no_name_for_now(self):
        for text, name in (("이사 준비", "이사 준비"), ("응. 제주 숙소 알아봐 줘", "제주 숙소 알아봐 줘")):
            side = self.side(text)
            self.assertEqual((self.name(side), self.auto(side), self.hint(side)), (name, 3, None))
            self.c.say(side, "부산 숙소는 어때?")
            self.assertEqual(self.name(side), name)

    def test_the_first_words_with_a_subject_name_it(self):
        given = self.c.open("elm", "응")["id"]  # what its assistant calls it is its name, however little it says
        self.assertEqual((self.name(given), self.auto(given), self.hint(given)), ("응", 1, None))
        made = (self.side(), self.c.open("elm", message=self.say("ㅇㅋ")[1])["id"], self.c.start("elm", "그거 해줘")["id"])
        for side in made:
            self.assertEqual((self.name(side), self.hint(side)), (self.AFTER, NAME_IT))
            self.c.say(side, "ㅇㅋ ㄱㄱ")
            self.assertEqual((self.name(side), self.hint(side)), (self.AFTER, NAME_IT))
            self.c.say(side, "좋아. 부모님 선물부터 고르자.")
            self.assertEqual((self.name(side), self.hint(side)), ("새 갈래", NAME_IT))
            self.c.say(side, "예산은 십만 원")
            self.assertEqual(self.name(side), "새 갈래")

    def test_work_taken_in_it_names_it(self):
        side = self.side()
        m = self.say("응", chat=side)[1]
        self.c.reply("elm", side, [m], "맡을게요", "taking", "제주 숙소 고르기", "끝", self.at(3))
        self.assertEqual((self.name(side), self.hint(side)), ("제주 숙소 고르기", None))
        side = self.side()
        m = self.say("응", chat=side)[1]
        for title in ("렌터카 비교", "맛집 찾기"):
            self.c.register("elm", [m], title, "여행", "끝", "elm", next_check=self.at(3))
        self.assertEqual(self.name(side), "렌터카 비교")
        side = self.side()
        self.c.give_message(self.say("응", chat=side)[1])  # work without a name of its own gives none
        self.assertEqual((self.name(side), self.name(self.home["elm"])), (self.AFTER, "기본 대화"))

    def test_below_another_branch(self):
        up = self.side(title="제주 여행")
        low = self.c.start("elm", message=self.say("응", chat=up)[1])["id"]
        lower = self.c.start("elm", message=self.say("응", chat=low)[1])["id"]
        self.assertEqual((self.name(low), self.name(lower)), ("새 갈래",) * 2)
        long = self.side(title="가" * 60)
        self.assertLessEqual(len(self.name(self.c.start("elm", message=self.say("응", chat=long)[1])["id"])), 60)

    def test_only_its_own_assistant_is_told_and_no_answer_is_held_back(self):
        side = self.side()
        self.refused("내 대화가 아닙니다", self.c.read, side, me="lark")
        self.assertEqual((self.hint(side, None), self.hint(self.home["elm"])), (None, None))
        m = self.say("응", chat=side)[1]
        self.c.reply("elm", side, [m], "네, 좋아요.", "answered")
        self.assertEqual((self.name(side), self.hint(side)), (self.AFTER, NAME_IT))
        self.c.change("elm", side, "응")
        self.assertEqual((self.name(side), self.auto(side), self.hint(side)), ("응", 1, None))
        self.c.change("elm", side, "부모님 선물")
        self.assertEqual((self.name(side), self.hint(side), self.auto(side)), ("부모님 선물", None, 1))

    def test_what_the_user_chose_is_left_alone(self):
        given, later, kept = self.side(title="응"), self.side(), self.side()
        self.c.change(USER, later, "ㅇㅋ")
        self.c.change(USER, kept, self.AFTER)  # saved as it stood
        for side, name in ((given, "응"), (later, "ㅇㅋ"), (kept, self.AFTER)):
            m = self.say("제주 숙소 알아봐 줘", chat=side)[1]
            self.c.reply("elm", side, [m], "맡을게요", "taking", f"숙소 {side}", "끝", self.at(3))
            self.assertEqual((self.name(side), self.hint(side)), (name, None))
            self.refused("사용자가 정한", self.c.change, "elm", side, "늦은 이름")
        self.c.say(self.home["elm"], "제주 숙소")
        self.assertEqual(self.name(self.home["elm"]), "기본 대화")

    def test_after_the_first_answer_its_assistant_is_asked_for_a_real_name_until_it_gives_one(self):
        side = self.side("책장 배치")
        m = self.say("그림책은 낮은 곳에 놓고, 주제별로 나눠 줘", chat=side)[1]
        self.assertEqual((self.name(side), self.hint(side)), ("책장 배치", None))
        self.assertEqual(self.c.reply("elm", side, [m], "네, 그림책은 아래에 두고 주제별로 나눴어요.", "answered")["title_hint"], NAME_WELL)
        self.assertEqual((self.hint(side), self.hint(side, None)), (NAME_WELL, None))
        self.refused("내 대화가 아닙니다", self.c.read, side, me="lark")
        self.assertEqual(self.name(side), "책장 배치")
        out = self.c.change("elm", side, "작은 도서관 책장 배치와 주제 분류")
        self.assertEqual((out["title"], self.auto(side), self.hint(side), "title_hint" in out), ("작은 도서관 책장 배치와 주제 분류", 1, None, False))
        m = self.say("고마워. 다음은 색이야", chat=side)[1]
        self.assertNotIn("title_hint", self.c.reply("elm", side, [m], "네, 색을 바꿨어요.", "answered"))
        good = self.side("제주 숙소 계단 없는 곳 찾기")
        self.c.reply("elm", good, [self.say("바다 쪽", chat=good)[1]], "찾았어요.", "answered")
        self.c.change("elm", good, "제주 숙소 계단 없는 곳 찾기")  # good enough as it is: said once, and not asked again
        self.assertEqual((self.auto(good), self.hint(good)), (1, None))

    def test_words_that_say_nothing_are_no_reason_to_ask(self):
        side = self.side("이사 준비")
        m = self.say("응", chat=side)[1]
        self.assertNotIn("title_hint", self.c.reply("elm", side, [m], "네.", "answered"))
        m = self.say("ㅇㅋ", chat=side)[1]
        self.assertNotIn("title_hint", self.c.reply("elm", side, [m], "", "noted"))
        none = self.side()
        m = self.say("응", chat=none)[1]
        self.assertEqual(self.c.reply("elm", none, [m], "부모님 선물 이야기를 이어 갈까요?", "answered")["title_hint"], NAME_IT)

    def test_it_is_never_asked_about_names_somebody_chose_or_from_before(self):
        chosen, old = self.side(title="숙소"), self.side("숙소 알아봐 줘")
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET title=?,auto=1 WHERE id=?", ("숙소 알아봐 줘", int(old[2:])))  # as the version before left it
        Chats(self.s)
        for ref in (chosen, old, self.home["elm"]):
            name = self.name(ref)
            m = self.say("바다 쪽으로 찾아봐 줘", chat=ref)[1]
            self.assertNotIn("title_hint", self.c.reply("elm", ref, [m], "바다 쪽은 세 곳이에요.", "answered"))
            self.assertEqual((self.hint(ref), self.name(ref)), (None, name))
        for ref, why in ((chosen, "사용자가 정한"), (self.home["elm"], "기본 대화")):
            self.refused(why, self.c.change, "elm", ref, "비서가 지은 이름")
        self.refused("elm의 대화", self.c.change, "lark", old, "남의 이름")
        late = self.side("짐 싸기")
        m = self.say("큰 가방부터", chat=late)[1]
        self.c.reply("elm", late, [m], "큰 가방 목록이에요.", "answered")
        self.c.change(USER, late, "짐 싸기")  # the user keeps it just as the program had it: from now on it is the user's
        self.assertIsNone(self.hint(late))
        self.refused("사용자가 정한", self.c.change, "elm", late, "이삿짐 큰 가방부터 싸기")

    def test_two_of_the_same_name_are_told_apart(self):
        one, two = self.side("제주 숙소"), self.side("제주 숙소")
        self.assertIn(one, self.c.change("elm", two, "제주 숙소 비교")["title_hint"] if self.c.change("elm", one, "제주 숙소 비교") else "")
        self.assertNotIn("title_hint", self.c.change("elm", two, "제주 숙소 비교: 부모님과 3박"))
        self.assertNotIn("title_hint", self.c.change(USER, two, "제주 숙소 비교"))  # the user may call two the same

    def test_named_at_the_same_time_from_all_sides(self):
        for _ in range(5):
            side, errors = self.side(), []
            m = self.say("응", chat=side)[1]

            def run(work):
                try:
                    work()
                except Refused as e:
                    errors.append(str(e))
            jobs = [threading.Thread(target=run, args=(w,)) for w in (
                lambda: self.c.say(side, "제주 숙소"), lambda: self.c.change(USER, side, "내 이름"), lambda: self.c.change("elm", side, "비서 이름"),
                lambda: self.c.reply("elm", side, [m], "맡을게요", "taking", "숙소 고르기", "끝", self.at(3)))]
            [j.start() for j in jobs]
            [j.join() for j in jobs]
            self.assertEqual((self.name(side), self.auto(side), self.hint(side)), ("내 이름", 0, None))
            self.assertTrue(all("사용자가 정한" in e for e in errors), errors)

    def test_names_there_before_stay_and_the_older_version_can_go_on(self):
        old, side = self.side(), self.side()
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET title='응',auto=1 WHERE id=?", (int(old[2:]),))
            db.execute("UPDATE chats SET title='부모님 선물' WHERE id=?", (int(side[2:]),))  # the older version leaves the mark when it names one
        Chats(self.s)
        for ref, name in ((old, "응"), (side, "부모님 선물")):
            self.c.say(ref, "제주 숙소")
            self.assertEqual((self.name(ref), self.hint(ref)), (name, None))


class Again(ChatCase):
    """What was accepted is sent back later: the same work goes on, and nothing that was written about it changes."""

    def accepted(self, before=lambda task: None):
        task = self.take()["id"]
        self.now += 1
        before(task)
        self.now += 1
        self.s.done("elm", task, 1, "completed", "초안", ["파일"], ["표"], "표가 맞으면")
        self.now += 1
        self.c.act(task, 2, "accept")
        self.now += HOUR
        return task

    def mine(self):
        return [i["kind"] for i in self.c.state()["mine"]]

    def test_one_more_turn_for_the_same_assistant(self):
        task = self.accepted()
        before, closed = self.s.get(task)["history"], self.c.task(task)["closed_at"]
        self.assertEqual((self.c.task(task)["turn"], self.c.task(task)["again"]), (2, True))
        for text in ("", "  "):
            self.refused("고칠 점", self.c.act, task, 2, "reopen", text)
        self.c.act(task, 2, "reopen", "글자를 크게")
        t = self.c.task(task)
        self.assertEqual((t["state"], t["view"], t["turn"], t["holder"], t["role"], t["requester"]), ("open", "sent", 3, "elm", "worker", USER))
        self.assertEqual(t["history"][:-1], before)
        self.assertEqual({k: t["history"][-1][k] for k in ("actor", "action", "to", "text", "closed")}, {"actor": USER, "action": "다시 엶", "to": "elm", "text": "글자를 크게", "closed": closed})
        self.assertEqual([(r["id"], r["summary"]) for r in self.s.inbox("elm")["to_receive"]], [(task, "글자를 크게")])
        self.assertIn((int(task[2:]), 3, "assigned"), [tuple(n)[:3] for n in Hooks(self.s, "https://x.example")._news("elm")])
        self.s.done("elm", task, 3, "completed", "크게 함")
        self.assertEqual([(r["turn"], r["summary"], r["check"], r["verdict"], r.get("again"), r["live"]) for r in self.c.show(self.home["elm"])["results"]],
                         [(1, "초안", ["표"], "accepted", "글자를 크게", False), (3, "크게 함", [], None, None, True)])
        self.c.act(task, 4, "accept")
        self.c.act(task, 4, "reopen", "한 번 더")
        self.assertEqual(self.c.task(task)["turn"], 5)

    def test_only_what_the_user_asked_for_and_accepted(self):
        stopped = self.take()["id"]
        self.c.act(stopped, 1, "stop")
        self.refused("수락한 작업만", self.c.act, stopped, 1, "reopen", "다시")
        other = self.s.create_task("lark", "비서끼리", "일", "끝", "elm", review=True)["task"]["id"]
        self.s.done("elm", other, 1, "completed", "함")
        self.s.done("lark", other, 2, "accepted", "좋음")
        self.assertFalse(self.c.task(other)["again"])
        self.refused("요청자만", self.c.act, other, 2, "reopen", "다시")
        self.refused("바뀌었", self.c.act, self.take()["id"], 1, "reopen", "아직 하는 중")
        with self.assertRaises(Refused):  # no tool gives an assistant this
            self.s.done("elm", self.accepted(), 2, "returned", "다시")

    def test_twice_from_old_screens_and_from_two_at_once(self):
        task = self.accepted()
        self.c.act(task, 2, "reopen", "크게")
        self.c.act(task, 2, "reopen", "크게")  # the same tap again
        self.refused("보내지 않았", self.c.act, task, 2, "reopen", "작게")
        self.refused("바뀌었", self.c.act, task, 2, "accept")
        self.assertEqual((self.c.task(task)["turn"], [e["action"] for e in self.s.get(task)["history"]].count("다시 엶")), (3, 1))
        task, out = self.accepted(), []

        def run(n):
            try:
                self.c.act(task, 2, "reopen", f"고칠 점 {n}")
                out.append("ok")
            except Refused:
                out.append("no")
        jobs = [threading.Thread(target=run, args=(n,)) for n in range(6)]
        [j.start() for j in jobs]
        [j.join() for j in jobs]
        self.assertEqual((sorted(out), self.c.task(task)["turn"]), (["no"] * 5 + ["ok"], 3))

    def test_accepting_and_reopening_at_once_leaves_one_clear_state(self):
        for _ in range(5):
            task = self.take()["id"]
            self.s.done("elm", task, 1, "completed", "초안")

            def run(*args):
                try:
                    self.c.act(task, 2, *args)
                except Refused:
                    pass
            jobs = [threading.Thread(target=run, args=a) for a in (("accept",), ("accept",), ("reopen", "크게"))]
            [j.start() for j in jobs]
            [j.join() for j in jobs]
            t = self.c.task(task)
            self.assertIn((t["state"], t["turn"], [e.get("outcome") for e in t["history"]].count("accepted")), {("closed", 2, 1), ("open", 3, 1)})

    def test_what_was_left_unanswered_stays_ended(self):
        task = self.accepted(lambda t: self.c.contact("elm", "question", "형식", "어떤 형식?", t))
        self.c.act(task, 2, "reopen", "크게")
        self.now += 1
        chat = self.c.show(self.home["elm"])
        self.assertEqual((self.mine(), self.c.task(task)["to_answer"], chat["questions"], chat["ended_questions"], self.s.inbox("elm")["my_open_questions"]), ([], 0, [], ["C-1"], []))
        self.refused("끝난 일", self.c.answer, "C-1", "PDF")
        self.refused("끝난 일", self.c.ask, "C-1", "무슨 뜻?")
        self.assertTrue(self.c.contact("elm", "question", "형식", "어떤 형식?", task)["proceed"])  # asked anew, it counts
        self.assertEqual((self.mine(), self.c.task(task)["to_answer"]), (["question"], 1))
        self.c.answer("C-2", "PDF")

    def test_what_was_left_undecided_stays_ended_and_new_choices_count(self):
        task = self.take()["id"]
        self.now += 1
        self.c.propose("elm", task, "크기", ["크게", "작게"], "", "이유")
        self.now += 1
        self.c.act(task, 1, "finish")
        self.now += 1
        self.c.act(task, 1, "reopen", "다시 봐 줘")
        self.now += 1
        self.assertEqual((self.c.task(task)["decisions"][0]["status"], self.c.task(task)["to_decide"], self.mine()), ("ended", 0, []))
        self.refused("끝난 일", self.c.decide, "D-1", "크게")
        self.c.propose("elm", task, "크기", ["크게", "작게"], "", "이유")
        self.now += 1
        self.assertEqual((self.c.task(task)["to_decide"], self.mine()), (1, ["decision"]))
        self.say("음, 어떤 게 나아?")  # what is said ends the one still open, and only that
        self.assertEqual([d["status"] for d in self.c.task(task)["decisions"]], ["ended", "expired"])
        self.now += 1
        self.c.read(self.home["elm"], me="elm")
        self.assertEqual(self.c.propose("elm", task, "크기", ["크게", "작게"], "", "이유")["decision"]["replaces"], "D-2")
        self.s.done("elm", task, 2, "completed", "다시 봄")
        self.refused("정하지 않은", self.c.act, task, 3, "accept")
        self.c.decide("D-3", "크게")
        self.c.act(task, 3, "accept")

    def test_put_away_old_or_without_its_assistant(self):
        side = self.c.start("elm", "예약해 줘")["id"]
        m = self.c.read(side)["waiting"][0]["id"]
        task = self.c.reply("elm", side, [m], "맡을게요", "taking", "예약", "끝", self.at(3))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "함")
        self.c.act(task, 2, "accept")
        self.c.change(USER, side, archived=True)
        self.now += 90 * 24 * HOUR
        self.assertEqual(self.c.state()["done"], [])
        self.c.act(task, 2, "reopen", "날짜를 바꿔 줘")
        row = next(c for c in self.c.state()["chats"] if c["id"] == side)
        self.assertEqual((row["archived"], row["active"], self.c.task(task)["chat"]), (False, 1, side))
        gone = self.accepted()
        members, before = self.s.members, self.rows()
        self.s.members = lambda: {"lark"}
        self.refused("연결이 끊겨", self.c.act, gone, 2, "reopen", "크게")
        self.s.members = members
        self.assertEqual((self.c.task(gone)["state"], self.rows()), ("closed", before))


class PuttingAway(ChatCase):
    def setUp(self):
        super().setUp()
        self.chat, m = self.c.start("elm", "예약해 줘")["id"], None
        m = self.c.read(self.chat)["waiting"][0]["id"]
        self.t = self.c.reply("elm", self.chat, [m], "맡을게요", "taking", "예약", "끝", self.at(3))["task"]["id"]
        self.low = self.c.start("elm", message=m, title="아래")["id"]

    def row(self, ref):
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def records(self):
        with closing(self.s._connect()) as db:
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name<>'events'")]
            return {t: list(map(tuple, db.execute(f"SELECT * FROM {t} ORDER BY rowid"))) for t in tables}

    def test_what_still_goes_on_is_said_first(self):
        before = self.rows()
        self.refused("작업 1개와 열려 있는 하위 갈래 1개", self.c.change, USER, self.chat, archived=True)
        self.refused("사용자만", self.c.change, "elm", self.chat, archived=True, anyway=True)
        self.assertEqual(self.rows(), before)
        self.c.change(USER, self.chat, archived=True, anyway=True)
        self.assertEqual((self.row(self.chat)["archived"], self.row(self.low)["parent"], self.row(self.low)["archived"]), (True, self.chat, False))
        self.assertEqual([t["id"] for t in self.c.state()["moving"]], [self.t])  # it goes on, and is seen
        self.c.contact("elm", "question", "시간", "몇 시?", self.t)  # what needs the user opens it again
        self.assertFalse(self.row(self.chat)["archived"])

    def test_a_branch_below_one_put_away_still_counts(self):
        self.c.change(USER, self.chat, archived=True, anyway=True)
        side = self.c.start("elm", message=self.c.show(self.chat)["messages"][0]["id"], title="또")["id"]
        self.c.change(USER, side, archived=True)  # nothing in it: no warning
        self.c.change(USER, self.chat, archived=False)
        self.refused("하위 갈래 1개", self.c.change, USER, self.chat, archived=True)  # told along with the work

    def test_branches_below_alone_are_told_and_not_asked_about(self):
        self.s.done("elm", self.t, 1, "completed", "함")
        self.refused("작업 1개", self.c.change, USER, self.chat, archived=True)  # a result to look at is still work of its own
        self.c.act(self.t, 2, "accept")
        self.refused("사용자만", self.c.change, "elm", self.chat, archived=True)
        self.assertTrue(self.c.change(USER, self.chat, archived=True)["archived"])
        self.assertEqual((self.row(self.chat)["archived"], self.row(self.low)["parent"], self.row(self.low)["archived"]), (True, self.chat, False))
        self.c.change(USER, self.chat, archived=False)
        before = self.s._look(lambda db, now: [tuple(r) for r in db.execute("SELECT * FROM chats ORDER BY id")])
        out = self.c.change(USER, self.chat, archived=True)
        self.assertEqual((out["changed"], out["below"], self.row(self.low)["parent"], self.row(self.low)["archived"]), (True, 1, self.chat, False))
        self.c.change(USER, self.chat, archived=False, put_away=out["put_away"])
        self.assertEqual(self.s._look(lambda db, now: [tuple(r) for r in db.execute("SELECT * FROM chats ORDER BY id")]), before)

    def test_what_the_program_wrote_waits_for_no_answer(self):
        self.c.propose("elm", self.t, "색", ["가", "나"], "", "이유")
        self.c.decide("D-1", "가")
        with self.assertRaises(Refused) as e:  # the work itself is still asked about
            self.c.change(USER, self.chat, archived=True)
        self.assertEqual(e.exception.left, {"tasks": 1, "questions": 0, "below": 1})
        self.now += 5
        self.c.act(self.t, 1, "stop")
        self.assertEqual(len(self.c.read(self.chat)["waiting"]), 2)
        self.refused("사용자만", self.c.change, "elm", self.chat, archived=True)  # still to be handled
        out = self.c.change(USER, self.chat, archived=True)
        self.assertTrue(out["changed"])
        waiting = [m["id"] for m in self.c.read(self.chat, me="elm")["waiting"]]
        self.assertEqual(len(waiting), 2)  # it gets them all the same, and can handle them where they are
        self.c.reply("elm", self.chat, waiting, "", "noted")
        self.assertTrue(self.row(self.chat)["archived"])
        self.c.change(USER, self.chat, archived=False)
        self.c.say(self.chat, "‘예약’은(는) 그만해도 돼.")  # the same words from the user are the user's
        self.refused("답하지 않은", self.c.change, USER, self.chat, archived=True)

    def test_an_assistant_that_is_gone_keeps_nothing_open(self):
        side = self.c.start("elm", "있어?")["id"]
        members = self.s.members
        self.refused("답하지 않은", self.c.change, USER, side, archived=True)
        self.s.members = lambda: {"lark"}
        self.refused("elm의 대화", self.c.change, "lark", side, archived=True)
        self.refused("작업 1개", self.c.change, USER, self.chat, archived=True)  # work is asked about whoever has it
        before, out = self.records(), self.c.change(USER, side, archived=True)
        self.assertTrue(out["changed"])
        self.c.change(USER, side, archived=False, put_away=out["put_away"])
        self.assertEqual(self.records(), before)
        self.c.change(USER, side, archived=True)
        self.s.members = members  # back again: the words are still there for it, and for the user to see
        self.now += 2 * HOUR
        self.assertIn(side, [x["chat"] for x in self.c.state()["stalled"]])
        m = self.c.read(side, me="elm")["waiting"][0]["id"]
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        self.c.reply("elm", side, [m], "네", "answered")
        self.assertEqual((self.row(side)["archived"], self.row(side)["unread"]), (False, 1))

    def test_back_in_the_very_moment_it_is_put_away(self):
        side = self.c.start("elm", "있어?")["id"]
        real, seen = self.s.members, []
        self.s.members = lambda: seen.append(1) or ({"lark"} if len(seen) == 1 else real())  # gone when the call begins, registered when it decides
        self.refused("답하지 않은", self.c.change, USER, side, archived=True)
        self.s.members = real
        self.assertFalse(self.row(side)["archived"])

    def test_taking_it_back_undoes_that_time_only(self):
        order = lambda: [(c["id"], c["parent"]) for c in self.c.state()["chats"]]
        before, was = self.records(), order()
        first = self.c.change(USER, self.low, archived=True)
        self.assertEqual((first["changed"], first["put_away"]), (True, self.now))
        self.now += 5
        again = self.c.change(USER, self.low, archived=True)  # another page, a moment later: the same time still
        self.assertEqual((again["changed"], again["put_away"]), (False, first["put_away"]))
        back = self.c.change(USER, self.low, archived=False, put_away=first["put_away"])
        self.assertEqual((back["changed"], back["archived"], self.records(), order()), (True, False, before, was))
        self.assertFalse(self.c.change(USER, self.low, archived=False, put_away=first["put_away"])["changed"])
        self.refused("사용자만", self.c.change, "elm", self.low, archived=True)
        later = self.c.change(USER, self.low, archived=True)
        self.assertNotEqual(later["put_away"], first["put_away"])
        self.refused("그 사이 다시 보관", self.c.change, USER, self.low, archived=False, put_away=first["put_away"])
        self.assertTrue(self.row(self.low)["archived"])
        self.refused("사용자만", self.c.change, "elm", self.low, archived=False)
        self.assertFalse(self.c.change(USER, self.low, archived=False)["archived"])
        self.assertTrue(self.c.change(USER, self.low, "새 이름")["title"] == "새 이름" and not self.row(self.low)["archived"])

    def test_two_at_once_put_it_away_once(self):
        out, threads = [], []
        for _ in range(8):
            threads.append(threading.Thread(target=lambda: out.append(self.c.change(USER, self.low, archived=True)["changed"])))
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(sorted(out), [False] * 7 + [True])

    def test_a_question_to_the_user_is_said_first_too(self):
        side = self.c.start("elm", "하나 물어봐")["id"]
        self.c.reply("elm", side, [self.c.read(side)["waiting"][0]["id"]], "", "noted")
        self.c.contact("elm", "question", "색", "무슨 색?", "")
        with closing(self.s._connect()) as db:  # one that is about no task, asked in this branch
            db.execute("UPDATE messages SET chat=? WHERE contact IS NOT NULL", (int(side[2:]),))
            db.commit()
        with self.assertRaisesRegex(Refused, "답하지 않은 질문 1개") as e:
            self.c.change(USER, side, archived=True)
        self.assertEqual(e.exception.left, {"tasks": 0, "questions": 1, "below": 0})
        self.assertTrue(self.c.change(USER, side, archived=True, anyway=True)["archived"])

    def test_what_stands_in_the_way_is_counted(self):
        with self.assertRaises(Refused) as e:
            self.c.change(USER, self.chat, archived=True)
        self.assertEqual(e.exception.left, {"tasks": 1, "questions": 0, "below": 1})
        self.c.say(self.chat, "됐어?")
        with self.assertRaises(Refused) as e:
            self.c.change(USER, self.chat, archived=True, anyway=True)
        m = self.c.read(self.chat)["waiting"][0]["id"]
        self.assertEqual(e.exception.left, {"waiting": 1, "words": [m], "upto": m})

    def test_the_user_puts_it_away_in_spite_of_words_without_an_answer(self):
        side = self.c.start("elm", "있어?")["id"]
        self.c.say(side, "급해")
        with self.assertRaises(Refused) as e:
            self.c.change(USER, side, archived=True)
        left, before = e.exception.left, self.records()
        sure = {"unanswered": left["words"], "seen": left["upto"]}
        self.refused("사용자만", self.c.change, "elm", side, archived=True, anyway=True, **sure)  # never for an assistant, whatever it sends
        self.refused("기본 대화", self.c.change, USER, self.home["elm"], archived=True, anyway=True, **sure)
        self.refused("답하지 않은", self.c.change, USER, side, archived=True, unanswered=left["words"][:1], seen=left["upto"])  # not all of them were shown
        self.assertEqual(self.records(), before)
        out = self.c.change(USER, side, archived=True, **sure)
        now = self.records()
        self.assertEqual({k for k in before if before[k] != now[k]}, {"chats"})  # no work, message or review changed
        self.assertEqual((out["changed"], len(self.c.read(side)["waiting"])), (True, 2))
        self.assertIn({"chat": side, "messages": 2}, [{k: w[k] for k in ("chat", "messages")} for w in self.c.waiting("elm")])
        self.assertFalse(self.c.change(USER, side, archived=True)["changed"])  # from a page that does not know: nothing to ask
        self.c.change(USER, side, archived=False, put_away=out["put_away"])
        self.assertEqual(self.records(), before)
        self.c.say(side, "하나 더")
        self.refused("답하지 않은", self.c.change, USER, side, archived=True, **sure)
        self.c.reply("elm", side, [m["id"] for m in self.c.read(side)["waiting"]], "네", "answered")
        self.refused("그 사이 비서가 답해서", self.c.change, USER, side, archived=True, **sure)
        self.assertFalse(self.row(side)["archived"])
        self.assertTrue(self.c.change(USER, side, archived=True)["changed"])

    def test_work_of_its_own_is_still_asked_about_beside_such_words(self):
        self.c.say(self.chat, "됐어?")
        m = self.c.read(self.chat)["waiting"][0]["id"]
        with self.assertRaises(Refused) as e:
            self.c.change(USER, self.chat, archived=True, unanswered=[m], seen=m)
        self.assertEqual(e.exception.left, {"tasks": 1, "questions": 0, "below": 1})
        self.refused("답하지 않은", self.c.change, USER, self.chat, archived=True, anyway=True)  # and the other way round
        self.c.change(USER, self.chat, archived=True, anyway=True, unanswered=[m], seen=m)
        self.assertEqual([t["id"] for t in self.c.state()["moving"]], [self.t])


class Arrives(ChatCase):
    """What opens a conversation again that was put away: something for the user that comes into that very one."""

    def setUp(self):
        super().setUp()
        self.up = self.c.start("elm", "예약해 줘", title="위")["id"]
        m = self.c.read(self.up)["waiting"][0]["id"]
        self.c.reply("elm", self.up, [m], "네", "answered")
        self.chat = self.c.start("elm", message=m, title="예약")["id"]
        self.c.say(self.chat, "해 줘")
        self.t = self.c.reply("elm", self.chat, [self.c.read(self.chat)["waiting"][0]["id"]], "맡을게요", "taking", "예약", "끝", self.at(3))["task"]["id"]
        self.other = self.c.open("elm", "다른 갈래")["id"]
        self.c.say(self.chat, "됐어?")
        self.m = self.c.read(self.chat)["waiting"][0]["id"]
        self.c.seen(self.chat, self.m)
        for ref in (self.other, self.up):
            self.c.change(USER, ref, archived=True, anyway=True)
        self.put()

    def row(self, ref):
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def put(self):
        self.now += 5
        words = [m["id"] for m in self.c.read(self.chat)["waiting"]]
        self.assertTrue(self.c.change(USER, self.chat, archived=True, anyway=True, unanswered=words, seen=1 << 40)["changed"])

    def opened(self, what, unread=0, turns=0):
        """Only that one, in its place, marked as new; and then away again for the next."""
        row = self.row(self.chat)
        self.assertEqual((row["archived"], row["parent"], row["unread"], row["turns"]), (False, self.up, unread, turns), what)
        self.assertTrue(self.row(self.up)["archived"] and self.row(self.other)["archived"], what)
        self.c.seen(self.chat, 1 << 40)
        self.put()

    def test_words_questions_choices_and_results(self):
        self.c.reply("elm", self.chat, [self.m], "거의 됐어요", "answered")
        self.opened("answer", unread=1)
        self.c.contact("elm", "notice", "진행", "전화했습니다", self.t)
        self.opened("notice", unread=1)
        self.c.contact("elm", "notice", "그 밖", "비가 와요", chat=self.chat)
        self.opened("notice sent to it", unread=1)
        self.c.contact("elm", "question", "시간", "몇 시?", self.t)
        self.opened("question", unread=1, turns=1)
        self.c.propose("elm", self.t, "자리", ["창가", "안쪽"], "", "이유")
        self.opened("decision", turns=1)
        self.c.withdraw("elm", "D-1", "달라짐", options=["창가", "바깥"])
        self.opened("decision in its place", turns=1)
        self.c.done("elm", self.t, 1, "completed", "함")
        self.opened("result", turns=1)
        self.c.act(self.t, 2, "return", "다시")
        self.assertTrue(self.row(self.chat)["archived"])  # what the user does from elsewhere is no news
        self.c.done("elm", self.t, 3, "not_completed", "못 함")
        self.opened("failed", turns=1)

    def test_what_is_only_kept_does_not(self):
        turn = lambda: self.s.get(self.t)["turn"]
        self.c.propose("elm", self.t, "자리", ["창가", "안쪽"], "", "이유")
        self.c.contact("elm", "notice", "진행", "전화했습니다", self.t)
        self.put()
        self.s.note("elm", self.t, "점검함", ["기록"], "그대로", "다시 봄", self.at(5))
        self.s.ack("elm", self.t, turn(), self.at(6), "또 봄")
        self.assertFalse(self.c.propose("elm", self.t, "자리", ["창가", "안쪽"], "", "이유")["created"])  # sent twice
        self.assertFalse(self.c.contact("elm", "notice", "진행", "전화했습니다", self.t)["proceed"])
        self.c.withdraw("elm", "D-1", "필요 없음")
        self.assertEqual(self.c.open("elm", task=self.t)["id"], self.chat)  # where it belongs, looked up
        self.c.read(self.chat, me="elm")
        self.c.reply("elm", self.chat, [self.m], "", "noted")
        self.s.record_answer("elm", "C-1", "들었대")
        w = self.s.start_watch("elm", "값", "https://x.example", "내림", 60, self.at(48))["watch"]["id"]
        self.s.report_check("elm", w, True, event="내림", action_needed="알리기")
        own = self.s.create_task("elm", "혼자", "g", "d", "elm", next_check=self.at(2))["task"]["id"]
        self.c.done("elm", own, 1, "completed", "함")
        self.assertTrue(self.row(self.chat)["archived"])
        self.c.done("elm", self.t, turn(), "completed", "함")
        self.put()
        self.assertTrue(self.c.done("elm", self.t, 1, "completed", "함")["already_done"])
        self.assertTrue(self.row(self.chat)["archived"])
        self.refused("차례", self.c.done, "elm", self.t, 2, "completed", "또")
        self.refused("내 대화에만", self.c.contact, "lark", "notice", "남", "말", chat=self.chat)
        self.refused("elm의 대화", self.c.reply, "lark", self.chat, [self.m], "네", "answered")
        self.assertTrue(self.row(self.chat)["archived"])

    def test_what_goes_to_a_new_branch_leaves_the_old_one_away(self):
        new = self.c.open("elm", "새 이야기", message=self.m)["id"]
        self.assertEqual(self.c.contact("elm", "notice", "새 소식", "여기서 이어 갈게요", chat=new)["chat"], new)
        self.c.reply("elm", self.chat, [self.m], "", "noted")
        self.assertEqual((self.row(self.chat)["archived"], self.row(new)["unread"], self.row(new)["parent"]), (True, 1, self.chat))

    def test_at_the_same_moment_as_the_answer(self):
        """Put away, taken back and answered at once: the answer is never hidden, and never lost."""
        for i in range(40):
            side = self.c.start("elm", "있어?")["id"]
            m = self.c.read(side)["waiting"][0]["id"]
            gate, out = threading.Barrier(3), []

            def put():
                gate.wait()
                try:
                    done = self.c.change(USER, side, archived=True, unanswered=[m], seen=m)
                    if i % 2:
                        self.c.change(USER, side, archived=False, put_away=done["put_away"])
                    out.append("away")
                except Refused as e:
                    out.append(str(e))

            def answer():
                gate.wait()
                self.c.reply("elm", side, [m], "네", "answered")
            threads = [threading.Thread(target=f) for f in (put, put, answer)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual((self.row(side)["archived"], self.row(side)["unread"], len(out)), (False, 1, 2), out)


class BeforePuttingAway(ChatCase):
    """Legacy archive readback and user warnings remain; assistants cannot change archive state."""

    def branch(self, text="정해 보자"):
        side = self.c.start("elm", text)["id"]
        return side, self.c.read(side)["waiting"][0]["id"]

    def answered(self):
        side, m = self.branch()
        self.c.reply("elm", side, [m], "", "noted")
        return side

    def taken(self):
        side, m = self.branch("예약해 줘")
        return side, self.c.reply("elm", side, [m], "맡을게요", "taking", "예약", "끝", self.at((self.now - self.at(0).timestamp()) / HOUR + 3))["task"]["id"]

    def under(self, up, name):
        self.c.say(up, name)
        m = self.c.read(up)["waiting"][-1]["id"]
        self.c.reply("elm", up, [m], "", "noted")
        return self.c.start("elm", message=m, title=name)["id"]

    def view(self, side):
        got = self.c.read(side, me="elm")["archive"]
        listed = next(c for c in self.c.mine("elm")["chats"] if c["chat"] == side)
        self.assertEqual(listed.get("archive"), None if set(got) == {"archived"} or listed["base"] else got)
        return got

    def holds(self, side, blockers=(), confirms=()):
        got = self.view(side)
        self.assertFalse(got["ok"])
        self.assertEqual([b["why"] for b in got["blockers"]], ["갈래 보관과 완료는 사용자만 할 수 있습니다.", *blockers])
        self.assertEqual(got["user_confirms"], list(confirms))
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        if confirms:
            with self.assertRaises(Refused):
                self.c.change(USER, side, archived=True)
        else:
            self.c.change(USER, side, archived=True)
            self.c.change(USER, side, archived=False)
        return got | {"blockers": got["blockers"][1:]}

    def test_nothing_going_on(self):
        self.holds(self.answered())

    def test_words_still_unanswered(self):
        side, m = self.branch()
        got = self.holds(side, ["답하지 않은 메시지"], ["답하지 않은 메시지"])
        self.assertEqual(got["blockers"][0]["messages"], [m])

    def test_what_a_button_wrote_stops_the_assistant_alone(self):
        side, task = self.taken()
        self.now += 5
        self.c.act(task, 1, "stop")
        self.holds(side, ["답하지 않은 메시지"])

    def test_work_of_the_branch_until_it_ends(self):
        side, task = self.taken()
        both = ["끝나지 않은 작업"]
        self.assertEqual(self.holds(side, both, both)["blockers"][0]["tasks"], [task])
        self.s.done("elm", task, 1, "completed", "함")
        self.holds(side, both, both)  # a result to look at is still open
        self.c.act(task, 2, "accept")
        self.holds(side)

    def test_a_watch_goes_on_by_itself_until_something_waits_for_the_user(self):
        side, task = self.taken()
        self.c.track(task, 1, True, "elm")
        self.holds(side)
        self.c.propose("elm", task, "색", ["가", "나"], "", "이유")
        self.holds(side, ["끝나지 않은 작업"], ["끝나지 않은 작업"])

    def test_a_question_without_work_is_only_for_the_user_to_confirm(self):
        side = self.answered()
        self.c.contact("elm", "question", "색", "무슨 색?", chat=side)
        self.holds(side, (), ["답하지 않은 질문"])

    def test_branches_below_alone_do_not_stop_the_assistant_or_ask_the_user(self):
        side = self.answered()
        low = self.under(side, "아래")
        m_low = self.say("하위 작업 요청", chat=low)[1]
        t_low = self.c.reply("elm", low, [m_low], "맡을게요", "taking", "하위 일", "끝", self.at(3))["task"]["id"]
        self.holds(side)
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        self.assertTrue(self.c.change(USER, side, archived=True)["archived"])
        rows = {c["id"]: c for c in self.c.state()["chats"]}
        self.assertEqual((rows[side]["archived"], rows[low]["archived"], rows[low]["parent"]), (True, False, side))
        self.assertEqual(self.c.task(t_low)["chat"], low)
        self.assertEqual(self.c.show(low)["chat"]["parent"], side)
        self.c.change(USER, side, archived=False)
        self.assertFalse(next(c for c in self.c.state()["chats"] if c["id"] == side)["archived"])
        # Other blockers on the parent itself still stop the assistant even when a child is open
        self.c.say(side, "상위 미답 메시지")
        self.holds(side, ["답하지 않은 메시지"], ["답하지 않은 메시지"])
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        m_up = self.c.read(side)["waiting"][-1]["id"]
        t_up = self.c.reply("elm", side, [m_up], "상위 작업 맡을게요", "taking", "상위 일", "끝", self.at(3))["task"]["id"]
        self.holds(side, ["끝나지 않은 작업"], ["끝나지 않은 작업"])
        self.refused("사용자만", self.c.change, "elm", side, archived=True, anyway=True)
        with self.assertRaises(Refused) as no:
            self.c.change("elm", side, archived=True)
        self.assertNotIn("하위 갈래", str(no.exception))  # the open child is not named as a reason
        self.c.track(t_up, 1, True, "elm")
        self.holds(side)
        self.c.propose("elm", t_up, "결정", ["가", "나"], "", "이유")
        self.holds(side, ["끝나지 않은 작업"], ["끝나지 않은 작업"])
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        self.c.decide("D-1", "가")
        self.c.reply("elm", side, [self.c.read(side)["waiting"][-1]["id"]], "확인했어요", "answered")
        self.c.contact("elm", "question", "확인", "어때요?", chat=side)
        self.holds(side, (), ["답하지 않은 질문"])

    def test_the_base_one_and_one_put_away(self):
        self.assertEqual(self.c.read(self.home["elm"], me="elm")["archive"], {"ok": False, "blockers": [{"why": "기본 대화"}]})
        self.refused("기본 대화", self.c.change, "elm", self.home["elm"], archived=True)
        side = self.answered()
        self.c.change(USER, side, archived=True)
        self.assertEqual(self.view(side), {"archived": True})

    def test_nothing_is_said_to_anyone_else(self):
        side, _ = self.branch("비밀 이야기")
        self.refused("내 대화가 아닙니다", self.c.read, side, me="lark")
        self.assertNotIn("archive", self.c.read(side))
        self.assertNotIn(side, str(self.c.mine("lark")))

    def test_looking_changes_nothing_and_change_looks_again(self):
        side = self.answered()
        before = self.rows()
        self.c.mine("elm")
        self.assertEqual(self.rows(), before)
        self.assertFalse(self.view(side)["ok"])
        self.assertFalse(next(c for c in self.c.state()["chats"] if c["id"] == side)["archived"])  # being able to is no reason to
        self.c.say(side, "잠깐, 하나만 더")
        self.refused("사용자만", self.c.change, "elm", side, archived=True)
        self.assertFalse(self.view(side)["ok"])


class Branches(ChatCase):
    """A branch that turns into work stays one conversation, whatever becomes of the work."""

    def side(self, *words, who="elm"):
        chat = self.c.start(who, words[0])["id"]
        for text in words[1:]:
            self.c.say(chat, text)
        return chat, [m["id"] for m in self.c.read(chat)["waiting"]]

    def taken(self, chat, messages, title="예약"):
        return self.c.reply("elm", chat, messages, "맡을게요", "taking", title, "끝", self.at(3))["task"]["id"]

    def chats(self):
        return {c["id"]: c for c in self.c.state()["chats"]}

    def test_it_becomes_the_conversation_of_the_task_with_all_its_words(self):
        chat, (first, second) = self.side("저녁 어디서 먹지", "거기 예약해 줘")
        self.c.change(USER, chat, "저녁 모임")
        self.c.reply("elm", chat, [first], "골목집이요", "answered")
        before, count = [m["text"] for m in self.c.show(chat)["messages"]], len(self.chats())
        task = self.taken(chat, [second])
        self.assertEqual({k: self.chats()[chat][k] for k in ("active", "title", "parent")}, {"active": 1, "title": "저녁 모임", "parent": self.home["elm"]})
        self.assertEqual(self.c.contact("elm", "notice", "진행", "전화했습니다", task)["chat"], chat)
        self.c.propose("elm", task, "시간", ["6시", "7시"], "", "둘 다 비어 있음")
        self.assertEqual((self.c.say_on_task(task, "7시쯤")["chat"], self.c.task(task)["chat"], self.c.open("elm", task=task)["id"]), (chat, chat, chat))
        self.assertEqual(([m["text"] for m in self.c.show(chat)["messages"]][:3], len(self.chats())), (before, count))
        with self.assertRaisesRegex(Refused, "사용자가 정한"):
            self.c.change("elm", chat, "딴 이름")

    def test_the_user_and_create_task_make_it_so_too(self):
        chat, (m,) = self.side("표 정리해 줘")
        task = self.c.give_message(m)["task"]
        self.assertEqual(self.c.task(task)["chat"], chat)
        chat, (m,) = self.side("오타 봐 줘")
        task = self.c.register("elm", [m], "오타", "g", "d", "elm", next_check=self.at(3))["task"]["id"]
        self.c.reply("elm", chat, [m], "3시까지 볼게요", "answered", task=task)
        self.assertEqual(self.c.task(task)["chat"], chat)

    def test_one_that_led_to_several_tasks_is_the_place_of_all(self):
        chat, (m,) = self.side("두 가지 해 줘")
        made = [self.c.register("elm", [m], t, "g", "d", "elm", next_check=self.at(3))["task"]["id"] for t in ("하나", "둘")]
        self.c.reply("elm", chat, [m], "둘 다 할게요", "answered", task=made[0])
        self.c.say(chat, "주차도 알아봐 줘")
        made.append(self.taken(chat, [self.c.read(chat)["waiting"][0]["id"]], "주차"))
        self.assertEqual({self.c.contact("elm", "notice", t, f"{t} 시작했습니다", t)["chat"] for t in made}, {chat})
        self.assertEqual(self.chats()[chat]["active"], 3)

    def test_word_about_work_opens_its_branch_again(self):
        chat, (m,) = self.side("해 줘")
        task = self.taken(chat, [m])
        self.c.change(USER, chat, archived=True, anyway=True)
        self.assertEqual(self.c.contact("elm", "notice", "일", "했습니다", task)["chat"], chat)
        self.assertFalse(self.chats()[chat]["archived"])

    def test_earlier_talk_does_not_go_to_another_worker(self):
        chat, (first, second) = self.side("CANARY 비밀", "예약해 줘")
        self.c.reply("elm", chat, [first], "네", "answered")
        task = self.taken(chat, [second])
        self.c.propose("elm", task, "시간", ["6시", "7시"], "", "이유")
        self.c.act(task, 1, "move", to="lark")
        self.assertEqual({k: self.chats()[chat][k] for k in ("who", "active")}, {"who": "elm", "active": 0})
        new = self.c.say_on_task(task, "이어서 부탁해", cards=[])["chat"]
        self.assertEqual(new, self.home["lark"])
        self.assertNotIn("CANARY", json.dumps([self.c.read(w["chat"], me="lark") for w in self.c.waiting("lark")], ensure_ascii=False))
        self.assertEqual([d["open"] for d in self.c.show(new)["decisions"]], [True])  # what is to be decided goes along
        self.assertEqual(len(self.c.show(chat)["messages"]), 4)

    def test_a_conversation_of_nothing_but_the_task_does_go(self):
        chat, (m,) = self.side("예약해 줘")
        task = self.taken(chat, [m])
        self.assertTrue(self.c.task(task)["goes_along"])
        self.c.act(task, 1, "move", to="lark")
        self.assertEqual({k: self.chats()[chat][k] for k in ("who", "active", "parent")}, {"who": "lark", "active": 1, "parent": self.home["lark"]})

    def test_one_with_other_work_or_branches_in_it_does_not(self):
        for more in ("task", "branch"):
            chat, (m,) = self.side(f"예약해 줘 {more}")
            task = self.taken(chat, [m], f"예약 {more}")
            if more == "task":
                self.c.register("elm", [m], "딴 일", "g", "d", "elm", next_check=self.at(3))
            else:
                self.c.start("elm", message=m, title="아래")
            self.assertFalse(self.c.task(task)["goes_along"])
            self.c.act(task, 1, "move", to="lark")
            self.assertEqual((self.chats()[chat]["who"], self.c.task(task)["chat"]), ("elm", self.home["lark"]))
        up = self.chats()
        self.assertTrue(all((c["parent"] is None) == c["base"] and (c["base"] or up[c["parent"]]["who"] == c["who"]) for c in up.values()))

    def test_decisions_stand_where_they_were_asked(self):
        chat, (m,) = self.side("예약해 줘")
        task = self.taken(chat, [m])
        for title in ("시간", "자리"):
            self.now += 60
            self.c.propose("elm", task, title, ["가", "나"], "", "이유")
        self.now += 60
        self.c.say(chat, "잠깐만", cards=[])
        self.now += 60
        self.c.propose("elm", task, "메뉴", ["가", "나"], "", "이유")
        ids = [x["id"] for x in self.c.show(chat)["messages"]]
        self.assertEqual([d["after"] for d in self.c.show(chat)["decisions"]], [ids[1], ids[1], ids[2]])
        self.now += 60
        self.c.decide("D-1", "직접 쓴 답", ids[-1])  # "잠깐만" was said to be about none of them
        shown = self.c.show(chat)["decisions"]
        self.assertEqual([(d["after"], d["choice"], d["open"]) for d in shown], [(ids[1], "직접 쓴 답", False), (ids[1], None, True), (ids[2], None, True)])
        self.assertEqual({d["id"]: d["choice"] for d in self.c.task(task)["decisions"]}, {d["id"]: d["choice"] for d in shown})
        with self.assertRaisesRegex(Refused, "이미 정했"):
            self.c.decide("D-1", "가")
        self.c.act(task, 1, "stop")
        self.assertEqual([d["open"] for d in self.c.show(chat)["decisions"]], [False] * 3)


class Moving(ChatCase):
    """The user puts a branch under another conversation. A message there says so, and from then on the branch starts from it."""

    def setUp(self):
        super().setUp()
        self.base = self.home["elm"]
        self.word = self.c.say(self.base, "제주 여행 알아봐 줘") and self.c.read(self.base)["waiting"][-1]["id"]
        self.trip = self.c.start("elm", "숙소는 바다 쪽으로", self.word, "제주 여행")["id"]
        self.stay = self.c.start("elm", "계단 없는 곳", self.c.read(self.trip)["waiting"][0]["id"], "숙소")["id"]
        self.project = self.c.start("elm", "올해 여행은 여기서 정리하자", title="올해 여행")["id"]

    def row(self, ref):
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def go(self, ref, to, **more):
        c = self.row(ref)
        return self.c.move(ref, to, more.get("was", c["parent"]), more.get("seen", c["move"]))

    def dump(self, *without):
        with closing(self.s._connect()) as db:
            return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t}")] for t in ("chats", "messages", "moves", "tasks", "events", "decisions", "contacts", "asked", "reads") if t not in without}

    def test_it_starts_from_the_message_left_there_and_keeps_all_else(self):
        m = self.c.read(self.trip, me="elm")["waiting"][0]["id"]
        task = self.c.reply("elm", self.trip, [m], "맡을게요", "taking", "숙소 고르기", "골라 둠", self.at(5))["task"]["id"]
        self.c.propose("elm", task, "어디로?", ["가", "나"], "가", "이유")
        self.c.contact("elm", "question", "날짜", "며칠이에요?", task)
        self.c.say(self.trip, "이건 왜?", task)
        before, state, inbox = self.dump(), self.c.state(), self.c.waiting("elm")
        out = self.go(self.trip, self.project)
        after = self.dump()
        self.assertEqual({t for t in after if after[t] != before[t]}, {"chats", "messages", "moves"})
        self.assertEqual(after["messages"][:-1], before["messages"])
        link = self.c.show(self.project)["messages"][-1]
        self.assertEqual((link["from"], link["text"], link["threads"], link["moved"], link["waiting"]), ("system", "‘제주 여행’ 갈래를 여기에 옮겼어요.", [self.trip], {"chat": self.trip, "here": True, "undone": False}, False))
        self.assertEqual((out["changed"], out["parent"], out["start"], out["back"]), (True, self.project, link["id"], True))
        changed = [(a, b) for a, b in zip(before["chats"], after["chats"]) if a != b]
        self.assertEqual([[x for x, y in zip(*pair) if x != y] for pair in changed], [[int(self.base[2:])]])  # one parent, and nothing else in any conversation
        skip = lambda c: {k: v for k, v in c.items() if k not in ("parent", "start", "move", "back", "points", "moved_at", "last")}
        now = self.c.state()
        self.assertEqual(sorted(map(str, map(skip, now["chats"]))), sorted(map(str, map(skip, state["chats"]))))  # unread, my turn, put away, names
        self.assertEqual([now[k] for k in ("mine", "stalled", "moving", "own", "others")], [state[k] for k in ("mine", "stalled", "moving", "own", "others")])
        self.assertEqual((self.c.waiting("elm"), self.row(self.stay)["parent"]), (inbox, self.trip))
        seen = self.c.show(self.trip)
        self.assertEqual((seen["start"]["id"], seen["first"]["id"], seen["first"]["text"], seen["first"]["chat"]), (link["id"], self.word, "제주 여행 알아봐 줘", self.base))
        origin = next(x for x in self.c.show(self.base)["messages"] if x["id"] == self.word)
        self.assertEqual((origin["threads"], origin["left"]), ([], [self.trip]))

    def test_the_screens_know_where_it_hangs_and_assistants_are_told_nothing_new(self):
        points = lambda ref: tuple(p and (p["chat"], p["message"]) for p in (self.row(ref)["points"]["first"], self.row(ref)["points"]["now"]))
        first = (self.base, self.word)
        self.assertEqual((points(self.trip), points(self.base), points(self.project)), ((first, None), (None, None), (None, None)))
        self.go(self.trip, self.project)
        link = (self.project, self.c.show(self.project)["messages"][-1]["id"])
        self.assertEqual(points(self.trip), (first, link))
        self.assertEqual(self.c.show(self.trip)["chat"]["points"], self.row(self.trip)["points"])
        b = self.go(self.trip, self.base)
        self.assertEqual((points(self.trip)[0], points(self.trip)[1][0]), (first, self.base))
        self.c.move_back(self.trip, b["move"])
        self.assertEqual(points(self.trip), (first, link))
        self.c.change("user", self.project, archived=True, anyway=True, unanswered=[link[1] - 1])
        before = self.dump()
        self.assertEqual(points(self.trip), (first, link))  # looking opens nothing
        self.assertEqual((self.row(self.project)["archived"], self.dump()), (True, before))
        self.c.change("user", self.project, archived=False)
        c = self.c.start("elm", "바로", title="바로 시작")["id"]
        d = self.go(c, self.project)  # it started from no words, so there is only where it is now
        self.assertEqual((points(c)[0], points(c)[1][0]), (None, self.project))
        self.c.move_back(c, d["move"])
        self.assertEqual(points(c), (None, None))
        for out in (self.c.open("elm", "비서가 연 것"), self.c.change("elm", self.c.open("elm", "또 하나")["id"], "이름"), *self.c.waiting("elm"), self.c.read(self.trip, me="elm")):
            self.assertNotIn("points", out)

    def test_what_the_assistant_reads_follows_the_new_start_and_no_more(self):
        self.go(self.trip, self.project)
        link = self.c.show(self.project)["messages"][-1]["id"]
        read = self.c.read(self.trip, me="elm")
        self.assertEqual((read["started_from"]["chat"], read["started_from"]["id"], read["started_from"]["from"]), (self.project, link, "system"))
        self.assertEqual(read["moved"]["first_started_from"], {"chat": self.base, "message": self.word})
        self.assertNotIn("올해 여행은 여기서", str(read))  # nothing of the new parent, and nothing of the old one, is copied
        self.assertNotIn("제주 여행 알아봐", str(read))
        up = self.c.read(self.project, me="elm")
        self.assertEqual(([m["id"] for m in up["waiting"]], up["recent"][-1]["threads"]), ([link - 1], [self.trip]))
        self.refused("번호를", self.c.reply, "elm", self.project, [link], "네", "answered")  # it waits for no answer
        for make in (lambda: self.c.open("elm", message=link), lambda: self.c.start("elm", "x", link)):
            self.refused("옮긴 표시", make)
        self.assertEqual(Hooks(self.s, "https://x.example")._news("elm")[-1]["id"], link - 1)  # and wakes nobody
        self.assertNotIn("moved", self.c.read(self.stay, me="elm"))

    def test_where_it_cannot_go_nothing_is_written(self):
        away = self.c.start("elm", "x", title="치운 곳")["id"]
        self.c.change("user", away, archived=True, unanswered=[self.c.read(away)["waiting"][0]["id"]])
        before = self.dump()
        for ref, to, why in ((self.trip, self.trip, "자기 자신"), (self.trip, self.stay, "자기 자신"), (self.base, self.project, "기본 대화"), (self.trip, self.home["lark"], "같은 비서"),
                             (self.trip, away, "보관한 대화"), (away, self.project, "보관한 갈래"), (self.trip, "H-999", "없는"), (self.trip, "T-1", "형식")):
            with self.subTest(why=why):
                self.refused(why, self.go, ref, to)
        self.names.discard("elm")
        self.refused("등록", self.c.move, self.trip, self.project, self.base, 0)
        self.names.add("elm")
        self.assertEqual(self.dump(), before)
        with closing(self.s._connect()) as db:  # it breaks off in the middle: all or nothing
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON moves BEGIN SELECT RAISE(ABORT, 'broken'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.go(self.trip, self.project)
        self.assertEqual(self.dump(), before)

    def test_the_same_twice_is_once_and_an_old_screen_moves_nothing(self):
        self.go(self.trip, self.project)
        once = self.dump()
        self.assertFalse(self.go(self.trip, self.project, was=self.base, seen=0)["changed"])
        self.refused("그 사이", self.go, self.trip, self.base and self.stay and self.c.start("elm", "y", title="딴 곳")["id"], was=self.base, seen=0)
        self.assertEqual((self.dump()["moves"], [m for m in self.dump()["messages"] if m[2] == "system"]), (once["moves"], [m for m in once["messages"] if m[2] == "system"]))
        last = self.row(self.trip)["move"]
        self.c.move_back(self.trip, last), self.go(self.trip, self.project)  # there and back and there: the same parent, but not the same move
        self.refused("그 사이", self.go, self.trip, self.base, seen=last)
        self.refused("그 사이", self.c.move_back, self.trip, last)

    def test_many_at_once_leave_one_message_for_each_move_and_no_circle(self):
        spots = [self.c.start("elm", "x", title=f"곳{n}")["id"] for n in range(4)]
        done, refused = [], []

        def run(ref, to, was):
            try:
                done.append(self.c.move(ref, to, was, 0)["changed"])
            except Refused:
                refused.append(ref)
        jobs = [(self.trip, to, self.base) for to in spots] * 3 + [(spots[0], spots[1], self.base), (spots[1], spots[0], self.base)] * 3
        threads = [threading.Thread(target=run, args=j) for j in jobs]
        [t.start() for t in threads], [t.join() for t in threads]
        rows = self.dump()
        self.assertEqual((done.count(True), len(rows["moves"]), len([m for m in rows["messages"] if m[2] == "system"])), (2, 2, 2))
        for c in self.c.state()["chats"]:  # every one still leads up to the base one
            seen = set()
            while c["parent"]:
                self.assertNotIn(c["id"], seen)
                seen.add(c["id"])
                c = self.row(c["parent"])

    def test_taking_it_back_restores_the_exact_start_and_keeps_the_trace(self):
        first = self.row(self.trip)
        a = self.go(self.trip, self.project)
        b = self.go(self.trip, self.stay and self.c.start("elm", "z", title="셋째")["id"])
        self.assertEqual(self.c.move_back(self.trip, b["move"])["start"], a["start"])  # one step back, to the message of the move before
        self.assertFalse(self.c.move_back(self.trip, b["move"])["changed"])  # the same tap twice
        now = self.row(self.trip)
        self.assertEqual((now["parent"], now["back"]), (self.project, False))
        self.refused("그 사이", self.c.move_back, self.trip, now["move"])
        self.assertIn("moved", self.c.read(self.trip))
        trail = self.c.show(self.trip)["moves"]
        self.assertEqual([(m["undone"], m["back"]) for m in trail], [(False, False), (True, False), (False, True)])
        self.assertEqual([self.c.show(b["parent"])["messages"][-1][k] for k in ("threads", "moved")], [[], {"chat": self.trip, "here": False, "undone": True}])
        self.assertFalse(self.c.read(b["parent"])["recent"][-1]["moved"]["here"])  # the assistant is not told it is still there
        c = self.go(self.trip, self.base)
        self.c.move_back(self.trip, c["move"])
        only = self.c.start("elm", "w", self.word, "하나만")["id"]
        x = self.go(only, self.project)
        self.c.move_back(only, x["move"])
        back = self.row(only)
        self.assertEqual((back["parent"], back["start"], self.c.show(only)["first"], "moved" in self.c.read(only)), (first["parent"], first["start"], None, False))
        with closing(self.s._connect()) as db:
            for sql in ("UPDATE moves SET parent=1", "DELETE FROM moves", f"UPDATE chats SET anchor=NULL WHERE id={self.trip[2:]}"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_it_cannot_be_taken_back_into_itself_or_to_another_assistant(self):
        other = self.go(self.stay, self.project)
        self.go(self.trip, self.stay)
        self.refused("자기 자신", self.c.move_back, self.stay, other["move"])
        m = self.say("혼자 할 일")[1]
        alone = self.c.start("elm", message=m, title="혼자")["id"]
        moved = self.go(alone, self.project)
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET who='lark',parent=? WHERE id=?", (int(self.home["lark"][2:]), int(alone[2:])))
        self.refused("그 사이", self.c.move_back, alone, moved["move"])
        self.assertNotIn("started_from", self.c.read(alone, me="lark"))
        self.assertNotIn("moved", self.c.read(alone, me="lark"))

    def test_it_is_no_news_that_stops_a_choice_or_putting_away(self):
        m = self.c.read(self.project, me="elm")["waiting"][0]["id"]
        task = self.c.reply("elm", self.project, [m], "네", "taking", "정리", "끝", self.at(5))["task"]["id"]
        self.c.propose("elm", task, "언제?", ["봄", "가을"], "봄", "이유")
        upto = self.c.show(self.project)["messages"][-1]["id"]
        self.go(self.trip, self.project)
        self.c.decide("D-1", "봄", upto)
        self.c.say(self.project, "이건?")
        words = [w["id"] for w in self.c.read(self.project)["waiting"] if w["text"] == "이건?"]
        upto = self.c.show(self.project)["messages"][-1]["id"]
        self.c.move_back(self.trip, self.row(self.trip)["move"]), self.go(self.trip, self.project)
        self.assertTrue(self.c.change("user", self.project, archived=True, anyway=True, unanswered=words, seen=upto)["archived"])
        self.assertEqual((self.row(self.trip)["parent"], self.row(self.trip)["archived"]), (self.project, False))  # what was moved there stays there, in use
        w = self.c.read(self.trip)["waiting"][0]["id"]
        self.c.reply("elm", self.trip, [w], "네.", "answered")
        self.assertEqual((self.row(self.project)["archived"], self.row(self.trip)["unread"]), (True, 1))
        self.assertEqual(self.c.move_back(self.trip, self.row(self.trip)["move"])["parent"], self.base)

    def own(self, ref, me="elm"):
        return next((c for c in self.c.mine(me)["chats"] if c["chat"] == ref), None)

    def by_elm(self, ref, to, me="elm", **more):
        c = self.own(ref) or {"parent": self.base, "last_move": 0}
        return self.c.move(ref, to, more.get("was", c["parent"]), more.get("seen", c["last_move"]), me)

    def test_an_assistant_moves_its_own_and_everything_else_stays(self):
        self.take()
        before = self.dump()
        out = self.by_elm(self.trip, self.project)
        after = self.dump()
        self.assertEqual(({t for t in after if after[t] != before[t]}, after["messages"][:-1]), ({"chats", "messages", "moves"}, before["messages"]))
        self.assertEqual([[x for x, y in zip(a, b) if x != y] for a, b in zip(before["chats"], after["chats"]) if a != b], [[int(self.base[2:])]])
        link = self.c.show(self.project)["messages"][-1]
        self.assertEqual((link["from"], link["text"], link["waiting"], link["moved"]), ("system", "비서가 ‘제주 여행’ 갈래를 여기에 옮겼어요.", False, {"chat": self.trip, "here": True, "undone": False, "by": "elm"}))
        self.assertEqual(out, {"chat": self.trip, "title": "제주 여행", "base": False, "parent": self.project, "children": [self.stay], "archived": False, "completion": {"completed": False, "version": 0, "at": None}, "starts_from": {"chat": self.project, "message": link["id"]},
                               "first_started_from": {"chat": self.base, "message": self.word}, "last_move": 1, "last_moved_by": "assistant", "taken_back": False, "changed": True})
        points = self.row(self.trip)["points"]
        self.assertEqual((points["first"], points["now"]), (out["first_started_from"], out["starts_from"]))
        read = self.c.read(self.trip, me="elm")
        self.assertTrue(read["moved"]["next"].startswith("비서가 사용자의 부탁으로 이 갈래를"))
        self.assertEqual(read["moved"]["first_started_from"], out["first_started_from"])
        self.assertEqual(self.by_elm(self.trip, self.base)["parent"], self.base)  # its base one can take it, as for the user
        self.go(self.trip, self.project)
        self.assertTrue(self.c.read(self.trip, me="elm")["moved"]["next"].startswith("사용자가 이 갈래를"))
        self.assertEqual(([m.get("by") for m in self.c.show(self.trip)["moves"]], [m[-1] for m in self.dump()["moves"]]), (["elm", "elm", None], ["elm", "elm", "user"]))

    def test_what_is_not_its_own_is_neither_moved_nor_shown(self):
        theirs = self.c.start("lark", "남의 말", title="남의 갈래")["id"]
        shut = self.c.start("lark", "남의 말", title="치운 갈래")["id"]
        self.c.change("user", shut, archived=True, unanswered=[self.c.read(shut)["waiting"][0]["id"]])
        away = self.c.start("elm", "x", title="치운 곳")["id"]
        self.c.change("user", away, archived=True, unanswered=[self.c.read(away)["waiting"][0]["id"]])
        before = self.dump()
        for ref, to, me, why in ((self.trip, self.project, "lark", "elm의 대화"), (self.trip, theirs, "lark", "elm의 대화"), (theirs, self.home["lark"], "elm", "lark의 대화"), (self.trip, theirs, "elm", "lark의 대화"),
                                 (self.trip, shut, "elm", "lark의 대화"), (shut, self.base, "elm", "lark의 대화"), (self.home["lark"], self.base, "elm", "lark의 대화"), (self.trip, self.home["lark"], "elm", "lark의 대화"),
                                 (self.base, self.project, "elm", "기본 대화"), (self.trip, self.trip, "elm", "자기 자신"), (self.trip, self.stay, "elm", "자기 자신"), (self.trip, away, "elm", "보관한 대화"),
                                 (away, self.project, "elm", "보관한 갈래"), (self.trip, "H-999", "elm", "없는"), ("H-999", self.trip, "elm", "없는"), (self.trip, "제주 여행", "elm", "형식")):
            with self.subTest(ref=ref, to=to, me=me):
                self.refused(why, self.by_elm, ref, to, me)
        self.refused("그 사이", self.by_elm, self.trip, self.project, seen=5)
        self.refused("그 사이", self.by_elm, self.trip, self.project, was=self.project)
        listed = self.c.mine("elm")
        self.assertEqual(self.dump(), before)
        self.assertEqual([c["chat"] for c in listed["chats"]], [c[0] and f"H-{c[0]}" for c in before["chats"] if c[1] == "elm"])
        self.assertFalse([w for w in ("남의", "치운 갈래", "lark", "숙소는 바다", "알아봐 줘") if w in str(listed)])
        self.assertEqual((self.own(away)["archived"], self.own(self.base)["parent"], self.own(self.stay)["parent"]), (True, None, self.trip))
        with closing(self.s._connect()) as db:
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON moves BEGIN SELECT RAISE(ABORT, 'broken'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.by_elm(self.trip, self.project)
        self.assertEqual(self.dump(), before)

    def test_a_branch_whose_start_went_to_another_assistant_does_not_name_it(self):
        m = self.say("혼자 할 일")[1]
        alone = self.c.start("elm", message=m, title="혼자")["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(alone[2:]),))
        got = self.own(alone, "lark")
        self.assertEqual((got["parent"], got["starts_from"], got["first_started_from"], self.own(alone)), (None, None, None, None))
        self.assertNotIn(alone, self.own(self.base)["children"])

    def test_the_user_takes_back_what_the_assistant_moved_and_the_same_call_does_not_redo_it(self):
        first = self.row(self.trip)
        self.assertTrue(self.by_elm(self.trip, self.project, was=self.base, seen=0)["changed"])
        once = self.dump()
        self.assertFalse(self.by_elm(self.trip, self.project, was=self.base, seen=0)["changed"])
        self.assertEqual(self.dump(), once)
        self.assertTrue(self.row(self.trip)["back"])
        back = self.c.move_back(self.trip, self.row(self.trip)["move"])
        self.assertEqual((back["parent"], back["start"], back["points"]), (first["parent"], first["start"], first["points"]))
        self.refused("그 사이", self.by_elm, self.trip, self.project, was=self.base, seen=0)
        own = self.own(self.trip)
        self.assertEqual((own["last_moved_by"], own["taken_back"], own["parent"]), ("user", True, self.base))
        self.assertEqual([(m.get("by"), m["undone"], m["back"]) for m in self.c.show(self.trip)["moves"]], [("elm", True, False), (None, False, True)])
        self.assertEqual(self.c.show(self.project)["messages"][-1]["moved"], {"chat": self.trip, "here": False, "undone": True, "by": "elm"})

    def test_the_user_and_the_assistant_at_once_move_it_once(self):
        spots = [self.c.start("elm", "x", title="같은 이름")["id"] for _ in range(4)]  # the same name, told apart by number
        done, refused = [], []

        def run(ref, to, me):
            try:
                done.append(self.c.move(ref, to, self.base, 0, me)["changed"])
            except Refused:
                refused.append(ref)
        jobs = [(self.trip, to, me) for to in spots for me in ("elm", "user")] * 2 + [(spots[0], spots[1], "elm"), (spots[1], spots[0], "user")] * 3
        threads = [threading.Thread(target=run, args=j) for j in jobs]
        [t.start() for t in threads], [t.join() for t in threads]
        rows = self.dump()
        self.assertEqual((done.count(True), len(rows["moves"]), len([m for m in rows["messages"] if m[2] == "system"])), (2, 2, 2))
        self.assertEqual(len(done) + len(refused), len(jobs))
        for v in rows["moves"]:  # who is written down is who the message names
            self.assertEqual(next(m[3] for m in rows["messages"] if m[0] == v[5]).startswith("비서가 "), v[-1] == "elm")

    def test_moves_from_before_count_as_the_users(self):
        self.go(self.trip, self.project)
        with closing(self.s._connect()) as db:
            db.executescript("ALTER TABLE moves DROP COLUMN actor")
        old = self.dump()
        Chats(self.s), Chats(self.s)
        now = self.dump()
        self.assertEqual((now["moves"], self.dump("moves")), ([m + ("user",) for m in old["moves"]], {k: v for k, v in old.items() if k != "moves"}))
        with closing(self.s._connect()) as db:  # as the version before writes it, which does not know the column
            db.execute("INSERT INTO moves(chat,was,parent,before,anchor,undoes,at) SELECT chat,parent,was,anchor,before,id,at FROM moves")
        self.assertEqual(self.dump()["moves"][-1][-1], "user")

    def test_a_file_from_before_gets_the_table_and_the_version_before_goes_on_with_it(self):
        self.go(self.trip, self.project)
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE moves")
        rows = self.dump("moves")
        Chats(self.s)
        self.assertEqual(self.dump("moves"), rows)
        self.assertEqual((self.dump()["moves"], self.row(self.trip)["start"]), ([], self.word))


class Shifting(ChatCase):
    """A task belongs to another conversation from now on. What was there before stays there."""

    def setUp(self):
        super().setUp()
        self.base = self.home["elm"]
        self.trip = self.c.start("elm", "여행 이야기", title="여행")["id"]
        self.year = self.c.start("elm", "올해 정리", title="올해")["id"]
        m = self.say("숙소 골라 줘", chat=self.trip)[1]
        self.word = m
        self.task = self.c.reply("elm", self.trip, [m], "맡을게요", "taking", "숙소 고르기", "골라 둠", self.at(5))["task"]["id"]

    def dump(self):
        with closing(self.s._connect()) as db:
            return {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}

    def go(self, to, ref=None, me="elm", **more):
        t = self.c.task(ref or self.task)
        return self.c.shift(t["id"], to, more.get("was", t["chat"]), more.get("turn", t["turn"]), more.get("seen", t["chat_move"]), me)

    def cards(self, ref):
        s = self.c.show(ref)
        return [d["id"] for d in s["decisions"]], [(r["turn"], r["live"]) for r in s["results"]], s["own"]

    def test_only_the_place_changes_and_both_sides_say_so(self):
        below = self.c.register("elm", [self.word], "하위 일", "g", "d", "elm", self.task, next_check=self.at(6))["task"]["id"]
        self.c.say_on_task(self.task, "바다 쪽으로")
        before, inbox, state = self.dump(), self.s.inbox("elm"), self.c.state()
        view = self.c.task(self.task)
        out = self.go(self.year)
        after = self.dump()
        self.assertEqual({t for t in after if after[t] != before[t]}, {"tasks", "messages", "events", "task_moves", "steps", "step_lists", "step_log", "step_homes"})
        diff = [(a["id"], k, a[k], b[k]) for a, b in zip(before["tasks"], after["tasks"]) for k in a if a[k] != b[k]]
        self.assertEqual(diff, [(int(self.task[2:]), "chat", int(self.trip[2:]), int(self.year[2:]))])
        for t, n in (("messages", 2), ("events", 1), ("task_moves", 1)):
            self.assertEqual((after[t][:-n], len(after[t])), (before[t], len(before[t]) + n), t)
        self.assertEqual(out, {"task": self.task, "turn": 1, "chat": self.year, "chat_move": 1, "changed": True})
        left, came = (self.c.show(x)["messages"][-1] for x in (self.trip, self.year))
        self.assertEqual((left["text"], came["text"], left["waiting"], came["waiting"]), ("비서가 ‘숙소 고르기’ 작업을 다른 대화로 옮겼어요.", "비서가 ‘숙소 고르기’ 작업을 여기로 옮겼어요.", False, False))
        link = {"task": self.task, "from": self.trip, "to": self.year, "here": True, "by": "elm"}
        self.assertEqual((left["task_moved"], came["task_moved"]), (link | {"message": came["id"]}, link | {"message": left["id"]}))
        now = self.c.task(self.task)
        self.assertEqual({k for k in now if now[k] != view.get(k)}, {"chat", "chat_move", "history", "home_step", "branch"} | {k for k in now if k == "now" and now[k] != view[k]})
        self.assertEqual((view["branch"]["chat"], now["branch"]["chat"]), (self.trip, self.year))  # the steps shown are those of where it is
        self.assertEqual((now["origin"], now["history"][-1]["from"], now["history"][-1]["to"]), ({"chat": self.trip, "message": self.word}, self.trip, self.year))
        self.assertEqual((self.c.task(below)["chat"], self.s.inbox("elm"), {c["id"]: c["unread"] for c in self.c.state()["chats"]}), (self.trip, inbox, {c["id"]: c["unread"] for c in state["chats"]}))
        self.assertEqual([[t["id"] for t in self.c.read(x)["tasks"]] for x in (self.trip, self.year)], [[below], [self.task]])
        self.assertIn("바다 쪽으로", [m["text"] for m in self.c.read(self.trip, me="elm")["waiting"]])  # still answered where it was said
        self.assertEqual(Hooks(self.s, "https://x.example")._news("elm")[-1]["id"], self.c.read(self.trip)["waiting"][-1]["id"])  # it wakes nobody

    def test_what_was_settled_stays_and_what_comes_is_seen_in_the_new_place(self):
        old = self.c.propose("elm", self.task, "바다?", ["예", "아니요"], "예", "이유")["decision"]["id"]
        self.c.decide(old, "예")
        self.now += 60
        self.c.done("elm", self.task, 1, "completed", "첫 결과")
        self.now += 60
        self.c.act(self.task, 2, "return", "더 싸게")
        was = self.cards(self.trip)
        self.assertEqual(was[:2], ([old], [(1, False)]))
        self.go(self.year)
        self.assertEqual((self.cards(self.trip), self.cards(self.year)), ((*was[:2], []), ([], [], [self.task])))
        new = self.c.propose("elm", self.task, "언제?", ["봄", "가을"], "봄", "이유")["decision"]["id"]  # in the very second of the move
        self.assertEqual((self.cards(self.trip)[0], self.cards(self.year)[0]), ([old], [new]))
        card = next(i for i in self.c.state()["mine"] if i["kind"] == "decision")
        self.assertEqual((card["task"]["chat"], self.c.state()["mine"][0]["decisions"][0]["id"]), (self.year, new) if len(card["decisions"]) == 1 else None)
        self.now += 60
        self.c.say(self.year, "봄이 나을까?")  # talked about where the card is
        self.assertEqual(next(d for d in self.c.show(self.year)["decisions"] if d["id"] == new)["status"], "expired")
        m = self.c.read(self.year, me="elm")["waiting"][-1]["id"]
        self.c.reply("elm", self.year, [m], "네, 봄이요.", "answered")
        last, new = new, self.c.withdraw("elm", new, "다시 물음", options=["봄", "가을"])["new"]["id"]
        self.c.decide(new, "봄")
        q = self.c.contact("elm", "question", "날짜", "며칠이에요?", self.task)
        self.assertEqual((q["chat"], self.c.answer(q["contact"], "사흘")["chat"], self.c.contact("elm", "notice", "진행", "보고 있어요", self.task)["chat"]), (self.year,) * 3)
        self.now += 60
        self.c.done("elm", self.task, self.c.task(self.task)["turn"], "completed", "둘째 결과")
        self.assertEqual((self.cards(self.trip)[1], [live for _, live in self.cards(self.year)[1]]), ([(1, False)], [True]))
        self.now += 60
        self.assertEqual(self.c.say_on_task(self.task, "좋네")["chat"], self.year)
        ended_as_before(self.c, self.task)
        self.assertTrue(self.c.task(self.task)["review_talk"])
        self.c.act(self.task, self.c.task(self.task)["turn"], "review_again")
        self.c.act(self.task, self.c.task(self.task)["turn"], "accept", card=self.c.task(self.task)["review_card"])
        self.assertEqual(self.cards(self.year)[1], [(3, False)] * 2)  # the card that ended and the one that was accepted
        self.assertEqual([d["id"] for d in self.c.task(self.task)["decisions"]], [old, last, new])  # its own page has all of it

    def test_the_cards_of_other_tasks_rest_as_they_did(self):
        """What is meant by words without a name was worked out from what waited in that conversation when they were said."""
        mine = self.c.propose("elm", self.task, "바다?", ["예", "아니요"], "예", "이유")["decision"]["id"]
        both = {}
        for chat in (self.trip, self.year):
            m = self.say("다른 일", chat=chat)[1]
            t = self.c.reply("elm", chat, [m], "네", "taking", "다른 일" + chat, "끝", self.at(9))["task"]["id"]
            both[chat] = self.c.propose("elm", t, "어느 쪽?", ["가", "나"], "가", "이유")["decision"]["id"]
        self.now += 60
        for chat in both:
            self.c.say(chat, "그건 왜?", cards=None if chat == self.trip else [both[chat]])
        self.now += 60
        seen = lambda: {chat: {k: v for k, v in next(d for d in self.c.show(chat)["decisions"] if d["id"] == i).items() if k in ("talk", "unsure", "talked", "why")} for chat, i in both.items()}
        self.c.withdraw("elm", mine, "필요 없음")
        before = seen()
        self.assertEqual([list(v) for v in before.values()], [["unsure"], ["why"]])
        self.go(self.year)
        self.assertEqual(seen(), before)

    def test_what_is_open_with_the_user_keeps_it_where_it_is(self):
        said = lambda why, **more: (self.refused(why, self.go, self.year, **more), self.refused(why, self.go, self.year, me="user", **more))
        d = self.c.propose("elm", self.task, "바다?", ["예", "아니요"], "예", "이유")["decision"]["id"]
        before = self.dump()
        said("정하지 않은 결정")
        self.c.ask(d, "왜?")
        said("정하지 않은 결정")
        self.c.reply("elm", self.trip, [self.c.read(self.trip)["waiting"][-1]["id"]], "그래서요", "answered")
        self.c.decide(d, "예")
        q = self.c.contact("elm", "question", "날짜", "며칠?", self.task)["contact"]
        said("답하지 않은 질문")
        self.c.answer(q, "사흘")
        self.c.done("elm", self.task, 1, "completed", "결과")
        said("확인하는 차례")
        self.c.act(self.task, 2, "accept")
        said("끝난 작업")
        self.assertEqual((self.dump()["task_moves"], before["task_moves"], self.c.task(self.task)["chat"]), ([], [], self.trip))

    def test_where_and_by_whom_it_cannot_go_nothing_is_written(self):
        theirs = self.c.start("lark", "남의 말", title="남의 갈래")["id"]
        other = self.c.give("lark", "남의 일")["task"]
        loose = self.s.create_task("lark", "비서끼리", "g", "d", "elm")["task"]["id"]
        away = self.c.start("elm", "x", title="치운 곳")["id"]
        self.c.change("user", away, archived=True, unanswered=[self.c.read(away)["waiting"][0]["id"]])
        before = self.dump()
        for ref, to, me, why in ((self.task, theirs, "lark", "내가 맡은"), (self.task, self.year, "lark", "내가 맡은"), (other, self.year, "elm", "내가 맡은"), (self.task, theirs, "elm", "lark의 대화"), (self.task, theirs, "user", "맡은 비서"),
                                 (self.task, self.home["lark"], "elm", "lark의 대화"), (self.task, away, "elm", "보관한"), (self.task, away, "user", "보관한"), (self.task, "H-999", "elm", "없는"), ("T-999", self.year, "elm", "없는"), (self.task, "올해", "elm", "형식")):
            with self.subTest(ref=ref, to=to, me=me):
                self.refused(why, self.c.shift, ref, to, self.trip, 1, 0, me)
        self.refused("연결된 대화가 없는", self.c.shift, loose, self.year, self.trip, 1, 0, "elm")
        for more in ({"was": self.year}, {"turn": 2}, {"seen": 3}):
            self.refused("그 사이", self.go, self.year, **more)
        self.names.discard("elm")
        self.refused("등록", self.go, self.year, me="user")
        self.names.add("elm")
        self.assertEqual(self.dump(), before)
        with closing(self.s._connect()) as db:  # it breaks off at the very end: all or nothing
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON task_moves BEGIN SELECT RAISE(ABORT, 'broken'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.go(self.year)
        self.assertEqual(self.dump(), before)

    def test_twice_is_once_and_what_was_taken_back_is_not_redone(self):
        way = (self.task, self.year, self.trip, 1, 0, "elm")
        self.c.shift(*way)
        once = self.dump()
        self.assertFalse(self.c.shift(*way)["changed"])
        self.assertEqual(self.dump(), once)
        self.assertEqual(self.go(self.trip, me="user")["chat"], self.trip)
        self.refused("그 사이", self.c.shift, *way)
        self.assertEqual([(m["task_moved"]["here"], m["task_moved"].get("by")) for m in self.c.show(self.year)["messages"] if "task_moved" in m], [(False, "elm"), (True, None)])
        with closing(self.s._connect()) as db:
            for sql in ("UPDATE task_moves SET chat=1", "DELETE FROM task_moves"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_many_at_once_move_it_once(self):
        spots = [self.c.start("elm", "x", title="같은 이름")["id"] for _ in range(4)]
        done, refused = [], []

        def run(to, me):
            try:
                done.append(self.c.shift(self.task, to, self.trip, 1, 0, me)["changed"])
            except Refused:
                refused.append(to)
        threads = [threading.Thread(target=run, args=(to, me)) for to in spots for me in ("elm", "user")]
        [t.start() for t in threads], [t.join() for t in threads]
        rows = self.dump()
        self.assertEqual((done.count(True), len(done) + len(refused), len(rows["task_moves"]), len([m for m in rows["messages"] if m["sender"] == "system"])), (1, 8, 1, 2))
        self.assertEqual(rows["task_moves"][0]["chat"], int(self.c.task(self.task)["chat"][2:]))

    def test_a_conversation_put_away_stays_so_and_opens_where_the_task_is(self):
        self.c.change("user", self.trip, archived=True, anyway=True, unanswered=[m["id"] for m in self.c.read(self.trip)["waiting"]])
        shut = lambda ref: next(c["archived"] for c in self.c.state()["chats"] if c["id"] == ref)
        self.go(self.year)
        self.assertTrue(shut(self.trip))
        self.c.done("elm", self.task, 1, "completed", "결과")
        self.assertEqual((shut(self.trip), self.cards(self.year)[1]), (True, [(1, True)]))

    def test_the_conversation_it_came_to_never_goes_along_to_another_assistant(self):
        fresh = self.c.start("elm", title="새 갈래", message=self.word)["id"]  # made after the task: nothing else in it, nothing older
        self.go(fresh)
        self.c.say(fresh, "둘만의 이야기")
        self.assertFalse(self.c.task(self.task)["goes_along"])
        self.c.act(self.task, 1, "move", to="lark")
        chats = {c["id"]: c["who"] for c in self.c.state()["chats"]}
        self.assertEqual((chats[fresh], self.c.task(self.task)["chat"]), ("elm", self.home["lark"]))
        self.assertNotIn("둘만의 이야기", str(self.c.read(self.home["lark"], me="lark")))

    def test_a_branch_moved_after_it_takes_the_task_along(self):
        self.go(self.year)
        row = next(c for c in self.c.state()["chats"] if c["id"] == self.year)
        self.c.move(self.year, self.trip, row["parent"], row["move"])
        self.assertEqual((self.c.task(self.task)["chat"], self.c.show(self.year)["own"]), (self.year, [self.task]))
        self.assertEqual(self.go(self.base)["chat"], self.base)

    def test_a_file_from_before_opens_and_goes_on(self):
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE task_moves")
        before = self.dump()
        Chats(self.s), Chats(self.s)
        self.assertEqual(self.dump(), before | {"task_moves": []})
        self.assertTrue(self.go(self.year)["changed"])


class Beginning(ChatCase):
    """A branch that starts from no message: below a conversation, or from a project the user keeps the name of."""

    def setUp(self):
        super().setUp()
        self.base = self.home["elm"]
        self.year = self.c.start("elm", "올해 정리", title="올해")["id"]
        self.trip = self.c.start("elm", "여행 이야기", parent=self.year)["id"]

    def dump(self):
        with closing(self.s._connect()) as db:
            return {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}

    def row(self, ref):
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def away(self, ref):
        return self.c.change("user", ref, archived=True, anyway=True, unanswered=[m["id"] for m in self.c.read(ref)["waiting"]])

    def line(self, ref):
        """What the program says in a conversation about branches that began there."""
        return [m for m in self.c.show(ref)["messages"] if "began" in m]

    def test_the_one_above_shows_where_it_began_and_its_first_words_stay_in_it(self):
        self.away(self.year)
        deep = self.c.start("elm", "바다 쪽 숙소 찾아줘", parent=self.trip, once="k")["id"]
        self.c.start("elm", "바다 쪽 숙소 찾아줘", parent=self.trip, once="k")
        [said] = self.line(self.trip)
        self.assertEqual((said["from"], said["began"], said["threads"], said["waiting"]), ("system", {"chat": deep, "here": True, "text": "바다 쪽 숙소 찾아줘"}, [deep], False))
        r, spot = self.row(deep), {"chat": self.trip, "message": said["id"]}
        self.assertEqual((r["parent"], r["start"], r["points"], r["title"]), (self.trip, said["id"], {"first": spot, "now": None}, "바다 쪽 숙소 찾아줘"))
        self.assertEqual([(m["from"], m["text"]) for m in self.c.show(deep)["messages"]], [("user", "바다 쪽 숙소 찾아줘")])
        self.assertEqual([m["text"] for m in self.dump()["messages"]].count("바다 쪽 숙소 찾아줘"), 1)  # looked up above, never copied
        above = self.c.read(self.trip, me="elm")
        self.assertEqual(([m["text"] for m in above["waiting"]], self.row(self.trip)["unread"]), (["여행 이야기"], 0))  # only its own words wait there
        self.assertEqual((above["recent"][-1]["began"], "바다 쪽" in str(above)), ({"chat": deep, "here": True}, False))
        self.assertEqual([n["id"] for n in Hooks(self.s, "https://x.example")._news("elm")][-1], self.c.read(deep)["waiting"][0]["id"])  # the first words are what wakes it, once
        self.assertEqual(len(Hooks(self.s, "https://x.example")._news("elm")), 3)
        read = self.c.read(deep, me="elm")
        self.assertEqual((read["below"], read["started_from"]["chat"], read["started_from"]["id"], "moved" in read), ({"chat": self.trip, "title": "여행 이야기"}, self.trip, said["id"], False))  # the branch point's own title, as set in setUp
        mine = next(c for c in self.c.mine("elm")["chats"] if c["chat"] == deep)
        self.assertEqual((mine["starts_from"], mine["first_started_from"]), (spot, spot))
        self.assertTrue(self.row(self.year)["archived"])  # what lies further up is left alone
        self.refused("표시에서는", lambda: self.c.start("elm", "x", message=said["id"]))

    def test_it_moves_and_comes_back_like_any_other(self):
        deep = self.c.start("elm", "숙소", parent=self.trip)["id"]
        first = {"chat": self.trip, "message": self.line(self.trip)[0]["id"]}
        here = lambda: (self.row(deep)["points"], self.line(self.trip)[0]["began"]["here"])
        self.c.move(deep, self.base, self.trip, 0, "elm")
        new = self.c.show(self.base)["messages"][-1]
        self.assertEqual(here(), ({"first": first, "now": {"chat": self.base, "message": new["id"]}}, False))
        read = self.c.read(deep, me="elm")
        self.assertEqual((read["moved"]["first_started_from"], "below" in read), (first, False))
        self.c.move(deep, self.year, self.base, self.row(deep)["move"])
        self.c.move_back(deep, self.row(deep)["move"])
        self.assertEqual(here()[0]["now"], {"chat": self.base, "message": new["id"]})
        self.c.move(deep, self.trip, self.base, self.row(deep)["move"])
        self.assertEqual((here()[0]["first"], here()[0]["now"]["chat"], here()[1]), (first, self.trip, False))  # put there again by hand: from that message on
        other = self.c.start("elm", "맛집", parent=self.trip)["id"]
        was = self.row(other)["points"]
        self.c.move(other, self.base, self.trip, 0)
        self.c.move_back(other, self.row(other)["move"])
        self.assertEqual((self.row(other)["points"], self.line(self.trip)[1]["began"]["here"], "moved" in self.c.read(other, me="elm")), (was, True, False))
        self.assertEqual({r["message"] for r in self.dump()["begun"]} & {x for r in self.dump()["moves"] for x in (r["before"], r["anchor"])}, set())  # the version before this one would take it for a move

    def test_put_away_it_stays_where_it_began(self):
        deep = self.c.start("elm", "숙소", parent=self.trip)["id"]
        before = self.line(self.trip)
        out = self.away(deep)
        self.assertEqual(self.line(self.trip), before)
        self.c.change("user", deep, archived=False, put_away=out["put_away"])
        self.assertEqual((self.line(self.trip), self.row(deep)["points"]["first"]["message"]), (before, before[0]["id"]))

    def test_one_from_before_gets_no_line_made_up(self):
        old = self.c.start("elm", "전에 시작한 것", parent=self.trip)["id"]
        with closing(self.s._connect()) as db:  # as the version before left it
            db.execute("UPDATE begun SET message=NULL WHERE chat=?", (int(old[2:]),))
            db.execute("DELETE FROM messages WHERE sender='system' AND chat=?", (int(self.trip[2:]),))
        before = self.dump()
        Chats(self.s), Chats(self.s)
        self.assertEqual((self.dump(), self.line(self.trip), self.row(old)["points"]), (before, [], {"first": None, "now": None}))
        read = self.c.read(old, me="elm")
        self.assertEqual((read["below"]["chat"], "started_from" in read), (self.trip, False))
        self.c.move(old, self.base, self.trip, 0)
        self.assertEqual((self.c.move_back(old, self.row(old)["move"])["parent"], self.row(old)["points"]), (self.trip, {"first": None, "now": None}))

    def test_with_another_assistant_nothing_of_it_is_told_above(self):
        deep = self.c.start("elm", "비밀 이야기", parent=self.trip)["id"]
        task = self.c.reply("elm", deep, [self.c.read(deep)["waiting"][0]["id"]], "네", "taking", "일", "끝", self.at(5))["task"]["id"]
        self.c.act(task, 1, "move", to="lark")
        self.assertEqual(self.row(deep)["who"], "lark")
        self.assertNotIn("비밀", str(self.c.read(self.trip, me="elm")) + str(self.c.mine("elm")))
        read = self.c.read(deep, me="lark")
        self.assertFalse({"started_from", "below"} & set(read))
        self.assertIsNone(next(c for c in self.c.mine("lark")["chats"] if c["chat"] == deep)["first_started_from"])

    def test_words_that_say_nothing_leave_it_a_new_branch_until_some_do(self):
        x = self.c.start("elm", "ㅇㅋ", parent=self.trip)["id"]
        self.assertEqual(self.row(x)["title"], "새 갈래")
        self.assertIn("title_hint", self.c.read(x, me="elm"))
        self.c.say(x, "제주 숙소를 비교하자")
        self.assertEqual(self.row(x)["title"], "새 갈래")
        out = self.c.reply("elm", x, [m["id"] for m in self.c.read(x)["waiting"]], "좋아요, 비교표를 보여 드렸어요.", "answered")
        self.assertIn("title_hint", out)
        self.assertEqual(self.c.change("elm", x, "제주 숙소 비교")["title"], "제주 숙소 비교")
        self.c.change("user", x, "내가 정한 이름")
        self.refused("사용자가 정한", self.c.change, "elm", x, "다른 이름")

    def test_the_same_draft_is_one_branch(self):
        a = self.c.start("elm", "하나", parent=self.trip, once="k1")
        before = self.dump()
        self.assertEqual(self.c.start("elm", "하나", parent=self.trip, once="k1"), a)
        with self.assertRaises(Refused) as e:
            self.c.start("elm", "하나 더", parent=self.trip, once="k1")
        self.assertEqual((e.exception.left, self.dump()), ({"chat": a["id"]}, before))
        self.away(a["id"])
        self.c.start("elm", "하나", parent=self.trip, once="k1")
        self.assertTrue(self.row(a["id"])["archived"])
        self.assertNotEqual(self.c.start("elm", "하나", parent=self.trip, once="k2"), a)

    def test_where_it_cannot_start_nothing_is_written(self):
        p = self.c.project("elm", "갈피")["id"]
        self.away(self.trip)
        before = self.dump()
        for more, why in (({"parent": self.trip}, "보관한"), ({"parent": self.home["lark"]}, "elm의 대화"), ({"parent": "H-999"}, "없는"), ({"project": "P-9"}, "없는"), ({"parent": self.year, "project": p}, "하나만"),
                          ({"parent": self.year, "message": 1}, "하나만")):
            with self.subTest(**more):
                self.refused(why, lambda: self.c.start("elm", "말", **more))
        self.refused("lark의 대화", lambda: self.c.start("lark", "말", project=p))
        self.refused("메시지", lambda: self.c.start("elm", " ", parent=self.year))
        self.names.discard("elm")
        self.refused("등록", lambda: self.c.start("elm", "말", parent=self.year))
        self.names.add("elm")
        self.assertEqual(self.dump(), before)
        for when in ("messages WHEN NEW.sender='system'", "chats", "begun", "messages WHEN NEW.sender='user'"):  # whatever fails, nothing of it is left
            with closing(self.s._connect()) as db:
                db.execute(f"CREATE TRIGGER broken BEFORE INSERT ON {when} BEGIN SELECT RAISE(ABORT, 'broken'); END")
            for more in ({"parent": self.year}, {"project": p}):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.c.start("elm", "말", once="z", **more)
            with closing(self.s._connect()) as db:
                db.execute("DROP TRIGGER broken")
            self.assertEqual(self.dump(), before, when)

    def test_a_project_is_only_a_name_until_it_is_used_and_then_one_branch_at_a_time(self):
        before = self.dump()
        p = self.c.project("elm", "갈피 다듬기")["id"]
        self.assertEqual({t for t, r in self.dump().items() if r != before[t]}, {"projects"})
        mine = lambda: self.c.state()["projects"]
        self.assertEqual(mine(), [{"id": p, "who": "elm", "name": "갈피 다듬기", "parent": self.base, "open": [], "past": [], "guide": ""}])
        one = self.c.start("elm", "첫 이야기", project=p, once="a")["id"]
        self.assertEqual((self.row(one)["title"], self.row(one)["parent"], mine()[0]["open"]), ("갈피 다듬기", self.base, [one]))
        self.refused("사용자가 정한", self.c.change, "elm", one, "다른 이름")
        with self.assertRaises(Refused) as e:
            self.c.start("elm", "또", project=p, once="b")
        self.assertEqual(e.exception.left, {"chat": one})
        self.assertEqual(self.c.start("elm", "첫 이야기", project=p, once="a")["id"], one)  # the same tap, answered late
        task = self.c.reply("elm", one, [self.c.read(one)["waiting"][0]["id"]], "네", "taking", "일", "끝", self.at(5))["task"]["id"]
        self.away(one)
        kept = self.dump()
        two = self.c.start("elm", "새로 시작", project=p, once="c")["id"]
        now = self.dump()
        self.assertEqual([now[t][:len(kept[t])] for t in ("chats", "messages", "tasks")], [kept[t] for t in ("chats", "messages", "tasks")])  # the old one stays away with all that is in it
        self.assertEqual((mine()[0]["open"], mine()[0]["past"], self.c.show(two)["own"], self.c.task(task)["chat"], self.row(two)["title"]), ([two], [one], [], one, "갈피 다듬기"))
        self.assertEqual([m["began"]["chat"] for m in self.line(self.base)], [one, two])  # each began right below the assistant, and says so there
        self.assertNotIn("첫 이야기", str(self.c.read(two, me="elm")))

    def test_changing_or_dropping_a_project_touches_no_branch(self):
        p = self.c.project("elm", "갈피")["id"]
        one = self.c.start("elm", "이야기", project=p)["id"]
        self.refused("이미 있습니다", self.c.project, "elm", "갈피")
        self.c.project("lark", "갈피")  # each assistant has its own
        for up in (self.home["lark"], self.year):  # a page of the version before may still offer a place
            self.refused("이름만", self.c.project, "", "", up, p)
            self.refused("이름만", self.c.project, "elm", "다른 것", up)
        before = {k: v for k, v in self.dump().items() if k != "projects"}
        self.c.project(ref=p, name="갈피 앱", parent=self.base)
        self.assertEqual([(x["name"], x["parent"], x["open"]) for x in self.c.state()["projects"] if x["who"] == "elm"], [("갈피 앱", self.base, [one])])
        self.c.project(ref=p, gone=True)
        self.assertEqual([x["who"] for x in self.c.state()["projects"]], ["lark"])
        self.refused("목록에서 뺀", lambda: self.c.start("elm", "x", project=p))
        other = self.c.project("elm", "갈피 앱")["id"]
        self.refused("이미 있습니다", lambda: self.c.project(ref=p, gone=False))
        self.c.project(ref=other, gone=True), self.c.project(ref=p, gone=False)
        self.assertEqual({k: v for k, v in self.dump().items() if k != "projects"}, before)

    def guide(self, ref, me="elm"):
        return self.c.read(ref, me=me).get("project", {}).get("guide")

    def test_a_guide_goes_along_with_the_project_and_what_hangs_below_it_now(self):
        p, q = self.c.project("elm", "이사", guide=" 비용은 표로 ")["id"], self.c.project("elm", "여행 책")["id"]
        one, two = self.c.start("elm", "견적부터", project=p)["id"], self.c.start("elm", "목차", project=q)["id"]
        words = len(self.dump()["messages"])
        got = self.c.read(one, me="elm")["project"]
        self.assertEqual((got["name"], got["written_by"], got["guide"], set(got)), ("이사", "user", "비용은 표로", {"name", "written_by", "guide", "next"}))
        self.assertIn("승인이 아니므로", got["next"])
        kid = self.c.start("elm", "업체 비교", parent=one)["id"]
        said = self.c.start("elm", "", message=self.c.show(one)["messages"][0]["id"], title="말에서")["id"]
        self.assertEqual([self.guide(x) for x in (kid, said, self.trip, self.base, two)], ["비용은 표로", "비용은 표로", None, None, None])
        self.assertNotIn("비용은 표로", str([self.c.read(x, me="elm") for x in (two, self.trip, self.base)]) + str(self.c.mine("elm")) + str(self.c.waiting("elm")))
        self.assertEqual([self.guide(one, None), "project" in self.c.read(one, before=99999, me="elm")], [None, False])  # nobody else, and not with every page further back
        self.refused("내 대화가 아닙니다", self.c.read, one, me="lark")
        self.assertNotIn("비용은 표로", str([self.c.show(x) for x in (one, kid, self.base)]))  # nothing in the conversations themselves
        self.assertEqual(len(self.dump()["messages"]), words + 2)
        marked = lambda: {c["id"] for c in self.c.state()["chats"] if c.get("guided") == p}
        self.assertEqual(marked(), {one, kid, said})
        self.c.project(ref=q, guide="두 쪽씩")
        self.c.move(kid, two, one, 0)  # where it is now counts, not where it began
        self.assertEqual((self.guide(kid), self.c.read(kid, me="elm")["project"]["name"], marked()), ("두 쪽씩", "여행 책", {one, said}))
        self.c.move(one, two, self.base, 0)  # the project's own branch stays the project's
        self.assertEqual((self.guide(one), self.guide(said)), ("비용은 표로", "비용은 표로"))
        self.c.project(ref=p, guide="")
        self.assertEqual((self.guide(one), self.guide(said)), (None, None))  # and none of the other comes in its place
        self.c.move(kid, self.trip, two, self.row(kid)["move"])
        self.assertIsNone(self.guide(kid))
        self.away(two)
        self.assertEqual(self.guide(two), "두 쪽씩")

    def test_a_guide_is_what_is_written_now_and_only_that(self):
        p = self.c.project("elm", "이사", guide="처음 글")["id"]
        one = self.c.start("elm", "견적", project=p)["id"]
        news = lambda: Hooks(self.s, "https://x.example")._news("elm")
        before, still = news(), {k: v for k, v in self.dump().items() if k not in ("projects", "reads")}
        self.c.project(ref=p, name="이사 준비")  # a page that knows of no guide takes none away
        self.assertEqual(self.c.read(one, me="elm")["project"]["guide"], "처음 글")
        self.c.project(ref=p, guide="고친 글\r\n<b>둘째 줄</b>", was="처음 글")
        self.assertEqual(self.guide(one), "고친 글\n<b>둘째 줄</b>")
        self.refused("그 사이", lambda: self.c.project(ref=p, guide="늦은 글", was="처음 글"))
        self.c.project(ref=p, guide="고친 글\n<b>둘째 줄</b>", was="처음 글")  # the same tap twice
        self.refused("최대 1000자", lambda: self.c.project(ref=p, guide="가" * 1001))
        self.refused("토큰", lambda: self.c.project(ref=p, guide="Bearer " + "a" * 30))
        self.c.project(ref=p, guide="가" * 1000)
        self.assertEqual(len(self.guide(one)), 1000)
        self.assertNotIn("처음 글", str(self.dump()))  # no earlier wording is kept
        self.c.project(ref=p, gone=True)
        self.assertIsNone(self.guide(one))
        self.assertFalse(any("guided" in c for c in self.c.state()["chats"]))
        self.c.project("elm", "이사 준비")  # the same name again is another project, which starts with none
        self.assertEqual([x["guide"] for x in self.c.state()["projects"]], [""])
        self.c.project(ref=self.c.state()["projects"][0]["id"], gone=True)
        self.c.project(ref=p, gone=False)
        self.assertEqual(len(self.guide(one)), 1000)
        self.assertEqual((news(), {k: v for k, v in self.dump().items() if k not in ("projects", "reads")}), (before, still))  # wakes nobody and touches nothing else

    def test_a_guide_is_not_for_the_next_assistant(self):
        p = self.c.project("elm", "이사", guide="비용은 표로")["id"]
        one = self.c.start("elm", "견적", project=p)["id"]
        kid = self.c.start("elm", "업체", parent=one)["id"]
        task = self.c.reply("elm", kid, [self.c.read(kid)["waiting"][0]["id"]], "네", "taking", "일", "끝", self.at(5))["task"]["id"]
        self.c.act(task, 1, "move", to="lark")
        self.refused("내 대화가 아닙니다", self.c.read, one, me="lark")
        for x in (kid, self.home["lark"]):  # the branch of nothing but the task went with it
            self.assertIsNone(self.guide(x, "lark"))
        self.assertNotIn("비용은", str(self.s.get(task)) + str(self.c.about(task)))

    def test_a_file_from_before_guides_gets_an_empty_one(self):
        p = self.c.project("elm", "이사")["id"]
        one = self.c.start("elm", "견적", project=p)["id"]
        with closing(self.s._connect()) as db:
            db.execute("ALTER TABLE projects DROP COLUMN guide")
        before = self.dump()
        Chats(self.s), Chats(self.s)
        self.assertEqual(self.dump(), before | {"projects": [r | {"guide": ""} for r in before["projects"]]})
        self.assertNotIn("project", self.c.read(one, me="elm"))

    def test_a_project_with_a_place_from_before_keeps_it_unused(self):
        p = self.c.project("elm", "갈피")["id"]
        old = self.c.start("elm", "전에", project=p)["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE projects SET parent=?", (int(self.year[2:]),))
            db.execute("UPDATE chats SET parent=? WHERE id=?", (int(self.year[2:]), int(old[2:])))
        self.away(self.year)
        Chats(self.s)
        self.assertEqual((self.c.state()["projects"][0]["parent"], self.c.state()["projects"][0]["open"], self.row(old)["parent"]), (self.base, [old], self.year))
        self.c.project(ref=p, name="갈피 앱")
        self.assertEqual((self.dump()["projects"][0]["parent"], self.row(old)["parent"]), (int(self.year[2:]), self.year))  # nothing is moved or written over
        self.away(old)
        self.assertEqual(self.row(self.c.start("elm", "이제", project=p)["id"])["parent"], self.base)

    def test_many_at_once_make_one(self):
        p, out = self.c.project("elm", "갈피")["id"], []

        def run(once, text):
            try:
                out.append(self.c.start("elm", text, project=p, once=once)["id"])
            except Refused as e:
                out.append(e.left["chat"])
        threads = [threading.Thread(target=run, args=a) for a in [("a", "하나")] * 5 + [("b", "둘")] * 5]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((len(out), len(set(out)), len(self.dump()["begun"])), (10, 1, 2))  # the other is the one from setUp
        self.assertEqual(len(self.line(self.base)), 1)

    def test_a_file_from_before_opens_and_goes_on(self):
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE begun; DROP TABLE projects")
        before = self.dump()
        Chats(self.s), Chats(self.s)
        self.assertEqual(self.dump(), before | {"begun": [], "projects": []})
        with closing(self.s._connect()) as db:  # and one of the version that had no line yet
            db.executescript("DROP INDEX begun_message; ALTER TABLE begun DROP COLUMN message; INSERT INTO begun(chat,once) VALUES(4,'old')")
        Chats(self.s), Chats(self.s)
        self.assertEqual(self.dump(), before | {"begun": [{"chat": 4, "once": "old", "project": None, "message": None}], "projects": []})


class Tracking(ChatCase):
    """Work that only keeps an eye on something, because somebody said so, does not hold its branch open."""

    def setUp(self):
        super().setUp()
        self.side = self.c.start("elm", "새 소식 나오면 알려 줘", title="소식")["id"]
        self.t = self.add("소식 지켜보기", 24 * 90)
        self.new = self.c.open("elm", "새 소식")["id"]

    def add(self, title, hours=3):
        waiting = [m["id"] for m in self.c.read(self.side)["waiting"]]
        if not waiting:
            waiting = [self.say(title, chat=self.side)[1]]
        return self.c.reply("elm", self.side, waiting, "맡을게요", "taking", title, "끝", self.at((self.now - self.at(0).timestamp()) / HOUR + hours))["task"]["id"]

    def turn(self, ref=None):
        return self.c.task(ref or self.t)["turn"]

    def mark(self, on=True, me=USER, ref=None):
        return self.c.track(ref or self.t, self.turn(ref), on, me)

    def row(self, ref=None):
        return next(c for c in self.c.state()["chats"] if c["id"] == (ref or self.side))

    def left(self, me=USER):
        """Legacy user warnings and assistant readback; assistants cannot archive."""
        if me != USER:
            read = next(c for c in self.c.mine(me)["chats"] if c["chat"] == self.side)["archive"]
            self.refused("사용자만", self.c.change, me, self.side, archived=True)
            blockers = read["blockers"][1:]
            words = next((b["messages"] for b in blockers if "messages" in b), [])
            tasks = next((b["tasks"] for b in blockers if "tasks" in b), [])
            return {"waiting": len(words)} if words else ({"tasks": len(tasks), "questions": 0, "below": 0} if tasks else None)
        before = self.dump("events")
        try:
            out = self.c.change(me, self.side, archived=True)
        except Refused as e:
            self.assertEqual(self.dump("events"), before)
            return e.left
        self.c.change(USER, self.side, archived=False, **({"put_away": out["put_away"]} if me == USER else {}))
        self.assertEqual(self.dump("events"), before)
        return None

    def both(self):
        return self.left(), self.left("elm")

    def dump(self, *without):
        with closing(self.s._connect()) as db:
            return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall() if t not in without}

    WORK = {"tasks": 1, "questions": 0, "below": 0}

    def test_only_what_somebody_said_counts(self):
        self.assertEqual(self.both(), (self.WORK, self.WORK))  # months away and called so in its title: nothing is guessed from that
        before = self.dump("events", "kinds")
        for me in (USER, "elm"):
            out = self.mark(me=me)
            self.assertEqual((out["changed"], out["tracking"], self.mark(me=me)["changed"]), (True, True, False))
            self.assertEqual(self.both(), (None, None))
            self.mark(False, "elm")  # an assistant may always say it is more than that
            self.assertEqual(self.both(), (self.WORK, self.WORK))
        self.assertEqual(self.dump("events", "kinds"), before)  # turn, times, words and place are as they were
        self.assertEqual([(e["actor"], e["action"]) for e in self.s.get(self.t)["history"]][-4:], [("user", "추적으로 표시"), ("elm", "일반 작업으로 표시"), ("elm", "추적으로 표시"), ("elm", "일반 작업으로 표시")])

    def test_marking_is_no_news_and_no_progress(self):
        hooks, seen = Hooks(self.s, "https://x.example"), self.c.task(self.t)["moved_at"]
        before = hooks._news("elm")
        self.now += 600
        self.mark(me="elm")
        self.assertEqual((hooks._news("elm"), self.c.task(self.t)["moved_at"]), (before, seen))

    def test_who_may_say_so(self):
        self.refused("내가 맡은", self.mark, me="lark")
        self.refused("차례가 바뀌어", self.c.track, self.t, 9, True, "elm")
        self.mark(), self.mark(False)
        before = self.rows()
        self.refused("사용자가 일반 작업으로", self.mark, me="elm")
        self.assertEqual(self.rows(), before)
        self.mark()
        self.assertEqual(self.left("elm"), None)
        self.refused("elm의 대화", self.c.change, "lark", self.side, archived=True)
        self.refused("기본 대화", self.c.change, "elm", self.home["elm"], archived=True)

    def test_other_work_beside_it_is_asked_about_as_before(self):
        self.mark()
        other = self.add("예약")
        self.assertEqual(self.both(), (self.WORK, self.WORK))
        self.mark(ref=other)
        self.assertEqual(self.both(), (None, None))
        self.mark(False, ref=other)
        out = self.c.change(USER, self.side, archived=True, anyway=True)
        self.assertEqual((out["changed"], out["tracking"]), (True, 1))
        self.assertEqual({t["id"] for t in self.c.state()["moving"]}, {self.t, other})  # both go on, and are seen

    def test_what_waits_for_the_user_is_asked_about(self):
        self.mark()
        self.c.propose("elm", self.t, "자리", ["창가", "안쪽"], "", "이유")
        self.assertEqual(self.both(), (self.WORK, self.WORK))
        self.c.ask("D-1", "무슨 차이야?")  # it rests, and is still not decided
        self.assertEqual((self.left().get("waiting"), self.left("elm").get("waiting")), (1, 1))
        self.c.reply("elm", self.side, [self.c.read(self.side)["waiting"][0]["id"]], "경치요", "answered")
        self.assertEqual(self.left(), self.WORK)
        self.c.withdraw("elm", "D-1", "필요 없음")
        self.assertEqual(self.both(), (None, None))
        self.c.contact("elm", "question", "계속", "계속 볼까요?", self.t)
        self.assertEqual(self.both(), (self.WORK | {"questions": 1}, self.WORK))
        self.c.answer("C-1", "응")
        self.assertEqual(self.left()["waiting"], 1)  # words nobody answered yet, whatever the work is
        self.c.reply("elm", self.side, [m["id"] for m in self.c.read(self.side)["waiting"]], "네", "answered")
        self.assertEqual(self.both(), (None, None))

    def test_a_result_ends_it(self):
        self.mark()
        self.c.done("elm", self.t, 1, "completed", "나왔어요")
        self.assertEqual((self.left(), self.c.task(self.t)["tracking"]), (self.WORK, False))
        self.refused("차례가 바뀌어", self.mark)
        self.c.act(self.t, 2, "return", "가격도 알아봐 줘")
        self.s.ack("elm", self.t, 3, self.at(5))
        self.assertEqual(self.both(), (self.WORK, self.WORK))  # sent back: something to do now
        self.mark(me="elm")
        self.assertEqual(self.both(), (None, None))
        self.c.done("elm", self.t, 3, "completed", "함")
        self.c.act(self.t, 4, "accept")
        self.refused("이미 끝난", self.c.track, self.t, 4, True)
        self.c.act(self.t, 4, "reopen", "다시 봐 줘")
        self.s.ack("elm", self.t, 5, self.at(5))
        self.assertEqual(self.left(), self.WORK)

    def test_its_time_running_out_changes_nothing_and_a_turn_nobody_took_does(self):
        self.mark()
        due = self.at(24 * 90).timestamp()
        for self.now in (int(due) - 1, int(due), int(due) + 1, int(due) + 90 * 86400):
            self.assertEqual(self.both(), (None, None), self.now - due)
        self.c.change(USER, self.side, archived=True)
        self.assertEqual([x["task"]["id"] for x in self.c.state()["stalled"]], [self.t])  # late is late, wherever its branch is
        self.c.change(USER, self.side, archived=False)
        self.c.act(self.t, 1, "nudge")
        self.assertEqual(self.left(), self.WORK)
        self.s.ack("elm", self.t, 2, self.at(24 * 365))
        self.assertEqual(self.left(), None)
        self.names.discard("elm")
        self.assertEqual(self.left(), self.WORK)  # nobody is left to keep an eye on it

    def test_with_another_assistant_it_counts_once_taken(self):
        self.mark()
        self.c.act(self.t, 1, "move", to="lark")
        self.refused("내가 맡은", self.c.track, self.t, 2, False, "elm")
        self.assertEqual((self.c.task(self.t)["chat"], self.row()["who"]), (self.side, "lark"))  # nothing else was said in it, so it went along
        self.assertEqual((self.left(), self.left("lark")), (self.WORK, self.WORK))
        self.s.ack("lark", self.t, 2, self.at(5))
        self.assertEqual((self.left(), self.left("lark")), (None, None))

    def test_news_goes_where_the_user_wanted_it_and_else_home(self):
        self.mark()
        away = lambda: (self.row()["archived"], self.row(self.new)["archived"])
        put = lambda: [self.c.change(USER, x, archived=True) for x in (self.side, self.new)]
        put()
        out = self.c.contact("elm", "notice", "출시", "나왔어요", self.t, chat=self.new)
        self.assertEqual((out["chat"], away(), self.row(self.new)["unread"]), (self.new, (True, False), 1))
        said = self.c.show(self.new)["messages"][-1]
        self.assertEqual((said["task"], self.c.task(self.t)["chat"], self.s.get(out["contact"])["ref"]), (self.t, self.side, self.t))  # still tied to it, and it stays where it is watched
        self.c.seen(self.new, 1 << 40), put()
        self.assertEqual((self.c.contact("elm", "notice", "값", "내렸어요", self.t)["chat"], away()), (self.side, (False, True)))
        put()
        self.assertEqual((self.c.contact("elm", "question", "더", "더 볼까요?", self.t, chat=self.new)["chat"], away()), (self.side, (False, True)))  # what is asked stays with the work
        self.refused("내 대화에만", self.c.contact, "lark", "notice", "남", "말", self.t, chat=self.new)
        self.mark(False)
        self.assertEqual(self.c.contact("elm", "notice", "또", "또 내렸어요", self.t, chat=self.new)["chat"], self.side)

    def test_a_watch_and_what_comes_out_of_it_stay_as_they_were(self):
        w = self.s.start_watch("elm", "값", "https://x.example", "내림", 60, self.at(48))["watch"]
        self.mark()
        self.assertEqual(self.both(), (None, None))
        self.assertEqual({k: v for k, v in self.s.get(w["id"]).items() if k in w}, w)
        made = self.s.report_check("elm", w["id"], True, event="내림", action_needed="알리기")["task"]["id"]
        self.refused("W-", self.c.track, made, 1, True, "elm")
        self.assertIsNone(self.c.task(made)["tracking"])
        self.c.contact("elm", "notice", "값", "내렸어요", made, chat=self.side)
        self.assertEqual((self.c.task(made)["chat"], self.both()), (None, (None, None)))  # work between assistants belongs to no branch, as before

    def test_it_stays_marked_when_it_moves_and_a_branch_below_still_counts(self):
        self.mark()
        t = self.c.task(self.t)
        self.c.shift(self.t, self.new, t["chat"], t["turn"], t["chat_move"], "elm")
        self.refused("사용자만", self.c.change, "elm", self.new, archived=True)
        self.assertTrue(self.c.change(USER, self.new, archived=True)["archived"])
        self.c.change(USER, self.new, archived=False)
        child = self.c.start("elm", "아래", parent=self.new)["id"]
        self.refused("사용자만", self.c.change, "elm", self.new, archived=True)
        self.assertTrue(self.c.change(USER, self.new, archived=True)["archived"])
        self.assertEqual((next(c for c in self.c.state()["chats"] if c["id"] == child)["archived"], next(c for c in self.c.state()["chats"] if c["id"] == child)["parent"]), (False, self.new))
        self.c.change(USER, self.new, archived=False)
        self.assertEqual(self.c.change(USER, self.new, archived=True)["below"], 1)

    def test_a_result_in_the_same_moment_is_never_put_away_unseen(self):
        for i in range(30):
            self.t = self.add(f"일 {i}")
            self.mark()
            gate, out = threading.Barrier(2), []

            def put():
                gate.wait()
                try:
                    out.append(self.c.change(USER, self.side, archived=True)["changed"])
                except Refused as e:
                    out.append(e.left["tasks"])

            def done():
                gate.wait()
                self.c.done("elm", self.t, 1, "completed", "함")
            threads = [threading.Thread(target=f) for f in (put, done)]
            [t.start() for t in threads], [t.join() for t in threads]
            self.assertFalse(self.row()["archived"], out)
            self.c.act(self.t, 2, "accept")
            if i == 0:
                self.c.act("T-1", 1, "stop"), self.c.reply("elm", self.side, [self.c.read(self.side)["waiting"][0]["id"]], "", "noted")

    def test_a_file_from_before_opens_with_nothing_marked(self):
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE kinds")
        before = self.dump()
        Chats(self.s), Chats(self.s)
        self.assertEqual(self.dump(), before | {"kinds": []})
        self.assertEqual(self.left(), self.WORK)


class OlderFiles(ChatCase):
    """A file made before a conversation could start from a message."""

    def setUp(self):
        super().setUp()
        self.side = self.c.open("elm", "여행")["id"]
        self.ref = self.take()["id"]
        self.chat = self.c.say_on_task(self.ref, "어때?")["chat"]
        with closing(self.s._connect()) as db:
            db.executescript("DROP TRIGGER anchor_stays; DROP INDEX chats_anchor; DROP INDEX chats_parent; DROP INDEX tasks_chat; ALTER TABLE chats DROP COLUMN anchor;"
                             "ALTER TABLE chats DROP COLUMN auto; ALTER TABLE chats DROP COLUMN parent; ALTER TABLE tasks DROP COLUMN chat;")
            self.old = db.execute("INSERT INTO chats(who,title,task,created_at) VALUES('elm','보고서 정리',1,5)").lastrowid  # its own conversation, as every task had
            db.execute("UPDATE messages SET chat=? WHERE text='어때?'", (self.old,))

    def dump(self):
        with closing(self.s._connect()) as db:
            keep = lambda t: ",".join(c["name"] for c in db.execute(f"PRAGMA table_info({t})") if (t, c["name"]) not in {("chats", "anchor"), ("chats", "auto"), ("chats", "parent"), ("tasks", "chat")})
            return {t: [tuple(r) for r in db.execute(f"SELECT {keep(t)} FROM {t}")] for t in ("chats", "messages", "tasks", "events", "decisions", "asked", "reads")}

    def test_it_opens_with_everything_as_it_was(self):
        before = self.dump()
        for make in (lambda: Hooks(self.s, "https://x.example"), lambda: Chats(self.s), lambda: Chats(self.s)):
            make()
        self.assertEqual(self.dump(), before)
        rows = {c["id"]: c for c in self.c.state()["chats"]}
        own = f"H-{self.old}"
        self.assertEqual([rows[c]["parent"] for c in (own, self.side, self.home["elm"])], [self.home["elm"], self.home["elm"], None])
        self.assertEqual((self.c.task(self.ref)["chat"], rows[own]["start"], [m["text"] for m in self.c.show(own)["messages"]]), (own, 1, ["어때?"]))
        for ref in (self.side, own):  # who chose these names is not known, so they are the user's
            with self.assertRaisesRegex(Refused, "사용자가 정한"):
                self.c.change("elm", ref, "다듬은 이름")
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chats WHERE anchor IS NOT NULL OR auto").fetchone()[0], 0)

    def test_what_the_old_version_adds_later_is_put_in_place_at_the_next_start(self):
        Chats(self.s)
        with closing(self.s._connect()) as db:
            side = db.execute("INSERT INTO chats(who,title,created_at,anchor) VALUES('elm','새 것',9,1)").lastrowid
            db.execute("UPDATE tasks SET chat=NULL")
        Chats(self.s)
        with closing(self.s._connect()) as db:
            self.assertEqual((db.execute("SELECT parent FROM chats WHERE id=?", (side,)).fetchone()[0], db.execute("SELECT chat FROM tasks").fetchone()[0]), (1, self.old))


class TakenBack(ChatCase):
    """An assistant takes back what it asked of the user: no answer, no acceptance, no end of anything."""

    def handed(self, outcome="completed"):
        t = self.take()["id"]
        self.c.done("elm", t, 1, outcome, "표를 채움", ["기록"], ["표 세 개"], "맞으면")
        return t

    def back(self, ref, me="elm", why="이미 필요 없음", **more):
        if ref.startswith("T"):
            more = {"turn": 2, "next_action": "다시 채우기", "next_check": self.at((self.now - self.at(0).timestamp()) / HOUR + 3)} | more
        return self.c.withdraw_request(me, ref, why, **more)

    def same(self, words, call, *args, **more):
        before = self.rows()
        self.refused(words, call, *args, **more)
        self.assertEqual(self.rows(), before)

    def test_a_question_taken_back_is_over_and_nothing_else_changes(self):
        t = self.take()["id"]
        self.c.contact("elm", "question", "색", "무슨 색?", ref=t)
        chat, task, messages = self.home["elm"], self.s.get(t), self.c.show(self.home["elm"])["messages"]
        self.assertEqual((self.kinds("mine"), self.c.task(t)["to_answer"]), (["question"], 1))
        out = self.back("C-1")
        self.assertEqual((out["withdrawn"], out["question"]["status"], out["question"]["answer"], out["question"]["text"], out["question"]["why"]), (True, "withdrawn", None, "무슨 색?", "이미 필요 없음"))
        self.assertEqual((self.kinds("mine"), self.c.task(t)["to_answer"], self.s.inbox("elm")["my_open_questions"]), ([], 0, []))
        now = self.s.get(t)
        self.assertEqual({k: v for k, v in now.items() if k != "history"}, {k: v for k, v in task.items() if k != "history"})
        self.assertEqual((now["history"][:-1], now["history"][-1]["action"]), (task["history"], "기록"))
        shown = self.c.show(chat)
        self.assertEqual((shown["messages"], shown["questions"], shown["ended_questions"], [q["id"] for q in shown["withdrawn_questions"]]), (messages, [], [], ["C-1"]))
        whole = self.s.get("C-1")["history"]
        self.assertEqual([(e["actor"], e["action"], e.get("text"), e.get("reason")) for e in whole], [("elm", "질문", "무슨 색?", None), ("elm", "거둠", None, "이미 필요 없음")])
        before = self.rows()
        self.assertFalse(self.back("C-1", why="다른 이유")["withdrawn"])
        self.assertEqual(self.rows(), before)
        self.same("거둔 질문", self.c.answer, "C-1", "파랑")
        self.same("거둔 질문", self.c.ask, "C-1", "왜?")
        for who in ("elm", "lark"):
            self.same("거둔 질문", self.s.record_answer, who, "C-1", "파랑")
            self.same("거둔 질문", self.s.record_answer, who, "C-1", not_delivered=True)
        self.assertTrue(self.c.contact("elm", "question", "색", "그래도, 무슨 색?", ref=t)["proceed"])  # it was never answered, so it can be asked again
        self.assertEqual(self.kinds("mine"), ["question"])

    def test_only_my_own_question_that_still_waits(self):
        t = self.take()["id"]
        self.c.contact("elm", "question", "은밀한 색", "무슨 색?", ref=t)
        for call in (lambda: self.back("C-1", "lark"), lambda: self.back(t, "lark")):
            with self.assertRaises(Refused) as no:
                call()
            self.assertNotRegex(str(no.exception), "은밀|elm|보고서")
        self.same("검수 요청\\(T-\\)을 거둘 때만", self.back, "C-1", turn=1)
        self.same("적어 주세요", self.back, "C-1", why=" ")
        self.same("없는 기록", self.back, "C-9")
        self.same("withdraw_decision", self.back, "D-1")
        self.c.answer("C-1", "파랑")
        self.same("이미 답이", self.back, "C-1")
        self.c.contact("elm", "notice", "소식", "알림")
        self.same("질문만", self.back, "C-2")
        self.c.contact("elm", "question", "크기", "얼마나?", ref=t)
        self.c.done("elm", t, 1, "completed", "함")
        self.c.act(t, 2, "accept")
        self.same("이미 끝난 일", self.back, "C-3")

    def test_what_was_asked_back_about_it_still_waits_for_its_reply(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        self.c.ask("C-1", "무엇의 색?")
        self.back("C-1")
        m = self.c.read(self.home["elm"])["waiting"][0]
        self.assertEqual(m["asks_about"], "C-1")
        self.c.reply("elm", self.home["elm"], [m["id"]], "표의 색이었어요. 이제 필요 없어요.", "answered")
        self.assertEqual((self.kinds("mine"), self.c.read(self.home["elm"])["waiting"]), ([], []))

    def test_a_review_taken_back_goes_on_in_my_turn(self):
        for outcome in ("completed", "not_completed"):
            with self.subTest(outcome):
                t = self.handed(outcome)
                self.assertEqual(self.kinds("mine"), ["result"])
                messages = self.c.show(self.home["elm"])["messages"]
                out = self.back(t)["task"]
                self.assertEqual((out["state"], out["turn"], out["holder"], out["role"], out["worker"], out["requester"], out["acked"], out["next_action"]), ("open", 3, "elm", "worker", "elm", "user", True, "다시 채우기"))
                self.assertIsNotNone(out["next_check"])
                self.assertEqual((self.kinds("mine"), self.c.task(t)["view"]), ([], "doing"))
                shown = self.c.show(self.home["elm"])
                self.assertEqual(shown["messages"], messages)
                r = next(r for r in shown["results"] if r["task"] == t)
                self.assertEqual((r["verdict"], r["live"], r["summary"], r["evidence"], r["check"], r["why"]), ("withdrawn", False, "표를 채움", ["기록"], ["표 세 개"], "이미 필요 없음"))
                done, gone = [e for e in self.s.get(t)["history"] if e["action"] in ("끝냄", "거둠")]
                self.assertEqual((done["summary"], done["outcome"], gone["actor"], gone["reason"], gone["next_action"]), ("표를 채움", outcome, "elm", "이미 필요 없음", "다시 채우기"))
                before = self.rows()
                self.assertFalse(self.back(t)["withdrawn"])
                self.assertTrue(self.c.done("elm", t, 1, outcome, "표를 채움")["already_done"])
                self.assertEqual(self.rows(), before)
                self.same("상황이 바뀌", self.c.act, t, 2, "accept")
                self.same("보내지 않았습니다", self.c.act, t, 2, "return", "이렇게 고쳐 줘")
                self.c.done("elm", t, 3, "completed", "다시 채움")
                self.assertEqual([(r["summary"], r["verdict"], r["live"]) for r in self.c.show(self.home["elm"])["results"] if r["task"] == t], [("표를 채움", "withdrawn", False), ("다시 채움", None, True)])
                self.c.act(t, 4, "accept")
                self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_only_the_latest_review_of_my_own_task_while_the_user_has_it(self):
        t = self.take()["id"]
        self.same("검수할 차례", self.back, t, turn=1)
        self.c.done("elm", t, 1, "completed", "함")
        self.same("내가 맡은", self.back, t, "lark")
        self.same("차례가 바뀌", self.back, t, turn=1)
        self.same("차례가 바뀌", self.back, t, turn=3)
        for less in ({"turn": None}, {"next_action": ""}, {"next_check": None}):
            self.same("모두 적어", self.back, t, **less)
        self.same("지금보다 뒤", self.back, t, next_check=self.at(-1))
        self.c.act(t, 2, "return", "고쳐 줘")
        self.same("차례가 바뀌", self.back, t)
        self.c.done("elm", t, 3, "completed", "고침")
        self.c.act(t, 4, "accept")
        self.same("이미 끝난", self.back, t, turn=4)
        other = self.s.create_task("lark", "비서끼리", "g", "d", "elm", review=True)["task"]["id"]
        self.s.done("elm", other, 1, "completed", "함")
        self.same("사용자가 검수할", self.back, other)

    def test_after_the_work_went_to_another_the_one_before_cannot(self):
        t = self.handed()
        self.c.act(t, 2, "move", to="lark")
        self.same("내가 맡은", self.back, t)
        self.s.done("lark", t, 3, "completed", "함")
        self.same("내가 맡은", self.back, t, turn=4)
        self.assertTrue(self.back(t, "lark", turn=4)["withdrawn"])

    def test_it_wakes_nobody_and_opens_no_branch(self):
        t = self.handed()
        self.c.contact("elm", "question", "색", "무슨 색?")
        chat = self.c.open("elm", title="곁")["id"]
        self.c.contact("elm", "question", "크기", "얼마나?", chat=chat)
        self.c.change(USER, chat, archived=True, anyway=True)
        unread = lambda: [(c["id"], c["unread"], c["archived"]) for c in self.c.state()["chats"]]
        hooks = Hooks(self.s, "https://x.example")
        before, news = unread(), [tuple(n) for n in hooks._news("elm")]
        self.back("C-1"), self.back("C-2"), self.back(t)
        self.assertEqual((unread(), [tuple(n) for n in hooks._news("elm")]), (before, news))

    def test_the_user_and_the_assistant_at_once_leave_one_of_the_two(self):
        for i in range(6):
            self.c.contact("elm", "question", f"색 {i}", "무슨 색?")
            q, t, start, went = f"C-{i + 1}", self.handed(), threading.Barrier(4), []

            def go(name, call):
                start.wait()
                try:
                    call()
                    went.append(name)
                except Refused:
                    pass
            all_ = [threading.Thread(target=go, args=a) for a in (("said", lambda: self.c.answer(q, "파랑")), ("gone", lambda: self.back(q)),
                                                                  ("accepted", lambda: self.c.act(t, 2, "accept")), ("back", lambda: self.back(t)))]
            [x.start() for x in all_], [x.join() for x in all_]
            self.assertEqual(len(went), 2)
            self.assertEqual(self.s.get(q)["status"], "answered" if "said" in went else "withdrawn")
            self.assertEqual(self.s.get(t)["state"], "closed" if "accepted" in went else "open")
            self.assertEqual("said" in went, "gone" not in went)
            self.assertEqual("accepted" in went, "back" not in went)

    def test_a_file_from_before_gets_its_place_for_it_and_keeps_everything(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        with closing(self.s._connect()) as db:
            db.execute("ALTER TABLE contacts DROP COLUMN gone_at"), db.execute("ALTER TABLE contacts DROP COLUMN gone_why")
        for _ in range(2):  # and again at the next start
            self.s = Store(self.s.path, self.s.members, self.s.clock)
            self.c = Chats(self.s)
        self.assertEqual((self.s.get("C-1")["status"], self.kinds("mine")), ("open", ["question"]))
        self.assertTrue(self.back("C-1")["withdrawn"])


class Kept(ChatCase):
    """What the user says is taken for what it is: no answer, choice or promise that nobody meant, and nothing lost on the way."""

    def test_other_words_and_asking_back_leave_a_question_open(self):
        chat = self.home["elm"]
        self.c.contact("elm", "question", "취소", "무료 취소여야 해요?")
        self.c.say(chat, "오늘 회의 몇 시야", cards=[])
        self.assertEqual(self.s.get("C-1")["status"], "open")
        self.assertEqual(self.kinds("mine"), ["question"])
        self.c.ask("C-1", "무료 취소가 뭐야?")
        self.assertEqual((self.s.get("C-1")["status"], self.s.get("C-1")["answer"], self.kinds("mine")), ("open", None, []))
        self.assertTrue(self.c.show(chat)["questions"][0]["asking"])
        read = self.c.read(chat)
        self.assertEqual([m.get("asks_about") for m in read["waiting"]], [None, "C-1"])
        self.assertIn("asked_back", read)
        self.c.reply("elm", chat, [read["waiting"][1]["id"]], "전날까지 돈을 돌려받는 거예요.", "answered")
        self.assertEqual(self.kinds("mine"), ["question"])
        self.c.answer("C-1", "응")
        self.assertEqual(self.s.get("C-1")["answer"], "응")
        self.refused("이미 답한", self.c.ask, "C-1", "하나 더")
        self.refused("이미 답한", self.c.answer, "C-1", "아니")

    def test_no_assistant_changes_what_the_user_answered(self):
        self.c.contact("elm", "question", "색", "무슨 색?", ref=self.take()["id"])
        self.c.answer("C-1", "은밀한 파랑")
        whole, chat = self.s.get("C-1"), self.c.show(self.home["elm"])
        self.assertEqual((whole["answered_by"], whole["history"][-1]["actor"]), ("user", "user"))
        for who in ("elm", "lark"):
            for what in ({"answer": "빨강"}, {"not_delivered": True}, {"answer": "은밀한 파랑", "not_delivered": True}):
                with self.subTest(who, **what), self.assertRaisesRegex(Refused, "이미 답이 있는") as no:
                    self.s.record_answer(who, "C-1", **what)
                self.assertNotIn("은밀", str(no.exception))
            self.assertEqual(self.s.record_answer(who, "C-1", "은밀한 파랑")["answered_by"], "user")  # said again: nobody else's answer now
        self.assertEqual((self.s.get("C-1"), self.c.show(self.home["elm"])), (whole, chat))
        self.assertTrue(self.c.contact("elm", "question", "색", "바꾸실래요?", repeat_reason="사용자가 다시 고르겠다고 함")["proceed"])  # how it is changed: asked again
        self.c.answer("C-2", "초록")
        self.assertEqual((self.s.get("C-1")["answer"], self.s.get("C-2")["answer"]), ("은밀한 파랑", "초록"))

    def test_what_was_done_to_the_users_answer_before_this_gives_nobody_the_right_to_it(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        self.c.answer("C-1", "파랑")
        for status, answer in (("answered", "빨강"), ("not_delivered", None)):  # as the version before let it be left
            self.s._run(lambda db, now: (db.execute("UPDATE contacts SET status=?,answer=?", (status, answer)), self.s._log(db, now, "elm", "C-1", "답" if answer else "전달 실패", text=answer)))
            self.refused("이미 답이 있는", self.s.record_answer, "elm", "C-1", "초록")
            self.refused("이미 답이 있는", self.s.record_answer, "lark", "C-1", "초록")

    def test_the_users_own_answer_stands_before_what_was_passed_on_meanwhile(self):
        for i, meanwhile in enumerate(({"answer": "빨강"}, {"not_delivered": True}), 1):
            with self.subTest(**meanwhile):
                self.c.contact("elm", "question", f"색 {i}", "무슨 색?")
                self.s.record_answer("elm", f"C-{i}", **meanwhile)
                self.c.answer(f"C-{i}", "파랑")
                now = self.s.get(f"C-{i}")
                self.assertEqual((now["answer"], now["answered_by"], now["history"][-1].get("corrects")), ("파랑", "user", meanwhile.get("answer")))
                self.assertEqual(self.c.read(self.home["elm"])["waiting"][-1]["text"], "파랑")
                self.refused("이미 답한", self.c.answer, f"C-{i}", "파랑")
                self.refused("이미 답이 있는", self.s.record_answer, "elm", f"C-{i}", "빨강")
        self.c.contact("elm", "notice", "소식", "알림")
        self.refused("이미 답한", self.c.answer, "C-3", "응")

    def test_a_question_can_be_answered_while_asking_back(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        self.c.ask("C-1", "어떤 색이 있어?")
        self.c.answer("C-1", "파랑")
        self.assertEqual(self.s.get("C-1")["status"], "answered")

    def test_an_answered_question_is_completed_and_an_open_or_taken_back_one_is_not(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        self.c.contact("elm", "question", "크기", "무슨 크기?")
        self.c.contact("elm", "question", "맛", "무슨 맛?")
        self.c.answer("C-1", "파랑")
        self.assertTrue(self.c.withdraw_request("elm", "C-3", "이미 필요 없음")["withdrawn"])
        shown = self.c.show(self.home["elm"])
        self.assertEqual([(q["id"], q["status"], q["answer"]) for q in shown["completed_questions"]], [("C-1", "answered", "파랑")])
        self.assertEqual([q["id"] for q in shown["questions"]], ["C-2"])
        self.assertEqual([q["id"] for q in shown["withdrawn_questions"]], ["C-3"])

    def test_a_question_that_was_not_delivered_is_not_a_completed_card_with_an_answer(self):
        self.c.contact("elm", "question", "색", "무슨 색?")
        self.s.record_answer("elm", "C-1", not_delivered=True)
        shown = self.c.show(self.home["elm"])
        self.assertEqual(shown["completed_questions"], [])
        self.assertIsNone(self.s.get("C-1")["answer"])

    def test_a_question_of_ended_work_is_over_and_a_later_one_is_not(self):
        t = self.take()["id"]
        self.c.contact("elm", "question", "색", "무슨 색?", ref=t)
        self.now += 60
        self.c.act(t, 1, "stop")
        chat = self.c.task(t)["chat"]
        self.assertEqual((self.kinds("mine"), self.c.show(chat)["questions"], self.c.show(chat)["ended_questions"]), ([], [], ["C-1"]))
        self.assertEqual(self.s.inbox("elm")["my_open_questions"], [])
        before = self.rows()
        self.refused("끝난 일", self.c.answer, "C-1", "파랑")
        self.refused("끝난 일", self.c.ask, "C-1", "왜?")
        self.assertEqual(self.rows(), before)
        self.now += 60
        self.c.contact("elm", "question", "다시", "다시 할까요?", ref=t)
        self.assertEqual((self.kinds("mine"), len(self.s.inbox("elm")["my_open_questions"])), (["question"], 1))

    def test_asking_for_more_from_an_old_screen_is_never_swallowed(self):
        t = self.take()["id"]
        self.s.done("elm", t, 1, "completed", "초안")
        self.c.act(t, 2, "accept")
        before = self.rows()
        self.refused("이미 끝난 일.*보내지 않았", self.c.act, t, 2, "return", "표가 빠졌어")
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.c.act(t, 2, "accept"), {})  # the same wish twice is no conflict
        self.assertEqual(self.rows(), before)

    def test_the_second_of_two_screens_is_told(self):
        t = self.take()["id"]
        self.s.done("elm", t, 1, "completed", "초안")
        self.c.act(t, 2, "return", "표를 넣어줘")
        for action in ("return", "accept"):
            self.refused("그 사이", self.c.act, t, 2, action, "제목도")
        self.assertEqual((self.c.task(t)["turn"], self.c.task(t)["summary"]), (3, "표를 넣어줘"))

    def test_two_at_the_same_moment_have_one_winner(self):
        t = self.take()["id"]
        self.s.done("elm", t, 1, "completed", "초안")
        out, gate = [], threading.Barrier(2)

        def go(action):
            gate.wait()
            try:
                self.c.act(t, 2, action, "표가 빠졌어")
                out.append(action)
            except Refused:
                out.append("refused")
        threads = [threading.Thread(target=go, args=(a,)) for a in ("accept", "return")]
        [x.start() for x in threads], [x.join() for x in threads]
        self.assertEqual(out.count("refused"), 1)
        self.assertEqual(self.c.task(t)["state"], "closed" if "accept" in out else "open")

    def test_a_promise_in_the_conversation_of_a_task_says_which_work_it_is(self):
        t = self.take()["id"]
        chat = self.c.say_on_task(t, "참, 영화도 찾아줘")["chat"]
        m = self.c.read(chat)["waiting"][0]["id"]
        out = self.c.reply("elm", chat, [m], "내일 영화 찾아서 알려드릴게요", "answered")
        self.assertIn(f"이 대화의 일({t})", out["hint"])  # delivered, and told which work it may be
        last = self.c.show(chat)["messages"][-1]
        self.assertEqual((last.get("task"), last["loose"], self.kinds("stalled")), (None, True, ["words"]))
        m = self.say("표는 언제 돼?", chat=chat)[1]
        self.c.reply("elm", chat, [m], "저녁까지 보낼게요", "answered", task=t)
        self.assertEqual(self.c.show(chat)["messages"][-1]["task"], t)
        m = self.say("음악도 골라줘", chat=chat)[1]
        new = self.c.reply("elm", chat, [m], "고를게요", "taking", "음악 고르기", "세 곡", self.at(5))["task"]
        self.assertNotEqual(new["id"], t)

    def test_plain_talk_in_the_conversation_of_a_task_needs_nothing_more(self):
        t = self.take()["id"]
        chat = self.c.say_on_task(t, "조식 있어?")["chat"]
        self.c.reply("elm", chat, [self.c.read(chat)["waiting"][0]["id"]], "네, 있습니다.", "answered")

    def test_fix_it_while_the_result_waits_says_how(self):
        t = self.take()["id"]
        self.s.done("elm", t, 1, "completed", "초안")
        chat = self.c.say_on_task(t, "제목을 줄여줘")["chat"]
        out = self.c.reply("elm", chat, [self.c.read(chat)["waiting"][0]["id"]], "줄일게요", "answered")
        self.assertIn(f"{t}은(는) 사용자가 결과를 확인하는 차례", out["hint"])
        self.assertIn("flagged", out)
        self.assertEqual((self.c.task(t)["state"], self.s.get(t)["holder"]), ("open", "user"))  # the answer took nothing back and closed nothing

    def test_a_notice_about_ended_work_cannot_hide_a_promise(self):
        t = self.take()["id"]
        self.c.contact("elm", "notice", "하나", "저녁에 알려드릴게요", ref=t)
        self.assertEqual(self.kinds("stalled"), [])
        self.now += 60
        self.c.act(t, 1, "finish")
        self.c.contact("elm", "notice", "둘", "내일 또 알려드릴게요", ref=t)
        self.assertEqual(self.kinds("stalled"), ["words"])

    def test_words_without_a_record_stay_until_the_user_says_so(self):
        chat, m = self.say("표 구해줘")
        self.c.reply("elm", chat, [m], "구해서 알려드릴게요", "answered", nothing_left=True)
        self.now += 30 * 24 * HOUR
        self.assertEqual(self.kinds("stalled"), ["words"])
        self.c.dismiss(self.c.show(chat)["messages"][-1]["id"])
        self.assertEqual(self.kinds("stalled"), [])

    def test_a_decision_that_was_heard_is_no_silence(self):
        t = self.take(hours=99)["id"]
        self.c.propose("elm", t, "숙소", ["가", "나"], "", "이유")
        self.now += 60
        self.c.decide("D-1", "가")
        self.now += 2 * HOUR
        chat = self.c.task(t)["chat"]
        self.assertEqual((self.kinds("stalled"), self.c.show(chat)["messages"][-1]["late"]), (["silence"], True))  # nobody did anything with it
        self.s.note("elm", t, "가로 예약하는 중")
        self.assertEqual((self.kinds("stalled"), self.c.show(chat)["messages"][-1]["late"]), ([], False))
        self.assertEqual(len(self.c.waiting("elm")), 1)  # the assistant still gets it
        self.c.say(chat, "조식은?")
        self.now += 2 * HOUR
        self.assertEqual(self.kinds("stalled"), ["silence"])  # the user's own words always count

    def test_nor_is_one_of_accepted_or_stopped_work(self):
        t = self.take(hours=99)["id"]
        self.c.propose("elm", t, "숙소", ["가", "나"], "", "이유")
        self.s.done("elm", t, 1, "completed", "초안")
        self.c.decide("D-1", "가")
        self.c.act(t, 2, "accept")
        t = self.take(hours=99)["id"]
        self.c.act(t, 1, "stop", "됐어")
        self.now += 2 * HOUR
        self.assertEqual(self.kinds("stalled"), [])


class Results(ChatCase):
    """What a reviewer has to look at comes from the assistant's own words, or is said to be missing."""

    def result(self, **more):
        t = self.take()["id"]
        out = self.s.done("elm", t, 1, more.pop("outcome", "completed"), more.pop("summary", "초안"), ["파일"], **more)
        return t, out

    def test_what_to_check_is_kept_as_written_and_shown_everywhere(self):
        t, out = self.result(check=["첫 화면이  짧은지", " "], accept_if="한눈에 보이면")
        view = self.c.state()["mine"][0]["task"]
        self.assertEqual((view["check"], view["accept_if"], view["agreed"], view["summary"], view["evidence"]), (["첫 화면이 짧은지"], "한눈에 보이면", "표 세 개를 채움", "초안", ["파일"]))
        self.assertEqual([self.c.task(t)[k] for k in ("check", "accept_if")], [["첫 화면이 짧은지"], "한눈에 보이면"])
        self.assertEqual(self.s.get(t)["history"][-1]["check"], ["첫 화면이 짧은지"])
        self.assertNotIn("unclear", out)

    def test_left_out_nothing_is_made_up(self):
        long = "구현을 바꿨습니다.\n" * 200
        t, out = self.result(summary=long)
        view = self.c.state()["mine"][0]["task"]
        self.assertEqual((view["check"], view["accept_if"], view["summary"]), ([], "", long.strip()))
        self.assertIn("확인 기준이 없는", out["unclear"])
        self.assertNotIn("check", self.s.get(t)["history"][-1])  # the record is what it was before these fields

    def test_the_words_of_the_program_are_no_agreement(self):
        t = self.c.give("elm", "정리해 줘")["task"]
        self.s.done("elm", t, 1, "completed", "초안")
        self.assertEqual(self.c.state()["mine"][0]["task"]["agreed"], "")

    def test_the_next_result_brings_its_own(self):
        t, _ = self.result(check=["하나"], accept_if="좋으면")
        self.c.act(t, 2, "return", "표를 넣어줘")
        self.assertNotIn("check", self.c.task(t))
        self.s.done("elm", t, 3, "completed", "표를 넣음", check=["표가 맞는지"])
        view = self.c.task(t)
        self.assertEqual((view["check"], view["accept_if"]), (["표가 맞는지"], ""))
        self.assertEqual([e.get("check") for e in view["history"] if e["action"] == "끝냄"], [["하나"], None, ["표가 맞는지"]])
        self.c.act(t, 4, "accept")
        self.assertEqual(self.c.task(t)["view"], "done")

    def test_a_failure_can_say_what_to_settle(self):
        self.result(outcome="not_completed", check=["다시 할지"])
        self.assertEqual([self.c.state()["mine"][0]["task"][k] for k in ("view", "check")], ["failed", ["다시 할지"]])

    def test_too_much_or_out_of_place_is_refused(self):
        t = self.take()["id"]
        before = self.rows()
        for more in ({"check": ["a"] * 4}, {"check": ["가" * 101]}, {"accept_if": "가" * 101}):
            self.refused("100자", self.s.done, "elm", t, 1, "completed", "s", **more)
        self.assertEqual(self.rows(), before)
        ident = self.s.create_task("lark", "일", "g", "d", "elm", True)["task"]["id"]
        self.s.done("elm", ident, 1, "completed", "s", check=["가"])
        self.refused("결과를 낼 때", self.s.done, "lark", ident, 2, "accepted", "s", check=["가"])


class Decisions(ChatCase):
    def setUp(self):
        super().setUp()
        self.t = self.take(hours=99)["id"]
        self.c.propose("elm", self.t, "숙소", ["가", "나"], "가", "비용이 달라요")
        self.c.propose("elm", self.t, "날짜", ["1일", "2일"], "", "이유")
        self.chat = self.c.task(self.t)["chat"]

    def status(self):
        one, two = [[(d["id"], d["status"]) for d in x["decisions"]] for x in (self.c.show(self.chat), self.c.task(self.t))]
        self.assertEqual(one, two)
        return dict(one)

    def test_one_card_for_all_of_a_task(self):
        mine = self.c.state()["mine"]
        self.assertEqual([(i["kind"], len(i["decisions"])) for i in mine], [("decision", 2)])
        self.assertEqual(self.c.state()["moving"], [])
        self.c.decide("D-1", "가")
        self.assertEqual([[d["id"] for d in i["decisions"]] for i in self.c.state()["mine"]], [["D-2"]])
        self.c.decide("D-2", "1일")
        self.assertEqual((self.c.state()["mine"], len(self.c.state()["moving"])), ([], 1))

    def test_only_the_one_asked_about_rests_until_the_reply(self):
        self.c.ask("D-1", "가는 조식이 돼?")
        self.assertEqual(self.status(), {"D-1": "asking", "D-2": "open"})
        self.refused("아직 답하지", self.c.decide, "D-1", "가")
        self.c.say(self.chat, "나가 좋아 보이네", cards=[])  # plain words decide and hold nothing
        self.assertEqual(self.status(), {"D-1": "asking", "D-2": "open"})
        self.assertIsNone(self.c.task(self.t)["decisions"][0]["choice"])
        ask, plain = [m["id"] for m in self.c.read(self.chat)["waiting"]]
        self.c.reply("elm", self.chat, [plain], "네.", "answered")
        self.assertEqual(self.status()["D-1"], "asking")
        for result, more in (("noted", {}), ("taking", {"title": "x", "done_when": "y", "next_check": self.at(5)})):
            self.refused("answered로만", self.c.reply, "elm", self.chat, [ask], "x", result, **more)
        self.c.reply("elm", self.chat, [ask], "네, 됩니다.", "answered")
        self.assertEqual(self.status(), {"D-1": "open", "D-2": "open"})
        self.c.decide("D-1", "가")

    def test_all_resting_is_the_assistants_turn_and_shows_when_it_is_late(self):
        self.c.ask("D-1", "?"), self.c.ask("D-2", "?")
        state = self.c.state()
        self.assertEqual((state["mine"], state["moving"][0]["asked_back"]), ([], 2))
        self.now += 2 * HOUR
        self.assertEqual(self.kinds("stalled"), ["silence", "silence"])
        first = next(m["id"] for m in self.c.show(self.chat)["messages"] if m.get("asks_about") == "D-1")
        self.refused("맡길 수 없는", self.c.give_message, first)
        self.c.dismiss(first)  # choosing without waiting for the reply
        self.assertEqual(self.status(), {"D-1": "open", "D-2": "asking"})

    def test_two_questions_about_one_need_both_replies(self):
        self.c.ask("D-1", "하나"), self.c.ask("D-1", "둘")
        a, b = self.c.task(self.t)["decisions"][0]["asking"]
        self.c.reply("elm", self.chat, [a], "네", "answered")
        self.assertEqual(self.status()["D-1"], "asking")
        self.c.reply("elm", self.chat, [b], "네", "answered")
        self.assertEqual(self.status()["D-1"], "open")

    def test_replacing_keeps_the_old_one_and_says_which_came_after(self):
        self.c.ask("D-1", "다는 없어?")
        out = self.c.withdraw("elm", "D-1", "다가 새로 나왔어요", options=["가", "다"], advice="다")
        self.assertEqual((out["decision"]["status"], out["decision"]["replaced_by"], out["new"]["replaces"], out["new"]["title"], out["new"]["reason"]), ("replaced", "D-3", "D-1", "숙소", "비용이 달라요"))
        self.assertEqual(self.status(), {"D-1": "replaced", "D-2": "open", "D-3": "open"})
        self.assertEqual(self.c.task(self.t)["decisions"][0]["options"], ["가", "나"])
        self.refused("새 카드", self.c.decide, "D-1", "나")  # from a screen that still shows it
        self.refused("새 카드", self.c.ask, "D-1", "왜?")
        before = self.rows()
        again = self.c.withdraw("elm", "D-1", "다가 새로 나왔어요", options=["가", "다"], advice="다")
        self.assertEqual((again["withdrawn"], again["new"]["id"], self.rows()), (False, "D-3", before))
        self.c.decide("D-3", "다")

    def test_a_withdrawn_one_no_longer_blocks_accepting(self):
        self.c.decide("D-2", "1일")
        self.s.done("elm", self.t, 1, "completed", "초안")
        self.refused("정하지 않은", self.c.act, self.t, 2, "accept")
        self.c.withdraw("elm", "D-1", "필요 없어졌어요")
        self.assertEqual(self.status()["D-1"], "withdrawn")
        self.c.act(self.t, 2, "accept")

    def test_what_was_made_stays_made(self):
        self.c.decide("D-1", "가")
        self.refused("이미 정했습니다: 가", self.c.withdraw, "elm", "D-1", "바꿈", options=["다", "라"])
        self.refused("이미 정했습니다: 가", self.c.decide, "D-1", "나")
        self.refused("이미 정했습니다: 가", self.c.ask, "D-1", "?")

    def test_what_a_withdrawal_needs(self):
        self.refused("내가 맡은", self.c.withdraw, "lark", "D-1", "바꿈")
        self.refused("달라진 것이 없", self.c.withdraw, "elm", "D-1", "바꿈", options=["가", "나"], advice="가")
        self.refused("options", self.c.withdraw, "elm", "D-1", "바꿈", title="새 제목")
        self.refused("같은 제목", self.c.withdraw, "elm", "D-1", "바꿈", title="날짜", options=["다", "라"])
        self.refused("2~5개", self.c.withdraw, "elm", "D-1", "바꿈", options=["다"])
        self.assertEqual(self.status(), {"D-1": "open", "D-2": "open"})
        self.c.act(self.t, 1, "stop")
        self.refused("열려 있고", self.c.withdraw, "elm", "D-1", "바꿈")
        self.refused("끝난 일", self.c.ask, "D-1", "?")
        self.assertEqual(set(self.status().values()), {"ended"})

    def test_other_options_under_the_same_title_say_what_to_do(self):
        out = self.c.propose("elm", self.t, "숙소", ["다", "라"], "", "바뀜")
        self.assertEqual((out["created"], out["decision"]["options"]), (False, ["가", "나"]))
        self.assertIn("withdraw_decision", out["reason"])

    def test_choosing_and_withdrawing_at_once_have_one_winner(self):
        out, gate = [], threading.Barrier(3)

        def go(name, call, *args):
            gate.wait()
            try:
                call(*args)
                out.append(name)
            except Refused:
                pass
        threads = [threading.Thread(target=go, args=a) for a in (("a", self.c.decide, "D-1", "가"), ("b", self.c.decide, "D-1", "나"), ("c", self.c.withdraw, "elm", "D-1", "필요 없음"))]
        [x.start() for x in threads], [x.join() for x in threads]
        self.assertEqual(len(out), 1)
        self.assertEqual(self.status()["D-1"], "withdrawn" if out == ["c"] else "made")

    def test_past_ones_are_short_for_the_assistant_and_whole_in_the_record(self):
        self.c.decide("D-1", "가")
        self.c.withdraw("elm", "D-2", "바뀜", options=["3일", "4일"])
        short = self.c.read(self.chat)["tasks"][0]["decisions"]
        self.assertEqual(short[:2], [{"id": "D-1", "title": "숙소", "status": "made", "choice": "가"}, {"id": "D-2", "title": "날짜", "status": "replaced", "why": "바뀜", "replaced_by": "D-3"}])
        self.assertEqual(short[2]["options"], ["3일", "4일"])
        self.assertEqual([d["options"] for d in self.c.about(self.t)["decisions"]], [["가", "나"], ["1일", "2일"], ["3일", "4일"]])

    def test_a_new_worker_can_take_back_what_the_last_one_asked(self):
        self.s.reassign("elm", self.t, "lark", "바쁨", "진행")
        self.refused("내가 맡은", self.c.withdraw, "elm", "D-1", "바꿈")
        self.assertTrue(self.c.withdraw("lark", "D-1", "바꿈")["withdrawn"])

    def test_asking_wakes_the_assistant(self):
        hooks = Hooks(self.s, "https://x.example")
        before = len(hooks._news("elm"))
        self.c.ask("D-1", "?")
        self.assertEqual(len(hooks._news("elm")), before + 1)

    def test_a_file_from_before_opens_with_everything_as_it_was(self):
        self.c.decide("D-1", "가")
        with closing(self.s._connect()) as db:
            db.executescript("DROP INDEX messages_about; DROP INDEX one_heir; ALTER TABLE messages DROP COLUMN about; ALTER TABLE decisions DROP COLUMN gone_at;"
                             "ALTER TABLE decisions DROP COLUMN gone_why; ALTER TABLE decisions DROP COLUMN replaces;")
            old = [tuple(r) for t in ("messages", "decisions") for r in db.execute(f"SELECT * FROM {t} ORDER BY id")]
        self.c = Chats(self.s)
        with closing(self.s._connect()) as db:
            now = [tuple(r)[:-1] if t == "messages" else tuple(r)[:-3] for t in ("messages", "decisions") for r in db.execute(f"SELECT * FROM {t} ORDER BY id")]
        self.assertEqual(now, old)
        self.assertEqual(self.status(), {"D-1": "made", "D-2": "open"})


class Talking(ChatCase):
    """Going on talking ends the cards it is about, and never makes, accepts or sends back anything. What ends which card is in test_cards.py."""

    def setUp(self):
        super().setUp()
        self.chat = self.home["elm"]
        self.a = self.make("숙소", 2)

    def make(self, title, decisions):
        self.c.say(self.chat, title, cards=[])  # asking for other work is about no card
        m = self.c.read(self.chat, me="elm")["waiting"][-1]["id"]
        task = self.c.reply("elm", self.chat, [m], "네", "taking", title, "끝", self.at((self.now - self.at(0).timestamp()) / HOUR + 5))["task"]["id"]
        for i in range(decisions):
            self.c.propose("elm", task, f"{title} {i}", ["가", "나"], "", "이유")
        self.now += 60
        return task

    def words(self, text="바다 쪽은 어때", task=""):
        self.c.say(self.chat, text, task)
        self.now += 60
        return self.c.show(self.chat)["messages"][-1]["id"]

    def cards(self, task):
        one, two = [[d for d in x["decisions"] if d["task"] == task] for x in (self.c.show(self.chat), self.c.task(task))]
        pick = lambda all_: ["talk" if "talk" in d else "unsure" if "unsure" in d else "talked" if "talked" in d else d["status"] for d in all_]
        self.assertEqual(pick(one), pick(two))
        return pick(one)

    def counts(self, task):
        return tuple(self.c.task(task)[k] for k in ("to_decide", "talking"))

    def answer(self, *ids, **more):
        return self.c.reply("elm", self.chat, list(ids), "네.", "answered", **more)

    def test_what_is_talked_over_is_seen_whoever_asked_for_the_work(self):
        for n, requester in enumerate(("elm", "lark")):
            t = self.s.create_task(requester, "스스로", "목적", "끝", "elm", next_check=self.at(5))["task"]["id"]
            self.assertNotIn(t, [x["id"] for x in self.c.state()["moving"]])
            self.c.propose("elm", t, "어디로?", ["가", "나"], "가", "이유")
            d = self.c.task(t)["decisions"][0]["id"]
            seen = lambda: ([x["task"]["id"] for x in self.c.state()["mine"]].count(t), [x["id"] for x in self.c.state()["moving"]].count(t))
            self.assertEqual(seen(), (1, 0))
            self.c.ask(d, "?")
            self.assertEqual(seen(), (0, 1))
            ask = next(m["id"] for m in self.c.show(self.c.task(t)["chat"])["messages"] if m.get("asks_about") == d)
            self.c.reply("elm", self.c.task(t)["chat"], [ask], "네.", "answered")
            self.assertEqual(seen(), (1, 0))

    def test_words_where_one_task_waits_end_its_cards_and_the_reply_opens_none(self):
        m = self.words()
        self.assertEqual((self.cards(self.a), self.counts(self.a)), (["expired"] * 2, (0, 0)))
        self.assertEqual((self.c.state()["mine"], len(self.c.state()["moving"])), ([], 1))  # the assistant's turn
        self.refused("끝났습니다. 선택은 기록하지", self.c.decide, "D-1", "가", m)
        self.refused("끝났습니다. 선택은 기록하지", self.c.decide, "D-1", "가", m, [m])
        read = self.c.read(self.chat, me="elm")
        self.assertEqual([x["id"] for x in read["ended_requests"]["requests"]], ["D-1", "D-2"])
        self.assertEqual({d["status"] for d in read["tasks"][0]["decisions"]}, {"expired"})
        self.assertEqual([x["id"] for x in self.answer(m)["ended_requests"]["requests"]], ["D-1", "D-2"])
        self.assertEqual((self.cards(self.a), self.counts(self.a)), (["expired"] * 2, (0, 0)))
        self.refused("끝났습니다", self.c.decide, "D-1", "가", 1 << 40)

    def test_choosing_one_does_not_make_the_other_rest(self):
        self.c.decide("D-1", "가")
        self.now += 60
        self.assertEqual((self.cards(self.a), self.counts(self.a)), (["made", "open"], (1, 0)))
        self.assertEqual([m.get("auto") for m in self.c.show(self.chat)["messages"]][-1], True)
        self.c.decide("D-2", "나")

    def test_among_several_tasks_only_the_named_one_rests(self):
        b = self.make("렌터카", 1)
        m = self.words(task=self.a)
        self.assertEqual((self.cards(self.a), self.cards(b)), (["expired"] * 2, ["open"]))
        self.c.decide("D-3", "가")  # independent
        self.answer(m)
        self.assertEqual(self.cards(self.a), ["expired"] * 2)

    def test_among_several_tasks_plain_words_change_no_card_but_choosing_asks(self):
        b = self.make("렌터카", 1)
        m = self.words("ㅇㅋ")
        self.assertEqual((self.cards(self.a), self.cards(b)), (["unsure"] * 2, ["unsure"]))
        self.assertEqual((self.counts(self.a), self.counts(b), len(self.c.state()["mine"])), ((2, 0), (1, 0), 2))
        self.refused("아직 답하지 않은 말", self.c.decide, "D-3", "가", m)
        self.assertEqual(self.c.read(self.chat, me="elm")["talked_about"]["unsure"], ["D-1", "D-2", "D-3"])
        self.c.decide("D-3", "가", m, [m])
        self.now += 60
        self.assertEqual(self.cards(self.a), ["unsure"] * 2)  # the other task being settled does not turn a guess into knowledge
        self.answer(m)
        self.assertEqual(self.cards(self.a), ["open"] * 2)

    def test_nothing_said_decides_or_reviews(self):
        self.c.decide("D-1", "가"), self.c.decide("D-2", "가")
        self.s.done("elm", self.a, 1, "completed", "결과")
        for text in ("ㅇㅋ", "고마워", "ㅇㅋ 근데 더 짧게", "수락"):
            self.words(text)
        t = self.c.task(self.a)
        self.assertEqual((t["state"], t["holder"], t["view"], t["turn"]), ("open", USER, "review", 2))
        for outcome in ("accepted", "returned", "completed"):
            self.refused("user의 차례", self.s.done, "elm", self.a, 2, outcome, "사용자가 ㅇㅋ")

    def test_choosing_anyway_covers_only_the_words_seen(self):
        self.make("렌터카", 1)  # so that it is not plain what is meant
        first = self.words()
        second = self.words("아니 산 쪽")
        self.refused("아직 답하지 않은 말", self.c.decide, "D-1", "가", second, [first])
        self.c.decide("D-1", "가", second, [first, second])
        self.assertEqual(self.cards(self.a), ["made", "unsure"])

    def test_not_waiting_for_the_reply_opens_none_again(self):
        m = self.words()
        self.c.dismiss(m), self.c.dismiss(m)
        self.assertEqual(self.cards(self.a), ["expired"] * 2)
        self.assertEqual([x["id"] for x in self.c.read(self.chat)["recent"]][-1], m)  # still there to be read
        self.refused("끝났습니다", self.c.decide, "D-1", "가", m)

    def test_an_old_screen_is_told_of_the_reply(self):
        c = self.make("식당", 1)
        m = self.words()
        self.answer(m)
        self.refused("비서가 한 말", self.c.decide, "D-1", "가", m, [m])
        self.c.decide("D-1", "가", self.c.show(self.chat)["decisions"][0]["upto"])
        self.c.act(c, 1, "stop")
        self.now += 60
        b = self.make("렌터카", 1)
        seen = self.c.task(b)["decisions"][0]["upto"]
        self.answer(self.words("숙소 얘기", self.a), task=self.a)
        self.c.decide("D-4", "가", seen)  # a reply about another task is no news here

    def test_replaced_before_the_reply_the_old_one_never_opens_again(self):
        m = self.words()
        self.now += 60
        self.c.read(self.chat, me="elm")
        new = self.c.withdraw("elm", "D-1", "바다 쪽만", options=["다", "라"])["new"]["id"]
        self.assertEqual(self.cards(self.a), ["replaced", "expired", "open"])
        self.assertEqual([x["id"] for x in self.answer(m)["ended_requests"]["requests"]], ["D-2"])
        self.refused("새 카드", self.c.decide, "D-1", "가", 1 << 40)
        self.assertEqual(self.c.task(self.a)["decisions"][0]["options"], ["가", "나"])
        self.c.decide(new, "다", 1 << 40)

    def test_the_same_choice_twice_is_made_and_told_once(self):
        self.c.decide("D-1", "가")
        before = self.rows()
        self.c.decide("D-1", "가")
        self.assertEqual(self.rows(), before)
        self.refused("이미 정했습니다: 가", self.c.decide, "D-1", "나")

    def test_silence_is_late_and_leaves_the_choice_to_the_user(self):
        m = self.words()
        self.now += 2 * HOUR
        self.assertEqual(self.kinds("stalled"), ["silence"])
        self.refused("끝났습니다", self.c.decide, "D-1", "가", m, [m])
        self.c.act(self.a, 1, "nudge")  # the user is never stuck: the work, or an end of it, is theirs
        self.c.act(self.a, 2, "stop")

    def test_talk_and_choice_at_once_never_choose_over_unseen_words(self):
        for i in range(8):
            task, gate, out = self.make(f"경쟁 {i}", 1), threading.Barrier(2), []
            card, seen = self.c.task(task)["decisions"][0]["id"], self.c.task(task)["decisions"][0]["upto"]

            def go(call, *args):
                gate.wait()
                try:
                    call(*args)
                except Refused:
                    out.append("refused")
            threads = [threading.Thread(target=go, args=a) for a in ((self.c.say, self.chat, "잠깐", task), (self.c.decide, card, "가", seen))]
            [x.start() for x in threads], [x.join() for x in threads]
            d = self.c.task(task)["decisions"][0]
            self.assertIn(d["status"], ("made", "expired"))  # one of the two, whichever came first
            self.assertEqual(out, ["refused"] if d["status"] == "expired" else [])
            self.now += 60
            self.c.act(task, 1, "stop")
            self.now += 60

    def result(self, title="보고서", outcome="completed"):
        task = self.make(title, 0)
        self.s.done("elm", task, 1, outcome, "결과", check=["볼 것"])
        self.now += 60
        return task

    def rests(self, task):
        """The same on every screen, and nothing else about the task is different from any review."""
        t, state = self.c.task(task), self.c.state()
        self.assertEqual((t["state"], t["holder"], t["turn"], t["worker"]), ("open", USER, 2, "elm"))
        self.assertIn(t["view"], ("review", "failed"))
        rests = "review_talk" in t
        self.assertEqual("review_talk" in self.c.show(self.chat)["tasks"][task], rests)
        self.assertEqual((task in [x["task"]["id"] for x in state["mine"] if x["kind"] == "result"], task in [x["id"] for x in state["moving"]]), (not rests, rests))
        return rests

    def settle(self):
        self.c.decide("D-1", "가"), self.c.decide("D-2", "가")
        self.now += 60

    def over(self, task, text="바다 쪽은 어때", named=""):
        m = self.words(text, named)
        ended_as_before(self.c, task, m)
        return m

    def again(self, task, *ids):
        self.c.reply("elm", self.chat, list(ids), "이제 검수해 주세요.", "answered", task=task, review_action="request", review_turn=2)

    def test_a_review_is_over_until_a_new_card_and_nothing_else_changes(self):
        self.settle()
        for n, (outcome, task_named) in enumerate((("completed", False), ("not_completed", False), ("completed", True))):
            t = self.result(f"보고서 {n}", outcome)
            before, record, turns = self.rows(), self.c.task(t), lambda: next(c["turns"] for c in self.c.state()["chats"] if c["id"] == self.chat)
            self.assertEqual((self.rests(t), turns()), (False, 1))
            m = self.over(t, "이건 왜 이래?", t if task_named else "")
            self.assertEqual((self.rests(t), self.c.task(t)["review_talk"], turns()), (True, [m], 0))
            differs = [x for x in self.rows() if x not in before and "sqlite_sequence" not in x]
            # The words, the task named with them, and, as before, which card they ended. Not a letter of the task.
            targets = 1 if task_named else 2  # the open neighbour is a candidate only for unassigned words
            self.assertCountEqual([x.split('"')[1] for x in differs], ["events", "events", "messages"]
                                  + ["review_inputs"] * targets + ["own_tasks"] * task_named)
            more = self.words("그리고 이것도", t)
            self.answer(m, task="")
            self.assertTrue(self.rests(t))  # one of them still waits
            self.answer(more)
            self.assertTrue(self.rests(t))  # answering does not end the talk
            self.again(t)
            self.assertFalse(self.rests(t))
            after = self.c.task(t)
            prior = record["review_terms"].pop("pending_inputs")
            added = after["review_terms"].pop("pending_inputs")
            self.assertEqual(added[:-2], prior)
            self.assertEqual([x["source_message"] for x in added[-2:]], [m, more])
            apart = {"now", "review_card", "history", "moved_at"}
            self.assertEqual({k: v for k, v in after.items() if k not in apart}, {k: v for k, v in record.items() if k not in apart})
            self.assertNotEqual(after["review_card"], record["review_card"])
            self.assertEqual([e["action"] for e in after["history"][len(record["history"]):]], ["응답 만료", "검수 다시 요청"])
            self.refused("끝났습니다", self.c.act, t, 2, "return", "고쳐", card=record["review_card"])
            self.c.act(t, 2, "stop")
            self.now += 60

    def test_where_it_is_not_plain_which_one_is_meant_no_review_ends(self):
        self.settle()
        a, b = self.result("하나"), self.result("둘")
        m = self.words("이건 왜 이래?")
        self.assertEqual((self.rests(a), self.rests(b)), (False, False))
        self.c.act(b, 2, "accept")
        self.now += 60
        self.assertFalse(self.rests(a))  # nor does it become plain later
        self.answer(m)
        card = self.c.task(a)["review_card"]
        n = self.words("하나 얘기", a)  # aimed at it: shown as unanswered, and its card stays
        self.assertEqual((self.rests(a), self.c.task(a)["review_card"], self.c.task(a)["review_pending"]), (False, card, [n]))
        ended_as_before(self.c, a, n)
        self.assertTrue(self.rests(a))
        self.answer(n)
        self.assertTrue(self.rests(a))
        c = self.make("결정 있음", 1)
        self.words("이건?")  # the only card there, but the first one is still being talked about
        self.assertEqual((self.rests(a), self.cards(c)), (True, ["unsure"]))
        self.answer(*[x["id"] for x in self.c.read(self.chat, me="elm")["waiting"]])
        self.again(a)
        self.c.decide("D-3", "가")
        self.now += 60
        self.c.contact("elm", "question", "다른 것", "몇 시?")
        self.now += 60
        self.words("음")
        self.assertFalse(self.rests(a))
        self.c.answer("C-1", "3시")
        self.now += 60
        self.words("이건 왜?")
        self.assertFalse(self.rests(a))

    def test_only_what_the_user_said_after_the_result(self):
        self.settle()
        early = self.make("아직", 0)
        self.words("먼저 한 말", early)
        self.s.done("elm", early, 1, "completed", "결과")
        self.now += 60
        self.assertFalse(self.rests(early))
        self.answer(*[x["id"] for x in self.c.read(self.chat)["waiting"]])
        self.c.contact("elm", "notice", "소식", "비서의 말", early)
        self.assertFalse(self.rests(early))
        m = self.over(early, "음", early)
        self.assertTrue(self.rests(early))
        self.c.dismiss(m)
        self.assertTrue(self.rests(early))  # not needing an answer brings the card back no more than an answer does
        self.c.act(early, 2, "review_again")
        self.assertFalse(self.rests(early))
        members, self.s.members = self.s.members, lambda: {"lark"}
        self.c.say_on_task(early, "또")  # nobody is there to ask anew, so nothing is taken away
        self.assertNotIn("review_talk", self.c.task(early))
        self.s.members = members
        self.over(early, "그리고", early)
        self.assertTrue(self.rests(early))
        self.c.act(early, 2, "review_again")
        self.c.act(early, 2, "return", "고쳐 줘", card=self.c.task(early)["review_card"])
        self.assertNotIn("review_talk", self.c.task(early))
        self.assertEqual(len(self.c.read(self.chat)["waiting"]), 2)  # still to be answered

    def test_accepting_only_on_the_card_that_waits(self):
        self.settle()
        t = self.result()
        card = self.c.task(t)["review_card"]
        m = self.over(t, "이건 왜?", t)
        before = self.rows()
        for more in ({}, dict(despite=[]), dict(despite=[m]), dict(despite=[m], card=card)):  # a page from before, the same page, another tab
            self.refused("수락은 기록하지", self.c.act, t, 2, "accept", **more)
        self.assertEqual(self.rows(), before)
        self.refused("user의 차례", self.s.done, "elm", t, 2, "accepted", "대신")
        self.c.act(t, 2, "review_again"), self.c.act(t, 2, "review_again")
        fresh = self.c.task(t)["review_card"]
        self.refused("끝났습니다", self.c.act, t, 2, "accept", despite=[m], card=card)
        self.refused("새로고침", self.c.act, t, 2, "accept", despite=[m])  # it cannot be known which card that was
        self.c.act(t, 2, "accept", despite=[], card=fresh)
        self.c.act(t, 2, "accept", despite=[], card=fresh)  # twice, or from another device: once
        self.assertEqual([e["outcome"] for e in self.c.task(t)["history"] if e["action"] == "끝냄"], ["completed", "accepted"])
        a, b = self.result("하나"), self.result("둘")
        self.words("이건 왜?")
        self.c.act(a, 2, "accept", despite=[])  # not plainly about it: no obstacle
        self.c.act(b, 2, "accept")  # a page from before, where nothing was ever ended

    def test_said_and_accepted_at_once_never_accepts_over_unseen_words(self):
        self.settle()
        for i in range(12):
            t, gate, out = self.result(f"경쟁 {i}"), threading.Barrier(3), []

            def go(name, call, *args, **more):
                gate.wait()
                try:
                    call(*args, **more)
                    out.append(name)
                except Refused:
                    pass
            threads = [threading.Thread(target=go, args=a, kwargs=k) for a, k in (
                (("say", self.c.say, self.chat, "잠깐", t), {}), (("accept", self.c.act, t, 2, "accept"), {"despite": []}), (("accept", self.c.act, t, 2, "accept"), {"despite": []}))]
            [x.start() for x in threads], [x.join() for x in threads]
            view = self.c.task(t)
            self.assertIn("say", out)
            self.assertEqual((view["view"], "review_talk" in view), ("done", False) if "accept" in out else ("review", True))
            self.now += 60
            if view["view"] == "review":
                self.c.act(t, 2, "review_again")
                self.c.act(t, 2, "accept", card=self.c.task(t)["review_card"])
            self.now += 60

    def test_a_new_decision_and_accepting_at_once(self):
        """Either the decision came first and blocks it, or the work was over and there is nothing left to ask."""
        self.c.decide("D-1", "가"), self.c.decide("D-2", "가")
        for i in range(8):
            task, gate, out = self.make(f"수락 {i}", 0), threading.Barrier(2), []
            self.s.done("elm", task, 1, "completed", "결과")

            def go(name, call, *args):
                gate.wait()
                try:
                    call(*args)
                    out.append(name)
                except Refused:
                    pass
            threads = [threading.Thread(target=go, args=a) for a in (("accept", self.c.act, task, 2, "accept"), ("ask", self.c.propose, "elm", task, "색", ["빨", "파"], "", "이유"))]
            [x.start() for x in threads], [x.join() for x in threads]
            t = self.c.task(task)
            self.assertEqual(len(out), 1)
            self.assertEqual((t["state"], len(t["decisions"])), ("closed", 0) if out == ["accept"] else ("open", 1))

    def test_accepting_twice_is_once_and_sending_back_twice_is_told(self):
        self.c.decide("D-1", "가"), self.c.decide("D-2", "가")
        self.s.done("elm", self.a, 1, "completed", "결과")
        self.refused("고칠 점", self.c.act, self.a, 2, "return", " ")
        self.c.act(self.a, 2, "return", "더 짧게")
        self.refused("보내지 않았습니다", self.c.act, self.a, 2, "return", "더 짧게")
        self.s.done("elm", self.a, 3, "completed", "짧은 결과")
        self.c.act(self.a, 4, "accept")
        before = self.rows()
        self.c.act(self.a, 4, "accept")
        self.assertEqual(self.rows(), before)


if __name__ == "__main__":
    unittest.main()
