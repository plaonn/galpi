"""Synthetic regression coverage for diagnostic provenance."""
from contextlib import closing
import ast
import inspect
import unittest
from pathlib import Path
from store import Refused
from test_chat import ChatCase


class SourceBoundary(unittest.TestCase):
    def test_message_projection_always_receives_database(self):
        tree = ast.parse(Path(inspect.getfile(__import__('chat'))).read_text())
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == '_message']
        self.assertTrue(calls)
        self.assertTrue(all(len(node.args) >= 2 or any(k.arg == 'db' for k in node.keywords) for node in calls))

    def test_retired_warning_classifiers_have_no_runtime_definitions(self):
        tree = ast.parse(Path(inspect.getfile(__import__('chat'))).read_text())
        definitions = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertFalse(definitions & {'promises', 'owed', '_promised', 'child_delivery', 'puts_away',
                                        '_legacy_proof', '_put_away', '_child_result'})

class DiagnosticProvenance(ChatCase):
    def answer(self, text, **options):
        h, mid = self.say('상태를 알려줘')
        out = self.c.reply('elm', h, [mid], text, 'answered', **options)
        return h, self.c.show(h)['messages'][-1]['id'], out

    def test_old_and_typed_none_never_infer_from_text(self):
        texts = ('앞으로 운영 원칙을 지키겠습니다.', '확인했고 결과를 알려드렸습니다.',
                 '다른 작업 뒤에 알려드릴게요.', '내일 보내드릴게요.')
        for text in texts:
            for options in ({}, {'nothing_left': True}, {'contract': {'v': 1, 'responsibility': 'none'}}):
                with self.subTest(text=text, options=options):
                    _, _, out = self.answer(text, **options)
                    self.assertNotIn('flagged', out)
                    self.assertNotIn('hint', out)
        self.assertEqual(self.c.warnings('elm')['total'], 0)
        self.assertNotIn('words', self.kinds('stalled'))
        out = self.c.contact('elm', 'notice', '소식', '내일 보내드릴게요.')
        self.assertNotIn('flagged', out)

    def test_legacy_read_is_nonmutating_and_user_can_restore(self):
        h, mid, _ = self.answer('내일 보내드릴게요.')
        with closing(self.s._connect()) as db:
            db.execute('UPDATE messages SET loose=1 WHERE id=?', (mid,))
            db.commit()
        before = self.rows()
        self.assertEqual(self.c.warnings('elm')['total'], 0)
        self.assertNotIn('words', self.kinds('stalled'))
        m = next(m for m in self.c.show(h)['messages'] if m['id'] == mid)
        self.assertTrue(m['legacy_warning'])
        self.assertNotIn('loose', m)
        with self.assertRaises(Refused):
            self.c.read(h, me='lark')
        self.assertEqual(self.c.warnings('lark')['total'], 0)
        self.assertEqual(before, self.rows())
        self.c.flag(mid)
        self.assertEqual(self.c.warnings('elm')['total'], 1)
        self.assertEqual(self.c.warnings('elm')['warnings'][0]['sounds_like'], [])
        self.assertIn('words', self.kinds('stalled'))
        with self.assertRaises(Refused):
            self.c.settle_warning('elm', mid, self.c.warnings('elm')['warnings'][0]['seen'], 'not_a_promise', '설명')
        with self.assertRaises(Refused):
            self.c.settle_warning('lark', mid, self.c.warnings('elm')['warnings'][0]['seen'], 'done', '설명')
        self.assertEqual(self.c.warnings('lark')['total'], 0)

    def test_legacy_declared_audit_and_duplicate_restore_are_preserved(self):
        h, mid, _ = self.answer('원래 남긴 문장')
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (mid,))
            db.execute("INSERT INTO loose_log(message,actor,how,reason,at) VALUES(?,'elm','declared','기존 감사',?)", (mid, self.now))
            db.commit()
        before = self.rows()
        with self.assertRaises(Refused):
            self.c.settle_warning('elm', mid, 0, 'not_a_promise', '정리')
        self.assertEqual(before, self.rows())
        self.c.flag(mid)
        once = self.rows()
        self.c.flag(mid)
        self.assertEqual(once, self.rows())
        with self.assertRaises(Refused):
            self.c.settle_warning('elm', mid, self.c.warnings('elm')['warnings'][0]['seen'], 'not_a_promise', '정리')
        self.assertEqual(once, self.rows())
        self.assertEqual(next(m for m in self.c.show(h)['messages'] if m['id'] == mid)['text'], '원래 남긴 문장')
        with closing(self.s._connect()) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT how,reason FROM loose_log WHERE message=? ORDER BY id", (mid,))], [('declared', '기존 감사'), ('again', '')])

    def test_explicit_none_and_legacy_task_link_stay_distinct(self):
        _, _, out = self.answer('약속처럼 들려도 계약 없음', contract={'v': 1, 'responsibility': 'none'})
        self.assertNotIn('flagged', out)
        task = self.take()['id']
        h, user = self.say('작업 관련 메시지')
        self.c.reply('elm', h, [user], '연결된 답', 'answered', task=task)
        h, user = self.say('같은 작업의 명시 계약')
        self.c.reply('elm', h, [user], '명시적으로 연결된 답', 'answered', task=task,
                     contract={'v': 1, 'responsibility': 'held', 'turn': 1})
        with closing(self.s._connect()) as db:
            for text in ('연결된 답', '명시적으로 연결된 답'):
                self.assertEqual(db.execute("SELECT task FROM messages WHERE text=?", (text,)).fetchone()[0], int(task[2:]))
        self.assertEqual(self.c.warnings('elm')['total'], 0)

    def test_explicit_warning_and_real_late_task(self):
        _, mid, out = self.answer('완료.', contract={'v': 1, 'responsibility': 'deliver'})
        self.assertEqual(out['flagged']['message'], mid)
        self.assertEqual(self.c.warnings('elm')['total'], 1)
        self.assertEqual(self.c.warnings('elm')['warnings'][0]['sounds_like'], [])
        self.assertIn('words', self.kinds('stalled'))
        task = self.take(hours=1)['id']
        self.now += 2 * 3600
        self.assertIn('task', self.kinds('stalled'))
        self.assertEqual(self.s.get(task)['state'], 'open')

    def test_restored_warning_requires_owned_live_task_and_audits_retry(self):
        h, mid, _ = self.answer('임의의 문구')
        with closing(self.s._connect()) as db:
            db.execute('UPDATE messages SET loose=1 WHERE id=?', (mid,))
            db.commit()
        self.c.flag(mid)
        mine = self.take()['id']
        other = self.take(who='lark')['id']
        seen = self.c.warnings('elm')['warnings'][0]['seen']
        before = self.rows()
        with self.assertRaises(Refused):
            self.c.settle_warning('elm', mid, seen, 'tracked', '확인', work=other)
        self.assertEqual(before, self.rows())
        result = self.c.settle_warning('elm', mid, seen, 'tracked', '확인', work=mine)
        self.assertTrue(result['changed'])
        self.assertFalse(self.c.settle_warning('elm', mid, seen, 'tracked', '확인', work=mine)['changed'])
        view = next(m for m in self.c.show(h)['messages'] if m['id'] == mid)
        self.assertEqual(view['settled']['ref'], mine)
        self.assertEqual(view['text'], '임의의 문구')
        self.assertEqual(self.s.get(mine)['state'], 'open')

