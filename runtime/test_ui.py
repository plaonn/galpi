"""What can really be seen on the page. Needs playwright and Chrome, and is skipped without them:
  See the test commands in README.md.
"""

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import os
import re
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlsplit

import uvicorn

from chat import Chats
import files
from purpose import Purpose
from store import Refused, Store
from test_chat import ended_as_before
from test_images import png as picture
import web
from web import Web

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    Error = Exception
    sync_playwright = None

# The text that is drawn: in the page, with a size, and in no closed fold.
SEEN = """(e) => { const out = [], walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) { const t = walk.currentNode, r = document.createRange(); r.selectNodeContents(t);
    if ([...r.getClientRects()].some((q) => q.width && q.height) && t.parentElement.checkVisibility({ contentVisibilityAuto: true, visibilityProperty: true })) out.push(t.data); }
  return out.join("|"); }"""
RESULTS = {"한 문단": ("원문 화면 흐름을 점검하고 먼저 고칠 것을 정리했습니다. " * 12)[:348].strip(), "짧은 글": "원문 오타 수정", "긴 글": "\n".join(f"원문 {i}번째 줄" for i in range(80)), "표시": "원문 <b>굵게</b>\n\n  들여쓴 줄"}
OVER = "새 메시지를 보내서 이 요청은 답 없이 끝났어요"
AGREED, PROOF = "원문 완료 기준", "원문 근거"
UNFOLD = "() => document.querySelectorAll('.progress-steps > li > details').forEach((d) => { d.open = true; })"  # the tasks of every step


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Page(unittest.TestCase):
    names = {"elm"}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s = Store(Path(folder.name) / "db", lambda: self.names)
        self.addCleanup(self.s.close)  # after server and browser stop, before the folder is removed
        self.c = Chats(self.s)
        self.web = web = Web(self.s, Path(folder.name) / "none", chats=self.c)
        self.folder = Path(folder.name)
        web._logged_in = lambda request: True
        server = uvicorn.Server(uvicorn.Config(web, port=0, log_level="error"))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        while not server.started:
            time.sleep(0.02)
        self.url = "http://127.0.0.1:%d/" % server.servers[0].sockets[0].getsockname()[1]
        self.play = play = sync_playwright().start()
        self.addCleanup(play.stop)
        try:
            self.browser = play.chromium.launch()
        except Error:
            self.skipTest("Chrome is not installed")
        self.addCleanup(self.browser.close)

    def handed_in(self, *args, **more):
        """A result waiting as a card, handed in as `done` did before a success was told by default. For what the screens do with
        such cards, which records hold and the user's own hold still makes."""
        with mock.patch.object(self.c, "_tells", return_value=False):
            return self.c.done(*args, **more)

    def classify(self, task, term="no_effect"):
        from test_chat import ChatCase
        ChatCase.classify(self, task, term)

    def result(self, title, text, judged=False, **more):
        """judged: the user said they will look at the result themselves."""
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.say("H-1", title + (". 결과는 내가 검수할게" if judged else ""), cards=[])
        m = self.c.read("H-1")["waiting"][-1]["id"]
        task = self.c.reply("elm", "H-1", [m], "네", "taking", title, AGREED, soon)["task"]["id"]
        if judged:
            self.classify(task, "hold")
        self.s.done("elm", task, 1, "completed", text, [PROOF], **more)
        return task

    def take(self, title, hours=3, judged=False):
        self.c.say("H-1", title + (". 결과는 내가 검수할게" if judged else ""), cards=[])  # another request, about none of the cards there
        m = self.c.read("H-1")["waiting"][-1]["id"]
        task = self.c.reply("elm", "H-1", [m], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        if judged:
            self.classify(task, "hold")
        if hours < 0:
            self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now + hours * 3600, int(task[2:]))))
        return task

    def grow(self, *names):
        """name or (name, the one above)"""
        ids = {None: "H-1"}
        for name, up in (n if isinstance(n, tuple) else (n, None) for n in names):
            ids[name] = self.below(ids[up], name)
        return ids

    def below(self, up, name):
        self.c.say(up, name)
        m = self.c.read(up)["waiting"][-1]["id"]
        self.c.reply("elm", up, [m], "", "noted")
        return self.c.start("elm", message=m, title=name)["id"]

    def until(self, want, get):
        for _ in range(100):
            if get() == want:
                break
            time.sleep(0.05)
        self.assertEqual(get(), want)

    def list_at(self, width):
        page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        return page, lambda: sorted(page.locator(".chat-row:visible strong").all_inner_texts()), lambda name: page.locator(".branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{name}$")))


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class ClosedCards(Page):
    def test_nothing_of_the_result_is_seen_until_unfolded_and_then_all_of_it(self):
        old = {self.result(title, text): text for title, text in RESULTS.items()}
        new = self.result("새 양식", RESULTS["한 문단"], check=["첫 화면이 짧은지"], accept_if="한눈에 보이면")
        for width in (390, 1200, 2200):
            page = self.browser.new_page(viewport={"width": width, "height": 844})
            page.goto(self.url + "#chat/H-1")
            page.wait_for_selector(".decide")
            for task, text in (old | {new: RESULTS["한 문단"]}).items():
                with self.subTest(width=width, task=task):
                    card = page.locator(f"#ask-R-{task}")
                    seen = card.evaluate(SEEN)
                    self.assertNotIn("원문", seen)
                    self.assertEqual("비서가 확인할 것을 적지 않았어요" in seen, task != new)
                    self.assertEqual("첫 화면이 짧은지" in seen and "한눈에 보이면" in seen, task == new)
                    card.locator("summary").click()
                    self.assertEqual(card.locator("details .said").first.evaluate("(e) => e.textContent"), text)
                    self.assertTrue(all(part in card.evaluate(SEEN) for part in (AGREED, PROOF)))
            page.close()


