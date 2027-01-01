"""Ending a task from its cards, and what stays on the branch's list after it. Synthetic records; Chrome and WebKit."""

from datetime import datetime, timedelta, timezone
import json
import unittest

from test_chat import ended_as_before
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


    def test_what_was_stopped_without_a_result_card_is_found_in_its_conversation(self):
        self.c.state()
        chat, other = self.grow("기록")["기록"], self.grow("다른")["다른"]
        stopped, running = self.work(chat, "그만둘 일 " + "아주긴제목" * 10), self.work(chat, "하는 일")
        accepted, finished = self.work(chat, "수락한 일"), self.work(chat, "직접 끝낸 일")
        elsewhere = self.work(other, "다른 갈래 일")
        self.c.act(elsewhere, 1, "stop")
        self.s.done("elm", accepted, 1, "completed", "요약")
        self.c.act(accepted, 2, "accept")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now - 3600, int(finished[2:]))))
        self.c.act(finished, 1, "finish")
        page = self.room(f"#task/{stopped}", 344)
        page.locator(".head button[aria-label$='작업 더보기']").click()
        page.locator("dialog .menu button", has_text=STOP).click()
        page.locator("dialog").get_by_role("button", name=STOP).click()
        page.locator("#toast", has_text="작업을 그만뒀어요").wait_for()
        for width in (344, 1280):
            with self.subTest(width=width):
                page = self.room(f"#chat/{chat}", width)
                record = page.locator(".ended-record")
                record.wait_for()
                self.assertEqual(record.locator("summary").inner_text(), "끝난 작업 기록 2개 · 그만둔 작업 1개")
                self.assertEqual(record.locator("li:visible").count(), 0)  # folded until asked for
                record.locator("summary").click()
                rows = record.locator("li").all_inner_texts()
                self.assertEqual(sorted(r.split()[0] for r in rows), ["그만둘", "직접"])  # not the accepted one, which has its card, nor another branch's
                self.assertIn("끝낸 까닭: 사용자가 그만두기로 함", next(r for r in rows if r.startswith("그만둘")))
                self.assertNotIn("끝낸 까닭", next(r for r in rows if r.startswith("직접")))
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                record.get_by_role("link", name="그만둘 일").click()
                page.get_by_text("끝낸 까닭: 사용자가 그만두기로 함").wait_for()
                page.close()
        self.assertEqual([self.c.task(x)["state"] for x in (stopped, running, finished)], ["closed", "open", "closed"])
        self.assertEqual(sum(x["status"] in ("todo", "doing") for x in self.c.steps("elm", chat)["steps"]), 1)

    def test_the_record_adds_nothing_to_what_is_counted_as_going_on(self):
        stopped, _ = self.work("H-1", "그만둘 일"), self.work("H-1", "하는 일")
        self.c.act(stopped, 1, "stop")
        page = self.room("#chat/H-1", 390)
        self.assertEqual(page.locator(".ended-record summary").inner_text(), "끝난 작업 기록 1개 · 그만둔 작업 1개")
        self.assertEqual(page.locator("#strip b").inner_text(), "작업 1")
        page.locator(".ended-record summary").click()
        self.assertEqual(page.locator(".ended-record li").count(), 1)

    def test_a_resting_failed_card_leads_to_the_usual_way_of_stopping(self):
        task = self.work("H-1", "멈춘 카드")
        self.s.done("elm", task, 1, "not_completed", "합성 실패")
        self.c.say("H-1", "이건 왜 이래")
        # New words keep a result card alive; this case is a historical expired card.
        self.assertIsNotNone(self.c.task(task)["review_card"])
        ended_as_before(self.c, task)
        page = self.room("#chat/H-1", 390)
        card = page.locator(f"#ask-R-{task}")
        card.get_by_role("link", name="작업 화면 열기").wait_for()
        self.assertEqual(card.get_by_role("button", name=STOP).count(), 0)
        self.assertEqual(page.locator(".ended-record").count(), 0)
        card.get_by_role("link", name="작업 화면 열기").click()
        page.locator(".head button[aria-label$='작업 더보기']").click()
        page.locator("dialog .menu button", has_text=STOP).wait_for()
        self.assertEqual(self.c.task(task)["state"], "open")

    def test_a_consent_card_stays_beside_what_is_left(self):
        self.c.state()
        chat = self.grow("동의")["동의"]
        ended = self.work(chat, "끝난 일")
        self.plan(chat, "다음 걸음")
        self.s.done("elm", ended, 1, "completed", "요약")
        self.c.act(ended, 2, "accept")
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.say(chat, "보고해 줘", cards=[])
        m = self.c.read(chat)["waiting"][-1]["id"]
        asked = self.c.reply("elm", chat, [m], "네", "taking", "동의할 일", "원문 완료 기준", soon)["task"]["id"]
        self.classify(asked, "hold")  # only a result that would be reviewed has anything to agree to
        self.s.done("elm", asked, 1, "completed", "첫 결과", ["원문 근거"])
        self.c.withdraw_request("elm", asked, "한 곳을 더 고침", 2, "고침", soon)
        page = self.room(f"#chat/{chat}", 390)
        page.locator(".steps-left", has_text="다음 걸음").wait_for()
        page.get_by_role("button", name="검수 없이 받을 범위 고르기").wait_for()
        self.assertEqual(page.locator(".steps-left").count(), 1)


    def accept_on_screen(self, chat, task):
        page = self.room(f"#chat/{chat}", 390)
        page.locator(f"#ask-R-{task}").get_by_role("button", name=ACCEPT).click()
        page.locator("#toast", has_text="수락했어요").wait_for()
        page.close()

    def test_a_step_recorded_as_doing_is_not_told_as_active_once_its_work_ended(self):
        self.c.state()
        chat = self.grow("기록상")["기록상"]
        done, held, other = self.work(chat, "끝낼 일"), self.work(chat, "멈출 일"), self.work(chat, "열린 일")
        out = self.c.steps("elm", chat)
        self.c.change_steps("elm", chat, out["version"], "합성", [
            {"do": "add", "text": "수락할 일에 건 걸음", "task": done, "status": "doing", "evidence": "합성 착수", "sequence": 1},
            {"do": "add", "text": "그만둘 일에 건 걸음", "task": held, "status": "doing", "evidence": "합성 착수", "sequence": 1},
            {"do": "add", "text": "여러 작업 걸음", "task": done, "status": "doing", "evidence": "합성 착수", "sequence": 1},
            {"do": "add", "text": "연결 없는 걸음", "status": "doing", "evidence": "합성 착수", "sequence": 1}])
        steps = {x["text"]: x["step"] for x in self.c.steps("elm", chat)["steps"]}
        self.c.change_steps("elm", chat, self.c.steps("elm", chat)["version"], "합성", [{"do": "own", "step": steps["여러 작업 걸음"], "task": other}])
        self.c.act(held, 1, "stop")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET closed_at=closed_at-60 WHERE id=?", (int(held[2:]),)))
        self.s.done("elm", done, 1, "completed", "요약")
        self.accept_on_screen(chat, done)
        recorded = lambda: {x["text"]: (x["status"], x.get("evidence"), x["owned_tasks"]) for x in self.c.steps("elm", chat)["steps"]}
        before = recorded()
        for width, where in ((390, f"#chat/{chat}"), (1280, f"#task/{done}"), (344, f"#task/{held}")):
            with self.subTest(where=where):
                page = self.room(where, width)
                box = page.locator(".steps-left")
                box.wait_for()
                if box.locator("summary").count():
                    box.locator("summary").click()
                texts = ("수락할 일에 건 걸음", "그만둘 일에 건 걸음", "여러 작업 걸음", "연결 없는 걸음")
                rows = {t: box.locator("li", has_text=t).inner_text() for t in texts}
                for text in ("수락할 일에 건 걸음", "그만둘 일에 건 걸음"):
                    self.assertIn("진행 중으로 기록됨 · 연결된 작업은 끝남", rows[text])
                for text in ("여러 작업 걸음", "연결 없는 걸음"):  # one of its tasks is open, or it has none: the record is all there is
                    self.assertRegex(rows[text], r"번째 · 진행 중(\n|$)")
                page.close()
        self.assertEqual(recorded(), before)  # only the telling differs
        for width in (390, 1280):
            with self.subTest(panel=width):
                page = self.room(f"#chat/{chat}", width)
                if width == 390:
                    page.locator("#strip").click()
                panel = page.locator(".progress-steps")
                panel.wait_for()
                line = lambda text: panel.locator(":scope > li", has_text=text)
                for text in ("수락할 일에 건 걸음", "그만둘 일에 건 걸음"):
                    self.assertEqual(line(text).locator(".step-state").text_content(), "상태: 진행 중으로 기록됨 · 연결된 작업은 끝남")
                    self.assertEqual(line(text).get_attribute("data-status"), "recorded")
                    self.assertNotIn("way-now", line(text).get_attribute("class"))
                for text in ("여러 작업 걸음", "연결 없는 걸음"):
                    self.assertEqual(line(text).get_attribute("data-status"), "doing")
                    self.assertIn("way-now", line(text).get_attribute("class"))
                said = page.locator(".steps-count:visible").first.inner_text()
                self.assertIn("진행 중 2 · 진행 중 기록 · 작업 끝남 2", said)
        self.assertEqual(recorded(), before)

    def test_recorded_step_sidebar_and_managed_todo_agree(self):
        self.c.state()
        chat = self.grow("표시 대조")["표시 대조"]
        done, stopped = self.work(chat, "종결 작업"), self.work(chat, "예정 작업")
        out = self.c.steps("elm", chat)
        self.c.change_steps("elm", chat, out["version"], "합성", [
            {"do": "add", "text": "기록상 착수", "task": done, "status": "doing", "evidence": "합성", "sequence": 1},
            {"do": "add", "text": "직접 기록한 예정", "task": stopped, "status": "todo", "sequence": 1}])
        self.c.act(stopped, 1, "stop")
        self.s.done("elm", done, 1, "completed", "요약")
        self.c.act(done, 2, "accept")
        row = next(x for x in self.c.state()["chats"] if x["id"] == chat)
        self.assertEqual(row["walk"], "todo")
        self.assertEqual(row["steps"]["doing"], 0)
        self.assertEqual(row["steps"]["remaining"], 2)
        view = self.room(f"#task/{done}", 390)
        left = view.locator(".steps-left")
        left.wait_for()
        self.assertRegex(left.locator("li", has_text="직접 기록한 예정").locator(".label").inner_text(), "번째 · 예정$")
        page = self.room(f"#chat/{chat}", 1280)
        self.assertEqual(page.locator(".progress-steps > li", has_text="직접 기록한 예정").locator(".step-state").text_content(), "상태: 예정")
        self.assertEqual(next(x for x in self.c.steps("elm", chat)["steps"] if x["text"] == "기록상 착수")["status"], "doing")

    def test_work_accepted_then_reopened_then_stopped_is_still_found(self):
        task = self.work("H-1", "다시 열 일")
        self.s.done("elm", task, 1, "completed", "요약")
        self.accept_on_screen("H-1", task)
        page = self.room(f"#task/{task}", 390)
        self.assertEqual(self.room("#chat/H-1", 390).locator(".ended-record").count(), 0)  # its card says it
        page.get_by_role("button", name="다시 고쳐 달라고 하기").click()
        page.locator("main textarea").first.fill("한 곳 더")
        page.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()
        page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        page.locator(".head button[aria-label$='작업 더보기']").click()
        page.locator("dialog .menu button", has_text=STOP).click()
        page.locator("dialog").get_by_role("button", name=STOP).click()
        page.locator("#toast", has_text="작업을 그만뒀어요").wait_for()
        chat = self.room("#chat/H-1", 390)
        chat.locator(".ended-record summary").click()
        self.assertEqual(chat.locator(".ended-record summary").inner_text(), "끝난 작업 기록 1개 · 그만둔 작업 1개")
        self.assertIn("끝낸 까닭: 사용자가 그만두기로 함", chat.locator(".ended-record li").inner_text())
        self.assertEqual(chat.locator(".decide.made", has_text="수락한 뒤 다시 고쳐 달라고 했어요").count(), 1)  # the history stays

    def test_a_replaced_or_standing_task_is_not_told_as_stopped(self):
        self.c.state()
        branch = self.grow("교체")["교체"]
        old, new = self.work(branch, "대체될 일"), self.work(branch, "이어 갈 일")
        standing = self.work(branch, "역할이 될 일")
        stopped, apart = self.work(branch, "멈출 일"), self.work(branch, "걸음 없는 일")
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"] if out["exists"] else 0, "합성", [
            {"do": "add", "text": "대체 참조 걸음", "task": old}, {"do": "add", "text": "역할 참조 걸음", "task": standing},
            {"do": "add", "text": "중단 참조 걸음", "task": stopped}])
        self.c.act(stopped, 1, "stop")
        self.c.act(apart, 1, "stop")  # its page shows the steps on the other three
        self.c.act(standing, 1, "to_standing", title="합성 역할", text="계속 보기")
        self.s.done("elm", old, 1, "completed", "요약")
        page = self.room(f"#task/{old}", 390)
        page.get_by_role("button", name="다른 작업으로 대체하기").click()
        page.locator("dialog label", has_text="이어 갈 일").click()
        page.locator("dialog").get_by_role("button", name="선택한 작업으로 대체").click()
        page.locator("#toast", has_text="대체했어요").wait_for()
        chat = self.room(f"#chat/{branch}", 390)
        chat.locator(".ended-record summary").click()
        self.assertEqual(chat.locator(".ended-record summary").inner_text(), "끝난 작업 기록 3개 · 그만둔 작업 2개")
        self.assertIn("지속 역할로 전환", chat.locator(".ended-record li", has_text="역할이 될 일").inner_text())
        self.assertEqual(chat.locator(".decide.made", has_text="다른 작업으로 대체했어요").count(), 1)
        said = {"대체 참조 걸음": "다른 작업으로 대체", "역할 참조 걸음": "지속 역할로 전환", "중단 참조 걸음": "그만둠"}
        before = [(x["text"], x["status"]) for x in self.c.steps("elm", branch)["steps"]]
        left = self.room(f"#task/{apart}", 344).locator(".steps-left")
        left.wait_for()
        if left.locator("summary").count():
            left.locator("summary").click()
        for text, how in said.items():
            self.assertRegex(left.locator("li", has_text=text).locator(".label").inner_text(), f"번째 · {how}$")
            if text != "중단 참조 걸음":
                self.assertNotIn("그만둠", left.locator("li", has_text=text).inner_text())
        chat.locator("#strip").click()
        for text, how in said.items():
            self.assertEqual(chat.locator(".progress-steps > li", has_text=text).locator(".step-state").text_content(), f"상태: {how}")
        self.assertEqual([(x["text"], x["status"]) for x in self.c.steps("elm", branch)["steps"]], before)

    def test_the_task_page_is_sent_only_what_is_left_and_little_of_it(self):
        self.c.state()
        chat = self.grow("크기")["크기"]
        tasks = [self.work(chat, f"합성 작업 {n}") for n in range(61)]
        out = self.c.steps("elm", chat)
        for at in range(0, 30, 10):
            out = self.c.change_steps("elm", chat, out["version"], "합성", [{"do": "add", "text": f"합성 걸음 {at + n}"} for n in range(10)])
        for task in tasks[1:]:
            self.c.act(task, 1, "stop")
        view = self.c.task(tasks[0])
        branch = view["branch"]
        self.assertEqual(len(branch["steps"]["steps"]), 31)  # 30 planned and its own: what ended is not sent
        self.assertEqual(set(branch["tasks"]), {tasks[0]})
        size = len(json.dumps(branch, ensure_ascii=False).encode())
        self.assertLess(size, 8000)


class EndingsWebKit(Endings):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