from test_ui import Page

class DiagnosticScreen(Page):
    def test_legacy_restore_and_explicit_count_in_both_engines(self):
        self.c.say('H-1', '상태 확인')
        mid = self.c.read('H-1')['waiting'][-1]['id']
        self.c.reply('elm', 'H-1', [mid], '앞으로 알려드릴게요.', 'answered')
        legacy = self.c.show('H-1')['messages'][-1]['id']
        with closing(self.s._connect()) as db:
            db.execute('UPDATE messages SET loose=1 WHERE id=?', (legacy,))
            db.commit()
        self.c.say('H-1', '전달')
        mid = self.c.read('H-1')['waiting'][-1]['id']
        self.c.reply('elm', 'H-1', [mid], '결과', 'answered', contract={'v': 1, 'responsibility': 'deliver'})
        for engine in ('chromium', 'webkit'):
            with self.subTest(engine=engine):
                browser = getattr(self.play, engine).launch()
                try:
                    page = browser.new_page(viewport={'width': 390, 'height': 800})
                    page.goto(self.url)
                    page.locator('.diag-count').first.wait_for()
                    self.assertEqual(page.locator('.diag-count').first.inner_text(), '1')
                    page.goto(self.url + '#chat/H-1')
                    marker = page.locator('.message', has_text='앞으로 알려드릴게요.').locator('details')
                    marker.locator('summary').click()
                    marker.get_by_role('button', name='아직 할 일이에요').click()
                    self.until(2, lambda: self.c.warnings('elm')['total'])
                    page.goto(self.url)
                    self.assertEqual(page.locator('.diag-count').first.inner_text(), '2')
                    break  # restoration is a single user action; WebKit is checked separately below
                finally:
                    browser.close()
        browser = self.play.webkit.launch()
        try:
            page = browser.new_page(viewport={'width': 390, 'height': 800})
            page.goto(self.url)
            page.locator('.diag-count').first.wait_for()
            self.assertEqual(page.locator('.diag-count').first.inner_text(), '2')
        finally:
            browser.close()

