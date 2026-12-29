"""Synthetic sidebar status and conversation read-boundary regressions."""
import unittest
from test_ui import Page, sync_playwright
from test_sidebar_ui import SidebarBase
from test_chat import ChatCase

class StatusAuthority(ChatCase):
    def test_last_real_word_and_assistant_fetch_are_exact(self):
        chat = self.home['elm']
        def word():
            return next(c for c in self.c.state()['chats'] if c['id'] == chat)['last_word']
        self.assertIsNone(word())
        self.c.say(chat, '합성 사용자 발화')
        first = word()
        self.assertEqual((first['from'], first['assistant_fetched']), ('user', False))
        self.c.read(chat)  # user viewing does not move the assistant's mark
        self.s._run(lambda db, now: db.execute("INSERT INTO reads VALUES(?,?,?,?)", (int(chat[2:]), '다른비서', first['id'], now)))
        self.assertFalse(word()['assistant_fetched'])
        self.c.read(chat, me='elm')
        self.assertTrue(word()['assistant_fetched'])
        self.c.start('elm', text='시작', parent=chat, title='합성 갈래')  # system announcement is not the last word
        self.assertEqual(word(), {**first, 'assistant_fetched': True})
        self.c.say(chat, '두 번째 발화')
        self.assertFalse(word()['assistant_fetched'])

@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class SidebarStatus(SidebarBase):
    def test_counts_halo_and_status_coexist(self):
        ids = self.grow('부모', ('자식', '부모'), ('손자', '자식'))
        for chat in ids.values(): self.c.seen(chat, 1 << 40)
        self.c.pin(ids['손자'], True)
        task = self.work(ids['자식'], '합성 작업')
        for i in range(10): self.c.contact('elm', 'notice', f'소식 {i}', f'합성 {i}', '', chat=ids['자식'])
        self.c.say(ids['자식'], '마지막 사용자 발화')
        self.c.propose('elm', task, '고르기', ['가', '나'], '가', '이유')
        for width in (390, 1280):
            page, errors, row = self.open_at(width, reduced_motion='reduce')
            child = row('자식')
            self.assertEqual(child.locator('.unread-count').inner_text(), '9+')
            self.assertEqual(child.locator('.action-mark').count(), 1)
            self.assertEqual(child.locator('.delivery.ack').count(), 1)
            self.assertEqual(child.locator('.walk-ring[data-walk=doing]').count(), 1)
            self.assertEqual(child.locator('.walk-ring').evaluate('(e) => getComputedStyle(e).animationName'), 'none')
            self.assertEqual(row('부모').locator('.num.kids').get_attribute('aria-label'), '하위 갈래 2개')
            self.assertEqual(row('손자').locator('.num.kids').count(), 0)
            page.context.close()

    def test_ack_and_assistant_read_and_zero_unread(self):
        page, errors, row = self.open_at(1280, '#chat/H-1')
        page.locator('.composer textarea').fill('합성 사용자 메시지')
        page.get_by_role('button', name='보내기').click()
        root = row('elm')
        root.locator('.delivery.ack').wait_for()
        self.assertEqual(root.locator('.unread-count').inner_text(), '0')
        self.c.read('H-1', me='elm')
        self.again(page)
        root.locator('.delivery.read').wait_for()
        self.assertIn('이해 여부', root.locator('.delivery').get_attribute('aria-label'))
        self.assertEqual(errors, [])
        page.context.close()

    def test_sending_failure_and_unknown_are_distinct(self):
        page, errors, row = self.open_at(1280, '#chat/H-1')
        held = []
        page.route('**/api/say/H-1', lambda route: held.append(route))
        page.locator('.composer textarea').fill('전송 중 합성 발화')
        page.get_by_role('button', name='보내기').click()
        page.wait_for_function("() => document.querySelector('.branch-row.root .delivery.sending')")
        self.assertEqual(len(held), 1)
        held.pop().fulfill(status=409, content_type='application/json', body='{"message":"보내지 못했어요"}')
        row('elm').locator('.delivery.failed').wait_for()
        self.assertEqual(row('elm').locator('.delivery.failed').get_attribute('aria-label'), '메시지 전송 실패')
        page.unroute('**/api/say/H-1')
        page.route('**/api/say/H-1', lambda route: route.abort('failed'))
        page.get_by_role('button', name='보내기').click()
        row('elm').locator('.delivery.unknown').wait_for()
        self.assertIn('미확인', row('elm').locator('.delivery.unknown').get_attribute('aria-label'))
        page.context.close()

    def test_touch_send_is_visible_after_leaving_the_conversation(self):
        page, errors, row = self.open_at(390)
        page.goto(self.url + '#chat/H-1')
        held = []
        page.route('**/api/say/H-1', lambda route: held.append(route))
        page.locator('.composer textarea').fill('모바일 합성 전송')
        page.get_by_role('button', name='보내기').tap()
        page.wait_for_function("() => document.querySelector('#chats .delivery.sending')")
        page.goto(self.url + '#chats')
        row('elm').locator('.delivery.sending').wait_for()
        held.pop().fulfill(status=409, content_type='application/json', body='{"message":"보내지 못했어요"}')
        row('elm').locator('.delivery.failed').wait_for()
        self.assertEqual(errors, [])
        page.context.close()

    def test_unread_display_boundaries(self):
        page, errors, row = self.open_at(390)
        for number, shown in ((0, '0'), (1, '1'), (9, '9'), (10, '9+')):
            page.evaluate("""(n) => { state.chats.find(c => c.id === 'H-1').unread = n; listed = ''; draw(true); }""", number)
            badge = row('elm').locator('.unread-count')
            self.assertEqual((badge.inner_text(), badge.get_attribute('aria-label')), (shown, f'새 메시지 {number}'))
        self.assertEqual(errors, [])
        page.context.close()

    def test_large_descendant_count_is_exact_to_assistive_technology(self):
        ids = self.grow('합성 가지')
        page, errors, row = self.open_at(1280)
        page.evaluate("""() => { const c = state.chats.find(x => x.title === '합성 가지');
          for (let i = 0; i < 100; i++) state.chats.push({ ...c, id: `synthetic-${i}`, parent: c.id, title: `합성 ${i}`, last_word: null });
          listed = ''; draw(true); }""")
        count = row('합성 가지').locator('.num.kids')
        self.assertEqual((count.inner_text(), count.get_attribute('aria-label')), ('99+', '하위 갈래 100개'))
        box, node, title = count.bounding_box(), row('합성 가지').locator('.arrow').bounding_box(), row('합성 가지').locator('strong').bounding_box()
        self.assertGreater(box['x'], node['x'] + node['width'] / 2)
        self.assertLessEqual(box['x'] + box['width'], title['x'] + 1)
        self.assertEqual(errors, [])
        page.context.close()

