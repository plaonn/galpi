"""Exercise the history endpoint with synthetic records and real HTTP."""
import threading
from unittest import mock
import httpx

from look_back import lookup
from test_wait import Waiting


class HistoryWeb(Waiting):
    def test_web_turn_is_bounded_and_released(self):
        entered, release = threading.Event(), threading.Event()
        result = []
        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test timed out')
            return lookup(*args, **kwargs)
        def first():
            result.append(self.get(f'/api/look_back/{self.h}'))
        with mock.patch('web.look_back.lookup', delayed):
            t = threading.Thread(target=first)
            t.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(httpx.get(self.url + f'/api/look_back/{self.h}').status_code, 401)
                busy = self.get(f'/api/look_back/{self.h}')
                self.assertEqual((busy.status_code, busy.headers['retry-after']), (503, '1'))
            finally:
                release.set()
                t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(result[0].status_code, 200)
            self.assertEqual(self.get(f'/api/look_back/{self.h}').status_code, 200)

    def test_show_and_lookup_use_the_same_projection(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        show = self.get(f'/api/chats/{self.h}').json()['context']
        history = self.get(f'/api/look_back/{self.h}').json()
        self.assertEqual(show['counts'], history['settled'])
        self.assertEqual(show['recent'], history['items'][:3])
