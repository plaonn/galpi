"""Focused synthetic browser tests for row-width-responsive narrow sidebar layout.

Covers desktop sidebar widths 240/280/320/400 via the actual resize control,
deep nested rows (up to depth 14), long relative times and Pin badges,
pending/delivery/unread marks, compact ⋯ menu on hover/focus/keyboard with zero
layout shift (it lies over the name and takes no room), the descendant count at its node,
root and disconnected-root rows, mobile coarse 320/344/390,
and Chromium + WebKit (using keyboard/tap on WebKit where macOS Playwright
WebKit's native mouse-click pointer interception applies).

All records and names are synthetic.
"""

import re
import unittest

from test_sidebar_ui import BOXES, SidebarBase, WRONG
from test_ui import LINES, sync_playwright


ROW_AUDIT = """() => [...document.querySelectorAll(".chats .branch-row")].filter((r) => r.checkVisibility()).map((r) => {
  const box = (e) => { if (!e) return null; const b = e.getBoundingClientRect(); return { left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height }; };
  const cr = box(r.querySelector(".chat-row"));
  const rs = box(r.querySelector(".row-sub"));
  const t = box(r.querySelector("time"));
  const pin = box(r.querySelector(".pin-mark"));
  const gone = box(r.querySelector(".row-sub > small"));
  const mk = box(r.querySelector(".marks"));
  const st = box(r.querySelector("strong"));
  const acts = [...r.querySelectorAll(":scope > .row-acts > button")].filter((b) => getComputedStyle(b).display !== "none");
  const rootActs = [...r.querySelectorAll(":scope > .acts > button")].filter((b) => getComputedStyle(b).display !== "none");
  const meet = (a, b) => Boolean(a && b && a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5);
  const issues = [];
  if (t && (t.width < 10 || t.left < cr.left - 0.5 || t.right > cr.right + 0.5 || t.right > rs.right + 0.5)) issues.push("time-clipped");
  if (pin && (pin.width < 11 || pin.height < 11 || pin.left < cr.left - 0.5 || pin.right > cr.right + 0.5 || pin.right > rs.right + 0.5)) issues.push("pin-clipped");
  if (gone && (gone.width < 20 || gone.right > cr.right + 0.5 || gone.right > rs.right + 0.5)) issues.push("gone-clipped");
  if (mk && (mk.left < cr.left - 0.5 || mk.right > cr.right + 0.5 || mk.bottom > cr.bottom + 0.5)) issues.push("marks-outside");
  if (meet(rs, mk)) issues.push("sub-overlaps-marks");
  if (meet(st, mk)) issues.push("title-overlaps-marks");
  if (meet(st, rs)) issues.push("title-overlaps-sub");
  for (const b of acts) {
    if (!b.checkVisibility({ opacityProperty: true })) continue;
    const bb = box(b);
    const mouse = matchMedia("(hover: hover) and (pointer: fine)").matches; // under a mouse they lie over the second line
    if (!mouse && meet(bb, mk)) issues.push("act-overlaps-marks");
    if (!mouse && meet(bb, t)) issues.push("act-overlaps-time");
    if (meet(bb, pin)) issues.push("act-overlaps-pin");
    if (meet(bb, st) && !(mouse && bb.top >= st.bottom - 4.5)) issues.push("act-overlaps-title"); // under a mouse: the space under the letters only
    if (bb.right > cr.right + 0.5 || bb.bottom > cr.bottom + 1.5) issues.push("act-outside");
  }
  for (const b of rootActs) {
    const bb = box(b);
    if (meet(bb, st)) issues.push("root-act-overlaps-title");
    if (meet(bb, mk)) issues.push("root-act-overlaps-marks");
  }
  if (r.scrollWidth > r.clientWidth + 1) issues.push("row-overflow");
  if (st.height > 41) issues.push("title-over-two-lines");
  return {
    name: r.querySelector("strong").textContent,
    root: r.classList.contains("root"),
    width: Math.round(box(r).width),
    height: Math.round(box(r).height),
    acts: acts.map((b) => b.className),
    marksPos: mk ? getComputedStyle(r.querySelector(".marks")).position : null,
    stackedMarks: Boolean(rs && mk && mk.top >= rs.bottom - 0.5),
    stackedAct: Boolean(mk && acts.length === 1 && mk.bottom <= box(acts[0]).top + 1),
    subMarginRight: Math.round(parseFloat(getComputedStyle(r.querySelector(".row-sub")).marginRight)),
    issues,
  };
})"""

STABILITY = """() => ({scroll: document.querySelector('#chats').scrollTop,
  rows: [...document.querySelectorAll('#chats .branch-row')].map(r => {
    const box = e => { const b = e.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; };
    return [box(r), box(r.querySelector('.row-top')), box(r.querySelector('time')), box(r.querySelector('.marks'))];
  })})"""


ROOM = """() => [...document.querySelectorAll(".chats .branch-row:not(.root)")].filter((r) => r.checkVisibility()).map((r) => {
  const b = (s) => r.querySelector(s).getBoundingClientRect(), link = r.querySelector(".chat-row"), style = getComputedStyle(link);
  return { name: r.querySelector("strong").textContent, menu: Boolean(r.querySelector(":scope > .row-acts")), controls: style.getPropertyValue("--controls").trim(), foot: style.paddingBottom,
    marksGap: r.getBoundingClientRect().right - b(".marks").right, titleGap: b(".chat-row").right - b(".row-top").right }; })"""

