"""The rows of the list of conversations: as high as the name needs and no higher, a name over the whole width, the walk as a ring around the node,
and the turn, the envelope and the buttons in places that are there also when empty.
Needs playwright, Chrome and playwright's WebKit; skipped without them."""

from datetime import datetime, timedelta, timezone
import re
import unittest

from test_ui import Page, sync_playwright

LONG = "작은 도서관 책장 배치와 주제 분류를 폰과 PC에서 똑같이 보이게 다듬는 일의 남은 부분 정리"
# Every row that is seen: where it, its name, its time and its three places are. Against its own top, so that rows can be compared with each other.
BOXES = """() => [...document.querySelectorAll(".chats .branch-row")].filter((r) => r.checkVisibility()).map((r) => {
  const top = r.getBoundingClientRect(), box = (e) => { if (!e) return null; const b = e.getBoundingClientRect(); return [b.x, b.y - top.y, b.width, b.height].map(Math.round); };
  return { name: r.querySelector("strong").textContent, root: r.classList.contains("root"), height: Math.round(top.height), node: box(r.querySelector(".node, .arrow")),
    title: box(r.querySelector(".row-top")), when: box(r.querySelector("time"))?.slice(0, 2) ?? null, places: [...r.querySelectorAll(".slot")].map(box) }; })"""
# What sticks out of its place, lies on the name or on a button, or leaves the list.
WRONG = """() => [...document.querySelectorAll(".chats .branch-row")].filter((r) => r.checkVisibility()).flatMap((r) => {
  const out = [], name = r.querySelector("strong").textContent, at = (e) => e.getBoundingClientRect(), places = at(r.querySelector(".marks"));
  const meet = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  for (const b of r.querySelectorAll(".marks .action-mark")) if (at(b).left < places.left - 3 || at(b).right > places.right + 1) out.push([name, "outside its place", b.textContent]);
  for (const b of r.querySelectorAll("button")) if (b.checkVisibility({ opacityProperty: true })) { if (meet(at(b), places) && !(b.closest(".row-acts") && matchMedia("(pointer: fine)").matches)) out.push([name, "button on a place"]); if (b.closest(".acts") && meet(at(b), at(r.querySelector(".row-top")))) out.push([name, "button on the name"]); }
  if (at(r).right > innerWidth || r.scrollWidth > r.clientWidth + 1) out.push([name, "over the edge"]);
  return out; })"""


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class SidebarBase(Page):
    names = {"elm"}
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)

    def open_at(self, width, to="#chats", **more):
        page = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500, **more).new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url + to)
        page.locator(".chat-row:visible").first.wait_for()
        return page, errors, lambda name: page.locator(".branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")))

    def work(self, chat, title):
        self.c.say(chat, title)
        m = self.c.read(chat)["waiting"][-1]["id"]
        return self.c.reply("elm", chat, [m], "맡을게요", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]

    def again(self, page):
        """One more answer of the server, drawn."""
        with page.expect_response(lambda r: r.url.endswith("/api/state")):
            page.evaluate("refresh()")
        page.wait_for_timeout(100)


