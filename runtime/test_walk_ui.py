"""Synthetic browser checks of the steps of a branch: the header that counts them and the list it opens."""
from datetime import datetime, timedelta, timezone

from steps import AT_ONCE
from test_ui import Page

# Contrast of the text of an element against the first painted background under it.
CONTRAST = """(e) => {
  const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
  const light = (c) => c.slice(0, 3).map((v) => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((n, v, i) => n + v * [.2126, .7152, .0722][i], 0);
  let under = e, back;
  while ((back = rgb(getComputedStyle(under).backgroundColor))[3] === 0) under = under.parentElement;
  const [a, b] = [light(rgb(getComputedStyle(e).color)), light(back)].sort((x, y) => y - x);
  return (a + .05) / (b + .05);
}"""
SHOWN = """(row) => { const list = row.closest('.by-step').getBoundingClientRect(), r = row.getBoundingClientRect(); return r.top >= list.top - 1 && r.bottom <= list.bottom + 1; }"""


# The road as drawn: how far its nearest point is from each mark in view, how many of its points lie on words, and how far it ends from the goal.
ROAD = """(road) => {
  const base = road.getBoundingClientRect(), list = road.querySelector('.by-step').getBoundingClientRect(), points = [];
  for (const path of road.querySelectorAll('.road-line path')) for (let n = 0, all = path.getTotalLength(); n <= all; n += 2) { const p = path.getPointAtLength(n); points.push([p.x + base.left, p.y + base.top]); }
  const inside = (r) => points.filter(([x, y]) => x > r.left && x < r.right && y > r.top && y < r.bottom && y < list.bottom).length;
  let words = 0;
  const walk = document.createTreeWalker(road.querySelector('.by-step'), NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) { const t = walk.currentNode, range = document.createRange(); range.selectNodeContents(t); if (t.parentElement.checkVisibility()) for (const r of range.getClientRects()) words += inside({ left: r.left, right: Math.min(r.right, t.parentElement.getBoundingClientRect().right), top: r.top, bottom: r.bottom }); }
  const far = [...road.querySelectorAll('.walk-mark > *')].map((m) => m.getBoundingClientRect()).filter((r) => r.top > list.top + 20 && r.bottom < list.bottom - 20)
    .map((r) => Math.min(...points.map(([x, y]) => Math.hypot(x - (r.left + r.width / 2), y - (r.top + r.height / 2)) - r.height / 2)));
  const goal = road.querySelector('.walk-goal')?.getBoundingClientRect(), end = goal && Math.min(...points.map(([x, y]) => Math.hypot(x - (goal.left + goal.width / 2), y - goal.top)));
  let covered = 0; // points of the road on a mark, as far as the list shows it
  for (const m of road.querySelectorAll('.walk-mark > *')) { const r = m.getBoundingClientRect(); covered += inside({ left: r.left, right: r.right, top: Math.max(r.top, list.top), bottom: r.bottom }); }
  return { covered, words, far: Math.max(0, ...far), marks: far.length, end, past: road.querySelectorAll('.road-past').length, next: road.querySelectorAll('.road-next').length };
}"""