import test_contracts

class ReportProvenance(ChatCase):
    plan = test_contracts.Contract.plan
    report = test_contracts.Contract.report
    def seeded_legacy(self):
        h, user = self.say('예전 요청')
        self.c.reply('elm', h, [user], '나중에 알려드릴게요.', 'answered')
        mid = self.c.show(h)['messages'][-1]['id']
        with closing(self.s._connect()) as db:
            db.execute('UPDATE messages SET loose=1 WHERE id=?', (mid,))
            trigger = db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name='review_epoch' AND sql LIKE '%BEFORE UPDATE%'").fetchone()
            db.execute('DROP TRIGGER "' + trigger['name'] + '"')
            db.execute('UPDATE review_epoch SET through_message=?', (mid,))
            db.execute(trigger['sql'])
            db.commit()
        return mid

    def test_hidden_pre_epoch_row_does_not_block_report(self):
        mid = self.seeded_legacy()
        task, result = self.plan()
        before = self.rows()
        self.assertEqual(self.c.warnings('elm')['total'], 0)
        self.assertEqual(before, self.rows())
        self.report(task, result)
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute('SELECT loose FROM messages WHERE id=?', (mid,)).fetchone()[0], 1)

    def test_user_restored_pre_epoch_row_blocks_report(self):
        mid = self.seeded_legacy()
        self.c.flag(mid)
        task, result = self.plan()
        before = self.rows()
        with self.assertRaises(Refused):
            self.report(task, result)
        self.assertEqual(before, self.rows())
        self.assertEqual(self.c.warnings('elm')['total'], 1)

    def test_typed_warning_blocks_report(self):
        h, mid = self.say('경고')
        self.c.reply('elm', h, [mid], '전달', 'answered', contract={'v': 1, 'responsibility': 'deliver'})
        task, result = self.plan()
        before = self.rows()
        with self.assertRaises(Refused):
            self.report(task, result)
        self.assertEqual(before, self.rows())

    def test_legacy_row_does_not_block_archiving(self):
        h = self.c.open('elm', '합성 갈래')['id']
        _, mid = self.say('확인', chat=h)
        self.c.reply('elm', h, [mid], '곧 보낼게요.', 'answered')
        ident = self.c.show(h)['messages'][-1]['id']
        with closing(self.s._connect()) as db:
            db.execute('UPDATE messages SET loose=1 WHERE id=?', (ident,))
            db.commit()
        archive = self.c.mine('elm')['chats'][-1]['archive']
        self.assertFalse(archive['ok'])
        self.assertEqual([b['why'] for b in archive['blockers']], ['갈래 보관과 완료는 사용자만 할 수 있습니다.'])
        with self.assertRaises(Refused):
            self.c.change('elm', h, archived=True)
        self.c.change('user', h, archived=True, anyway=True)
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute('SELECT loose FROM messages WHERE id=?', (ident,)).fetchone()[0], 1)
