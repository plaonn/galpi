"""Synthetic projection checks; no external state."""
from contextlib import closing

from look_back import settled
from test_chat import ChatCase


class Settled(ChatCase):
    def project(self):
        with closing(self.s._connect()) as db:
            return settled(db, int(self.home['elm'].split('-')[1]))

    def test_selected_decision_only_and_later_title(self):
        task = self.take()['id']
        self.c.propose('elm', task, '형식', ['A', 'B'], '', '합성 이유')
        self.c.decide('D-1', 'A')
        self.c.propose('elm', task, '형식', ['A', 'B'], '', '합성 이유')
        self.c.decide('D-2', 'B')
        self.c.propose('elm', task, '다른 제목', ['A', 'B'], '', '합성 이유')
        counts, rows = self.project()
        self.assertEqual(counts['decisions'], 2)
        by_id = {item['id']: item for _, _, item in rows}
        self.assertEqual(by_id['D-1']['value'], 'A')
        self.assertEqual(by_id['D-1']['same_title_later'], 'D-2')
        self.assertEqual(by_id['D-1']['source'], '사용자가 선택')
        self.assertNotIn('D-3', by_id)

    def test_read_only_projection(self):
        self.take()
        before = self.rows()
        self.project()
        self.assertEqual(self.rows(), before)
