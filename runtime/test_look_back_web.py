"""Exercise the history endpoint with synthetic records and real HTTP."""
import asyncio
from contextlib import closing
import contextlib
import threading
import time
from unittest import mock
import httpx
import uvicorn

from admin import hash_password, write_private
from look_back import lookup
from test_cards import CardCase
from web import Web

PASSWORD = 'made-up words for this test'


def eventually(test, want, get, seconds=5):
    deadline = time.monotonic() + seconds
    while get() != want and time.monotonic() < deadline:
        time.sleep(0.02)
    test.assertEqual(get(), want)


class HistoryWeb(CardCase):
    def setUp(self):
        super().setUp()
        self.password = self.path.parent / 'web-password'
        write_private(self.password, hash_password(PASSWORD))
        web = self.web = Web(self.s, self.password, chats=self.c)
        web.turns.patience = 0.1
        server = uvicorn.Server(uvicorn.Config(web, port=0, log_level='error'))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, 'should_exit', True)
        while not server.started:
            time.sleep(0.02)
        self.url = 'http://127.0.0.1:%d' % server.servers[0].sockets[0].getsockname()[1]
        self.cookie = httpx.post(self.url + '/login', data={'password': PASSWORD}).headers['set-cookie'].split(';')[0]

    def get(self, path):
        return httpx.get(self.url + path, headers={'Cookie': self.cookie})

    def stall(self):
        """The next reading stops until `release` is set."""
        entered, release = threading.Event(), threading.Event()

        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test timed out')
            return lookup(*args, **kwargs)
        patched = mock.patch('web.look_back.lookup', delayed)
        patched.start()
        self.addCleanup(patched.stop)
        self.addCleanup(release.set)
        return entered, release

    def test_web_turn_is_bounded_and_released(self):
        entered, release = self.stall()
        result = []

        def first():
            result.append(self.get(f'/api/look_back/{self.h}'))
        t = threading.Thread(target=first)
        t.start()
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(httpx.get(self.url + f'/api/look_back/{self.h}').status_code, 401)
            busy = self.get(f'/api/look_back/{self.h}')
            self.assertEqual((busy.status_code, busy.headers['retry-after']), (503, '5'))
        finally:
            release.set()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(result[0].status_code, 200)
        self.assertEqual(self.get(f'/api/look_back/{self.h}').status_code, 200)

    def test_a_login_check_that_breaks_does_not_keep_the_turn(self):
        check, calls = self.web._logged_in, []

        def broken(request):
            calls.append(1)
            if len(calls) == 2:  # the one made after the turn was taken
                raise OSError('합성 읽기 오류')
            return check(request)
        with mock.patch.object(self.web, '_logged_in', broken):
            self.assertEqual(self.get(f'/api/look_back/{self.h}').status_code, 500)
        self.assertEqual(self.get(f'/api/look_back/{self.h}').status_code, 200)

    def test_one_who_hung_up_keeps_the_turn_until_the_reading_ends(self):
        entered, release = self.stall()
        with self.assertRaises(httpx.ReadTimeout):
            httpx.get(self.url + f'/api/look_back/{self.h}', headers={'Cookie': self.cookie}, timeout=0.3)
        self.assertTrue(entered.is_set())
        self.assertEqual(self.get(f'/api/look_back/{self.h}').status_code, 503)
        release.set()
        eventually(self, 200, lambda: self.get(f'/api/look_back/{self.h}').status_code)

    def test_a_cancelled_request_keeps_the_turn_until_the_reading_ends(self):
        entered, release = self.stall()
        web = Web(self.s, self.password, chats=self.c)  # its own, for the loop below
        web.turns.patience = 0.1
        scope = {'type': 'http', 'method': 'GET', 'scheme': 'http', 'path': f'/api/look_back/{self.h}', 'root_path': '', 'query_string': b'',
                 'headers': [(b'cookie', self.cookie.encode())], 'client': ('127.0.0.1', 1), 'server': ('127.0.0.1', 1), 'http_version': '1.1'}

        async def ask():
            sent = []

            async def receive():
                return {'type': 'http.request', 'body': b'', 'more_body': False}

            async def send(message):
                sent.append(message)
            await web(dict(scope), receive, send)
            return sent[0]['status']

        async def go():
            first = asyncio.create_task(ask())
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            first.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await first
            during = web.turns.running == 1, await ask()
            release.set()
            for _ in range(250):
                if not web.turns.running:
                    break
                await asyncio.sleep(0.02)
            return during, web.turns.running != 0, await ask()

        self.assertEqual(asyncio.run(go()), ((True, 503), False, 200))

    def test_many_screens_and_writes_at_once(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        answers, failed = [], []

        def ask():
            try:
                for _ in range(5):
                    answers.append(self.get(f'/api/look_back/{self.h}'))
            except Exception as error:
                failed.append(error)

        def write():
            try:
                for i in range(20):
                    self.c.say(self.h, f'겹치는 말 {i}', cards=[])
            except Exception as error:
                failed.append(error)
        threads = [threading.Thread(target=ask) for _ in range(8)] + [threading.Thread(target=write)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual((failed, len(answers)), ([], 40))
        self.assertLessEqual({a.status_code for a in answers}, {200, 503})
        self.assertIn(200, {a.status_code for a in answers})
        self.assertTrue(all(a.json()['total'] == 1 for a in answers if a.status_code == 200))
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE text LIKE '겹치는 말 %'").fetchone()[0], 20)

    def test_show_and_lookup_use_the_same_projection(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        self.c.act(self.c.give('elm', '그만둘 일')['task'], 1, 'stop')
        show = self.get(f'/api/chats/{self.h}').json()['context']
        history = self.get(f'/api/look_back/{self.h}').json()
        self.assertEqual(show['counts'], history['settled'])
        self.assertEqual(show['counts'], {'decisions': 1, 'answers': 0, 'ended_tasks': 1})
        chosen = next(x for x in history['items'] if x['id'] == 'D-1')
        self.assertEqual(show['latest'], {key: chosen[key] for key in ('id', 'title', 'value', 'cut')})
        self.assertEqual(self.get(f'/api/look_back/{self.h}?cursor=abc').status_code, 404)
