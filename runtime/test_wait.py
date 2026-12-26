"""A screen hears that something was written and then asks as it always has. Everything here is made up."""

import asyncio
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
import uvicorn

from admin import hash_password, write_private
from changes import Changes
from test_cards import CardCase
import test_ui
from web import COOKIE, Web

HERE = Path(__file__).resolve().parent
PASSWORD, TOKEN = "made-up words for this test", "made-up-token-of-elm-for-this-test-only"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def eventually(test, want, get, seconds=5):
    deadline = time.monotonic() + seconds
    while get() != want and time.monotonic() < deadline:
        time.sleep(0.02)
    test.assertEqual(get(), want)


class Question:
    """One GET /api/wait, asked from a thread so that the test goes on while it is held."""

    def __init__(self, url, v, cookie):
        self.answer, self.took, began = None, None, time.monotonic()

        def ask():
            self.answer = httpx.get(url + "/api/wait", params={"v": v}, headers={"Cookie": cookie}, timeout=30)
            self.took = time.monotonic() - began

        self.thread = threading.Thread(target=ask, daemon=True)
        self.thread.start()

    def read(self, test, seconds=5):
        self.thread.join(seconds)
        test.assertFalse(self.thread.is_alive(), "still held")
        return self.answer


class Waiting(CardCase):
    def setUp(self):
        super().setUp()
        self.password = self.path.parent / "web-password"
        write_private(self.password, hash_password(PASSWORD))
        self.ahead = 0  # the web's clock runs ahead by this
        self.web = Web(self.s, self.password, chats=self.c, clock=lambda: time.time() + self.ahead)
        server = uvicorn.Server(uvicorn.Config(self.web, port=0, log_level="error"))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        self.addCleanup(self.s.changes.close)
        while not server.started:
            time.sleep(0.02)
        self.url = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]
        login = httpx.post(self.url + "/login", data={"password": PASSWORD})
        self.cookie = login.headers["set-cookie"].split(";")[0]

    def get(self, path, **headers):
        return httpx.get(self.url + path, headers={"Cookie": self.cookie, **headers})

    def post(self, path, body):
        return httpx.post(self.url + path, json=body, headers={"Cookie": self.cookie, "Origin": self.url})

    def held(self, v=None, count=1):
        q = Question(self.url, v or self.s.changes.version(), self.cookie)
        eventually(self, count, lambda: len(self.s.changes.waiting))
        return q

    def state_of_records(self):
        with closing(self.s._connect()) as db:
            return [tuple(r) for r in db.execute("SELECT id, read FROM chats ORDER BY id")], [tuple(r) for r in db.execute("SELECT * FROM reads")]

    def test_n1_a_question_is_held_until_something_is_written_and_tells_only_the_version(self):
        for name, write in (("directly, as the assistant's tools do", lambda: self.c.say(self.h, "하나")),
                            ("from a screen", lambda: self.post(f"/api/say/{self.h}", {"text": "둘"}))):
            with self.subTest(name):
                q = self.held()
                time.sleep(0.3)
                self.assertTrue(q.thread.is_alive())
                before = self.s.changes.version()
                write()
                answer = q.read(self)
                self.assertEqual((answer.status_code, answer.json(), answer.headers["cache-control"]), (200, {"v": self.s.changes.version()}, "no-store"))
                self.assertNotEqual(answer.json()["v"], before)
        marks = self.state_of_records()
        self.web.patience = 0.2
        current = self.s.changes.version()
        self.assertEqual(Question(self.url, current, self.cookie).read(self).json(), {"v": current})  # and after its time, unchanged
        self.assertEqual((self.state_of_records(), self.s.changes.version()), (marks, current))  # nothing is read or received by waiting

    def test_n2_reading_writes_nothing_and_every_answer_of_records_carries_its_mark(self):
        self.c.say(self.h, "해 줘")
        task = self.s.create_task("elm", "일", "목적", "끝", "elm", next_check=datetime.fromtimestamp(self.now + 3600, timezone.utc))["task"]["id"]
        self.c.state()
        first = self.s.changes.version()
        for path in ("/api/state", f"/api/chats/{self.h}", f"/api/tasks/{task}"):
            with self.subTest(path):
                answer = self.get(path)
                again = self.get(path, **{"If-None-Match": answer.headers["etag"]})
                self.assertEqual((again.status_code, answer.headers["x-mark"], again.headers["x-mark"]), (304, first, first))
        self.c.read(self.h, me="elm")
        once = self.s.changes.version()
        self.c.read(self.h, me="elm")
        self.c.task(task)
        self.assertEqual(self.s.changes.version(), once)

        self.c.reply("elm", self.h, [self.c.show(self.h)["messages"][0]["id"]], "네", "answered")
        top = self.c.show(self.h)["messages"][-1]["id"]
        before = self.s.changes.version()
        seen = self.post(f"/api/seen/{self.h}", {"upto": top})
        self.assertEqual(seen.headers["x-moved"], f"{before}>{self.s.changes.version()}")
        again = self.post(f"/api/seen/{self.h}", {"upto": top})
        self.assertNotIn("x-moved", again.headers)
        self.assertEqual(self.s.changes.version(), seen.headers["x-moved"].split(">")[1])

    def test_n2_what_is_written_while_an_answer_is_made_is_asked_for_again_and_not_taken_for_seen(self):
        made = self.c.state

        def overtaken():
            out = made()
            self.c.say(self.h, "읽는 사이에 온 말")
            return out

        with mock.patch.object(self.c, "state", overtaken):
            mark = self.get("/api/state").headers["x-mark"]
        answer = Question(self.url, mark, self.cookie).read(self)  # at once
        self.assertNotEqual(answer.json()["v"], mark)

    def test_n3_no_session_no_news_and_the_session_is_checked_again_at_the_answer(self):
        self.assertEqual(httpx.get(self.url + "/api/wait").status_code, 401)
        for name, end in (("it ran out while waiting", lambda: setattr(self, "ahead", 31 * 86400)),
                          ("the password was changed while waiting", lambda: write_private(self.password, hash_password("other made-up words")))):
            with self.subTest(name):
                self.ahead = 0
                q = self.held()
                end()
                self.c.say(self.h, name)
                answer = q.read(self)
                self.assertEqual((answer.status_code, list(answer.json())), (401, ["message"]))

    def test_n4_a_question_hung_up_on_is_let_go_and_only_so_many_wait(self):
        self.s.changes.limit = 2
        first = self.held(count=1)
        raw = socket.create_connection(("127.0.0.1", int(self.url.rsplit(":", 1)[1])))
        self.addCleanup(raw.close)
        raw.sendall(f"GET /api/wait?v={self.s.changes.version()} HTTP/1.1\r\nHost: x\r\nCookie: {self.cookie}\r\n\r\n".encode())
        eventually(self, 2, lambda: len(self.s.changes.waiting))
        refused = Question(self.url, self.s.changes.version(), self.cookie).read(self)
        self.assertEqual((refused.status_code, refused.headers["retry-after"]), (503, "10"))
        began = time.monotonic()
        raw.close()
        eventually(self, 1, lambda: len(self.s.changes.waiting))
        print(f"\n  hung up -> let go: {(time.monotonic() - began) * 1000:.0f} ms", file=sys.stderr)
        second = self.held(count=2)
        self.c.say(self.h, "소식")
        self.assertEqual({q.read(self).status_code for q in (first, second)}, {200})
        self.assertEqual(len(self.s.changes.waiting), 0)

    def test_n5_no_write_falls_between_comparing_and_waiting_in_two_hundred(self):
        last, stop = f"{self.s.changes.start}.{self.s.changes.count + 200}", time.monotonic() + 20

        def follow(out):
            v = self.s.changes.version()
            out.append(v)
            with httpx.Client(headers={"Cookie": self.cookie}, timeout=30) as client:
                while v != last and time.monotonic() < stop:
                    v = client.get(self.url + "/api/wait", params={"v": v}).json()["v"]
                    out.append(v)

        seen = [[] for _ in range(8)]
        followers = [threading.Thread(target=follow, args=(out,), daemon=True) for out in seen]
        for f in followers:
            f.start()
        eventually(self, True, lambda: all(seen))
        began = time.monotonic()
        for n in range(200):
            self.c.say(self.h, f"말 {n}")
        for f in followers:
            f.join(10)  # a lost wake would hold one for 25 s
        self.assertEqual([out[-1] for out in seen], [last] * 8)
        counts = [int(v.split(".")[1]) for v in seen[0]]
        self.assertEqual(counts, sorted(counts))
        print(f"\n  200 writes followed by 8 askers in {time.monotonic() - began:.2f} s, {sum(map(len, seen)) - 8} answers", file=sys.stderr)

    def test_n6_a_version_from_before_a_restart_is_answered_at_once(self):
        self.c.say(self.h, "안녕")
        old = self.s.changes.version()
        self.s.changes = self.web.changes = Changes()
        self.addCleanup(self.s.changes.close)
        answer = Question(self.url, old, self.cookie).read(self)
        self.assertEqual(answer.status_code, 200)
        self.assertNotEqual(answer.json()["v"].split(".")[0], old.split(".")[0])

    def test_n7_once_stopping_nobody_is_kept_waiting(self):
        q = self.held()
        self.s.changes.close()
        self.assertEqual(q.read(self).status_code, 503)
        self.assertEqual(Question(self.url, self.s.changes.version(), self.cookie).read(self).status_code, 503)


