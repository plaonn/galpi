"""Synthetic sidebar status and conversation read-boundary regressions."""
import io
import re
import unittest

from PIL import Image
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
    def test_one_message_slot_keeps_both_relevant_states_accessible(self):
        page, errors, row = self.open_at(1280)
        results = page.evaluate("""() => {
          const c = state.chats.find(x => x.base);
          return [
            [0, null], [1, null], [10, null], [0, 'sending'], [0, 'ack'],
            [0, 'read'], [0, 'failed'], [0, 'unknown'], [3, 'ack'],
            [3, 'sending'], [3, 'failed'], [3, 'unknown']
          ].map(([unread, status]) => {
            deliveryLocal.clear();
            if (status && status !== 'read') deliveryLocal.set(c.id, {once: 'synthetic', status});
            const word = status === 'read' ? {id: 1, from: 'user', assistant_fetched: true} : null;
            const el = marks({turns: 1, unread}, NONE, {...c, last_word: word});
            return {unread, status, slots: el.querySelectorAll('[data-slot=message]').length,
              visual: el.querySelectorAll('.delivery, .unread-count').length,
              delivery: el.querySelector('.delivery')?.classList[1] || null,
              count: el.querySelector('.unread-count')?.textContent || null,
              label: el.textContent + ' ' + [...el.querySelectorAll('[aria-label], [title]')].map(e => (e.getAttribute('aria-label') || '') + ' ' + (e.title || '')).join(' '),
              action: el.querySelectorAll('.action-mark').length};
          });
        }""")
        for got in results:
            with self.subTest(got=got):
                self.assertEqual((got['slots'], got['visual'], got['action']), (1, 1, 1))
                unresolved = got['status'] in ('sending', 'failed', 'unknown')
                if got['unread'] and not unresolved:
                    self.assertEqual(got['count'], '9+' if got['unread'] > 9 else str(got['unread']))
                elif got['status']:
                    self.assertEqual(got['delivery'], got['status'])
                else:
                    self.assertEqual(got['count'], '0')
                if got['unread']:
                    self.assertIn(f"새 메시지 {got['unread']}", got['label'])
        self.assertEqual(errors, [])
        page.context.close()

    def test_hidden_counts_and_missing_delivery_are_not_misrepresented(self):
        page, errors, row = self.open_at(1280)
        got = page.evaluate("""() => {
          const c = {...state.chats.find(x => x.base)}; delete c.last_word;
          deliveryLocal.delete(c.id);
          const el = marks({turns: 0, unread: 1}, {turns: 2, unread: 10}, c);
          const stateIcon = el.querySelector('[data-slot=message] [role=img]');
          return [stateIcon.className, stateIcon.textContent, stateIcon.getAttribute('aria-label'),
            el.querySelector('.action-mark').getAttribute('aria-label')];
        }""")
        self.assertIn('unread-count', got[0])
        self.assertEqual(got[1], '9+')
        self.assertIn('새 메시지 1', got[2])
        self.assertIn('하위 새 메시지 10', got[2])
        self.assertIn('미확인', got[2])
        self.assertEqual(got[3], '하위 내 차례 2')
        self.assertEqual(errors, [])
        page.context.close()

    def test_what_waits_for_the_user_outweighs_what_is_new_on_every_background(self):
        ids = self.grow('둘 다')
        self.c.seen(ids['둘 다'], 1 << 40)
        self.c.contact('elm', 'question', '합성 확인', '합성 내용', '', chat=ids['둘 다'])
        for width in (390, 1280):
            page, errors, row = self.open_at(width)
            got = row('둘 다').evaluate("""r => { const c = (e, k) => getComputedStyle(e)[k], a = r.querySelector('.action-mark'), u = r.querySelector('.unread-count');
              const probe = document.createElement('i'); document.body.append(probe);
              const token = name => { probe.style.color = `var(${name})`; return c(probe, 'color'); };
              const out = {action: c(a, 'backgroundColor'), glyph: c(a, 'color'), newFill: c(u, 'backgroundColor'), newInk: c(u, 'color'),
                behind: [token('--soft'), token('--bg'), token('--surface'), 'rgb(240, 236, 227)']};  // the list, the phone's list, the open row, the row pointed at
              probe.remove(); return out; }""")
            lum = lambda c: sum(w * (v / 3294.6 if v <= 10 else ((v / 255 + .055) / 1.055) ** 2.4)
                                for w, v in zip((.2126, .7152, .0722), map(float, re.findall(r'[\d.]+', c)[:3])))
            ratio = lambda a, b: (max(lum(a), lum(b)) + .05) / (min(lum(a), lum(b)) + .05)
            for part in ('action', 'glyph', 'newFill', 'newInk'):
                self.assertRegex(got[part], r'^rgb\(', (part, got))  # opaque: a colour that did not resolve is see-through
            for behind in got['behind']:
                with self.subTest(width=width, behind=behind):
                    self.assertGreaterEqual(ratio(got['action'], behind), 4.5, got)
                    self.assertGreater(ratio(got['action'], behind), ratio(got['newInk'], behind), got)
                    self.assertGreater(ratio(got['action'], behind), 4 * ratio(got['newFill'], behind), got)
            self.assertGreaterEqual(ratio(got['glyph'], got['action']), 4.5, got)
            self.assertGreaterEqual(ratio(got['newInk'], got['newFill']), 4.5, got)
            self.assertEqual(errors, [])
            page.context.close()

    def test_the_walk_is_a_soft_light_behind_the_node_and_its_lines(self):
        ids = self.grow('할 것', ('할 것 아래', '할 것'), '하는 것', ('하는 것 아래', '하는 것'), '끝난 것', ('끝난 것 아래', '끝난 것'), '없는 것')
        page, errors, row = self.open_at(1280, device_scale_factor=2)
        before_boxes = page.evaluate("""() => [...document.querySelectorAll('.chats .branch-row')].map(r => {
          const b = e => { const x = e.getBoundingClientRect(); return [x.x, x.y, x.width, x.height]; };
          return [r.querySelector('strong').textContent, b(r.querySelector(':scope > :is(.node, .arrow)')), b(r.querySelector('strong'))];
        })""")
        for name, status in (('할 것', 'todo'), ('하는 것', 'doing'), ('끝난 것', 'done')):
            x = self.c.change_steps('elm', ids[name], 0, '걸음', [{'do': 'add', 'text': '합성 걸음'}])
            if status != 'todo':
                self.c.change_steps('elm', ids[name], x['version'], '걸음', [{'do': 'status', 'step': x['steps'][0]['step'], 'status': status, 'evidence': '합성'}])
        page.reload()
        row('할 것').locator('.walk-ring').wait_for(state='attached')
        after_boxes = page.evaluate("""() => [...document.querySelectorAll('.chats .branch-row')].map(r => {
          const b = e => { const x = e.getBoundingClientRect(); return [x.x, x.y, x.width, x.height]; };
          return [r.querySelector('strong').textContent, b(r.querySelector(':scope > :is(.node, .arrow)')), b(r.querySelector('strong'))];
        })""")
        self.assertEqual(before_boxes, after_boxes)  # applying step rings causes zero layout movement
        colours = []
        for name, walk in (('할 것', 'todo'), ('하는 것', 'doing'), ('끝난 것', 'done')):
            got = row(name).evaluate("""r => {
              const a = r.querySelector(':scope > .arrow'), ring = a.querySelector('.walk-ring');
              const s = getComputedStyle(a, '::before'), stem = getComputedStyle(r, '::after');
              const ab = a.getBoundingClientRect(), rb = r.getBoundingClientRect();
              return {
                markerDisplay: getComputedStyle(ring).display,
                width: s.width, height: s.height, border: s.borderTopWidth, radius: s.borderTopLeftRadius,
                bg: s.backgroundColor, color: s.borderTopColor, anim: s.animationName,
                stemTop: parseFloat(stem.top), stemLeft: parseFloat(stem.left),
                midY: ab.top - rb.top + ab.height / 2, midX: ab.left - rb.left + ab.width / 2,
              };
            }""")
            self.assertEqual(got['markerDisplay'], 'none', got)
            self.assertEqual((got['width'], got['height'], got['border']), ('15px', '15px', '2px'), got)
            self.assertEqual(got['bg'], 'rgb(237, 234, 226)', got)  # neutral light fill when unselected
            self.assertEqual(got['anim'], 'ring-breathe' if walk == 'doing' else 'none', got)
            # Branch stem starts on the node axis so it meets the circular ring cleanly.
            self.assertAlmostEqual(got['stemTop'], got['midY'], delta=0.5, msg=got)
            self.assertAlmostEqual(got['stemLeft'] + 0.75, got['midX'], delta=0.5, msg=got)
            colours.append(got['color'])
        self.assertEqual(len(set(colours)), 3)
        self.assertEqual(row('없는 것').locator('.walk-ring').count(), 0)
        neutral = row('없는 것').locator(':scope > .node').evaluate("""n => {
          const s = getComputedStyle(n, '::before');
          return [s.width, s.height, s.borderTopColor, s.backgroundColor];
        }""")
        self.assertEqual(neutral, ['11px', '11px', 'rgb(203, 196, 182)', 'rgb(203, 196, 182)'])
        circles = page.evaluate("""() => [...document.querySelectorAll('.chats .arrow:not(.root-fold)')].map(a => getComputedStyle(a).gridTemplateColumns)""")
        self.assertEqual(set(circles), {'30px'}, circles)  # the node stays on its line, with a ring or without
        # Painted at 2x: the 2px ring edge is coloured while the descending stem just below the ring stays untouched.
        node = row('할 것').locator(':scope > .arrow').bounding_box()
        cx, cy = node['x'] + node['width'] / 2, node['y'] + node['height'] / 2

        def sample():
            picture = Image.open(io.BytesIO(page.screenshot(animations='disabled'))).convert('RGB')
            return (
                picture.getpixel((round((cx + 6.5) * 2), round(cy * 2))),   # on the 2px ring edge (radius 7.5)
                picture.getpixel((round(cx * 2) - 1, round((cy + 10) * 2))),  # on the stem below the ring
            )

        lit_ring, lit_stem = sample()
        page.evaluate("() => { for (const e of document.querySelectorAll('.walk-ring')) e.remove(); }")
        off_ring, off_stem = sample()
        self.assertNotEqual(lit_ring, off_ring)  # ring colour is painted on the node edge
        self.assertEqual(lit_stem, off_stem)     # stem below the ring is unaffected
        # Verify selected lineage state, contrast, and reduced motion after navigating to a child.
        page.evaluate("(id) => { location.hash = chatHash(id); }", ids['하는 것 아래'])
        page.locator('.chat-row[aria-current]').wait_for()
        row('하는 것').locator('.walk-ring').wait_for(state='attached')
        sel = row('하는 것').evaluate("""r => {
          const a = r.querySelector(':scope > .arrow');
          const before = getComputedStyle(a, '::before'), after = getComputedStyle(a, '::after');
          return { on: r.parentElement.classList.contains('on'), border: before.borderTopWidth, bg: before.backgroundColor,
            chevron: after.color, anim: before.animationName };
        }""")
        self.assertTrue(sel['on'], sel)
        self.assertEqual(sel['border'], '2px', sel)
        self.assertNotEqual(sel['bg'], 'rgb(237, 234, 226)', sel)  # selected lineage fills with --hue
        self.assertEqual(sel['chevron'], 'rgb(255, 255, 255)', sel)
        self.assertEqual(sel['anim'], 'ring-breathe', sel)
        lum = lambda c: sum(w * (v / 3294.6 if v <= 10 else ((v / 255 + .055) / 1.055) ** 2.4)
                            for w, v in zip((.2126, .7152, .0722), map(float, re.findall(r'[\d.]+', c)[:3])))
        ratio = lambda a, b: (max(lum(a), lum(b)) + .05) / (min(lum(a), lum(b)) + .05)
        self.assertGreaterEqual(ratio(sel['chevron'], sel['bg']), 4.5, sel)
        self.assertEqual(row('할 것').locator(':scope > .arrow').evaluate("a => getComputedStyle(a, '::before').backgroundColor"), 'rgb(237, 234, 226)')
        page.emulate_media(reduced_motion='reduce')
        self.assertEqual(row('하는 것').locator(':scope > .arrow').evaluate("a => getComputedStyle(a, '::before').animationName"), 'none')
        self.assertEqual(page.evaluate("document.getAnimations().filter(a => a.animationName === 'ring-breathe').length"), 0)
        self.assertEqual(errors, [])
        page.context.close()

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
            self.assertEqual(child.locator('.delivery').count(), 0)
            self.assertIn('서버에 저장됨', child.locator('.unread-count').get_attribute('aria-label'))
            self.assertEqual(child.locator('.walk-ring[data-walk=doing]').count(), 1)
            self.assertEqual(child.locator('.walk-ring').evaluate('(e) => getComputedStyle(e).animationName'), 'none')
            self.assertEqual(row('부모').locator('.num.kids').get_attribute('aria-label'), '하위 갈래 2개')
            self.assertEqual(row('손자').locator('.num.kids').count(), 0)
            page.context.close()

    def test_ack_and_assistant_read_and_zero_unread(self):
        page, errors, row = self.open_at(1280, '#chat/H-1')
        page.locator('.composer textarea').fill('합성 사용자 메시지')
        page.get_by_role('button', name='보내기').press('Enter')
        root = row('elm')
        root.locator('.delivery.ack').wait_for()
        self.assertEqual(root.locator('.unread-count').count(), 0)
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
        page.get_by_role('button', name='보내기').press('Enter')
        page.wait_for_function("() => document.querySelector('.branch-row.root .delivery.sending')")
        self.assertEqual(len(held), 1)
        held.pop().fulfill(status=409, content_type='application/json', body='{"message":"보내지 못했어요"}')
        row('elm').locator('.delivery.failed').wait_for()
        self.assertEqual(row('elm').locator('.delivery.failed').get_attribute('aria-label'), '메시지 전송 실패')
        page.unroute('**/api/say/H-1')
        page.route('**/api/say/H-1', lambda route: route.abort('failed'))
        page.get_by_role('button', name='보내기').press('Enter')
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

    def test_zero_unread_chip_has_a_neutral_visible_fill(self):
        for width in (390, 1280):
            page, errors, row = self.open_at(width)
            page.evaluate("""() => { const c = state.chats.find(c => c.id === 'H-1');
              c.unread = 0; deliveryLocal.delete(c.id); listed = ''; draw(true); }""")
            zero = row('elm').locator('.unread-count')
            got = zero.evaluate("""e => {
              const p = document.createElement('i'); document.body.append(p);
              const token = k => { p.style.color = 'var(' + k + ')'; return getComputedStyle(p).color; };
              const out = {fill: getComputedStyle(e).backgroundColor, ink: getComputedStyle(e).color,
                neutral: token('--line'), backdrops: [token('--soft'), token('--bg'), token('--surface'), 'rgb(240, 236, 227)'],
                positive: token('--new-bg'), positiveInk: token('--new-ink'), height: e.getBoundingClientRect().height};
              p.remove(); return out;
            }""")
            lum = lambda c: sum(w * (v / 3294.6 if v <= 10 else ((v / 255 + .055) / 1.055) ** 2.4)
                                for w, v in zip((.2126, .7152, .0722), map(float, re.findall(r'[\d.]+', c)[:3])))
            ratio = lambda a, b: (max(lum(a), lum(b)) + .05) / (min(lum(a), lum(b)) + .05)
            self.assertEqual(got['fill'], got['neutral'])
            for behind in got['backdrops']:
                with self.subTest(width=width, behind=behind):
                    self.assertGreaterEqual(ratio(got['fill'], behind), 1.08, got)
            self.assertGreaterEqual(ratio(got['ink'], got['fill']), 4.5, got)
            page.evaluate("""() => { state.chats.find(c => c.id === 'H-1').unread = 1;
              listed = ''; draw(true); }""")
            one = row('elm').locator('.unread-count.has-unread')
            self.assertEqual(one.inner_text(), '1')
            self.assertEqual(one.evaluate("""e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color, e.getBoundingClientRect().height]"""),
                             [got['positive'], got['positiveInk'], got['height']])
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
LARGE = """([shape, size, kept]) => {
  tree.kept = Boolean(kept);
  const base = state.chats.find((c) => c.base);
  let reads = 0;
  const made = [base];
  for (let i = 0; i < size; i++) {
    const last = i === size - 1, parent = shape === "wide" || !i ? base.id : made[i].id;
    const c = { id: `H-${1000 + i}`, who: base.who, base: false, title: `합성 ${i}`, archived: shape === "wide" ? i % 2 === 0 : !last, turns: 0, unread: last ? 2 : 0, active: 0, moved_at: base.moved_at, last_word: null };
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
        # A chain is all on it because its end is in use (and, folded, has something unread), but the ones put away are counted only when asked for.
        for shape, size, off, rows in (("deep", 400, 1, 401), ("folded", 400, 1, 401), ("wide", 3000, 1500, 1501)):
            for kept, total, shown in ((False, off, rows), (True, size, size + 1)):
                with self.subTest(shape=shape, size=size, kept=kept):
                    got = page.evaluate(LARGE, [shape, size, kept])
                    self.assertEqual((got["rows"], got["total"]), (shown, f"하위 갈래 {total}개"))
                    self.assertLessEqual(got["reads"], 8 * size, got)
        self.assertEqual(errors, [])
        page.context.close()

    def test_those_put_away_are_counted_only_while_they_are_asked_to_be_seen(self):
        ids = self.grow("보관만", ("지난 일", "보관만"), "섞임", ("살아 있음", "섞임"), ("지난 갈래", "섞임"), ("그 아래 활성", "지난 갈래"))
        for chat in ids.values():
            self.c.seen(chat, 1 << 40)
        for name in ("지난 일", "지난 갈래"):
            self.c.change("user", ids[name], archived=True, anyway=True)
        for width in (390, 1280):
            with self.subTest(width=width):
                page, errors, row = self.open_at(width)

                def counts(name):
                    badge = row(name).locator(".num.kids")
                    return [(badge.inner_text(), badge.get_attribute("aria-label"))] if badge.count() else []

                def both(mixed, only):
                    self.assertEqual((counts("섞임"), counts("보관만")), (mixed, only))
                    fold = row("섞임").locator(".arrow")
                    fold.click()
                    self.assertEqual((fold.get_attribute("aria-expanded"), counts("섞임")), ("false", mixed))
                    fold.click()
                    self.assertEqual((fold.get_attribute("aria-expanded"), counts("섞임")), ("true", mixed))

                both([("2", "하위 갈래 2개")], [])  # the one in use, and the one in use below a branch put away
                page.locator(".keep input:visible").click()
                row("지난 일").wait_for()
                both([("3", "하위 갈래 3개")], [("1", "하위 갈래 1개")])
                page.locator(".keep input:visible").click()
                row("지난 일").wait_for(state="detached")
                both([("2", "하위 갈래 2개")], [])
                self.assertEqual(errors, [])
                page.context.close()


@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class DeliveryOutcome(SidebarBase):
    """What this page sent keeps its own mark until its own outcome is known, whatever else comes into the conversation."""

    def compose(self, width=1280):
        page, errors, row = self.open_at(width, '#chat/H-1')
        crashed = []
        page.on('pageerror', lambda e: crashed.append(str(e)))
        return page, errors, row('elm')

    def send(self, page, text):
        page.locator('.composer textarea').fill(text)
        page.get_by_role('button', name='보내기').press('Enter')

    def leave(self, page):
        page.evaluate("location.hash = '#chats'")  # so what comes in stays unread
        page.locator('.composer').wait_for(state='detached')

    def comes_in(self, page, question=False):
        self.told = getattr(self, 'told', 0) + 1  # other words each time: the same ones are taken for a repeat
        self.c.contact('elm', 'question' if question else 'notice', f'합성 {self.told}', f'합성 내용 {self.told}', '', chat='H-1')
        self.again(page)

    def marks(self, root):
        return (root.locator('.delivery').evaluate_all('(all) => all.map((e) => e.classList[1])'),
                root.locator('[data-slot=message] [role=img]').get_attribute('aria-label'), root.locator('.action-mark').count())

    def mine(self):
        return [m['text'] for m in self.c.show('H-1')['messages'] if m['from'] == 'user']

    def test_a_refused_or_lost_sending_stays_beside_what_came_in_and_waits(self):
        for status, end in (('failed', lambda r: r.fulfill(status=409, content_type='application/json', body='{"message":"보내지 못했어요"}')),
                            ('unknown', lambda r: r.abort('failed'))):
            with self.subTest(status=status):
                self.c.seen('H-1', 1 << 40)
                page, errors, root = self.compose()
                held = []
                page.route('**/api/say/H-1', held.append)
                self.send(page, f'합성 {status}')
                root.locator('.delivery.sending').wait_for()
                self.leave(page)
                self.comes_in(page, question=True)
                self.assertEqual(self.marks(root), (['sending'], '메시지 전송 중, 새 메시지 1', 1))
                self.assertEqual(root.locator('.delivery.has-unread').count(), 1)
                end(held[0])
                root.locator(f'.delivery.{status}').wait_for()
                self.comes_in(page)
                self.assertIn('새 메시지 2', self.marks(root)[1])
                self.assertEqual((self.marks(root)[0], self.marks(root)[2]), ([status], 1))
                self.assertEqual(root.locator('.delivery.has-unread').count(), 1)
                self.assertEqual(errors, [])
                page.context.close()

    def test_newer_words_of_the_users_own_do_away_with_a_refused_one(self):
        page, errors, root = self.compose()
        page.route('**/api/say/H-1', lambda r: r.fulfill(status=409, content_type='application/json', body='{"message":"x"}'))
        self.send(page, '거절될 말')
        root.locator('.delivery.failed').wait_for()
        self.c.say('H-1', '다른 기기에서 한 말')
        self.again(page)
        root.locator('.delivery.ack').wait_for()
        self.assertEqual(errors, [])

    def test_a_saved_sending_whose_answer_was_lost_is_settled_by_asking(self):
        def lose(route):
            route.fetch()  # the server saves it
            route.abort('failed')

        page, errors, root = self.compose()
        page.route('**/api/sent/*', lambda r: r.abort('failed'))
        page.route('**/api/say/H-1', lose)
        self.send(page, '응답이 끊긴 말')
        root.locator('.delivery.unknown').wait_for()
        # A repeat that is refused does not tell what became of the first one.
        page.unroute('**/api/say/H-1')
        page.route('**/api/say/H-1', lambda r: r.fulfill(status=409, content_type='application/json', body='{"message":"x"}'))
        with page.expect_response('**/api/say/H-1'):
            page.get_by_role('button', name='보내기').press('Enter')
        page.wait_for_timeout(300)
        self.assertEqual(self.marks(root)[0], ['unknown'])
        # The same words again, let through: saved once, and the server's answer is taken.
        page.unroute('**/api/say/H-1')
        page.get_by_role('button', name='보내기').press('Enter')
        root.locator('.delivery.ack').wait_for()
        self.assertEqual(self.mine(), ['응답이 끊긴 말'])
        self.c.read('H-1', me='elm')
        self.again(page)
        root.locator('.delivery.read').wait_for()
        self.assertEqual(errors, [])

    def test_a_late_confirmation_of_an_older_attempt_leaves_the_newer_outcome(self):
        def lose(route):
            route.fetch()
            route.abort('failed')

        page, errors, root = self.compose()
        page.route('**/api/sent/*', lambda r: r.abort('failed'))
        page.route('**/api/say/H-1', lose)
        self.send(page, '먼저 한 말')
        root.locator('.delivery.unknown').wait_for()
        page.unroute('**/api/say/H-1')
        page.route('**/api/say/H-1', lambda r: r.fulfill(status=409, content_type='application/json', body='{"message":"x"}'))
        self.send(page, '나중에 한 다른 말')
        root.locator('.delivery.failed').wait_for()
        page.unroute('**/api/sent/*')
        with page.expect_response('**/api/sent/*'):
            page.evaluate('refresh(true)')
        page.get_by_text('보낸 말이 저장된 것을 확인했어요.').wait_for()
        self.again(page)
        # The newer one was refused; the older one, now known to be saved, is the last word the server has.
        self.assertEqual(self.marks(root)[0], ['failed'])
        self.assertEqual(page.locator('.composer textarea').input_value(), '나중에 한 다른 말')
        self.assertEqual(errors, [])


class DeliveryOutcomeInWebKit(DeliveryOutcome):
    engine = 'webkit'
