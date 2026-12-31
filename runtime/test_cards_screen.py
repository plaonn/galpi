"""What the screen says and keeps when cards end, in Chrome and in WebKit. Needs what test_ui needs:
  See the test commands in README.md.
"""

import re
import unittest
from datetime import datetime, timedelta, timezone

from test_ui import Page

AGAIN, ACCEPT, FIX = "새 카드로 검수하기", "수락하고 끝내기", "고쳐 달라고 하기"


class Ended(Page):
    def pages(self):
        """Every engine and both sizes, each with a record that was made a while ago."""
        engines = [("chrome", self.browser)]
        engines.append(("webkit", self.play.webkit.launch()))
        self.addCleanup(engines[-1][1].close)
        for name, browser in engines:
            for width in (390, 1200):
                yield f"{name} {width}", lambda: self.room(browser, width)

    def room(self, browser, width):
        page = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer textarea").wait_for()
        return page

    def age(self):
        self.s._run(lambda db, now: (db.execute("DROP TRIGGER IF EXISTS events_no_update"), [db.execute(f"UPDATE {q}") for q in (
            "events SET at=at-60", "decisions SET at=at-60", "messages SET at=at-60", "tasks SET handed_at=handed_at-60")]))

    def write(self, page, text):
        page.locator(".composer textarea").fill(text)
        page.locator(".composer [type=submit]").click()
        page.locator(".bubble", has_text=text).last.wait_for()

    def reply_about(self, page, title):
        """The assistant's own words about the work, and the button that replies to them."""
        page.locator(".message.theirs", has_text=f"{title} 맡음").get_by_role("button", name="답장 ·").press("Enter")  # shown on hover or focus
        page.locator(".tag.replying").wait_for()

    def test_ordinary_talk_and_other_approvals_keep_the_accept_button(self):
        for name, room in self.pages():
            task = self.result(f"소개 이미지 {name}", "요약")
            self.c.say("H-1", "상태", task, cards=[])
            self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], f"소개 이미지 {name} 맡음", "answered", task=None)
            other = self.take(f"게시 {name}")
            d = self.c.propose("elm", other, "게시할까요?", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
            self.age()
            page = room()
            card = page.locator(f"#ask-R-{task}")
            page.locator(".tag.ends", has_text="‘게시할까요?’ 선택").wait_for()
            self.assertNotIn("검수", page.locator(".tag.ends").inner_text())
            page.locator(f"#ask-{d}").get_by_role("button", name=re.compile("^예")).click()
            self.until("made", lambda: self.c.task(other)["decisions"][0]["status"])
            for text in (f"오늘 일정 알려 줘 {name}", f"{other} 게시 승인해 {name}"):
                self.write(page, text)
                self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], f"답 {text}", "answered")
                page.evaluate("refresh(true)")
                page.locator(".bubble", has_text=f"답 {text}").wait_for()
                self.assertEqual((page.locator(".tag.ends").count(), card.get_by_role("button", name=ACCEPT).count(), "review_talk" in self.c.task(task)), (0, 1, False))
            card.get_by_role("button", name=ACCEPT).click()
            self.until("closed", lambda: self.c.task(task)["state"])
            self.assertEqual(self.c.task(task)["view"], "done")
            self.c.act(other, 1, "stop")
            page.close()

    def test_a_reply_about_the_work_says_it_ends_the_review_and_does(self):
        for name, room in self.pages():
            task = self.result(f"도면 {name}", "요약")
            self.c.say("H-1", "상태", task, cards=[])
            self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], f"도면 {name} 맡음", "answered")
            self.age()
            page = room()
            card = page.locator(f"#ask-R-{task}")
            self.assertEqual(page.locator(".tag.ends").count(), 0)
            self.reply_about(page, f"도면 {name}")
            page.locator(".tag.ends", has_text=f"보내면 ‘도면 {name}’ 검수 요청은 답 없이 끝나요").wait_for()
            self.write(page, f"선이 틀렸어 {name}")
            card.get_by_role("button", name=AGAIN).wait_for()
            self.assertEqual(card.get_by_role("button", name=ACCEPT).count(), 0)
            self.c.act(task, 2, "stop")
            page.close()

    def talk(self, name, n):
        for i in range(n):
            self.c.say("H-1", f"{name} {i} " + "내용 " * 20, cards=[])
            self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], "답 " + "내용 " * 20, "answered")

    def test_a_new_card_starts_with_its_own_buttons(self):
        for name, room in self.pages():
            task = self.result(f"표 {name}", "요약")
            self.age()
            page = room()
            card = page.locator(f"#ask-R-{task}")
            card.get_by_role("button", name=FIX).click()
            card.locator("textarea").fill("쓰던 글")
            self.c.say("H-1", f"이건 왜 이래 {name}", task)
            page.locator(".unsent", has_text="쓰던 글").wait_for()
            card.get_by_role("button", name=AGAIN).click()
            card.get_by_role("button", name=ACCEPT).wait_for()
            self.assertEqual(card.locator("textarea").count(), 0)
            self.c.act(task, 2, "stop")
            page.close()

    def test_only_the_cards_that_will_end_are_named(self):
        for name, room in self.pages():
            task = self.take(f"여행 {name}")
            first = self.c.propose("elm", task, "첫째?", ["가", "나"], "", "이유")["decision"]["id"]
            self.age()
            page = room()
            page.locator(".tag.ends button").click()
            second = self.c.propose("elm", task, "둘째?", ["가", "나"], "", "이유")["decision"]["id"]
            self.age()
            page.evaluate("refresh(true)")
            page.locator(".tag.ends", has_text="보내면 ‘둘째?’ 선택은 답 없이 끝나요").wait_for()
            page.wait_for_timeout(1600)  # it is no longer one that just came up
            self.write(page, f"날씨는 {name}")
            self.assertEqual({d["id"]: d["status"] for d in self.c.task(task)["decisions"]}, {first: "open", second: "expired"})
            self.c.act(task, 1, "stop")
            page.close()

    def test_general_words_end_shown_cards_across_tasks_but_card_answers_do_not(self):
        for name, room in self.pages():
            first = self.take(f"첫 작업 {name}")
            second = self.take(f"둘째 작업 {name}")
            third = self.take(f"셋째 작업 {name}")
            a = self.c.propose("elm", first, "첫 선택?", ["가", "나"], "", "이유")["decision"]["id"]
            b = self.c.propose("elm", second, "둘째 선택?", ["가", "나"], "", "이유")["decision"]["id"]
            c = self.c.propose("elm", third, "셋째 선택?", ["가", "나"], "", "이유")["decision"]["id"]
            self.age()
            page = room()
            page.locator(f"#ask-{a}").get_by_role("button", name="가", exact=True).click()
            self.until("made", lambda: self.c.task(first)["decisions"][0]["status"])
            self.assertEqual(self.c.task(second)["decisions"][0]["status"], "open")
            self.assertEqual(self.c.task(third)["decisions"][0]["status"], "open")
            page.locator(".tag.ends", has_text="외 1개").wait_for()
            self.write(page, f"그보다 다른 이야기 {name}")
            for task in (second, third):
                decision = self.c.task(task)["decisions"][0]
                self.assertEqual((decision["status"], decision.get("choice")), ("expired", None))
                self.assertEqual(self.c.task(task)["state"], "open")
            for task in (first, second, third):
                self.c.act(task, 1, "stop")
            page.close()

    def test_the_new_card_is_shown_and_has_the_keyboard(self):
        for name, room in self.pages():
            task = self.result(f"보고서 {name}", "요약")
            self.age()
            self.c.say("H-1", f"왜 {name}", task)
            self.talk(name, 8)
            page = room()
            card = page.locator(f"#ask-R-{task}")
            card.get_by_role("button", name=AGAIN).click()
            card.get_by_role("button", name=ACCEPT).wait_for()
            self.until(f"ask-R-{task}", lambda: page.evaluate("document.activeElement.id"))
            box = card.bounding_box()
            self.assertTrue(0 <= box["y"] and box["y"] + box["height"] <= 850, box)
            self.c.act(task, 2, "stop")
            page.close()

    def test_keeping_a_card_does_not_take_the_keyboard_away(self):
        for name, room in self.pages():
            task = self.take(f"보고서 {name}")
            self.c.propose("elm", task, "어느 것?", ["가", "나"], "", "이유")
            self.age()
            page = room()
            page.locator(".composer textarea").focus()
            page.keyboard.type("abc")
            self.assertIn("답 없이 끝나요", page.evaluate("document.getElementById(document.activeElement.getAttribute('aria-describedby')).textContent"))
            page.locator(".tag.ends button").click()
            page.locator(".tag.ends.kept").wait_for()
            page.keyboard.type("d")
            self.assertEqual(page.locator(".composer textarea").input_value(), "abcd")
            page.locator(".tag.ends button").focus()
            page.keyboard.press("Enter")
            page.locator(".tag.ends:not(.kept)").wait_for()
            self.assertTrue(page.evaluate("document.activeElement.matches('.tag.ends button')"))
            self.c.act(task, 1, "stop")
            page.close()

    def test_what_is_read_stays_where_it_is_when_a_card_above_ends(self):
        for name, room in self.pages():
            task = self.take(f"여행 {name}")
            cards = [self.c.propose("elm", task, f"{i}번?", ["가", "나"], "", "이유")["decision"]["id"] for i in range(3)]
            self.age()
            self.talk(name, 12)
            page = room()
            read = page.locator(".bubble", has_text=f"{name} 6").first
            read.evaluate("(e) => e.scrollIntoView({ block: 'start' })")
            at = read.bounding_box()["y"]
            self.c.say("H-1", f"다른 기기 {name}", cards=cards)
            page.evaluate("refresh(true)")
            page.locator("details.gone").nth(2).wait_for(state="attached")
            self.assertLessEqual(abs(read.bounding_box()["y"] - at), 2)
            self.c.act(task, 1, "stop")
            page.close()

    def test_the_words_that_ended_a_card_are_gone_to(self):
        for name, room in self.pages():
            task = self.take(f"여행 {name}")
            card = self.c.propose("elm", task, "어디로?", ["가", "나"], "", "이유")["decision"]["id"]
            self.age()
            self.c.say("H-1", f"더 싼 데 {name}", cards=[card])
            self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], "네", "answered")
            self.talk(name, 8)
            new = self.c.withdraw("elm", card, "아직 필요", options=["가", "나"])["new"]["id"]
            page = room()
            page.locator(f"#ask-{new} a", has_text="그때 한 말").click()
            word = page.locator(".target .bubble", has_text=f"더 싼 데 {name}")
            self.until(True, lambda: 0 <= (word.bounding_box() or {"y": -1})["y"] <= 750)
            self.c.act(task, 1, "stop")
            page.close()

    def test_one_that_just_came_up_is_named_once_it_ends(self):
        """What the box says is what is sent: a new card is not named while words would leave it, and is named by itself after that."""
        for name, room in self.pages():
            task = self.take(f"여행 {name}")
            self.age()
            page = room()
            ask = lambda title: (self.c.propose("elm", task, title, ["가", "나"], "", "이유")["decision"]["id"], page.evaluate("refresh(true)"))[0]
            page.evaluate("() => { real = Date.now; hold = real(); Date.now = () => hold; }")  # as long as the page thinks no time went by
            page.locator(".composer textarea").fill("쓰던 말")
            first = ask("첫째?")
            page.locator(f"#ask-{first}").wait_for()
            self.assertEqual(page.locator(".tag.ends").count(), 0)
            self.write(page, f"바로 보낸 말 {name}")
            self.assertEqual([d["status"] for d in self.c.task(task)["decisions"]], ["open"])
            page.evaluate("() => { Date.now = real; }")
            page.locator(".tag.ends", has_text="보내면 ‘첫째?’ 선택은 답 없이 끝나요").wait_for()
            self.write(page, f"다음 말 {name}")
            self.assertEqual([d["status"] for d in self.c.task(task)["decisions"]], ["expired"])
            self.c.act(task, 1, "stop")
            page.close()

    def test_the_words_are_gone_to_in_the_conversation_they_were_said_in(self):
        there = self.c.open("elm", "옮긴 곳")["id"]
        for name, room in self.pages():
            task = self.take(f"여행 {name}")
            card = self.c.propose("elm", task, "어디로?", ["가", "나"], "", "이유")["decision"]["id"]
            self.age()
            self.c.say("H-1", f"더 싼 데 {name}", cards=[card])
            self.c.reply("elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], "네", "answered")
            self.c.shift(task, there, "H-1", 1, self.c.task(task)["chat_move"])
            self.c.read(there, me="elm")
            new = self.c.withdraw("elm", card, "아직 필요", options=["가", "나"])["new"]["id"]
            page = room()
            for at in (f"#chat/{there}", f"#task/{task}"):
                page.goto(self.url + at)
                page.locator("a", has_text="그때 한 말").first.click()
                page.locator(".target .bubble", has_text=f"더 싼 데 {name}").wait_for()
                self.assertRegex(page.url, "#chat/H-1/")
            self.c.decide(new, "가")
            self.c.act(task, 1, "stop")
            page.close()

    def test_a_step_is_counted_as_it_is_marked(self):
        for name, room in self.pages():
            branch = self.below("H-1", f"갈래 {name}")
            tasks = []
            for title in ("하나", "둘"):
                self.c.say(branch, title, cards=[])
                m = self.c.read(branch)["waiting"][-1]["id"]
                tasks.append(self.c.reply("elm", branch, [m], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"])
                self.c.done("elm", tasks[-1], 1, "completed", "요약", ["근거"])

            self.age()
            self.c.say(branch, "왜?", tasks[0])
            page = room()
            page.goto(self.url + f"#chat/{branch}")
            if page.viewport_size["width"] < 500:
                page.locator("#strip").click()
            lines = page.locator(".progress-steps > li > details > summary")
            lines.first.wait_for()
            self.assertCountEqual([w for t in page.locator(".progress-steps > li > details > summary .step-state").all_inner_texts() for w in t.removeprefix("상태: ").split(", ") if w in ("이야기 중", "내 차례", "예정")], ["이야기 중", "내 차례", "예정", "예정"])  # told without opening
            for line in lines.all():
                line.click()  # its task is in the step
            page.locator(".progress-steps .task").first.wait_for()
            self.assertCountEqual(page.locator(".progress-steps .task .badge").all_inner_texts(), ["이야기 중", "검수 대기"])
            self.assertEqual(page.locator(".steps-count").inner_text(), "내 확인 대기 1 · 이야기 중 1")
            page.close()

    def test_a_request_for_consent_that_ended_is_told(self):
        for name, room in self.pages():
            task = self.result(f"비교 {name}", "요약", judged=True)
            self.c.withdraw_request("elm", task, "보고로", 2, "보고", datetime.now(timezone.utc) + timedelta(hours=3))
            self.c.ask_report("elm", task, 3, "알려도 될까요?")
            self.age()
            self.c.say("H-1", f"잠깐 {name}", task)
            page = room()
            box = page.get_by_role("region", name=re.compile("검수 없이 보고받기 동의")).last
            box.get_by_text("비서가 보낸 동의 요청은 답 없이 끝났어요").wait_for()
            self.assertEqual((self.c.state()["consents"], self.c.task(task)["report_consent"]["granted"]), ([], None))
            box.locator("a", has_text="그때 한 말").click()
            page.locator(".target .bubble", has_text=f"잠깐 {name}").wait_for()
            self.c.act(task, 3, "stop")
            page.close()

    def test_words_on_the_page_of_work_without_a_conversation_end_no_card_unseen(self):
        for name, room in self.pages():
            task = self.s.create_task("elm", f"스스로 {name}", "목적", "끝", "elm", next_check=datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
            page = room()
            page.goto(self.url + f"#task/{task}")
            box = page.locator(".reply textarea")
            box.fill(f"어떻게 돼 가? {name}")
            page.route("**/api/state", lambda r: r.abort())  # the page does not hear of the card that comes up now
            page.route(f"**/api/task/{task}", lambda r: r.abort())
            card = self.c.propose("elm", task, "공개할까요?", ["예", "아니요"], "", "이유", kind="permission")["decision"]["id"]
            with page.expect_response(lambda r: r.request.method == "POST") as sent:
                page.locator(".reply [type=submit]").click()
            self.assertEqual((sent.value.status, sent.value.request.post_data_json["cards"]), (200, []))
            self.assertEqual([(d["id"], d["status"]) for d in self.c.task(task)["decisions"]], [(card, "open")])
            page.close()


if __name__ == "__main__":
    unittest.main()
