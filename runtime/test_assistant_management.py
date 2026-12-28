from concurrent.futures import ThreadPoolExecutor

from store import Refused
from test_chat import ChatCase


class AssistantManagement(ChatCase):
    def snapshot(self):
        return self.c.state()['assistant_order']

    def test_order_hidden_and_stale_changes(self):
        first = self.snapshot()
        names = first['names']
        self.assertGreaterEqual(len(names), 2)
        self.c.manage_assistant(names[1], first['seen'], 'up')
        self.assertEqual(self.snapshot()['names'][:2], names[1::-1])
        self.refused('바뀌', self.c.manage_assistant, names[0], first['seen'], 'hide')
        seen = self.snapshot()['seen']
        self.c.manage_assistant(names[1], seen, 'hide')
        self.assertIn(names[1], self.c.state()['hidden'])
        self.refused('바뀌', self.c.manage_assistant, names[0], seen, 'down')
        self.c.manage_assistant(names[1], self.snapshot()['seen'], 'down')
        self.c.manage_assistant(names[1], self.snapshot()['seen'], 'show')
        self.assertEqual(self.snapshot()['names'][:2], names[:2])

    def test_parallel_actions_and_reopen(self):
        first = self.snapshot()
        who = first['names'][1]
        def change(action):
            try:
                self.c.manage_assistant(who, first['seen'], action)
                return True
            except Refused:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(change, ['up', 'hide']), [True, False])
        from chat import Chats
        self.assertEqual(Chats(self.s).state()['assistant_order']['names'], self.snapshot()['names'])

    def test_new_and_disconnected_names_keep_slots(self):
        names = self.snapshot()['names']
        self.c.manage_assistant(names[1], self.snapshot()['seen'], 'up')
        self.names.add('zebra')
        self.assertEqual(self.snapshot()['names'], names[1::-1] + names[2:] + ['zebra'])
        self.names.remove(names[1])
        self.assertIn(names[1], self.snapshot()['names'])
        self.names.add(names[1])
        self.assertEqual(self.snapshot()['names'][0], names[1])

    def test_older_database_gets_order_table(self):
        from contextlib import closing
        from chat import Chats
        before = self.snapshot()['names']
        with closing(self.s._connect()) as db:
            db.execute('DROP TABLE assistant_order')
        upgraded = Chats(self.s)
        self.assertEqual(upgraded.state()['assistant_order']['names'], before)
        upgraded.manage_assistant(before[1], upgraded.state()['assistant_order']['seen'], 'up')
        self.assertEqual(upgraded.state()['assistant_order']['names'][:2], before[1::-1])