class Walk(Page):
    PURPOSE = "합성 여행을 무리 없이 다녀오기 " * 8

    def branch(self, many=30, doing=20):
        self.c.state()
        branch = self.grow("여행")["여행"]
        out = self.c.steps("elm", branch)
        add = [{"do": "add", "text": f"걸음 {n} " + "긴설명" * 20, **({"status": "done", "evidence": "합성"} if n < doing else {})} for n in range(1, many + 1)]
        self.c.change_steps("elm", branch, out["version"], "계획", add)
        self.status(branch, doing, "doing")
        self.c.set_purpose(branch, self.PURPOSE.strip(), 0)
        return branch

    def step(self, branch, n):
        return next(x for x in self.c.steps("elm", branch)["steps"] if x["text"].startswith(f"걸음 {n} "))["step"]

    def status(self, branch, n, status):
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "status", "step": self.step(branch, n), "status": status, "evidence": "합성"}])

    def open(self, branch, width, scheme="light"):
        page = self.browser.new_context(viewport={"width": width, "height": 800}, has_touch=width < 500, is_mobile=width < 500, color_scheme=scheme).new_page()
        page.set_default_timeout(8000)
        page.goto(self.url + f"#chat/{branch}")
        page.locator("#strip").wait_for()
        if width < 1180:
            page.locator("#strip").click()
        page.locator(".progress-steps").wait_for()
        return page

    def poke(self, page):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    def test_header_counts_and_one_line_each_with_purpose_below(self):
        branch = self.branch()
        for width in (320, 390, 1280):
            for scheme in ("light", "dark"):
                with self.subTest(width=width, scheme=scheme):
                    page = self.open(branch, width, scheme)
                    self.assertEqual(page.locator("#strip").inner_text().strip(), "19/30")
                    self.assertEqual((page.locator(".strip").count(), page.locator("#steps").count()), (0, 0))
                    self.assertNotIn("작업 0", page.locator("body").inner_text())
                    heights = page.locator(".progress-steps summary").evaluate_all("(all) => all.map((e) => e.getBoundingClientRect().height)")
                    self.assertLess(max(heights), 50)
                    self.assertEqual(page.locator(".walk-more:visible").count(), 0)
                    foot = page.locator(".walk-purpose")
                    self.assertLess(foot.bounding_box()["height"], 45)
                    self.assertTrue(foot.evaluate("(e) => e.getBoundingClientRect().bottom <= innerHeight && e.lastChild.scrollWidth > e.lastChild.clientWidth"))
                    self.assertGreater(page.locator(".by-step").evaluate("(e) => e.scrollHeight - e.clientHeight"), 0)
                    self.assertEqual(page.locator(".by-step").evaluate("(e) => e.scrollWidth - e.clientWidth"), 0)
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                    for part in (".progress-steps li.on .step-text", ".progress-steps li.on .badge", ".progress-steps li.ok .badge", ".walk-purpose"):
                        self.assertGreaterEqual(page.locator(part).first.evaluate(CONTRAST), 4.5, part)
                    page.context.close()

    def test_opens_on_what_is_being_done_and_moves_only_when_that_changes(self):
        branch = self.branch()
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self.open(branch, width)
                list_, now = page.locator(".by-step"), page.locator(f'[data-step="{self.step(branch, 20)}"]')
                self.assertTrue(now.evaluate(SHOWN))
                list_.evaluate("(e) => { e.scrollTop = 0; }")
                out = self.c.steps("elm", branch)
                self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "add", "text": f"더한 걸음 {width}"}])
                self.poke(page)
                page.get_by_text(f"더한 걸음 {width}").first.wait_for(state="attached")
                self.assertEqual(list_.evaluate("(e) => e.scrollTop"), 0)
                for n in range(20, 27):
                    self.status(branch, n, "done")
                self.status(branch, 27, "doing")
                self.poke(page)
                later = page.locator(f'li.on[data-step="{self.step(branch, 27)}"]')
                later.wait_for()
                self.assertTrue(later.evaluate(SHOWN))
                self.status(branch, 27, "todo")
                for n in range(26, 19, -1):
                    self.status(branch, n, "todo")
                self.status(branch, 20, "doing")
                page.context.close()

    def test_keyboard_opens_the_list_and_one_step_and_keeps_its_place(self):
        branch = self.branch(many=4, doing=2)
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 800}).new_page()
                page.set_default_timeout(8000)
                page.goto(self.url + f"#chat/{branch}")
                button = page.locator("#strip")
                button.focus()
                if width == 390:
                    page.keyboard.press("Enter")
                    self.assertEqual(button.get_attribute("aria-expanded"), "true")
                    page.keyboard.press("Escape")
                    self.assertEqual((page.locator("#drop").count(), page.evaluate("document.activeElement.id")), (0, "strip"))
                    page.keyboard.press("Enter")
                else:
                    page.keyboard.press("Enter")  # it stands open already: folds it
                    page.locator("#panel").wait_for(state="hidden")
                    self.assertEqual(page.evaluate("document.activeElement.id"), "strip")
                    page.keyboard.press("Enter")
                summary = page.locator(".progress-steps li.on summary")
                summary.focus()
                page.keyboard.press("Enter")
                page.locator(".walk-more:visible .step-full").wait_for()
                out = self.c.steps("elm", branch)
                self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "add", "text": f"뒤의 걸음 {width}"}])
                self.poke(page)
                page.get_by_text(f"뒤의 걸음 {width}").first.wait_for(state="attached")
                self.assertEqual(page.locator(".walk-more:visible").count(), 1)
                self.assertTrue(page.evaluate("Boolean(document.activeElement.closest('li.on'))"))
                page.context.close()

    def test_a_shut_step_still_says_that_its_task_is_late(self):
        self.c.state()
        branch = self.grow("여행")["여행"]
        self.c.say(branch, "할 일")
        word = self.c.read(branch)["waiting"][-1]["id"]
        task = self.c.reply("elm", branch, [word], "네", "taking", "합성 작업", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now - 3600, int(task[2:]))))
        page = self.open(branch, 390)
        line = page.locator(".progress-steps > li > details > summary")
        late = page.evaluate(f"fetch('/api/chats/{branch}').then((r) => r.json()).then((d) => d.tasks['{task}'].stalled)")
        self.assertTrue(late)
        self.assertIn(late, line.locator(".badge.bad").all_inner_texts())
        self.assertEqual(page.locator(".walk-more:visible").count(), 0)

    def road(self, page, **want):
        page.locator(".road-line path").first.wait_for(state="attached")
        page.wait_for_timeout(100)  # a frame after what moved it
        got = page.locator(".walk-road").evaluate(ROAD)
        self.assertEqual((got["words"], got["covered"]), (0, 0), got)
        self.assertLess(got["far"], 7, got)
        self.assertLess(got["end"], 3, got)
        for key, value in want.items():
            self.assertEqual(got[key], value, got)
        return got

    def test_pairs_and_one_road_to_the_goal_that_follows_the_list(self):
        branch = self.branch()
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "add", "text": "함께 가", "sequence": 31}, {"do": "add", "text": "함께 나", "sequence": 31}])
        for width in (320, 390, 1280):
            with self.subTest(width=width):
                page = self.open(branch, width)
                self.assertGreater(self.road(page, past=1, next=1)["marks"], 5)
                shoes = page.locator(".walk-mark .foot-mark").first.locator(".shoe").evaluate_all("(all) => all.map((e) => e.getBoundingClientRect().toJSON())")
                self.assertEqual(len(shoes), 2)
                self.assertTrue(shoes[0]["x"] < shoes[1]["x"] and shoes[0]["y"] < shoes[1]["y"])
                page.locator(".progress-steps li.on summary").click()
                self.road(page)
                page.locator(".by-step").evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
                self.road(page)
                page.context.close()

    # How many roads are still watched; and, for one burst of scrolling, how often the road was drawn and the page measured.
    WATCHED = """(() => { const Real = window.ResizeObserver, live = window.watched = new Set();
      window.ResizeObserver = class extends Real { observe(el) { if (el.classList.contains('walk-road')) live.add(this); super.observe(el); } disconnect() { live.delete(this); super.disconnect(); } }; })()"""
    BURST = """(list) => new Promise((done) => {
      const line = list.closest('.walk-road').querySelector('.road-line'), rect = Element.prototype.getBoundingClientRect;
      let drawn = 0, read = 0;
      const seen = new MutationObserver((all) => { drawn += all.length; });
      seen.observe(line, { childList: true });
      Element.prototype.getBoundingClientRect = function () { read += 1; return rect.call(this); };
      list.scrollTop = list.scrollTop > 200 ? 100 : 900;
      for (let n = 0; n < 60; n++) list.dispatchEvent(new Event('scroll'));
      requestAnimationFrame(() => requestAnimationFrame(() => { Element.prototype.getBoundingClientRect = rect; seen.disconnect();
        done({ drawn, read, length: [...line.children].reduce((n, p) => n + p.getAttribute('d').length, 0) }); }));
    })"""

    def test_a_long_road_is_drawn_once_a_frame_and_one_that_left_is_let_go(self):
        branch = self.branch(many=AT_ONCE, doing=AT_ONCE // 2)
        for chunk in range(200 // AT_ONCE):
            out = self.c.steps("elm", branch)
            self.c.change_steps("elm", branch, out["version"], "긴 길", [{"do": "add", "text": f"먼 걸음 {chunk}-{n}"} for n in range(AT_ONCE)])
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self.browser.new_context(viewport={"width": width, "height": 800}).new_page()
                page.set_default_timeout(8000)
                page.add_init_script(self.WATCHED)
                page.goto(self.url + f"#chat/{branch}")

                def shown():
                    if width < 1180:
                        page.locator("#strip").click()
                    page.locator(".road-line path").first.wait_for(state="attached")

                def watched(n):
                    self.until(n, lambda: page.evaluate("window.watched.size"))  # the page forbids a string to be waited on
                    self.assertEqual(page.evaluate("window.watched.size"), n)

                shown()
                for n in range(5):
                    out = self.c.steps("elm", branch)
                    self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "add", "text": f"갱신 {width} {n}"}])
                    self.poke(page)
                    page.get_by_text(f"갱신 {width} {n}").first.wait_for(state="attached")
                    watched(1)
                for _ in range(3):
                    got = page.locator(".by-step").evaluate(self.BURST)
                    self.assertEqual(got["drawn"], 1, got)
                    self.assertLessEqual(got["read"], 6, got)  # not one for each of the steps
                    self.assertLess(got["length"], 6000, got)  # only what is in view
                for top in (0, 17, 1234, 10 ** 6):
                    page.locator(".by-step").evaluate(f"(e) => {{ e.scrollTop = {top}; }}")
                    self.road(page)
                if width < 1180:
                    for _ in range(3):
                        page.keyboard.press("Escape")
                        watched(0)
                        shown()
                        watched(1)
                    page.keyboard.press("Escape")
                else:
                    for _ in range(3):
                        page.locator("#panel").get_by_role("button", name="접기").click()
                        watched(0)
                        page.locator("#strip").click()
                        watched(1)
                    page.goto(self.url + "#now")
                watched(0)
                if width < 1180:
                    self.assertLessEqual(page.locator(".head p.path").evaluate("(e) => e.scrollWidth - e.clientWidth"), 0)
                page.context.close()

    def test_all_done_is_walked_to_the_goal_and_no_steps_leave_no_road(self):
        branch = self.branch(many=3, doing=3)
        self.status(branch, 3, "done")
        page = self.open(branch, 390)
        self.road(page, past=1, next=0)
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "remove", "step": x["step"]} for x in out["steps"]])
        self.poke(page)
        page.locator(".road-line path").first.wait_for(state="detached")
        self.assertEqual(page.locator(".walk-goal").count(), 1)

    def test_parallel_steps_are_dots_under_one_number_and_a_branch_without_steps_keeps_its_line(self):
        branch = self.branch(many=1, doing=1)
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [{"do": "add", "text": "함께 가", "sequence": 2}, {"do": "add", "text": "함께 나", "sequence": 2}])
        page = self.open(branch, 1280)
        self.assertEqual(page.locator(".walk-no").all_inner_texts(), ["1", "2", ""])
        self.assertEqual((page.locator(".walk-dot").count(), page.locator(".walk-mark .foot-mark").count()), (2, 1))
        self.c.say("H-1", "할 일")
        word = self.c.read("H-1")["waiting"][-1]["id"]
        self.c.reply("elm", "H-1", [word], "네", "taking", "합성 작업", "끝", datetime.now(timezone.utc) + timedelta(hours=3))
        page.goto(self.url + "#chat/H-1")
        page.locator("#panel .task", has_text="합성 작업").wait_for()
        self.assertIn("이 대화의 작업 1", page.locator("#panel h2").inner_text())
        self.assertEqual(page.locator(".walk-btn").count(), 0)
        page.set_viewport_size({"width": 390, "height": 800})
        page.locator(".strip", has_text="작업 1").click()
        page.locator("#drop .task", has_text="합성 작업").wait_for()
