"""T215: "내 차례" is a tray at the foot of the sidebar. Its coming, going and growing move nothing that is read in the list. All words are synthetic."""
import unittest

from test_sidebar_ui import SidebarBase
from test_ui import sync_playwright

# Where the list stands: how far it is scrolled, and where on the screen its first row in sight is.
PLACE = """() => {
  const list = document.getElementById("chats"), top = list.getBoundingClientRect().top;
  const row = [...list.querySelectorAll(".chat-row")].find((e) => e.getBoundingClientRect().top >= top);
  return { at: Math.round(list.scrollTop), row: row.getAttribute("href"), y: Math.round(row.getBoundingClientRect().top) };
}"""
SIZES = """() => {
  const box = (id) => document.getElementById(id).getBoundingClientRect();
  const tray = box("my-turn"), list = box("chats"), side = box("sidebar");
  return { tray: tray.height, list: list.height, side: side.height, gap: side.bottom - tray.bottom, under: tray.top - list.bottom };
}"""


@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class TurnTray(SidebarBase):
    def setUp(self):
        super().setUp()
        self.ids = self.grow(*[f"갈래 {i:02d}" for i in range(30)])
        for chat in self.ids.values():
            self.c.seen(chat, 1 << 40)
        self.asked = []

    def ask(self, n):
        for _ in range(n):
            i = len(self.asked)
            self.asked.append(self.c.contact("elm", "question", f"질문 {i}", f"합성 질문 {i}", "", chat="H-1")["contact"])

    def withdraw(self):
        while self.asked:
            self.c.withdraw_request("elm", self.asked.pop(), "필요 없어졌어요")

    def told(self, page):
        """Everything asked and withdrawn so far, drawn. One more answer may not be it: the screen can take one it had asked for between two writes."""
        count = lambda: page.evaluate("document.querySelector('#my-turn .count')?.textContent")
        for _ in range(3):
            self.again(page)
            if count() == f"{len(self.asked)}건":
                break
        self.assertEqual(count(), f"{len(self.asked)}건")

    def scroll(self, page, where):
        page.evaluate("(w) => { const l = document.getElementById('chats'); l.scrollTop = w * (l.scrollHeight - l.clientHeight); }", where)
        page.wait_for_timeout(50)

    def test_the_place_in_the_list_stays_while_the_tray_comes_goes_and_grows(self):
        page, errors, row = self.open_at(1280)
        empty = page.evaluate(SIZES)
        self.assertEqual(page.locator("#my-turn").inner_text().split(), ["내", "차례", "0건"])
        self.assertLessEqual(empty["tray"], 48)
        self.assertLessEqual(empty["gap"], 12)  # at the foot
        self.assertGreaterEqual(empty["under"], 0)  # below the list, over none of it
        for where in (0, 0.5, 1):
            with self.subTest(where=where):
                self.scroll(page, where)
                place = page.evaluate(PLACE)
                for n in (1, 5):
                    self.ask(n)
                    self.told(page)
                    self.assertEqual(page.evaluate(PLACE), place, f"+{n}")
                self.assertGreater(page.evaluate(SIZES)["tray"], 150)
                self.withdraw()
                self.told(page)
                page.locator("#my-turn.is-empty").wait_for()
                self.assertEqual(page.evaluate(PLACE), place, "none left")
        self.assertEqual((errors, page.url.split("#")[1]), ([], "chats"))
        page.context.close()

    def test_room_left_at_the_end_is_given_up_and_the_last_row_is_never_covered(self):
        self.ask(3)
        page, errors, row = self.open_at(1280)
        self.scroll(page, 1)
        place = page.evaluate(PLACE)
        self.withdraw()
        self.told(page)
        self.assertEqual(page.evaluate(PLACE), place)
        room = lambda: page.evaluate("parseFloat(document.getElementById('chats').style.getPropertyValue('--hold')) || 0")
        self.assertGreater(room(), 0)
        # scrollTop changes synchronously, but its scroll event (and trimHold) need a rendering turn.
        page.evaluate("""() => new Promise((resolve, reject) => {
          const list = document.getElementById('chats');
          const timer = setTimeout(() => reject(new Error('list did not scroll')), 8000);
          list.addEventListener('scroll', () => { clearTimeout(timer); resolve(); }, { once: true });
          list.scrollTop = 0;
        })""")
        self.assertEqual(page.evaluate("document.getElementById('chats').scrollTop"), 0)
        self.assertEqual(room(), 0)
        self.ask(3)
        self.told(page)
        self.scroll(page, 1)
        last = page.locator("#chats .chat-row").last.bounding_box()
        self.assertLessEqual(last["y"] + last["height"], page.locator("#my-turn").bounding_box()["y"])
        self.assertEqual(errors, [])
        page.context.close()

    def test_many_scroll_in_the_tray_also_on_a_low_screen_and_after_a_fold_changes_size(self):
        self.ask(20)
        page, errors, row = self.open_at(1280)
        page.locator("#my-turn [data-turn-toggle]").click()
        for width, height in ((1280, 850), (900, 420), (1280, 850)):
            with self.subTest(width=width, height=height):
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(100)
                size = page.evaluate(SIZES)
                self.assertLessEqual(size["tray"], size["side"] / 2 + 1)
                self.assertGreaterEqual(size["list"], 87)
                self.assertGreaterEqual(size["under"], 0)
        # A narrow screen has no sidebar: there it stays at the top of the home screen, as before.
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#main .turn-assist.turn-mobile").wait_for()
        self.assertFalse(page.locator("#my-turn").is_visible())
        page.set_viewport_size({"width": 1280, "height": 850})
        page.locator("#my-turn .turn-row").first.wait_for()
        self.assertEqual(errors, [])
        page.context.close()

    def test_the_keyboard_keeps_its_row_in_sight_and_stays_in_the_tray(self):
        page, errors, row = self.open_at(1280)
        link = page.locator("#chats .chat-row").nth(25)
        link.focus()  # not the Tab key: WebKit on a Mac passes links by
        self.assertTrue(link.evaluate("(e) => e.matches(':focus-visible')"))
        target = link.get_attribute("href")
        page.evaluate("() => { const l = document.getElementById('chats'), e = document.activeElement; l.scrollTop += e.getBoundingClientRect().bottom - l.getBoundingClientRect().bottom; }")
        foot = page.evaluate("document.activeElement.getBoundingClientRect().bottom")
        self.assertAlmostEqual(foot, page.evaluate("document.getElementById('chats').getBoundingClientRect().bottom"), delta=2)
        self.ask(5)
        self.told(page)
        self.assertLess(page.evaluate("document.getElementById('chats').getBoundingClientRect().bottom"), foot)  # where the row was is the tray now
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('href')"), target)
        self.assertTrue(page.evaluate("document.activeElement.getBoundingClientRect().bottom <= document.getElementById('chats').getBoundingClientRect().bottom + 1"))
        page.locator("#my-turn .turn-row").first.focus()
        self.withdraw()
        self.told(page)
        self.assertEqual(page.evaluate("document.activeElement.id"), "my-turn")
        self.assertEqual(errors, [])
        page.context.close()

    def test_folding_and_showing_what_was_put_away_work_beside_it(self):
        self.c.change("user", self.ids["갈래 03"], archived=True, anyway=True)
        self.ask(4)
        page, errors, row = self.open_at(1280)
        self.scroll(page, 0.5)
        place = page.evaluate(PLACE)
        page.locator("#my-turn [data-turn-collapse]").click()
        self.assertEqual(page.evaluate(PLACE), place)
        page.locator("#my-turn [data-turn-collapse]").click()
        self.assertEqual(page.evaluate(PLACE), place)
        self.scroll(page, 0)
        page.locator(".keep input:visible").click()
        row("갈래 03").wait_for()
        self.assertEqual(page.locator("#my-turn .turn-head").count(), 1)
        self.assertEqual(errors, [])
        page.context.close()