class Process(unittest.TestCase):
    """The server as it is installed: started by its command line, told to stop by a signal."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name) / "data"
        self.data.mkdir(mode=0o700)
        write_private(self.data / "tokens", f"elm:{hashlib.sha256(TOKEN.encode()).hexdigest()}\n")
        write_private(self.data / "web-password", hash_password(PASSWORD))
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        log = open(Path(folder.name) / "log", "w+")
        self.addCleanup(log.close)
        self.process = subprocess.Popen([sys.executable, HERE / "server.py", "--data", self.data, "serve", "--host-name", "127.0.0.1", "--port", str(self.port)],
                                        stdout=log, stderr=log)
        self.addCleanup(self.process.wait)
        self.addCleanup(self.process.kill)
        deadline = time.monotonic() + 20
        while True:
            try:
                login = httpx.post(self.url + "/login", data={"password": PASSWORD})
                break
            except httpx.TransportError:
                if self.process.poll() is not None or time.monotonic() > deadline:
                    log.seek(0)
                    self.fail(log.read())
                time.sleep(0.05)
        self.cookie = login.headers["set-cookie"].split(";")[0]
        everything = lambda: httpx.get(self.url + "/api/state", headers={"Cookie": self.cookie})
        everything()  # the first one makes the base conversations, after taking its mark
        state = everything()
        self.mark, self.chat = state.headers["x-mark"], state.json()["chats"][0]["id"]

    def test_n1_what_an_assistant_writes_through_its_tools_wakes_the_screen(self):
        q = Question(self.url, self.mark, self.cookie)

        async def tell():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    await session.call_tool("inbox", {})  # reading first: it writes nothing
                    held = q.thread.is_alive()
                    out = await session.call_tool("contact_user", {"about": "합성 소식", "text": "합성 소식입니다", "chat": self.chat, "kind": "notice"})
                    return held, out

        held, out = asyncio.run(tell())
        self.assertFalse(out.isError, out.content)
        self.assertTrue(held)
        self.assertNotEqual(q.read(self).json()["v"], self.mark)

    def stop(self):
        began = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        return began

    def test_n7_told_to_stop_it_lets_waiting_screens_go_and_stops(self):
        held = [Question(self.url, self.mark, self.cookie) for _ in range(3)]
        time.sleep(0.5)
        self.assertTrue(all(q.thread.is_alive() for q in held))
        began = self.stop()
        self.process.wait(10)
        took = time.monotonic() - began
        self.assertEqual({q.read(self).status_code for q in held}, {503})
        self.assertLessEqual(took, 3)
        print(f"\n  SIGTERM with 3 waiting -> stopped in {took:.2f} s", file=sys.stderr)

    def test_n7_an_upload_under_way_is_finished_before_it_stops(self):
        q = Question(self.url, self.mark, self.cookie)
        body = b"made up " * 1000
        with socket.create_connection(("127.0.0.1", self.port), timeout=20) as s:
            s.sendall((f"POST /api/upload/{self.chat} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: {self.url}\r\nCookie: {self.cookie}\r\n"
                       f"Content-Type: application/octet-stream\r\nX-File-Name: made-up.txt\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body[:100])
            time.sleep(0.5)
            began = self.stop()
            time.sleep(3.5)  # longer than the waits are given to end: no time limit cuts the upload off
            self.assertIsNone(self.process.poll())
            s.sendall(body[100:])
            answer = b""
            while chunk := s.recv(65536):
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 200"), answer[:200])
        self.assertEqual(json.loads(answer.split(b"\r\n\r\n", 1)[1])["size"], len(body))
        self.process.wait(10)
        q.read(self)
        print(f"\n  SIGTERM during an upload sent 3.5 s later -> stopped after {time.monotonic() - began:.2f} s", file=sys.stderr)


# the page is told it is hidden, or shown again, as a browser would tell it
VISIBILITY = """let shownNow = "visible"; Object.defineProperty(Document.prototype, "visibilityState", { get: () => shownNow });
window.look = (to) => { shownNow = to; document.dispatchEvent(new Event("visibilitychange")); };"""


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class Screen(test_ui.Page):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.s.changes.close)
        self.c.state()
        self.asked = []  # when the server was asked for everything
        made = self.c.state
        self.c.state = lambda: (self.asked.append(time.monotonic()), made())[1]

    def engines(self):
        yield "chrome", self.browser
        other = self.play.webkit.launch()
        self.addCleanup(other.close)
        yield "webkit", other

    def tell(self, text, chat="H-1"):
        """The assistant says something of its own."""
        return self.s._run(lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm',?,?)", (int(chat[2:]), text, now)).lastrowid)

    def open(self, where="#chat/H-1", browser=None, script=None, width=1440, context=None):
        context = context or (browser or self.browser).new_context(viewport={"width": width, "height": 850})
        page = context.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.add_init_script(script or "")
        page.goto(self.url + where)
        return page

    def listening(self, page, n=1):
        """The page is heard to hold its question."""
        page.wait_for_timeout(100)
        for _ in range(200):
            if len(self.s.changes.waiting) == n and page.evaluate("hearing && asking === 0"):
                return
            page.wait_for_timeout(50)
        self.fail(f"not waiting: {len(self.s.changes.waiting)}")

    def shown(self, page, text):
        return page.locator(".messages li.message .bubble", has_text=text)

    def box(self, page):
        return page.locator(".composer textarea")

    def test_n8_what_is_written_appears_without_waiting_for_the_next_round(self):
        for name, browser in self.engines():
            with self.subTest(name):
                page = self.open(browser=browser)
                self.box(page).wait_for()
                self.listening(page)
                took = []
                for n in range(3):
                    began = time.monotonic()
                    self.tell(f"소식 {name} {n}")
                    self.shown(page, f"소식 {name} {n}").wait_for(timeout=8000)
                    took.append(time.monotonic() - began)
                    self.listening(page)
                    page.wait_for_timeout(1100)
                self.assertLess(max(took), 5)  # the round it would otherwise wait for is 10 s
                print(f"\n  {name}: written -> on the screen {', '.join(f'{t * 1000:.0f}' for t in took)} ms", file=sys.stderr)
                page.context.close()
                eventually(self, 0, lambda: len(self.s.changes.waiting))

    def test_n9_a_quiet_screen_asks_for_nothing_while_it_holds_its_question(self):
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        before = len(self.asked)
        page.wait_for_timeout(12_000)
        self.assertEqual((len(self.asked) - before, len(self.s.changes.waiting)), (0, 1))

    def burst(self, page, most, each):
        self.listening(page)
        before, began = len(self.asked), time.monotonic()
        for n in range(200):
            self.tell(f"많은 말 {n:03}")
            page.wait_for_timeout(25)
        self.shown(page, "많은 말 199").wait_for(timeout=25_000)
        took, times = time.monotonic() - began, self.asked[before:]
        self.assertLessEqual(len(times), most + int(took / each) + 1)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertGreaterEqual(min(gaps, default=1), 0.8)
        self.assertEqual(self.shown(page, "많은 말").count(), 200)
        print(f"\n  200 writes over {took:.1f} s -> everything asked for {len(times)} times (most {most} at once, then 1 in {each} s)", file=sys.stderr)

    def test_n10_a_busy_assistant_is_followed_in_few_askings(self):
        self.tell("처음")
        page = self.open()
        self.box(page).wait_for()
        self.burst(page, 3, 10)

    def test_n10_while_an_answer_is_awaited_it_is_followed_more_closely(self):
        self.c.say("H-1", "답해 줘")
        page = self.open()
        self.box(page).wait_for()
        self.assertTrue(page.evaluate("waitingHere()"))
        self.burst(page, 10, 3)

    def test_n11_when_the_question_does_not_get_through_the_screen_asks_as_before(self):
        for status in (404, 502):
            with self.subTest(status):
                context = self.browser.new_context()
                tries = []
                context.route("**/api/wait*", lambda r: (tries.append(time.monotonic()), r.fulfill(status=status, body="no")))
                page = self.open(context=context)
                self.box(page).wait_for()
                page.wait_for_timeout(500)
                began = time.monotonic()
                self.tell(f"묻지 못해도 {status}")
                self.shown(page, f"묻지 못해도 {status}").wait_for(timeout=13_000)
                took = time.monotonic() - began
                self.assertFalse(page.evaluate("hearing"))
                self.assertLessEqual(len(tries), 6)  # spaced further and further apart
                context.unroute("**/api/wait*")
                for _ in range(700):
                    if page.evaluate("hearing"):
                        break
                    page.wait_for_timeout(100)
                self.assertTrue(page.evaluate("hearing"))
                print(f"\n  {status}: shown after {took:.1f} s, {len(tries)} tries meanwhile, heard again after {time.monotonic() - began - took:.1f} s", file=sys.stderr)
                context.close()

    def test_n11_a_server_that_gives_no_mark_is_never_waited_on(self):
        context = self.browser.new_context()
        waits = []

        def before(route):
            response = route.fetch()
            route.fulfill(response=response, headers={k: v for k, v in response.headers.items() if k != "x-mark"})

        context.route("**/api/state", before)
        context.route(test_ui.re.compile(r"/api/chats/"), before)
        context.on("request", lambda r: waits.append(r.url) if "/api/wait" in r.url else None)
        page = self.open(context=context)
        self.box(page).wait_for()
        self.tell("옛 서버의 말")
        self.shown(page, "옛 서버의 말").wait_for(timeout=13_000)
        self.assertEqual(waits, [])
        context.close()

    def test_n12_a_hidden_screen_holds_nothing_and_catches_up_when_it_is_looked_at(self):
        for name, browser in self.engines():
            with self.subTest(name):
                page = self.open(browser=browser, script=VISIBILITY)
                self.box(page).wait_for()
                self.listening(page)
                page.evaluate("look('hidden')")
                eventually(self, 0, lambda: len(self.s.changes.waiting))
                before = len(self.asked)
                self.tell(f"안 볼 때 온 말 {name}")
                page.wait_for_timeout(1500)
                self.assertEqual((len(self.asked) - before, len(self.s.changes.waiting), self.shown(page, f"안 볼 때 온 말 {name}").count()), (0, 0, 0))
                page.evaluate("look('visible')")
                self.shown(page, f"안 볼 때 온 말 {name}").wait_for(timeout=3000)
                self.listening(page)
                self.assertTrue(page.evaluate("hearing"))
                page.context.close()
                eventually(self, 0, lambda: len(self.s.changes.waiting))

    def test_n12_two_tabs_both_hear(self):
        first = self.open()
        self.box(first).wait_for()
        second = self.open(context=first.context)
        self.box(second).wait_for()
        self.listening(second, 2)
        self.tell("두 창에 온 말")
        for page in (first, second):
            self.shown(page, "두 창에 온 말").wait_for(timeout=5000)

    def test_n6_a_screen_goes_on_hearing_after_the_server_started_again(self):
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        old, self.s.changes = self.s.changes, Changes()
        self.web.changes = self.s.changes
        self.addCleanup(self.s.changes.close)
        old.close()
        self.tell("다시 켠 뒤의 말")
        self.shown(page, "다시 켠 뒤의 말").wait_for(timeout=15_000)
        for _ in range(900):
            if page.evaluate("hearing"):
                break
            page.wait_for_timeout(50)
        self.assertTrue(page.evaluate("hearing && shownAt.startsWith(latest.split('.')[0])"))
        self.assertTrue(page.evaluate("shownAt").startswith(self.s.changes.start))

    def test_n10_what_is_being_written_stays_while_news_is_drawn(self):
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        page.evaluate("""() => { const b = document.querySelector('.composer textarea'); window.mine = b; b.focus();
          b.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
          b.value = '쓰던 말 하'; b.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, inputType: 'insertCompositionText' })); }""")
        before = len(self.asked)
        self.tell("쓰는 사이에 온 말")
        eventually_in = lambda: (page.wait_for_timeout(50), len(self.asked) > before)[1]
        self.until(True, eventually_in)
        page.wait_for_timeout(500)
        same = "[window.mine === document.querySelector('.composer textarea'), document.activeElement === window.mine, window.mine.value]"
        self.assertEqual(page.evaluate(same), [True, True, "쓰던 말 하"])
        page.evaluate("window.mine.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }))")
        self.shown(page, "쓰는 사이에 온 말").wait_for()
        self.assertEqual(page.evaluate(same), [True, True, "쓰던 말 하"])

    # N13: a screen gone to while news is being asked for

    def raced(self, *also):
        """also: what else is kept waiting with the question for everything."""
        self.branch = self.below("H-1", "딴 갈래")
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        held, self.sent_for_state, holding = [], [], [True]
        for pattern in ("**/api/state", *also):
            page.route(pattern, lambda r: held.append(r) if holding[0] else r.continue_())
        page.on("request", lambda r: self.sent_for_state.append(r.url) if r.url.endswith("/api/state") else None)

        def arrived():
            for _ in range(200):
                if len(held) > len(also):
                    return
                page.wait_for_timeout(25)
            self.fail("everything was not asked for")

        def release():
            holding[0] = False
            for route in held:
                route.continue_()

        go = lambda: page.evaluate("(h) => { location.hash = h; }", f"#chat/{self.branch}")
        return page, go, arrived, release

    def test_n13_news_first_then_another_screen_asks_for_everything_once(self):
        page, go, arrived, release = self.raced()
        self.tell("갈래의 새 말", self.branch)
        arrived()  # asked because told
        go()
        page.wait_for_timeout(1500)  # the screen gone to has had its turn to ask
        self.assertEqual(len(self.sent_for_state), 1)
        release()
        self.shown(page, "갈래의 새 말").wait_for(timeout=3000)
        page.wait_for_timeout(1500)
        self.assertEqual(len(self.sent_for_state), 1)

    def test_n13_another_screen_first_then_news_asks_for_everything_once(self):
        # both of its questions reach the server after the write: had one been answered before it, asking again would be right
        page, go, arrived, release = self.raced("**/api/chats/*")
        go()
        arrived()
        self.tell("갈래의 새 말", self.branch)
        page.wait_for_timeout(1500)  # told, and it waits for what is on its way
        self.assertEqual(len(self.sent_for_state), 1)
        release()
        self.shown(page, "갈래의 새 말").wait_for(timeout=3000)
        page.wait_for_timeout(1500)
        self.assertEqual(len(self.sent_for_state), 1)

    def test_n13_after_the_user_has_written_an_older_question_is_not_taken(self):
        page, go, arrived, release = self.raced()
        self.tell("들은 말")
        arrived()
        self.box(page).fill("그 뒤에 쓴 말")
        page.locator(".composer [type=submit]").click()
        self.shown(page, "그 뒤에 쓴 말").wait_for()
        self.assertEqual(len(self.sent_for_state), 2)  # asked anew: what was on its way may not know of these words
        release()
        page.wait_for_timeout(500)
        self.assertEqual(self.shown(page, "그 뒤에 쓴 말").count(), 1)


if __name__ == "__main__":
    unittest.main()
