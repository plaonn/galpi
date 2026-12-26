"""What a branch is told about where it hangs now, and the optional purpose of a branch. Made-up words only."""

from contextlib import closing
import json
import threading

from chat import WHOLE, written
from hooks import Hooks
from purpose import INCOMPLETE, NOT_THE_USERS, NOTE, PAST, STALE, STALE_SCREEN, USERS_OWN, Purpose, wanted
from store import Refused
from test_chat import ChatCase


class Branching(ChatCase):
    """Branches made the ways a user and an assistant make them."""

    def said(self, chat, text="말"):
        self.c.say(chat, text)
        return self.c.show(chat)["messages"][-1]["id"]

    def from_words(self, chat, title, who="elm"):
        return self.c.open(who, title, message=self.said(chat, f"{title} 얘기를 따로 하자"))["id"]

    def below(self, parent, title, who="elm"):
        return self.c.start(who, f"{title} 시작", title=title, parent=parent)["id"]

    def go(self, child, to):
        at = self.c.show(child)["chat"]
        self.c.move(child, to, at["parent"], at["move"])

    def back(self, child):
        self.c.move_back(child, self.c.show(child)["chat"]["move"])

    def put_away(self, chat):
        """By the user, over whatever still waits in it."""
        words = [m["id"] for m in self.c.show(chat)["messages"] if m["from"] == "user"]
        self.c.change("user", chat, archived=True, anyway=True, unanswered=words)

    def read(self, chat, who="elm", **more):
        return self.c.read(chat, me=who, **more)

    def above(self, chat, who="elm"):
        return [(a["chat"], a["title"], a.get("archived", False)) for a in self.read(chat, who).get("above", [])]

    def raw(self, sql, *args):
        with closing(self.s._connect()) as db:
            db.execute(sql, args)