class TurnTrayInWebKit(TurnTray):
    engine = "webkit"


class TurnTrayInListPanel(TurnTray):
    """On a narrow screen the list is a panel over the conversation and all of it scrolls: there the tray sticks to the foot."""
    PANEL = """() => {
      const side = document.getElementById("sidebar"), tray = document.getElementById("my-turn").getBoundingClientRect(), row = side.querySelectorAll(".chat-row")[12];
      return { at: Math.round(side.scrollTop), y: Math.round(row.getBoundingClientRect().y), top: Math.round(tray.top), bottom: Math.round(tray.bottom), height: Math.round(tray.height) };
    }"""
    # how far the row with the keyboard reaches under the tray
    UNDER = "() => Math.round(document.activeElement.getBoundingClientRect().bottom - document.getElementById('my-turn').getBoundingClientRect().top)"

    def panel(self, height=700):
        context = self.browser.new_context(viewport={"width": 390, "height": height}, has_touch=True)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url + f"#chat/{self.ids['갈래 01']}")
        page.locator("#main .scroll.early").wait_for(state="detached")  # a press on the early screen may be lost
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.locator(".head .list-toggle").click()
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        return page, errors

    def scroll(self, page, where):
        page.evaluate("(w) => { const s = document.getElementById('sidebar'); s.scrollTop = w * (s.scrollHeight - s.clientHeight); }", where)
        page.wait_for_timeout(50)

    def test_the_place_in_the_list_stays_while_the_tray_comes_goes_and_grows(self):
        page, errors = self.panel()
        for where in (0, 0.5, 1):
            with self.subTest(where=where):
                self.scroll(page, where)
                before = page.evaluate(self.PANEL)
                self.assertLessEqual(before["height"], 48)
                self.ask(5)
                self.told(page)
                grown = page.evaluate(self.PANEL)
                self.assertEqual((grown["at"], grown["y"], grown["bottom"]), (before["at"], before["y"], 700))
                self.assertGreater(grown["height"], 150)
                self.withdraw()
                self.told(page)
                page.locator("#my-turn.is-empty").wait_for()
                after = page.evaluate(self.PANEL)
                self.assertEqual((after["at"], after["y"], after["height"]), (before["at"], before["y"], before["height"]))
        self.assertEqual(errors, [])
        page.context.close()

    def test_room_left_at_the_end_is_given_up_and_the_last_row_is_never_covered(self):
        self.ask(20)
        page, errors = self.panel()
        self.scroll(page, 1)
        last = page.locator("#sidebar .chat-row").last.bounding_box()
        self.assertLessEqual(last["y"] + last["height"], page.locator("#my-turn").bounding_box()["y"])
        self.assertLessEqual(page.evaluate(self.PANEL)["height"], 0.4 * 700 + 1)
        self.assertEqual(errors, [])
        page.context.close()

    def test_the_keyboard_keeps_its_row_in_sight_and_stays_in_the_tray(self):
        self.ask(5)
        page, errors = self.panel()
        tab = "Alt+Tab" if self.engine == "webkit" else "Tab"  # Safari's keys pass links by without it
        rows = page.locator("#sidebar .chats .chat-row")
        rows.nth(5).focus()
        for _ in range(120):  # down the list with the keyboard, past where the tray stands
            page.keyboard.press(tab)
            if page.evaluate("document.activeElement.matches('.chats .chat-row')"):
                self.assertLessEqual(page.evaluate(self.UNDER), 1, page.evaluate("document.activeElement.textContent"))
            if page.evaluate("document.activeElement.getAttribute('href')") == rows.nth(25).get_attribute("href"):
                break
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('href')"), rows.nth(25).get_attribute("href"))
        # a row just above the tray, which then grows over where it was
        self.withdraw()
        self.told(page)
        page.evaluate("() => { const s = document.getElementById('sidebar'); s.scrollTop += document.activeElement.getBoundingClientRect().bottom - document.getElementById('my-turn').getBoundingClientRect().top; }")
        target = page.evaluate("document.activeElement.getAttribute('href')")
        foot = page.evaluate("document.activeElement.getBoundingClientRect().bottom")
        self.ask(5)
        self.told(page)
        self.assertLess(page.evaluate(self.PANEL)["top"], foot)
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('href')"), target)
        self.assertLessEqual(page.evaluate(self.UNDER), 1)
        self.assertEqual(errors, [])
        page.context.close()

    def test_folding_and_showing_what_was_put_away_work_beside_it(self):
        self.ask(4)
        page, errors = self.panel()
        self.scroll(page, 0.5)
        before = page.evaluate(self.PANEL)
        for _ in range(2):
            page.locator("#my-turn [data-turn-collapse]").click()
            after = page.evaluate(self.PANEL)
            self.assertEqual((after["at"], after["y"], after["bottom"]), (before["at"], before["y"], 700))
        self.assertEqual(errors, [])
        page.context.close()

    test_many_scroll_in_the_tray_also_on_a_low_screen_and_after_a_fold_changes_size = None


class TurnTrayInListPanelInWebKit(TurnTrayInListPanel):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