class Sidebar(SidebarBase):
    def test_nothing_moves_when_states_come_and_go(self):
        ids = self.grow("여행", ("숙소", "여행"), LONG, "걸음", "지난 일")
        self.c.change("user", ids["지난 일"], archived=True, anyway=True)
        for chat in ids.values():
            if chat:
                self.c.seen(chat, 1 << 40)
        for width in (320, 390, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                page.locator(".keep input:visible").click()
                row("지난 일").wait_for()
                before = page.evaluate(BOXES)
                one = 56 if width < 500 else 45
                self.assertEqual({(r["name"] == LONG, r["height"]) for r in before if not r["root"]}, {(False, one), (True, one + 20)})
                self.assertEqual({len(r["places"]) for r in before}, {2})
                columns = lambda rows, of: {tuple((p[0], p[2]) for p in r["places"][of:]) for r in rows}
                with_menu = [r for r in before if not r["root"] and r["name"] != "지난 일"]
                self.assertEqual(len(columns(with_menu, 0)), 1, before)
                # A mouse holds no room for the menu, so the states are in one column; a finger's menu takes room only in the rows that show it.
                self.assertEqual(len(columns([r for r in before if r["root"] or r["name"] == "지난 일"], 0)), 1, before)
                self.assertEqual(len(columns(before, 0)), 2 if width < 500 else 1, before)
                self.assertEqual(len({r["height"] - r["when"][1] for r in before if not r["root"]}), 1, before)
                self.assertEqual(page.evaluate(WRONG), [])
                chat = ids["여행"] if width == 320 else ids["숙소"] if width == 390 else ids[LONG]
                name = next(n for n, i in ids.items() if i == chat)
                task = self.work(chat, f"일 {width}")
                self.again(page)
                row(name).locator(".walk-ring[data-walk=doing]").wait_for(state="attached")  # its default step, taken up
                self.assertEqual(page.evaluate(BOXES), before)
                self.s.done("elm", task, 1, "completed", "요약")
                self.c.change_steps("elm", chat, self.c.steps("elm", chat)["version"], "걸음", [{"do": "add", "text": "하나"}, {"do": "add", "text": "둘"}])
                self.again(page)
                row(name).locator(".unread-count.has-unread").wait_for()
                self.assertEqual(row(name).locator(".slot").evaluate_all("(all) => all.map((s) => s.textContent)"), ["", "1"])
                self.assertIn("걸음 남음", row(name).locator(".chat-row").text_content())
                self.assertEqual(row(name).locator(".walk-ring").count(), 1)
                self.assertEqual((page.evaluate(BOXES), page.evaluate(WRONG), errors), (before, [], []))
                page.context.close()

    def test_the_walk_is_one_ring_and_what_is_folded_a_number_under_the_node(self):
        ids = self.grow("여행", ("숙소", "여행"), "걸음 없음")
        steps = lambda *changes: self.c.change_steps("elm", ids["여행"], self.c.steps("elm", ids["여행"])["version"] if self.c.steps("elm", ids["여행"])["version"] else 0, "걸음", list(changes))
        out = steps({"do": "add", "text": "하나"}, {"do": "add", "text": "둘"})
        first, second = (x["step"] for x in out["steps"])
        for width in (320, 390, 1280):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width, color_scheme="dark" if width == 390 else "light")
                page.emulate_media(reduced_motion="reduce")
                walked = lambda: row("여행").locator(".walk-ring").get_attribute("data-walk")
                for changes, walk, said in (
                        ([{"do": "status", "step": first, "status": "todo"}], "todo", "걸음 남음"),
                        ([{"do": "status", "step": first, "status": "doing", "evidence": "시작"}], "doing", "걸음 진행 중"),
                        ([{"do": "status", "step": first, "status": "done", "evidence": "확인"}, {"do": "status", "step": second, "status": "dropped", "evidence": "그만둠"}], "done", "남은 걸음 없음")):
                    if self.c.steps("elm", ids["여행"])["steps"][0]["status"] != changes[0]["status"]:
                        steps(*changes)
                    self.again(page)
                    self.until(walk, walked)
                    self.assertIn(said, row("여행").locator(".chat-row").text_content())
                    self.assertEqual(row("여행").locator(".arrow").get_attribute("title"), said)
                    edge = row("여행").locator(".arrow").evaluate("(e) => { const s = getComputedStyle(e, '::before'); return [s.borderTopWidth, s.borderTopColor, s.boxShadow, s.animationName]; }")
                    self.assertEqual(edge, ["2px", {"todo": "rgb(168, 157, 202)", "doing": "rgb(34, 180, 193)", "done": "rgb(120, 180, 134)"}[walk], "none", "none"])
                    self.assertEqual(row("걸음 없음").locator(".walk-ring").count(), 0)
                    self.assertEqual(page.evaluate(WRONG), [])
                self.assertEqual(row("여행").locator(".num.kids").inner_text(), "1")  # all descendants, open or folded
                wide = row("여행").locator("strong").bounding_box()["width"]
                row("여행").locator(".arrow").focus()
                page.keyboard.press("Enter")
                kids, arrow = row("여행").locator(".num.kids"), row("여행").locator(".arrow").bounding_box()
                at = kids.bounding_box()
                self.assertEqual((kids.inner_text(), row("여행").locator("strong").bounding_box()["width"]), ("1", wide))
                self.assertGreater(at["x"], arrow["x"] + arrow["width"] / 2)
                self.assertLessEqual(at["y"] + at["height"], row("여행").bounding_box()["y"] + row("여행").bounding_box()["height"])
                page.keyboard.press("Enter")
                steps({"do": "status", "step": first, "status": "todo"}, {"do": "status", "step": second, "status": "todo"})
                self.assertEqual(errors, [])
                page.context.close()

    def test_folded_and_drafts_and_hidden_keep_the_same_places(self):
        ids = self.grow("여행", ("숙소", "여행"))
        self.work(ids["숙소"], "숙소 고르기")
        self.c.seen(ids["숙소"], 1 << 40)  # with something unread it would stay listed under the folded one
        for width in (390, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width, "#chats" if width < 500 else "#new/H-1")  # on a phone the draft's screen has no list
                if width > 500:
                    row("새 갈래").wait_for()
                rows = page.evaluate(BOXES)
                self.assertEqual(len({r["height"] for r in rows if not r["root"]}), 1, rows)
                open_height = row("여행").bounding_box()["height"]
                row("여행").locator(".arrow").click()
                self.assertEqual(row("여행").bounding_box()["height"], open_height)
                self.assertEqual(row("여행").locator(".num.kids").get_attribute("aria-label"), "하위 갈래 1개")
                self.assertEqual((page.evaluate(WRONG), errors), ([], []))
                row("여행").locator(".arrow").click()
                page.context.close()
        self.c.seen("H-1", 1 << 40)
        self.c.hide("elm", True)
        for width in (390, 1200):
            with self.subTest(width=width, hidden=True):
                page = self.browser.new_context(viewport={"width": width, "height": 850}).new_page()
                page.goto(self.url + "#chats")
                head = page.locator(".tucked-head:visible")
                head.wait_for()
                quiet = head.bounding_box()["height"]
                self.c.say("H-1", "새 말")
                self.c.reply("elm", "H-1", [self.c.read("H-1")["waiting"][-1]["id"]], f"새 답 {width}", "noted")
                self.again(page)
                head.get_by_role("img", name=re.compile("새 메시지")).wait_for()
                self.assertEqual(head.bounding_box()["height"], quiet)
                page.context.close()
                self.c.seen("H-1", 1 << 40)

    def test_time_goes_on_in_place(self):
        real = self.s.clock
        fixed = int(real())
        frozen = lambda: fixed
        self.s.clock = frozen
        self.addCleanup(setattr, self.s, "clock", real)
        ids = self.grow("여행", ("숙소", "여행"), *(f"옆{n}" for n in range(12)))
        for width in (390, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                if width < 500:  # there the list is the screen: the row stays and only its words change
                    spot = row("숙소").locator(".chat-row")
                    spot.focus()
                    page.evaluate("() => { window.kept = document.activeElement; }")
                    was = spot.locator("time > span:last-child").inner_text()
                    self.s.clock = lambda: fixed + 600
                    try:
                        self.again(page)
                        self.until("10분 전", spot.locator("time > span:last-child").inner_text)
                    finally:
                        self.s.clock = frozen
                    self.assertEqual((was, page.evaluate("() => window.kept.isConnected && document.activeElement === window.kept"), errors), ("방금", True, []))
                    page.context.close()
                    continue
                box = page.locator("#chats")
                box.evaluate("(e) => { e.scrollTop = 150; window.kept = e.firstElementChild; }")
                spot = row("숙소").locator(".chat-row")
                spot.focus()
                at = box.evaluate("(e) => e.scrollTop")
                self.s._run(lambda db, now: db.execute("UPDATE messages SET at=at-3*3600 WHERE chat=?", (int(ids["숙소"][2:]),)) and db.execute("UPDATE chats SET created_at=created_at-3*3600 WHERE id=?", (int(ids["숙소"][2:]),)))
                self.again(page)
                self.until("3시간 전", row("숙소").locator("time > span:last-child").inner_text)
                self.assertRegex(row("숙소").locator("time").get_attribute("title"), "^마지막 활동 ")
                self.assertTrue(box.evaluate("(e) => e.firstElementChild === window.kept"))  # nothing was drawn again
                self.assertTrue(spot.evaluate("(e) => e === document.activeElement"))
                self.assertEqual((box.evaluate("(e) => e.scrollTop"), errors), (at, []))
                page.context.close()

    def test_what_comes_up_under_the_mouse_is_in_nothings_way(self):
        ids = self.grow("여행", ("숙소", "여행"), ("깊이2", "숙소"), ("깊이3", "깊이2"))
        for width in (344, 1200):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 850}).new_page()
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()
                for name in ids:
                    if name is None:
                        continue
                    row = page.locator(".branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{name}$")))
                    page.mouse.move(width - 2, 2)
                    before = page.evaluate(BOXES)
                    row.hover()
                    after = page.evaluate(BOXES)
                    old = next(r for r in before if r['name'] == name)
                    new = next(r for r in after if r['name'] == name)
                    self.assertEqual((new['title'], new['when']), (old['title'], old['when']))
                    self.assertEqual((page.evaluate(WRONG), row.locator("[data-slot=message] [role=img]").is_visible()), ([], True))
                    self.assertEqual(row.evaluate("""(r) => { const link = r.querySelector(".chat-row"), at = (e) => e.getBoundingClientRect(), words = document.createRange();
                      words.selectNodeContents(r.querySelector("strong"));
                      const opens = (b) => document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2)?.closest("a, button") === link;
                      const icons = [...r.querySelectorAll(":scope > .row-acts > button")].filter((b) => b.checkVisibility({ opacityProperty: true }));
                      return [icons.map((b) => b.className), Math.round(at(r).right - at(icons.at(-1)).right), opens(at(link)), opens(words.getClientRects()[0])]; }"""),
                        [["sprout", "put", "row-more"], 12, True, True], name)
                page.context.close()

    def test_said_by_name_reached_by_keys_and_a_name_for_now_looks_it(self):
        ids = self.grow("정한 이름")
        self.c.say("H-1", "제주 숙소 알아보자")
        first = self.c.start("elm", message=self.c.read("H-1")["waiting"][-1]["id"])["id"]
        task = self.work(ids["정한 이름"], "예약")
        self.s.done("elm", task, 1, "completed", "요약")
        said = {c["id"]: c.get("provisional", False) for c in self.c.state()["chats"]}
        self.assertEqual((said[first], said[ids["정한 이름"]], said["H-1"]), (True, False, False))
        for width in (390, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                temp, named = row("제주 숙소 알아보자"), row("정한 이름")
                style = lambda r: r.locator("strong").evaluate("(e) => getComputedStyle(e).fontStyle")
                self.assertEqual((style(temp), style(named)), ("italic", "normal"))
                self.assertIn("임시 제목", temp.locator(".chat-row").inner_text())
                link = page.get_by_role("link", name=re.compile(r"정한 이름.*마지막 활동.*전|정한 이름.*마지막 활동.*방금"))
                self.assertEqual(link.count(), 1)
                self.assertEqual(page.get_by_role("link", name=re.compile("정한 이름.*내 차례 1")).count(), 1)
                named.locator(".chat-row").focus()
                page.keyboard.press("Enter")
                page.locator(".head h1", has_text="정한 이름").wait_for()
                self.assertEqual(errors, [])
                page.context.close()
        self.c.change("user", first, title="제주 여행")
        self.assertNotIn("provisional", next(c for c in self.c.state()["chats"] if c["id"] == first))


class RootAvatarFold(SidebarBase):
    names = {"elm", "lark"}

    def test_avatar_folds_without_changing_root_navigation(self):
        ids = self.grow("여행", ("숙소", "여행"))
        for chat in ids.values():
            self.c.seen(chat, 1 << 40)
        for width in (390, 1280):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                root = lambda: row("elm")
                button = lambda: root().locator('[data-fold="H-1"]')
                self.assertEqual((button().get_attribute("aria-expanded"), button().locator(".avatar").count(), root().locator(".root-fold-indicator").count()), ("true", 1, 0))
                self.assertTrue(button().get_attribute("aria-label"))
                self.assertEqual((row("lark").locator(".avatar").count(), row("lark").locator("[data-fold]").count()), (1, 0))
                self.assertEqual(root().locator(".acts button").count(), 2)
                if width < 500:
                    button().tap()
                else:
                    button().focus(); page.keyboard.press("Enter")
                    self.assertEqual(page.evaluate("document.activeElement.dataset.fold"), "H-1")
                self.assertEqual((button().get_attribute("aria-expanded"), root().locator(".root-fold-indicator").count(), row("여행").count()), ("false", 1, 0))
                page.reload(); button().wait_for()
                self.assertEqual((button().get_attribute("aria-expanded"), root().locator(".root-fold-indicator").count()), ("false", 1))
                page.goto(self.url + f"#chat/{ids['숙소']}")
                page.locator(".head h1").wait_for()
                if width >= 500:
                    self.assertEqual((button().get_attribute("aria-expanded"), row("숙소").count()), ("false", 1))
                header = page.locator(".head .head-root-link")
                header.tap() if width < 500 else header.click()
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                self.assertTrue(page.url.endswith("#chat/H-1"))
                page.goto(self.url + "#chats"); button().wait_for(); button().click()
                root().locator(".chat-row").click()
                page.locator(".head h1", has_text=re.compile("^elm$")).wait_for()
                self.assertTrue(page.url.endswith("#chat/H-1"))
                self.assertEqual(errors, [])
                page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class RootAvatarFoldInWebKit(RootAvatarFold):
    engine = "webkit"


class FoldedAndPinned(SidebarBase):
    def test_a_folded_one_lists_what_needs_the_user_and_what_is_pinned_once_each(self):
        ids = self.grow("여행", ("숙소", "여행"), ("조식", "숙소"), ("창가", "숙소"), ("맛집", "여행"), ("교통", "여행"))
        for chat in ids.values():
            self.c.seen(chat, 1 << 40)

        def news(name):
            self.c.say(ids[name], "?")
            self.c.reply("elm", ids[name], [self.c.read(ids[name])["waiting"][-1]["id"]], "답", "noted")

        for width in (320, 390, 1280):
            with self.subTest(width=width):
                for name in ("조식", "숙소", "교통"):
                    news(name)
                page, errors, row = self.open_at(width)
                names = lambda: page.locator(".chats .branch-row:visible strong").all_inner_texts()
                all_of_them = names()
                row("여행").locator(".arrow").click()
                # Original ancestors and sibling order are retained.
                self.assertEqual(names(), ["elm", "여행", "숙소", "조식", "교통"])
                self.assertEqual(row("조식").locator(".under").count(), 0)
                self.assertEqual(row("여행").locator(".num.kids").inner_text(), "5")  # all descendants
                self.assertEqual(row("여행").locator(".marks .action-mark, .unread-count.has-unread").count(), 0)  # not counted a second time
                self.assertEqual(row("조식").locator(".arrow").count(), 0)
                # pinned by the menu, by keys
                row("여행").locator(".arrow").click()
                self.assertEqual(names(), all_of_them)
                more = row("맛집").locator(".row-more")
                more.focus()
                page.keyboard.press("Enter")
                page.get_by_role("menuitem", name="Pin 하기").click()
                row("맛집").locator(".pin-button.pinned").wait_for()
                self.assertEqual(names(), all_of_them)  # it stays where it is
                for name in ("조식", "교통"):
                    self.c.seen(ids[name], 1 << 40)
                self.again(page)
                row("여행").locator(".arrow").click()
                self.assertEqual(names(), ["elm", "여행", "숙소", "맛집"])  # read: gone by itself; pinned: listed
                self.assertEqual(row("숙소").locator(".under").count(), 0)
                self.c.seen(ids["숙소"], 1 << 40)
                self.again(page)
                self.assertEqual(names(), ["elm", "여행", "맛집"])
                self.assertEqual(row("맛집").locator(".chat-row").get_attribute("href"), f"#chat/{ids['맛집']}")
                self.assertEqual(page.evaluate(WRONG), [])
                if width < 500:  # the menu is always there for a finger and stops short of the name
                    for name in ("여행", "맛집"):
                        menu, title = row(name).locator(".row-more").bounding_box(), row(name).locator(".row-top").bounding_box()
                        self.assertEqual((menu["width"], menu["height"]), (44, 28))
                        self.assertGreaterEqual(menu["y"], title["y"] + title["height"])
                self.c.pin(ids["맛집"], False)
                self.again(page)
                self.assertEqual(names(), ["elm", "여행"])
                row("여행").locator(".arrow").click()
                self.assertEqual(errors, [])
                page.context.close()


class RecursiveFold(SidebarBase):
    def test_projection_preserves_tree_and_temporary_expansion(self):
        ids = self.grow("A", ("B", "A"), ("C", "B"), ("D", "C"), ("숨김1", "C"), ("숨김2", "B"), ("E", "A"), ("F", "E"), ("숨김4", "E"), ("숨김3", "A"))
        for chat in ids.values():
            self.c.seen(chat, 1 << 40)
        self.c.pin(ids["F"], True)
        for width in (390, 1280):
            with self.subTest(width=width):
                for chat in ids.values():
                    self.c.seen(chat, 1 << 40)
                page, errors, row = self.open_at(width)
                names = lambda: page.locator(".chats .branch-row:visible strong").all_inner_texts()
                (row("C").locator(".arrow").tap() if width < 500 else row("C").locator(".arrow").click())  # saved closed
                (row("A").locator(".arrow").tap() if width < 500 else row("A").locator(".arrow").click())
                self.assertEqual(names(), ["elm", "A", "E", "F"])
                self.assertEqual(row("A").locator(".num.kids").inner_text(), "9")
                if width < 500:
                    fold_state = page.evaluate("localStorage.getItem('branches')")
                    row("E").locator(".arrow").tap()
                    self.assertEqual(names(), ["elm", "A", "E", "F", "숨김4"])
                    row("E").locator(".arrow").tap()
                    self.assertEqual(names(), ["elm", "A", "E", "F"])
                    self.assertEqual(page.evaluate("localStorage.getItem('branches')"), fold_state)
                page.goto(self.url + f"#chat/{ids['D']}")
                page.locator(".head h1").wait_for()
                if width < 500:
                    page.goto(self.url + "#chats")  # current path is not projected after leaving it
                    self.assertEqual(names(), ["elm", "A", "E", "F"])
                    page.goto(self.url + f"#chat/{ids['D']}")
                    page.locator(".head h1").wait_for()
                else:
                    self.assertEqual(names(), ["elm", "A", "B", "C", "D", "E", "F"])
                    self.assertEqual(row("A").locator(".num.kids").inner_text(), "9")
                    self.assertEqual(page.locator(".chats .under").count(), 0)
                    self.assertEqual(row("C").locator(".arrow").get_attribute("aria-expanded"), "false")
                    row("C").locator(".arrow").focus(); page.keyboard.press("Enter")
                    self.assertEqual(names(), ["elm", "A", "B", "C", "D", "숨김1", "E", "F"])
                    self.assertEqual(row("C").locator(".arrow").get_attribute("aria-expanded"), "true")
                    page.keyboard.press("Enter")
                    self.assertEqual(names(), ["elm", "A", "B", "C", "D", "E", "F"])
                    row("C").locator(".arrow").click()
                    row("A").locator(".arrow").click()
                    self.assertEqual(row("C").locator(".arrow").get_attribute("aria-expanded"), "false")
                    row("A").locator(".arrow").click()
                    self.assertEqual(names(), ["elm", "A", "B", "C", "D", "E", "F"])
                page.goto(self.url + "#chats")
                (row("A").locator(".arrow").tap() if width < 500 else row("A").locator(".arrow").click())
                self.assertEqual(row("C").locator(".arrow").get_attribute("aria-expanded"), "false")
                self.assertEqual(row("숨김1").count(), 0)
                self.assertEqual(errors, [])
                page.context.close()
        self.c.pin(ids["F"], False)


    def test_multiple_targets_keep_ancestors_without_reading_or_unarchiving(self):
        ids = self.grow("A", ("B", "A"), ("C", "B"), ("D", "C"), ("E", "A"), ("F", "E"), ("G", "A"), ("H", "G"), ("숨김", "A"))
        for chat in ids.values():
            self.c.seen(chat, 1 << 40)
        self.c.pin(ids["D"], True)
        self.c.say(ids["F"], "새 소식")
        self.c.reply("elm", ids["F"], [self.c.read(ids["F"])["waiting"][-1]["id"]], "답", "noted")
        task = self.work(ids["H"], "결정")
        self.c.propose("elm", task, "어디로?", ["가", "나"], "가", "이유")
        self.c.contact("elm", "question", "날짜", "며칠이에요?", task)
        self.c.change("user", ids["B"], archived=True, anyway=True)
        before = {c["id"]: (c["unread"], c["archived"]) for c in self.c.state()["chats"] if c["id"] in ids.values()}
        page, errors, row = self.open_at(1280, color_scheme="dark")
        row("A").locator(".arrow").click()
        names = page.locator(".chats .branch-row:visible strong").all_inner_texts()
        self.assertEqual(names, ["elm", "A", "B", "C", "D", "E", "F", "G", "H"])
        self.assertEqual(row("B").locator(".away-mark").count(), 1)
        self.assertEqual(row("D").locator(".pin-mark").count(), 1)
        self.assertEqual(row("F").locator(".unread-count.has-unread").count(), 1)
        self.assertEqual(row("H").locator(".action-mark").count(), 1)
        self.assertEqual(page.locator(".chats .under").count(), 0)
        self.assertEqual(row("A").locator(".num.kids").inner_text(), "7")  # B is put away: on the way, not counted
        after = {c["id"]: (c["unread"], c["archived"]) for c in self.c.state()["chats"] if c["id"] in ids.values()}
        self.assertEqual(after, before)
        self.assertEqual(errors, [])
        page.context.close()



@unittest.skipUnless(sync_playwright, "playwright is not installed")
class RecursiveFoldInWebKit(RecursiveFold):
    engine = "webkit"


class RowMenu(SidebarBase):
    SHOWN = """(r) => [...r.querySelectorAll(":scope > .row-acts > button")].filter((b) => b.checkVisibility({ opacityProperty: true })).map((b) => b.className)"""
    ITEMS = ["새 갈래 시작하기", "보관하기", "Pin 하기"]

    def archived(self, chat):
        return next(c["archived"] for c in self.c.state()["chats"] if c["id"] == chat)

    def test_small_by_its_button_by_keys_and_shut_from_outside(self):
        ids = self.grow("여행", ("숙소", "여행"))
        page, errors, row = self.open_at(1200, "#chat/H-1")
        more, menu = row("숙소").locator(".row-more"), page.locator(".row-menu")
        row("여행").locator(".chat-row").focus()
        page.keyboard.press("Enter")
        page.locator(".head h1", has_text="여행").wait_for()
        page.mouse.move(1100, 5)
        page.evaluate("document.activeElement.blur()")
        self.assertEqual(row("여행").evaluate(self.SHOWN), [])  # the open one looks open and no more
        tab = "Alt+Tab" if self.engine == "webkit" else "Tab"  # Safari's keys pass links by without it
        row("숙소").locator(".chat-row").focus()
        page.keyboard.press(f"Shift+{tab}")
        page.keyboard.press(tab)
        self.assertEqual(row("숙소").evaluate(self.SHOWN), ["sprout", "put", "row-more"])
        page.keyboard.press(tab)
        page.keyboard.press(tab)
        page.keyboard.press(tab)
        self.assertTrue(more.evaluate("(e) => e === document.activeElement"))
        page.keyboard.press("Enter")
        focused = lambda: page.evaluate("document.activeElement.textContent")
        self.assertEqual((menu.get_by_role("menuitem").all_inner_texts(), focused(), more.get_attribute("aria-expanded")), (self.ITEMS, self.ITEMS[0], "true"))
        box, at = menu.bounding_box(), more.bounding_box()
        self.assertTrue(box["width"] <= 260 and box["height"] <= 140, box)
        self.assertLessEqual(abs(box["x"] + box["width"] - (at["x"] + at["width"])), 1)
        self.assertLessEqual(min(abs(box["y"] - at["y"] - at["height"]), abs(box["y"] + box["height"] - at["y"])), 3)
        self.assertEqual(page.locator("dialog").is_visible(), False)
        page.keyboard.press("ArrowDown")
        self.assertEqual(focused(), self.ITEMS[1])
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        self.assertEqual(focused(), self.ITEMS[0])
        self.again(page)  # an answer of the server with nothing new leaves it
        self.assertTrue(menu.is_visible())
        self.below("H-1", "새로 온 것")  # the list is drawn again under it
        self.again(page)
        page.keyboard.press("Escape")
        self.assertEqual((menu.is_visible(), more.evaluate("(e) => e === document.activeElement"), more.get_attribute("aria-expanded")), (False, True, "false"))
        for close in (lambda: more.click(), lambda: page.mouse.click(1100, 400)):  # its own button again, and a press elsewhere
            row("숙소").hover()
            more.click()
            menu.wait_for()
            close()
            menu.wait_for(state="hidden")
        row("숙소").hover()
        more.click()
        row("여행").hover()
        row("여행").locator(".row-more").click()  # from one row to another
        self.assertEqual(menu.get_attribute("aria-label"), "‘여행’ 갈래 메뉴")
        self.c.change("user", ids["여행"], archived=True, anyway=True)  # put away elsewhere meanwhile
        self.again(page)
        menu.wait_for(state="hidden")
        self.assertEqual(errors, [])

    def test_at_the_foot_of_a_long_list_it_opens_upward_and_goes_when_scrolled_away(self):
        self.grow(*(f"갈래{n}" for n in range(30)))
        for width in (320, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                box = page.locator("#chats" if width > 500 else ".scroll:has(.chats)")
                box.evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
                last, menu = row("갈래29"), page.locator(".row-menu")
                if width > 500:
                    last.hover()
                    last.locator(".row-more").click()
                else:
                    last.locator(".row-more").tap()
                    self.assertGreaterEqual(menu.get_by_role("menuitem").first.bounding_box()["height"], 44)
                at, was = menu.bounding_box(), box.evaluate("(e) => e.scrollTop")
                self.assertTrue(at["x"] >= 0 and at["y"] >= 0 and at["x"] + at["width"] <= width and at["y"] + at["height"] <= 850, at)
                self.again(page)
                self.assertEqual((box.evaluate("(e) => e.scrollTop"), menu.is_visible()), (was, True))  # neither moves the other
                box.evaluate("(e) => { e.scrollTop = 0; }")
                menu.wait_for(state="hidden")
                self.assertEqual(errors, [])
                page.context.close()

    def test_putting_away_from_it_still_asks_first(self):
        ids = self.grow("여행")
        self.c.say(ids["여행"], "아직 답 없는 말")
        page, errors, row = self.open_at(1200)
        more = row("여행").locator(".row-more")
        more.focus()
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        dialog = page.locator("dialog")
        dialog.get_by_text("아직 답을 기다리는 말이 있어요").wait_for()
        self.assertFalse(self.archived(ids["여행"]))
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        self.until(True, lambda: more.evaluate("(e) => e === document.activeElement"))  # back where it was asked from
        self.assertEqual((self.archived(ids["여행"]), errors), (False, []))

    def test_beside_tasks_under_their_steps_the_list_still_asks_and_leads_to_them(self):
        branch = self.grow("여행")["여행"]
        task = self.work(branch, "기차표 예약")
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "이름", [{"do": "edit", "step": out["steps"][0]["step"], "text": "교통편 결정"}])
        for width in (320, 1200):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)
                if width < 500:
                    row("여행").locator(".row-more").tap()
                else:
                    row("여행").hover()
                    row("여행").locator(".row-more").click()
                self.assertEqual(page.locator(".row-menu [role=menuitem]").all_inner_texts(), self.ITEMS)
                page.get_by_role("menuitem", name="보관하기").click()
                page.locator("dialog").get_by_text("끝나지 않은 작업 1").wait_for()  # still asked first
                page.keyboard.press("Escape")
                self.assertFalse(self.archived(branch))
                row("여행").locator(".chat-row").click()
                if width < 500:
                    page.locator(".walk-btn").click()
                step = page.locator(".progress-steps > li", has_text="교통편 결정")
                step.locator("> details > summary").click()
                step.locator(f"#own-{task} summary").click()
                step.get_by_role("link", name="작업 보기").wait_for()
                self.assertEqual(errors, [])
                page.context.close()


class ForcedColors(SidebarBase):
    def test_states_are_outlined_where_colours_are_forced(self):
        ids = self.grow("여행")
        task = self.work(ids["여행"], "일")
        self.s.done("elm", task, 1, "completed", "요약")
        page, errors, row = self.open_at(1200, forced_colors="active")
        self.assertTrue(page.evaluate("matchMedia('(forced-colors: active)').matches"))
        self.assertEqual({b for b in row("여행").locator(".marks .action-mark").evaluate_all("(all) => all.map((e) => getComputedStyle(e).outlineStyle)")}, {"solid"})
        edge = row("여행").locator(".node, .arrow").evaluate("(e) => [getComputedStyle(e, '::before').borderTopStyle, getComputedStyle(e, '::before').borderTopWidth]")
        self.assertEqual(edge, ["solid", "2px"])  # a forced colour still leaves the step's edge visible
        self.assertEqual(errors, [])


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class SidebarInWebKit(Sidebar):
    engine = "webkit"


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class RowMenuInWebKit(RowMenu):
    engine = "webkit"
