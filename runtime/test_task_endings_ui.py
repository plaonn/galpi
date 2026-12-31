"""Ending a task from its cards, and what stays on the branch's list after it. Synthetic records; Chrome and WebKit."""

from datetime import datetime, timedelta, timezone
import unittest

from test_ui import Page, sync_playwright

STOP, AGAIN, ACCEPT = "그만두기", "다시 맡기기", "수락하고 끝내기"
NEXT = "설계대로 합성 화면을 구현하기 " + "아주긴설명" * 12


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Endings(Page):
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine != "chromium":
            browser = getattr(self.play, self.engine).launch()
            self.addCleanup(browser.close)
            self.browser = browser

    def room(self, hash, width):
        page = self.browser.new_page(viewport={"width": width, "height": 850})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.fail(e))
        page.goto(self.url + hash)
        return page

    def work(self, chat, title):
        self.c.say(chat, title + ". 결과는 내가 검수할게", cards=[])
        m = self.c.read(chat)["waiting"][-1]["id"]
        task = self.c.reply("elm", chat, [m], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.classify(task, "hold")
        return task

    def plan(self, chat, *texts):
        out = self.c.steps("elm", chat)
        self.c.change_steps("elm", chat, out["version"], "합성 계획", [{"do": "add", "text": t} for t in texts])

    def narrow_fits(self, page, width):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
        for box in page.locator(".steps-left:visible, main .btn:visible").all():
            at = box.bounding_box()
            self.assertLessEqual(at["x"] + at["width"], width)

    def test_an_unfinished_result_can_be_stopped_or_asked_again_from_its_card(self):
        self.c.state()
        chat = self.grow("여행")["여행"]
        for width, where in ((344, "chat"), (1280, "task")):
            with self.subTest(width=width, where=where):
                title = f"못 한 일 {width}"
                task = self.work(chat, title)
                self.s.done("elm", task, 1, "not_completed", "합성 자리가 없음")
                page = self.room(f"#chat/{chat}" if where == "chat" else f"#task/{task}", width)
                card = page.locator(f"#ask-R-{task}") if where == "chat" else page.locator("main .card.mine")
                stop, box = card.get_by_role("button", name=STOP), page.locator("dialog")
                stop.click()
                box.get_by_text("되돌릴 수 없어요.").wait_for()
                box.get_by_role("button", name="그대로 두기").click()
                box.wait_for(state="hidden")
                self.assertEqual((self.c.task(task)["state"], self.c.task(task)["turn"]), ("open", 2))
                self.assertEqual(card.get_by_role("button", name=AGAIN).count(), 1)
                self.narrow_fits(page, width)
                stop.click()
                box.get_by_role("button", name=STOP).click()
                page.locator("#toast", has_text="작업을 그만뒀어요").wait_for()
                view = self.c.task(task)
                self.assertEqual((view["state"], view["view"]), ("closed", "cancelled"))
                page.goto(self.url + f"#task/{task}")
                page.get_by_text("끝낸 까닭: 사용자가 그만두기로 함").wait_for()
                page.goto(self.url + f"#chat/{chat}")
                page.locator(".decide.made summary", has_text=title).filter(has_text="그만두기로 했어요").wait_for()
                if width < 1180:
                    page.locator("#strip").click()
                page.locator(".progress-steps").wait_for()
                self.assertEqual([x["status"] for x in self.c.steps("elm", chat)["steps"] if task in x["owned_tasks"]], ["dropped"])
                page.close()

        task = self.work(chat, "다시 할 일")
        self.s.done("elm", task, 1, "not_completed", "합성 실패")
        page = self.room(f"#chat/{chat}", 390)
        card = page.locator(f"#ask-R-{task}")
        card.get_by_role("button", name=AGAIN).click()
        card.locator("textarea").fill("다른 방법으로")
        card.get_by_role("button", name=AGAIN).click()
        page.locator("#toast", has_text="다시 맡겼어요").wait_for()
        self.assertEqual((self.c.task(task)["state"], self.c.task(task)["turn"]), ("open", 3))

    def test_a_stop_asked_on_an_old_turn_is_refused(self):
        task = self.work("H-1", "그사이 바뀐 일")
        self.s.done("elm", task, 1, "not_completed", "합성 실패")
        page = self.room(f"#task/{task}", 390)
        page.locator("main .card.mine").get_by_role("button", name=STOP).click()
        page.locator("dialog").get_by_text("되돌릴 수 없어요.").wait_for()
        self.c.act(task, 2, "return", "다른 기기에서 다시 맡김", card=self.c.task(task)["review_card"])
        page.locator("dialog").get_by_role("button", name=STOP).click()
        page.locator("#toast", has_text="상황이 바뀌었습니다").wait_for()
        self.assertEqual((self.c.task(task)["state"], self.c.task(task)["turn"]), ("open", 3))

    def test_accepting_ends_the_task_and_says_what_is_still_on_the_list(self):
        self.c.state()
        chat = self.grow("설계")["설계"]
        task = self.work(chat, "설계 검토")
        self.plan(chat, NEXT, "둘째 걸음", "셋째 걸음", "넷째 걸음")
        self.c.set_purpose(chat, "합성 화면 완성하기", 0)
        self.s.done("elm", task, 1, "completed", "설계 검토 결과")
        tasks = lambda: self.s._run(lambda db, now: db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
        before = tasks()
        for width in (344, 1280):
            with self.subTest(width=width):
                page = self.room(f"#chat/{chat}", width)
                left = page.locator(f"#ask-R-{task} .steps-left")
                left.wait_for()
                for said in ("끝내는 것은 이 작업뿐이에요", "남은 걸음 4개", "합성 화면 완성하기", NEXT, "연결된 작업 없음", "예정", "실행 허가가 생기지 않아요", "나머지 걸음 1개"):
                    self.assertIn(said, left.inner_text())
                self.assertNotIn("설계 검토", left.inner_text())  # its own step ends with it
                self.assertNotIn("진행 중", left.inner_text())
                self.narrow_fits(page, width)
                page.close()
        page = self.room(f"#chat/{chat}", 390)
        page.locator(f"#ask-R-{task}").get_by_role("button", name=ACCEPT).click()
        page.locator("#toast", has_text="수락했어요").wait_for()
        left = page.locator(".messages .steps-left", has_text="끝난 것은 이 작업이에요")
        left.wait_for()
        self.assertEqual(page.locator(".steps-left").count(), 1)
        self.assertIn("끝난 것은 이 작업이에요. 이 대화에 남은 걸음 4개", left.inner_text())
        self.narrow_fits(page, 390)
        page.goto(self.url + f"#task/{task}")
        page.locator(".steps-left", has_text=NEXT).wait_for()
        self.assertEqual(tasks(), before)
        self.assertEqual([x["status"] for x in self.c.steps("elm", chat)["steps"]], ["done", "todo", "todo", "todo", "todo"])

    def test_the_list_tells_who_holds_a_step_and_only_what_is_recorded(self):
        self.c.state()
        chat = self.grow("구현")["구현"]
        first, second = self.work(chat, "설계"), self.work(chat, "구현 작업")
        self.s.done("elm", first, 1, "completed", "요약")
        page = self.room(f"#task/{first}", 390)
        text = page.locator(".steps-left").inner_text()
        self.assertRegex(text, r"맡음 · 시작 기록 없음[\s\S]*구현 작업[\s\S]*담당 elm · 맡음")
        self.assertNotIn("진행 중", text)

    def test_nothing_is_said_where_nothing_is_left(self):
        self.c.state()
        chat = self.grow("하나")["하나"]
        for where in ("H-1", chat):
            task = self.work(where, f"혼자 {where}")
            self.s.done("elm", task, 1, "completed", "요약")
            page = self.room(f"#task/{task}", 390)
            page.get_by_role("button", name=ACCEPT).click()
            page.locator(".head .badge", has_text="완료").wait_for()
            self.assertEqual(page.locator(".steps-left").count(), 0)
            page.close()


class EndingsWebKit(Endings):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