EVERY_BOX = """() => [...document.querySelectorAll('#chats .branch-row, #chats .branch-row :is(.chat-row, .row-top, strong, time, .marks, .num.kids, .node, .arrow)')]
  .map(e => { const b = e.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; })"""


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class NarrowSidebarRows(SidebarBase):
    names = {"elm", "lark"}

    def test_root_count_clears_selected_face_and_name(self):
        created = 0
        for count in (1, 2, 100):
            while created < count:
                self.below("H-1", "합성 갈래")
                created += 1
            for mobile in (False, True):
                for width in (235, 280, 390):
                    with self.subTest(count=count, mobile=mobile, width=width):
                        ctx = self.browser.new_context(viewport={"width": width if mobile else 1200, "height": 850}, has_touch=mobile, is_mobile=mobile and self.engine != "webkit")
                        page = ctx.new_page()
                        page.goto(self.url + "#chat/H-1")
                        page.locator(".head h1").wait_for()
                        if mobile:
                            page.locator(".head .list-toggle").tap()
                        else:
                            page.evaluate("w => document.documentElement.style.setProperty('--sidebar-w', `${w}px`, 'important')", width)
                        root = page.locator("#sidebar .branch-row.root", has=page.locator("strong", has_text=re.compile("^elm$")))
                        root.locator(".num.kids").wait_for()
                        for folded in (False, True):
                            button = root.locator(".root-fold")
                            if (button.get_attribute("aria-expanded") == "true") == folded:
                                if mobile:
                                    button.tap()
                                else:
                                    button.focus(); page.keyboard.press("Enter")
                            audit = root.evaluate("""r => {
                              const box = e => e.getBoundingClientRect(), kEl = r.querySelector('.num.kids'), k = box(kEl), a = r.querySelector('.avatar'), f = box(a), range = document.createRange();
                              range.selectNodeContents(r.querySelector('strong'));
                              const clear = (x, y) => x.right + 1 <= y.left || y.right + 1 <= x.left || x.bottom + 1 <= y.top || y.bottom + 1 <= x.top;
                              const cx = (f.left + f.right) / 2, cy = (f.top + f.bottom) / 2;
                              const ringDist = Math.hypot(Math.max(k.left, Math.min(cx, k.right)) - cx, Math.max(k.top, Math.min(cy, k.bottom)) - cy);
                              const chats = document.querySelector('#chats').getBoundingClientRect();
                              return {count:kEl.textContent, selected:r.parentElement.classList.contains('on'), shadow:getComputedStyle(a).boxShadow,
                                outline:ringDist > f.width / 2 + 3.5, text:[...range.getClientRects()].every(t => clear(k, t)),
                                notClipped:k.top >= chats.top, notTruncated:kEl.scrollWidth <= kEl.clientWidth + 0.5};
                            }""")
                            self.assertEqual(audit["count"], str(count) if count < 100 else "99+")
                            self.assertTrue(audit["selected"] and audit["shadow"] != "none" and audit["outline"] and audit["text"] and audit["notClipped"] and audit["notTruncated"], audit)
                        ctx.close()

    def open_entry(self, width, height=850, *, mobile=False):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=mobile or self.engine == "webkit",
            is_mobile=mobile and self.engine != "webkit",
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(10_000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        row = lambda name: page.locator(
            ".chats .branch-row:visible",
            has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")),
        )
        return page, row

    def resize_left_to(self, page, target):
        """Move the real #resize-left separator via keyboard to an exact width."""
        sep = page.locator("#resize-left")
        sep.focus()
        if target == 240:
            page.keyboard.press("Home")
        elif target == 320:
            page.keyboard.press("Enter")
        else:
            page.keyboard.press("Home")  # 240
            steps = (target - 240) // 16
            rem = (target - 240) % 16
            for _ in range(steps):
                page.keyboard.press("ArrowRight")
            if rem:
                page.evaluate("(w) => document.documentElement.style.setProperty('--sidebar-w', `${w}px`)", target)
        page.wait_for_function(
            "(w) => Math.round(document.querySelector('#sidebar').getBoundingClientRect().width) === w",
            arg=target,
        )
        # ResizeObserver applies row tiers before paint; wait for that paint.
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    def age_all(self, hours=23):
        delta = hours * 3600
        self.s._run(
            lambda db, now: db.execute("UPDATE chats SET created_at = ?", (now - delta,))
            and db.execute("UPDATE messages SET at = ?", (now - delta,))
        )

    def seed_marks(self, chat_id, label):
        self.c.say(chat_id, f"{label} 합성 질문")
        wm = self.c.read(chat_id)["waiting"][-1]["id"]
        self.c.reply("elm", chat_id, [wm], f"{label} 합성 답장", "answered")
        self.c.contact("elm", "question", f"{label} 확인", "합성 확인 항목입니다", "", chat=chat_id)
        self.c.say(chat_id, f"{label} 후속 사용자 발화")

    def test_resize_tier_height_change_does_not_loop(self):
        self.grow("합성 갈래")
        page, row = self.open_entry(1280)
        target = row("합성 갈래")
        # Force a measurable height change at a real tier boundary, independent
        # of font metrics and whether this particular title happens to wrap.
        page.evaluate("() => document.styleSheets[0].insertRule('.branch-row.row-w162 { min-height: 150px; }')")
        target.evaluate("e => e.style.width = '300px'")
        page.wait_for_function("() => !document.querySelector('.branch-row:not(.root)').classList.contains('row-w162')")
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        target.evaluate("e => e.style.width = '150px'")
        page.wait_for_function("() => document.querySelector('.branch-row:not(.root)').classList.contains('row-w162')")
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))")
        self.assertGreaterEqual(target.bounding_box()["height"], 150)

    def test_desktop_widths_240_280_320_400_deep_nested_long_time_pin_and_marks(self):
        short_d1 = "짧은갈래"
        short_d2 = "짧은자식"
        deep_names = [f"깊이{d:02d} 좁은 폭에서도 시간과 핀이 잘리지 않는 합성 갈래" for d in range(1, 15)]
        ids = self.grow(
            short_d1,
            (short_d2, short_d1),
            deep_names[0],
            *[(b, a) for a, b in zip(deep_names, deep_names[1:])],
        )
        for name, cid in ids.items():
            if name is not None:
                self.c.pin(cid, True)
        for name in (short_d2, deep_names[0], deep_names[1], deep_names[3], deep_names[7], deep_names[13]):
            self.seed_marks(ids[name], name[:4])
        # Mark lark disconnected so root.gone ("연결 끊김") is exercised alongside active root elm.
        self.names = {"elm"}
        self.age_all(hours=23)

        before_state = {
            c["id"]: (c["parent"], c["unread"], bool(c.get("pinned")))
            for c in self.c.state()["chats"]
        }
        # Desktop fine-pointer context (without has_touch on Chromium so hover shortcuts are tested).
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 850})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(10_000)
        errors, seen_calls = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: seen_calls.append(req.url) if "/api/seen/" in req.url else None)
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()

        for sw in (240, 280, 320, 400):
            with self.subTest(sidebar_width=sw):
                self.resize_left_to(page, sw)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                rows = {r["name"]: r for r in page.evaluate(ROW_AUDIT)}
                self.assertEqual([r for r in rows.values() if r["issues"]], [], rows)
                self.assertEqual(page.evaluate(WRONG), [])
                self.assertEqual([x for x in page.evaluate(LINES) if x["wrong"]], [])

                for target_name in (short_d1, deep_names[13]):
                    target = page.locator('.branch-row:visible', has=page.locator('strong', has_text=re.compile(f'^{re.escape(target_name)}$')))
                    target.scroll_into_view_if_needed()
                    stable = page.evaluate(STABILITY)
                    old = next(x for x in page.evaluate(BOXES) if x['name'] == target_name)
                    target.locator('.row-more').focus()
                    self.assertEqual(page.evaluate(STABILITY), stable)
                    new = next(x for x in page.evaluate(BOXES) if x['name'] == target_name)
                    self.assertEqual((new['title'], new['when']), (old['title'], old['when']))
                    self.assertEqual(next(x for x in page.evaluate(ROW_AUDIT) if x['name'] == target_name)['issues'], [])
                    page.evaluate('document.activeElement.blur()')
                    if self.engine == 'chromium':
                        page.mouse.move(1200, 10)
                        stable = page.evaluate(STABILITY)
                        target.hover()
                        self.assertEqual(page.evaluate(STABILITY), stable)
                        self.assertEqual(next(x for x in page.evaluate(ROW_AUDIT) if x['name'] == target_name)['issues'], [])

                # Root rows (active elm + disconnected lark) stay intact at every sidebar width.
                self.assertEqual(rows["elm"]["issues"], [])
                self.assertEqual(rows["lark"]["issues"], [])

                if sw == 320:
                    # Wide default layout preserved precisely for depths 1 and 2.
                    self.assertEqual(rows[short_d1]["height"], 45)
                    self.assertEqual(rows[short_d2]["height"], 45)
                    self.assertEqual(rows[short_d1]["acts"], ["sprout", "put", "row-more"])
                    self.assertEqual(rows[short_d2]["acts"], ["sprout", "put", "row-more"])
                    self.assertEqual(rows[short_d2]["marksPos"], "absolute")
                    # Deep nested rows at 320px still adapt smoothly by actual row width.
                    self.assertEqual(rows[deep_names[4]]["acts"], ["sprout", "put", "row-more"])
                    self.assertTrue(rows[deep_names[13]]["stackedMarks"])
                elif sw == 400:
                    for name in (short_d1, short_d2, deep_names[0], deep_names[1], deep_names[3]):
                        self.assertEqual(rows[name]["acts"], ["sprout", "put", "row-more"])
                        self.assertEqual(rows[name]["marksPos"], "absolute")
                elif sw == 280:
                    # Depth 2 and 4 keep their states beside the time: no room is held for the hidden menu.
                    self.assertEqual(rows[short_d2]["acts"], ["sprout", "put", "row-more"])
                    self.assertEqual(rows[short_d2]["height"], 45)
                    self.assertEqual(rows[short_d2]["marksPos"], "absolute")
                    self.assertEqual(rows[deep_names[3]]["acts"], ["sprout", "put", "row-more"])
                    self.assertFalse(rows[deep_names[3]]["stackedMarks"])
                    self.assertEqual(rows[deep_names[3]]["height"], 65)  # the name's two lines and the time
                elif sw == 240:
                    # Depth 1 and 2 stay as they are; depth 14 is so narrow that its states go below the time.
                    self.assertEqual(rows[short_d1]["acts"], ["sprout", "put", "row-more"])
                    self.assertEqual(rows[short_d1]["height"], 45)
                    self.assertEqual(rows[short_d2]["acts"], ["sprout", "put", "row-more"])
                    self.assertFalse(rows[short_d2]["stackedMarks"])
                    self.assertEqual(rows[short_d2]["height"], 45)
                    self.assertEqual(rows[deep_names[13]]["acts"], ["sprout", "put", "row-more"])
                    self.assertTrue(rows[deep_names[13]]["stackedMarks"])
                    self.assertEqual(rows[deep_names[13]]["subMarginRight"], 0)

        after_state = {
            c["id"]: (c["parent"], c["unread"], bool(c.get("pinned")))
            for c in self.c.state()["chats"]
        }
        self.assertEqual(after_state, before_state)
        self.assertEqual(seen_calls, [])

    def test_first_paint_and_boundary_time_fit_without_row_containment(self):
        names = [f"검증갈래{i:02d} 충분히 긴 합성 이름" for i in range(1, 13)]
        ids = self.grow(names[0], *[(b, a) for a, b in zip(names, names[1:])])
        for name, cid in ids.items():
            if name is not None:
                self.c.pin(cid, True)
        self.age_all(hours=23)
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 850})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.add_init_script("""(() => {
          window.firstRows = [];
          window.observedRows = new Set();
          const observe = ResizeObserver.prototype.observe, unobserve = ResizeObserver.prototype.unobserve;
          ResizeObserver.prototype.observe = function(el, ...args) { if (el.matches('.branch-row')) window.observedRows.add(el); return observe.call(this, el, ...args); };
          ResizeObserver.prototype.unobserve = function(el) { window.observedRows.delete(el); return unobserve.call(this, el); };
          document.addEventListener('DOMContentLoaded', () => {
            new MutationObserver(changes => {
              const added = changes.flatMap(c => [...c.addedNodes]).filter(n => n.nodeType === 1);
              const rows = added.flatMap(n => [...(n.matches('.branch-row') ? [n] : []), ...n.querySelectorAll('.branch-row')]);
              if (rows.length) requestAnimationFrame(() => {
                for (const row of rows) if (row.isConnected && row.getBoundingClientRect().width) {
                  const w = row.getBoundingClientRect().width;
                  window.firstRows.push({w, compact: row.classList.contains('row-w264'), container: getComputedStyle(row).containerType});
                }
              });
            }).observe(document.body, {childList: true, subtree: true});
          });
        })()""")
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        page.wait_for_function("() => window.firstRows.length > 0")
        first = page.evaluate("window.firstRows")
        self.assertTrue(any(r["w"] <= 264 for r in first), first)
        self.assertTrue(all(r["compact"] == (r["w"] <= 264) and r["container"] == "normal" for r in first), first)
        # A 235px row used to retain all three controls with too little time space.
        target = page.locator(".branch-row").filter(has=page.locator("strong", has_text=names[3])).first
        width = target.bounding_box()["width"]
        self.assertTrue(225 <= width <= 245, width)
        target.locator("time").evaluate("e => e.style.fontSize = '20px'")
        audit = next(r for r in page.evaluate(ROW_AUDIT) if r["name"] == names[3])
        self.assertEqual(audit["issues"], [], audit)
        fits = target.locator("time").evaluate("""e => {
          const p = e.parentElement.getBoundingClientRect();
          const range = document.createRange(); range.selectNodeContents(e.lastElementChild);
          return [...range.getClientRects()].every(r => r.left >= p.left - .5 && r.right <= p.right + .5);
        }""")
        self.assertTrue(fits)
        self.c.pin(ids[names[3]], False)
        self.again(page)
        page.wait_for_function("() => window.observedRows.size > 0 && [...window.observedRows].every(e => e.isConnected)")

    def test_responsive_scans_only_lists_on_chat_updates_and_list_replacement(self):
        ids = self.grow("관찰갈래", ("깊은 관찰갈래", "관찰갈래"))
        ctx = self.browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.add_init_script("""(() => {
          window.chatScans = 0; window.observedRows = new Set();
          const query = Element.prototype.querySelectorAll;
          Element.prototype.querySelectorAll = function(selector) {
            if (selector === '.chats, .branch-row' && (this.matches('.scan-probe') || this.closest('.scan-probe') || this.querySelector('.scan-probe'))) window.chatScans++;
            return query.call(this, selector);
          };
          const observe = ResizeObserver.prototype.observe, unobserve = ResizeObserver.prototype.unobserve;
          ResizeObserver.prototype.observe = function(el, ...args) { if (el.matches('.branch-row')) window.observedRows.add(el); return observe.call(this, el, ...args); };
          ResizeObserver.prototype.unobserve = function(el) { window.observedRows.delete(el); return unobserve.call(this, el); };
        })()""")
        page.goto(self.url + f"#chat/{ids['관찰갈래']}")
        page.locator("#main .messages").wait_for()
        # An ordinary large message subtree is added and then removed on separate turns.
        page.evaluate("""() => {
          const el = document.createElement('div'); el.className = 'scan-probe';
          el.innerHTML = '<span>합성 대화</span>'.repeat(1000);
          document.querySelector('#main .messages').append(el);
        }""")
        page.evaluate("() => new Promise(r => requestAnimationFrame(r))")
        page.evaluate("() => document.querySelector('.scan-probe').remove()")
        page.evaluate("() => new Promise(r => requestAnimationFrame(r))")
        self.assertEqual(page.evaluate("window.chatScans"), 0)
        page.evaluate("""() => {
          const el = document.createElement('div'); el.className = 'scan-probe';
          el.innerHTML = '<span>합성 대화</span>'.repeat(1000);
          document.querySelector('#main .messages').append(el);
        }""")
        page.evaluate("() => new Promise(r => requestAnimationFrame(r))")
        self.c.say(ids["관찰갈래"], "합성 대화 갱신")
        self.again(page)
        page.get_by_text("합성 대화 갱신", exact=True).first.wait_for()
        self.assertEqual(page.evaluate("window.chatScans"), 0)

        # A real desktop list redraw and mobile home replacement both register new
        # rows and release the detached rows, without a separate list action.
        page.evaluate("() => location.hash = '#chats'")
        page.locator("#main .home-wrap .chats .branch-row").first.wait_for()
        page.wait_for_function("() => [...document.querySelectorAll('#main .chats .branch-row')].every(e => window.observedRows.has(e))")
        page.evaluate("() => { window.oldRows = [...document.querySelectorAll('#chats .branch-row, #main .chats .branch-row')]; }")
        self.c.pin(ids["관찰갈래"], True)
        self.again(page)
        page.wait_for_function("""() => window.oldRows.every(e => !e.isConnected && !window.observedRows.has(e)) &&
          [...document.querySelectorAll('#chats .branch-row, #main .chats .branch-row')].every(e => window.observedRows.has(e))""")
        self.assertGreater(page.locator("#main .home-wrap .chats .branch-row").count(), 0)
        page.evaluate("() => { window.mobileRows = [...document.querySelectorAll('#main .chats .branch-row')]; }")
        page.evaluate("id => location.hash = `#chat/${id}`", ids["관찰갈래"])
        page.locator("#main .messages").wait_for()
        page.wait_for_function("() => window.mobileRows.every(e => !e.isConnected && !window.observedRows.has(e))")
        self.assertEqual(page.evaluate("window.chatScans"), 0)

    def test_compact_actions_hover_focus_no_shift_and_menu_actions_preserve_data(self):
        ids = self.grow("상위갈래", ("중간갈래", "상위갈래"), ("깊은갈래", "중간갈래"))
        for name in ("상위갈래", "중간갈래", "깊은갈래"):
            self.c.pin(ids[name], True)
        self.seed_marks(ids["중간갈래"], "중간")
        self.age_all(hours=23)

        ctx = self.browser.new_context(viewport={"width": 1280, "height": 850})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(10_000)
        errors, seen_calls = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: seen_calls.append(req.url) if "/api/seen/" in req.url else None)
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        row = lambda name: page.locator(
            ".chats .branch-row:visible",
            has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")),
        )

        # At 240px, with the menu over the name of either.
        self.resize_left_to(page, 240)
        for target_name in ("상위갈래", "중간갈래"):
            with self.subTest(row=target_name):
                r = row(target_name)
                more = r.locator(".row-more")
                self.assertEqual(r.locator(".sprout").count(), 1)
                self.assertEqual(r.locator(".put").count(), 1)

                # Focus causes zero layout shift and reveals ⋯.
                before = page.evaluate(BOXES)
                stable = page.evaluate(STABILITY)
                more.focus()
                self.assertEqual(page.evaluate(STABILITY), stable)
                self.assertEqual(page.evaluate(BOXES), before)
                focused = page.evaluate(BOXES)
                old = next(x for x in before if x['name'] == target_name)
                new = next(x for x in focused if x['name'] == target_name)
                self.assertEqual((new['title'], new['when']), (old['title'], old['when']))
                self.assertEqual(next(x for x in page.evaluate(ROW_AUDIT) if x['name'] == target_name)['issues'], [])
                self.assertEqual(more.evaluate("(e) => getComputedStyle(e).opacity"), "1")

                # On Chromium, verify mouse hover causes zero layout shift and reveals only ⋯.
                if self.engine == "chromium":
                    page.mouse.move(1200, 10)
                    page.evaluate("() => document.activeElement?.blur()")
                    before_hover = page.evaluate(BOXES)
                    stable = page.evaluate(STABILITY)
                    r.hover()
                    self.assertEqual(page.evaluate(STABILITY), stable)
                    self.assertEqual(page.evaluate(BOXES), before_hover)
                    hovered = page.evaluate(BOXES)
                    old = next(x for x in before_hover if x['name'] == target_name)
                    new = next(x for x in hovered if x['name'] == target_name)
                    self.assertEqual((new['title'], new['when']), (old['title'], old['when']))
                    self.assertEqual(next(x for x in page.evaluate(ROW_AUDIT) if x['name'] == target_name)['issues'], [])
                    shown = r.evaluate(
                        """(el) => [...el.querySelectorAll(":scope > .row-acts > button")]
                        .filter((b) => b.checkVisibility({ opacityProperty: true }))
                        .map((b) => b.className)"""
                    )
                    self.assertEqual(shown, ["sprout", "put", "row-more"])
                    more.click()
                    page.locator('.row-menu:popover-open').wait_for()
                    self.assertEqual(page.evaluate(STABILITY), stable)
                    page.keyboard.press('Escape')
                    more.focus()

                # Open compact ⋯ menu by keyboard: new / archive / pin are all reachable.
                page.keyboard.press("Enter")
                menu = page.locator(".row-menu:popover-open")
                menu.wait_for()
                self.assertEqual(page.evaluate(STABILITY), stable)
                self.assertEqual(
                    menu.get_by_role("menuitem").all_inner_texts(),
                    ["새 갈래 시작하기", "완료하기", "Pin 해제"],
                )
                page.keyboard.press("Escape")
                menu.wait_for(state="hidden")
                self.assertTrue(more.evaluate("(e) => e === document.activeElement"))

        # Toggle Pin off and back on via compact ⋯ menu without altering hierarchy or unread.
        mid_id = ids["중간갈래"]
        before_mid = next(c for c in self.c.state()["chats"] if c["id"] == mid_id)
        more = row("중간갈래").locator(".row-more")
        more.focus()
        page.keyboard.press("Enter")
        menu = page.locator(".row-menu:popover-open")
        menu.wait_for()
        page.keyboard.press("ArrowDown")  # 완료하기
        page.keyboard.press("ArrowDown")  # Pin 해제
        with page.expect_response(lambda res: res.url.endswith(f"/api/pin/{mid_id}")):
            page.keyboard.press("Enter")
        row("중간갈래").locator(".pin-button:not(.pinned)").wait_for(state="attached")
        unpinned = next(c for c in self.c.state()["chats"] if c["id"] == mid_id)
        self.assertEqual((unpinned["parent"], unpinned["unread"], bool(unpinned.get("pinned"))), (before_mid["parent"], before_mid["unread"], False))

        more.focus()
        page.keyboard.press("Enter")
        menu.wait_for()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        with page.expect_response(lambda res: res.url.endswith(f"/api/pin/{mid_id}")):
            page.keyboard.press("Enter")
        row("중간갈래").locator(".pin-button.pinned").wait_for()
        repinned = next(c for c in self.c.state()["chats"] if c["id"] == mid_id)
        self.assertEqual((repinned["parent"], repinned["unread"], bool(repinned.get("pinned"))), (before_mid["parent"], before_mid["unread"], True))
        self.assertEqual(seen_calls, [])

    def test_compact_menu_new_branch_archive_and_undo_by_keyboard(self):
        ids = self.grow('합성 부모', '합성 보관')
        page, row = self.open_entry(1280)
        more = row('합성 부모').locator('.row-more')
        more.focus()
        page.keyboard.press('Enter')
        self.assertEqual(page.locator('.row-menu:popover-open').get_by_role('menuitem').first.inner_text(), '새 갈래 시작하기')
        page.keyboard.press('Enter')
        page.locator('.head h1', has_text='새 갈래').wait_for()
        page.evaluate("location.hash = '#chats'")
        row('합성 보관').locator('.row-more').focus()
        page.keyboard.press('Enter')
        page.keyboard.press('ArrowDown')
        self.assertEqual(page.evaluate('document.activeElement.textContent'), '완료하기')
        page.keyboard.press('Enter')
        page.locator('dialog').get_by_role('button', name='완료', exact=True).focus()
        page.keyboard.press('Enter')
        notice = page.locator('.went')
        notice.wait_for()
        self.assertTrue(self.c.completion_state(ids['합성 보관'])['completed'])
        notice.get_by_role('button', name='실행 취소').focus()
        page.keyboard.press('Enter')
        self.until(False, lambda: self.c.completion_state(ids['합성 보관'])['completed'])

    def test_mobile_coarse_320_344_and_390_deep_nested_and_root_rows(self):
        short_d1 = "모바일갈래"
        short_d2 = "모바일자식"
        deep_names = [f"모바일깊이{d:02d} 긴 이름의 합성 갈래 테스트" for d in range(1, 15)]
        ids = self.grow(
            short_d1,
            (short_d2, short_d1),
            deep_names[0],
            *[(b, a) for a, b in zip(deep_names, deep_names[1:])],
        )
        for name, cid in ids.items():
            if name is not None:
                self.c.pin(cid, True)
        for name in (short_d2, deep_names[5], deep_names[13]):
            self.seed_marks(ids[name], name[:4])
        self.names = {"elm"}
        self.age_all(hours=23)

        for vw in (320, 344, 390):
            with self.subTest(viewport_width=vw):
                page, row = self.open_entry(vw, mobile=True)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                titles = page.evaluate("""() => [...document.querySelectorAll('.chats .branch-row:not(.root):not(.draft) > .chat-row > .row-body')].filter(e => e.checkVisibility()).map(e => {
                    const body = e.getBoundingClientRect(), title = e.querySelector('.row-top').getBoundingClientRect();
                    return {body: body.width, title: title.width, rightGap: body.right - title.right};
                })""")
                self.assertTrue(titles)
                for title in titles:
                    self.assertAlmostEqual(title['body'], title['title'], delta=0.5)
                    self.assertAlmostEqual(title['rightGap'], 0, delta=0.5)
                rows = {r["name"]: r for r in page.evaluate(ROW_AUDIT)}
                self.assertEqual([r for r in rows.values() if r["issues"]], [], rows)
                self.assertEqual(page.evaluate(WRONG), [])
                self.assertEqual([x for x in page.evaluate(LINES) if x["wrong"]], [])

                # Standard mobile rows keep their 56px height and a 44x28 menu target.
                self.assertEqual(rows[short_d1]["height"], 56)
                self.assertEqual(rows[short_d2]["height"], 56)
                for check_name in (short_d2, deep_names[13]):
                    r = row(check_name)
                    r.scroll_into_view_if_needed()
                    btn = r.locator(".row-more").bounding_box()
                    self.assertEqual((round(btn["width"]), round(btn["height"])), (44, 28), check_name)

                # Tapping ⋯ on the deepest mobile row opens the full touch menu inside the viewport.
                deep_row = row(deep_names[13])
                deep_row.scroll_into_view_if_needed()
                deep_row.locator(".row-more").tap()
                menu = page.locator(".row-menu:popover-open")
                menu.wait_for()
                self.assertEqual(
                    menu.get_by_role("menuitem").all_inner_texts(),
                    ["새 갈래 시작하기", "완료하기", "Pin 해제"],
                )
                self.assertGreaterEqual(menu.get_by_role("menuitem").first.bounding_box()["height"], 44)
                mb = menu.bounding_box()
                self.assertTrue(mb["x"] >= 0 and mb["x"] + mb["width"] <= vw and mb["y"] >= 0 and mb["y"] + mb["height"] <= 850, mb)
                page.keyboard.press("Escape")
                menu.wait_for(state="hidden")


    def overlay_scene(self):
        ids = self.grow("상위갈래", ("중간갈래", "상위갈래"), ("깊은갈래", "중간갈래"), "긴 이름이 두 줄이 되도록 충분히 길게 적어 둔 합성 갈래의 이름입니다")
        for chat in [c["id"] for c in self.c.state()["chats"]]:
            self.c.seen(chat, 1 << 40)
        self.c.pin(ids["중간갈래"], True)
        self.seed_marks(ids["중간갈래"], "중간")
        self.age_all(hours=23)
        return ids

    def assert_takes_no_room(self, page):
        rows = page.evaluate(ROOM)
        self.assertGreaterEqual(len(rows), 4)
        for got in rows:
            with self.subTest(row=got["name"]):
                self.assertEqual((got["controls"], got["foot"]), ("0px", "5px"), got)
                self.assertAlmostEqual(got["marksGap"], 4, delta=0.5)  # the row's own padding and no more
                self.assertAlmostEqual(got["titleGap"], 2, delta=0.5)

    def assert_menu_lies_over(self, page, row, hover):
        """Before, under the pointer, under the keyboard and after: not one box moves; hidden it takes no press."""
        more = row.locator(".row-more")
        row.scroll_into_view_if_needed()
        page.mouse.move(1200, 10)
        before = page.evaluate(EVERY_BOX)
        at = more.bounding_box()
        x, y = at["x"] + at["width"] / 2, at["y"] + at["height"] / 2
        on_top = "([x, y]) => { const e = document.elementFromPoint(x, y).closest('a, button'); return e.matches('.row-more') ? 'menu' : e.matches('.chat-row') ? 'row' : e.className; }"
        self.assertEqual((more.evaluate("e => getComputedStyle(e).opacity"), page.evaluate(on_top, [x, y])), ("0", "row"))
        for reveal in ([lambda: row.hover()] if hover else []) + [lambda: more.focus()]:
            reveal()
            self.assertEqual(page.evaluate(EVERY_BOX), before)
            self.assertEqual((more.evaluate("e => getComputedStyle(e).opacity"), page.evaluate(on_top, [x, y])), ("1", "menu"))
            got = row.evaluate("""r => { const b = e => e.getBoundingClientRect(), m = r.querySelector('.row-more'), a = b(m), t = b(r.querySelector('strong')), i = b(m.querySelector('svg'));
                return {name: t.bottom - a.top, up: b(r).bottom - (i.top + i.height / 2), in: b(r).right - (i.left + i.width / 2), fill: getComputedStyle(m.parentElement).backgroundColor}; }""")
            self.assertAlmostEqual(got["up"], 16, delta=0.5)  # where a finger finds it
            self.assertAlmostEqual(got["in"], 24, delta=0.5)
            self.assertLess(got["name"], 4.5, got)  # no higher than the space under the letters
            self.assertRegex(got["fill"], r"^rgb\(")  # opaque
        if hover:
            row.hover()
            page.mouse.click(x, y)
            page.locator(".row-menu:popover-open").wait_for()
            self.assertEqual((page.evaluate("location.hash"), page.evaluate(EVERY_BOX)), ("#chats", before))
            page.keyboard.press("Escape")
        page.evaluate("document.activeElement.blur()")
        page.mouse.move(1200, 10)
        self.assertEqual((page.evaluate(EVERY_BOX), more.evaluate("e => getComputedStyle(e).opacity"), page.evaluate(on_top, [x, y])), (before, "0", "row"))

    def test_hidden_menu_takes_no_room_and_lies_under_the_name(self):
        self.overlay_scene()
        page, row = self.open_entry(1280)
        if self.engine == "webkit":  # open_entry gives WebKit a touch screen
            ctx = self.browser.new_context(viewport={"width": 1280, "height": 850})
            self.addCleanup(ctx.close)
            page = ctx.new_page()
            page.goto(self.url + "#chats")
            page.locator(".chat-row:visible").first.wait_for()
            row = lambda name: page.locator(".chats .branch-row:visible", has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")))
        for width in (240, 320, 400):
            with self.subTest(sidebar_width=width):
                self.resize_left_to(page, width)
                self.assert_takes_no_room(page)
                for name in ("상위갈래", "중간갈래"):
                    # headless WebKit on macOS never matches :hover, so there only the keyboard is tried
                    self.assert_menu_lies_over(page, row(name), hover=self.engine == "chromium")

    def test_a_laptop_with_a_touch_screen_keeps_the_mouse_layout(self):
        if self.engine != "chromium":
            return  # only Chromium can be told which pointers there are
        self.overlay_scene()
        browser = self.play.chromium.launch(args=["--blink-settings=primaryPointerType=4,availablePointerTypes=6,primaryHoverType=2,availableHoverTypes=3"])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 850})
        page.goto(self.url + "#chats")
        page.locator(".chat-row:visible").first.wait_for()
        self.assertEqual(page.evaluate("['(any-pointer: coarse)', '(pointer: fine)', '(hover: hover)'].map(q => matchMedia(q).matches)"), [True, True, True])
        self.assert_takes_no_room(page)
        self.assert_menu_lies_over(page, page.locator(".chats .branch-row", has=page.locator("strong", has_text="중간갈래")).last, hover=True)

    def test_touch_holds_room_only_where_the_menu_is_seen(self):
        self.overlay_scene()
        page, row = self.open_entry(390, mobile=True)
        rows = page.evaluate(ROOM.replace(":not(.root)", ""))  # the first row has no menu at its foot
        self.assertTrue(any(r["menu"] for r in rows) and any(not r["menu"] for r in rows), rows)
        for got in rows:
            with self.subTest(row=got["name"]):
                self.assertAlmostEqual(got["marksGap"], 48 if got["menu"] else 4, delta=0.5)

    def test_the_descendant_count_is_at_the_same_place_by_every_node(self):
        long = "긴 이름이 두 줄이 되도록 충분히 길게 적어 둔 합성 갈래의 이름입니다"
        ids = self.grow("고리 갈래", ("점 갈래", "고리 갈래"), ("잎", "점 갈래"), long, ("첫째", long), ("둘째", long), "많은 갈래")
        for i in range(100):
            self.below(ids["많은 갈래"], f"합성 {i}")
        self.work(ids["고리 갈래"], "합성 작업")
        for width in (390, 700, 1280):
            page, row = self.open_entry(width, mobile=width < 500)
            for side in ((240, 400) if width == 1280 else (None,)):
                if side:
                    self.resize_left_to(page, side)
                for folded in (False, True):
                    with self.subTest(width=width, side=side, folded=folded):
                        # the first node stays open, so that the others are seen
                        for name in ("고리 갈래", long, "많은 갈래"):
                            arrow = row(name).locator(".arrow")
                            if (arrow.get_attribute("aria-expanded") == "true") == folded:
                                arrow.focus()
                                page.keyboard.press("Enter")
                        got = page.evaluate("""() => [...document.querySelectorAll('.chats .branch-row')].filter(r => r.checkVisibility() && r.querySelector(':scope > .num.kids')).map(r => {
                            const b = e => e.getBoundingClientRect(), k = r.querySelector(':scope > .num.kids'), kb = b(k), n = b(r.querySelector(':scope > :is(.node, .arrow)'));
                            const face = r.querySelector(':scope > :is(.node, .arrow) > .avatar');
                            const text = document.createRange(); text.selectNodeContents(r.querySelector('strong'));
                            const clear = (a, z, gap) => a.right + gap <= z.left || z.right + gap <= a.left || a.bottom + gap <= z.top || z.bottom + gap <= a.top;
                            const f = face && b(face);
                            const ringDist = f && Math.hypot(Math.max(kb.left, Math.min((f.left + f.right) / 2, kb.right)) - (f.left + f.right) / 2, Math.max(kb.top, Math.min((f.top + f.bottom) / 2, kb.bottom)) - (f.top + f.bottom) / 2);
                            return {name: r.querySelector('strong').textContent, root: r.classList.contains('root'), outlineClear: !f || ringDist > f.width / 2 + 3.5, textClear: [...text.getClientRects()].every(t => clear(kb, t, 1)), count: k.textContent, label: k.getAttribute('aria-label'),
                              at: [kb.left - n.left - n.width / 2, kb.bottom - n.top - n.height / 2], clear: b(r.querySelector('.row-top')).left - kb.right}; })""")
                        # folded, those below a folded one are not seen
                        self.assertTrue(({"2", "99+"} if folded else {"1", "2", "99+"}) <= {g["count"] for g in got}, got)
                        self.assertIn(("99+", "하위 갈래 100개"), {(g["count"], g["label"]) for g in got})
                        for g in got:
                            self.assertAlmostEqual(g["at"][0], 11 if g["root"] else 5, delta=0.5, msg=g)
                            if g["root"]:
                                self.assertAlmostEqual(g["at"][1], -10, delta=0.5, msg=g)
                                self.assertTrue(g["outlineClear"] and g["textClear"], g)
                            else:
                                self.assertAlmostEqual(g["at"][1], -4, delta=0.5, msg=g)
                                self.assertGreaterEqual(g["clear"], -1, g)
            page.context.close()


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class NarrowSidebarRowsInWebKit(NarrowSidebarRows):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
