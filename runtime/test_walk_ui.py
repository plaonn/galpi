"""Synthetic browser checks of the steps of a branch: the header that counts them and the list it opens."""
from datetime import datetime, timedelta, timezone
import os

from steps import AT_ONCE
from test_chat import ended_as_before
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

    def branch(self, many=30, doing=20, purpose=True, name="여행"):
        self.c.state()
        branch = self.grow(name)[name]
        out = self.c.steps("elm", branch)
        add = [{"do": "add", "text": f"걸음 {n} " + "긴설명" * 20, **({"status": "done", "evidence": "합성"} if n < doing else {})} for n in range(1, many + 1)]
        self.c.change_steps("elm", branch, out["version"], "계획", add)
        self.status(branch, doing, "doing")
        if purpose:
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
                    self.assertLess(max(heights), 80)  # three lines of a title at the most
                    self.assertEqual(page.locator(".walk-more:visible").count(), 0)
                    foot = page.locator(".walk-purpose")
                    self.assertTrue(foot.evaluate("(e) => e.getBoundingClientRect().bottom <= innerHeight && e.lastChild.scrollHeight > e.lastChild.clientHeight"))
                    self.assertIn(self.PURPOSE.strip(), foot.inner_text())
                    self.assertGreater(page.locator(".by-step").evaluate("(e) => e.scrollHeight - e.clientHeight"), 0)
                    self.assertEqual(page.locator(".by-step").evaluate("(e) => e.scrollWidth - e.clientWidth"), 0)
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                    for part in (".progress-steps li.on .step-text", ".progress-steps li[data-status=done] .step-text", ".walk-purpose"):
                        self.assertGreaterEqual(page.locator(part).first.evaluate(CONTRAST), 4.5, part)
                    page.context.close()

    def test_a_long_title_has_the_width_and_states_are_told_apart(self):
        self.c.state()
        branch = self.grow("합성 제목")["합성 제목"]
        long = "아주 긴 합성 걸음 제목이라 여러 줄에 걸쳐 적히고 " * 6
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [dict(do="add", text=f"{n} {long}", sequence=n) for n in (1, 2, 3)])
        steps = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, steps["version"], "합성", [{"do": "status", "step": steps["steps"][i]["step"], "status": s, "evidence": "합성"} for i, s in ((0, "done"), (1, "doing"))])
        line_count = "(e) => Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight))"
        for width, lines in ((320, 3), (390, 3), (1280, 2)):
            with self.subTest(width=width):
                page = self.open(branch, width)
                done, doing, todo = (page.locator(".progress-steps > li").nth(i) for i in range(3))
                for item in (done, doing, todo):
                    title = item.locator(".step-text")
                    self.assertEqual(title.evaluate(line_count), lines)
                    self.assertGreaterEqual(title.evaluate(CONTRAST), 4.5)
                    self.assertEqual(title.evaluate("(e) => getComputedStyle(e).textDecorationLine"), "none")
                    self.assertIn(long.strip(), item.locator("summary").get_attribute("title"))
                    right = title.evaluate("(e) => e.closest('summary').getBoundingClientRect().right - e.getBoundingClientRect().right")
                    self.assertLess(right, 18)  # its own padding and the hidden words only
                self.assertEqual(page.locator(".progress-steps summary .badge").count(), 0)
                color = lambda item, part: item.locator(part).evaluate("(e) => getComputedStyle(e).color")
                self.assertEqual([color(x, ".walk-mark") for x in (done, doing, todo)], ["rgb(86, 138, 105)", "rgb(22, 130, 141)", "rgb(137, 128, 147)"])
                self.assertEqual([x.locator(".foot-mark").evaluate("(e) => getComputedStyle(e).fill") == "none" for x in (done, doing, todo)], [False, False, True])
                self.assertNotEqual(color(done, ".step-text"), color(todo, ".step-text"))
                self.assertEqual(color(doing, ".step-text"), color(todo, ".step-text"))
                shade = lambda item: item.locator("summary").evaluate("(e) => getComputedStyle(e).backgroundColor")
                self.assertEqual({shade(x) for x in (done, doing, todo)}, {"rgba(0, 0, 0, 0)"})
                todo.locator("summary").focus()
                page.keyboard.press("Enter")
                todo.locator(".step-full").wait_for()
                self.assertNotEqual(shade(todo), "rgba(0, 0, 0, 0)")
                self.assertEqual(page.locator(".by-step").evaluate("(e) => e.scrollWidth - e.clientWidth"), 0)
                page.context.close()

    def test_what_waits_or_is_late_is_marked_on_the_footprint_without_taking_room(self):
        self.c.state()
        branch = self.grow("합성 표시")["합성 표시"]

        long = " 걸음 그리고 제목이 길어서 줄을 바꿔 가며 적힙니다" + " 더 길게" * 6

        def take(title):
            self.c.say(branch, title + ". 결과는 내가 검수할게", cards=[])
            m = self.c.read(branch)["waiting"][-1]["id"]
            task = self.c.reply("elm", branch, [m], "네", "taking", title + long, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
            self.classify(task, "hold")
            return task

        review, late, talked, pair = (take(t) for t in ("내가 볼", "늦은", "이야기", "함께 볼"))
        for task in (review, pair, talked):
            self.c.done("elm", task, 1, "completed", "요약", ["근거"])
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET next_check=? WHERE id=?", (now - 3600, int(late[2:]))))
        self.c.say(branch, "왜?", talked)
        ended_as_before(self.c, talked)
        out = self.c.steps("elm", branch)  # a step of its own for each task
        held = {x["owned_tasks"][0]: x["step"] for x in out["steps"]}
        self.c.change_steps("elm", branch, out["version"], "합성", [
            *({"do": "move", "step": held[task], "sequence": n} for task, n in ((review, 1), (late, 2), (talked, 3), (pair, 5))),
            dict(do="add", text="그냥" + long, sequence=4), dict(do="add", text="함께 그냥" + long, sequence=5)])
        rects = "(all) => all.map((e) => { const r = e.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; })"
        for width in (320, 390, 1280):
            with self.subTest(width=width):
                page = self.open(branch, width)
                rows = page.locator(".progress-steps > li")
                rows.first.wait_for()
                seen = {}
                for row in rows.all():
                    mark = row.locator(".walk-act")
                    seen[row.locator(".step-text").inner_text().split(" 걸음")[0].split(" 그리고")[0]] = mark.get_attribute("data-act") if mark.count() else None
                self.assertEqual(seen, {"내가 볼": "mine", "늦은": "late", "이야기": "talk", "그냥": None, "함께 그냥": None, "함께 볼": "mine"})
                marks = page.locator(".walk-act")
                self.assertEqual(marks.count(), 4)
                shapes = set(marks.evaluate_all("(all) => all.map((e) => e.dataset.act + e.querySelector('svg').innerHTML)"))
                self.assertEqual((len(shapes), len({s[4:] for s in shapes})), (3, 3))  # told apart by shape, not by colour alone
                for mark in marks.all():
                    label = mark.get_attribute("title")
                    summary = mark.locator("xpath=ancestor::summary")
                    self.assertIn(label, summary.locator(".step-state").text_content())
                    self.assertIn(label, summary.get_attribute("title"))
                    self.assertGreaterEqual(mark.evaluate(CONTRAST), 3)
                    box, title = mark.bounding_box(), summary.locator(".step-text").bounding_box()
                    self.assertLessEqual(box["x"] + box["width"], title["x"])
                page.locator(".road-line path").first.wait_for(state="attached")
                page.wait_for_timeout(100)  # a frame after the marks are measured
                road = page.locator(".walk-road").evaluate(ROAD)  # this branch has no goal, so only what the road may not lie on
                self.assertEqual((road["words"], road["covered"]), (0, 0), road)
                self.assertEqual(page.locator(".walk-road").evaluate("""(road) => { const base = road.getBoundingClientRect(); let on = 0;
                  for (const path of road.querySelectorAll('.road-line path')) for (let n = 0, all = path.getTotalLength(); n <= all; n += 1) { const p = path.getPointAtLength(n);
                    for (const m of road.querySelectorAll('.walk-act')) { const r = m.getBoundingClientRect(), x = p.x + base.left, y = p.y + base.top; if (Math.hypot(x - r.x - r.width / 2, y - r.y - r.height / 2) < r.width / 2 - 1) on += 1; } }
                  return on; }"""), 0)
                parts = page.locator(".progress-steps > li, .progress-steps .step-text, .progress-steps .walk-no")
                with_marks = parts.evaluate_all(rects)
                marks.evaluate_all("(all) => all.forEach((e) => { e.style.display = 'none'; })")
                self.assertEqual(parts.evaluate_all(rects), with_marks)  # they take no room and move no row
                page.context.close()
                page = self.open(branch, width)
                line = page.locator(".progress-steps > li > details > summary").first
                line.focus()
                page.keyboard.press("Enter")
                page.locator(".walk-more:visible .task").first.wait_for()
                self.assertEqual((line.locator(".walk-act").count(), page.evaluate("document.activeElement.tagName")), (1, "SUMMARY"))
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
        self.assertEqual(line.locator(".step-state").inner_text(), f"상태: 진행 중, {late}")
        self.assertIn(late, line.get_attribute("title"))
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
                self.assertGreater(self.road(page, past=1, next=1)["marks"], 3)  # titles take up to three lines, so fewer steps are in sight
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
        for chunk in range(7):  # 240 steps before the refreshes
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
                    self.assertEqual(page.locator(".head p.path").count(), 0)  # directly under the root: the avatar says where it is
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

    def test_parallel_order_and_goal_without_changing_source(self):
        self.c.state()
        branch = self.grow("합성 순서")["합성 순서"]
        changes = [dict(do="add", text=f"완료 {n}", sequence=1, status="done", evidence="합성") for n in range(4)]
        changes += [dict(do="add", text=f"진행 {n}", sequence=1, status="doing", evidence="합성") for n in range(2)]
        changes += [dict(do="add", text="예정", sequence=1), dict(do="add", text="포기", sequence=1, status="dropped"), dict(do="add", text="다음 번호", sequence=2)]
        out = self.c.change_steps("elm", branch, self.c.steps("elm", branch)["version"], "합성", changes)
        original = [(x["step"], x["status"], x["sequence"]) for x in out["steps"]]
        for width in (390, 1280):
            page = self.open(branch, width)
            rows = page.locator(".progress-steps > li")
            self.assertEqual(rows.locator(".step-text").all_inner_texts(), [f"완료 {n}" for n in range(4)] + [f"진행 {n}" for n in range(2)] + ["예정", "포기", "다음 번호"])
            self.assertEqual(rows.locator("summary .step-state").all_inner_texts(), [f"상태: {w}" for w in ["완료"] * 4 + ["진행 중"] * 2 + ["예정", "포기", "예정"]])
            self.assertEqual(page.locator(".walk-purpose").count(), 0)
            self.assertNotIn("비서가 정리하는 목록이에요", page.locator("body").inner_text())
            page.context.close()
        self.assertEqual([(x["step"], x["status"], x["sequence"]) for x in self.c.steps("elm", branch)["steps"]], original)

    def test_expanded_task_fits_narrow_desktop_and_mobile(self):
        self.c.state()
        branch = self.grow("합성 화면")["합성 화면"]
        self.c.say(branch, "합성 요청")
        word = self.c.read(branch)["waiting"][-1]["id"]
        task = self.c.reply("elm", branch, [word], "네", "taking", "갈피 걸음 헤더와 지향점 화면을 정리하기", "합성 결과를 확인하기", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.c.set_purpose(branch, "합성 목표를 읽기 쉽게 보여 주기", 0)
        for width, panel in ((1280, 300), (1280, 317), (1280, 320), (390, None)):
            page = self.open(branch, width)
            if panel:
                page.locator(".beside").evaluate("(e, n) => e.style.gridTemplateColumns = `320px minmax(0, 1fr) ${n}px`", panel)
            page.locator(".progress-steps > li > details > summary").first.click()
            card = page.locator(f"#own-{task}")
            card.locator("summary").click()
            title = card.locator(".row-top strong")
            self.assertGreater(title.bounding_box()["width"], 100)
            self.assertLess(title.bounding_box()["height"], 100)
            self.assertEqual(card.evaluate("e => e.scrollWidth - e.clientWidth"), 0)
            self.assertEqual(page.locator(".by-step").evaluate("e => e.scrollWidth - e.clientWidth"), 0)
            self.assertIn("합성 목표를 읽기 쉽게 보여 주기", page.locator(".walk-purpose").inner_text())
            if os.environ.get("GALPI_WALK_SCREENSHOTS") and (panel == 317 or width == 390):
                page.screenshot(path=f"{os.environ['GALPI_WALK_SCREENSHOTS']}/{'desktop' if width == 1280 else 'mobile'}.png")
            page.context.close()

    def test_unwritten_purpose_opens_the_dialog_by_tap_and_click(self):
        for n, (width, tap) in enumerate(((1280, False), (390, True), (317, True), (300, True))):
            branch = self.branch(purpose=False, name=f"빈 갈래 {n}")
            page = self.open(branch, width)
            self.assertEqual(page.locator(".walk-purpose").count(), 0)
            empty = page.locator(".walk-purpose-empty")
            empty.wait_for()
            self.assertIn("미작성", empty.inner_text())
            self.assertGreaterEqual(empty.bounding_box()["height"], 44)
            self.assertEqual(page.locator(".by-step").evaluate("e => e.scrollWidth - e.clientWidth"), 0)
            if os.environ.get("GALPI_WALK_SCREENSHOTS") and width in (317, 1280):
                page.screenshot(path=f"{os.environ['GALPI_WALK_SCREENSHOTS']}/unwritten-{width}.png")
            if tap:
                empty.tap()
            else:
                empty.click()
            self.assertEqual(page.locator("#dialog-title").inner_text(), "지향점 (선택)")
            page.locator("dialog textarea").fill("합성 목표를 직접 적기")
            page.get_by_role("button", name="저장").click()
            page.locator(".walk-purpose").wait_for()
            self.assertIn("합성 목표를 직접 적기", page.locator(".walk-purpose").inner_text())
            self.assertEqual(page.locator(".walk-purpose-empty").count(), 0)
            page.context.close()

    def test_archived_branch_without_purpose_shows_no_action(self):
        branch = self.branch(purpose=False)
        self.c.change("user", branch, archived=True, anyway=True)
        page = self.open(branch, 1280)
        page.locator(".progress-steps").wait_for()
        self.assertEqual(page.locator(".walk-purpose-empty").count(), 0)
        self.assertEqual(page.locator(".walk-purpose").count(), 0)
        page.context.close()

    def test_mixed_sequences_sort_only_inside_each_group(self):
        self.c.state()
        branch = self.grow("합성 번호")["합성 번호"]
        changes = [dict(do="add", text="둘 완료", sequence=2, status="done", evidence="합성"), dict(do="add", text="첫 예정", sequence=1), dict(do="add", text="첫 완료 가", sequence=1, status="done", evidence="합성"),
                   dict(do="add", text="첫 진행", sequence=1, status="doing", evidence="합성"), dict(do="add", text="첫 완료 나", sequence=1, status="done", evidence="합성"),
                   ]
        out = self.c.change_steps("elm", branch, self.c.steps("elm", branch)["version"], "합성", changes)
        original = [x["step"] for x in out["steps"]]
        page = self.open(branch, 390)
        self.assertEqual(page.locator(".progress-steps > li .step-text").all_inner_texts(), ["첫 완료 가", "첫 완료 나", "첫 진행", "첫 예정", "둘 완료"])
        self.assertEqual([x["step"] for x in self.c.steps("elm", branch)["steps"]], original)
        page.context.close()

    def test_stopped_and_awaiting_review_keep_their_labels(self):
        self.c.state()
        branch = self.grow("합성 상태")["합성 상태"]
        stopped = self.s.create_task("elm", "멈춘 작업", "합성", "끝", "elm", False)["task"]["id"]
        review = self.take("검수할 작업")
        out = self.c.steps("elm", branch)
        self.c.change_steps("elm", branch, out["version"], "합성", [dict(do="add", text="멈춘 걸음", task=stopped, sequence=1), dict(do="add", text="검수 걸음", task=review, sequence=1)])
        self.s.done("elm", stopped, 1, "not_completed", "합성 사유")
        self.handed_in("elm", review, 1, "completed", "합성 결과", ["합성 근거"])
        page = self.open(branch, 390)
        badges = [w for t in page.locator(".progress-steps > li > details > summary .step-state").all_inner_texts() for w in t.removeprefix("상태: ").split(", ")]
        self.assertIn("끝내지 못함", badges)
        self.assertIn("검수 대기", badges)
        page.context.close()
