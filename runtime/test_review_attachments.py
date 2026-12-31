"""Synthetic user review attachments through the existing file lifecycle."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
import unittest

from store import Refused
from test_files import Kept, png
from test_ui import Attached, sync_playwright


class ReviewFiles(Kept):
    def result(self, title):
        chat = self.chat["elm"]
        self.c.say(chat, title, cards=[])
        message = self.c.read(chat)["waiting"][-1]["id"]
        task = self.c.reply("elm", chat, [message], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "합성 결과")
        return self.c.task(task)

    def review_put(self, task, action="return", data=b"synthetic"):
        scope = (int(task["id"][2:]), task["turn"], action, task["review_card"] if action == "return" else "")
        held = self.c.reserve(task["chat"], "synthetic.txt", len(data), scope)
        self.c.part_path(held["stored"]).write_bytes(data)
        return self.c.stage(held)

    def test_isolation_atomic_turn_and_file_lifecycle(self):
        first = self.result("합성 작업 하나")
        second = self.result("합성 작업 둘")
        normal = self.put("ordinary.txt")
        a, b = self.review_put(first), self.review_put(second)
        self.assertEqual([f["id"] for f in self.c.show(first["chat"])["staged"]], [normal["id"]])
        for refs in ([a["id"]], [normal["id"]], [b["id"]]):
            with self.assertRaises(Refused):
                self.c.say(first["chat"], "섞이면 안 됨", files=refs) if refs == [a["id"]] else self.c.act(first["id"], first["turn"], "return", "고칠 점", card=first["review_card"], files=refs)
        self.assertEqual(self.c.task(first["id"])["turn"], first["turn"])
        self.c.act(first["id"], first["turn"], "return", "합성 고칠 점", card=first["review_card"], files=[a["id"]])
        event = self.s._look(lambda db, now: db.execute("SELECT data FROM events WHERE ref=? AND action='끝냄' AND actor='user' ORDER BY id DESC LIMIT 1", (first["id"],)).fetchone()[0])
        msg = json.loads(event)["attachment_message"]
        shown = next(m for m in self.c.show(first["chat"])["messages"] if m["id"] == msg)
        self.assertEqual((shown["text"], shown["task"], shown["files"][0]["id"]), ("합성 고칠 점", first["id"], a["id"]))
        self.assertEqual(self.readable("elm", a["id"])[1], "synthetic")
        with self.assertRaises(Refused):
            self.readable("lark", a["id"])
        with self.assertRaises(Refused):
            self.c.act(first["id"], first["turn"], "return", "늦은 요청", card=first["review_card"], files=[b["id"]])
        self.c.delete(a["id"])
        with self.assertRaises(Refused):
            self.readable("elm", a["id"])
        self.c.unstage(b["id"])
        self.assertEqual([f["id"] for f in self.c.show(first["chat"])["staged"]], [normal["id"]])

    def test_accept_then_reopen_and_stale_scope(self):
        task = self.result("합성 재요청")
        old = self.review_put(task)
        self.c.act(task["id"], task["turn"], "accept", card=task["review_card"])
        with self.assertRaises(Refused):
            self.review_put(task)
        done = self.c.task(task["id"])
        fresh = self.review_put(done, "reopen")
        with self.assertRaises(Refused):
            self.c.act(done["id"], done["turn"], "reopen", "다시", files=[old["id"]])
        self.c.act(done["id"], done["turn"], "reopen", "다시", files=[fresh["id"]])
        self.assertEqual(self.c.task(done["id"])["holder"], "elm")
        with self.assertRaises(Refused):
            self.c.act(done["id"], done["turn"], "reopen", "다시", files=[fresh["id"]])

    def test_concurrent_review_has_one_winner_and_no_misattached_file(self):
        task = self.result("합성 동시 검수")
        one, two = self.review_put(task), self.review_put(task)
        def send(item):
            try:
                self.c.act(task["id"], task["turn"], "return", "동시 요청", card=task["review_card"], files=[item["id"]])
                return True
            except Refused:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(send, (one, two)))
        self.assertEqual(sorted(outcomes), [False, True])
        files = self.listed("elm", task["chat"])["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["id"], (one, two)[outcomes.index(True)]["id"])
        self.c.unstage((one, two)[outcomes.index(False)]["id"])


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class ReviewScreen(Attached):
    def test_review_attachment_on_desktop_and_mobile(self):
        for engine, browser in self.engines():
            for width in (390, 1200):
                task = self.result(f"합성 검수 {engine} {width}", "합성 결과")
                errors = []
                page = self.at(browser, width, f"#task/{task}", errors)
                press = lambda locator: locator.tap() if width < 500 else locator.click()
                press(page.get_by_role("button", name="고쳐 달라고 하기", exact=True).first)
                form = page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))
                form.locator("textarea").fill("사진처럼 고쳐 주세요")
                with page.expect_file_chooser() as chooser:
                    press(form.get_by_role("button", name="파일 첨부"))
                chooser.value.set_files({"name": "synthetic.png", "mimeType": "image/png", "buffer": png()})
                form.get_by_text("synthetic.png").wait_for()
                self.assertEqual(form.locator("img").evaluate("e => e.naturalWidth"), 2)
                self.fits(page)
                if engine == "chrome":
                    page.screenshot(path=f"/tmp/galpi-review-attachments-{width}.png")
                press(form.get_by_role("button", name="고쳐 달라고 하기", exact=True))
                page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                self.assertEqual(self.c.task(task)["holder"], "elm")
                messages = self.c.show("H-1")["messages"]
                self.assertTrue(any(m.get("text") == "사진처럼 고쳐 주세요" and m.get("files") and m.get("task") == task for m in messages))
                self.assertEqual(errors, [])
                page.context.close()

    def test_cancel_paste_upload_failure_and_reopen(self):
        task = self.result("합성 취소", "합성 결과")
        page = self.at(self.browser, 390, f"#task/{task}", [])
        page.get_by_role("button", name="고쳐 달라고 하기", exact=True).first.click()
        form = page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))
        form.locator("textarea").evaluate("""box => { const d = new DataTransfer(); d.items.add(new File(['image'], '붙여넣기.png', {type:'image/png'})); box.dispatchEvent(new ClipboardEvent('paste', {clipboardData:d, bubbles:true})); }""")
        form.get_by_text("붙여넣기.png").wait_for()
        form.get_by_role("button", name="취소").click()
        self.assertEqual(self.c.task(task)["view"], "review")
        page.get_by_role("button", name="고쳐 달라고 하기", exact=True).first.click()
        form = page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))
        self.assertEqual(form.locator(".tray li").count(), 0)
        form.locator("textarea").fill("합성 실패")
        with page.expect_file_chooser() as chooser:
            form.get_by_role("button", name="파일 첨부").click()
        chooser.value.set_files({"name": "broken.png", "mimeType": "image/png", "buffer": b"not an image"})
        form.get_by_text("broken.png").wait_for()
        form.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()
        page.locator("#toast").wait_for()
        self.assertEqual(self.c.task(task)["view"], "review")
        self.assertEqual(form.locator("textarea").input_value(), "합성 실패")
        form.get_by_role("button", name="취소").click()
        page.get_by_role("button", name="수락하고 끝내기").click()
        page.locator("#toast", has_text="수락했어요").wait_for()
        page.get_by_role("button", name="다시 고쳐 달라고 하기").click()
        form = page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))
        form.locator("textarea").fill("다시 합성 수정")
        with page.expect_file_chooser() as chooser:
            form.get_by_role("button", name="파일 첨부").click()
        chooser.value.set_files({"name": "again.txt", "mimeType": "text/plain", "buffer": b"synthetic"})
        form.get_by_text("again.txt").wait_for()
        form.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()
        page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        self.assertEqual(self.c.task(task)["holder"], "elm")
        page.context.close()