# Where the lines are, against the nodes they join: the line down starts at the node of the parent, passes every child but the last, and turns into each one.
LINES = """() => [...document.querySelectorAll(".branch-row")].filter((r) => r.checkVisibility()).map((row) => {
  const li = row.parentElement, up = li.parentElement.closest("li"), box = (e) => e.getBoundingClientRect(), near = (a, b) => Math.abs(a - b) <= 1.1, wrong = [];
  const mid = (r) => { const n = box(r.querySelector(".node") || r.querySelector(".arrow")); return [n.x + n.width / 2, n.y + n.height / 2]; };
  const [x, y] = mid(row), px = (s, k) => parseFloat(s[k]), hue = getComputedStyle(row.closest(".who")).getPropertyValue("--hue").trim();
  const rgb = (c) => { const e = document.createElement("i"); e.style.color = c; document.body.append(e); const v = getComputedStyle(e).color; e.remove(); return v; };
  const lit = (s, want) => (s.borderLeftColor === rgb(hue)) === want;
  const line = document.createRange(); line.selectNodeContents(row.querySelector("strong")); const first = line.getClientRects()[0];
  if (!near(y, first.y + first.height / 2)) wrong.push("node not on the first line of the name");
  const down = getComputedStyle(row, "::after"), kids = [...li.querySelectorAll(":scope > ul > li")];
  if ((down.content !== "none") !== kids.length > 0) wrong.push("line down");
  if (kids.length && !near(box(row).x + px(down, "left") + 0.75, x)) wrong.push("line down beside the node");
  if (kids.length && !lit(down, kids.some((k) => k.classList.contains("on")))) wrong.push("colour of the line down");
  if (up) {
    const from = mid(up.querySelector(":scope > .branch-row"))[0], bend = getComputedStyle(row, "::before"), pass = getComputedStyle(li, "::before"), last = !li.nextElementSibling;
    if (!near(box(row).x + px(bend, "left") + 0.75, from)) wrong.push("curve does not start on the line of the parent");
    if (!near(box(row).x + px(bend, "left") + px(bend, "width"), x)) wrong.push("curve does not reach the node");
    if (!near(box(row).y + px(bend, "height"), y)) wrong.push("curve ends beside the node");
    if (!(px(bend, "borderBottomLeftRadius") >= 5)) wrong.push("no curve");
    if (!near(box(li).y, li.previousElementSibling ? box(li.previousElementSibling).bottom : box(up.querySelector(":scope > .branch-row")).bottom)) wrong.push("gap in the line");
    if ((pass.content === "none") !== last) wrong.push("line past the last one");
    if (!last && (!near(px(pass, "height"), box(li).height) || !near(box(li).x + px(pass, "left") + 0.75, from))) wrong.push("line past it");
    const sibs = [...li.parentElement.children], on = sibs.findIndex((k) => k.classList.contains("on"));
    if (!lit(bend, sibs.indexOf(li) === on)) wrong.push("colour of the curve");
    if (!last && !lit(pass, sibs.indexOf(li) < on)) wrong.push("colour of the line past it");
    if (!last && sibs.indexOf(li) < on && !(Number(pass.zIndex) > (Number(bend.zIndex) || 0))) wrong.push("the way is cut by the curve of another");
  }
  return { name: row.querySelector("strong").textContent, wrong };
})"""


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Tree(Page):
    def test_branches_stand_below_and_tasks_beside_or_on_top(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.say("H-1", "여행 준비해 줘")
        m = self.c.read("H-1")["waiting"][0]["id"]
        trip = self.c.start("elm", message=m, title="여행")["id"]
        for title in ("숙소", "일정"):
            self.c.say(trip, title)
            m = self.c.read(trip)["waiting"][-1]["id"]
            task = self.c.reply("elm", trip, [m], "네", "taking", title, "끝", soon)["task"]["id"]
        self.c.propose("elm", task, "며칠?", ["사흘", "나흘"], "", "이유")
        self.c.start("elm", message=m, title="맛집")
        for width in (344, 820, 1440):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                page.goto(self.url + "#chats")
                rows = page.locator(".chat-row:visible")
                rows.first.wait_for()
                self.assertEqual(rows.locator("strong").all_inner_texts(), ["elm", "여행", "맛집"])
                left = [box["x"] for box in (r.bounding_box() for r in rows.locator("strong").all())]
                self.assertTrue(left[0] + 15 < left[1] and left[1] + 15 < left[2], left)
                page.goto(self.url + f"#chat/{trip}")
                page.locator("#ask-D-1").wait_for()
                # The card may be that of what was read before; a step opened there is closed again when the answer is drawn.
                page.locator("#main .scroll.early").wait_for(state="detached")
                self.assertEqual(page.locator("#panel").is_visible(), width == 1440)
                if width < 1440:
                    self.assertRegex(page.locator("#strip").inner_text(), r"0/2\s+1")
                    page.locator("#strip").click()
                page.evaluate(UNFOLD)
                # These automatic steps share a sequence and state: retain their source order.
                steps = self.c.steps("elm", trip)["steps"]
                self.assertEqual([(s["sequence"], s["status"]) for s in steps], [(1, "doing"), (1, "doing")])
                self.assertEqual(page.locator(".task:visible strong").all_inner_texts(), ["숙소", "일정"])
                page.close()

    def test_each_parent_folds_what_is_below_it_right_there(self):
        ids = self.grow("여행", ("숙소", "여행"), ("맛집", "여행"), ("고기", "맛집"), "운동", ("식단", "운동"))
        self.c.say(ids["고기"], "어디가 좋아?")  # waits for an answer, two below
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                self.assertEqual(names(), sorted(["elm", "여행", "숙소", "맛집", "고기", "운동", "식단"]))
                self.assertEqual({a.get_attribute("aria-expanded") for a in page.locator(".arrow:visible").all()}, {"true"})  # all open until the user folds one
                self.assertEqual((row("고기").locator(".arrow").count(), row("고기").locator(".node").count()), (0, 1))  # nothing to fold there
                arrow = row("운동").locator(".arrow")
                top = arrow.bounding_box()["y"]
                arrow.focus()
                for key, open_ in (("Enter", "false"), ("Space", "true")):
                    page.keyboard.press(key)
                    self.assertEqual((page.evaluate("document.activeElement.dataset.fold"), arrow.get_attribute("aria-expanded"), arrow.bounding_box()["y"]), (ids["운동"], open_, top))
                self.assertGreater(row("식단").bounding_box()["y"], top)  # right below it
                row("여행").locator(".arrow").click()
                folded = sorted(["elm", "여행", "운동", "식단"])
                self.assertEqual(names(), folded)
                self.assertEqual(row("여행").locator(".num").get_attribute("aria-label"), "하위 갈래 3개")
                page.reload()
                page.locator(".chat-row:visible").first.wait_for()
                self.assertEqual(names(), folded)
                page.goto(self.url + f"#chat/{ids['고기']}")  # going to one does not undo what the user folded: only the way to it shows
                page.locator(".path").wait_for()
                self.assertEqual(page.locator(".path a").all_inner_texts(), ["여행", "맛집"])
                if width == 1440:
                    self.assertEqual(names(), sorted([*folded, "맛집", "고기"]))
                    self.assertEqual(row("여행").locator(".arrow").get_attribute("aria-expanded"), "false")
                    self.assertIn("지금 보는 갈래만", row("여행").locator(".arrow").get_attribute("aria-label"))
                    self.assertEqual(row("여행").locator(".num").get_attribute("aria-label"), "하위 갈래 3개")  # all descendants
                page.goto(self.url + "#chats")
                # On desktop the same row is already visible beside the conversation.
                page.locator(".path").wait_for(state="detached")
                row("여행").wait_for()
                self.assertEqual(names(), folded)
                page = self.again(page)  # the tab closed, the browser opened again
                self.assertEqual(sorted(page.locator(".chat-row:visible strong").all_inner_texts()), folded)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.close()

    def again(self, page):
        """The same browser after the tab was closed: what is kept for the tab is gone."""
        context, old = page.context, page
        page = context.new_page()
        old.close()
        page.set_default_timeout(8000)
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        return page

    def test_the_line_runs_from_each_parent_to_its_own(self):
        ids = self.grow("여행", ("숙소", "여행"), ("맛집", "여행"), ("고기", "맛집"), ("회", "맛집"), "운동", ("식단", "운동"), "선물", "이사",
                        ("깊1", "운동"), *((f"깊{n}", f"깊{n - 1}") for n in range(2, 17)))
        self.c.change("user", ids["숙소"], archived=True, anyway=True)
        for width in (344, 390, 820, 1440):
            for kept in (False, True):
                with self.subTest(width=width, kept=kept):
                    page, names, row = self.list_at(width)
                    if kept:
                        page.locator(".keep input:visible").click()
                        row("숙소").wait_for()
                    if width > 760:
                        page.goto(self.url + f"#chat/{ids['고기']}")
                        page.locator(".path").wait_for()
                    for r in page.evaluate(LINES):
                        self.assertEqual(r["wrong"], [], r)
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                    lit = page.evaluate("[...document.querySelectorAll('.on > .branch-row strong')].filter((e) => e.checkVisibility()).map((e) => e.textContent)")
                    self.assertEqual(lit, ["elm", "여행", "맛집", "고기"] if width > 760 else [])
                    self.assertGreater(row("깊16").locator("strong").bounding_box()["width"], 30)
                    page.close()

    def test_what_was_folded_is_kept_for_each_assistant_whatever_else_happens(self):
        ids = self.grow("여행", ("숙소", "여행"), "운동", ("식단", "운동"))
        page, names, row = self.list_at(1440)
        page.evaluate("(id) => { localStorage.clear(); sessionStorage.setItem('tree', JSON.stringify({ folds: { [id]: false, 'H-999': false }, kept: true })); }", ids["운동"])
        page.reload()  # what was folded before it was kept for longer
        row("운동").wait_for()
        self.assertEqual(names(), sorted(["elm", "여행", "숙소", "운동"]))
        self.assertEqual(page.evaluate("[localStorage.getItem('branches'), JSON.parse(sessionStorage.getItem('tree'))]"), ['{"elm":{"%s":false}}' % ids["운동"], {"folds": {}, "kept": True}])
        other = page.context.new_page()  # two tabs: each choice stays, and shows in both
        other.goto(self.url + f"#chat/{ids['식단']}")
        there = lambda name: other.locator(".branch-row:visible", has=other.locator("strong", has_text=re.compile(f"^{name}$")))
        there("식단").wait_for()
        other.locator(".composer textarea").fill("쓰던 말")
        row("여행").locator(".arrow").click()
        self.until(0, there("숙소").count)
        self.assertEqual(other.locator(".composer textarea").input_value(), "쓰던 말")
        there("운동").locator(".arrow").click()
        row("식단").wait_for()
        self.assertEqual(json.loads(page.evaluate("localStorage.getItem('branches')")), {"elm": {ids["운동"]: True, ids["여행"]: False}})
        new = self.below(ids["여행"], "렌터카")  # a new one below a folded one
        other.goto(self.url + f"#chat/{new}")
        there("렌터카").wait_for()
        self.assertEqual((there("숙소").count(), there("여행").locator(".arrow").get_attribute("aria-expanded")), (0, "false"))
        for broken in ("{", "null", "[]", '"x"', '{"elm":null}', '{"elm":[1]}', '{"elm":{"%s":"no"}}' % ids["여행"]):
            with self.subTest(broken=broken):
                page.evaluate("(x) => localStorage.setItem('branches', x)", broken)
                page.reload()
                row("숙소").wait_for()
                row("여행").locator(".arrow").click()
                self.assertEqual(json.loads(page.evaluate("localStorage.getItem('branches')"))["elm"][ids["여행"]], False)
        blocked = self.browser.new_context(viewport={"width": 1440, "height": 850}).new_page()  # a browser that keeps nothing
        blocked.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new Error('no'); } })")
        blocked.goto(self.url + "#chats")
        fold = blocked.locator(f'.arrow[data-fold="{ids["여행"]}"]:visible')
        fold.click()
        self.assertEqual(fold.get_attribute("aria-expanded"), "false")

    def test_the_list_stays_where_it_is_while_folding_and_when_something_new_comes(self):
        ids = self.grow(*(f"위{n}" for n in range(9)), "중간", *((f"안{n}", "중간") for n in range(4)), *(f"옆{n}" for n in range(13)))
        for width in (390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                box, arrow = page.locator(".scroll:has(.chats)" if width < 500 else "#chats"), row("중간").locator(".arrow")
                box.evaluate("(e) => { e.scrollTop = 200; }")
                place = lambda: (box.evaluate("(e) => e.scrollTop"), round(arrow.bounding_box()["y"]))
                was = place()
                for count in (0, 1):
                    arrow.click()
                    self.assertEqual((place(), row("안0").count()), (was, count))
                for spot in (arrow, row("중간").locator("a"), row("중간").locator(".row-more")):
                    spot.focus()
                    self.below("H-1", "새로 온 것")
                    more = page.locator(".chat-row:visible").count() + 1
                    page.evaluate("refresh(true)")
                    self.until(more, page.locator(".chat-row:visible").count)
                    self.assertTrue(spot.evaluate("(e) => e === document.activeElement"))
                page.close()

    def test_a_folded_parent_says_what_waits_inside(self):
        ids = self.grow("여행", ("숙소", "여행"), ("맛집", "숙소"), ("렌터카", "여행"))
        for name, title in (("맛집", "예약"), ("렌터카", "비교")):
            self.c.say(ids[name], title)
            m = self.c.read(ids[name])["waiting"][-1]["id"]
            task = self.c.reply("elm", ids[name], [m], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
            self.c.seen(ids[name], 1 << 40)
            if name == "맛집":
                self.s.done("elm", task, 1, "completed", "요약")
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                before = names()
                self.assertIn("맛집", before)
                for folded, under, hidden in (("숙소", None, None), ("여행", "숙소", "하위 갈래 3개")):
                    row(folded).locator(".arrow").click()
                    self.assertEqual(names().count("맛집"), 1)  # still listed, and only once
                    mine = row("맛집").get_by_role("img", name="내 차례 1", exact=True)
                    self.assertEqual(mine.locator("svg").count(), 1)
                    self.assertEqual(row(folded).locator(".badge").count(), 0)  # not said a second time above
                    self.assertEqual(row("맛집").locator(".under").count(), 0)
                    if under:
                        self.assertEqual(row("숙소").count(), 1)
                        self.assertEqual(row(folded).locator(".num.kids").get_attribute("aria-label"), hidden)
                self.assertEqual(names(), [n for n in before if n != "렌터카"])
                box = row("여행").locator("strong").bounding_box()
                self.assertGreater(box["width"], 25)
                page.close()

    def test_however_deep_no_level_looks_like_the_one_above(self):
        names, up = [], None
        for n in range(9):
            names.append((f"깊이{n}", up))
            up = f"깊이{n}"
        ids = self.grow(*names)
        self.c.say(ids["깊이8"], "여기야")
        for width in (344, 1440):
            with self.subTest(width=width):
                page, _, row = self.list_at(width)
                left = [row(f"깊이{n}").locator("strong").bounding_box() for n in range(9)]
                self.assertTrue(all(a["x"] + 5 < b["x"] for a, b in zip(left, left[1:])), left)
                self.assertGreater(left[-1]["width"], 40)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.close()

    def test_what_was_put_away_shows_in_its_place_when_wanted(self):
        ids = self.grow("이사", ("짐", "이사"), "선물", ("포장", "선물"), "운동")
        for name in ("이사", "포장", "선물"):  # 이사 still has 짐 in use below it
            self.c.change("user", ids[name], archived=True, anyway=True)
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                self.assertEqual(names(), sorted(["elm", "이사", "짐", "운동"]))
                self.assertIn("보관됨", row("이사").inner_text())
                keep = page.locator(".keep input:visible")
                self.assertIn("완료·보관한 갈래도 보기 (3)", page.locator(".keep:visible").inner_text())
                self.assertFalse(keep.is_checked())
                top = keep.bounding_box()["y"]
                keep.click()
                row("선물").wait_for()
                self.assertEqual((names(), page.locator(".keep input:visible").bounding_box()["y"]), (sorted(["elm", "이사", "운동", "선물", "포장", "짐"]), top))
                self.assertGreater(row("포장").locator("strong").bounding_box()["x"], row("선물").locator("strong").bounding_box()["x"])
                keep = page.locator(".keep input:visible")
                self.assertTrue(keep.is_checked())
                keep.click()
                self.assertEqual(names(), sorted(["elm", "이사", "짐", "운동"]))
                page.goto(self.url + f"#chat/{ids['포장']}")  # opened from elsewhere: shown where it is
                page.locator(".foot-note", has_text="보관한 갈래예요").wait_for()
                if width == 1440:
                    self.assertEqual(names(), sorted(["elm", "이사", "짐", "운동", "선물", "포장"]))
                page.close()
        page, names, row = self.list_at(390)  # put back, and away again, from the page
        page.locator(".keep input:visible").click()
        row("선물").locator("a").click()
        page.get_by_role("button", name="다시 열기").click()
        page.locator(".composer").wait_for()
        self.assertFalse(next(c for c in self.c.state()["chats"] if c["id"] == ids["선물"])["archived"])
        page.get_by_role("button", name="갈래 메뉴").click()
        page.get_by_role("button", name="이 갈래 완료하기").click()
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.locator(".went", has_text="‘선물’").wait_for()
        row = next(c for c in self.c.state()["chats"] if c["id"] == ids["선물"])
        self.assertEqual((row["archived"], row["completion"]["completed"], row["parent"]), (False, True, "H-1"))

    def test_what_waits_in_a_hidden_one_is_not_lost(self):
        ids = self.grow("선물")
        self.c.say(ids["선물"], "골라 줘")
        m = self.c.read(ids["선물"])["waiting"][0]["id"]
        task = self.c.reply("elm", ids["선물"], [m], "네", "taking", "선물 고르기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "요약")
        self.c.change("user", ids["선물"], archived=True, anyway=True)
        page, names, _ = self.list_at(390)
        self.assertEqual(names(), ["elm"])
        self.assertIn("내 차례 1", page.locator(".keep:visible").inner_text())

    def test_a_branch_waits_for_an_explicit_name(self):
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                self.c.say("H-1", "응")
                side = self.c.start("elm", message=self.c.read("H-1")["waiting"][-1]["id"])["id"]
                page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
                page.goto(self.url + f"#chat/{side}")
                for text in ("ㅇㅋ", f"제주 숙소 {width}"):
                    page.locator(".composer textarea").fill(text)
                    page.get_by_role("button", name="보내기").click()
                    page.locator(".bubble", has_text=text).wait_for()
                    page.locator(".head h1", has_text="새 갈래").wait_for()
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                self.assertIn("title_hint", self.c.read(side, me="elm"))
                self.assertRaisesRegex(Refused, "내 대화가 아닙니다", self.c.read, side, me="lark")
                self.c.change("elm", side, f"제주 숙소 비교 {width}")
                self.assertNotIn("title_hint", self.c.read(side, me="elm"))
                page.evaluate("refresh()")
                page.locator(".head h1", has_text=f"제주 숙소 비교 {width}").wait_for()
                self.c.change("user", side, f"내 숙소 제목 {width}")
                with self.assertRaises(Refused):
                    self.c.change("elm", side, "다른 이름")
                self.assertEqual(self.c.read(side)["title"], f"내 숙소 제목 {width}")
                page.evaluate("refresh()")
                page.locator(".head h1", has_text=f"내 숙소 제목 {width}").wait_for()
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible strong", has_text=f"내 숙소 제목 {width}").wait_for()
                self.assertNotIn("응", page.locator(".chat-row:visible strong").all_inner_texts())
                page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Rows(Page):
    """The assistant is the root of its branches, and a name has room to say what it is about."""
    names = {"elm", "lark"}
    LONG = "작은 도서관 책장 배치와 주제 분류를 폰과 PC에서 똑같이 보이게 다듬는 일의 남은 부분 정리"
    CUT = """() => [...document.querySelectorAll(".branch-row")].filter((r) => r.checkVisibility()).flatMap((r) => { const s = r.querySelector("strong"), a = r.querySelector(".chat-row").getBoundingClientRect(), wrong = [];
      if (s.getBoundingClientRect().height > 41) wrong.push("more than two lines"); if (a.right > innerWidth || r.scrollWidth > r.clientWidth + 1) wrong.push("over the edge");
      for (const m of r.querySelectorAll(".marks > *, .num")) { const b = m.getBoundingClientRect(); if (b.right > a.right + 1 || b.bottom > a.bottom + 1) wrong.push("mark outside"); }
      for (const m of r.querySelectorAll(".marks .action-mark")) { const b = m.getBoundingClientRect(), n = s.getBoundingClientRect(); if (b.left < n.right - 1 && n.left < b.right - 1 && b.top < n.bottom - 1 && n.top < b.bottom - 1) wrong.push("mark over the name"); }
      return wrong.map((w) => [s.textContent, w]); })"""

    def test_names_have_two_lines_and_what_waits_a_place_of_its_own(self):
        ids = self.grow(self.LONG, "짧은 이름", ("숙소", self.LONG), *[(f"{n}단계 아래 갈래의 제법 긴 이름", "숙소" if n == 1 else f"{n - 1}단계 아래 갈래의 제법 긴 이름") for n in range(1, 9)])
        deep = ids["8단계 아래 갈래의 제법 긴 이름"]
        m = self.c.read(ids["숙소"])["waiting"] or [self.c.say(ids["숙소"], "골라 줘") and self.c.read(ids["숙소"])["waiting"][-1]]
        task = self.c.reply("elm", ids["숙소"], [m[-1]["id"]], "맡을게요", "taking", "숙소 고르기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.c.contact("elm", "notice", "소식", "알려 드려요", "")
        for width in (344, 390, 820, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                self.assertEqual((page.evaluate(self.CUT), [r for r in page.evaluate(LINES) if r["wrong"]]), ([], []))
                one = 56 if width < 500 else 45
                self.assertEqual((row("짧은 이름").locator(".marks .action-mark").count(), [row(n).bounding_box()["height"] for n in ("짧은 이름", "숙소", self.LONG)]), (0, [one, one, one + 20]))  # as high with nothing as with something
                self.assertAlmostEqual(row(self.LONG).locator("strong").bounding_box()["height"], 40, delta=1)
                self.assertEqual(row("숙소").locator(".walk-ring").get_attribute("data-walk"), "doing")  # its task has a step of its own, taken up
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                if width < 500:  # small and by its button, not a box over the screen
                    row("숙소").locator(".row-more").tap()
                    self.assertEqual((page.locator(".row-menu [role=menuitem]").all_inner_texts(), page.locator("dialog").is_visible()), (["새 갈래 시작하기", "완료하기", "Pin 하기"], False))
                page.close()
        self.c.propose("elm", task, "어디로?", ["가", "나"], "가", "이유")
        self.c.contact("elm", "question", "날짜", "며칠이에요?", task)
        page, names, row = self.list_at(344)
        marked = lambda r: (r.locator(".marks").inner_text().split(), [e.get_attribute("aria-label") for e in r.locator(".marks [role=img]").all()])
        self.assertEqual(marked(row("숙소")), (["2"], ["내 차례 1", "새 메시지 2"]))
        row(self.LONG).locator(".arrow").click()
        self.assertEqual((marked(row(self.LONG)), marked(row("숙소"))), (([], ["서버에 저장됨"]), (["2"], ["내 차례 1", "새 메시지 2"])))  # listed, not counted again
        self.assertEqual(page.evaluate(self.CUT), [])
        page.goto(self.url + f"#chat/{deep}")
        page.locator(".path").wait_for()
        page.close()

    def test_the_assistant_is_the_way_into_its_first_conversation(self):
        ids = self.grow("여행", ("숙소", "여행"))
        before = next(c for c in self.c.state()["chats"] if c["id"] == "H-1")
        self.c.contact("elm", "question", "도착", "몇 시에 도착해요?", "")
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                self.assertEqual(names(), sorted(["elm", "lark", "여행", "숙소"]))
                self.assertNotIn("기본 대화", page.locator("body").inner_text())
                root = row("elm")
                self.assertEqual((root.locator(".avatar").count(), root.locator(".put, .row-more, .graft").count(), row("lark").locator(".arrow").count()), (1, 0, 0))
                self.assertEqual([e.get_attribute("aria-label") for e in root.locator(".marks [role=img]").all()], ["내 차례 1", "새 메시지 1"])
                self.assertEqual(row("lark").locator(".marks .action-mark").count(), 0)  # nothing of the one is on the other
                root.locator(".arrow").focus()
                page.keyboard.press("Enter")
                self.assertEqual((names(), page.evaluate("document.activeElement.dataset.fold")), (sorted(["elm", "lark"]), "H-1"))
                page.reload()
                page.locator(".chat-row:visible").first.wait_for()
                self.assertEqual(names(), sorted(["elm", "lark"]))
                row("elm").locator(".arrow").click()
                row("elm").locator(".chat-row").click()  # the name still leads to the root conversation
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                self.assertTrue(page.url.endswith("#chat/H-1"))
                page.go_back()
                row("elm").locator(".chat-row").focus()
                page.keyboard.press("Enter")
                page.locator(".messages").get_by_text("몇 시에 도착해요?").first.wait_for()
                # The two widths use independent browser contexts. Wait for the
                # visible root's receipt to be stored before leaving that root;
                # otherwise the next context can legitimately see both notices.
                deadline = time.monotonic() + 8
                while next(c for c in self.c.state()["chats"] if c["id"] == "H-1")["unread"]:
                    self.assertLess(time.monotonic(), deadline, "root read receipt did not reach the server")
                    page.wait_for_timeout(20)
                if width > 500:
                    self.assertEqual(row("elm").locator(".chat-row").get_attribute("aria-current"), "page")
                    self.assertEqual([r for r in page.evaluate(LINES) if r["wrong"]], [])
                page.goto(self.url + f"#chat/{ids['숙소']}")
                page.locator(".head .head-root-link").click()
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                page.close()
                self.c.contact("elm", "notice", "다시", f"{width}", "")
        after = next(c for c in self.c.state()["chats"] if c["id"] == "H-1")
        self.assertEqual([before[k] for k in ("id", "title", "parent", "base", "archived")], [after[k] for k in ("id", "title", "parent", "base", "archived")])

    def test_one_that_is_gone_can_still_be_read(self):
        self.grow("여행")
        self.c.project("lark", "합성 프로젝트")
        self.names.discard("elm")
        self.addCleanup(self.names.add, "elm")
        page, names, row = self.list_at(390)
        self.assertIn("연결 끊김", row("elm").inner_text())
        self.assertEqual(tuple(row(n).get_by_role("button", name=re.compile("새 갈래 시작|프로젝트")).count() for n in ("elm", "lark")), (0, 1))
        row("lark").get_by_role("button", name="‘lark’ 아래 새 갈래 시작").tap()
        dialog = page.locator("dialog[open]")
        self.assertTrue(dialog.get_by_role("button", name="새 갈래 시작하기").is_visible())
        dialog.locator(".project > button", has_text="합성 프로젝트").tap()
        page.locator(".head h1", has_text="합성 프로젝트").wait_for()
        page.goto(self.url + "#chats")
        row("elm").wait_for()
        row("elm").locator(".chat-row").tap()
        page.get_by_text("지난 대화만 볼 수 있어요").wait_for()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Moving(Page):
    """A branch goes under another conversation, on the word of the user alone."""

    def parent(self, ref):
        return next(c["parent"] for c in self.c.state()["chats"] if c["id"] == ref)

    def links(self, ref):
        return [m["text"] for m in self.c.show(ref)["messages"] if m["from"] == "system"]

    def open(self, row, name):
        """From the menu over the conversation: the list offers no such thing. The box stays while the list comes back behind it."""
        page = row(name).page
        row(name).locator(".chat-row").click()
        page.locator(".head h1", has_text=name).wait_for()
        page.get_by_role("button", name="갈래 메뉴").click()
        page.locator("dialog").get_by_role("button", name="다른 대화 아래로 옮기기").click()
        page.evaluate("location.hash = '#chats'")
        page.locator(".chat-row:visible").first.wait_for()

    def test_it_goes_where_it_is_put_and_back(self):
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                ids = self.grow(f"제주{width}", (f"숙소{width}", f"제주{width}"), (f"조용한 곳{width}", f"숙소{width}"), f"올해 여행{width}")
                trip, stay, year = ids[f"제주{width}"], ids[f"숙소{width}"], ids[f"올해 여행{width}"]
                page, names, row = self.list_at(width)
                errors = []
                page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
                self.open(row, f"제주{width}")
                box = page.locator("dialog")
                self.assertIn("하위 갈래 2개", box.inner_text())
                offered = box.locator(".pick b").all_inner_texts()
                self.assertTrue({"elm", f"올해 여행{width}"} <= set(offered) and not {f"제주{width}", f"숙소{width}", f"조용한 곳{width}"} & set(offered), offered)
                self.assertTrue(box.locator(".pick", has_text="지금 있는 자리").locator("input").is_disabled())
                self.assertLessEqual(box.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                box.get_by_role("button", name="여기로 옮기기").click()
                self.assertEqual((box.is_visible(), self.parent(trip)), (True, "H-1"))  # nothing chosen, nothing moved
                box.locator(".pick", has_text=f"올해 여행{width}").click()
                box.get_by_role("button", name="여기로 옮기기").dblclick()
                self.until(year, lambda: self.parent(trip))
                toast = page.locator("#toast")
                toast.get_by_text(f"‘올해 여행{width}’ 아래로 옮겼어요.").wait_for()
                left = lambda name: row(name).locator("strong").evaluate_all("(all) => all[0]?.getBoundingClientRect().x ?? NaN")  # NaN: just being drawn again
                self.until(True, lambda: left(f"올해 여행{width}") < left(f"제주{width}") < left(f"숙소{width}") < left(f"조용한 곳{width}"))
                self.assertEqual(([r for r in page.evaluate(LINES) if r["wrong"]], self.links(year)), ([], [f"‘제주{width}’ 갈래를 여기에 옮겼어요."]))
                toast.get_by_role("button", name="되돌리기").click()
                self.until("H-1", lambda: self.parent(trip))
                self.until(True, lambda: left(f"올해 여행{width}") == left(f"제주{width}"))
                self.open(row, f"제주{width}")
                box.locator(".pick", has_text=f"올해 여행{width}").click()
                box.get_by_role("button", name="여기로 옮기기").click()
                self.until(year, lambda: self.parent(trip))
                page.goto(self.url + f"#chat/{year}")
                lines = page.locator(".moved")
                self.until(2, lines.count)
                self.assertIn("되돌렸어요", lines.first.inner_text())
                self.assertNotIn("되돌렸어요", lines.last.inner_text())
                lines.last.locator("a").click()
                page.locator(".head h1", has_text=f"제주{width}").wait_for()
                self.assertEqual(page.locator(".path a").all_inner_texts(), [f"올해 여행{width}"])
                menu = page.get_by_role("button", name="갈래 메뉴")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                menu.click()
                box.get_by_role("button", name="현재 연결점 보기").click()
                page.locator(".moved.target").wait_for()
                page.go_back()
                page.locator(".head h1", has_text=f"제주{width}").wait_for()
                menu.click()
                box.get_by_role("button", name="처음 갈라진 말 보기").click()  # the words it first came from, which still lead to it
                page.locator(".branch.off", has_text=f"제주{width}").wait_for()
                self.assertIn("다른 곳으로 옮긴 갈래", page.locator(".branch.off", has_text=f"제주{width}").inner_text())
                page.goto(self.url + f"#chat/{trip}")
                page.locator(".path").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                box.locator("summary", has_text="옮긴 기록 3").click()
                self.assertEqual(box.locator(".moves li").count(), 3)
                box.get_by_role("button", name="옮기기 전 자리로 되돌리기").click()
                self.until("H-1", lambda: self.parent(trip))
                self.assertEqual((self.parent(stay), errors), (trip, []))
                page.close()

    def test_what_the_assistant_moved_says_so_and_can_be_taken_back(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                ids = self.grow(f"제주{width}", f"올해{width}")
                trip, year = ids[f"제주{width}"], ids[f"올해{width}"]
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                page.goto(self.url + f"#chat/{year}")
                page.locator(".head h1", has_text=f"올해{width}").wait_for()
                self.c.move(trip, year, "H-1", 0, "elm")  # while the user looks
                line = page.locator(".moved", has_text=f"비서가 ‘제주{width}’ 갈래를 여기에 옮겼어요.")
                line.wait_for()
                line.locator("a").click()
                page.locator(".head h1", has_text=f"제주{width}").wait_for()
                menu, box = page.get_by_role("button", name="갈래 메뉴"), page.locator("dialog")
                menu.click()
                box.get_by_role("button", name="현재 연결점 보기").click()
                page.locator(".moved.target").wait_for()
                page.go_back()
                page.locator(".head h1", has_text=f"제주{width}").wait_for()
                menu.click()
                box.get_by_role("button", name="처음 갈라진 말 보기").click()
                page.locator(".target", has_text=f"제주{width}").wait_for()
                page.goto(self.url + f"#chat/{trip}")
                page.locator(".head h1", has_text=f"제주{width}").wait_for()
                menu.click()
                box.locator("summary", has_text="옮긴 기록 1").click()
                self.assertIn(f"elm → 올해{width} · 비서가 옮김", box.locator(".moves li").inner_text())
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                box.get_by_role("button", name="옮기기 전 자리로 되돌리기").click()
                self.until("H-1", lambda: self.parent(trip))
                page.close()

    def test_an_old_screen_is_told_and_moves_nothing(self):
        ids = self.grow("제주", "올해", "내년")
        page, names, row = self.list_at(390)
        self.open(row, "제주")
        page.locator(".pick", has_text="내년").click()
        self.c.move(ids["제주"], ids["올해"], "H-1", 0)  # another page was first
        page.get_by_role("button", name="여기로 옮기기").click()
        page.get_by_text(re.compile("그 사이")).first.wait_for()
        self.assertEqual((self.parent(ids["제주"]), self.links(ids["내년"])), (ids["올해"], []))

    def test_many_are_found_by_name_and_by_keyboard_alone(self):
        long = "아주 긴 이름의 갈래입니다 " * 4
        ids = self.grow("제주", *[f"일 {n}" for n in range(12)], (long.strip()[:60], "일 3"), ("더 깊이", long.strip()[:60]))
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                page.goto(self.url + f"#chat/{ids['제주']}")
                page.locator(".head h1", has_text="제주").wait_for()
                page.get_by_role("button", name="갈래 메뉴").focus()
                page.keyboard.press("Enter")
                page.locator("dialog").get_by_role("button", name="다른 대화 아래로 옮기기").focus()
                page.keyboard.press("Enter")
                page.evaluate("location.hash = '#chats'")
                page.locator(".chat-row:visible").first.wait_for()
                find = page.get_by_label("옮길 곳을 이름으로 찾기")
                self.assertLessEqual(page.locator("dialog").evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().bottom - innerHeight)"), 0)
                cut = "() => [...document.querySelectorAll('.pick')].filter((e) => [...e.querySelectorAll('b, small')].some((t) => t.getBoundingClientRect().bottom > e.getBoundingClientRect().bottom + 1)).length"
                self.assertEqual(page.evaluate(cut), 0)  # each line has room for the whole way to it
                size = find.evaluate("(e) => [parseFloat(getComputedStyle(e).fontSize), e.getBoundingClientRect().height]")
                self.assertTrue(size[0] >= (16 if width < 500 else 14) and size[1] >= 40, size)
                find.focus()
                page.keyboard.type("없는 이름")
                page.get_by_text("그런 이름의 대화가 없어요.").wait_for()
                find.fill("깊이")
                self.assertEqual(page.locator(".pick:visible b").all_inner_texts(), ["더 깊이"])
                self.assertIn("일 3 › ", page.locator(".pick:visible small").inner_text())
                page.locator(".pick:visible input").focus()
                page.keyboard.press("Space")
                find.fill("")
                self.assertTrue(page.locator(".pick", has_text="더 깊이").locator("input").is_checked())
                find.focus()
                page.keyboard.press("Enter")
                self.until(ids["더 깊이"], lambda: self.parent(ids["제주"]))
                page.locator("#toast").get_by_role("button", name="되돌리기").click()
                self.until("H-1", lambda: self.parent(ids["제주"]))
                page.close()

    def test_nowhere_to_go_and_what_is_put_away(self):
        ids = self.grow("하나")
        page, names, row = self.list_at(390)
        self.open(row, "하나")
        page.get_by_text("옮길 수 있는 다른 대화가 아직 없어요.").wait_for()
        self.assertFalse(page.get_by_role("button", name="여기로 옮기기").is_visible())
        page.close()
        more = self.grow("둘", "치운 것")
        self.c.change("user", more["치운 것"], archived=True)
        page, names, row = self.list_at(390)
        self.open(row, "하나")
        self.assertEqual(page.locator(".pick b").all_inner_texts(), ["elm", "둘"])


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Shifting(Page):
    """A task goes to another conversation, and both say where the rest is."""

    def test_the_user_puts_it_elsewhere_and_takes_it_back(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                year = self.grow(f"올해{width}")[f"올해{width}"]
                task = self.take(f"숙소{width}")
                page, errors = self.browser.new_page(viewport={"width": width, "height": 850}), []
                page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
                page.goto(self.url + f"#task/{task}")
                more, box = page.get_by_role("button", name=f"‘숙소{width}’ 작업 더보기"), page.locator("dialog")
                more.click()
                box.get_by_role("button", name="다른 대화로 옮기기").click()
                self.assertTrue(box.locator(".pick", has_text="지금 있는 자리").locator("input").is_disabled())
                self.assertLessEqual(box.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                box.locator(".pick", has_text=f"올해{width}").click()
                box.get_by_role("button", name="여기로 옮기기").dblclick()
                self.until(year, lambda: self.c.task(task)["chat"])
                page.locator("#toast").get_by_role("button", name="되돌리기").click()
                self.until("H-1", lambda: self.c.task(task)["chat"])
                self.assertEqual((self.c.task(task)["chat_move"] % 2, errors), (0, []))
                page.close()

    def test_what_the_assistant_moved_leads_both_ways_and_its_cards_follow(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                year = self.grow(f"올해{width}")[f"올해{width}"]
                task = self.take(f"숙소{width}")
                old = self.c.propose("elm", task, f"바다{width}", ["예", "아니요"], "", "이유")["decision"]["id"]
                self.c.decide(old, "예")
                page, errors = self.browser.new_page(viewport={"width": width, "height": 850}), []
                page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
                page.goto(self.url + "#chat/H-1")
                page.locator(f"#ask-{old}").wait_for()
                self.c.shift(task, year, "H-1", 1, self.c.task(task)["chat_move"], "elm")  # while the user looks
                line = page.locator(".moved", has_text=f"비서가 ‘숙소{width}’ 작업을 다른 대화로 옮겼어요.")
                line.wait_for()
                self.assertEqual(page.locator(f"#ask-{old}").count(), 1)  # what was settled here stays here
                page.locator(f"#ask-{old} summary").click()
                page.locator(f"#ask-{old} .of-task button").click()  # and its task is found, though it belongs elsewhere
                page.locator(".head h1", has_text=f"숙소{width}").wait_for()
                self.assertIn(f"elm → 올해{width}", page.locator(".history").first.inner_text())
                page.go_back()
                line.locator("a").click()
                page.locator(".head h1", has_text=f"올해{width}").wait_for()
                came = page.locator(".moved.target", has_text="작업을 여기로 옮겼어요.")
                came.wait_for()
                new = self.c.propose("elm", task, f"언제{width}", ["봄", "가을"], "", "이유")["decision"]["id"]
                page.locator(f"#ask-{new}").wait_for()
                self.assertEqual(page.locator(f"#ask-{old}").count(), 0)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.locator(f"#ask-{new}").get_by_role("button", name="봄").click()
                self.until("made", lambda: self.c.task(task)["decisions"][-1]["status"])
                self.c.done("elm", task, 1, "completed", "원문 결과")
                page.locator(f"#ask-R-{task}").get_by_role("button", name="수락하고 끝내기").click()
                self.until("closed", lambda: self.c.task(task)["state"])
                came = page.locator(".moved", has_text="작업을 여기로 옮겼어요.")
                self.assertIn("처음 맡긴 말", came.inner_text())
                came.locator("a").click()
                page.locator(".message.target", has_text=f"숙소{width}").wait_for()  # the very words, not only their conversation
                self.assertEqual((page.locator(".head h1").inner_text(), errors), ("elm", []))
                page.close()


class Tracking(Page):
    """The user says that a task only keeps an eye on something, and its branch goes without a question."""

    def test_marked_put_away_taken_back_and_asked_about_when_it_matters(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                name, errors = f"소식{width}", []
                side = self.grow(name)[name]

                def take(title):
                    self.c.say(side, title)
                    m = self.c.read(side)["waiting"][-1]["id"]
                    return self.c.reply("elm", side, [m], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(days=90))["task"]["id"]
                task = take(f"지켜보기{width}")
                page, names, row = self.list_at(width)
                page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
                dialog, went = page.locator("dialog"), page.locator(".went")

                def put():
                    page.goto(self.url + "#chats")
                    row(name).wait_for()
                    page.wait_for_timeout(550)  # a tap right after the last one is taken for a slip
                    if width < 500:
                        row(name).locator(".row-more").tap()
                        page.get_by_role("menuitem", name="완료하기").tap()
                    else:
                        row(name).hover()
                        row(name).locator(".row-more").click()
                        page.get_by_role("menuitem", name="완료하기").click()

                def menu(label):
                    page.goto(self.url + f"#task/{task}")
                    page.locator(".head h1", has_text=f"지켜보기{width}").wait_for()
                    page.get_by_role("button", name="작업 더보기").click()
                    self.assertLessEqual(dialog.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                    dialog.get_by_role("button", name=label).click()
                away = lambda: self.c.completion_state(side)["completed"]
                put()
                dialog.get_by_text("진행 중인 작업 1").wait_for()
                dialog.get_by_role("button", name="취소").click()
                menu("추적으로 표시")
                page.locator(".head .badge", has_text="추적 중").wait_for()
                self.assertFalse(dialog.is_visible())
                put()
                dialog.get_by_role("button", name="완료", exact=True).click()
                went.get_by_text("추적은 계속돼요").wait_for()
                self.assertEqual((dialog.is_visible(), away(), self.c.task(task)["view"]), (False, True, "doing"))
                went.get_by_role("button", name="완료 실행 취소").click()
                row(name).wait_for()
                self.until(False, away)
                other = take(f"예약{width}")
                put()
                dialog.get_by_text("진행 중인 작업 1").wait_for()
                self.assertEqual(dialog.locator(".warning li").count(), 1)  # only the one that is asked about
                self.assertIn(f"예약{width}", dialog.locator(".warning li").inner_text())
                dialog.get_by_role("button", name="완료", exact=True).click()
                went.wait_for()
                went.get_by_role("button", name="완료 실행 취소").click()
                self.until(False, away)
                self.c.act(other, 1, "stop")
                self.c.reply("elm", side, [m["id"] for m in self.c.read(side)["waiting"]], "", "noted")
                self.c.done("elm", task, 1, "completed", "나왔어요")  # now it is for the user to look at
                put()
                dialog.get_by_text("진행 중인 작업 1").wait_for()
                dialog.get_by_role("button", name="취소").click()
                self.c.act(task, 2, "accept")
                self.assertEqual(errors, [])
                page.context.close()

    def test_a_page_that_is_behind_says_so_and_the_user_can_take_it_back(self):
        task = self.take("지켜보기")
        page, _, _ = self.list_at(1440)
        open_ = lambda: (page.goto(self.url + f"#task/{task}"), page.get_by_role("button", name="작업 더보기").click())
        open_()
        self.c.act(task, 1, "nudge")
        page.locator("dialog").get_by_role("button", name="추적으로 표시").click()
        page.locator("#toast", has_text="차례가 바뀌어").wait_for()
        self.assertFalse(self.c.task(task)["tracking"])
        page.reload()
        for label, want in (("추적으로 표시", True), ("일반 작업으로 표시", False)):
            page.get_by_role("button", name="작업 더보기").click()
            page.locator("dialog").get_by_role("button", name=label).click()
            self.until(want, lambda: self.c.task(task)["tracking"])
            page.locator(".history", has_text=f"{label}했어요").wait_for()


class Beginning(Page):
    """A new branch is an empty window at once, and is there for others only from its first words on."""
    names = {"elm", "lark"}

    def page(self, width, context=None):
        page = (context or self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500)).new_page()
        page.set_default_timeout(8000)
        self.errors = []
        page.on("pageerror", lambda e: "ViewTransition" in str(e) or self.errors.append(str(e)))
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        return page, lambda name: page.locator(".branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")))

    def chats(self):
        return {c["id"]: c for c in self.c.state()["chats"]}

    def new(self, page, row, name):
        if name in self.names:
            row(name).get_by_role("button", name="새 갈래 시작").click()
            return page.locator("dialog").get_by_role("button", name="새 갈래 시작하기").click()
        if page.viewport_size["width"] < 500:
            row(name).locator(".row-more").tap()
            return page.get_by_role("menuitem", name="새 갈래 시작하기").tap()
        row(name).hover()
        row(name).locator(".row-more").click()
        page.get_by_role("menuitem", name="새 갈래 시작하기").click()

    def test_from_any_depth_an_empty_window_that_leaves_nothing_behind(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                ids = self.grow(f"여행{width}", (f"숙소{width}", f"여행{width}"))
                page, row = self.page(width)
                box, before = page.locator(".composer textarea"), self.rows()
                for name in ("elm", f"여행{width}", f"숙소{width}"):
                    self.new(page, row, name)
                    page.locator(".head h1", has_text="새 갈래").wait_for()
                    page.locator(".composer textarea:focus").wait_for()  # ready to write, with the keyboard of a phone up
                    self.assertEqual((page.locator("dialog").is_visible(), page.locator(".path a").all_inner_texts()[-1:]), (False, [] if name == "elm" else [name]))
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                    if width > 500:
                        self.assertEqual((row("새 갈래").count(), [r for r in page.evaluate(LINES) if r["wrong"]]), (1, []))
                    page.goto(self.url + "#chats")
                    self.until(0, row("새 갈래").count)
                self.assertEqual(self.rows(), before)
                self.new(page, row, f"숙소{width}")
                box.fill("바다가 보이는 곳")
                page.get_by_role("button", name="보내기").dblclick()
                page.locator(".message", has_text="바다가 보이는 곳").wait_for()
                page.locator(".head h1", has_text="바다가 보이는 곳").wait_for()
                made = [c for i, c in self.chats().items() if c["parent"] == ids[f"숙소{width}"]]
                self.assertEqual((len(made), page.locator(".message").count(), box.input_value()), (1, 1, ""))
                page.locator(".path a").last.click()  # above it says when it began, and with what
                line = page.locator(".began")
                line.get_by_text("바다가 보이는 곳").wait_for()
                self.assertEqual((line.count(), line.locator("a").get_attribute("aria-label"), line.locator(".name").count()), (1, "새 갈래 ‘바다가 보이는 곳’ 열기. 첫 메시지: 바다가 보이는 곳", 0))
                self.assertEqual(line.locator(".first").inner_text(), "바다가 보이는 곳")
                self.assertGreaterEqual(line.locator("a").bounding_box()["height"], 44)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                line.locator("a").focus()
                page.keyboard.press("Enter")
                page.locator(".head h1", has_text="바다가 보이는 곳").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                page.locator("dialog").get_by_role("button", name="처음 갈라진 말 보기").click()
                page.locator(".began.target").wait_for()
                self.c.change("user", made[0]["id"], "긴 이름을 새로 정한 숙소 이야기")
                page.evaluate("refresh()")
                line.locator(".name", has_text="긴 이름을").wait_for()  # its name now, and still its first words
                self.assertEqual(line.locator(".first").inner_text(), "바다가 보이는 곳")
                self.c.change("user", made[0]["id"], "바다가 보이는 곳")
                line.locator("a").click()
                page.locator(".head h1", has_text="바다가 보이는 곳").wait_for()
                page.locator(".head").get_by_role("button", name="새 갈래 시작").click()  # and one below that, from the conversation itself
                page.locator(".path a", has_text="바다가 보이는 곳").wait_for()
                self.assertEqual((box.input_value(), self.errors), ("", []))
                page.context.close()

    def rows(self):
        with closing(self.s._connect()) as db:
            return [tuple(r) for t in ("chats", "messages", "events", "begun") for r in db.execute(f"SELECT * FROM {t}")]

    def said(self, words):
        """(title, parent) of the branch of every message with these words."""
        with closing(self.s._connect()) as db:
            return [tuple(r) for r in db.execute("SELECT c.title, c.parent FROM messages m JOIN chats c ON c.id=m.chat WHERE m.text=?", (words,))]

    def test_what_was_written_is_kept_shown_and_sent_once(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page, row = self.page(width)
                box, words = page.locator(".composer textarea"), f"가을 준비 {width}"
                self.new(page, row, "elm")
                box.fill(words)
                page.goto(self.url + "#chats")
                row("새 갈래").get_by_text("쓰는 중").wait_for()
                page.reload()
                row("새 갈래").filter(has_text="쓰는 중").locator("a").click()  # not a branch sent before, which is called the same
                self.assertEqual(box.input_value(), words)
                self.new(self.goto(page, "#chats"), row, "lark")
                self.assertEqual(box.input_value(), "")  # each place its own
                self.new(self.goto(page, "#chats"), row, "elm")
                self.assertEqual(box.input_value(), words)
                page.route("**/api/chats", lambda r: (r.fetch(), r.abort()))  # it was saved, but the answer got lost
                page.get_by_role("button", name="보내기").click()
                page.locator("#toast", has_text="연결하지 못했어요").wait_for(state="attached")
                self.assertEqual(box.input_value(), words)
                page.unroute("**/api/chats")
                other, _ = self.page(width, page.context)
                other.goto(self.url + "#new/H-1")
                other.locator(".composer textarea").wait_for()
                self.assertEqual(other.locator(".composer textarea").input_value(), words)
                page.get_by_role("button", name="보내기").click()
                self.until([(words, 1)], lambda: self.said(words))  # once, below the base one, with its first words as provisional title
                page.locator(".message", has_text=words).wait_for()
                self.until("", other.locator(".composer textarea").input_value)  # the other tab does not offer it again
                other.locator(".composer textarea").fill("다른 이야기")
                other.get_by_role("button", name="쓰던 글 지우기").click()
                self.assertEqual(other.locator(".composer textarea").input_value(), "")
                other.locator("#toast").get_by_role("button", name="되돌리기").click()
                self.until("다른 이야기", other.locator(".composer textarea").input_value)
                other.get_by_role("button", name="쓰던 글 지우기").click()
                page.context.close()

    def goto(self, page, where):
        page.goto(self.url + where)
        page.locator(".chat-row:visible").first.wait_for()
        return page

    def meanwhile(self, page, change, seen):
        """Something changes elsewhere: the screen has noticed before the words are sent, or only the answer tells."""
        held, holding = [], True
        page.route("**/api/state", lambda route: held.append(route) if holding else route.continue_())
        out = change()
        if not seen:
            with page.expect_response("**/api/chats") as answer:
                page.get_by_role("button", name="보내기").click()
            self.assertEqual(answer.value.status, 409)
        holding = False
        for route in held:
            route.continue_()
        page.evaluate("refresh()")
        return out

    def test_words_find_another_place_when_theirs_was_put_away(self):
        ids = self.grow("여행")
        page, row = self.page(1440)
        self.new(page, row, "여행")
        page.locator(".composer textarea").fill("쓰던 말")
        self.meanwhile(page, lambda: self.c.change("user", ids["여행"], archived=True), False)
        page.get_by_role("button", name="쓰던 글을 가지고 elm 바로 아래에서 시작").click()
        self.until("쓰던 말", page.locator(".composer textarea").input_value)
        self.assertEqual((page.locator(".path a").all_inner_texts(), page.locator(".unsent").count(), self.chats()[ids["여행"]]["archived"]), ([], 0, True))
        page.get_by_role("button", name="보내기").click()
        self.until([("쓰던 말", 1)], lambda: self.said("쓰던 말"))  # below the base one, not in the one put away
        page.locator(".message", has_text="쓰던 말").wait_for()
        self.assertEqual(self.errors, [])

    def test_a_project_starts_empty_and_leads_to_the_one_in_use(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                name, dialog = f"갈피{width}", None
                page, row = self.page(width)
                box, dialog = page.locator(".composer textarea"), page.locator("dialog")
                menu = lambda: self.goto(page, "#chats").get_by_role("button", name="‘elm’ 아래 새 갈래 시작").click()
                menu()
                dialog.get_by_role("button", name="+ 프로젝트 등록").click()
                self.assertEqual((dialog.locator("input").count(), dialog.locator("input:focus").count(), dialog.locator("textarea[required]").count()), (1, 1, 0))  # a name is all it needs
                dialog.locator("input").fill(name)
                page.keyboard.press("Enter")
                item = lambda: dialog.locator(".project", has_text=name)
                item().get_by_text("빈 갈래로 시작").wait_for()
                self.assertLessEqual(dialog.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                self.assertEqual(sum(c["title"] == name for c in self.chats().values()), 0)
                item().locator("button").first.click()
                page.locator(".head h1", has_text=name).wait_for()
                box.fill("시작하자")
                page.get_by_role("button", name="보내기").click()
                page.locator(".message", has_text="시작하자").wait_for()
                one = next(i for i, c in self.chats().items() if c["title"] == name)
                menu()
                item().get_by_text("열린 갈래로 가기").click()
                page.locator(".message", has_text="시작하자").wait_for()
                self.c.change("user", one, archived=True, anyway=True, unanswered=[m["id"] for m in self.c.read(one)["waiting"]])
                menu()
                item().get_by_text("빈 갈래로 시작").wait_for()
                item().locator("summary", has_text="지난 갈래 1").click()
                item().locator(".fold a").click()
                page.get_by_text("보관한 갈래예요.").wait_for()  # to look at, and it stays put away
                menu()
                item().locator("button").first.click()
                box.fill("쓰던 말")
                two = self.meanwhile(page, lambda: self.c.start("elm", "다른 기기에서", project=self.c.state()["projects"][-1]["id"])["id"], width > 500)
                page.get_by_role("button", name="쓰던 글을 가지고 열기").click()
                page.locator(".message", has_text="다른 기기에서").wait_for()
                self.assertEqual((box.input_value(), self.chats()[one]["archived"], sum(c["title"] == name for c in self.chats().values()), len(self.c.show(two)["messages"])), ("쓰던 말", True, 2, 1))
                menu()
                item().get_by_role("button", name="고치기").click()
                dialog.get_by_role("button", name="목록에서 빼기").click()
                page.locator("#toast").get_by_role("button", name="되돌리기").click()
                self.until(True, lambda: any(p["name"] == name for p in self.c.state()["projects"]))
                self.c.project(ref=next(p["id"] for p in self.c.state()["projects"] if p["name"] == name), gone=True)
                self.assertEqual((self.errors, two in self.chats()), ([], True))
                page.context.close()


    def test_a_guide_is_seen_and_changed_but_never_said(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                name, words = f"이사{width}", "비용은 표로.\n<img src=x onerror=alert(1)>"
                page, row = self.page(width)
                dialog, menu = page.locator("dialog"), lambda: self.goto(page, "#chats").get_by_role("button", name="‘elm’ 아래 새 갈래 시작").click()
                item = lambda: dialog.locator(".project", has_text=name)
                menu()
                dialog.get_by_role("button", name="+ 프로젝트 등록").click()
                dialog.get_by_label("이름").fill(name)
                dialog.get_by_label("프로젝트 지침 (선택)").fill(words)
                self.assertLessEqual(dialog.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                dialog.get_by_role("button", name="등록", exact=True).click()
                item().get_by_text("지침 있음").wait_for()
                p = next(p for p in self.c.state()["projects"] if p["name"] == name)
                self.assertEqual(p["guide"], words)
                item().locator("button").first.click()
                page.get_by_text("등록한 프로젝트 지침을 elm에게 함께 전해요.").wait_for()
                page.locator(".composer textarea").fill("시작하자")
                page.get_by_role("button", name="보내기").click()
                page.locator(".message", has_text="시작하자").wait_for()
                self.assertNotIn("비용은 표로", page.locator("main").inner_text())
                side = next(c["id"] for c in self.c.state()["chats"] if c["title"] == name)
                self.assertEqual(self.c.read(side, me="elm")["project"]["guide"], words)
                page.get_by_role("button", name="갈래 메뉴").click()
                dialog.get_by_role("button", name="프로젝트 지침 보기").click()
                box = dialog.get_by_label("프로젝트 지침 (선택)")
                self.assertEqual(box.input_value(), words)
                self.c.project(ref=p["id"], guide="다른 기기에서 고침")
                box.fill("늦은 글")
                dialog.get_by_role("button", name="저장").click()
                page.get_by_text("다른 화면에서 지침이 바뀌어").first.wait_for()
                self.assertEqual((box.input_value(), self.c.read(side, me="elm")["project"]["guide"]), ("늦은 글", "다른 기기에서 고침"))
                dialog.get_by_role("button", name="취소").click()
                page.evaluate("refresh(true)")
                self.until(["다른 기기에서 고침"], lambda: page.evaluate("state.projects.map((p) => p.guide)"))
                page.get_by_role("button", name="갈래 메뉴").click()
                dialog.get_by_role("button", name="프로젝트 지침 보기").click()
                box.fill("")
                dialog.get_by_role("button", name="저장").click()
                self.until(False, lambda: "project" in self.c.read(side, me="elm"))
                self.until(0, dialog.locator(":scope[open]").count)  # back in the conversation it was opened from
                self.until([""], lambda: page.evaluate("state.projects.map((p) => p.guide)"))
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual(dialog.get_by_role("button", name="프로젝트 지침 보기").count(), 0)
                self.c.project(ref=p["id"], gone=True)
                page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class ReplyChain(Page):
    def test_preview_cancel_send_and_follow(self):
        for width in (390, 1440):
            h = self.c.open("elm", f"예시 {width}")["id"]
            self.c.say(h, "첫 질문")
            a = self.c.read(h)["waiting"][0]["id"]
            self.c.reply("elm", h, [a], "첫 답변", "answered")
            b = self.c.read(h)["recent"][-1]["id"]
            page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
            page.set_default_timeout(6000)
            page.goto(self.url + f"#chat/{h}")
            source = page.locator(f'[data-message="{b}"]')
            def select():
                button = source.get_by_role("button", name="답장 ·")
                if width < 500:
                    source.locator(".bubble").tap()
                    button.tap()
                else:
                    button.press("Enter")
                page.locator(".replying").wait_for()
            select()
            box = page.locator(".composer textarea")
            box.fill("근거는?")
            page.get_by_role("button", name="답장 취소").press("Enter")
            self.assertEqual(box.input_value(), "근거는?")
            if width < 500:
                source.locator(".bubble").tap()
            select()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
            page.locator(".composer [type=submit]").click()
            back = page.locator(".from-me .quote")
            back.wait_for()
            last = self.c.read(h)["waiting"][-1]
            self.assertEqual(last["reply_to"], [b])
            back.press("Enter")
            page.locator(f'[data-message="{b}"].target').wait_for()
            child = self.c.open("elm", "갈래", message=last["id"])["id"]
            self.c.change("user", h, archived=True, anyway=True, unanswered=[last["id"]], seen=last["id"])
            page.goto(self.url + f"#chat/{child}")
            page.locator(".ancestry summary").press("Enter")
            page.locator(".ancestry a").first.press("Enter")
            page.locator(f'[data-message="{a}"].target').wait_for()
            self.assertTrue(self.c.show(h)["chat"]["archived"])
            self.assertEqual(page.locator(".composer").count(), 0)
            page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class AncestryOrder(Page):
    """The earlier replies fold sits above the origin card, oldest first when opened."""

    def look(self, page, chat):
        page.goto("about:blank")
        page.goto(self.url + f"#chat/{chat}")
        page.locator(".start").wait_for()

    def fold_is_above_origin(self, page):
        return page.evaluate(
            "(() => { const a = document.querySelector('.ancestry'), s = document.querySelector('.start');"
            " return !!a && !!s && !!(a.compareDocumentPosition(s) & Node.DOCUMENT_POSITION_FOLLOWING); })()")

    def test_earlier_replies_come_before_the_origin_oldest_first_and_follow_a_move(self):
        ids = self.grow("여행")
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                page.set_default_timeout(6000)
                h = self.c.open("elm", f"앞선 순서 {width}")["id"]
                self.c.say(h, "첫 질문")
                a = self.c.read(h)["waiting"][0]["id"]
                self.c.reply("elm", h, [a], "첫 답변", "answered")
                b = self.c.read(h)["recent"][-1]["id"]
                self.c.say(h, "둘째 질문", reply_to=b)
                origin = self.c.read(h)["waiting"][-1]["id"]
                child = self.c.open("elm", "갈래", message=origin)["id"]
                self.look(page, child)
                self.assertTrue(self.fold_is_above_origin(page))
                self.assertEqual(page.locator(".start .now").count(), 0)  # still where it started
                self.assertEqual(page.locator(".ancestry summary").count(), 1)
                page.locator(".ancestry summary").press("Enter")
                texts = page.locator(".ancestry a").all_inner_texts()
                self.assertEqual(len(texts), 2)
                self.assertIn("첫 질문", texts[0])  # the older word first
                self.assertIn("첫 답변", texts[1])
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                self.c.move(child, ids["여행"], h, self.c.show(child)["chat"]["move"])
                self.look(page, child)
                self.assertTrue(self.fold_is_above_origin(page))
                self.assertEqual(page.locator(".start .now").inner_text(), "지금은 ‘여행’ 아래에 있어요")
                page.close()

    def test_without_earlier_replies_there_is_no_fold_and_the_origin_card_stands_alone(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                page.set_default_timeout(6000)
                h = self.c.open("elm", f"혼자 {width}")["id"]
                self.c.say(h, "혼자 한 말")
                m = self.c.read(h)["waiting"][-1]["id"]
                alone = self.c.open("elm", "갈래", message=m)["id"]
                self.look(page, alone)
                self.assertEqual(page.locator(".ancestry").count(), 0)
                self.assertEqual(page.locator(".start").count(), 1)
                self.assertEqual(page.locator(".start .now").count(), 0)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class SiblingOrder(Page):
    def test_fixed_creation_order_manual_menu_draft_bottom_and_stale_guard(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                ids = self.grow(f"묶음{width}", (f"앞{width}", f"묶음{width}"), (f"중간{width}", f"묶음{width}"), (f"끝{width}", f"묶음{width}"))
                parent, a, b, z = ids[f"묶음{width}"], ids[f"앞{width}"], ids[f"중간{width}"], ids[f"끝{width}"]
                self.c.say(b, "활동이 생겨도 순서 유지")
                page, _, row = self.list_at(width)
                siblings = lambda: [t for t in page.locator(".chat-row:visible strong").all_inner_texts() if t in (f"앞{width}", f"중간{width}", f"끝{width}", f"새{width}", "새 갈래")]
                self.assertEqual(siblings(), [f"앞{width}", f"중간{width}", f"끝{width}"])
                self.assertEqual(page.locator("[draggable='true']").count(), 0)
                def menu_of(ref, name):
                    page.goto(self.url + f"#chat/{ref}")
                    page.locator(".head h1", has_text=name).wait_for()
                    page.get_by_role("button", name="갈래 메뉴").click()
                menu_of(z, f"끝{width}")
                box = page.locator("dialog")
                box.get_by_text("같은 단계의 갈래 순서").wait_for()
                self.assertLessEqual(box.evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                if width < 500:
                    for label in ("위로", "아래로", "맨 위로", "생성순으로 초기화"):
                        rect = box.get_by_role("button", name=label, exact=True).bounding_box()
                        self.assertGreaterEqual(rect["height"], 44, (label, rect))
                self.assertTrue(box.get_by_role("button", name="아래로", exact=True).is_disabled())
                self.assertTrue(box.get_by_role("button", name="생성순으로 초기화", exact=True).is_disabled())
                box.get_by_role("button", name="맨 위로", exact=True).click()
                page.goto(self.url + "#chats")
                self.until([f"끝{width}", f"앞{width}", f"중간{width}"], siblings)
                self.c.change("user", a, archived=True)
                page.evaluate("refresh(true)")
                self.until([f"끝{width}", f"중간{width}"], siblings)
                menu_of(b, f"중간{width}")
                box.get_by_role("button", name="위로", exact=True).click()
                page.goto(self.url + "#chats")
                self.until([f"중간{width}", f"끝{width}"], siblings)
                self.c.change("user", a, archived=False)
                page.evaluate("refresh(true)")
                self.until([f"중간{width}", f"앞{width}", f"끝{width}"], siblings)
                # New draft stays at the bottom under its parent
                if width < 500:
                    row(f"묶음{width}").locator(".row-more").tap()
                    page.get_by_role("menuitem", name="새 갈래 시작하기").tap()
                else:
                    row(f"묶음{width}").hover()
                    row(f"묶음{width}").locator(".row-more").click()
                    page.get_by_role("menuitem", name="새 갈래 시작하기").click()
                page.locator(".composer textarea").fill("초안 글")
                page.goto(self.url + "#chats")
                self.until([f"중간{width}", f"앞{width}", f"끝{width}", "새 갈래"], siblings)
                # Stale menu is refused without changing order
                page.goto(self.url + f"#chat/{b}")
                page.locator(".head h1", has_text=f"중간{width}").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                box.get_by_role("button", name="생성순으로 초기화", exact=True).wait_for()
                self.c.start("elm", "새 말", title=f"새{width}", parent=parent)
                box.get_by_role("button", name="생성순으로 초기화", exact=True).click()
                page.locator("#toast", has_text="바뀌었습니다").wait_for()
                self.assertEqual([r["id"] for r in self.c.state()["chats"] if r["parent"] == parent and r["id"] in (a, b, z)], [b, a, z])
                page.get_by_role("button", name="갈래 메뉴").click()
                box.get_by_role("button", name="생성순으로 초기화", exact=True).click()
                page.locator("#toast", has_text="생성순으로 되돌렸어요").wait_for()
                self.assertEqual([r["id"] for r in self.c.state()["chats"] if r["parent"] == parent and r["id"] in (a, b, z)], [a, b, z])
                page.context.close()


class Settled(Page):
    """A warning that is gone says who settled it and why, and the user can have it back."""
    names = {"elm", "lark"}

    def insist(self, text):
        self.c.say("H-1", "어때?")
        self.c.reply("elm", "H-1", [self.c.read("H-1")["waiting"][-1]["id"]], text, "answered", nothing_left=True)
        mid = self.c.show("H-1")["messages"][-1]["id"]
        # Synthetic record from an older version, including its declared audit line.
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (mid,))
            db.execute("INSERT INTO loose_log(message,actor,how,reason,at) VALUES(?,'elm','declared','',?)", (mid, int(time.time())))
            db.commit()
        self.c.flag(mid)
        return mid

    def old_settlement(self, mid, how, reason, ref=None):
        # Preserve a settlement actually representable by the old audit format.
        def write(db, now):
            db.execute("UPDATE messages SET loose=0 WHERE id=?", (mid,))
            db.execute("INSERT INTO loose_log(message,actor,how,reason,ref,at) VALUES(?,'elm',?,?,?,?)", (mid, how, reason, ref, now))
        self.s._run(write)

    def test_child_result_link_and_restore(self):
        for width in (390, 1440):
            title = f"청록 도면 {width}"
            m = self.insist(f"‘{title}’ 갈래에서 결과를 알려드릴게요.")
            child = self.c.open("elm", title, message=m)["id"]
            self.c.contact("elm", "notice", title, f"{title} 검토 완료", chat=child)
            said = self.c.show(child)["messages"][-1]["id"]
            self.c.change("user", child, archived=True, anyway=True)
            self.old_settlement(m, "done", "검토 결과", str(said))
            page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
            page.set_default_timeout(7000)
            page.goto(self.url + f"#chat/H-1/{m}")
            card = page.locator(".message", has_text=title).locator(".fate.settled")
            card.locator("summary").press("Enter")
            link = card.get_by_role("link", name="하위 갈래의 결과")
            self.assertEqual(link.get_attribute("href"), f"#chat/{child}/{said}")
            link.press("Enter")
            page.get_by_text(f"{title} 검토 완료", exact=True).wait_for()
            self.assertTrue(self.c.show(child)["chat"]["archived"])
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
            page.go_back()
            card.locator("summary").wait_for()
            if not card.evaluate("(e) => e.open"):
                card.locator("summary").press("Enter")
            card.get_by_role("button", name="아직 할 일이에요").press("Enter")
            self.until(True, lambda: any(x["message"] == m for x in self.c.warnings("elm")["warnings"]))
            page.context.close()

    def test_a_branch_that_was_put_away_is_named_as_the_evidence(self):
        chat = self.c.start("elm", "일", title="곁")["id"]
        self.c.reply("elm", chat, [self.c.read(chat)["waiting"][0]["id"]], "남은 일이 없으니 보관할게요.", "answered", nothing_left=True)
        m = self.c.show(chat)["messages"][-1]["id"]
        with closing(self.s._connect()) as db:  # from before such words could be said to leave nothing
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (m,))
            db.commit()
        self.c.change("user", chat, archived=True, anyway=True)
        self.old_settlement(m, "done", "보관했어요", chat)
        page = self.browser.new_page()
        page.goto(self.url + f"#chat/{chat}")
        page.locator(".fate.settled summary").click()
        page.get_by_text("근거: 이 갈래를 보관함").wait_for()
        self.assertEqual(page.locator(".fate.settled a").count(), 0)

    def test_the_line_opens_into_why_and_puts_it_back(self):
        for width in (344, 1440):
            with self.subTest(width=width):
                page, errors = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page(), []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_default_timeout(8000)
                kept = self.insist("저녁 6시에 알려드릴게요.")
                m = self.insist(f"그 부분은 정리하겠습니다. {width}")
                page.goto(self.url)
                diag = page.locator(".diag-fold:visible")
                diag.wait_for()
                self.assertIsNone(diag.get_attribute("open"))
                diag.locator("> summary").click()
                stuck = diag.locator(".stuck")
                self.until(2, stuck.count)
                stuck.filter(has_text="저녁 6시").locator("summary").click()
                stuck.get_by_text("비서는 남은 일이 없다고 했지만").first.wait_for()
                reason = "<b>의견</b>이었어요 " + "가" * 200
                self.old_settlement(m, "not_a_promise", reason)
                page.evaluate("refresh(true)")
                self.until(1, stuck.count)
                page.goto(self.url + f"#chat/H-1/{m}")
                line = page.locator(".message", has_text=f"정리하겠습니다. {width}").locator(".fate.settled")
                line.locator("summary").focus()
                page.keyboard.press("Enter")
                line.get_by_text(reason).wait_for()
                self.assertIn("비서가 약속이 아니라고 정리했어요", line.inner_text())
                self.assertGreaterEqual(line.locator("summary").bounding_box()["height"], 36 if width < 500 else 16)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                line.get_by_role("button", name="아직 할 일이에요").click()
                self.until(True, lambda: any(w["message"] == m for w in self.c.warnings("elm")["warnings"]))
                self.until(0, line.count)
                said = self.insist("두 카드는 그대로 두겠습니다.")
                self.old_settlement(said, "declared", "")
                page.evaluate("refresh(true)")
                page.get_by_text("맡은 기록 없음 · 비서가 남은 일이 없다고 했어요").last.wait_for()
                for x in (kept, m):
                    self.c.dismiss(x)
                self.assertEqual(self.c.state()["stalled"], [])
                self.assertEqual(errors, [])
                page.context.close()


class Points(Page):
    """Where a branch started and where it hangs now, from its menu instead of the top of the conversation."""
    names = {"elm", "lark"}
    FIRST, NOW = "처음 갈라진 말 보기", "현재 연결점 보기"
    IN_VIEW = """() => { const e = document.querySelector(".target"); if (!e) return false; const a = e.getBoundingClientRect(), b = e.closest(".scroll").getBoundingClientRect(); return a.top >= b.top - 1 && a.bottom <= b.bottom + 1 && e === document.activeElement; }"""

    def fill(self, chat, n):
        with closing(self.s._connect()) as db:
            now = int(time.time())
            db.executemany("INSERT INTO messages(chat,sender,text,at,handled_at,how) VALUES(?,'user',?,?,?,'noted')", [(int(chat[2:]), f"지난 말 {i}", now, now) for i in range(n)])

    def leads(self, page):
        return page.locator("dialog .lead b").all_inner_texts()

    def offered(self, page):
        return page.locator(".row-menu [role=menuitem]").all_inner_texts()

    def from_row(self, page, row, name, keys=False):
        more = row(name).locator(".row-more")
        if page.viewport_size["width"] < 500:
            return more.tap()
        if keys:
            row(name).locator(".chat-row").focus()
            for _ in range(3):  # past the icons before it, as a keyboard goes
                page.keyboard.press("Tab")
                if more.evaluate("(e) => e === document.activeElement"):
                    break
            self.assertEqual(more.evaluate("(e) => getComputedStyle(e).opacity"), "1")
            return page.keyboard.press("Enter")
        row(name).hover()
        more.click()

    def lands(self, page, words):
        page.locator(".target", has_text=words).wait_for()
        page.wait_for_function(self.IN_VIEW)

    def test_both_lead_to_the_very_message_from_the_list_and_the_conversation(self):
        ids = self.grow("제주", "올해", ("숙소", "제주"))
        self.fill("H-1", 330)  # so far up that it is not among the messages shown at first
        self.c.move(ids["제주"], ids["올해"], "H-1", 0)
        self.fill(ids["올해"], 40)
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                errors = []
                page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
                for keys in ((False,) if width < 500 else (False, True)):
                    page.goto(self.url + "#chats")
                    self.from_row(page, row, "제주", keys)
                    self.assertEqual(self.offered(page), ["새 갈래 시작하기", "완료하기", "Pin 하기", self.NOW])
                    self.assertEqual(page.get_by_role("menuitem", name=self.NOW).get_attribute("title"), "elm · 올해")
                    page.get_by_role("menuitem", name=self.NOW).click()
                    self.lands(page, "‘제주’ 갈래를 여기에 옮겼어요.")
                    if width > 500:  # the list is beside it: the same again from the conversation it leads to
                        page.locator(".scroll").first.evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
                        self.from_row(page, row, "제주", keys)
                        page.get_by_role("menuitem", name=self.NOW).click()
                        self.lands(page, "‘제주’ 갈래를 여기에 옮겼어요.")
                page.goto(self.url + f"#chat/{ids['제주']}")  # where it first started is still over the conversation
                page.locator(".head h1", has_text="제주").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual(page.locator("dialog .lead small").all_inner_texts(), ["elm", "elm · 올해"])
                self.assertGreaterEqual(page.locator("dialog .lead").first.bounding_box()["height"], 44)
                page.locator("dialog").get_by_role("button", name=self.FIRST).click()
                self.lands(page, "제주")
                page.goto(self.url + "#chat/H-1")  # already in it, at another place
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                if width > 500:
                    self.from_row(page, row, "제주")
                    page.get_by_role("menuitem", name=self.NOW).click()
                    self.lands(page, "‘제주’ 갈래를 여기에 옮겼어요.")
                page.goto(self.url + f"#chat/{ids['제주']}")
                page.locator(".head h1", has_text="제주").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual(self.leads(page), [self.FIRST, self.NOW])
                self.assertLessEqual(page.locator("dialog").evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)
                page.keyboard.press("Escape")
                self.assertEqual((page.evaluate("document.documentElement.scrollWidth - innerWidth <= 0"), errors), (True, []))
                page.close()

    def test_where_it_started_stays_on_top_small_after_the_first_words(self):
        side = self.below("H-1", "제주")
        for width in (344, 1440):
            page = self.browser.new_page(viewport={"width": width, "height": 850})
            page.goto(self.url + f"#chat/{side}")
            page.locator(".head h1", has_text="제주").wait_for()
            self.assertEqual(page.locator(".start.small").count(), int(width != 344))  # nothing was said yet: it is all there is
            self.c.say(side, "바다 쪽으로")
            page.locator(".bubble", has_text="바다 쪽으로").first.wait_for(timeout=20000)
            card = page.locator(".start.small")
            card.wait_for()
            self.assertNotIn("바다 쪽으로", card.inner_text())
            self.assertIn("처음 갈라진 말 · 기본 대화에서 나", card.inner_text())
            page.close()

    def test_the_card_says_who_and_where_and_keeps_apart_where_it_is_now(self):
        ids = self.grow("올해", "여행")
        up, bubble = ids["올해"], ".bubble"
        self.c.say(up, "비교해 줘")
        self.c.reply("elm", up, [self.c.read(up)["waiting"][-1]["id"]], "<b>비교표</b>를 " + "자세히 " * 80, "answered")
        at = self.c.show(up)["messages"][-1]["id"]
        side = self.c.start("elm", "", message=at, title="비교")["id"]
        self.c.say(side, "이걸로 할게")
        born = self.c.start("elm", "빈 데서 시작", parent=up)["id"]
        for width in (344, 1440):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 850})
                card, there = page.locator(".start"), lambda x: (page.goto("about:blank"), page.goto(self.url + f"#chat/{x}"), page.locator(bubble).first.wait_for())
                there(side)
                self.assertIn("처음 갈라진 말 · ‘올해’에서 elm · 원문 보기", card.inner_text())
                self.assertIn("<b>비교표</b>", card.inner_text())
                self.assertEqual(card.locator(".now").count(), 0)
                self.assertLessEqual(card.bounding_box()["height"], 100)
                self.assertLess(len(card.inner_text()), 400)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                self.c.move(side, ids["여행"], up, self.c.show(side)["chat"]["move"])
                there(born), there(side)
                self.assertEqual((card.locator(".now").inner_text(), "‘올해’에서 elm" in card.inner_text()), ("지금은 ‘여행’ 아래에 있어요", True))
                card.focus()
                page.keyboard.press("Enter")
                self.lands(page, "비교표")
                self.c.move_back(side, self.c.show(side)["chat"]["move"])
                self.c.change("user", side, archived=True, anyway=True, unanswered=[m["id"] for m in self.c.read(side)["waiting"]])
                there(side)
                self.assertEqual((card.count(), card.locator(".now").count()), (1, 0))
                self.c.change("user", side, archived=False)
                there(born)
                self.assertEqual(card.count(), 0)  # it started from nobody's words; the line above says where
                self.c.move(born, ids["여행"], up, self.c.show(born)["chat"]["move"])
                there(up), there(born)
                self.assertEqual(card.count(), 0)
                self.c.move_back(born, self.c.show(born)["chat"]["move"])
                there("H-1")
                self.assertEqual(card.count(), 0)
                page.close()

    def test_only_what_is_there_is_offered(self):
        ids = self.grow("제주", "올해")
        bare = self.c.start("elm", "바로", title="바로")["id"]
        self.c.start("lark", "여기도", title="나래 것")
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                self.assertEqual([row(n).locator(".row-more").count() for n in ("elm", "lark")], [0, 0])
                for name in ("제주", "바로", "나래 것"):  # no order, no other parent, no first words: the two things for every branch
                    self.from_row(page, row, name)
                    self.assertEqual((self.offered(page), page.locator("dialog").is_visible()), (["새 갈래 시작하기", "완료하기", "Pin 하기"], False), name)
                    page.keyboard.press("Escape")
                page.goto(self.url + f"#chat/{bare}")
                page.locator(".head h1", has_text="바로").wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual(self.leads(page), [])
                page.keyboard.press("Escape")
                for ref, want in ((bare, [self.NOW]), (ids["제주"], [self.FIRST, self.NOW])):
                    before = self.leads_after(page, ref)
                    out = self.c.move(ref, ids["올해"], "H-1", next(c["move"] for c in self.c.state()["chats"] if c["id"] == ref))
                    self.assertEqual(self.leads_after(page, ref), want)
                    self.c.move_back(ref, out["move"])
                    self.assertEqual(self.leads_after(page, ref), before)
                page.goto(self.url + "#chat/H-1")
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                self.assertEqual(page.get_by_role("button", name="갈래 메뉴").count(), 0)
                page.close()

    def leads_after(self, page, ref):
        page.goto(self.url + "#now")
        page.goto(self.url + f"#chat/{ref}")
        # A reload that comes before the screen has taken the address up can, in Chromium, bring back the one before it.
        self.until(f"#chat/{ref}", lambda: page.evaluate("() => history.state?.hash"))
        page.reload()
        page.get_by_role("button", name="갈래 메뉴").click()
        return self.leads(page)

    def test_what_was_put_away_can_be_looked_at_and_stays_away(self):
        ids = self.grow("위", ("안", "위"), "딴 곳")
        for name in ("안", "위"):
            self.c.change("user", ids[name], archived=True)
        away = lambda: [next(c["archived"] for c in self.c.state()["chats"] if c["id"] == ids[n]) for n in ("위", "안")]
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                page.locator(".keep input:visible").check()
                row("안").wait_for()
                self.assertEqual(row("안").locator(".row-acts").count(), 0)  # nothing to do with it from the list
                self.assertEqual(row("안").locator(".away-mark").get_attribute("title"), "보관한 갈래")
                page.goto(self.url + f"#chat/{ids['안']}")
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual(page.locator("dialog .lead small").inner_text(), "elm · 위 (보관됨)")
                page.locator("dialog .lead").click()
                self.lands(page, "안")
                page.locator(".foot-note", has_text="보관한 갈래예요.").wait_for()
                page.goto(self.url + f"#chat/{ids['안']}")
                page.get_by_role("button", name="갈래 메뉴").click()
                self.assertEqual((self.leads(page), page.locator("dialog input").count()), ([self.FIRST], 0))
                self.assertEqual(away(), [True, True])
                page.close()

    def test_deep_down_and_of_an_assistant_that_is_gone(self):
        names = [f"깊이 {n}" for n in range(14)]
        self.grow(names[0], *[(b, a) for a, b in zip(names, names[1:])])
        for gone, width in ((False, 344), (False, 1440), (True, 344), (True, 1440)):
            with self.subTest(gone=gone, width=width):
                self.names = {"lark"} if gone else {"elm", "lark"}
                page, _, row = self.list_at(width)
                row(names[-1]).scroll_into_view_if_needed()
                self.assertGreater(row(names[-1]).locator("strong").evaluate("(e) => e.getBoundingClientRect().width"), 40)
                self.from_row(page, row, names[-1])
                self.assertEqual(self.offered(page), ["완료하기", "Pin 하기"] if gone else ["새 갈래 시작하기", "완료하기", "Pin 하기"])
                self.assertLessEqual(page.locator(".row-menu").evaluate("(e) => { const b = e.getBoundingClientRect(); return Math.max(b.right - innerWidth, b.bottom - innerHeight, -b.left, -b.top); }"), 0)
                page.keyboard.press("Escape")
                # At every depth the middle of a row opens it, each button is under its own middle, and no button covers what is read.
                for name in names:
                    row(name).scroll_into_view_if_needed()
                    if width >= 500:
                        row(name).hover()
                    self.assertEqual(row(name).evaluate("""(e) => { const box = (x) => x.getBoundingClientRect(), at = (x) => { const b = box(x); return document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); };
                        const link = e.querySelector('.chat-row'), buttons = [...e.querySelectorAll('.row-acts > button')].filter((b) => b.checkVisibility({opacityProperty: true}));
                        return { middle: !!at(link)?.closest('.chat-row'), buttons: buttons.length > 0 && buttons.every((b) => b.contains(at(b))),
                            covered: (matchMedia('(pointer: fine)').matches ? ['strong'] : ['strong', 'time', '.marks']).filter((s) => { const a = box(e.querySelector(s)); return buttons.map(box).some((b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom - (s === 'strong' && matchMedia('(pointer: fine)').matches ? 4.5 : 0)); }) }; }"""),
                        {"middle": True, "buttons": True, "covered": []}, name)
                row(names[-1]).locator(".chat-row").click()
                page.locator(".head h1", has_text=names[-1]).wait_for()
                page.get_by_role("button", name="갈래 메뉴").click()
                page.locator("dialog .lead").focus()  # by key: on a phone the long way above a conversation this deep widens the page
                page.keyboard.press("Enter")
                self.lands(page, names[-1])
                page.locator(".head h1", has_text=names[-2]).wait_for()
                page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class PutAway(Page):
    """From the list itself, and back again."""

    def away(self, ref):
        row = next(c for c in self.c.state()["chats"] if c["id"] == ref)
        return row["archived"] or row["completion"]["completed"]

    def put(self, page, row, name):
        if page.evaluate("matchMedia('(any-pointer: coarse)').matches"):
            row(name).locator(".row-more").tap()
            page.get_by_role("menuitem", name="완료하기").tap()
        else:
            row(name).hover()
            row(name).locator(".row-more").click()
            page.get_by_role("menuitem", name="완료하기").click()

    def test_away_at_once_and_back_in_its_place(self):
        ids = self.grow("여행", ("숙소", "여행"), ("맛집", "여행"), ("렌터카", "여행"), "운동")
        for width in (344, 390, 820, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                order = page.locator(".chat-row:visible strong")
                was = order.all_inner_texts()
                icon, more = row("맛집").locator(".put"), row("맛집").locator(".row-more")
                self.assertEqual((icon.is_visible(), more.is_visible()), (width > 500, True))
                if width > 500:  # with a mouse, only on the row it points at
                    opacity = "(e) => getComputedStyle(e).opacity"
                    page.mouse.move(width - 5, 5)
                    self.assertEqual((icon.evaluate(opacity), more.evaluate(opacity)), ("0", "0"))
                    row("맛집").hover()
                    self.assertEqual((icon.evaluate(opacity), more.evaluate(opacity), row("숙소").locator(".row-more").evaluate(opacity)), ("1", "1", "0"))
                    self.assertEqual(round(more.bounding_box()["width"]), 24)
                    icon.click()  # the box itself, without the menu
                    page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                    page.locator(".went").wait_for()
                    self.assertTrue(self.away(ids["맛집"]))
                    page.locator(".went").get_by_role("button", name="실행 취소").click()
                    self.until(was, order.all_inner_texts)
                    self.assertEqual((self.away(ids["맛집"]), page.locator(".went").count()), (False, 0))
                else:
                    # 44 wide and as high as the line under the name. 44 high would lie over the name or the next row.
                    box = more.bounding_box()
                    self.assertEqual((round(box["width"]), round(box["height"])), (44, 28), box)
                    self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= width, box)
                    self.assertEqual(row("맛집").evaluate("""(e) => { const box = (s) => e.querySelector(s).getBoundingClientRect(), at = (s) => { const b = box(s); return document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); };
                        return [box('strong').bottom <= box('.row-more').top + .5, !!at('.chat-row').closest('.chat-row'), e.querySelector('.row-more').contains(at('.row-more'))]; }"""), [True, True, True])
                self.assertEqual(row("elm").locator(".put, .row-more").count(), 0)
                self.put(page, row, "맛집")
                page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                notice = page.locator(".went")
                notice.wait_for()
                self.assertTrue(self.away(ids["맛집"]))
                self.assertRegex(notice.inner_text(), r"‘맛집’\s*완료됨 ·\s*실행 취소")
                box = notice.bounding_box()
                self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= (width if width < 500 else 320) and box["y"] > 600, box)
                self.until([n for n in was if n != "맛집"], order.all_inner_texts)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                notice.get_by_role("button", name="실행 취소").click()
                self.until(was, order.all_inner_texts)
                self.assertEqual((self.away(ids["맛집"]), notice.count()), (False, 0))
                page.close()

    def test_one_after_another_each_with_its_own_way_back(self):
        ids = self.grow("가", "나", "다", "라")
        for width in (390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                for name in ("가", "나", "다"):
                    self.put(page, row, name)
                    page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                    page.locator(".went", has_text=f"‘{name}’").wait_for()
                    page.wait_for_timeout(550)
                self.assertEqual(names(), sorted(["elm", "라"]))
                page.locator(".went", has_text="‘나’").get_by_role("button").click()
                row("나").wait_for()
                self.assertEqual([self.away(ids[n]) for n in "가나다"], [True, False, True])
                self.assertEqual(page.locator(".went").count(), 2)
                page.mouse.move(width / 2, 5)
                page.wait_for_timeout(7000)
                self.assertEqual((page.locator(".went").count(), names()), (0, sorted(["elm", "나", "라"])))
                for n in "가다":
                    current = self.c.completion_state(ids[n])
                    self.c.set_completion("user", ids[n], False, current["version"])
                page.close()

    def test_one_with_only_branches_below_goes_without_asking_and_says_it_stays(self):
        ids = self.grow("상위", ("하위", "상위"))
        for width in (344, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                was = names()
                self.put(page, row, "상위")
                page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                notice = page.locator(".went", has_text="하위 갈래가 열려 있어 목록에 남아요")
                notice.wait_for()
                box, undo = notice.bounding_box(), notice.get_by_role("button").bounding_box()
                self.assertTrue(undo["x"] + undo["width"] <= box["x"] + box["width"] and undo["height"] >= 44 and box["x"] + box["width"] <= width, (box, undo))
                self.until(1, lambda: row("상위").get_by_text("완료됨").count())
                self.assertEqual((names(), page.locator("dialog[open]").count()), (was, 0))
                notice.get_by_role("button").click()
                self.until(0, lambda: row("상위").get_by_text("완료됨").count())
                self.assertFalse(self.away(ids["상위"]))
                # A legacy user archive still keeps the active child visible and accessible.
                self.c.change("user", ids["상위"], archived=True)
                page.evaluate("refresh(true)")
                self.until(1, lambda: row("상위").get_by_text("보관됨").count())
                self.assertEqual(names(), was)
                row("하위").locator("a").click()
                page.locator(".head h1", has_text="하위").wait_for()
                page.locator(".path a", has_text="상위 (보관됨)").wait_for()
                self.c.change("user", ids["상위"], archived=False)
                page.close()

    def test_from_the_conversation_itself(self):
        ids = self.grow("빈", "일")
        self.c.say(ids["일"], "해 줘")
        self.c.reply("elm", ids["일"], [self.c.read(ids["일"])["waiting"][-1]["id"]], "네", "taking", "짐 싸기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))
        for width in (390, 1440):
            with self.subTest(width=width):
                page, _, _ = self.list_at(width)
                for name in ("빈", "일"):
                    page.goto(self.url + f"#chat/{ids[name]}")
                    page.locator(".head h1", has_text=name).wait_for()
                    page.get_by_role("button", name="갈래 메뉴").click()
                    page.get_by_role("button", name="이 갈래 완료하기").click()
                    if name == "일":
                        page.locator("dialog").get_by_text("짐 싸기").wait_for()
                        self.assertFalse(self.away(ids[name]))
                        page.locator("dialog").get_by_role("button", name="취소").click()
                        continue
                    page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                    page.wait_for_url("**/#chat/H-1")
                    self.assertTrue(self.away(ids[name]))
                    page.locator(".went button").click()
                    page.wait_for_url(f"**/#chat/{ids[name]}")
                    self.until(False, lambda: self.away(ids[name]))
                page.close()

    def test_words_nobody_can_answer_do_not_keep_it(self):
        ids = self.grow("끊김", "멈춤")
        self.c.say(ids["멈춤"], "해 줘")
        task = self.c.reply("elm", ids["멈춤"], [self.c.read(ids["멈춤"])["waiting"][-1]["id"]], "네", "taking", "짐 싸기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.c.act(task, 1, "stop")
        self.c.say(ids["끊김"], "있어?")
        members = self.s.members
        self.addCleanup(setattr, self.s, "members", members)
        for width in (390, 1440):
            with self.subTest(width=width):
                self.s.members = members
                page, names, row = self.list_at(width)
                self.put(page, row, "멈춤")
                page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                page.locator(".went", has_text="멈춤").locator("button").click()
                self.until(False, lambda: self.away(ids["멈춤"]))
                self.s.members = set
                page.reload()
                row("끊김").wait_for()
                self.s.members = members  # it is back, and this page does not know yet
                self.put(page, row, "끊김")
                page.locator("dialog").get_by_text("있어?").wait_for()
                page.get_by_role("button", name="취소").click()
                self.s.members = set
                self.put(page, row, "끊김")
                page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                page.locator(".went", has_text="끊김").locator("button").click()
                self.until(False, lambda: self.away(ids["끊김"]))
                page.close()

    def test_in_spite_of_words_without_an_answer(self):
        for width in (344, 390, 1440):
            with self.subTest(width=width):
                name = f"답{width}"
                ref = self.grow("위" + name, (name, "위" + name))[name]
                long = "아주 긴 말 " * 40
                self.c.say(ref, long)
                first = self.c.read(ref)["waiting"][0]["id"]
                page, names, row = self.list_at(width)
                row(name).wait_for()  # what waits for an answer is in sight
                dialog, was = page.locator("dialog[open]"), names()
                shown = lambda n: dialog.locator("b", has_text=f"비서가 답하지 않은 말 {n}").wait_for()
                keep = dialog.get_by_role("button", name="완료", exact=True)
                self.put(page, row, name)
                shown(1)
                self.assertEqual(dialog.locator(".buttons button").all_inner_texts(), ["취소", "대화 보기", "완료"])
                boxes = [b.bounding_box() for b in dialog.locator(".buttons button").all()]
                self.assertTrue(all(b["height"] >= 40 and b["x"] >= 0 and b["x"] + b["width"] <= width for b in boxes), boxes)
                self.assertLess(dialog.locator(".said").bounding_box()["height"], 60)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.keyboard.press("Escape")
                self.assertEqual((dialog.count(), self.away(ref)), (0, False))
                self.put(page, row, name)
                dialog.get_by_role("button", name="대화 보기").click()
                page.wait_for_url(f"**/#chat/{ref}/{first}")
                page.locator(".message.target").wait_for()
                self.assertFalse(self.away(ref))
                page.goto(self.url + "#chats")
                self.put(page, row, name)
                shown(1)
                self.c.say(ref, "하나 더")  # from another device, while this is open
                keep.click()
                page.locator("#toast", has_text="그 사이 새 소식").wait_for()
                self.put(page, row, name)
                shown(2)
                self.assertFalse(self.away(ref))
                keep.click()
                notice = page.locator(".went", has_text="비서가 답하면 다시 열려요")
                notice.wait_for()
                self.assertTrue(self.away(ref))
                self.assertEqual(len(self.c.read(ref)["waiting"]), 2)
                notice.get_by_role("button").click()
                self.until(False, lambda: self.away(ref))
                self.until(was, names)
                self.put(page, row, name)
                shown(2)
                self.c.reply("elm", ref, [m["id"] for m in self.c.read(ref)["waiting"]], "네", "answered")
                keep.click()  # answered meanwhile: to be read, not to be hidden
                dialog.wait_for(state="hidden")
                page.locator("#toast", has_text="그 사이 새 소식").wait_for()
                self.assertEqual((dialog.count(), self.away(ref)), (0, False))
                row(name).locator(".unread-count.has-unread").and_(row(name).get_by_role("img", name="새 메시지 1", exact=True)).wait_for()
                self.c.say(ref, "또")
                other = self.list_at(1440)[0]
                self.put(page, row, name)
                keep.click()
                notice.wait_for()
                self.until(False, lambda: name in names())
                self.c.reply("elm", ref, [self.c.read(ref)["waiting"][0]["id"]], "됐어요", "answered")
                page.evaluate("refresh(true)")
                notice.wait_for(state="detached")
                self.assertFalse(self.away(ref))
                for p in (page, other):  # and on the other device
                    p.evaluate("refresh(true)")
                    there = p.locator(".branch-row:visible", has=p.locator("strong", has_text=re.compile(f"^{name}$")))
                    there.locator('.unread-count.has-unread[aria-label="새 메시지 2"]').wait_for()
                self.until(was, names)
                other.close()
                page.close()

    def test_work_that_begins_while_the_words_are_shown_is_asked_about_too(self):
        ids = self.grow("위", ("아래", "위"))
        self.c.say(ids["위"], "있어?")
        old = self.c.show(ids["위"])["messages"][-1]["id"]
        page, names, row = self.list_at(1440)
        self.put(page, row, "위")
        dialog = page.locator("dialog[open]")
        dialog.get_by_text("하위 갈래 1개는 그대로 남아요.").wait_for()
        self.c.register("elm", [old], "새 일", "g", "d", "elm", next_check=datetime.now(timezone.utc) + timedelta(hours=3))
        dialog.get_by_role("button", name="완료", exact=True).click()
        page.locator("#toast", has_text="그 사이 새 소식").wait_for()
        self.put(page, row, "위")
        dialog.get_by_text("새 일").wait_for()
        self.assertFalse(self.away(ids["위"]))

    def test_with_work_of_its_own_and_what_opens_it_again(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                name = f"일{width}"
                ref = self.grow(name)[name]
                self.c.say(ref, "해 줘")
                task = self.c.reply("elm", ref, [self.c.read(ref)["waiting"][0]["id"]], "네", "taking", "짐 " + name, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
                self.c.say(ref, "언제 돼?")
                self.c.seen(ref, 1 << 40)
                page, names, row = self.list_at(width)
                self.put(page, row, name)
                dialog = page.locator("dialog[open]")
                dialog.wait_for()
                self.assertTrue(all(x in dialog.inner_text() for x in ("비서가 답하지 않은 말 1", "언제 돼?", "진행 중인 작업 1", "짐 " + name, "그대로 남아요")), dialog.inner_text())
                dialog.get_by_role("button", name="완료", exact=True).click()
                page.locator(".went").wait_for()
                self.assertTrue(self.away(ref))
                page.goto(self.url + f"#task/{task}")
                page.locator("h1, h2", has_text="짐 " + name).first.wait_for()
                page.goto(self.url + "#chats")
                self.s.note("elm", task, "점검함")
                page.evaluate("refresh(true)")
                self.assertNotIn(name, names())
                self.c.done("elm", task, 1, "completed", "다 됐습니다")
                page.evaluate("refresh(true)")
                page.locator(".turn-assist:visible .turn-row", has_text="짐 " + name).wait_for()
                mine = row(name).get_by_role("img", name="내 차례 1", exact=True)
                mine.wait_for()
                self.assertEqual(mine.locator("svg").count(), 1)
                page.close()

    def test_a_long_name_leaves_the_way_back_in_reach(self):
        name = "아주 길어서 한 줄에 다 들어가지 않는 이름을 붙인 갈래 하나"
        ids = self.grow(name)
        for width in (344, 1440):
            with self.subTest(width=width):
                page, _, row = self.list_at(width)
                self.put(page, row, name)
                page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
                box = page.locator(".went button").bounding_box()
                self.assertTrue(box["x"] + box["width"] <= (320 if width == 1440 else width) and box["height"] >= 44, box)
                page.locator(".went button").click()
                self.until(False, lambda: self.away(ids[name]))
                page.close()

    def test_a_double_click_puts_only_one_away(self):
        ids = self.grow("가", "나", "다")
        page, names, row = self.list_at(1440)
        row("나").hover()
        row("나").locator(".row-more").click()
        page.get_by_role("menuitem", name="완료하기").click()
        page.locator("dialog").get_by_role("button", name="완료", exact=True).dblclick()
        page.locator(".went").wait_for()
        page.wait_for_timeout(700)
        self.assertEqual([self.away(ids[n]) for n in "가나다"], [False, True, False])

    def test_the_one_on_the_screen_leaves_to_the_one_above_and_comes_back(self):
        ids = self.grow("이사", ("짐", "이사"), ("상자", "짐"))
        self.c.change("user", ids["짐"], archived=True, anyway=True)
        page, names, row = self.list_at(1440)
        page.goto(self.url + f"#chat/{ids['상자']}")
        page.locator(".composer textarea").fill("쓰던 말")
        self.put(page, row, "상자")
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.wait_for_url(f"**/#chat/{ids['이사']}")  # past the one that is away itself
        self.until(sorted(["elm", "이사"]), names)
        page.locator(".went").get_by_role("button").click()
        page.wait_for_url(f"**/#chat/{ids['상자']}")
        self.until(sorted(["elm", "이사", "짐", "상자"]), names)
        self.until("쓰던 말", lambda: page.locator(".composer textarea").input_value())
        self.put(page, row, "상자")
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.wait_for_url(f"**/#chat/{ids['이사']}")
        page.goto(self.url + "#chat/H-1")  # gone on to something else: taking back does not pull the user away
        page.locator(".head h1", has_text="elm").wait_for()
        page.locator(".went").get_by_role("button").click()
        self.until(False, lambda: self.away(ids["상자"]))
        self.assertTrue(page.url.endswith("#chat/H-1"))

    def test_what_goes_on_is_said_first_and_what_waits_stays(self):
        ids = self.grow("일", ("아래", "일"), "답")
        self.c.say(ids["일"], "해 줘")
        m = self.c.read(ids["일"])["waiting"][-1]["id"]
        for width in (390, 1440):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)  # this page has not seen what comes now
                if width == 390:
                    self.c.reply("elm", ids["일"], [m], "네", "taking", "짐 싸기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))
                    self.c.say(ids["답"], "언제 돼?")
                self.put(page, row, "일")
                dialog = page.locator("dialog[open]")
                dialog.locator("h2", has_text="이 갈래를 완료할까요?").wait_for()
                self.assertTrue(all(x in dialog.inner_text() for x in ("진행 중인 작업 1", "짐 싸기", "하위 갈래 1개")))
                dialog.get_by_role("button", name="취소").click()
                self.assertFalse(self.away(ids["일"]))
                self.put(page, row, "답")
                dialog.get_by_text("언제 돼?").wait_for()
                dialog.get_by_role("button", name="취소").click()
                self.assertFalse(self.away(ids["답"]))
                self.put(page, row, "일")
                dialog.get_by_role("button", name="완료", exact=True).click()
                page.locator(".went").wait_for()
                self.assertTrue(self.away(ids["일"]))
                self.until(1, lambda: row("일").get_by_text("완료됨").count())  # the way to the one below stays
                self.assertGreater(row("아래").bounding_box()["y"], row("일").bounding_box()["y"])
                page.locator(".went").get_by_role("button").click()
                self.until(False, lambda: self.away(ids["일"]))
                page.close()

    def put_and_keep(self, page, row, name):
        """The pointer rests on the notice, so that it does not run out while something else is done."""
        self.put(page, row, name)
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.locator(".went", has_text=name).hover()

    def take_back_unaware(self, page, elsewhere):
        """Presses the way back on a page that has not yet heard of what happens elsewhere. One that has heard drops the notice itself."""
        page.wait_for_function("() => !asking")
        held = []
        page.route("**/api/state", held.append)
        elsewhere()
        page.locator(".went button").click()  # the button is off while its answer is on the way: what is heard now leaves the notice
        for request in held:
            request.continue_()
        page.unroute("**/api/state")

    def test_two_pages_and_the_assistant_at_the_same_time(self):
        ids = self.grow("가", "나", "다")
        one, _, row1 = self.list_at(1440)
        two, _, row2 = self.list_at(390)
        preview = two.evaluate("id => fetch('/api/completion/' + id).then(r => r.json())", ids["가"])
        self.put_and_keep(one, row1, "가")
        stale = {"completed": True, "version": preview["completion"]["version"], "witness": preview["witness"]}
        status = two.evaluate("""([id, data]) => fetch('/api/completion/' + id, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)}).then(r => r.status)""", [ids["가"], stale])
        self.assertEqual(status, 409)
        self.assertEqual(two.locator(".went").count(), 0)
        def resume(name):
            current = self.c.completion_state(ids[name])
            return self.c.set_completion("user", ids[name], False, current["version"])
        self.take_back_unaware(one, lambda: resume("가"))
        one.locator("#toast", has_text="그 사이 갈래 상태가 바뀌었습니다").wait_for()
        self.assertEqual((self.away(ids["가"]), one.locator(".went").count()), (False, 0))
        self.put_and_keep(one, row1, "나")

        def open_and_away_once_more():
            current = resume("나")
            self.c.set_completion("user", ids["나"], True, current["version"])

        self.take_back_unaware(one, open_and_away_once_more)
        one.locator(".went", has_text="‘나’").wait_for(state="detached")
        one.locator("#toast", has_text="그 사이 갈래 상태가 바뀌었습니다").wait_for()
        self.assertEqual((self.away(ids["나"]), one.locator(".went").count()), (True, 0))
        self.put_and_keep(one, row1, "다")
        sent = []
        one.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
        resume("다")
        one.evaluate("refresh()")  # heard of: nothing is left to take back, and the page does nothing about it
        one.locator(".went").wait_for(state="detached")
        row1("다").wait_for()
        self.assertEqual((self.away(ids["다"]), sent), (False, []))

    def test_the_focus_never_lands_on_the_button_of_another(self):
        ids = self.grow("가", "나", "다")
        page, names, row = self.list_at(1440)
        for part in ("a", ".row-more"):
            row("나").locator(part).focus()
            self.c.change("user", ids["나"], archived=True)
            page.evaluate("refresh()")
            self.until(sorted(["elm", "가", "다"]), names)
            self.assertNotIn("put", page.evaluate("document.activeElement.className"))
            self.assertNotIn(page.evaluate("document.activeElement.dataset.more || null"), [ids["가"], ids["다"]])
            self.c.change("user", ids["나"], archived=False)
            page.evaluate("refresh()")
            self.until(sorted(["elm", "가", "나", "다"]), names)

    def test_when_the_line_is_down_it_can_be_tried_again(self):
        ids = self.grow("가")
        page, _, row = self.list_at(1440)
        self.put(page, row, "가")
        page.locator("dialog").get_by_role("button", name="완료", exact=True).click()
        page.locator(".went").wait_for()
        page.route("**/api/**", lambda r: r.abort())
        page.locator(".went button").click()
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        self.assertTrue(self.away(ids["가"]))
        page.unroute("**/api/**")
        page.locator(".went button").click()
        self.until(False, lambda: self.away(ids["가"]))

    def test_by_keyboard_alone(self):
        ids = self.grow("가", "나")
        page, names, row = self.list_at(1440)
        row("나").locator("a").focus()
        for label in ("‘나’ 아래 새 갈래 시작", "‘나’ 완료"):
            page.keyboard.press("Tab")
            self.assertEqual(page.evaluate("[document.activeElement.getAttribute('aria-label'), getComputedStyle(document.activeElement).opacity]"), [label, "1"])
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("[document.activeElement.dataset.more, document.activeElement.getAttribute('aria-label'), getComputedStyle(document.activeElement).opacity]"), [ids["나"], "‘나’ 더보기", "1"])
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "완료하기")
        page.keyboard.press("Enter")
        page.locator("dialog").get_by_role("button", name="완료", exact=True).focus()
        page.keyboard.press("Enter")
        page.locator(".went").wait_for()
        self.until("‘나’ 완료 실행 취소", lambda: page.evaluate("document.activeElement.getAttribute('aria-label')"))
        page.wait_for_timeout(8000)  # not taken from under the focus
        self.assertEqual(page.locator(".went").count(), 1)
        page.keyboard.press("Enter")
        self.until(f"#chat/{ids['나']}", lambda: page.evaluate("document.activeElement.getAttribute('href')"))
        self.assertFalse(self.away(ids["나"]))
        self.assertEqual((page.locator("#away").get_attribute("role"), page.locator("#away").get_attribute("aria-live")), ("status", "polite"))


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Drafts(Page):
    names = {"elm", "lark"}

    def test_a_dialog_keeps_what_was_written_until_just_that_was_sent(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
                page.set_default_timeout(8000)
                box, give = page.locator("dialog textarea"), page.locator("button:visible", has_text="+ 맡기기")
                sent = lambda: sum(m["text"].startswith(f"발표 {width}") for x in self.c.state()["chats"] if x["base"] for m in self.c.show(x["id"])["messages"])
                page.goto(self.url + "#now")
                give.click()
                box.fill(f"발표 {width}")
                page.keyboard.press("Escape")
                page.goto(self.url + "#chats")
                page.goto(self.url + "#now")
                give.click()
                self.assertEqual(box.input_value(), f"발표 {width}")
                page.locator("dialog").get_by_text("lark", exact=True).click()
                held = []
                page.route("**/api/give", held.append)
                go = page.locator("dialog button[type=submit]")
                go.click()  # on its way, and the dialog closed and opened meanwhile
                for _ in range(100):
                    if held:
                        break
                    page.wait_for_timeout(20)
                page.keyboard.press("Escape")
                page.evaluate("giveDialog()")
                page.locator("dialog").get_by_text("lark", exact=True).click()
                go.click()
                page.locator("#toast", has_text="앞서 보낸 것을").wait_for(state="attached")
                box.fill("다음 부탁")
                self.assertEqual(len(held), 1)
                held[0].continue_()
                page.wait_for_url("**/#chat/H-*")
                self.assertEqual(sent(), 1)
                page.goto(self.url + "#now")
                give.click()
                self.assertEqual(box.input_value(), "다음 부탁")  # written after, so not what was sent
                page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class FirstVisit(Page):
    def test_from_the_first_word_to_a_branch_and_back(self):
        for i, (width, coarse) in enumerate(((390, True), (820, True), (1440, False))):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=coarse, is_mobile=coarse).new_page()
                page.goto(self.url + "#chat/H-1")
                page.locator(".composer textarea").wait_for()
                if not i:
                    self.assertEqual(page.locator(".intro b").all_inner_texts(), ["여기", "갈래", "작업"])
                self.assertIn("언제든 돌아오는 곳", page.locator(".head").inner_text())
                for text in (f"첫마디 {i}", f"둘째 {i}"):
                    page.locator(".composer textarea").fill(text)
                    page.get_by_role("button", name="보내기").click()
                    page.locator(".bubble", has_text=text).wait_for()
                page.mouse.move(0, 0)
                seen = lambda: page.locator(".act").evaluate_all("(all) => all.filter((e) => getComputedStyle(e).opacity === '1').map((e) => e.textContent)")
                page.wait_for_function("document.querySelectorAll('.message').length >= 2")
                page.evaluate("document.activeElement.blur()")
                self.assertEqual(seen(), ["갈래로 이어가기"])
                first = page.locator(".message", has_text=f"첫마디 {i}")
                first.locator(".act").first.focus()  # by keyboard
                self.assertEqual(seen(), ["답장", "갈래로 이어가기", "작업으로 맡기기", "갈래로 이어가기"])
                page.evaluate("document.activeElement.blur()")
                first.locator(".bubble").tap() if coarse else first.hover()
                self.assertEqual(seen(), ["답장", "갈래로 이어가기", "작업으로 맡기기", "갈래로 이어가기"])
                first.get_by_role("button", name="갈래로 이어가기").click()
                page.locator("dialog input").fill(f"새 주제 {i}")
                page.get_by_role("button", name="갈래 만들기").click()
                page.locator(".head h1", has_text=f"새 주제 {i}").wait_for()
                page.locator(".head .head-root-link").click()
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                self.assertEqual(page.locator(".branch", has_text=f"새 주제 {i}").count(), 1)
                page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Now(Page):
    def test_one_line_each_that_leads_to_the_card_whatever_the_number_of_decisions(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        tasks = []
        for n in range(3):
            self.c.say("H-1", f"일 {n}", cards=[])  # another request, about none of the cards there
            m = self.c.read("H-1")["waiting"][-1]["id"]
            tasks.append(self.c.reply("elm", "H-1", [m], "네", "taking", f"작업 {n}", "끝", soon)["task"]["id"])
            for d in range(n):
                self.c.propose("elm", tasks[n], f"결정 {n}-{d}", ["가", "나"], "가", "이유")
        self.c.contact("elm", "question", "시각", "몇 시쯤인가요?", tasks[0])
        for width in (344, 1440):
            page = self.browser.new_page(viewport={"width": width, "height": 850})
            page.on("pageerror", lambda e: self.fail(e))
            page.goto(self.url)
            box = page.locator(".turn-assist:visible")
            box.locator(".turn-row").first.wait_for()
            # 4 independent user actions (1 question + 1 decision on 작업 1 + 2 separate decisions on 작업 2): top 3 shown first, toggle reveals all 4
            self.assertEqual(box.locator(".turn-row").count(), 3)
            box.locator("[data-turn-toggle]").click()
            self.assertEqual(box.locator(".turn-row").count(), 4)
            lines = {tuple(r.inner_text().split("\n")) for r in box.locator(".turn-row").all()}
            self.assertEqual({(x[-3], x[-2], x[-1]) for x in lines}, {
                ("시각", "작업 0 · elm", "답하기"),
                ("결정 1-0", "작업 1 · elm", "고르기"),
                ("결정 2-0", "작업 2 · elm", "고르기"),
                ("결정 2-1", "작업 2 · elm", "고르기"),
            })
            self.assertEqual(page.locator("main .decide").count(), 0)
            for title, card in (("시각", "ask-C-1"), ("결정 1-0", "ask-D-1"), ("결정 2-0", "ask-D-2"), ("결정 2-1", "ask-D-3")):
                with self.subTest(width=width, title=title):
                    if width < 760:
                        page.goto(self.url + "#chats")
                        if box.locator("[data-turn-toggle][aria-expanded='false']").count():
                            box.locator("[data-turn-toggle]").click()
                    box.locator(".turn-row", has_text=title).click()
                    page.wait_for_function("(id) => document.activeElement.id === id", arg=card)
                    self.assertIn(title if title != "시각" else "작업 0", page.locator(f"#{card}").inner_text())
            self.assertEqual(page.locator("#ask-C-1 textarea").count(), 1)
            self.assertEqual(page.locator("main").get_by_text("몇 시쯤인가요?", exact=True).count(), 1)
            for n, task in enumerate(tasks):
                page.goto(self.url + f"#task/{task}")
                page.locator(".head h1", has_text=f"작업 {n}").wait_for()
                self.assertEqual(page.locator("main .decide h3").all_inner_texts(), [f"결정 {n}-{d}" for d in range(n)] or ["몇 시쯤인가요?"])
                self.assertNotRegex(page.locator("main").inner_text(), r"(?m)^[01]$")
            page.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Work(Page):
    """A task's own page, in each state it can be in."""
    names = {"elm", "lark"}

    def page_of(self, task, title, width=390):
        page = self.browser.new_page(viewport={"width": width, "height": 850})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.fail(e))
        page.goto(self.url + f"#task/{task}")
        page.locator(".head h1", has_text=title).wait_for()
        return page

    def test_each_state_has_one_name_one_sentence_and_its_own_buttons(self):
        ids = {name: self.take(name, -5 if name == "늦음" else 3) for name in ("진행", "늦음", "고르기", "답하기", "검수", "실패", "수락함", "그만둠")}
        self.c.propose("elm", ids["고르기"], "어디로?", ["가", "나"], "가", "이유")
        self.c.contact("elm", "question", "시각", "몇 시쯤인가요?", ids["답하기"])
        for name, outcome in (("검수", "completed"), ("실패", "not_completed"), ("수락함", "completed")):
            self.s.done("elm", ids[name], 1, outcome, "요약")
        self.c.act(ids["수락함"], 2, "accept")
        self.c.act(ids["그만둠"], 1, "stop")
        ids["스스로"] = self.s.create_task("elm", "스스로", "목적", "끝", "elm", next_check=datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        move, stop, finish = "다른 비서에게 맡기기", "그만두기", "완료로 표시"
        want = {  # the state, the sentence, buttons in sight, what is behind the last one
            "진행": ("진행 중", "지금 할 일은 없어요", [], [move, stop]),
            "늦음": ("진행 중", "기다려도 되고, 소식을 물어봐도 돼요", ["소식 묻기"], [move, finish, stop]),
            "고르기": ("입력 필요", "1개를 골라 주세요", [], [move, stop]),
            "답하기": ("입력 필요", "질문 1개에 답해 주세요", ["답하기"], [move, stop]),
            "검수": ("검수 대기", "", ["수락하고 끝내기", "고쳐 달라고 하기"], []),
            "실패": ("검수 대기", "비서가 끝내지 못했어요. 어떻게 할지 정해 주세요", ["다시 맡기기", stop], [stop]),
            "수락함": ("완료", "할 일이 없어요. 끝난 작업이에요", ["다시 고쳐 달라고 하기"], []),
            "그만둠": ("완료 · 그만둠", "할 일이 없어요. 끝난 작업이에요", [], []),
            "스스로": ("진행 중", "지금 할 일은 없어요", ["보내기"], ["내가 맡긴 작업으로 바꾸기"]),
        }
        for name, (state, sentence, buttons, more) in want.items():
            with self.subTest(name=name):
                page = self.page_of(ids[name], name)
                self.assertEqual(page.locator(".head .badge").inner_text(), state)
                self.assertEqual(page.locator(".todo span").all_inner_texts(), [sentence] if sentence else [])  # none for a result: its buttons say it
                shown = [b.split("\n")[0] for b in page.locator(".page .btn:visible").all_inner_texts()]
                self.assertEqual(sorted(shown), sorted(buttons))
                self.assertNotRegex(page.locator("body").evaluate(SEEN), r"\b[TDCRH]-\d")
                elms = page.get_by_role("button", name=f"‘{name}’ 작업 더보기")
                self.assertEqual(elms.count(), bool(more))
                if more:
                    elms.click()
                    kind = ["추적으로 표시"] if name in ("진행", "늦음", "고르기", "답하기", "스스로") else []  # while it is the assistant's turn
                    self.assertEqual(page.locator("dialog .menu b").all_inner_texts(), kind + more)
                page.close()

    def test_no_sentence_that_fits_any_result(self):
        plain, told = self.result("맨 결과", "요약"), self.result("적은 결과", "요약", check=["숫자가 맞는지"], accept_if="표가 맞으면")
        failed, pick = self.take("못 한 일"), self.result("고를 결과", "요약")
        self.s.done("elm", failed, 1, "not_completed", "자리가 없음")
        self.c.propose("elm", self.take("고를 일"), "어디로?", ["가", "나"], "", "이유")
        empty = r"수락하거나|결과를 보고|돌려보내|확인해 주세요"
        for width in (344, 390, 1440):
            page = self.browser.new_page(viewport={"width": width, "height": 850})
            for where in ("#now", "#chat/H-1", f"#task/{plain}", f"#task/{told}", f"#task/{failed}", "records", plain):
                with self.subTest(width=width, where=where):
                    page.goto("about:blank")
                    page.goto(self.url + where)
                    page.wait_for_timeout(400)
                    if where == "#chat/H-1":
                        if width < 1440:
                            page.locator("#strip").click()
                        row = lambda name: page.locator(".task:visible", has=page.locator("strong", has_text=name)).inner_text()
                        self.assertRegex(row("적은 결과"), r"검수 대기[\s\S]*에 결과를 냈어요")
                        self.assertIn("비서가 끝내지 못했어요", row("못 한 일"))
                        self.assertIn("1개를 골라 주세요", row("고를 일"))
                    seen = page.locator("body").evaluate(SEEN)
                    self.assertNotRegex(seen, empty)
                    if where == f"#task/{told}":
                        for part in ("검수 대기", "숫자가 맞는지", "표가 맞으면", "수락하고 끝내기", "고쳐 달라고 하기"):
                            self.assertIn(part, seen)
                    if where == f"#task/{plain}":
                        self.assertIn("비서가 확인할 것을 적지 않았어요", seen)
            page.close()
        self.assertEqual(self.s.get(told)["next_action"], "결과를 확인하고 수락하거나 돌려보내기")  # the record itself stays as it is

    def test_a_question_is_answered_and_a_choice_made_right_there(self):
        ask, pick = self.take("묻는 일"), self.take("고를 일")
        self.c.contact("elm", "question", "시각", "몇 시쯤인가요?", ask)
        self.c.propose("elm", pick, "어디로?", ["가", "나"], "가", "이유")
        page = self.page_of(ask, "묻는 일")
        page.locator(".decide textarea").fill("세 시")
        page.locator(".decide").get_by_role("button", name="답하기", exact=True).click()
        page.locator(".todo", has_text="지금 할 일은 없어요").wait_for()
        self.assertEqual(self.c.read("H-1")["waiting"][-1]["text"], "세 시")
        page.close()
        page = self.page_of(pick, "고를 일")
        page.locator(".decide button", has=page.get_by_text("나", exact=True)).click()
        page.locator("#toast", has_text="‘나’ 쪽으로 정하고 비서에게 전했어요").wait_for()  # at once: no second question
        self.assertFalse(page.locator("dialog").is_visible())
        self.assertEqual(self.c.task(pick)["decisions"][0]["choice"], "나")

    def test_what_ends_work_without_a_result_asks_first(self):
        for name, menu, label, stay, said in (
                ("이미 된 일", "완료로 표시", "완료로 표시", "그대로 두기", "완료로 표시했어요"),
                ("그만둘 일", "그만두기", "그만두기", "그대로 두기", "작업을 그만뒀어요")):
            with self.subTest(name=name):
                task = self.take(name, 3 if name != "이미 된 일" else -5)
                page = self.page_of(task, name)

                def ask():
                    page.get_by_role("button", name=f"‘{name}’ 작업 더보기").click()
                    page.locator("dialog .menu button", has=page.get_by_text(menu, exact=True)).click()
                    page.locator("dialog", has_text="되돌릴 수 없어요." if menu == "그만두기" else "나중에 다시 고쳐 달라고 할 수 있어요.").locator("form").wait_for()

                ask()
                page.locator("dialog").get_by_role("button", name=stay).click()
                page.locator("dialog").wait_for(state="hidden")
                self.assertEqual(self.c.task(task)["state"], "open")
                ask()
                page.locator("dialog").get_by_role("button", name=label).click()
                page.locator("#toast", has_text=said).wait_for()
                page.locator(".head .badge", has_text="완료").wait_for()
                self.assertEqual(self.c.task(task)["state"], "closed")
                page.close()

    def test_the_records_page_names_the_same_states(self):
        ids = {name: self.take(name) for name in ("진행", "고르기", "검수")}
        self.c.propose("elm", ids["고르기"], "어디로?", ["가", "나"], "가", "이유")
        self.s.done("elm", ids["검수"], 1, "completed", "요약")
        page = self.browser.new_page()
        page.goto(self.url + "records")
        for name, state in (("진행", "진행 중"), ("고르기", "입력 필요"), ("검수", "검수 대기")):
            self.assertEqual(page.locator(".job", has=page.locator(".title", has_text=name)).locator(".state").first.inner_text(), state)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Again(Page):
    """Accepted at one tap, and sent back later when something is wrong after all."""

    def at(self, width, where):
        page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.goto(self.url + where)
        return page

    def test_replace_review(self):
        for n, width in enumerate((390, 1440)):
            old = self.result(f"이전 {n}", "원래 결과")
            target = self.take(f"새 작업 {n}")
            page = self.at(width, f"#task/{old}")
            page.get_by_role("button", name="다른 작업으로 대체하기").press("Enter")
            radio = page.get_by_role("radio", name=f"{target} · 새 작업 {n}")
            self.assertFalse(radio.is_checked())
            radio.press("Space")
            page.get_by_role("button", name="선택한 작업으로 대체").press("Enter")
            page.get_by_role("link", name="대체 작업 보기").wait_for()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
            page.get_by_role("link", name="대체 작업 보기").press("Enter")
            page.get_by_role("link", name="이전 작업 보기").wait_for()
            self.assertEqual(self.c.task(target)["holder"], "elm")
            page.close()

    def test_report_without_acceptance(self):
        for n, width in enumerate((390, 1440)):
            t = self.result(f"설계 설명 {n}", "두 항목입니다.", judged=True)
            self.c.withdraw_request("elm", t, "확인", 2, "보고", datetime.now(timezone.utc) + timedelta(hours=1))
            page = self.at(width, f"#task/{t}")
            page.get_by_role("button", name="검수 없이 받을 범위 고르기").press("Enter")
            page.locator("dialog input[value=same]").press("Space")
            page.get_by_role("button", name="이 범위로 동의하기").press("Enter")
            page.get_by_text("검수 없이 보고받기에 동의했어요").first.wait_for()
            self.c.done("elm", t, 3, "completed", "두 항목입니다.", [PROOF], report_only=True)
            page.reload()
            page.get_by_role("button", name="다시 고쳐 달라고 하기").press("Enter")
            box = page.locator("textarea:focus")
            box.fill("다시 비교")
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
            page.get_by_role("button", name="고쳐 달라고 하기", exact=True).press("Enter")
            page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
            self.assertEqual(self.c.task(t)["turn"], 4)
            page.close()

    def test_from_the_card_and_back_again(self):
        for n, width in enumerate((344, 390, 1440)):
            with self.subTest(width=width):
                task = self.result(f"표 {n}", "요약", check=["숫자"])
                page = self.at(width, "#chat/H-1")
                page.locator(f"#ask-R-{task}").get_by_role("button", name="수락하고 끝내기").click()
                page.locator("#toast", has_text="수락했어요").wait_for()
                self.assertFalse(page.locator("dialog").is_visible())
                self.assertEqual(self.c.task(task)["result"], "accepted")
                page.wait_for_timeout(800)
                page.locator(".head h1").click()  # the notice makes room
                self.assertFalse(page.locator("#toast").is_visible())
                card = page.locator(".made", has_text=f"표 {n}")
                card.locator("summary").first.click()
                card.get_by_role("button", name="다시 고쳐 달라고 하기").click()
                box = card.locator("textarea")
                self.assertTrue(box.evaluate("(e) => e === document.activeElement"))
                go = card.get_by_role("button", name="고쳐 달라고 하기", exact=True)
                go.click()  # nothing written, nothing sent
                self.assertEqual(self.c.task(task)["state"], "closed")
                box.fill("글자를 크게")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                go.click()
                page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                page.locator(".made summary", has_text="수락한 뒤 다시 고쳐 달라고 했어요").nth(n).wait_for()
                self.assertEqual((self.c.task(task)["state"], self.c.task(task)["turn"]), ("open", 3))
                self.assertEqual(card.get_by_role("button", name="다시 고쳐 달라고 하기").count(), 0)
                page.goto(self.url + f"#task/{task}")
                page.locator(".history b", has_text="내가 수락한 뒤 다시 고쳐 달라고 했어요").wait_for()
                page.close()

    def test_the_way_from_the_notice(self):
        for n, (width, where) in enumerate(((390, "#task/{}"), (390, "#chat/H-1"), (1440, "#chat/H-1"))):
            with self.subTest(width=width, where=where):
                task = self.result(f"글 {n}", "요약")
                page = self.at(width, where.format(task))
                page.get_by_role("button", name="수락하고 끝내기").click()
                page.locator("#toast button", has_text="고칠 것이 있어요").click()
                page.locator(".head h1", has_text=f"글 {n}").wait_for()
                page.locator("textarea:focus").wait_for()
                page.keyboard.type("짧게")
                page.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()
                page.locator(".head .badge", has_text="진행 중").wait_for()
                self.assertEqual(self.c.task(task)["turn"], 3)
                page.close()

    def test_a_double_tap_accepts_only_one(self):
        one, two = self.result("하나", "요약"), self.result("둘", "요약")
        page = self.at(390, "#chat/H-1")
        button = page.locator(f"#ask-R-{one}").get_by_role("button", name="수락하고 끝내기")
        button.evaluate("""async (e) => { e.click(); e.click(); while (document.getElementById(e.closest('.decide').id)) await new Promise((r) => setTimeout(r, 5));
          [...document.querySelectorAll('.primary')].find((b) => b.textContent.startsWith('수락')).click(); }""")
        page.wait_for_timeout(700)
        self.assertEqual([self.c.task(t)["state"] for t in (one, two)], ["closed", "open"])
        page.locator(f"#ask-R-{two}").get_by_role("button", name="수락하고 끝내기").click()
        page.locator(f"#ask-R-{two}").wait_for(state="detached")
        self.assertEqual(self.c.task(two)["state"], "closed")

    def test_an_old_screen_and_an_assistant_that_is_gone(self):
        task = self.result("표", "요약")
        self.c.act(task, 2, "accept")
        page = self.at(390, f"#task/{task}")
        page.get_by_role("button", name="다시 고쳐 달라고 하기").click()
        page.locator("textarea").fill("내 말")
        self.c.act(task, 2, "reopen", "다른 기기에서")
        page.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()
        page.locator("#toast", has_text="보내지 않았습니다").wait_for()
        self.assertEqual(self.c.task(task)["turn"], 3)
        page.locator("body", has_text="내 말").wait_for()  # not lost
        self.s.done("elm", task, 3, "completed", "요약")
        self.c.act(task, 4, "accept")
        self.s.members = lambda: {"lark"}
        page.close()
        page = self.at(390, f"#task/{task}")
        page.get_by_text("담당 비서의 연결이 끊겨").wait_for()
        self.assertEqual(page.get_by_role("button", name="다시 고쳐 달라고 하기").count(), 0)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class AskedAgain(Page):
    """A review talked about waits for the assistant to ask again, and only the user can waive one that was asked. On a phone and a desk, in two engines."""

    def engines(self):
        yield "chrome", self.browser
        other = self.play.webkit.launch()
        self.addCleanup(other.close)
        yield "webkit", other

    def at(self, browser, width, where, errors):
        page = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url + where)
        return page

    def fits(self, page):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)

    def test_answering_does_not_bring_the_review_back_and_asking_again_does(self):
        n = 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    title = f"표 {n}"
                    task = self.result(title, "요약")
                    time.sleep(1.1)  # words of the very second of the result are not about it
                    self.c.say("H-1", f"근거가 뭐야 {n}", task)
                    m = self.c.read("H-1")["waiting"][-1]["id"]
                    ended_as_before(self.c, task, m)
                    page = self.at(browser, width, "#chat/H-1", errors)
                    card = page.locator(f"#ask-R-{task}")
                    card.get_by_text(OVER).wait_for()
                    self.c.reply("elm", "H-1", [m], f"표 기준이에요 {n}", "answered", task=task, review_action="explain", review_turn=2)
                    page.locator(".bubble", has_text=f"표 기준이에요 {n}").wait_for(timeout=15000)
                    card.get_by_text(OVER).wait_for()
                    self.assertEqual(card.get_by_role("button", name="수락하고 끝내기").count(), 0)
                    self.fits(page)
                    page.goto(self.url + "#chats")
                    talk = page.locator(".branch-row:visible .num.talk")
                    talk.wait_for()
                    self.assertEqual((talk.inner_text(), talk.get_attribute("aria-label")), ("이야기 1", "이야기 중 1"))
                    self.assertEqual(page.locator(".turn-assist:visible .turn-row", has_text=title).count(), 0)
                    self.fits(page)
                    page.goto(self.url + "#chat/H-1")
                    self.c.reply("elm", "H-1", [], f"이제 검수해 주세요 {n}", "answered", task=task, review_action="request", review_turn=2)
                    page.locator(".bubble", has_text=f"이제 검수해 주세요 {n}").wait_for(timeout=15000)  # with nothing waiting it reads anew every 10s
                    page.goto(self.url + "#chats")
                    page.locator(".turn-assist:visible .turn-row", has_text=title).wait_for()
                    page.goto(self.url + "#chat/H-1")
                    card.get_by_role("button", name="수락하고 끝내기").click()
                    page.locator("#toast", has_text="수락했어요").wait_for()
                    self.assertEqual((self.c.task(task)["result"], errors), ("accepted", []))
                    page.context.close()

    def test_only_the_user_waives_a_review_that_was_asked(self):
        n = 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    title, later = f"구현 {n}", datetime.now(timezone.utc) + timedelta(hours=1)
                    task = self.result(title, "첫 결과", judged=True)
                    self.c.withdraw_request("elm", task, "한 곳을 더 확인", 2, "확인", later)
                    self.c.ask_report("elm", task, 3, f"결론이 같으면 검수 없이 알려도 될까요 {n}?")
                    page = self.at(browser, width, "#chats", errors)
                    page.locator(".turn-assist:visible .turn-row", has_text=title).wait_for()  # the question is found where the user's turn is
                    self.fits(page)
                    page.locator(".turn-assist:visible .turn-row", has_text=title).click()
                    card = page.get_by_role("region", name=re.compile(f"‘{title}’ 검수 없이 보고받기 동의"))
                    card.get_by_text("요청일 뿐이에요. 아직 동의한 것이 아니에요.").wait_for()

                    def agree(scope):
                        card.get_by_role("button", name="검수 없이 받을 범위 고르기").click()
                        page.locator("dialog label", has_text=scope).click()
                        page.get_by_role("button", name="이 범위로 동의하기").click()
                        card.get_by_text("검수 없이 보고받기에 동의했어요").wait_for()

                    agree("이 결과 그대로")
                    card.get_by_role("button", name="동의 취소").click()
                    card.get_by_role("button", name="검수 없이 받을 범위 고르기").wait_for()
                    agree("같은 결론에 근거만 더해서")
                    self.fits(page)
                    page.goto(self.url + "#chats")
                    page.locator(".chats:visible").wait_for()
                    self.assertEqual(page.locator(".turn-assist:visible .turn-row", has_text=title).count(), 0)
                    page.goto(self.url + "#chat/H-1")  # told as the user's own words, and the card under the folded result says what is in force
                    page.locator(".bubble", has_text=f"‘{title}’ 결과는 검수 없이 보고해도 돼. 결과 요약은 그대로 두고").wait_for()
                    card.get_by_text("범위: 같은 결론에 근거만 더해서").wait_for()
                    self.c.done("elm", task, 3, "completed", "첫 결과", [PROOF, "다시 확인한 근거"], report_only=True)
                    page.goto(self.url + f"#task/{task}")
                    page.locator(".history b", has_text="검수 없이 보고하고 끝냈어요").wait_for()
                    for step in ("elm가 검수 없이 보고해도 되는지 물었어요", "내가 검수 없이 보고받기에 동의했어요", "내가 검수 없이 받기 동의를 취소했어요"):
                        page.locator(".history b", has_text=step).first.wait_for()
                    self.assertEqual((page.locator(".consent").count(), page.get_by_text("수락했어요").count()), (0, 0))
                    self.fits(page)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_the_user_says_no_to_a_question_and_a_stale_card_gives_nothing(self):
        task, errors, later = self.result("구현", "첫 결과", judged=True), [], datetime.now(timezone.utc) + timedelta(hours=1)
        self.c.withdraw_request("elm", task, "한 곳을 더 확인", 2, "확인", later)
        page = self.at(self.browser, 390, f"#task/{task}", errors)
        card = page.get_by_role("region", name=re.compile("검수 없이 보고받기 동의"))
        card.get_by_role("button", name="검수 없이 받을 범위 고르기").click()
        page.locator("dialog label", has_text="이 결과 그대로").click()
        self.c.say("H-1", "잠깐, 하나만 더", task)  # said while the dialog was open
        page.get_by_role("button", name="이 범위로 동의하기").click()
        page.locator("#toast", has_text="그 사이 남긴 말이 있어").wait_for()
        page.locator("dialog").wait_for(state="hidden")
        self.assertIsNone(self.c.task(task)["report_consent"]["granted"])
        self.c.ask_report("elm", task, 3, "검수 없이 알려도 될까요?")
        page.reload()
        card.get_by_role("button", name="검수로 받을게요").click()
        card.get_by_text("요청일 뿐이에요").wait_for(state="detached")
        self.assertEqual((self.c.state()["consents"], errors), ([], []))
        self.assertIn("검수 없이 보고하지 말고", self.c.read("H-1")["waiting"][-1]["text"])
        page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Aimed(Page):
    """The optional purpose of a branch: a line under its name when it is opened, written and looked back on from its menu. On a phone and a desk, in two engines."""
    engines, at, fits = AskedAgain.engines, AskedAgain.at, AskedAgain.fits

    def said(self, chat, text):
        self.c.say(chat, text)
        return self.c.read(chat)["waiting"][-1]["id"]

    def now(self, chat):
        return self.c.read(chat, me="elm").get("purpose", {})

    def inside(self, page):
        self.assertLessEqual(page.locator("dialog").evaluate("(e) => Math.max(e.scrollWidth - e.clientWidth, e.getBoundingClientRect().right - innerWidth)"), 0)

    def test_it_is_written_looked_back_on_and_never_blanked_by_what_did_not_see_it(self):
        n = 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    name = f"여행{n}"
                    side = self.below("H-1", name)
                    page = self.at(browser, width, f"#chat/{side}", errors)
                    head, line, dialog = page.locator(".head"), page.locator(".head p.purpose"), page.locator("dialog")
                    box = dialog.get_by_label("지향점", exact=True)
                    head.locator("h1", has_text=name).wait_for()
                    self.assertEqual(line.count(), 0)
                    tall = head.bounding_box()["height"]

                    def menu():
                        page.get_by_role("button", name="갈래 메뉴").click()
                        dialog.locator("button.purpose-lead").click()

                    def save(text):
                        box.fill(text)
                        dialog.get_by_role("button", name="저장", exact=True).click()

                    menu()
                    self.assertEqual(box.input_value(), "")
                    self.inside(page)
                    save("  쉬러  가는 여행 ")
                    line.filter(has_text="쉬러 가는 여행").wait_for()
                    self.assertEqual(self.now(side)["text"], "쉬러 가는 여행")
                    self.assertFalse(dialog.is_visible())

                    # the assistant's, with the way back to the words it rests on
                    m = self.said(side, "가볍게 다녀오고 싶어")
                    self.c.change("elm", side, purpose=Purpose(text="가볍게 다녀오기", message=m, seen=self.now(side)["seen"]))
                    line.filter(has_text="가볍게 다녀오기").wait_for()
                    menu()
                    dialog.get_by_text("elm가 적었어요").wait_for()
                    past = dialog.locator("details", has_text="지난 지향점 1")
                    self.assertFalse(past.locator("li").is_visible())
                    past.locator("summary").click()
                    self.assertIn("쉬러 가는 여행", past.locator("li").inner_text())
                    self.assertIn("나 · ", past.locator("li").inner_text())
                    self.assertEqual(dialog.get_by_role("button", name=re.compile("되돌")).count(), 0)
                    self.inside(page)
                    dialog.get_by_role("button", name="근거 말 보기").click()
                    page.locator(".message", has_text="가볍게 다녀오고 싶어").wait_for()
                    self.assertFalse(dialog.is_visible())

                    # saving what is there unchanged sends nothing
                    had = self.now(side)
                    menu()
                    dialog.get_by_role("button", name="저장", exact=True).click()
                    self.until(False, dialog.is_visible)
                    self.assertEqual(self.now(side), had)

                    # changed elsewhere meanwhile: refused, shown, and what was typed stays
                    menu()
                    box.fill("내가 늦게 쓴 글")
                    self.c.set_purpose(side, "다른 기기에서 쓴 글", had["seen"])
                    dialog.get_by_role("button", name="저장", exact=True).click()
                    dialog.get_by_role("alert").filter(has_text="다른 기기에서 쓴 글").wait_for()
                    self.assertEqual((box.input_value(), self.now(side)["text"]), ("내가 늦게 쓴 글", "다른 기기에서 쓴 글"))
                    self.assertFalse(dialog.get_by_text("elm가 적었어요").is_visible())  # that was the one before
                    self.inside(page)
                    dialog.get_by_role("button", name="취소").click()
                    line.filter(has_text="다른 기기에서 쓴 글").wait_for()
                    menu()
                    self.assertEqual(box.input_value(), "내가 늦게 쓴 글")  # kept over closing
                    dialog.get_by_role("button", name="저장", exact=True).click()
                    line.filter(has_text="내가 늦게 쓴 글").wait_for()

                    # renaming is not about it
                    had = self.now(side)
                    page.get_by_role("button", name="갈래 메뉴").click()
                    dialog.get_by_label("이름", exact=True).fill(f"새 {name}")
                    dialog.get_by_role("button", name="이름 바꾸기").click()
                    head.locator("h1", has_text=f"새 {name}").wait_for()
                    self.assertEqual(self.now(side), had)

                    menu()
                    save("")
                    self.until(0, line.count)
                    self.assertEqual((self.now(side)["text"], head.bounding_box()["height"]), ("", tall))
                    page.get_by_role("button", name="갈래 메뉴").click()
                    self.assertIn("지난 것을 볼 수 있어요", dialog.locator("button.purpose-lead").inner_text())
                    dialog.get_by_role("button", name="취소").click()

                    # put away, it is only looked at
                    self.c.set_purpose(side, "남겨 둔 글", self.now(side)["seen"])
                    self.c.change("user", side, archived=True, unanswered=[w["id"] for w in self.c.read(side)["waiting"]])
                    page.reload()
                    line.filter(has_text="남겨 둔 글").wait_for()
                    menu()
                    self.assertIn("남겨 둔 글", dialog.locator(".purpose-text").inner_text())
                    self.assertEqual(dialog.locator("textarea").count(), 0)
                    self.inside(page)
                    self.fits(page)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_long_words_and_a_deep_path_stay_within_a_phone(self):
        ids = self.grow("아주긴이름" * 8, ("더긴아래이름" * 7, "아주긴이름" * 8), ("맨아래갈래" * 8, "더긴아래이름" * 7))
        side = ids["맨아래갈래" * 8]
        for text in ("띄어쓰기없는지향점" * 22 + "끝글", "abcdefghij" * 20):
            self.c.set_purpose(side, text, self.now(side).get("seen", 0))
        for engine, browser in self.engines():
            for width in (320, 390):
                errors = []
                with self.subTest(engine=engine, width=width):
                    page = self.at(browser, width, f"#chat/{side}", errors)
                    line, dialog = page.locator(".head p.purpose"), page.locator("dialog")
                    line.wait_for()
                    self.assertLessEqual(line.bounding_box()["x"] + line.bounding_box()["width"], width)
                    self.assertLess(line.bounding_box()["height"], 30)  # one line, the rest cut off
                    self.fits(page)
                    path = page.locator(".head p.path")
                    toggle = page.locator(".head .list-toggle").bounding_box()  # the way to the list stands at the left
                    self.assertGreaterEqual(path.evaluate("(e) => e.getBoundingClientRect().left"), toggle["x"] + toggle["width"])
                    self.assertLessEqual(path.evaluate("(e) => e.getBoundingClientRect().right"), page.locator(".head button:not(.list-toggle)").first.bounding_box()["x"])
                    path.locator("a.up").last.click(trial=True)  # the one above can still be reached
                    self.assertTrue(page.get_by_role("button", name="갈래 메뉴").is_visible())
                    page.get_by_role("button", name="갈래 메뉴").click()
                    self.inside(page)
                    dialog.locator("button.purpose-lead").click()
                    dialog.locator("details summary").click()
                    self.inside(page)
                    self.fits(page)
                    self.assertEqual(errors, [])
                    page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Consent(Page):
    """What the card does with whatever report_consent says (contract v1), also what the real server never says: what it answers is rewritten
    and the buttons are taken at the HTTP boundary. AskedAgain goes the whole way with the real one."""

    engines, fits = AskedAgain.engines, AskedAgain.fits
    OFFER, AGREE, BACK = "검수 없이 받을 범위 고르기", "이 범위로 동의하기", "동의 취소"

    def withdrawn(self, title):
        task = self.result(title, "첫 결과")
        self.c.withdraw_request("elm", task, "한 곳을 더 고침", 2, "고침", datetime.now(timezone.utc) + timedelta(hours=1))
        return task

    def open(self, browser, width, where, task, errors, **consent):
        held = {"posts": [], "offline": False, "consent": {"v": 1, "basis": "b1", "seen": 41, "result": {"turn": 1, "summary": "첫 결과", "evidence": [PROOF]},
                                                           "scopes": ["same", "evidence"], "asked": None, "granted": None, "lapsed": None} | consent}

        def handle(route):
            request, path, now = route.request, urlsplit(route.request.url).path, held["consent"]
            if request.method == "POST":
                body = request.post_data_json
                if path != f"/api/tasks/{task}" or body["action"] not in ("consent_report", "cancel_report"):
                    return route.continue_()
                held["posts"].append(body)
                if held["offline"]:
                    return route.abort()
                if body["action"] == "cancel_report":
                    now["granted"] = None
                elif (body["basis"], body["seen"]) != (now["basis"], now["seen"]):
                    return route.fulfill(status=409, json={"message": "그 사이 상황이 바뀌어 동의를 남기지 않았어요."})
                else:
                    now["granted"] = {"id": 7, "scope": body["scope"], "at": datetime.now(timezone.utc).isoformat()}
                return route.fulfill(json={})
            if path == "/api/wait":
                return route.continue_()  # held by the server: not to be fetched whole here
            response = route.fetch(headers={k: v for k, v in request.headers.items() if k != "if-none-match"})  # the whole answer, to be rewritten
            data = response.json()
            if path == f"/api/tasks/{task}":
                data["report_consent"] = now
            elif path.startswith("/api/chats/") and task in data.get("tasks", {}):
                for view in data["tasks"].values():
                    view.pop("report_consent", None)  # the one card under test: those of earlier tasks in this conversation are left out
                data["tasks"][task]["report_consent"] = now
            route.fulfill(response=response, headers={k: v for k, v in response.headers.items() if k != "content-encoding"}, json=data)

        page = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/**", handle)
        page.goto(self.url + where)
        return page, held

    def close(self, page):
        page.unroute_all(behavior="ignoreErrors")
        page.context.close()

    def card(self, page):
        return page.get_by_role("region", name=re.compile("검수 없이 보고받기 동의"))

    def test_a_request_is_not_consent_and_both_screens_ask_the_user(self):
        long = "확인" + "가" * 20 + "x" * 200
        n = 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    task = self.withdrawn(f"구현 {n}")
                    page, held = self.open(browser, width, "#chat/H-1", task, errors, asked={"at": datetime.now(timezone.utc).isoformat(), "text": "검수 없이 보고해도 될까요?"},
                                           result={"turn": 1, "summary": long, "evidence": [PROOF, "https://example.com/" + "y" * 200]})
                    for where in ("#chat/H-1", f"#task/{task}"):
                        if where.startswith("#task/"):
                            page.goto(self.url + where)
                            page.locator(".history").wait_for()
                        card = self.card(page)
                        card.get_by_text("요청일 뿐이에요. 아직 동의한 것이 아니에요.").wait_for()
                        card.get_by_text("검수 없이 보고해도 될까요?").wait_for()
                        self.assertEqual(page.locator("details.made[open]").count(), 0)  # seen without opening the folded result
                        offer = card.get_by_role("button", name=self.OFFER)
                        self.until(True, lambda: (offer.bounding_box() or {}).get("height", 0) >= 44)  # asked again if drawn anew meanwhile
                        offer.click()
                        dialog = page.get_by_role("dialog", name="검수 없이 보고로 받을까요?")
                        dialog.wait_for()
                        self.assertEqual((dialog.get_by_role("radio").count(), dialog.locator("input:checked").count()), (2, 0))
                        dialog.get_by_role("button", name=self.AGREE).click()  # no scope picked: nothing is sent
                        self.assertTrue(dialog.is_visible())
                        self.fits(page)
                        self.assertLessEqual(dialog.evaluate("d => d.scrollWidth - d.clientWidth"), 0)
                        box = dialog.bounding_box()
                        self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= width and box["y"] + box["height"] <= 850, box)
                        dialog.get_by_role("button", name="동의하지 않기").click()
                        dialog.wait_for(state="hidden")
                    self.assertEqual((held["posts"], errors), ([], []))
                    self.close(page)

    def test_consent_sends_what_was_shown_and_is_taken_back(self):
        n = 0
        for engine, browser in self.engines():
            for width, where in ((390, "#chat/H-1"), (1200, "#task/")):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    task = self.withdrawn(f"구현 {n}")
                    page, held = self.open(browser, width, where + (task if where == "#task/" else ""), task, errors)
                    card = self.card(page)
                    card.get_by_role("button", name=self.OFFER).click()
                    page.locator("dialog label", has_text="같은 결론에 근거만 더해서").click()
                    page.get_by_role("button", name=self.AGREE).click()
                    card.get_by_text("검수 없이 보고받기에 동의했어요").wait_for()
                    card.get_by_text("범위: 같은 결론에 근거만 더해서").wait_for()
                    card.get_by_text("동의한 결과 보기").click()  # what was agreed to can still be read
                    card.get_by_text(PROOF).wait_for()
                    self.assertEqual(held["posts"], [{"action": "consent_report", "turn": 3, "scope": "evidence", "basis": "b1", "seen": 41, "card": ""}])
                    self.assertEqual(card.get_by_role("button", name=self.OFFER).count(), 0)
                    self.fits(page)
                    card.get_by_role("button", name=self.BACK).click()
                    card.get_by_role("button", name=self.OFFER).wait_for()
                    self.assertEqual(held["posts"][1:], [{"action": "cancel_report", "turn": 3, "consent": 7}])
                    self.assertEqual(errors, [])
                    self.close(page)

    def test_a_stale_dialog_and_a_lost_connection_give_nothing(self):
        task, errors = self.withdrawn("구현"), []
        page, held = self.open(self.browser, 390, f"#task/{task}", task, errors)
        card, dialog = self.card(page), page.locator("dialog")
        card.get_by_role("button", name=self.OFFER).click()
        dialog.locator("label", has_text="이 결과 그대로").click()
        held["offline"] = True
        dialog.get_by_role("button", name=self.AGREE).click()
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        self.assertEqual((dialog.is_visible(), dialog.locator("input:checked").input_value()), (True, "same"))
        held["offline"] = False
        held["consent"] |= {"basis": "b2", "lapsed": {"why": "그 뒤에 남긴 말이 있어요."}}  # something changed behind the open dialog
        dialog.get_by_role("button", name=self.AGREE).click()
        page.locator("#toast", has_text="그 사이 상황이 바뀌어").wait_for()
        dialog.wait_for(state="hidden")
        card.get_by_text("전에 한 동의는 풀렸어요. 그 뒤에 남긴 말이 있어요.").wait_for()
        self.assertEqual(([p["basis"] for p in held["posts"]], held["consent"]["granted"], errors), (["b1", "b1"], None, []))
        self.close(page)

    def test_the_keyboard_alone_can_refuse_or_agree(self):
        task, errors = self.withdrawn("구현"), []
        page, held = self.open(self.browser, 1200, f"#task/{task}", task, errors)
        offer, dialog = self.card(page).get_by_role("button", name=self.OFFER), page.locator("dialog")
        offer.focus()
        page.keyboard.press("Enter")
        dialog.wait_for()
        page.keyboard.press("Enter")  # opening it and pressing Enter again agrees to nothing
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        self.assertEqual(held["posts"], [])
        offer.focus()
        page.keyboard.press("Enter")
        dialog.wait_for()
        page.keyboard.press("Space")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), self.AGREE)
        page.keyboard.press("Enter")
        self.card(page).get_by_text("검수 없이 보고받기에 동의했어요").wait_for()
        self.assertEqual(([p["scope"] for p in held["posts"]], errors), (["evidence"], []))
        self.close(page)

    def test_what_the_page_does_not_know_offers_nothing(self):
        task, errors = self.withdrawn("구현"), []
        waiting = self.result("검수할 일", "결과")  # handed in and not taken back: nothing to agree to
        plain = self.browser.new_page()
        plain.set_default_timeout(8000)
        plain.goto(self.url + f"#task/{waiting}")
        plain.locator(".history").wait_for()
        self.assertEqual(plain.locator(".consent").count(), 0)
        for consent in ({"v": 2}, {"scopes": []}, {"scopes": ["any", "everything"]}):
            with self.subTest(consent=consent):
                page, held = self.open(self.browser, 1200, f"#task/{task}", task, errors, **consent)
                page.locator(".history").wait_for()
                self.assertEqual(page.locator(".consent").count(), 0)
                self.close(page)
        page, held = self.open(self.browser, 1200, f"#task/{task}", task, errors, granted={"id": 3, "scope": "any", "at": datetime.now(timezone.utc).isoformat()})
        card = self.card(page)  # a broad one given before is seen and can be taken back, never given anew
        card.get_by_text("내용이 달라져도 되는 넓은 범위").wait_for()
        card.get_by_role("button", name=self.BACK).click()
        card.get_by_role("button", name=self.OFFER).click()
        self.assertEqual([r.get_attribute("value") for r in page.locator("dialog input").all()], ["same", "evidence"])
        self.assertEqual((held["posts"], errors), ([{"action": "cancel_report", "turn": 3, "consent": 3}], []))
        self.close(page)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Talking(Page):
    """What going on talking does to the cards of a conversation, on a phone and beside a mouse."""

    def cards(self, title, *names):
        task = self.take(title)
        for name in names:
            self.c.propose("elm", task, name, ["가", "나"], "가", "이유")
        self.s._run(lambda db, now: db.execute("UPDATE decisions SET at=at-60"))  # asked a while ago
        return task

    def room(self, width):
        page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.fail(e))
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer textarea").wait_for()
        return page

    def write(self, page, text):
        page.locator(".composer textarea").fill(text)
        page.locator(".composer").get_by_role("button", name="보내기").click()
        page.locator(".bubble", has_text=text).last.wait_for()

    def pick(self, page, card, option):
        page.locator(f"#ask-{card} button.option", has=page.get_by_text(option, exact=True)).click()

    def test_new_words_end_the_cards_they_are_about_and_only_a_new_card_counts(self):
        for n, width in enumerate((390, 1440)):
            with self.subTest(width=width):
                task = self.cards(f"숙소 {n}", "어디로?", "조식?")
                first, second = (d["id"] for d in self.c.task(task)["decisions"])
                page = self.room(width)
                page.locator(".tag.ends", has_text="보내면 ‘어디로?’ 선택 외 1개는 답 없이 끝나요").wait_for()
                self.write(page, f"더 싼 데는 없어 {n}")
                for d in (first, second):
                    page.locator(f"#ask-{d} summary", has_text="답 없이 끝남").wait_for()
                self.assertEqual((page.locator("button.option").count(), page.locator(".tag.ends").count()), (0, 0))
                self.assertEqual([(d["status"], d["choice"]) for d in self.c.task(task)["decisions"]], [("expired", None)] * 2)
                self.assertEqual((self.c.task(task)["state"], self.c.task(task)["turn"]), ("open", 1))
                m = self.c.read("H-1", me="elm")["waiting"][-1]["id"]
                self.c.reply("elm", "H-1", [m], "찾아볼게요", "answered", task=task)
                new = self.c.withdraw("elm", first, "아직 정해야 해요", options=["가", "나"])["new"]["id"]
                self.c.withdraw("elm", second, "필요 없어졌어요", no_action=True)
                page.evaluate("refresh(true)")
                page.locator(f"#ask-{new}", has_text="앞선 요청이 답 없이 끝나서 새로 물었어요").wait_for()
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                self.pick(page, new, "나")
                page.locator("#toast", has_text="‘나’ 쪽으로 정하고").wait_for()
                self.assertEqual([d["choice"] for d in self.c.task(task)["decisions"]], [None, None, "나"])
                self.s._run(lambda db, now: db.execute("UPDATE messages SET handled_at=?,how='answered' WHERE handled_at IS NULL", (now,)))
                self.c.act(task, 1, "stop")
                page.close()

    def test_the_user_can_keep_a_card_while_talking(self):
        for n, width in enumerate((390, 1440)):
            with self.subTest(width=width):
                task = self.cards(f"숙소 {n}", "어디로?")
                card = self.c.task(task)["decisions"][0]["id"]
                page = self.room(width)
                page.locator(".composer textarea").fill("쓰던 말")
                page.locator(".tag.ends").get_by_role("button", name="그대로 두기").click()
                page.locator(".tag.ends", has_text="보내도 ‘어디로?’ 선택은 그대로 기다려요").wait_for()
                self.assertEqual(page.locator(".composer textarea").input_value(), "쓰던 말")
                box = page.locator(".tag.ends").bounding_box()
                self.assertLessEqual(box["x"] + box["width"], width)
                self.write(page, f"다른 얘긴데 날씨는 {n}")
                self.assertEqual(self.c.task(task)["decisions"][0]["status"], "open")
                self.pick(page, card, "가")
                page.locator("#toast", has_text="‘가’ 쪽으로 정하고").wait_for()
                self.s._run(lambda db, now: db.execute("UPDATE messages SET handled_at=?,how='answered' WHERE handled_at IS NULL", (now,)))
                self.c.act(task, 1, "stop")
                page.close()

    def test_a_late_press_in_another_tab_and_in_an_open_dialog_does_nothing(self):
        task = self.cards("숙소", "어디로?")
        review = self.result("보고서", "요약", judged=True)
        self.c.withdraw_request("elm", review, "다시 봄", 2, "보기", datetime.now(timezone.utc) + timedelta(hours=1))
        self.c.ask_report("elm", review, 3, "검수 없이 알려도 될까요?")
        self.s._run(lambda db, now: (db.execute("DROP TRIGGER IF EXISTS events_no_update"), db.execute("UPDATE events SET at=at-60")))
        page, other = self.room(1440), self.room(390)
        for p in (page, other):
            p.route("**/api/chats/**", lambda r: r.abort())  # neither hears of anything new
        other.get_by_role("button", name="검수 없이 받을 범위 고르기").click()
        other.locator("dialog label", has_text="이 결과 그대로").click()
        self.c.say("H-1", "숙소는 나중에", task), self.c.say("H-1", "보고서는 왜?", review)
        self.pick(page, "D-1", "가")
        page.locator("#toast", has_text="기록하지 않았습니다").wait_for()
        other.get_by_role("button", name="이 범위로 동의하기").click()
        other.locator("#toast").wait_for()
        self.assertIsNone(self.c.task(task)["decisions"][0]["choice"])
        self.assertIsNone((self.c.task(review).get("report_consent") or {}).get("granted"))
        for p in (page, other):
            p.unroute_all(behavior="ignoreErrors")

    def test_a_question_ends_and_what_was_being_written_is_kept(self):
        q = self.c.contact("elm", "question", "색", "무슨 색이 좋으세요?")["contact"]
        self.s._run(lambda db, now: db.execute("UPDATE contacts SET at=at-60"))
        page = self.room(390)
        page.locator(f"#ask-{q} textarea").fill("쓰던 답")
        self.write(page, "그건 왜 물어?")
        page.locator("details.gone", has_text="답 없이 끝남").wait_for()
        page.locator(".unsent", has_text="쓰던 답").wait_for()
        self.assertEqual((page.locator(f"#ask-{q}").count(), self.s.get(q)["status"]), (0, "expired"))
        new = self.c.contact("elm", "question", "색", "표의 색이에요. 무슨 색이 좋으세요?", replaces=q) if self.c.reply(
            "elm", "H-1", [self.c.read("H-1", me="elm")["waiting"][-1]["id"]], "표 때문이에요", "answered") else None
        page.evaluate("refresh(true)")
        page.locator(f"#ask-{new['contact']}", has_text="앞선 요청이 답 없이 끝나서 새로 물었어요").wait_for()
        page.locator(".unsent").get_by_role("button", name="대화에 메시지로 보내기").click()  # words kept from before end no card that came since
        page.locator(".bubble", has_text="쓰던 답").wait_for()
        self.assertEqual(self.s.get(new["contact"])["status"], "open")

    def test_words_that_may_be_about_either_task_ask_once_before_choosing(self):
        self.cards("숙소", "어디로?")
        other = self.cards("렌터카", "보험?")
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.room(width)
                page.locator(".tag.ends").get_by_role("button", name="그대로 두기").click()
                self.write(page, f"ㅇㅋ {width}")
                page.wait_for_timeout(300)
                self.assertEqual(page.locator(".rests").count(), 0)
                self.pick(page, "D-2", "가")
                page.locator("dialog", has_text="지금 정할까요?").get_by_role("button", name="취소").click()
                page.locator("dialog").wait_for(state="hidden")
                self.assertIsNone(self.c.task(other)["decisions"][0]["choice"])
                self.assertTrue(page.locator("#toast").is_hidden())
                page.close()
        page = self.room(390)
        self.pick(page, "D-2", "가")
        page.locator("dialog").get_by_role("button", name="이대로 정하기").click()
        page.locator("#toast", has_text="‘가’ 쪽으로 정하고").wait_for()
        self.assertEqual([self.c.task(t)["decisions"][0]["choice"] for t in ("T-1", other)], [None, "가"])

    def test_a_choice_on_an_old_screen_is_refused_and_the_new_card_shown(self):
        task = self.cards("숙소", "어디로?")
        page = self.room(1440)
        page.route("**/api/chats/**", lambda r: r.abort())  # this screen stops hearing of anything new
        m = self.c.say("H-1", "바다 쪽으로") and self.c.read("H-1", me="elm")["waiting"][-1]["id"]
        self.c.withdraw("elm", "D-1", "바다 쪽만", options=["다", "라"])
        self.c.reply("elm", "H-1", [m], "바꿨어요", "answered")
        page.unroute("**/api/chats/**")
        self.pick(page, "D-1", "가")
        page.locator("#toast", has_text="새 카드에서 골라 주세요").wait_for()
        page.locator("#ask-D-2 button.option").first.wait_for()
        self.assertEqual([d["choice"] for d in self.c.task(task)["decisions"]], [None, None])

    def test_what_is_said_of_a_result_reviews_nothing_but_has_the_buttons_under_it(self):
        for n, width in enumerate((390, 1440)):
            with self.subTest(width=width):
                task = self.take(f"발표 자료 {n}")
                self.s.done("elm", task, 1, "completed", "요약")
                time.sleep(1.1)  # said after the result was seen
                page = self.room(width)
                words = f"ㅇㅋ 근데 더 짧게 {n}"
                self.write(page, words)
                line = page.locator(".fate.review")
                line.wait_for()
                self.assertEqual(self.c.task(task)["view"], "review")
                self.assertEqual(line.get_by_role("button", name="수락하고 끝내기").count(), 1)
                line.get_by_role("button", name="고쳐 달라고 하기").click()
                box = page.locator(f"#ask-R-{task} textarea")
                self.assertEqual((box.input_value(), self.c.task(task)["view"]), (words, "review"))
                page.locator(f"#ask-R-{task}").get_by_role("button", name="고쳐 달라고 하기").click()
                page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                self.assertEqual([e["summary"] for e in self.c.task(task)["history"] if e.get("outcome") == "returned"], [words])
                line.wait_for(state="detached")
                page.close()

    def test_the_card_of_a_result_ends_on_every_screen_and_the_result_stays(self):
        for n, width in enumerate((344, 390, 1440)):
            with self.subTest(width=width):
                failed = n == 1
                task = self.take(f"발표 자료 {n}")
                self.c.done("elm", task, 1, "not_completed" if failed else "completed", "요약", check=["첫 장"])
                self.s._run(lambda db, now: (db.execute("UPDATE tasks SET handed_at=handed_at-60 WHERE id=?", (int(task[2:]),)), db.execute("DROP TRIGGER IF EXISTS events_no_update"), db.execute("UPDATE events SET at=at-60 WHERE ref=?", (task,))))
                page, other = self.room(width), self.room(1440)
                card, there = (p.locator(f"#ask-R-{task}") for p in (page, other))
                go = "다시 맡기기" if failed else "수락하고 끝내기"
                there.get_by_role("button", name=go).wait_for()
                other.route("**/api/chats/**", lambda r: r.abort())
                self.write(page, f"이건 왜 이래 {n}")
                ended_as_before(self.c, task)
                page.evaluate("refresh(true)")
                card.get_by_text(OVER).wait_for()
                self.assertEqual((page.get_by_role("button", name=go).count(), card.get_by_text("검수 대기").count()), (0, 1))
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                self.assertTrue(all(b.bounding_box()["x"] + b.bounding_box()["width"] <= width for b in card.get_by_role("button").all()))
                page.locator(".fate.review", has_text="답 없이 끝났어요").wait_for()
                if not failed:  # the other device has not heard of it yet
                    there.get_by_role("button", name=go).click()
                    other.locator("#toast", has_text="기록하지 않았습니다").wait_for()
                view = self.c.task(task)
                self.assertEqual((view["view"], view["state"], view["turn"], view["holder"], view["review_card"], view["summary"]), ("failed" if failed else "review", "open", 2, "user", None, "요약"))
                other.unroute("**/api/chats/**")
                other.evaluate("refresh(true)")
                there.get_by_text(OVER).wait_for()
                other.goto(self.url + "#chats")
                talk = other.locator(".branch-row:visible .num.talk")
                talk.wait_for()
                self.assertEqual((talk.inner_text(), talk.get_attribute("aria-label")), ("이야기 1", "이야기 중 1"))
                self.assertEqual(other.locator(".turn-assist:visible .turn-row").count(), 0)
                other.goto(self.url + f"#task/{task}")
                other.locator(".card.rests").get_by_text(OVER).wait_for()
                other.locator(".history b", has_text="검수 요청이 답 없이 끝났어요").wait_for()
                self.assertEqual(other.get_by_text("수락했어요").count(), 0)
                self.c.reply("elm", "H-1", [m["id"] for m in self.c.read("H-1")["waiting"]], "이래서요", "answered")
                for p in (page, other):
                    p.evaluate("refresh(true)")
                other.locator(".card.rests").get_by_text(OVER).wait_for()  # answered, and still nothing to press
                if n == 2:  # the assistant asks anew
                    self.c.reply("elm", "H-1", [], "이제 봐 주세요", "answered", task=task, review_action="request", review_turn=2)
                else:  # or the user does not wait for that
                    page.locator(f"#ask-R-{task}").get_by_role("button", name="새 카드로").click()
                for p in (page, other):
                    p.evaluate("refresh(true)")
                card.get_by_role("button", name=go).wait_for()
                card.get_by_text("앞선 요청이 답 없이 끝나서 새로 물었어요").wait_for()
                other.locator(".card.mine").get_by_role("button", name=go).wait_for()
                self.assertEqual(page.locator(".rests").count() + other.locator(".rests").count(), 0)
                if failed:
                    self.c.act(task, 2, "stop")
                else:
                    card.get_by_role("button", name=go).click()
                    page.locator("#toast", has_text="수락했어요").wait_for()
                    self.assertEqual((self.c.task(task)["view"], self.c.task(task)["result"]), ("done", "accepted"))
                other.close()
                page.close()

    def test_what_is_talked_over_stands_apart_from_what_goes_on(self):
        ids = self.grow("여행", ("숙소", "여행"), "일")
        soon = datetime.now(timezone.utc) + timedelta(hours=3)

        def work(chat, title, *cards, result=False, hours=3):
            self.c.say(ids[chat], title, cards=[])  # another request, about none of the cards there
            m = self.c.read(ids[chat])["waiting"][-1]["id"]
            task = self.c.reply("elm", ids[chat], [m], "네", "taking", title, "끝", soon)["task"]["id"]
            for card in cards:
                self.c.propose("elm", task, card, ["가", "나"], "가", "이유")
            if result:
                self.c.done("elm", task, 1, "completed", "요약", check=["볼 것"])
            return task
        choose, look = work("숙소", "방 고르기", "어디로?"), work("숙소", "후기 정리", result=True)
        work("숙소", "길 찾기")
        half, asked = work("일", "반만", "하나?", "둘?"), work("일", "되물음", "셋?")
        late, plain = work("일", "늦음", "넷?"), work("일", "검수만", result=True)
        mine = self.s.create_task("elm", "스스로 한 일", "목적", "끝", "elm", next_check=soon)["task"]["id"]
        self.c.propose("elm", mine, "다섯?", ["가", "나"], "가", "이유")
        self.s._run(lambda db, now: (db.execute("DROP TRIGGER IF EXISTS events_no_update"), db.execute("UPDATE decisions SET at=at-60"), db.execute("UPDATE events SET at=at-60"), db.execute("UPDATE tasks SET handed_at=handed_at-60"),
                                     db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now - 5 * 3600, int(late[2:])))))
        tasks = lambda: self.s._run(lambda db, now: [tuple(r) for r in db.execute("SELECT * FROM tasks")] + [tuple(r) for r in db.execute("SELECT id,choice FROM decisions")])
        for name in ("여행", "숙소", "일"):
            self.c.seen(ids[name], 1 << 40)
        before, screens = tasks(), [self.room(w) for w in (344, 390, 1440)]
        fresh = lambda page, at: (page.goto(self.url + at), page.evaluate("refresh(true)"), page.wait_for_timeout(150))

        def turn_titles(page):
            box = page.locator(".turn-assist:visible")
            if box.count() == 0:
                return []
            if box.locator("[data-turn-toggle][aria-expanded='false']").count():
                box.locator("[data-turn-toggle]").click()
            return sorted(box.locator(".turn-row strong").all_inner_texts())

        def stuck_titles(page):
            fold = page.locator(".diag-fold:visible")
            if fold.count() == 0:
                return []
            if fold.get_attribute("open") is None:
                fold.locator("> summary").click()
            return sorted(fold.locator(".g-stuck .row strong").all_inner_texts())

        for page in screens:  # 8 independent actions (6 decisions + 2 reviews) in My Turn; 1 stalled task separated into collapsed diagnostics
            fresh(page, "#chats")
            self.assertEqual(len(turn_titles(page)), 8)
            self.assertEqual(stuck_titles(page), ["늦음"])
        for task in (choose, look, late):
            self.c.say(self.c.task(task)["chat"], "이건 왜?", task)
            if task == look:
                ended_as_before(self.c, look)
        self.c.say(self.c.task(mine)["chat"], "이건 왜?", mine)
        cards = {d["title"]: d["id"] for t in (half, asked) for d in self.c.task(t)["decisions"]}
        self.c.ask(cards["하나?"], "무슨 말?"), self.c.ask(cards["셋?"], "무슨 말?")
        self.c.say(ids["일"], "ㅇㅋ")  # may be about any of several there
        for page in screens:
            width = page.viewport_size["width"]
            with self.subTest(width=width):
                fresh(page, "#chats")
                self.assertEqual(turn_titles(page), ["검수만", "둘?"])
                self.assertEqual(stuck_titles(page), ["늦음"])
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                fresh(page, "#chats" if width < 500 else f"#chat/{ids['숙소']}")
                branch = lambda name: page.locator(".branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{name}$")))
                said = lambda name: [(x.inner_text(), x.get_attribute("aria-label")) for x in branch(name).locator(".action-mark, .num.talk").all()]
                self.assertEqual([said(n) for n in ("숙소", "일", "여행")], [[("이야기 1", "이야기 중 1")], [("", "내 차례 2")], []])
                if width < 500:
                    branch("여행").locator(".arrow").click()
                    self.assertEqual(said("여행"), [("이야기 +1", "하위 이야기 중 1")])
                    branch("여행").locator(".arrow").click()
                    fresh(page, f"#chat/{ids['숙소']}")
                    self.assertEqual(page.locator("#strip").inner_text().strip(), "0/3")
                    page.locator("#strip").click()
                    self.assertIn("이야기 중 1", page.locator("#drop .steps-count").inner_text())
                page.evaluate(UNFOLD)
                self.assertEqual({t.locator("strong").inner_text(): t.locator(".badge").inner_text() for t in page.locator(".task:visible").all()}, {"방 고르기": "진행 중", "후기 정리": "이야기 중", "길 찾기": "진행 중"})
                # The review-awaiting step is todo; the two doing steps keep source order.
                # The attention grouping above still puts the conversation in its own group.
                steps = self.c.steps("elm", ids["숙소"])["steps"]
                self.assertEqual([(s["sequence"], s["status"]) for s in steps], [(1, "doing"), (1, "todo"), (1, "doing")])
                self.assertEqual(page.locator(".task:visible strong").all_inner_texts(), ["방 고르기", "길 찾기", "후기 정리"])
                page.locator(f"#ask-{self.c.task(choose)['decisions'][0]['id']} summary", has_text="답 없이 끝남").wait_for()
                self.assertEqual(page.locator(f"#ask-R-{look} .of-task .badge").inner_text(), "검수 대기")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
        screens[0].goto(self.url + "records")  # the same states there
        said = screens[0].locator("body").inner_text()
        for title, name in (("방 고르기", "진행 중"), ("되물음", "입력 필요"), ("후기 정리", "검수 대기"), ("길 찾기", "진행 중")):
            self.assertRegex(said, rf"{title}[^가-힣]*{name}|{name}[^가-힣]*{title}")
        self.assertEqual(tasks(), before)  # said, asked and looked at: not one row of the work is different
        self.c.reply("elm", ids["숙소"], [m["id"] for m in self.c.read(ids["숙소"])["waiting"]], "이래서요", "answered")
        self.c.reply("elm", self.c.task(mine)["chat"], [m["id"] for m in self.c.read(self.c.task(mine)["chat"])["waiting"]], "이래서요", "answered")
        for d in (self.c.task(choose)["decisions"][0], self.c.task(mine)["decisions"][0]):  # still needed: a new card for each
            self.c.withdraw("elm", d["id"], "아직 필요해요", options=["가", "나"])
        before = [x for x in tasks()]
        self.c.dismiss(next(m["id"] for m in self.c.show(ids["일"])["messages"] if m.get("asks_about") == cards["셋?"]))
        for page in screens:  # the decisions are back; the result waits until the assistant asks for it again
            fresh(page, "#chats")
            self.assertEqual(len(turn_titles(page)), 5)
            self.assertEqual(stuck_titles(page), ["늦음"])
        self.c.reply("elm", ids["숙소"], [], "이제 봐 주세요", "answered", task=look, review_action="request", review_turn=2)
        for page in screens:
            fresh(page, "#chats")
            self.assertEqual(len(turn_titles(page)), 6)
            self.assertEqual(stuck_titles(page), ["늦음"])
        self.assertEqual(tasks(), before)

    def test_a_review_among_several_ends_only_when_named(self):
        a, b = self.take("하나"), self.take("둘")
        for t in (a, b):
            self.c.done("elm", t, 1, "completed", "요약")
        time.sleep(1.1)
        page = self.room(1440)
        self.assertEqual(page.locator(".tag.ends").count(), 0)  # no words end a review
        self.write(page, "이건 왜?")
        page.wait_for_timeout(300)
        self.assertEqual(page.locator(".rests").count(), 0)
        page.locator(f"#own-{b} summary").click()
        page.locator(f"#own-{b}").get_by_role("button", name="이 작업에 대해 말하기").click()
        self.write(page, "둘은 왜?")
        ended_as_before(self.c, b)
        page.evaluate("refresh(true)")
        page.locator(f"#ask-R-{b}").get_by_text(OVER).wait_for()
        self.assertEqual(page.locator(".rests").count(), 1)
        box = page.locator(f"#ask-R-{a}")
        box.get_by_role("button", name="고쳐 달라고 하기").click()
        box.locator("textarea").fill("쓰던 글")
        self.c.say("H-1", "다른 기기에서", a)
        ended_as_before(self.c, a)
        page.evaluate("refresh(true)")
        page.locator(".bubble", has_text="다른 기기에서").wait_for()
        page.locator(".unsent", has_text="쓰던 글").wait_for()  # its card ended elsewhere: what was being written is kept, and nothing is sent
        box.get_by_text(OVER).wait_for()
        self.assertEqual((self.c.task(a)["turn"], self.c.task(b)["view"]), (2, "review"))

    def test_several_results_lead_to_the_list(self):
        for n in range(2):
            self.s.done("elm", self.take(f"일 {n}"), 1, "completed", "요약")
        time.sleep(1.1)
        page = self.room(390)
        self.write(page, "ㅇㅋ")
        page.locator("a.fate", has_text="검수할 결과 2개").click()
        page.locator(".turn-assist:visible .turn-row").first.wait_for()
        self.assertEqual(page.locator(".turn-assist:visible .turn-row").count(), 2)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Answered(Page):
    def test_what_was_taken_back_is_one_line_and_what_was_being_written_is_kept(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        for width in (1440, 390):
            with self.subTest(width=width):
                task = self.result(f"표 {width}", "표를 채움")
                q = self.c.contact("elm", "question", f"색 {width}", "무슨 색이 좋으세요?")["contact"]
                page = self.browser.new_context(viewport={"width": width, "height": 900}, has_touch=width < 500, is_mobile=width < 500).new_page()
                wrong = []
                page.on("pageerror", lambda e: wrong.append(str(e)))
                page.goto(self.url + "#chat/H-1")
                page.locator(f"#ask-{q} textarea").fill("쓰던 답")
                review = page.locator(f"#ask-R-{task}")
                review.get_by_role("button", name="고쳐 달라고 하기").click()
                review.locator("textarea").fill("쓰던 고칠 점")
                self.c.withdraw_request("elm", q, "다른 데서 확인함"), self.c.withdraw_request("elm", task, "빠진 것을 찾음", 2, "마저 채우기", soon)
                page.evaluate("refresh()")
                gone = page.locator("details.gone").filter(has_text=str(width))
                self.until(2, gone.count)
                self.assertEqual(sorted(gone.locator("summary span").all_inner_texts()), ["비서가 거둠", "비서가 검수 요청을 거둠"])
                self.assertEqual((page.locator(f"#ask-{q}").count(), review.count()), (0, 0))
                kept = page.locator("body").inner_text()
                self.assertTrue("쓰던 답" in kept and "쓰던 고칠 점" in kept)
                self.assertFalse(gone.get_by_text("무슨 색이 좋으세요?").is_visible())
                for i in range(2):
                    gone.nth(i).locator("summary").click()
                for words in ("무슨 색이 좋으세요?", "다른 데서 확인함", "표를 채움", "빠진 것을 찾음"):
                    self.assertTrue(gone.get_by_text(words).is_visible(), words)
                self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"))
                page.goto(self.url + f"#task/{task}")
                page.get_by_text("elm가 검수 요청을 거두고 이어서 하기로 했어요").wait_for()
                self.assertEqual(page.get_by_role("button", name="수락하고 끝내기").count(), 0)
                self.assertEqual(wrong, [])
                page.context.close()

    def test_the_steps_say_whose_words_an_answer_is(self):
        task = self.take("숙소")
        for i in (1, 2):
            self.c.contact("elm", "question", f"묻기 {i}", "몇 시?", ref=task)
        self.s.record_answer("elm", "C-1", "세 시"), self.s.record_answer("elm", "C-1", "네 시")
        self.c.answer("C-2", "다섯 시")
        page = self.browser.new_page()
        page.goto(self.url + f"#task/{task}")
        steps = page.locator(".history li").filter(has_text=re.compile("답"))
        steps.first.wait_for()
        self.assertEqual(steps.locator("b").all_inner_texts(), ["내가 답했어요", "elm가 전한 내 답을 고쳤어요", "elm가 내 답을 전했어요"])


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class AnsweredQuestion(Page):
    EVIL = "<img src=x onerror=alert(1)> **굵은** [나쁨](javascript:alert(1))"

    def test_an_answered_question_is_one_line_until_opened_and_has_no_buttons(self):
        for width in (1440, 390, 320):
            with self.subTest(width=width):
                q = self.c.contact("elm", "question", f"색 {width}", f"무슨 색이 좋으세요 {width}\n{self.EVIL}")["contact"]
                self.c.answer(q, "파랑")
                page = self.browser.new_context(viewport={"width": width, "height": 900}, has_touch=width < 500, is_mobile=width < 500).new_page()
                wrong = []
                page.on("pageerror", lambda e: wrong.append(str(e)))
                page.goto(self.url + "#chat/H-1")
                card = page.locator("details.answered").filter(has_text=f"무슨 색이 좋으세요 {width}")
                card.wait_for()
                self.assertEqual(card.count(), 1)
                self.assertFalse(card.evaluate("e => e.open"))
                self.assertIn("답: 파랑", card.locator("summary").inner_text())
                self.assertEqual((card.get_by_role("button").count(), card.locator("textarea").count()), (0, 0))
                self.assertEqual(page.locator(f"#ask-{q}").count(), 0)
                self.assertEqual(page.locator("img[src='x']").count(), 0)
                card.locator("summary").click()
                self.assertTrue(card.locator("strong", has_text="굵은").is_visible())
                self.assertTrue(card.get_by_text("<img src=x").is_visible())
                self.assertEqual(card.locator("a[href^='javascript']").count(), 0)
                self.assertTrue(card.locator(".led", has_text="파랑").is_visible())
                self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"))
                self.assertEqual(wrong, [])
                page.context.close()

    def test_a_completed_card_is_the_anchor_of_its_message_and_is_highlighted_when_targeted(self):
        q = self.c.contact("elm", "question", "색 앵커", "무슨 색이 좋으세요 앵커")["contact"]
        self.c.answer(q, "파랑")
        with closing(self.s._connect()) as db:
            message = db.execute("SELECT id FROM messages WHERE contact=? ORDER BY id LIMIT 1", (int(q.removeprefix("C-")),)).fetchone()[0]
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.addCleanup(page.close)
        page.goto(self.url + f"#chat/H-1/{message}")
        card = page.locator(f'li.asked[data-message="{message}"].target')
        card.wait_for()
        self.assertEqual(card.locator("details.answered").count(), 1)
        self.assertTrue(card.locator("details").evaluate("e => getComputedStyle(e).boxShadow") != "none")
        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"))


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Written(Page):
    """Messages are drawn as the Markdown they are written in; what is kept stays the text."""

    F = "`" * 3

    def setUp(self):
        super().setUp()
        self.c.say("H-1", "처음")

    def say(self, text, who="elm"):
        """In the database at once: what is drawn is looked at here, not how it is sent."""
        with closing(self.s._connect()) as db:
            now = int(time.time())
            ident = db.execute("INSERT INTO messages(chat,sender,text,at,handled_at,how) VALUES(1,?,?,?,?,'noted')", (who, text, now, now)).lastrowid
            db.commit()
        return ident

    def screen(self, width=1440, height=900):
        page = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 500, is_mobile=width < 500).new_page()
        self.asked, self.wrong = [], []
        page.on("request", lambda r: self.asked.append(r.url))
        page.on("pageerror", lambda e: self.wrong.append(str(e)))
        page.on("console", lambda m: m.type in ("error", "warning") and self.wrong.append(m.text))
        page.on("dialog", lambda d: (self.wrong.append("dialog"), d.dismiss()))
        page.goto(self.url + "#chat/H-1")
        page.locator(".bubble").first.wait_for()
        return page

    def html(self, page, *texts):
        """What each text becomes, by the very function the messages go through."""
        return page.evaluate("(texts) => texts.map((t) => bubble(t, () => {}).innerHTML)", list(texts))

    def test_every_form_that_is_drawn(self):
        self.say("x")
        page = self.screen()
        want = {
            "**굵게**는 *기울임*과 ***둘 다***": "<strong>굵게</strong>는 <em>기울임</em>과 <strong><em>둘 다</em></strong>",
            "__굵게__ _기울임_ **안에 *또* 있음**": "<strong>굵게</strong> <em>기울임</em> <strong>안에 <em>또</em> 있음</strong>",
            "**'따옴표'**를 **1%**는 **(괄호)**가": "<strong>'따옴표'</strong>를 <strong>1%</strong>는 <strong>(괄호)</strong>가",
            "`a*b*c` 와 ``x ` y``": "<code>a*b*c</code> 와 <code>x ` y</code>",
            "\\*별\\*": "*별*",
            "# 제목 ##": '<h2 class="md-head size-1">제목</h2>',
            "###### 작은 제목": '<h6 class="md-head size-3">작은 제목</h6>',
        }
        self.assertEqual(self.html(page, *want), list(want.values()))
        shape = lambda text: page.evaluate("""(t) => { const walk = (e) => [...e.children].filter((x) => /^(UL|OL|LI|TABLE|THEAD|TBODY|TR|TH|TD|PRE|H\\d)$/.test(x.tagName) || x.children.length).flatMap((x) => /^(DIV|SPAN)$/.test(x.tagName) ? walk(x) : [[x.tagName, walk(x)]]);
            return JSON.stringify(walk(bubble(t, () => {}))); }""", text).replace('"', "")
        self.assertEqual(shape("- 하나\n    - 둘\n        - 셋\n- 넷"), "[[UL,[[LI,[[UL,[[LI,[[UL,[[LI,[]]]]]]]]]],[LI,[]]]]]")
        self.assertEqual(shape("1. 하나\n   - 둘\n\n2. 셋"), "[[OL,[[LI,[[UL,[[LI,[]]]]]],[LI,[]]]]]")
        self.assertEqual(shape(f"- 하나\n  {self.F}\n  a\n    b\n  {self.F}\n- 둘"), "[[UL,[[LI,[[PRE,[]]]],[LI,[]]]]]")
        self.assertEqual(shape("|a|b|\n|-|-|\n|1|2|\n끝"), "[[TABLE,[[THEAD,[[TR,[[TH,[]],[TH,[]]]]]],[TBODY,[[TR,[[TD,[]],[TD,[]]]]]]]]]")
        seen = lambda text: page.evaluate("(t) => { const b = bubble(t, () => {}); main.append(b); const x = b.innerText; b.remove(); return x; }", text)
        self.assertEqual(seen("3. 셋\n5) 다섯\n5. 또"), "3. 셋\n5) 다섯\n5. 또", "the numbers are those that were written")
        self.assertEqual(seen(f"앞\n{self.F}py\n  x = '**아님**' # <b>\n\ny\n{self.F}\n뒤"), "앞\npy\n  x = '**아님**' # <b>\n\ny\n뒤")
        self.assertEqual(seen("|이름|값|\n|:-|-:|\n|a \\| b|<br>|더|"), "이름\t값\na | b\t<br>\t더", "nothing of a row is left out")
        self.assertEqual(self.wrong, [])

    def test_words_without_markdown_stay_as_they_are(self):
        self.say("x")
        page = self.screen()
        same = ["그냥 글\n\n\n  들여 쓴 줄\n끝 ", "3*4*5 = 60, 2**3**2, a * b * c", "snake_case_name, 한글_이름_파일, __init__.py", "*.py 와 *.js, src/**/*.ts, f(*args, **kwargs)", "2026. 12. 24. 출시\n12. 24. 출시",
                "#태그 #1 문제", "a | b | c", "C:\\temp\\new \\\\server", "값은 [1] 과 [x](y) 와 (z)", "---\n***\n- - -", "안 닫은 `코드 와 **굵게 와 [링크](", "&lt;b&gt; &#106;", "**", "`", "~~줄~~ 5~10개", "-5도, 1.5배", "|---|"]
        self.assertEqual(page.evaluate("(texts) => texts.filter((t) => { const b = bubble(t, () => {}); return b.children.length || b.textContent !== t; })", same), [])

    def test_nothing_written_is_run_or_fetched(self):
        evil = ["<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "**<svg/onload=alert(1)>**", '`<iframe src="https://evil.example">`', "# <a href=javascript:alert(1)>x</a>", "- <b onclick=alert(1)>x</b>",
                "|<img src=x onerror=alert(1)>|b|\n|-|-|\n|<style>*{display:none}</style>|c|", f"{self.F}<img src=x>\n<script>alert(1)</script>\n{self.F}", "![그림](https://evil.example/p.png)", "![](https://evil.example/q.png)",
                '[x](https://evil.example/"onmouseover="alert(1))', '[x](https://evil.example "a\' onclick=alert(1)")']
        for text in evil:
            self.say(text)
        page = self.screen()
        self.until(len(evil) + 1, page.locator(".bubble").count)
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.bubble *')].filter((e) => !/^(A|BUTTON|STRONG|EM|CODE|PRE|DIV|SPAN|UL|OL|LI|TABLE|THEAD|TBODY|TR|TH|TD|H[2-6])$/.test(e.tagName) || [...e.attributes].some((a) => /^on|^style$|^src/.test(a.name))).length"), 0)
        self.assertEqual([u for u in self.asked if not u.startswith(self.url)], [], "nothing is asked of anyone else")
        self.assertEqual(self.wrong, [])
        self.assertEqual(page.locator(".bubble", has_text="[그림]").locator("a").evaluate_all("(all) => all.map((a) => [a.textContent, a.href])"), [["그림", "https://evil.example/p.png"], ["https://evil.example/q.png"] * 2])
        policy = page.request.get(self.url).headers["content-security-policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe", policy)

    def test_only_addresses_that_can_be_trusted_are_links(self):
        self.say("x")
        page = self.screen()
        bad = ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "java&#115;cript:alert(1)", "java%73cript:alert(1)", "&#x6A;avascript:alert(1)", "\x01javascript:alert(1)", "java\u200bscript:alert(1)", "data:text/html,x", "vbscript:x", "file:///etc/passwd", "blob:https://a.example/x",
               "ftp://a.example", "//evil.example/x", "/\\evil.example", "\\\\evil.example", "https:evil.example", "https:///evil.example", "http://user:pw@evil.example", "https://bank.example@evil.example", "https://a.example/%0d%0aSet-Cookie", "https://a.example/%00", "https://a.example/\u202egpj",
               "https://a\\@evil.example", "https://", "/api/state", "/login", "../x", "#new/H-1", "#chat/H-1/../x", "#task/T-1x", "mailto:a@b.c", "intent://x", "https://[bad", "x"]
        texts = [f"[글]({u})" for u in bad] + [f"[글](<{u}>)" for u in bad]
        self.assertEqual(page.evaluate("(texts) => texts.filter((t) => { const b = bubble(t, () => {}); return b.querySelector('a') || b.textContent !== t; })", texts), [])
        self.assertEqual(page.evaluate("(all) => all.filter(safeLink)", bad), [])
        out = lambda *texts: page.evaluate("(texts) => texts.map((t) => { const b = bubble(t, () => {}); return [b.textContent, ...[...b.querySelectorAll('a')].flatMap((a) => [a.getAttribute('href'), a.target, a.rel])]; })", list(texts))
        away, own = ["_blank", "noopener noreferrer"], ["", ""]
        self.assertEqual(out("[글](https://a.example/b_(c)?d=1&e=2#f)", '[글](http://a.example "이름")', "[글](https://한글.example/길)", "[**굵은** 글](HTTPS://A.example)"), [
            ["글", "https://a.example/b_(c)?d=1&e=2#f", *away], ["글", "http://a.example/", *away], ["글", "https://xn--bj0bj06e.example/%EA%B8%B8", *away], ["굵은 글", "https://a.example/", *away]])
        self.assertEqual(out("[일](#task/T-12)", "[말](#chat/H-1/3)", "[기록](/T-3)", f"[말]({self.url}#chat/H-1)"), [["일", "#task/T-12", *own], ["말", "#chat/H-1/3", *own], ["기록", "/T-3", *own], ["말", "#chat/H-1", *own]])
        self.assertEqual(out("https://a.example/b에서 (https://a.example/c_(d)). **https://a.example** https://a.example/한글 xhttps://a.example"), [
            ["https://a.example/b에서 (https://a.example/c_(d)). https://a.example https://a.example/한글 xhttps://a.example", "https://a.example/b", *away, "https://a.example/c_(d)", *away, "https://a.example/", *away]])
        self.assertEqual(out("[https://bank.example](https://evil.example/x)", "[bank.example](https://evil.example)", "[a.example/b](https://a.example/b)")[0][0], "https://bank.example (evil.example)", "an address that is another one says so")
        self.assertEqual([x[0] for x in out("[bank.example](https://evil.example)", "[a.example/b](https://a.example/b)")], ["bank.example (evil.example)", "a.example/b"])

    def test_the_longest_and_worst_message_is_drawn_at_once(self):
        self.say("x")
        page = self.screen()
        parts = ["*", "_a ", "*a ", "**a *b ", "[", "[a](", "[[a]", "[a](b(", "`", "` `` ", "!", "| ", "|a", "- ", "  ", "\n", "\n ", "\n- ", "\n|-", "# ", "#", "\\", "https://", "https://a.example/) ", ")", "<b>", "1. ", "\t", "***a** ", "[a](https://a.example)", "**a**", "a_", "~~~\n", "[a](b \"", "&#x"]
        slow = page.evaluate("""(parts) => parts.flatMap((p) => ["", "a", "# ", "- ", "|a|b|\\n|-|-|\\n", "[", "`"].map((head) => {
            const text = (head + p.repeat(20000)).slice(0, 19998) + " x", from = performance.now(), b = bubble(text, () => {});
            return [head + p, Math.round(performance.now() - from), b.textContent.length > 0]; })).filter(([, ms, there]) => ms > 400 || !there)""", parts)
        self.assertEqual(slow, [])
        deep = "\n".join("  " * i + "- 층" + str(i) for i in range(120))
        self.assertEqual(page.evaluate("(t) => { const b = bubble(t, () => {}); return [b.querySelectorAll('ul').length, b.textContent.includes('층119')]; }", deep), [8, True])
        wide = "|" + "a|" * 60 + "\n|" + "-|" * 60
        self.assertEqual(page.evaluate("(t) => { const b = bubble(t, () => {}); return [b.children.length, b.textContent === t]; }", wide), [0, True])
        self.assertEqual(self.wrong, [])

    def test_strong_words_stand_out_even_in_a_font_without_bold(self):
        self.say("# 제목 **안**\n한글 강조 Normal **한글 강조 Normal** *기울임* `코드` **[글](https://a.example)**\n\n|이름|\n|-|\n|값|")
        ink = '''async (data) => { const i = new Image(); i.src = "data:image/png;base64," + data; await i.decode(); const c = document.createElement("canvas"); c.width = i.width; c.height = i.height;
          const x = c.getContext("2d"); x.drawImage(i, 0, 0); let sum = 0; for (const [n, v] of x.getImageData(0, 0, c.width, c.height).data.entries()) sum += n % 4 < 3 ? 255 - v : 0; return sum; }'''
        for width in (1440, 390):
            with self.subTest(width=width):
                page = self.screen(width)
                page.locator(".bubble strong").first.wait_for()
                stroke = lambda where: page.locator(where).last.evaluate("(e) => parseFloat(getComputedStyle(e).webkitTextStrokeWidth)")
                self.assertGreater(stroke(".bubble strong"), 0)
                self.assertEqual({where: stroke(where) for where in (".bubble", ".md-head", ".md-head strong", ".bubble em", ".bubble code", ".bubble td", ".bubble th", ".chat-row strong")}, dict.fromkeys((".bubble", ".md-head", ".md-head strong", ".bubble em", ".bubble code", ".bubble td", ".bubble th", ".chat-row strong"), 0))
                self.assertTrue(page.locator(".bubble strong a").evaluate("(e) => getComputedStyle(e).webkitTextStrokeColor === getComputedStyle(e).color"))
                page.evaluate('''() => { const b = document.createElement("div"); b.className = "bubble"; b.style.cssText = "position: fixed; inset: 0 auto auto 0; z-index: 99; width: 300px; padding: 0; background: #fff";
                  for (const [id, tag] of [["plain", "span"], ["thick", "strong"]]) { const line = document.createElement("div"), e = document.createElement(tag); line.id = id; e.style.fontWeight = 400; e.textContent = "한글 강조 Normal"; line.append(e); b.append(line); }
                  document.body.append(b); }''')  # 400: what is left where a font has no bold
                blank = page.context.new_page()  # the page itself lets no such image in
                plain, thick = (blank.evaluate(ink, base64.b64encode(page.locator(where).screenshot()).decode()) for where in ("#plain", "#thick"))
                self.assertGreater(thick, plain * 1.25)
                wide = lambda where: page.locator(where).evaluate("(e) => e.firstChild.getBoundingClientRect().width")
                self.assertEqual(wide("#plain"), wide("#thick"))  # no line breaks elsewhere because of it
                self.assertEqual(self.wrong, [])

    def test_the_box_of_a_table_is_as_wide_as_the_table(self):
        long = "회의실에 두고 함께 쓰는 장비이며 충전기까지 포함한 가격"
        self.say(f"앞에 있는 조금 긴 문장입니다. 표보다 넓어야 합니다. 그래야 상자가 보입니다.\n\n|항목|상태|\n|-|-:|\n|일반|1|\n|짧은 줄|\n|a|2|넘침|\n\n|{'|'.join('가나다라' for _ in range(20))}|\n|{'-|' * 20}\n\n|이름|설명|\n|-|-|\n|a|{long}|")
        for width in (1440, 390):
            with self.subTest(width=width):
                page = self.screen(width)
                page.locator(".md-table").first.wait_for()
                small, wide, told = page.evaluate("[...document.querySelectorAll('.md-table')].map((e) => [e.clientWidth, e.firstChild.offsetWidth, e.parentElement.clientWidth, e.scrollWidth])")
                self.assertAlmostEqual(small[0], small[1], delta=1)
                self.assertLess(small[0], small[2] - 40)
                self.assertGreater(wide[3], wide[0])
                self.assertLessEqual(wide[0], wide[2])
                self.assertEqual(told[0], told[3], "two columns fit a phone")
                first = page.locator(".md-table").first
                self.assertEqual(first.evaluate("(e) => [...e.querySelectorAll('tr')].map((x) => x.childElementCount === 3 || Math.abs(parseFloat(getComputedStyle(x.lastChild, '::after').width) - e.firstChild.offsetWidth) < 1.5)"), [True] * 4, "every row is drawn to the end")
                self.assertEqual(first.evaluate("(e) => { const [a, b, , d] = [...e.querySelectorAll('tr')].map((x) => x.children[1]?.getBoundingClientRect().right); return Math.abs(a - b) < 1 && Math.abs(b - d) < 1; }"), True, "a short row stays under its own columns")
                self.assertEqual((first.get_by_role("columnheader").count(), first.get_by_role("cell").count()), (2, 6))
                self.assertEqual(first.locator("tbody tr").first.locator("td").nth(1).evaluate("(e) => getComputedStyle(e).textAlign"), "right")
                self.assertGreater(page.locator(".md-table .long").bounding_box()["width"], 130)

    def test_a_block_of_code_is_copied_as_it_was_written_and_only_when_asked(self):
        code = "def f():\n\tx = '**a**'  # <b>  \n\n    return x"
        inner = "all:\n\techo 'hi'  \n  \n    done"
        self.say(f"# 앞 `줄 안`\n{self.F}python\n{code}\n{self.F}\n- 목록\n" + "\n".join("  " + x for x in f"{self.F}\n{inner}\n{self.F}".split("\n")) + f"\n\n{self.F}\n{self.F}")
        spy = "(() => { window.put = []; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t) => { if (window.no) throw new Error('no'); put.push(t); } } }); })()"
        for width in (1440, 390):
            with self.subTest(width=width):
                page = self.screen(width)
                page.locator(".md-copy").first.wait_for()
                page.evaluate(spy)
                buttons = page.locator(".md-copy")
                self.assertEqual(buttons.count(), 2, "one for each block with something in it, none in a line")
                self.assertEqual(page.get_by_role("button", name="코드 복사").count(), 2)
                page.locator(".composer textarea").fill("쓰는 중")
                page.locator(".md-code").first.click()
                page.locator(".md-bar").first.click(position={"x": 5, "y": 5})
                self.assertEqual(page.evaluate("put"), [])
                before = page.locator(".picked").count(), page.locator(".scroll").last.evaluate("(e) => e.scrollTop")
                (buttons.first.tap if width < 500 else buttons.first.click)()
                self.until([code], lambda: page.evaluate("put"))
                self.assertEqual(page.locator("#toast").inner_text(), "코드를 복사했어요.")
                buttons.nth(1).focus()
                page.keyboard.press("Enter")
                page.keyboard.press("Space")
                self.until([code, inner, inner], lambda: page.evaluate("put"))
                self.assertEqual((page.locator(".picked").count(), page.locator(".scroll").last.evaluate("(e) => e.scrollTop")), before, "nothing else opens or moves")
                self.say(f"새 말 {width}")
                page.evaluate("refresh()")
                page.locator(".bubble", has_text=f"새 말 {width}").wait_for()
                self.assertTrue(page.evaluate("document.activeElement === document.querySelectorAll('.md-copy')[1]"), "the keyboard stays where it was")
                self.assertEqual(page.locator(".composer textarea").input_value(), "쓰는 중")
                page.evaluate("window.no = true")
                buttons.first.click()
                page.locator("#toast", has_text="복사하지 못했어요").wait_for()
                self.assertEqual(page.evaluate("[put.length, String(getSelection())]"), [3, code])
                self.assertGreaterEqual(buttons.first.bounding_box()["height"], 43 if width < 500 else 30)
                self.assertEqual(self.wrong, [])

    def test_a_message_of_nothing_but_code_can_be_copied_both_ways(self):
        text = f"{self.F}\na  b\n{self.F}"
        self.say(text)
        page = self.screen()
        copy = "(where) => { getSelection().selectAllChildren(document.querySelector(where)); const e = new ClipboardEvent('copy', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true }); document.querySelector(where).dispatchEvent(e); return [e.defaultPrevented, e.clipboardData.getData('text/plain'), String(getSelection()).trim()]; }"
        page.locator(".md-code").wait_for()
        self.assertEqual(page.evaluate(copy, ".message:last-child .bubble"), [True, text, "a  b"])
        self.assertEqual(page.evaluate(copy, ".md-code code"), [False, "", "a  b"])

    def test_only_the_table_and_the_code_move_sideways(self):
        self.say(f"아래를 보세요. {'가나다라' * 60}\n{'x' * 300}\n\n|{'|'.join(f'긴 제목 {i}' for i in range(12))}|\n|{'-|' * 12}\n|{'|'.join('값 ' + 'ab' * i for i in range(12))}|\n\n{self.F}\n{'code ' * 80}\n{self.F}\n- 목록 안\n  {self.F}\n  {'y' * 400}\n  {self.F}")
        for width in (1440, 344):
            with self.subTest(width=width):
                page = self.screen(width)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth && [...document.querySelectorAll('.scroll')].every((e) => e.scrollWidth <= e.clientWidth)"))
                self.assertEqual(page.evaluate("[...document.querySelectorAll('.md-wide')].map((e) => e.scrollWidth > e.clientWidth)"), [True] * 3)
                self.assertTrue(page.evaluate("[...document.querySelectorAll('.bubble')].every((b) => { const r = b.getBoundingClientRect(); return r.right <= innerWidth && [...b.querySelectorAll('.md-text, .md-wide, li')].every((x) => x.getBoundingClientRect().right <= r.right + 1); })"))
                table = page.get_by_role("group", name="표")
                table.focus()
                page.keyboard.press("ArrowRight")
                self.until(True, lambda: table.evaluate("(e) => e.scrollLeft > 0"))
                page.wait_for_timeout(300)
                left = table.evaluate("(e) => e.scrollLeft")
                self.say(f"새 말 {width}")
                page.evaluate("refresh()")
                page.locator(".bubble", has_text=f"새 말 {width}").wait_for()
                self.assertEqual(table.evaluate("(e) => [e.scrollLeft, e === document.activeElement]"), [left, True], "it stays where it was when something new comes")

    def test_headings_lists_and_tables_are_what_they_are_for_a_screen_reader(self):
        self.say("# 큰 제목\n- 하나\n- 둘\n\n|이름|값|\n|-|-|\n|a|1|")
        page = self.screen()
        b = page.locator(".bubble").last
        self.assertEqual([b.get_by_role("heading", level=2).inner_text(), b.get_by_role("listitem").count(), b.get_by_role("columnheader").count(), b.get_by_role("cell").count()], ["큰 제목", 2, 2, 2])
        self.assertEqual(page.get_by_role("heading", level=1).count(), 1)

    def test_what_is_kept_sent_and_quoted_stays_the_text(self):
        text = "**굵게** [글](https://a.example)\n- `코드`"
        ident = self.say(text)
        page = self.screen()
        self.assertEqual(page.evaluate("api('chats/H-1').then((d) => d.messages.at(-1).text)"), text)
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT text FROM messages WHERE id=?", (ident,)).fetchone()[0], text)
        bubble = page.locator(".bubble").last
        self.assertEqual(bubble.locator("strong").inner_text(), "굵게")
        bubble.click(position={"x": 5, "y": 5})
        self.assertEqual(page.locator(".picked").count(), 1)
        page.get_by_role("button", name="갈래로 이어가기").last.click()
        self.assertIn("**굵게** [글](https://a.example)", page.locator("dialog").inner_text())
        page.goto("about:blank")
        page.goto(f"{self.url}#chat/H-1/{ident}")
        page.locator(".target .bubble strong").wait_for()

    def test_copying_a_whole_message_gives_the_text_and_a_part_what_is_seen(self):
        text = "# 제목\n**굵게** 씀\n1. 하나\n2. 둘"
        self.say(text)
        page = self.screen()
        copied = """(pick) => { const b = [...document.querySelectorAll('.bubble')].at(-1), s = getSelection(), r = document.createRange(); r.selectNodeContents(pick ? b.querySelector(pick) : b); s.removeAllRanges(); s.addRange(r);
            const e = new ClipboardEvent('copy', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true }); b.dispatchEvent(e); return [e.defaultPrevented, e.clipboardData.getData('text/plain'), String(s)]; }"""
        self.assertEqual(page.evaluate(copied, None)[:2], [True, text])
        self.assertEqual(page.evaluate(copied, "ol"), [False, "", "1. 하나\n2. 둘"])
        page.locator(".composer textarea").fill("쓰는 중")
        page.keyboard.press("ControlOrMeta+a")
        self.assertFalse(page.evaluate("(() => { const e = new ClipboardEvent('copy', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true }); document.activeElement.dispatchEvent(e); return e.defaultPrevented; })()"))

    def test_a_link_leads_away_and_does_not_open_what_can_be_done(self):
        self.say("[일로](#chats) 그리고 [밖](https://a.invalid/x)")
        page = self.screen(344, 800)
        page.context.route("https://a.invalid/**", lambda r: r.fulfill(body="밖"))
        with page.context.expect_page() as other:
            page.get_by_role("link", name="밖").tap()
        self.assertIsNone(other.value.evaluate("opener"))
        self.assertEqual(page.locator(".picked").count(), 0)
        page.locator(".bubble").last.tap(position={"x": 4, "y": 4})
        self.assertEqual(page.locator(".picked").count(), 1)
        page.get_by_role("link", name="일로").tap()
        self.until("#chats", lambda: page.evaluate("location.hash"))


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class CardsWritten(Page):
    """The body of a card the user answers is drawn like a message. Its title, options and buttons stay as they were written, and so does what is kept."""

    F = "`" * 3
    MD = "**강조**한 [링크](https://a.invalid/x)와 `코드`"
    EVIL = "<img src=x onerror=alert(1)> [나쁨](javascript:alert(1)) [자료](data:text/html,x) [자격](https://u:p@a.invalid/) ![그림](file:///etc/passwd) <script>alert(2)</script>"
    KOREAN = "https://a.invalid/위키/한글"
    WIDE = f"|{'|'.join(f'긴 제목 {i}' for i in range(10))}|\n|{'-|' * 10}\n|{'|'.join('값 ' + 'ab' * i for i in range(10))}|\n\n{F}\n{'code ' * 80}\n{F}"

    LONG = f"{F}\n{'x' * 56}\n{F}"  # what fits into the hundred letters of a thing to check

    engines, fits = AskedAgain.engines, AskedAgain.fits

    def setUp(self):
        super().setUp()
        later = datetime.now(timezone.utc) + timedelta(hours=2)
        self.reviewed = self.take("검수")
        self.handed_in("elm", self.reviewed, 1, "completed", f"{self.MD}\n둘째 줄\n\n{self.WIDE}", [self.EVIL, self.KOREAN, "**굵은** 근거", self.WIDE],
                    check=[self.MD, "`a < b` 인지", self.LONG], accept_if=self.MD)
        self.decided, self.asked, self.plain, self.gone, self.dropped = (self.take(x) for x in ("결정", "질문", "평문", "거둔 질문", "거둔 결정"))
        self.c.propose("elm", self.decided, "**제목**은 그대로", ["`가`안", "**나**안"], "`가`안", f"{self.MD}\n\n{self.WIDE}")
        self.c.contact("elm", "question", "**주제**", f"{self.MD}\n- 하나\n- 둘", ref=self.asked)
        self.c.contact("elm", "question", "시각", "몇 시에 볼까요", ref=self.plain)
        self.c.contact("elm", "question", "거둘 것", self.MD, ref=self.gone)
        self.c.propose("elm", self.dropped, "거둘 결정", ["가", "나"], "", self.MD)
        shown = self.c.show("H-1")
        self.question = {q["ref"]: q["id"] for q in shown["questions"]}
        self.decision = {d["task"]: d["id"] for d in shown["decisions"]}
        self.c.withdraw_request("elm", self.question[self.gone], f"{self.MD} 때문")
        self.c.withdraw("elm", self.decision[self.dropped], f"{self.MD} 때문")
        self.consented = self.take("동의", judged=True)
        self.c.done("elm", self.consented, 1, "completed", f"{self.MD}\n\n{self.WIDE}", [self.KOREAN, "**굵은** 근거", self.WIDE])
        self.c.withdraw_request("elm", self.consented, f"{self.MD} 때문", 2, "확인", later)
        self.c.ask_report("elm", self.consented, 3, f"{self.MD}만 알려도 될까요\n\n{self.WIDE}")
        self.finished = self.take("끝남")
        self.handed_in("elm", self.finished, 1, "completed", self.MD, [PROOF])
        self.c.act(self.finished, 2, "accept", despite=[])

    def at(self, browser, width, where):
        context = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500)
        outside = lambda route: route.continue_() if route.request.url.startswith(self.url) else (self.wrong.append(route.request.url), route.abort())
        context.route("**/*", outside)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.wrong.append(str(e)))
        page.on("dialog", lambda d: (self.wrong.append("a dialog of the browser"), d.dismiss()))
        page.goto(self.url + where)
        return page

    def drawn(self, box):
        """MD as it should look, once, in this body."""
        self.assertEqual(box.locator("strong").first.inner_text(), "강조")
        link = box.get_by_role("link", name="링크").first
        self.assertEqual([link.get_attribute(a) for a in ("href", "target", "rel")], ["https://a.invalid/x", "_blank", "noopener noreferrer"])
        self.assertEqual(box.locator("code").first.inner_text(), "코드")
        self.assertNotIn("**", box.inner_text())

    def inside(self, page):
        """Nothing but what words are drawn with, no address that runs or reads anything, and nothing wider than its card."""
        self.assertEqual(page.evaluate("""[...document.querySelectorAll('.prose *')].filter((e) => !/^(A|BUTTON|STRONG|EM|CODE|PRE|DIV|SPAN|UL|OL|LI|TABLE|THEAD|TBODY|TR|TH|TD|H[2-6])$/.test(e.tagName)
            || [...e.attributes].some((a) => /^on|^style$|^src/.test(a.name))).length"""), 0)
        self.assertEqual(page.evaluate("[...document.querySelectorAll('main a, dialog a')].map((a) => a.href).filter((x) => !/^https?:/.test(x) || new URL(x).username)"), [])
        self.assertEqual(page.evaluate("""[...document.querySelectorAll('.decide, .consent, .card, dialog[open]')].filter((c) => c.checkVisibility()).flatMap((c) => [...c.querySelectorAll('.prose, .md-wide')]
            .filter((x) => x.checkVisibility() && x.getBoundingClientRect().right > c.getBoundingClientRect().right + 1).map((x) => x.textContent.slice(0, 40)))"""), [])
        self.assertEqual(page.evaluate("""[...document.querySelectorAll('main .scroll, dialog[open], dialog[open] form')].filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.tagName + ' ' + e.scrollWidth + '>' + e.clientWidth)"""), [],
                         "what is wide moves by itself and widens nothing around it")
        self.fits(page)

    def test_the_body_of_every_card_is_drawn_and_nothing_else_of_it(self):
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    self.wrong = []
                    page = self.at(browser, width, "#chat/H-1")
                    card = page.locator(f"#ask-{self.question[self.asked]}")
                    body = card.locator(".prose")
                    self.drawn(body)
                    self.assertEqual(body.locator("li").all_inner_texts(), ["• 하나", "• 둘"])
                    self.assertEqual(page.locator(f"#ask-{self.question[self.plain]} h3").inner_text(), "몇 시에 볼까요")

                    card = page.locator(f"#ask-{self.decision[self.decided]}")
                    self.assertEqual(card.locator("h3").inner_text(), "**제목**은 그대로")
                    self.assertEqual(card.locator(".option > span").all_inner_texts(), ["`가`안", "**나**안"])
                    self.drawn(card.locator(".prose"))
                    self.assertEqual((card.locator(".md-table").count(), card.locator(".md-code").count()), (1, 1))

                    for summary in ("거둘 것", "거둘 결정"):
                        past = page.locator("details.made", has=page.locator("summary", has_text=summary))
                        past.locator("summary").first.click()
                        self.drawn(past.locator(".prose").first)
                        why = past.locator(".led")
                        self.drawn(why)
                        self.assertRegex(why.inner_text(), "거뒀어요: 강조한 링크와 코드 때문$")

                    card = page.locator(f"#ask-R-{self.reviewed}")
                    checks = card.locator(".check")
                    self.drawn(checks.first.locator("li").first)
                    self.assertEqual(checks.first.locator("ol").evaluate("(e) => [e.children.length, getComputedStyle(e).listStyleType]"), [3, "decimal"])
                    self.drawn(checks.nth(1))
                    card.locator("summary", has_text="자세히 보기").click()
                    evidence = card.locator(".evidence")
                    self.drawn(evidence.locator("p.prose, div.prose").first)
                    self.assertIn("둘째 줄", evidence.inner_text())
                    self.assertIn("<img src=x onerror=alert(1)> [나쁨](javascript:alert(1)) [자료](data:text/html,x)", evidence.inner_text())
                    self.assertIn("<script>alert(2)</script>", evidence.inner_text())
                    korean = evidence.get_by_role("link", name=self.KOREAN)
                    self.assertEqual(korean.get_attribute("href"), "https://a.invalid/%EC%9C%84%ED%82%A4/%ED%95%9C%EA%B8%80")
                    self.assertEqual(evidence.locator("li strong").inner_text(), "굵은")

                    consent = page.get_by_role("region", name=re.compile("‘동의’ 검수 없이 보고받기 동의"))
                    self.drawn(consent.locator(".request .prose"))
                    self.inside(page)
                    consent.get_by_role("button", name="검수 없이 받을 범위 고르기").click()
                    dialog = page.locator("dialog[open]")
                    dialog.locator(".evidence").wait_for()
                    self.drawn(dialog.locator(".evidence > .prose"))
                    self.assertEqual(page.evaluate("[document.activeElement.name, document.querySelectorAll('dialog input:checked').length]"), ["scope", 0])
                    self.inside(page)
                    dialog.get_by_role("button", name="동의하지 않기").click()

                    page.goto(self.url + f"#task/{self.finished}")
                    self.drawn(page.locator(".card .prose"))
                    self.inside(page)
                    page.goto(self.url + "#chats")
                    page.locator(".chats:visible").wait_for()
                    alone = """(text) => { const card = questionAlone({ question: { id: 'C-999', by: 'elm', text, at: state.now, ref: 'T-1' } }), body = card.querySelector('h2.prose');
                        return ['strong', 'code'].map((x) => body.querySelector(x).textContent).concat(body.querySelector('a').getAttribute('href')); }"""  # a question no conversation has
                    self.assertEqual(page.evaluate(alone, self.MD), ["강조", "코드", "https://a.invalid/x"])
                    self.assertEqual(self.wrong, [])
                    page.context.close()

    def test_copying_redrawing_and_choosing_work_as_before(self):
        self.wrong = []
        page = self.at(self.browser, 390, "#chat/H-1")
        card = page.locator(f"#ask-{self.decision[self.decided]}")
        card.locator(".md-code").wait_for()
        copied = """([where, part]) => { const b = document.querySelector(where), s = getSelection(), r = document.createRange(); r.selectNodeContents(part ? b.querySelector(part) : b); s.removeAllRanges(); s.addRange(r);
            const e = new ClipboardEvent('copy', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true }); b.dispatchEvent(e); const out = [e.defaultPrevented, e.clipboardData.getData('text/plain')]; s.removeAllRanges(); return out; }"""
        where = f"#ask-{self.question[self.asked]} .prose"
        self.assertEqual(page.evaluate(copied, [where, None]), [True, f"{self.MD}\n- 하나\n- 둘"])
        self.assertEqual(page.evaluate(copied, [where, "strong"]), [False, ""])
        code = card.locator(".md-code")
        code.evaluate("(e) => { e.scrollLeft = 120; }")
        self.c.contact("elm", "notice", "새 소식", "새 말")  # the assistant's: words of the user could rest the decision
        page.locator(".bubble", has_text="새 말").wait_for(state="attached", timeout=15000)
        self.assertEqual(code.evaluate("(e) => e.scrollLeft"), 120, "drawn again, the code stays where it was moved to")
        card.get_by_role("button", name="`가`안").click()
        page.locator("#toast", has_text="정하고 비서에게 전했어요").wait_for()
        self.assertEqual([d["choice"] for d in self.c.task(self.decided)["decisions"]], ["`가`안"])
        self.assertEqual(self.wrong, [])


class DropDown(Page):
    """Where there is no room beside a conversation, its tasks come down from the line that opens them."""
    names = {"elm", "lark"}

    def room(self, width, height=850):
        page = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 1000, is_mobile=width < 1000).new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.fail(e))
        page.goto(self.url + "#chat/H-1")
        page.locator("#strip").wait_for()
        return page

    def test_it_hangs_from_its_line_and_folds_up_every_way(self):
        for n in range(3):
            self.take(f"작업 {n}")
        for width in (344, 390, 820):
            with self.subTest(width=width):
                page = self.room(width)
                strip, drop = page.locator("#strip"), page.locator("#drop")
                page.wait_for_timeout(300)
                at = page.evaluate("document.querySelector('main .scroll').scrollTop")
                ways = (strip.click, lambda: page.keyboard.press("Escape"), lambda: page.locator(".veil").click(position={"x": 20, "y": page.locator("#drop").bounding_box()["height"] + 30}))
                for close in ways:
                    page.locator(".composer textarea").focus()
                    strip.click()
                    drop.wait_for()
                    line, box = strip.bounding_box(), drop.bounding_box()
                    self.assertLessEqual(abs(line["y"] + line["height"] - box["y"]), 1)
                    self.assertEqual((round(line["x"]), round(line["width"])), (round(box["x"]), round(box["width"])))
                    self.assertEqual((strip.get_attribute("aria-expanded"), "접기" in strip.inner_text()), ("true", True))
                    self.assertFalse(page.locator("dialog").is_visible())
                    close()
                    self.assertEqual((drop.count(), page.locator(".veil").count()), (0, 0))
                    self.assertEqual((strip.get_attribute("aria-expanded"), "펼치기" in strip.inner_text()), ("false", True))
                    self.assertEqual(page.evaluate("document.querySelector('main .scroll').scrollTop"), at)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                page.close()

    def test_many_long_ones_scroll_inside_and_stay_put_over_a_refresh(self):
        goal = "세 곳의 가격과 조건을 비교한 표를 만들어 보냄. " * 12
        for n in range(12):
            self.take(f"작업 {n}")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET done_when=?", (goal,)))
        page = self.room(390)
        page.locator("#strip").click()
        drop = page.locator("#drop")
        self.assertLess(drop.bounding_box()["y"] + drop.bounding_box()["height"], page.locator(".foot").bounding_box()["y"])
        self.assertLess(max(x.bounding_box()["height"] for x in page.locator("#drop .task").all()), 130)  # two lines of it
        first = page.locator("#drop .task").nth(5)
        first.locator("summary").click()
        first.locator("summary").focus()
        page.evaluate("document.getElementById('drop').scrollTop = 300")
        self.c.say("H-1", "새 말")
        page.locator(".bubble", has_text="새 말").wait_for(state="attached", timeout=15000)
        self.assertEqual(page.evaluate("[document.getElementById('drop').scrollTop, document.activeElement.textContent.includes('작업 5')]"), [300, True])
        self.assertTrue(first.evaluate("(e) => e.open"))
        page.goto(self.url + "#task/T-1")
        page.locator(".head h1", has_text="작업 0").wait_for()
        page.locator("summary", has_text="처음 맡긴 말").click()
        self.assertTrue(page.locator(".goal", has_text=goal.strip()).is_visible())  # all of it is still there

    def test_each_task_says_what_it_is_for(self):
        plain = self.take("짧은 제목")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET done_when='표 세 개를 채워 보냄',goal='ㄱㄱ' WHERE id=?", (int(plain[2:]),)))
        self.c.give("elm", "거실 전구가 나갔어. 맞는 것을 찾아서 주문 전에 알려 줘", "전구")
        self.c.give("elm", "같은 말", "같은 말")
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 900})
                page.goto(self.url + "#chat/H-1")
                if width == 390:
                    page.locator("#strip").click()
                page.locator(".task:visible").first.wait_for()
                said = {t.locator("strong").inner_text(): t.locator(".aim").all_inner_texts() for t in page.locator(".task:visible").all()}
                self.assertEqual(said, {"짧은 제목": ["목표 표 세 개를 채워 보냄"], "전구": ["맡긴 말 거실 전구가 나갔어. 맞는 것을 찾아서 주문 전에 알려 줘"], "같은 말": []})
                page.goto(self.url + f"#task/{plain}")
                self.assertEqual(page.locator(".aim.whole").inner_text(), "목표 표 세 개를 채워 보냄")
                page.close()

    def test_it_leads_to_the_cards_and_the_words_below(self):
        task = self.take("숙소")
        self.c.propose("elm", task, "어디로?", ["가", "나"], "가", "이유")
        done = self.take("발표")
        self.s.done("elm", done, 1, "completed", "요약")
        for button, focus in (("고르기", "ask-D-1"), ("확인하기", f"ask-R-{done}")):
            page = self.room(390)
            page.locator("#strip").click()
            page.locator("#drop .task", has=page.get_by_role("button", name=button, exact=True, include_hidden=True)).locator("summary").click()
            page.locator("#drop").get_by_role("button", name=button, exact=True).click()
            self.assertEqual((page.locator("#drop").count(), page.evaluate("document.activeElement.id")), (0, focus))
            page.close()
        page = self.room(390)
        page.locator("#strip").click()
        page.locator("#drop .task", has_text="숙소").locator("summary").click()
        page.get_by_role("button", name="이 작업에 대해 말하기").click()
        self.assertEqual((page.locator("#drop").count(), page.evaluate("document.activeElement.placeholder")), (0, "elm에게 메시지"))
        page.locator(".tag", has_text="숙소").wait_for()

    def test_only_finished_ones_are_shown_at_once_and_a_folded_side_says_where_it_opens(self):
        task = self.take("끝난 일")
        self.s.done("elm", task, 1, "completed", "요약")
        self.c.act(task, 2, "accept")
        page = self.room(390)
        page.locator("#strip").click()
        self.assertTrue(page.locator("#drop .task strong", has_text="끝난 일").is_visible())
        page.close()
        page = self.room(1440)
        self.assertIn("옆에 펼치기", page.locator("#strip").inner_text())
        page.locator("#strip").click()
        page.locator("#panel .task").wait_for()
        self.assertEqual((page.locator("#drop").count(), page.locator("#strip").count()), (0, 0))


class StepsShown(Page):
    """The list of steps of a branch: seen by the user, written by nobody on the screen. On a phone and a desk, in two engines."""
    engines, at, fits = AskedAgain.engines, AskedAgain.at, AskedAgain.fits

    def listed(self, *, local=False):
        branch = self.grow("여행")["여행"]
        source = branch if local else "H-1"  # also exercise a reference to a direct task
        self.c.say(source, "숙소 잡아 줘")
        m = self.c.read(source)["waiting"][-1]["id"]
        task = self.c.reply("elm", source, [m], "네", "taking", "숙소 잡기", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        add = lambda text, **more: {"do": "add", "text": text, **more}
        out = self.c.change_steps("elm", branch, self.c.steps("elm", branch)["version"], "계획", [add("날짜 정하기", after=0, status="done", evidence="3월 첫 주로 정함"), add("숙소 잡기", task=task),
                                                          add("표 사기"), add("짐 싸기 " + "띄어쓰기없는긴낱말" * 12), add("렌터카")])
        self.c.change_steps("elm", branch, out["version"], "대중교통을 쓰기로 함", [{"do": "remove", "step": out["steps"][-1]["step"]}])
        return branch, task

    def test_branch_tasks_open_through_one_step_or_directly_from_now(self):
        branch = self.grow("여행")["여행"]
        tasks = []
        for title in ("좌석 선택", "기차표 예약"):
            self.c.say(branch, title)
            m = self.c.read(branch)["waiting"][-1]["id"]
            tasks.append(self.c.reply("elm", branch, [m], "네", "taking", title, "결과", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"])
        out = self.c.steps("elm", branch)
        step = out["steps"][0]["step"]
        self.c.change_steps("elm", branch, out["version"], "같은 단계", [
            dict(do="edit", step=step, text="교통편 결정"), dict(do="own", step=step, task=tasks[1]),
            dict(do="add", sequence=1, text="숙소 선택"), dict(do="add", sequence=2, text="렌터카", status="dropped")])
        self.handed_in("elm", tasks[1], 1, "completed", "예약 정보", [PROOF])
        for engine, browser in self.engines():
            for width in (320, 1280):
                with self.subTest(engine, width=width):
                    errors = []
                    page = self.at(browser, width, f"#chat/{branch}", errors)
                    press = lambda target: target.tap() if width == 320 else (target.focus(), page.keyboard.press("Enter"))  # as in steps_open
                    if width == 320:
                        press(page.locator(".walk-btn"))
                    rows = page.locator(".progress-steps > li")
                    rows.first.wait_for()
                    self.assertEqual(rows.evaluate_all("(items) => items.map(i => i.value)"), [1, 1, 2])
                    self.assertIn("포기", rows.last.inner_text())
                    owned = page.locator(f'[data-step="{step}"]')
                    self.assertIn("교통편 결정", owned.inner_text())
                    self.assertEqual(owned.locator(".task").count(), 2)
                    self.assertEqual(page.locator(".task").count(), 2)
                    self.assertEqual(page.locator(".by-step").evaluate("e => e.scrollWidth - e.clientWidth"), 0)
                    press(owned.locator("> details > summary"))
                    item = owned.locator(f"#own-{tasks[1]}")
                    press(item.locator("summary"))
                    press(item.get_by_role("link", name="작업 보기"))
                    page.wait_for_url(f"**#task/{tasks[1]}")
                    page.get_by_role("button", name="수락하고 끝내기").wait_for()
                    self.fits(page)
                    page.goto(self.url + "#chats")
                    card = page.locator(".turn-assist:visible .turn-row", has_text="기차표 예약")
                    card.wait_for()
                    press(card)
                    page.locator(f"#ask-R-{tasks[1]}").get_by_role("button", name="수락하고 끝내기").wait_for()
                    self.assertEqual(page.locator("#drop").count(), 0)
                    self.assertEqual(errors, [])
                    page.context.close()

    def enter(self, page, target):
        """By the keyboard: WebKit on some Macs never finds a target still enough for the mouse."""
        target.focus()
        page.keyboard.press("Enter")

    def steps_open(self, page):
        """The list of steps: it stands beside a mouse with room, elsewhere the header opens it."""
        page.locator(".walk-btn").wait_for()
        if page.viewport_size["width"] < 1180:
            self.enter(page, page.locator(".walk-btn"))
        page.locator(".progress-steps").wait_for()
        return page.locator(".by-step")

    def test_read_on_a_phone_and_a_desk(self):
        branch, task = self.listed()
        for name, browser in self.engines():
            for width in (390, 1280):
                with self.subTest(name, width=width):
                    errors = []
                    page = self.at(browser, width, f"#chat/{branch}", errors)
                    page.locator(".walk-btn").wait_for()
                    self.assertEqual(page.locator(".walk-btn").inner_text().strip(), "1/4")
                    box = self.steps_open(page)
                    seen = lambda: box.evaluate(SEEN)
                    counts = page.locator(".steps-count:visible").first.inner_text()
                    self.assertIn("진행 중 1 · 남음 2 · 완료 1", counts)
                    items = box.locator("ol.progress-steps > li")
                    self.assertEqual(items.count(), 4)
                    self.assertEqual([items.nth(i).locator("summary .step-state").inner_text() for i in range(4)], ["상태: 완료", "상태: 진행 중", "상태: 예정", "상태: 예정"])
                    self.assertNotIn("3월 첫 주로 정함", seen())  # until the step is picked
                    self.enter(page, items.nth(0).locator("> details > summary"))
                    self.assertIn("3월 첫 주로 정함", items.nth(0).inner_text())
                    self.assertEqual(items.nth(1).locator("a").first.get_attribute("href"), f"#task/{task}")
                    self.assertNotIn("렌터카", seen())
                    self.enter(page, box.locator(".fold > summary"))
                    self.assertIn("뺀 까닭: 대중교통을 쓰기로 함", seen())
                    self.assertEqual(box.locator("ol input, ol textarea, ol select").count(), 0)  # nothing here changes the list
                    self.fits(page)
                    self.assertEqual(box.evaluate("(e) => e.scrollWidth - e.clientWidth"), 0)
                    self.assertTrue(page.locator(".composer textarea").is_visible())
                    self.assertEqual(errors, [])

    def test_a_step_whose_result_waits_for_me_is_counted_apart(self):
        branch, task = self.listed()
        self.handed_in("elm", task, 1, "completed", "결과", [PROOF])
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self.at(self.browser, width, f"#chat/{branch}", [])
                self.steps_open(page)
                self.assertIn("내 확인 대기 1 · 남음 2 · 완료 1", page.locator(".steps-count:visible").first.inner_text())
                self.assertEqual(page.locator(".progress-steps summary .step-state").all_inner_texts()[:4], ["상태: 완료", "상태: 검수 대기", "상태: 예정", "상태: 예정"])
                self.fits(page)
                page.context.close()

    def test_stays_as_the_user_left_it_while_the_page_is_drawn_again(self):
        branch, task = self.listed()
        page = self.at(self.browser, 390, f"#chat/{branch}", [])
        self.steps_open(page)
        page.locator(".progress-steps > li").nth(1).locator("> details > summary").click()
        link = page.locator(".walk-more a:visible")
        link.focus()
        self.c.change_steps("elm", branch, 2, "하나 더", [{"do": "add", "text": "환전"}])
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator(".progress-steps").get_by_text("환전").first.wait_for()
        self.assertTrue(page.locator(".progress-steps > li").nth(1).locator("> details").evaluate("(e) => e.open"))
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('href')"), f"#task/{task}")

    def test_the_list_of_branches_says_it_after_what_was_there(self):
        branch, task = self.listed(local=True)
        self.s.done("elm", task, 1, "completed", "잡음", [PROOF])  # the user's turn now, and nothing is being done
        for width in (390, 1280):
            with self.subTest(width=width):
                page, names, row = self.list_at(width)
                mine = row("여행").get_by_role("img", name="내 차례 1", exact=True)
                mine.wait_for()
                self.assertEqual(mine.locator("svg").count(), 1)
                self.assertEqual(row("여행").locator(".marks > .slot").evaluate_all("(all) => all.map((e) => e.dataset.slot)"), ["mine", "message"])
                self.assertEqual(row("여행").locator(".walk-ring").get_attribute("data-walk"), "todo")
                self.assertIn("걸음 남음", row("여행").locator(".chat-row").text_content())
                self.assertNotIn("남음 3", row("여행").inner_text())
                self.fits(page)
        self.c.act(task, 2, "accept")
        out = self.c.steps("elm", branch)
        target = next(s["step"] for s in out["steps"] if s["text"] == "표 사기")
        self.c.change_steps("elm", branch, out["version"], "시작", [{"do": "status", "step": target, "status": "doing", "evidence": "예매 중"}])
        page, names, row = self.list_at(390)
        self.assertEqual(row("여행").locator(".walk-ring").get_attribute("data-walk"), "doing")
        self.assertIn("걸음 진행 중", row("여행").locator(".chat-row").text_content())
        self.assertNotIn("남음", row("여행").inner_text())

    def test_no_list_and_nothing_left_are_told_apart(self):
        branch = self.grow("빈 갈래")["빈 갈래"]
        page = self.at(self.browser, 390, f"#chat/{branch}", [])
        page.locator(".composer textarea").wait_for()
        self.assertEqual(page.locator(".walk-btn").count(), 0)
        self.c.change_steps("elm", branch, 0, "한 것", [{"do": "add", "text": "끝낸 일", "status": "done", "evidence": "보냄"}])
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator(".walk-btn").click()
        self.assertEqual(page.locator(".walk-btn").inner_text().strip(), "1/1")
        self.assertIn("남은 걸음 없음 · 완료 1", page.locator("#drop .steps-count").inner_text())
        self.grow("목록 없는 갈래")
        other, names, row = self.list_at(390)
        self.assertEqual(row("빈 갈래").locator(".walk-ring").get_attribute("data-walk"), "done")
        self.assertIn("남은 걸음 없음", row("빈 갈래").locator(".chat-row").text_content())
        self.assertEqual(row("목록 없는 갈래").locator(".walk-ring").count(), 0)
        self.assertNotIn("걸음", row("목록 없는 갈래").text_content())


# What the eye has to tell apart, as drawn: the ring against what is around the circle, the initial against its own circle.
LOOKS = """(e) => {
  const paint = (c) => { const n = c.match(/[\\d.]+/g).map(Number); return { rgb: n.slice(0, 3), a: n[3] ?? 1 }; };
  const under = (x) => { for (; x; x = x.parentElement) { const p = paint(getComputedStyle(x).backgroundColor); if (p.a > 0) return p.rgb; } return [255, 255, 255]; };
  const light = (rgb) => rgb.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const against = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const s = getComputedStyle(e), img = e.querySelector("img"), bordered = parseFloat(s.borderTopWidth) > 0;
  return { fill: s.backgroundColor, kind: [...e.classList].find((c) => c !== "avatar"), mark: img ? new URL(img.src).pathname : null, drawn: img ? img.complete && img.naturalWidth > 0 && img.getBoundingClientRect().width > 0 : null,
           text: e.textContent, ring: bordered ? against(paint(s.borderTopColor).rgb, under(e.parentElement)) : null, initial: img ? null : against(paint(s.color).rgb, under(e)),
           hue: s.getPropertyValue("--hue").trim() };
}"""
MARKED = {"alpha": "lark", "beta": "chatgpt", "gamma": "claude", "delta": "spruce"}
# Product identity remains metadata; the unset colour follows the theme.
FILL = {kind: "rgb(255, 255, 255)" for kind in MARKED.values()}


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class BrandsShown(AskedAgain.__base__):
    """The product the owner wrote for a name is its look wherever its face is shown; everyone else looks as before."""
    names = {"elm", "alpha", "beta", "gamma", "delta"}
    engines, at, fits = AskedAgain.engines, AskedAgain.at, AskedAgain.fits

    def looks(self, page, within):
        page.locator(f"{within} .avatar").first.wait_for()
        page.wait_for_function("() => [...document.images].every((i) => i.complete)")
        # Found and read in one step of the page: the screen redraws, and a face drawn over between two steps has no colours left.
        return page.evaluate(f"""(within) => [...document.querySelectorAll(within)].filter((e) => e.checkVisibility({{ visibilityProperty: true }}))
          .flatMap((e) => [...e.querySelectorAll(".avatar")]).map({LOOKS})""", within.removesuffix(":visible"))

    def marked(self, seen, name):
        kind = MARKED[name]
        self.assertEqual(seen["kind"], f"brand-{kind}", name)
        self.assertEqual((seen["mark"], seen["fill"]), (None, FILL[kind]), name)
        self.assertGreaterEqual(seen["initial"], 4.5, name)
        self.assertGreaterEqual(seen["ring"], 3, name)

    def test_the_same_look_in_the_list_the_conversation_the_task_and_its_record(self):
        self.web.brands = self.folder / "brands.json"
        self.web.brands.write_text(json.dumps(MARKED))
        chats = {x["who"]: x["id"] for x in self.c.state()["chats"] if x["base"]}
        self.c.say(chats["gamma"], "갈래에서 할 말")
        m = self.c.read(chats["gamma"])["waiting"][-1]["id"]
        self.c.reply("gamma", chats["gamma"], [m], "", "noted")
        branch = self.c.start("gamma", message=m, title="갈래")["id"]
        task = self.s.create_task("alpha", "비서끼리 맡긴 일", "목적", "기준", "gamma")["task"]["id"]
        self.s.done("gamma", task, 1, "completed", "했습니다")
        order = sorted(self.names)
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    errors = []
                    page = self.at(browser, width, "#chats", errors)
                    page.locator(".who:visible").first.wait_for()
                    for name in order:
                        section = f'.who[aria-label="{name}"]:visible'
                        seen = self.looks(page, section)[0]
                        classes = page.locator(section).get_attribute("class")
                        if name in MARKED:
                            self.marked(seen, name)
                            self.assertIn(f"brand-{MARKED[name]}", classes)
                        else:  # as before: the initial, coloured by its place
                            self.assertEqual((seen["kind"], seen["text"], seen["mark"]), (f"tone-{order.index(name) % 4}", name[0].upper(), None))
                            self.assertIn(f"hue-{order.index(name) % 4}", classes)
                            self.assertGreaterEqual(seen["initial"], 4.5)
                    self.fits(page)
                    page.goto(self.url + f"#chat/{branch}")
                    page.locator(".head:visible h1", has_text="갈래").wait_for()
                    page.locator("#main .scroll.early").wait_for(state="detached")  # the conversation as the server has it now, not as it was read before
                    self.marked(self.looks(page, ".head:visible")[0], "gamma")
                    page.goto(self.url + f"#task/{task}")
                    page.locator(".history:visible").wait_for()
                    self.marked(self.looks(page, ".head:visible")[0], "gamma")
                    history = self.looks(page, ".history:visible")
                    self.assertEqual({s["kind"] for s in history}, {"brand-lark", "brand-claude"})  # who asked and who did it
                    self.fits(page)
                    page.goto(self.url + task)
                    page.locator(".turn").first.wait_for()
                    faces = page.evaluate("""() => [...document.querySelectorAll(".turn")].map((t) => [t.classList[1], t.querySelector("i img")?.naturalWidth > 0, t.querySelector("i use")?.getAttribute("href") || null])""")
                    self.assertIn(["claude", False, None], faces)  # no picture: the initial
                    self.assertEqual(page.locator(".who.lark i").first.text_content(), "A")  # who asked
                    self.fits(page)
                    self.assertEqual([e for e in errors if "ViewTransition" not in e], [])
                    page.context.close()

    def test_a_dark_record_page_keeps_every_ring_in_sight(self):
        self.web.brands = self.folder / "brands.json"
        self.web.brands.write_text(json.dumps(MARKED))
        tasks = [self.s.create_task("elm", name, "목적", "기준", name)["task"]["id"] for name in MARKED]
        page = self.browser.new_page(color_scheme="dark")
        for name, task in zip(MARKED, tasks):
            with self.subTest(name=name):
                page.goto(self.url + task)
                ring, ground, text = page.locator(f".turn.{MARKED[name]} i").first.evaluate(
                    "(e) => [getComputedStyle(e).borderTopColor, getComputedStyle(document.body).backgroundColor, e.textContent]")
                light = lambda c: sum(w * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) for w, v in zip(
                    (0.2126, 0.7152, 0.0722), (int(n) / 255 for n in re.findall(r"\d+", c)[:3])))
                low, high = sorted((light(ring), light(ground)))
                self.assertGreaterEqual((high + 0.05) / (low + 0.05), 3)
                self.assertEqual(text, name[0].upper())

    def test_a_new_name_is_plain_and_the_others_stay_as_they_were(self):
        self.web.brands = self.folder / "brands.json"
        self.web.brands.write_text(json.dumps(MARKED))
        self.c.state()  # each gets its conversation
        errors = []
        page = self.at(self.browser, 1200, "#chats", errors)
        face = lambda name: page.locator(f'.who[aria-label="{name}"] .avatar:visible').first.evaluate(LOOKS)
        page.locator(".who .avatar:visible").first.wait_for()
        self.names = (self.names - {"gamma"}) | {"aaa", "gamma-2"}  # one sorts first; one is renamed
        page.reload()
        page.locator('.who[aria-label="gamma-2"]').wait_for()
        for name in ("alpha", "beta", "delta", "gamma"):  # the old conversation of the old name keeps its look
            page.wait_for_function("() => [...document.images].every((i) => i.complete)")
            self.marked(face(name), name)
        for name in ("aaa", "gamma-2"):
            self.assertEqual((face(name)["kind"][:5], face(name)["mark"]), ("tone-", None), name)
        self.assertEqual(errors, [])

@unittest.skipUnless(sync_playwright, "playwright is not installed")
class HiddenAssistants(Page):
    names = {"elm", "lark"}

    def test_hide_and_show_again_on_a_wide_and_a_narrow_screen(self):
        task = self.take("표 정리")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now - 3 * 3600, int(task[2:]))))
        self.c.say("H-1", "읽지 않은 말")
        self.c.reply("elm", "H-1", [self.c.read("H-1")["waiting"][-1]["id"]], "새 답", "noted")
        child = self.below("H-1", "갈래")
        for width in (1280, 390):
            page, rows, row = self.list_at(width)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            everyone = rows()
            group, shown = page.locator(".tucked-head:visible"), page.locator('section.who[aria-label="elm"]:visible')
            box = page.locator(".chats:visible")
            waiting = page.evaluate("document.title")
            self.assertEqual(group.count(), 0)
            page.locator('.who-more[aria-label="elm 더보기"]:visible').click()
            page.locator("#dialog button", has_text="숨기기").click()
            group.wait_for()
            self.assertEqual((group.get_attribute("aria-expanded"), shown.count()), ("false", 0))
            self.assertIn("숨긴 비서 (1)", group.inner_text())
            unread = sum(c["unread"] for c in self.c.state()["chats"] if c["who"] == "elm")
            self.assertEqual((unread, group.locator(".unread-count.has-unread").get_attribute("aria-label")), (2, "새 메시지 2"))
            self.assertEqual(page.evaluate("document.title"), waiting)
            self.assertIn("lark", rows())
            page.reload()
            group.wait_for()
            self.assertEqual(shown.count(), 0)
            page.goto(self.url + "#chats")
            self.assertEqual(page.locator(".turn-assist:not(.is-empty):visible").count(), 0)
            diag = page.locator(".diag-fold:visible")
            diag.wait_for()
            if diag.get_attribute("open") is None:
                diag.locator("> summary").click()
            diag.locator(".row", has_text="표 정리").first.wait_for()
            page.goto(self.url + f"#chat/{child}")  # a direct link opens, and in the list it is where one is
            page.locator("#main textarea").wait_for()
            if width > 760:
                shown.wait_for()
                self.assertEqual((group.get_attribute("aria-expanded"), self.c.state()["hidden"]), ("false", ["elm"]))
            page.goto(self.url + "#chats")
            group.click()
            shown.wait_for()
            self.assertEqual((group.get_attribute("aria-expanded"), rows()), ("true", everyone))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertTrue(box.evaluate("e => e.scrollWidth <= e.clientWidth + 1"))
            if os.environ.get("SHOTS"):
                page.screenshot(path=f"{os.environ['SHOTS']}/hidden-{width}.png")
            page.locator('.who-more[aria-label="elm 더보기"]:visible').click()
            page.locator("#dialog button", has_text="다시 보이기").click()
            group.wait_for(state="detached")
            self.assertEqual((self.c.state()["hidden"], rows(), errors), ([], everyone, []))
            page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Attached(Page):
    """Files that go with what is said: picked, waiting, sent, saved, and shared one at a time. On a phone and a desk, in two engines."""
    names = {"elm", "lark"}
    engines, at, fits = AskedAgain.engines, AskedAgain.at, AskedAgain.fits
    PICTURE = picture(2, 2)
    LONG = "아주긴이름" * 20 + ".txt"

    def setUp(self):
        super().setUp()
        self.c.registered = lambda who: f"the registration of {who}"
        self.chats = {c["who"]: c["id"] for c in self.c.state()["chats"]}

    def pick(self, page, *files):
        with page.expect_file_chooser() as chooser:
            page.get_by_role("button", name="파일 첨부").click()
        chooser.value.set_files([{"name": name, "mimeType": "application/octet-stream", "buffer": data} for name, data in files])

    def open_file_menu(self, scope, name):
        scope.get_by_role("button", name=f"‘{name}’ 파일 메뉴").click()

    def test_assistant_picture_on_question_and_notice(self):
        from test_outbound import upload
        chat, shown = self.chats["elm"], self.c.registered("elm")
        for kind in ("notice", "question"):
            f = upload(self.c, chat, shown, self.PICTURE, kind + ".png")
            self.c.contact("elm", kind, kind, "picture", chat=chat, presented=shown, files=[f], request_key=kind)
        upload(self.c, chat, shown, self.PICTURE, "draft.png")
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    errors = []
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    def activate(button):
                        if width < 500:
                            button.tap()
                        elif engine == "webkit":
                            button.press("Enter")
                        else:
                            button.click()

                    for kind in ("notice", "question"):
                        card = page.locator(".file-card", has_text=kind + ".png")
                        self.until(2, lambda: card.locator("img").evaluate("e => e.naturalWidth"))
                        activate(card.locator(".file-thumb"))
                        page.locator("dialog.picture img").wait_for()
                        self.fits(page)
                        activate(page.locator("dialog").get_by_role("button", name="닫기"))
                        page.locator("dialog").wait_for(state="hidden")
                    self.assertEqual(page.locator(".tray li").count(), 0)
                    self.assertEqual(errors, [])
                    page.close()

    def test_pick_send_save_and_share(self):
        n = 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    chat, picture, words = self.chats["elm"], f"그림{n}.png", f"파일이야 {n}"
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    box, tray = page.locator(".composer textarea"), page.locator(".tray")
                    box.fill("쓰던 말")
                    self.pick(page, (picture, self.PICTURE), (self.LONG, "내용".encode()), ("뺄것.bin", b"\0\1"))
                    tray.get_by_role("button", name="‘뺄것.bin’ 빼기").click()
                    tray.get_by_text("뺄것.bin").wait_for(state="detached")
                    self.assertEqual(box.input_value(), "쓰던 말")  # what was being written stayed
                    self.assertEqual(tray.locator("li").count(), 2)
                    self.until(2, lambda: tray.locator("img").evaluate("e => e.naturalWidth"))
                    self.fits(page)
                    box.fill("")
                    page.get_by_role("button", name="보내기").click()
                    page.get_by_text("파일과 함께 보낼 말을 적어 주세요.").wait_for()
                    box.fill(words)
                    page.get_by_role("button", name="보내기").click()
                    message = page.locator(".message", has_text=words)
                    message.locator(".files li").nth(1).wait_for()
                    tray.wait_for(state="detached")
                    self.until(2, lambda: message.locator("img").evaluate("e => e.naturalWidth"))
                    self.assertEqual(message.locator("img").evaluate("e => e.naturalWidth"), 2)
                    self.assertIn(self.LONG, message.locator(".files").inner_text())
                    self.fits(page)
                    with page.expect_download() as got:
                        message.get_by_role("link", name=self.LONG[:20]).click()
                    self.assertEqual(Path(got.value.path()).read_text(), "내용")
                    message.get_by_role("button", name=f"‘{picture}’ 크게 보기").click()
                    page.locator("dialog.picture img").wait_for()
                    self.fits(page)
                    page.locator("dialog").get_by_role("button", name="닫기").click()
                    file = self.c.show(chat)["messages"][-1]["files"][0]["id"]
                    self.open_file_menu(message, picture)
                    self.assertIn("읽는 비서: elm", page.locator("dialog .readers").inner_text())
                    page.locator("dialog").get_by_role("button", name="닫기").click()
                    for who, want in (("lark", "읽는 비서: elm, lark"), ("elm", "읽는 비서: lark"), ("lark", "읽는 비서 없음")):
                        self.open_file_menu(message, picture)
                        page.locator("dialog .readers").click()
                        page.locator("dialog .choices label", has_text=who).click()
                        page.locator("dialog").get_by_role("button", name="저장").click()
                        page.locator("dialog").wait_for(state="hidden")
                        self.open_file_menu(message, picture)
                        self.assertIn(want, page.locator("dialog .readers").inner_text())
                        page.locator("dialog").get_by_role("button", name="닫기").click()
                    for who in ("elm", "lark"):
                        with self.assertRaises(Refused):
                            self.c.attachment(who, file, 0, f"the registration of {who}")
                    self.assertEqual(errors, [])

    def test_what_the_browser_itself_encodes_is_drawn_and_a_moving_kind_is_only_saved(self):
        chat = self.chats["elm"]
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                errors = []
                page = self.at(browser, 390, f"#chat/{chat}", errors)
                page.locator(".composer").wait_for()
                made = page.evaluate("""() => { const c = document.createElement("canvas"); c.width = 640; c.height = 480; const g = c.getContext("2d");
                    for (let i = 0; i < 400; i++) { g.fillStyle = `hsl(${i * 7} 70% 50% / .7)`; g.fillRect((i * 37) % 600, (i * 53) % 440, 40, 40); }
                    return ["image/jpeg", "image/png"].map((t) => c.toDataURL(t).split(",")[1]); }""")
                gif = base64.b64decode("R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==")
                self.pick(page, ("사진.jpg", base64.b64decode(made[0])), ("화면.png", base64.b64decode(made[1])), ("움짤.gif", gif))
                page.locator(".tray button").nth(2).wait_for()  # all three have arrived: sending before that is refused
                page.locator(".composer textarea").fill(f"그린 것 {engine}")
                page.get_by_role("button", name="보내기").click()
                message = page.locator(".message", has_text=f"그린 것 {engine}")
                message.locator(".files li").nth(2).wait_for()
                for n in (0, 1):
                    self.until(400, lambda: message.locator("img").nth(n).evaluate("e => e.naturalWidth"))  # the small one, made here
                    self.assertEqual(message.locator("img").nth(n).evaluate("e => [e.naturalWidth, e.naturalHeight, e.src.startsWith('blob:')]"), [400, 300, True])
                self.assertEqual(message.locator("img").count(), 2)
                self.assertEqual([f["picture"] for f in self.c.show(chat)["messages"][-1]["files"]], [True, True, False])
                self.assertEqual(errors, [])

    def test_a_replaced_registration_is_said_and_the_user_shares_again(self):
        chat, now = self.chats["elm"], {"elm": "first", "lark": "first of lark"}
        self.c.registered = now.get
        held = self.c.reserve(chat, "a.txt", 1)
        self.c.part_path(held["stored"]).write_bytes(b"a")
        self.c.say(chat, "이 파일", files=[self.c.stage(held)["id"]])
        now["elm"] = "second"
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                errors, now["elm"] = [], f"after {engine}"
                page = self.at(browser, 390, f"#chat/{chat}", errors)
                page.get_by_text("elm: 연결이 바뀌어 다시 공유해야 읽어요").wait_for()
                self.open_file_menu(page, "a.txt")
                page.locator("dialog .readers").click()
                self.assertFalse(page.locator("dialog input[name=reader][value=elm]").is_checked())
                self.assertFalse(page.get_by_label("elm의 모든 등록에서 공유 철회").is_checked())  # what is left of the earlier one can be taken back too
                self.fits(page)
                page.locator("dialog .choices label", has=page.locator("input[name=reader][value=elm]")).click()
                page.locator("dialog").get_by_role("button", name="저장").click()
                page.get_by_text("다시 공유해야").wait_for(state="detached")
                self.assertEqual(self.c.attachment("elm", "F-1", 0, now["elm"])[1], "a")
                self.open_file_menu(page, "a.txt")
                self.assertIn("읽는 비서: elm", page.locator("dialog .readers").inner_text())
                page.locator("dialog").get_by_role("button", name="닫기").click()
                self.fits(page)
                self.assertEqual(errors, [])

    def test_withdraw_a_suspended_share_even_from_a_removed_assistant(self):
        chat, now = self.chats["elm"], {"elm": "original", "lark": "original lark"}
        self.c.registered = now.get
        held = self.c.reserve(chat, "a.txt", 1)
        self.c.part_path(held["stored"]).write_bytes(b"a")
        self.c.say(chat, "예시", files=[self.c.stage(held)["id"]])
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    self.names = {"elm", "lark"}
                    self.c.share("F-1", "lark", True)
                    saved = now.pop("lark")
                    self.names = {"elm"}
                    errors = []
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    page.get_by_text("lark: 공유 보류 중", exact=False).wait_for()
                    self.open_file_menu(page, "a.txt")
                    page.locator("dialog .readers").click()
                    page.get_by_label("lark의 모든 등록에서 공유 철회").check()
                    self.fits(page)
                    page.locator("dialog button[type=submit]").click()
                    page.get_by_text("lark: 공유 보류 중", exact=False).wait_for(state="detached")
                    now["lark"] = saved
                    self.assertEqual(self.c.attachments("lark", "", saved)["total"], 0)
                    self.assertEqual(self.c.attachments("elm", "", now["elm"])["total"], 1)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_delete_asks_first_and_leaves_only_a_mark(self):
        chat, n = self.chats["elm"], 0
        for engine, browser in self.engines():
            for width in (390, 1200):
                n, errors = n + 1, []
                with self.subTest(engine=engine, width=width):
                    name, kept, words, made = f"잘못-올림{n}.png", f"남길{n}.txt", f"이 그림 {n}", []
                    for one, data in ((name, self.PICTURE), (kept, b"keep")):
                        held = self.c.reserve(chat, one, len(data))
                        self.c.part_path(held["stored"]).write_bytes(data)
                        made.append(self.c.stage(held)["id"])
                    self.c.say(chat, words, files=made)
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    message, dialog = page.locator(".message", has_text=words), page.locator("dialog")
                    def ask(target):
                        self.open_file_menu(message, target)
                        dialog.locator(".danger").click()
                    for leave in (lambda: dialog.get_by_role("button", name="취소").click(), lambda: page.keyboard.press("Escape"),
                                  lambda: page.keyboard.press("Enter")):  # where the keyboard starts is the way out, not the deletion
                        ask(name)
                        for said in ("되돌릴 수 없어요", "회수할 수 없어요", "암호화 백업에는 남아 있을 수 있어요", "메시지에 적은 글은 그대로 남아요"):
                            dialog.get_by_text(said).wait_for()
                        self.fits(page)
                        leave()
                        dialog.wait_for(state="hidden")
                    self.assertEqual(self.c.original(made[0])["name"], name)
                    with mock.patch.object(files, "remove_file", side_effect=OSError):
                        ask(name)
                        dialog.get_by_role("button", name="삭제", exact=True).click()
                        page.get_by_text("삭제를 다 마치지 못했습니다").wait_for()
                        dialog.wait_for(state="hidden")
                        message.get_by_text("삭제를 다 마치지 못했어요").wait_for()
                        self.assertEqual(message.locator("img").count(), 0)
                        self.fits(page)
                    message.get_by_role("button", name="다시 삭제").click()
                    message.get_by_text("마치지 못했어요").wait_for(state="detached")
                    for reload in (False, True):
                        if reload:
                            page.reload()
                        message.locator(".files li.gone").get_by_text("삭제한 파일").wait_for()
                        self.assertEqual(message.locator(".files li").count(), 2)
                        self.assertNotIn(name, page.locator("main").inner_html())
                        message.get_by_role("link", name=kept).wait_for()
                        self.assertIn(words, message.inner_text())
                        self.fits(page)
                    self.assertEqual(page.evaluate(f"fetch('/files/{made[0]}/preview').then((r) => r.status)"), 404)
                    ask(kept)
                    dialog.get_by_role("button", name="삭제", exact=True).click()
                    page.get_by_text("파일을 삭제했어요.").wait_for()
                    self.until(2, message.locator(".files li.gone").count)
                    self.assertEqual(message.locator(".files li.gone").count(), 2)
                    self.assertEqual(errors, [])

    def test_what_was_fetched_is_not_fetched_again_and_an_original_only_when_asked_for(self):
        chat = self.chats["elm"]
        for n, (engine, browser) in enumerate(self.engines()):
            with self.subTest(engine=engine):
                errors, asked, words = [], [], f"큰 그림 {engine}"
                self.web._logged_in = lambda request: True
                page = self.at(browser, 390, f"#chat/{chat}", errors)
                page.on("response", lambda r: asked.append((r.request.method, re.sub(r"^https?://[^/]+", "", r.url), r.status)))
                page.locator(".composer").wait_for()
                made = page.evaluate("""() => { const c = document.createElement("canvas"); c.width = 900; c.height = 700; const g = c.getContext("2d");
                    for (let i = 0; i < 3000; i++) { g.fillStyle = `hsl(${i * 7} 70% 50% / .7)`; g.fillRect((i * 37) % 860, (i * 53) % 660, 40, 40); }
                    return c.toDataURL("image/png").split(",")[1]; }""")
                self.pick(page, ("큰.png", base64.b64decode(made)))
                page.locator(".tray button").first.wait_for()
                page.locator(".composer textarea").fill(words)
                page.get_by_role("button", name="보내기").click()
                message = page.locator(".message", has_text=words)
                self.until(400, lambda: message.locator("img").evaluate("e => e.naturalWidth"))
                ident = self.c.show(chat)["messages"][-1]["files"][0]["id"]
                fetched = lambda: [(m, u[len(f"/files/{ident}"):], s) for m, u, s in asked if u.startswith(f"/files/{ident}")]
                once = [("GET", "/thumb", 200)]
                self.assertEqual(fetched(), once)
                for i in range(3):  # polls, redraws with something new on the screen, and the other screens and back
                    page.evaluate("refresh()")
                    self.c.say(chat, f"{engine} 덧말 {i}")
                    page.evaluate("refresh(true)")
                    page.locator(".message", has_text=f"{engine} 덧말 {i}").wait_for()
                    page.evaluate("location.hash = '#now'")
                    message.wait_for(state="detached")
                    page.evaluate(f"location.hash = '#chat/{chat}'")
                    self.until(400, lambda: message.locator("img").evaluate("e => e.naturalWidth"))
                self.assertEqual(fetched(), once)
                answered, real = [], web.answered
                def seen(request, value, *more):  # what the server sends: a browser's own tools may show a 304 as the 200 it stands for
                    answered.append((request.url.path, real(request, value, *more)))
                    return answered[-1][1]
                with mock.patch.object(web, "answered", seen):
                    page.evaluate("refresh()")
                    self.until(True, lambda: any(path == f"/api/chats/{chat}" for path, _ in answered))
                self.assertEqual({(a.status_code, len(a.body)) for _, a in answered}, {(304, 0)})
                for _ in range(2):
                    message.get_by_role("button", name="‘큰.png’ 크게 보기").click()
                    self.until(900, lambda: page.locator("dialog.picture img").evaluate("e => e.naturalWidth"))
                    page.locator("dialog").get_by_role("button", name="닫기").click()
                self.assertEqual(fetched(), once + [("GET", "/preview", 200), ("HEAD", "/preview", 200)])
                asked.clear()
                page.reload()  # memory is gone, and nothing was put on the disk
                self.until(400, lambda: message.locator("img").evaluate("e => e.naturalWidth"))
                self.assertEqual(fetched(), once)
                message.get_by_role("button", name="‘큰.png’ 크게 보기").click()
                self.until(900, lambda: page.locator("dialog.picture img").evaluate("e => e.naturalWidth"))
                page.locator("dialog").get_by_role("button", name="닫기").click()
                asked.clear()
                self.web._logged_in = lambda request: False  # the session ended: what is held is not shown again
                message.get_by_role("button", name="‘큰.png’ 크게 보기").click()
                page.wait_for_url(re.compile(r"/login$"))
                self.assertFalse(page.locator("dialog.picture").count())
                self.assertEqual([x for x in fetched() if x[0] == "GET"], [])
                self.web._logged_in = lambda request: True
                page = self.at(browser, 390, f"#chat/{chat}", errors)
                message = page.locator(".message", has_text=words)
                self.until(400, lambda: message.locator("img").evaluate("e => e.naturalWidth"))
                message.get_by_role("button", name="‘큰.png’ 크게 보기").click()
                page.locator("dialog").get_by_role("button", name="닫기").click()
                self.c.delete(ident)  # in another tab
                page.evaluate("refresh(true)")
                message.locator(".files li.gone").wait_for()
                self.assertEqual(page.evaluate("[smalls.size, larges.size, document.querySelectorAll('img[src^=\"blob:\"]').length]"), [0, 0, 0])
                self.assertEqual([e for e in errors if "401" not in e], [])

    def test_a_session_that_ended_is_left_once_however_many_answers_say_so(self):
        chat = self.chats["elm"]
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                left, answered = [], []
                self.web._logged_in = lambda request: True
                page = self.at(browser, 390, f"#chat/{chat}", [])
                page.locator(".composer").wait_for()
                page.on("request", lambda r: r.is_navigation_request() and r.url.endswith("/login") and left.append(r.url))
                def ended(request):  # one answer says so at once, the next while the leaving is under way
                    if request.url.path.startswith("/api/"):
                        if answered:
                            time.sleep(0.3)
                        answered.append(request.url.path)
                    return False
                self.web._logged_in = ended
                page.evaluate("void refresh()")  # asks for the state and the conversation at once
                page.wait_for_url(re.compile(r"/login$"))
                self.assertEqual(len(left), 1)

    def test_what_cannot_go_is_said_before_and_nothing_is_sent_while_a_file_is_on_its_way(self):
        chat = self.chats["elm"]
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                errors, held = [], []
                page = self.at(browser, 390, f"#chat/{chat}", errors)
                box = page.locator(".composer textarea")
                box.wait_for()
                self.pick(page, *((f"{i}.txt", b"a") for i in range(6)))
                page.get_by_text("한 번에 5개까지").wait_for()
                self.pick(page, ("빈것.txt", b""))
                page.get_by_text("‘빈것.txt’ 파일은 비어 있어요.").wait_for()
                self.pick(page, ("큰것.bin", bytes(20 * 1024 * 1024 + 1)))
                page.get_by_text("20MB를 넘어").wait_for()
                self.pick(page, ("가짜.png", b"not a picture"))
                page.get_by_text("내용이 확장자와 다릅니다").wait_for()
                page.locator(".tray").wait_for(state="detached")
                page.route("**/api/upload/**", held.append)
                self.pick(page, (f"느린-{engine}.txt", b"slow"))
                page.get_by_text("올리는 중…").wait_for()
                box.fill(f"아직 {engine}")
                page.get_by_role("button", name="보내기").click()
                page.get_by_text("파일을 다 올린 뒤에 보내 주세요.").wait_for()
                self.assertEqual(box.input_value(), f"아직 {engine}")
                self.assertNotIn(f"아직 {engine}", [m["text"] for m in self.c.show(chat)["messages"]])
                held[0].continue_()
                page.get_by_text("올리는 중…").wait_for(state="detached")
                page.get_by_role("button", name="보내기").click()
                page.locator(".message", has_text=f"아직 {engine}").locator(".files li").wait_for()
                self.assertEqual(errors, [])

    def test_dense_image_thumbnail_succeeds_and_cards_wrap_with_keyboard_menu(self):
        import io, random
        from PIL import Image
        rng = random.Random(42)
        im = Image.frombytes("RGB", (800, 800), bytes(rng.getrandbits(8) for _ in range(800 * 800 * 3)))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        dense = buf.getvalue()
        webp = b"RIFF\x1a\0\0\0WEBPVP8L\x0d\0\0\0\x2f\0\0\0\x10\x07\x10\x11\x11\x88\x88\xfe\x07\0"
        chat = self.chats["elm"]
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    errors, asked = [], []
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    page.on("request", lambda r: asked.append((r.method, re.sub(r"^https?://[^/]+", "", r.url))) if "/files/" in r.url else None)
                    page.locator(".composer").wait_for()
                    dname, wname, tname = f"밀도-{engine}-{width}.png", f"애니-{width}.webp", f"메모-{width}.txt"
                    self.pick(page, (dname, dense), (wname, webp), (tname, "검색대상".encode()))
                    page.locator(".tray button").nth(2).wait_for()
                    self.until(1, lambda: page.locator(".tray img").count())
                    self.assertGreater(page.locator(".tray img").first.evaluate("e => e.naturalWidth"), 0)
                    self.fits(page)
                    words = f"카드배치 {engine} {width}"
                    page.locator(".composer textarea").fill(words)
                    page.get_by_role("button", name="보내기").click()
                    message = page.locator(".message", has_text=words)
                    message.locator(".files li").nth(2).wait_for()
                    self.until(1, lambda: message.locator("img").count())
                    self.assertGreater(message.locator("img").first.evaluate("e => e.naturalWidth"), 0)
                    self.assertEqual(message.locator(".file-card.is-file").count(), 2)  # webp and txt stay safe icon cards
                    self.assertEqual([u for _, u in asked if u.endswith("/preview")], [])  # never auto-fetched original
                    boxes = [message.locator(".files li").nth(i).bounding_box() for i in range(3)]
                    if width == 1200:
                        self.assertAlmostEqual(boxes[0]["y"], boxes[1]["y"], delta=4)  # horizontal row on desktop
                    else:
                        self.assertGreater(boxes[2]["y"], boxes[0]["y"])  # wraps cleanly on narrow mobile
                    self.fits(page)
                    for expected in (dname, wname, tname):
                        self.assertIn(expected, message.locator(".files").inner_text())  # full filename searchable in DOM
                    trigger = message.get_by_role("button", name=f"‘{dname}’ 파일 메뉴")
                    trigger.focus()
                    page.keyboard.press("Enter")
                    page.locator("dialog.file-menu-dialog").wait_for()
                    self.assertEqual(page.evaluate("document.activeElement.getAttribute('role')"), "menuitem")
                    page.keyboard.press("ArrowDown")
                    self.assertIn("내려받기", page.evaluate("document.activeElement.textContent"))
                    page.keyboard.press("End")
                    self.assertEqual(page.evaluate("document.activeElement.textContent"), "닫기")
                    page.keyboard.press("Escape")
                    page.locator("dialog").wait_for(state="hidden")
                    self.assertEqual(page.evaluate("document.activeElement.getAttribute('aria-label')"), f"‘{dname}’ 파일 메뉴")
                    with page.expect_download() as got:
                        self.open_file_menu(message, tname)
                        page.locator("dialog").get_by_role("menuitem", name="내려받기").click()
                    self.assertEqual(Path(got.value.path()).read_text(), "검색대상")
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_missing_or_failed_thumbnail_falls_back_without_auto_fetching_original(self):
        chat = self.chats["elm"]
        held_legacy = self.c.reserve(chat, "과거그림.png", len(self.PICTURE))
        self.c.part_path(held_legacy["stored"]).write_bytes(self.PICTURE)
        legacy = self.c.stage(held_legacy)["id"]  # thumb=0: legacy / restored / server-side upload
        self.c.say(chat, "과거 썸네일 없음", files=[legacy])

        held_missing = self.c.reserve(chat, "사라진썸.png", len(self.PICTURE))
        self.c.part_path(held_missing["stored"]).write_bytes(self.PICTURE)
        missing = self.c.stage(held_missing)["id"]
        self.s._run(lambda db, now: db.execute("UPDATE files SET thumb=1 WHERE id=?", (int(missing[2:]),)))  # thumb file missing on disk -> 404
        self.c.say(chat, "썸네일 404", files=[missing])

        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    errors, asked = [], []
                    page = self.at(browser, width, f"#chat/{chat}", errors)
                    page.on("request", lambda r: asked.append((r.method, re.sub(r"^https?://[^/]+", "", r.url))) if "/files/" in r.url else None)
                    m_leg = page.locator(".message", has_text="과거 썸네일 없음")
                    m_leg.locator(".file-card.is-image.is-fallback").wait_for()
                    self.assertEqual(m_leg.locator("img").count(), 0)
                    self.assertIn("미리보기", m_leg.inner_text())

                    m_404 = page.locator(".message", has_text="썸네일 404")
                    m_404.locator(".file-card.is-image.is-fallback").wait_for()
                    self.assertEqual(m_404.locator("img").count(), 0)
                    self.assertIn("미리보기", m_404.inner_text())

                    # Failing POST /api/thumb does not fail the original upload and renders fallback in tray.
                    page.route("**/api/thumb/**", lambda route: route.fulfill(status=500, body="{}"))
                    self.pick(page, (f"실패썸-{engine}-{width}.png", self.PICTURE))
                    page.locator(".tray .file-card.is-image.is-fallback").wait_for()
                    self.assertEqual(page.locator(".tray img").count(), 0)
                    page.locator(".tray button").first.click()
                    page.locator(".tray").wait_for(state="detached")
                    page.unroute("**/api/thumb/**")

                    # Subsequent redraw does not hammer 404 /thumb or auto-fetch /preview.
                    thumb_404_count = sum(1 for _, u in asked if u == f"/files/{missing}/thumb")
                    page.evaluate("refresh(true)")
                    page.wait_for_timeout(150)
                    self.assertEqual(sum(1 for _, u in asked if u == f"/files/{missing}/thumb"), thumb_404_count)
                    self.assertEqual([u for _, u in asked if u.endswith("/preview")], [])

                    # Explicit click fetches /preview on demand and opens the original modal.
                    m_leg.get_by_role("button", name="‘과거그림.png’ 크게 보기").click()
                    self.until(2, lambda: page.locator("dialog.picture img").evaluate("e => e.naturalWidth"))
                    page.locator("dialog").get_by_role("button", name="닫기").click()
                    self.assertEqual([u for _, u in asked if u.endswith("/preview")], [f"/files/{legacy}/preview"])
                    self.fits(page)
                    self.assertEqual([e for e in errors if "404" not in e and "500" not in e], [])
                    page.context.close()

@unittest.skipUnless(sync_playwright, "playwright is not installed")
class LooseAnswers(Page):
    def test_a_loose_answer_to_words_put_on_a_task_is_named_after_it(self):
        self.take("표 정리"), self.take("목록 정리")
        taken = next(x["id"] for x in self.c.show("H-1")["messages"] if x["from"] == "elm")
        tasks = {t["title"]: ref for ref, t in self.c.show("H-1")["tasks"].items()}

        def say(words, **more):
            self.c.say("H-1", words, cards=[], **more)
            return self.c.read("H-1")["waiting"][-1]["id"]

        def answer(message, text):
            self.c.reply("elm", "H-1", [message], text, "answered")
            return self.c.show("H-1")["messages"][-1]["id"]

        on_table = say("표는 언제 돼?", task=tasks["표 정리"])
        by_reply = say("이건 어때?", reply_to=taken)  # answered to that task's taking, not put on it by the user
        on_list = say("목록 먼저?", task=tasks["목록 정리"])
        named = answer(on_table, "내일 알려드릴게요.")
        plain = answer(by_reply, "곧 알려드릴게요.")
        answer(on_list, "네.")
        for width in (390, 1200):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
                page.set_default_timeout(8000)
                page.goto(self.url + "#chat/H-1")
                label = page.locator(f'.message[data-message="{named}"] .about button')
                label.wait_for()
                self.assertEqual(label.inner_text(), "‘표 정리’ 작업")
                self.assertEqual(page.locator(f'.message[data-message="{plain}"] .about').count(), 0)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                label.tap() if width < 500 else label.click()
                page.locator(f"#own-{tasks['표 정리']}").wait_for()  # the task of this conversation is opened beside the words
                page.context.close()


if __name__ == "__main__":
    unittest.main()