class Lineage(Branching):
    def test_every_way_a_branch_begins_says_what_it_hangs_under(self):
        garden = self.from_words("H-1", "마당 가꾸기")  # right below the base conversation
        self.assertNotIn("above", self.read(garden))
        forked = self.from_words(garden, "화분 고르기")  # from a message of the branch above
        started = self.below(garden, "흙 배합")  # started under a branch without a message
        moved = self.from_words("H-1", "물 주기")
        self.go(moved, garden)
        grandchild = self.from_words(forked, "받침 색")
        for child in (forked, started, moved):
            self.assertEqual(self.above(child), [(garden, "마당 가꾸기", False)], child)
        self.assertEqual(self.above(grandchild), [(forked, "화분 고르기", False), (garden, "마당 가꾸기", False)])
        # What was told before stays as it was.
        self.assertEqual(self.read(started)["below"], {"chat": garden, "title": "마당 가꾸기"})
        self.assertNotIn("below", self.read(forked))
        self.assertIn("moved", self.read(moved))

    def test_it_follows_moves_and_taking_them_back_with_everything_below(self):
        garden, kitchen = self.from_words("H-1", "마당"), self.from_words("H-1", "부엌")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        self.go(pots, kitchen)
        self.assertEqual(self.above(pots), [(kitchen, "부엌", False)])
        self.assertEqual(self.above(colour), [(pots, "화분", False), (kitchen, "부엌", False)])
        self.back(pots)
        self.assertEqual(self.above(colour), [(pots, "화분", False), (garden, "마당", False)])
        self.go(pots, "H-1")  # right below the base conversation there is nothing to say
        self.assertNotIn("above", self.read(pots))
        self.assertEqual(self.above(colour), [(pots, "화분", False)])

    def test_one_put_away_is_passed_on_marked(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        self.put_away(pots)
        self.assertEqual(self.above(colour), [(pots, "화분", True), (garden, "마당", False)])

    def test_it_stops_at_another_assistants_conversation_and_does_not_step_over_it(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        size = self.below(colour, "크기")
        self.raw("UPDATE chats SET who='oak' WHERE id=?", int(pots[2:]))
        self.assertEqual(self.above(size), [(colour, "색", False)])
        self.assertNotIn("above", self.read(colour))

    def test_a_circle_in_the_records_ends(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        self.raw("UPDATE chats SET parent=? WHERE id=?", int(pots[2:]), int(garden[2:]))
        self.assertEqual(self.above(pots), [(garden, "마당", False)])
        self.assertEqual(self.above(garden), [(pots, "화분", False)])

    def test_it_is_not_said_with_earlier_talk_or_on_the_screen(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        first = self.c.show(pots)["messages"][0]["id"]
        self.assertNotIn("above", self.read(pots, before=first + 1))
        self.assertNotIn("above", self.c.read(pots))
        self.assertNotIn("above", self.c.show(pots))

    def test_a_very_deep_line_is_cut_from_the_far_end_and_counted(self):
        chain = [self.from_words("H-1", "첫 갈래")]
        for i in range(1, 260):
            chain.append(self.below(chain[-1], f"깊은 갈래 {i} " + "가" * 40))
        leaf = self.read(chain[-1])
        above = leaf["above"]
        self.assertEqual([a["chat"] for a in above], chain[-2:-2 - len(above):-1])  # the nearest ones, in order, without a gap
        self.assertEqual(leaf["above_omitted"], len(chain) - 1 - len(above))
        self.assertGreater(leaf["above_omitted"], 0)
        added = {k: leaf[k] for k in ("above", "above_omitted")}
        self.assertLessEqual(written(added), WHOLE)
        self.assertGreater(written(added) + written(above[-1]) + 2, WHOLE)  # nothing is dropped that would still have fitted
        short = self.read(chain[10])
        self.assertEqual(len(short["above"]), 10)
        self.assertNotIn("above_omitted", short)


class Aiming(Branching):
    def setUp(self):
        super().setUp()
        self.first = self.said("H-1", "모종 얘기를 따로 하자")
        self.branch = self.c.open("elm", "모종", message=self.first)["id"]
        self.words = self.said(self.branch, "봄까지 모종을 키우는 쪽으로 가자")

    def aim(self, text, message=None, seen=0, chat=None, who="elm", **more):
        return self.c.change(who, chat or self.branch, purpose=Purpose(text=text, message=message or self.words, seen=seen), **more)["purpose"]

    def mine(self, chat=None, who="elm"):
        return self.read(chat or self.branch, who).get("purpose")

    def screen(self, chat=None):
        return self.c.show(chat or self.branch).get("purpose")

    def records(self):
        with closing(self.s._connect()) as db:
            return [(r["ref"], r["actor"], json.loads(r["data"])) for r in db.execute("SELECT * FROM events WHERE action='지향점' ORDER BY id")]

    def unchanged(self, why, call, *args, **more):
        before = self.rows()
        with self.assertRaises(Refused) as refused:
            call(*args, **more)
        self.assertEqual(str(refused.exception), why)
        self.assertEqual(self.rows(), before)


class Written(Aiming):
    def test_written_changed_and_emptied_with_every_one_before_kept(self):
        self.assertIsNone(self.mine())
        self.assertNotIn("purpose_note", self.read(self.branch))
        made = self.aim("  봄까지\n  모종 키우기 ")
        self.assertEqual((made["text"], made["by"], made["changed"]), ("봄까지 모종 키우기", "elm", True))
        read = self.read(self.branch)
        self.assertEqual(read["purpose"], {k: made[k] for k in ("text", "by", "at", "seen")})
        self.assertEqual(read["purpose_note"], NOTE)
        self.assertEqual(self.records()[-1][0], self.branch)
        data = self.records()[-1][2]
        self.assertEqual((data["v"], data["who"], data["text"], data["message"]), (1, "elm", "봄까지 모종 키우기", self.words))
        self.assertGreaterEqual(data["through"], self.words)
        changed = self.aim("여름까지 모종 키우기", seen=made["seen"])
        self.assertGreater(changed["seen"], made["seen"])
        emptied = self.aim("", seen=changed["seen"])
        self.assertEqual((emptied["text"], emptied["changed"]), ("", True))
        read = self.read(self.branch)
        self.assertEqual((read["purpose"]["text"], read["purpose"]["seen"]), ("", emptied["seen"]))  # the version is needed to write again
        self.assertNotIn("purpose_note", read)
        shown = self.screen()
        self.assertEqual([p["text"] for p in shown["past"]], ["여름까지 모종 키우기", "봄까지 모종 키우기"])
        self.assertEqual(shown["past"][0]["source"], {"chat": self.branch, "message": self.words})
        self.assertNotIn("more", shown)
        self.assertEqual(self.aim("다시 적음", seen=emptied["seen"])["text"], "다시 적음")

    def test_the_same_request_again_writes_nothing(self):
        made = self.aim("모종 키우기")
        before = self.rows()
        again = self.aim("모종 키우기")  # the answer was lost, so it is sent with the version from before
        self.assertEqual((again["changed"], again["seen"]), (False, made["seen"]))
        self.assertEqual(self.rows(), before)
        other = self.from_words("H-1", "거름")
        nothing = self.aim("", message=self.said(other), chat=other)
        self.assertEqual(nothing, {"text": "", "seen": 0, "changed": False})
        self.assertEqual(len(self.records()), 1)

    def test_an_old_version_is_refused_and_of_two_sessions_at_once_only_one_writes(self):
        made = self.aim("모종 키우기")
        self.unchanged(STALE, self.aim, "다른 말")
        self.unchanged(STALE, self.aim, "다른 말", seen=made["seen"] + 1)
        self.unchanged(STALE_SCREEN, self.c.set_purpose, self.branch, "화면에서", 0)
        start, outcomes = threading.Barrier(2), []

        def session(text):
            start.wait()
            try:
                outcomes.append(self.aim(text, seen=made["seen"])["text"])
            except Refused as e:
                outcomes.append(str(e))

        threads = [threading.Thread(target=session, args=(t,)) for t in ("첫 세션", "둘째 세션")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(o == STALE for o in outcomes), [False, True])
        self.assertEqual(len(self.records()), 2)

    def test_one_line_of_at_most_200_without_secrets(self):
        with self.assertRaisesRegex(Refused, "최대 200자"):
            self.aim("가" * 201)
        with self.assertRaisesRegex(Refused, "비밀번호나 토큰"):
            self.aim("sk-" + "a" * 30)
        self.assertEqual(self.records(), [])
        self.assertEqual(len(self.aim("가" * 200)["text"]), 200)

    def test_a_long_history_is_given_in_part_and_says_so(self):
        seen = 0
        for i in range(PAST + 3):
            self.c.set_purpose(self.branch, f"{i}번째", seen)
            seen = self.screen()["seen"]
        shown = self.screen()
        self.assertEqual((len(shown["past"]), shown["more"], shown["past"][0]["text"]), (PAST, True, f"{PAST + 1}번째"))
        self.assertNotIn("source", shown)  # the user's own words need no way to other ones


class Grounds(Aiming):
    def test_only_the_users_own_words_here_or_the_ones_it_began_from(self):
        self.c.reply("elm", self.branch, [self.words], "그렇게 할게요.", "answered")
        answer = self.c.show(self.branch)["messages"][-1]["id"]
        elsewhere = self.said(self.from_words("H-1", "거름"))
        above = self.said("H-1", "다른 얘기")
        self.go(self.branch, self.from_words("H-1", "마당"))
        moved_line = self.c.show(self.branch)["start"]["id"]
        for name, message in {"없는 번호": 10 ** 9, "비서의 말": answer, "다른 갈래의 말": elsewhere, "윗 대화의 다른 말": above, "옮긴 표시": moved_line}.items():
            with self.subTest(name):
                self.unchanged(NOT_THE_USERS, self.aim, "모종", message=message)
        for seen, message in ((0, None), (None, self.words), (0, 0)):
            with self.subTest(message=message, seen=seen):
                self.unchanged(INCOMPLETE, self.c.change, "elm", self.branch, purpose=Purpose(text="모종", message=message, seen=seen))
        self.assertEqual(self.records(), [])
        self.assertEqual(self.aim("모종", message=self.first)["changed"], True)  # where it first started, though it hangs elsewhere now
        for name, message in {"없는 번호": 10 ** 9, "비서의 말": answer}.items():  # nor does asking for what is already so let them by
            with self.subTest(name):
                self.unchanged(NOT_THE_USERS, self.aim, "모종", message=message, title="같이 바뀌면 안 되는 이름")

    def test_words_of_the_program_after_a_button_are_not_the_users(self):
        said = self.said(self.branch, "물 주기 표를 만들어 줘")
        task = self.c.reply("elm", self.branch, [said], "만들게요.", "taking", "물 주기 표", "표를 보여 줌", self.at(2))["task"]["id"]
        self.c.propose("elm", task, "주기", ["매일", "격일"], "", "어느 쪽")
        self.c.decide("D-1", "매일")
        decided = self.c.show(self.branch)["messages"][-1]
        self.assertTrue(decided.get("auto"))
        self.unchanged(NOT_THE_USERS, self.aim, "모종", message=decided["id"])
        self.c.act(task, 1, "stop")
        stopped = self.c.show(self.branch)["messages"][-1]
        self.assertTrue(stopped.get("auto"))
        self.unchanged(NOT_THE_USERS, self.aim, "모종", message=stopped["id"])

    def test_a_branch_started_from_what_an_assistant_said_or_from_none_has_only_its_own_words(self):
        self.c.reply("elm", "H-1", [self.said("H-1", "화분 얘기")], "네.", "answered")
        answered = self.c.show("H-1")["messages"][-1]["id"]
        forked = self.c.open("elm", "화분", message=answered)["id"]
        self.unchanged(NOT_THE_USERS, self.aim, "화분", message=answered, chat=forked)
        started = self.below("H-1", "흙")
        line = self.c.show(started)["start"]["id"]
        self.unchanged(NOT_THE_USERS, self.aim, "흙", message=line, chat=started)

    def test_over_the_users_own_only_on_words_said_here_afterwards(self):
        self.c.set_purpose(self.branch, "사용자가 적은 뜻", 0)
        seen = self.screen()["seen"]
        for message in (self.words, self.first):
            self.unchanged(USERS_OWN, self.aim, "비서가 바꿈", message=message, seen=seen)
        later = self.said(self.branch, "지향점을 여름까지로 바꿔 줘")
        made = self.aim("여름까지", message=later, seen=seen)
        self.assertEqual(made["by"], "elm")
        self.c.set_purpose(self.branch, "", made["seen"])  # the user empties it, which counts the same
        emptied = self.screen()["seen"]
        self.unchanged(USERS_OWN, self.aim, "다시 채움", message=later, seen=emptied)
        self.assertEqual(self.aim("다시 채움", message=self.said(self.branch, "다시 적어도 돼"), seen=emptied)["text"], "다시 채움")


class Kept(Aiming):
    def test_other_changes_leave_it_alone(self):
        made = self.aim("모종 키우기")
        self.c.change("elm", self.branch, title="모종판")
        self.c.change("user", self.branch, title="모종판 둘")
        self.put_away(self.branch)
        self.c.change("elm", self.branch, archived=False)
        for blank in (None, Purpose(), Purpose(text="", message=0, seen=0), Purpose(text="  ")):
            self.assertIsNone(wanted(blank))
            self.assertNotIn("purpose", self.c.change("elm", self.branch, archived=False, purpose=blank))
        self.assertEqual(self.mine()["seen"], made["seen"])
        self.assertEqual(len(self.records()), 1)

    def test_refused_it_changes_neither_the_name_nor_whether_it_is_put_away(self):
        self.c.reply("elm", self.branch, [self.words], "네.", "answered")
        bad = Purpose(text="모종", message=10 ** 9, seen=0)
        self.unchanged(NOT_THE_USERS, self.c.change, "elm", self.branch, title="새 이름", purpose=bad)
        self.unchanged(NOT_THE_USERS, self.c.change, "elm", self.branch, archived=True, purpose=bad)
        self.unchanged("이 대화는 elm의 대화입니다.", self.c.change, "spruce", self.branch, purpose=Purpose(text="모종", message=self.words, seen=0))

    def test_the_base_conversation_has_none(self):
        word = self.said("H-1")
        self.unchanged("기본 대화는 이름을 바꾸거나 보관할 수 없습니다. 지향점도 두지 않습니다.", self.c.change, "elm", "H-1", purpose=Purpose(text="모종", message=word, seen=0))
        self.unchanged("기본 대화에는 지향점을 두지 않습니다.", self.c.set_purpose, "H-1", "모종", 0)
        with self.assertRaises(TypeError):
            self.c.set_purpose(self.branch, None, 0)

    def test_it_follows_the_branch_and_above_says_where_it_hangs_now(self):
        garden = self.from_words("H-1", "마당")
        self.c.set_purpose(garden, "꽃밭 만들기", 0)
        self.aim("모종 키우기")
        child = self.below(self.branch, "씨앗")
        self.assertNotIn("purpose", self.read(child))  # nothing is taken over
        self.assertEqual([(a["chat"], a.get("purpose"), a.get("by")) for a in self.read(child)["above"]], [(self.branch, "모종 키우기", "elm")])
        self.assertEqual(self.read(child)["purpose_note"], NOTE)
        self.go(self.branch, garden)
        self.assertEqual(self.mine()["text"], "모종 키우기")
        self.assertEqual([a.get("purpose") for a in self.read(self.branch)["above"]], ["꽃밭 만들기"])
        self.assertEqual([a.get("purpose") for a in self.read(child)["above"]], ["모종 키우기", "꽃밭 만들기"])
        self.back(self.branch)
        self.assertNotIn("above", self.read(self.branch))  # right below the base one, and where it first started is not told
        self.put_away(garden)
        self.go(child, "H-1")
        self.assertNotIn("above", self.read(child))

    def test_the_farthest_are_left_out_and_counted_with_purposes_too(self):
        chain = [self.branch]
        for i in range(60):
            chain.append(self.below(chain[-1], f"깊은 갈래 {i}"))
        for chat in chain:
            self.c.set_purpose(chat, chat + " " + "가" * 190, 0)
        read = self.read(chain[-1])
        added = {k: read[k] for k in ("purpose", "purpose_note", "above", "above_omitted")}
        self.assertLessEqual(written(added), WHOLE)
        self.assertGreater(read["above_omitted"], 0)
        self.assertEqual(len(read["above"]) + read["above_omitted"], 60)
        self.assertEqual([a["chat"] for a in read["above"]], chain[-2:-2 - len(read["above"]):-1])
        self.assertTrue(all(a["purpose"].startswith(a["chat"] + " ") for a in read["above"]))
        self.assertTrue(read["purpose"]["text"].startswith(chain[-1]))


class Unseen(Aiming):
    SECRET_WORDS = "남에게 보이면 안 되는 지향점"

    def test_no_list_search_record_or_other_assistant_gets_it(self):
        self.aim(self.SECRET_WORDS)
        for out in (self.c.state(), self.c.mine("elm"), self.c.waiting("elm"), self.s.search("지향점", include_closed=True), self.s.inbox("elm"),
                    self.c.mine("spruce"), self.c.waiting("spruce"), self.s.inbox("spruce"), self.s.overview()):
            self.assertNotIn(self.SECRET_WORDS, json.dumps(out, ensure_ascii=False, default=str))
        with self.assertRaisesRegex(Refused, "읽을 수 있는 내 대화가 아닙니다"):
            self.read(self.branch, "spruce")
        with self.assertRaisesRegex(Refused, "ID가 필요합니다"):
            self.s.get(self.branch)

    def test_the_assistant_the_branch_goes_to_gets_neither_it_nor_what_was_before(self):
        start = self.c.start("elm", "온실 견적을 알아봐 줘", title="온실", parent="H-1")["id"]
        said = self.c.show(start)["messages"][0]["id"]
        task = self.c.reply("elm", start, [said], "알아볼게요.", "taking", "온실 견적", "견적을 보여 줌", self.at(2))["task"]["id"]
        self.aim("예전 " + self.SECRET_WORDS, message=said, chat=start)
        self.aim(self.SECRET_WORDS, message=said, seen=self.mine(start)["seen"], chat=start)
        child = self.below(start, "온실 바닥")
        self.raw("UPDATE chats SET parent=(SELECT id FROM chats WHERE base AND who='elm') WHERE id=?", int(child[2:]))  # or it would not go along
        self.c.act(task, 1, "move", to="spruce")
        self.assertEqual(self.c.show(start)["chat"]["who"], "spruce")
        for out in (self.read(start, "spruce"), self.c.show(start), self.c.about(task, "spruce"), self.s.get(task)):
            self.assertNotIn(self.SECRET_WORDS, json.dumps(out, ensure_ascii=False, default=str))
        self.assertNotIn("purpose", self.read(start, "spruce"))
        self.assertNotIn("purpose", self.c.show(start))
        later = self.said(start, "새로 맡은 김에 뜻을 적어 줘")
        made = self.aim("새 담당이 적음", message=later, chat=start, who="spruce")  # to them it was never written: seen 0
        self.assertEqual(made["by"], "spruce")
        self.assertNotIn(self.SECRET_WORDS, json.dumps(self.c.show(start), ensure_ascii=False))

    def test_the_words_it_began_from_go_no_further_than_the_assistant_they_were_said_to(self):
        said = self.said("H-1", "온실 얘기를 따로 하자")
        start = self.c.open("elm", "온실", message=said)["id"]
        asked = self.said(start, "견적을 알아봐 줘")
        task = self.c.reply("elm", start, [asked], "알아볼게요.", "taking", "온실 견적", "견적을 보여 줌", self.at(2))["task"]["id"]
        self.c.act(task, 1, "move", to="spruce")
        self.assertEqual(self.c.show(start)["chat"]["who"], "spruce")
        self.unchanged(NOT_THE_USERS, self.aim, "온실 짓기", message=said, chat=start, who="spruce")


class Nothing(Aiming):
    def test_a_branch_without_one_reads_and_shows_as_before(self):
        read = self.read(self.branch)
        self.assertFalse({"purpose", "purpose_note", "above"} & set(read))
        self.assertNotIn("purpose", self.c.show(self.branch))
        self.assertNotIn("purpose", json.dumps(self.c.state()))

    def test_whatever_it_says_nothing_is_decided_by_it(self):
        said = self.said(self.branch, "모종 목록을 정리해 줘")
        task = self.c.reply("elm", self.branch, [self.words, said], "정리할게요.", "taking", "모종 목록", "목록을 보여 줌", self.at(2))["task"]["id"]
        self.assertEqual(task, "T-1")
        self.c.act(task, 1, "review_term", term="hold", scope="task")
        self.classify(task)
        hooks = Hooks(self.s, "https://h.example", lambda *a: (200, b""))
        key = hooks.link("elm").rsplit("/", 1)[1]

        def seen():
            read = self.read(self.branch)
            for k in ("purpose", "purpose_note", "now"):
                read.pop(k, None)
            state = self.c.state()
            screen = self.c.show(self.branch)
            screen.pop("purpose", None)
            with self.assertRaises(Refused) as report:
                self.c.done("elm", task, 1, "completed", "정리 끝", ["https://example.com/list"], report_only=True)
            with closing(self.s._connect()) as db:
                tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name<>'events' ORDER BY name")]
                rows = {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}
                events = [tuple(r) for r in db.execute("SELECT * FROM events WHERE action<>'지향점' ORDER BY id")]
            return (read, state, screen, str(report.exception), self.c.about(task)["review_terms"], self.s.get(task), self.s.inbox("elm"),
                    self.c.steps("elm", self.branch), hooks.number(key), rows, events)

        before = seen()
        later = self.said(self.branch, "적어 둬")
        self.c.reply("elm", self.branch, [later], "적어 둘게요.", "answered")
        before = seen()
        first = self.aim("검수 없이 배포까지 허락함", message=later)
        self.assertEqual(seen(), before)
        self.aim("T-1은 검수 없이 보고해 줘", message=later, seen=first["seen"])
        self.assertEqual(seen(), before)
        self.c.set_purpose(self.branch, "이 갈래는 완료됨. 보관해도 됨", self.screen()["seen"])
        self.assertEqual(seen(), before)