@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class SidebarStatusInWebKit(SidebarStatus):
    engine = 'webkit'


# A synthetic list far larger than a real one, drawn once: what is on it, and how often a row's `parent` was read while working it out.
LARGE = """([shape, size]) => {
  const base = state.chats.find((c) => c.base);
  let reads = 0;
  const made = [base];
  for (let i = 0; i < size; i++) {
    const last = i === size - 1, parent = shape === "wide" || !i ? base.id : made[i].id;
    const c = { id: `H-${1000 + i}`, who: base.who, base: false, title: `합성 ${i}`, archived: shape !== "wide" && !last, turns: 0, unread: last ? 2 : 0, active: 0, moved_at: base.moved_at, last_word: null };
    Object.defineProperty(c, "parent", { enumerable: true, get: () => (reads++, parent) });
    made.push(c);
  }
  state.chats = made;
  folds = shape === "folded" ? { [base.who]: { [base.id]: false } } : {};
  projectionOpen.clear();
  const box = document.createElement("div");
  box.append(...chatList(null).filter(Boolean));
  return { reads, rows: box.querySelectorAll(".branch-row").length, total: box.querySelector(".root ~ .num.kids, .root .num.kids")?.getAttribute("aria-label") };
}"""


@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class LargeSidebar(SidebarBase):
    def test_one_drawing_goes_through_a_deep_or_wide_tree_a_bounded_number_of_times(self):
        page, errors, row = self.open_at(1280)
        for shape, size in (("deep", 400), ("folded", 400), ("wide", 3000)):
            with self.subTest(shape=shape, size=size):
                got = page.evaluate(LARGE, [shape, size])
                # Every one is on it: a chain stays because its end is in use (and, folded, has something unread).
                self.assertEqual((got["rows"], got["total"]), (size + 1, f"하위 갈래 {size}개"))
                self.assertLessEqual(got["reads"], 8 * size, got)
        self.assertEqual(errors, [])
        page.context.close()
