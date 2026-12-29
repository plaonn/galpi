"""A screen hears that something was written and then asks as it always has. Everything here is made up.

N1 to N13 in the names are the scenarios agreed for this; what has no number guards something beside them."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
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

    def test_n9_a_question_is_held_until_something_is_written_and_tells_only_the_version(self):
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

    def test_reading_writes_nothing_and_every_answer_of_records_carries_its_mark(self):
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

    def test_n8_what_is_committed_between_the_mark_and_the_answer_is_asked_for_again(self):
        made = self.c.state
        for name in ("before the records are read", "after they are read"):
            with self.subTest(name):
                def overtaken():
                    if name.startswith("before"):
                        self.c.say(self.h, name)
                        return made()
                    out = made()
                    self.c.say(self.h, name)
                    return out

                with mock.patch.object(self.c, "state", overtaken):
                    mark = self.get("/api/state").headers["x-mark"]
                self.assertNotEqual(mark, self.s.changes.version())  # the mark is from before the write
                self.assertNotEqual(Question(self.url, mark, self.cookie).read(self).json()["v"], mark)  # so it is told at once
                self.assertEqual(self.c.show(self.h)["messages"][-1]["text"], name)

    def test_n6_no_session_no_news_and_the_session_is_checked_again_at_the_answer(self):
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

    def test_a_question_hung_up_on_is_let_go_and_only_so_many_wait(self):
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

    def test_n12_no_write_falls_between_comparing_and_waiting_in_two_hundred(self):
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

    def test_the_reads_of_many_screens_go_one_at_a_time_and_a_write_goes_beside_them(self):
        ordered, on, most, inside, go = self.c._ordered_chats, [], [], threading.Event(), threading.Event()

        def slow(db):
            on.append(1)
            most.append(len(on))
            inside.set()
            go.wait(10)
            on.pop()
            return ordered(db)

        with mock.patch.object(self.c, "_ordered_chats", slow), ThreadPoolExecutor(8) as pool:
            asked = [pool.submit(self.get, "/api/state") for _ in range(6)]
            self.assertTrue(inside.wait(5))
            began = time.monotonic()
            said = self.post(f"/api/say/{self.h}", {"text": "그동안"})
            took = time.monotonic() - began
            go.set()
            answers = [a.result() for a in asked]
        self.assertEqual(said.status_code, 200)
        self.assertLess(took, 2)
        self.assertEqual([a.status_code for a in answers], [200] * 6)
        self.assertEqual(max(most), 1)

    def test_who_gets_no_turn_is_told_when_to_ask_again_and_the_next_is_served(self):
        self.web.turns.patience = 0.05
        ordered, inside, go = self.c._ordered_chats, threading.Event(), threading.Event()

        def slow(db):
            inside.set()
            go.wait(10)
            return ordered(db)

        with mock.patch.object(self.c, "_ordered_chats", slow), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.get, "/api/state")
            self.assertTrue(inside.wait(5))
            late = self.get(f"/api/chats/{self.h}")
            self.assertEqual((late.status_code, late.headers["retry-after"]), (503, "5"))
            self.assertNotIn("x-mark", late.headers)
            self.assertEqual(httpx.get(self.url + "/api/state").status_code, 401)  # whoever is not logged in is not even in the line
            go.set()
            self.assertEqual(first.result().status_code, 200)
        self.assertEqual(self.get("/api/chats/H-999").status_code, 404)
        self.assertEqual(self.get(f"/api/chats/{self.h}").status_code, 200)
        self.assertEqual((self.web.turns.running, self.web.turns.line), (0, {}))

    def test_a_session_that_ends_while_it_waits_is_told_nothing(self):
        ordered, inside, go = self.c._ordered_chats, threading.Event(), threading.Event()

        def slow(db):
            inside.set()
            go.wait(10)
            return ordered(db)

        with mock.patch.object(self.c, "_ordered_chats", slow), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.get, "/api/state")
            self.assertTrue(inside.wait(5))
            second = pool.submit(self.get, f"/api/chats/{self.h}")
            eventually(self, 1, lambda: len(self.web.turns.line))
            self.ahead = 400 * 86400
            go.set()
            self.assertEqual(first.result().status_code, 200)
            self.assertEqual(second.result().status_code, 401)

    def test_one_list_is_made_for_all_who_ask_while_it_is_still_so(self):
        made, state = [], self.c.state
        counted = mock.patch.object(self.c, "state", lambda: made.append(1) or state())
        self.s.clock = lambda: self.now  # it stands still
        with counted, ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(lambda _: self.get("/api/state"), range(8)))
            self.assertEqual({a.status_code for a in answers}, {200})
            self.assertEqual(len({a.headers["etag"] for a in answers} | {a.headers["x-mark"] for a in answers}), 2)
            self.assertEqual(len(made), 1)

            self.c.say(self.h, "새로 쓴 말")  # written: the very next one has it
            after = self.get("/api/state")
            self.assertEqual((len(made), after.headers["x-mark"]), (2, self.s.changes.version()))
            self.assertNotEqual(after.headers["etag"], answers[0].headers["etag"])
            self.assertEqual(next(c for c in after.json()["chats"] if c["id"] == self.h)["last"]["text"], "새로 쓴 말")
            self.assertEqual(self.get("/api/state", **{"If-None-Match": after.headers["etag"]}).status_code, 304)
            self.assertEqual(len(made), 2)

            self.assertEqual(httpx.get(self.url + "/api/state").status_code, 401)  # let in first, whatever is kept
            self.names = {*self.names, "fern"}
            self.assertIn("fern", self.get("/api/state").json()["assistants"])
            self.names = self.names - {"fern"}
            self.assertNotIn("fern", self.get("/api/state").json()["assistants"])
            made.clear()
            self.assertEqual((self.get("/api/state").status_code, len(made)), (200, 0))
            self.now += 60  # another minute, and later still what is late
            self.assertNotEqual(self.get("/api/state").json()["now"], after.json()["now"])
            self.assertEqual(len(made), 1)
            self.ahead = 400 * 86400
            self.assertEqual(self.get("/api/state").status_code, 401)

    def test_a_list_read_while_something_was_written_is_not_kept(self):
        self.s.clock = lambda: self.now
        ordered = self.c._ordered_chats

        def overtaken(db):
            out = ordered(db)
            with mock.patch.object(self.c, "_ordered_chats", ordered):
                self.c.say(self.h, "읽는 사이에 쓴 말")
            return out

        with mock.patch.object(self.c, "_ordered_chats", overtaken):
            old = self.get("/api/state")
        self.assertNotEqual(old.headers["x-mark"], self.s.changes.version())
        self.assertEqual(next(c for c in self.get("/api/state").json()["chats"] if c["id"] == self.h)["last"]["text"], "읽는 사이에 쓴 말")

    def test_n5_a_version_from_before_a_restart_is_answered_at_once(self):
        self.c.say(self.h, "안녕")
        old = self.s.changes.version()
        self.s.changes = self.web.changes = Changes()
        self.addCleanup(self.s.changes.close)
        answer = Question(self.url, old, self.cookie).read(self)
        self.assertEqual(answer.status_code, 200)
        self.assertNotEqual(answer.json()["v"].split(".")[0], old.split(".")[0])

    def test_n5_once_stopping_nobody_is_kept_waiting(self):
        q = self.held()
        self.s.changes.close()
        self.assertEqual(q.read(self).status_code, 503)
        self.assertEqual(Question(self.url, self.s.changes.version(), self.cookie).read(self).status_code, 503)


def installed(test):
    """A data directory as the command line wants it, and a port to serve it on."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    data = Path(folder.name) / "data"
    data.mkdir(mode=0o700)
    write_private(data / "tokens", f"elm:{hashlib.sha256(TOKEN.encode()).hexdigest()}\n")
    write_private(data / "web-password", hash_password(PASSWORD))
    return data, free_port()


def started(test, data, port):
    """server.py as it is installed, once it answers."""
    log = open(data.parent / "log", "a+")
    test.addCleanup(log.close)
    process = subprocess.Popen([sys.executable, HERE / "server.py", "--data", data, "serve", "--host-name", "127.0.0.1", "--port", str(port)],
                               stdout=log, stderr=log)
    test.addCleanup(process.wait)
    test.addCleanup(process.kill)
    deadline = time.monotonic() + 20
    while True:
        try:
            httpx.get(f"http://127.0.0.1:{port}/login")
            return process
        except httpx.TransportError:
            if process.poll() is not None or time.monotonic() > deadline:
                log.seek(0)
                test.fail(log.read())
            time.sleep(0.05)


async def as_elm(url, *calls):
    """What the assistant does through its tools, one call after another."""
    async with streamablehttp_client(url + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            return [await session.call_tool(name, given) for name, given in calls]


def news(chat, text):
    return "contact_user", {"about": text, "text": text, "chat": chat, "kind": "notice"}


class Process(unittest.TestCase):
    """The server as it is installed: started by its command line, told to stop by a signal."""

    def setUp(self):
        data, self.port = installed(self)
        self.url = f"http://127.0.0.1:{self.port}"
        self.process = started(self, data, self.port)
        login = httpx.post(self.url + "/login", data={"password": PASSWORD})
        self.cookie = login.headers["set-cookie"].split(";")[0]
        everything = lambda: httpx.get(self.url + "/api/state", headers={"Cookie": self.cookie})
        everything()  # the first one makes the base conversations, after taking its mark
        state = everything()
        self.mark, self.chat = state.headers["x-mark"], state.json()["chats"][0]["id"]

    def test_what_an_assistant_writes_through_its_tools_wakes_the_screen(self):
        q = Question(self.url, self.mark, self.cookie)
        asyncio.run(as_elm(self.url, ("inbox", {})))  # reading first: it writes nothing
        self.assertTrue(q.thread.is_alive())
        out, = asyncio.run(as_elm(self.url, news(self.chat, "합성 소식")))
        self.assertFalse(out.isError, out.content)
        self.assertNotEqual(q.read(self).json()["v"], self.mark)

    def stop(self):
        began = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        return began

    def test_n5_told_to_stop_it_lets_waiting_screens_go_and_stops(self):
        held = [Question(self.url, self.mark, self.cookie) for _ in range(3)]
        time.sleep(0.5)
        self.assertTrue(all(q.thread.is_alive() for q in held))
        began = self.stop()
        self.process.wait(10)
        took = time.monotonic() - began
        self.assertEqual({q.read(self).status_code for q in held}, {503})
        self.assertLessEqual(took, 3)
        print(f"\n  SIGTERM with 3 waiting -> stopped in {took:.2f} s", file=sys.stderr)

    def test_n5_an_upload_under_way_is_finished_before_it_stops(self):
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
# when each message first stood on the screen, by the clock of the computer
CAME = """() => { window.came = {}; new MutationObserver(() => { for (const b of document.querySelectorAll('.messages li.message .bubble'))
  if (!(b.textContent in came)) came[b.textContent] = Date.now(); }).observe(document.querySelector('main'), { childList: true, subtree: true }); }"""


def failing(tries, status):
    def answer(route):
        tries.append(time.monotonic())
        route.fulfill(status=status, body="no")

    return answer


def tell_through(url, *calls):
    """as_elm from a test that drives a browser, which keeps an event loop of its own running."""
    out = []
    thread = threading.Thread(target=lambda: out.extend(asyncio.run(as_elm(url, *calls))))
    thread.start()
    thread.join(30)
    return out


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class Screen(test_ui.Page):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.s.changes.close)
        self.c.state()

    def engines(self):
        yield "chrome", self.browser
        other = self.play.webkit.launch()
        self.addCleanup(other.close)
        yield "webkit", other

    def tell(self, text, chat="H-1"):
        """The assistant says something of its own."""
        return self.s._run(lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm',?,?)", (int(chat[2:]), text, now)).lastrowid)

    def read_marks(self):
        """What the user has seen, and how far the assistant has read."""
        with closing(self.s._connect()) as db:
            return [tuple(r) for r in db.execute("SELECT id, read FROM chats ORDER BY id")], [tuple(r) for r in db.execute("SELECT * FROM reads")]

    def open(self, where="#chat/H-1", browser=None, script=None, context=None):
        context = context or (browser or self.browser).new_context(viewport={"width": 1440, "height": 850})
        page = context.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.add_init_script(script or "")
        page.goto(self.url + where)
        return page

    def watch(self, page):
        """(when, what) of every call the page makes from now on."""
        calls = []
        page.on("request", lambda r: calls.append((time.monotonic(), r.url.split("/api/", 1)[1])) if "/api/" in r.url else None)
        return calls

    @staticmethod
    def states(calls):
        return [at for at, what in calls if what == "state"]

    def listening(self, page, n=1):
        """The page is heard to hold its question."""
        page.wait_for_timeout(100)
        for _ in range(200):
            if len(self.s.changes.waiting) == n and page.evaluate("hearing && asking === 0"):
                return
            page.wait_for_timeout(50)
        self.fail(f"not waiting: {len(self.s.changes.waiting)}")

    def shown(self, page, text):
        return page.locator(".messages li.message .bubble", has_text=test_ui.re.compile(f"^{test_ui.re.escape(text)}$"))

    def box(self, page):
        return page.locator(".composer textarea")

    def came(self, page, text):
        self.shown(page, text).wait_for()
        return page.evaluate("(t) => came[t]", text)

    def test_n1_a_screen_with_nothing_new_asks_once_in_twenty_four_seconds(self):
        branch = self.below("H-1", "한가한 갈래")
        self.c.say("H-1", "답을 기다리는 말")  # asked for every 3 s before
        pages = []
        for chat in ("H-1", branch):
            context = self.browser.new_context(viewport={"width": 1440, "height": 850})
            calls = []
            context.on("request", lambda r, calls=calls: calls.append(r.url) if r.url.endswith("/api/state") else None)
            page = self.open(f"#chat/{chat}", context=context)
            self.box(page).wait_for()
            pages.append((page, calls))
        self.assertTrue(pages[0][0].evaluate("waitingHere()"))
        pages[0][0].wait_for_timeout(24_000)
        self.assertEqual([len(calls) for _, calls in pages], [1, 1])  # the one that drew it

    def test_n2_a_reply_is_on_the_screen_soon_after_it_is_committed(self):
        made, extra = self.web.app, [0]

        async def slow(scope, receive, send):
            async def late(message):
                if message["type"] == "http.response.start" and scope["path"].startswith("/api/"):
                    await asyncio.sleep(extra[0])
                await send(message)

            await made(scope, receive, late)

        self.web.app = slow
        for name, browser in self.engines():
            for extra[0] in (0, 0.08):
                with self.subTest(name, extra=extra[0]):
                    chat = self.below("H-1", f"{name} {extra[0]}")
                    for n in range(10):
                        self.c.say(chat, f"물음 {n}")
                    asked = [m["id"] for m in self.c.show(chat)["messages"] if m.get("waiting")]
                    page = self.open(f"#chat/{chat}", browser=browser)
                    self.box(page).wait_for()
                    page.evaluate(CAME)
                    took = []
                    for n in range(10):
                        self.listening(page)
                        page.wait_for_timeout(1100)
                        began = time.time() * 1000
                        self.c.reply("elm", chat, [asked[n]], f"답 {n}", "answered")
                        took.append(self.came(page, f"답 {n}") - began)
                    median = sorted(took)[5]
                    print(f"\n  {name}, {extra[0] * 1000:.0f} ms added to each answer: reply -> screen median {median:.0f} ms, worst {max(took):.0f} ms "
                          f"(target median {200 if not extra[0] else 400} ms)", file=sys.stderr)
                    self.assertLess(median, 1500)  # asking in rounds of 3 s cannot do this; the target itself is reported, not enforced
                    page.context.close()
                    eventually(self, 0, lambda: len(self.s.changes.waiting))

    def test_n3_n10_a_hidden_screen_asks_nothing_and_marks_nothing_until_it_is_looked_at(self):
        self.c.say("H-1", "비서가 아직 안 읽은 말")
        for name, browser in self.engines():
            with self.subTest(name):
                page = self.open(browser=browser, script=VISIBILITY)
                self.box(page).wait_for()
                self.listening(page)
                page.evaluate("look('hidden')")
                eventually(self, 0, lambda: len(self.s.changes.waiting))
                calls, marks = self.watch(page), self.read_marks()
                self.tell(f"안 볼 때 온 말 {name}")
                page.wait_for_timeout(3000)
                self.assertEqual((calls, len(self.s.changes.waiting), self.shown(page, f"안 볼 때 온 말 {name}").count(), self.read_marks()), ([], 0, 0, marks))
                page.evaluate(CAME)
                began = time.time() * 1000
                page.evaluate("look('visible')")
                print(f"\n  {name}: looked at again -> on the screen {self.came(page, f'안 볼 때 온 말 {name}') - began:.0f} ms", file=sys.stderr)
                self.until(False, lambda: self.read_marks()[0] == marks[0])  # seen now, by the user
                self.assertEqual(self.read_marks()[1], marks[1])  # and no screen reads for the assistant
                self.listening(page)
                page.context.close()
                eventually(self, 0, lambda: len(self.s.changes.waiting))

    def test_n4_what_is_sent_in_one_tab_is_seen_in_the_other(self):
        first = self.open()
        self.box(first).wait_for()
        second = self.open(context=first.context)
        self.box(second).wait_for()
        second.evaluate(CAME)
        took = []
        for n in range(5):
            self.listening(second, 2)
            second.wait_for_timeout(1100)
            self.box(first).fill(f"이쪽에서 보낸 말 {n}")
            began = time.time() * 1000
            first.locator(".composer [type=submit]").click()
            took.append(self.came(second, f"이쪽에서 보낸 말 {n}") - began)
        print(f"\n  sent in one tab -> seen in the other: median {sorted(took)[2]:.0f} ms, worst {max(took):.0f} ms (target 1000 ms)", file=sys.stderr)
        self.assertLess(sorted(took)[2], 1500)

    def test_n5_after_the_server_is_stopped_and_started_the_screen_recovers(self):
        data, port = installed(self)
        url, server = f"http://127.0.0.1:{port}", started(self, data, port)
        context = self.browser.new_context(viewport={"width": 1440, "height": 850})
        page = context.new_page()
        page.set_default_timeout(30_000)
        page.goto(url + "/login")
        page.locator("input[name=password]").fill(PASSWORD)
        page.locator("input[name=password]").press("Enter")
        page.locator("#chats, main .chats").first.wait_for(state="attached")
        page.goto(url + "/#chat/H-1")
        self.box(page).wait_for()
        page.evaluate(CAME)
        stops, recoveries = [], []
        for n in range(3):
            tell_through(url, news("H-1", f"끄기 전 {n}"))  # a question that was held has been answered: hearing again
            self.shown(page, f"끄기 전 {n}").wait_for()
            for _ in range(600):
                if page.evaluate("hearing && asking === 0"):
                    break
                page.wait_for_timeout(100)
            self.assertTrue(page.evaluate("hearing"))
            page.wait_for_timeout(1500)
            began = time.monotonic()
            server.send_signal(signal.SIGTERM)
            server.wait(10)
            stops.append(time.monotonic() - began)
            server = started(self, data, port)
            up = time.time() * 1000
            tell_through(url, news("H-1", f"다시 켠 뒤 {n}"))
            recoveries.append((self.came(page, f"다시 켠 뒤 {n}") - up) / 1000)
        print(f"\n  stopped in {', '.join(f'{t:.2f}' for t in stops)} s; started -> on the screen again {', '.join(f'{t:.1f}' for t in recoveries)} s (target 5 s)", file=sys.stderr)
        self.assertLessEqual(max(stops), 3)
        self.assertLess(max(recoveries), 15)  # the target is reported: the wait before trying again is drawn by lot

    def test_n6_when_the_session_ends_while_waiting_the_login_is_shown(self):
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        self.web._logged_in = lambda request: False
        self.tell("로그인이 끝난 뒤의 말")  # nothing else asks for half a minute: it is the wait that is told so
        page.wait_for_url(test_ui.re.compile(r"/login$"), timeout=3000)
        page.locator("input[name=password]").wait_for()

    def test_n7_four_writes_a_second_for_two_minutes(self):
        quiet, busy = self.below("H-1", "한가한 갈래"), self.below("H-1", "바쁜 갈래")
        self.c.say("H-1", "답해 줘")
        screens = []
        for chat, n in (("H-1", 1), (quiet, 2)):
            page = self.open(f"#chat/{chat}")
            self.box(page).wait_for()
            self.listening(page, n)
            screens.append((page, self.watch(page)))
        self.assertTrue(screens[0][0].evaluate("waitingHere()"))
        start = time.monotonic()
        for n in range(480):
            self.tell(f"흐름 {n}", busy)
            screens[0][0].wait_for_timeout(max(0, (start + (n + 1) * 0.25 - time.monotonic()) * 1000))
        for chat, (page, _) in zip(("H-1", quiet), screens):
            self.tell("마지막 말", chat)
            self.shown(page, "마지막 말").wait_for(timeout=15_000)
        for name, fast, each, (_, calls) in (("waiting for a reply", 10, 3, screens[0]), ("nothing awaited", 3, 10, screens[1])):
            times = [t - start for t in self.states(calls)]
            minutes = [sum(1 for t in times if a <= t < a + 60) for a in (0, 60)]
            gaps = [b - a for a, b in zip(times, times[1:])]
            print(f"\n  4 writes/s for 2 min, {name}: everything asked for {minutes[0]} and {minutes[1]} times a minute", file=sys.stderr)
            self.assertTrue(all(0.8 <= g < each for g in gaps[:fast - 1]), gaps[:fast])  # so many at once, a second apart
            self.assertGreaterEqual(min(gaps[fast - 1:]), each - 0.5)  # after those at once, no more often than this
            self.assertLessEqual(sum(minutes) / 2, 25)
            self.assertLessEqual(minutes[1], 25)
            self.assertLessEqual(minutes[0], fast + 60 // each)  # waiting: 10 at once and then 20 a minute is more than 25 in the first

    def test_n11_when_only_the_wait_fails_the_screen_asks_as_before(self):
        for status, awaited, each, watched in ((404, False, 10, 23), (502, True, 3, 11)):
            with self.subTest(status):
                if awaited:
                    self.c.say("H-1", "답해 줘")
                context = self.browser.new_context()
                tries = []
                context.route("**/api/wait*", failing(tries, status))
                page = self.open(context=context)
                self.box(page).wait_for()
                calls = self.watch(page)
                page.wait_for_timeout(500)
                self.tell(f"묻지 못해도 {status}")
                page.wait_for_timeout(watched * 1000)
                times = self.states(calls)
                gaps = [b - a for a, b in zip(times, times[1:])]
                self.assertEqual((self.shown(page, f"묻지 못해도 {status}").count(), page.evaluate("hearing")), (1, False))
                self.assertTrue(len(gaps) and all(each - 0.6 <= g <= each + 1.5 for g in gaps), gaps)
                self.assertLessEqual(len(tries), 6)  # spaced further and further apart
                context.unroute("**/api/wait*")
                began = time.monotonic()
                for _ in range(700):
                    if page.evaluate("hearing"):
                        break
                    page.wait_for_timeout(100)
                self.assertTrue(page.evaluate("hearing"))
                print(f"\n  {status}: asked every {', '.join(f'{g:.1f}' for g in gaps)} s, {len(tries)} tries; waiting again {time.monotonic() - began:.0f} s after the way is back", file=sys.stderr)
                context.close()

    def test_n12_two_hundred_uneven_writes_arrive_whole_and_in_order(self):
        other, dice = self.below("H-1", "다른 갈래"), random.Random(12)
        self.tell("처음")
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        here, there = [], []
        for n in range(200):
            chat = dice.choice(("H-1", other))
            self.tell(f"갱신 {n:03}", chat)
            if chat == "H-1":
                here.append(f"갱신 {n:03}")
            else:
                there.append(f"갱신 {n:03}")
            page.wait_for_timeout(dice.choice((0, 0, 5, 20, 80)))
        self.shown(page, here[-1]).wait_for(timeout=25_000)
        unread = next(c["unread"] for c in self.c.state()["chats"] if c["id"] == other)
        self.assertEqual(unread, len(there))
        for _ in range(250):  # the other conversation's count in the list comes to what the records say
            if page.evaluate("(id) => chat(id).unread", other) == unread:
                break
            page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("(id) => chat(id).unread", other), unread)
        self.assertEqual(page.locator(f'#chats .chat-row[href="#chat/{other}"] [data-slot=message] .unread-count.has-unread').get_attribute("aria-label"), f"새 메시지 {unread}")
        texts = page.locator(".messages li.message .bubble").all_inner_texts()
        self.assertEqual([t for t in texts if t.startswith("갱신")], here)
        self.assertEqual(len(here) + len(there), 200)
        page.goto(self.url + f"#chat/{other}")
        self.shown(page, there[-1]).wait_for(timeout=25_000)
        texts = page.locator(".messages li.message .bubble").all_inner_texts()
        self.assertEqual([t for t in texts if t.startswith("갱신")], there)

    # how often a slow server is asked. The page's clock is moved by hand; what it asks is counted where it leaves the page

    def timed(self, *, hears=True):
        self.branch = self.below("H-1", "딴 갈래")
        self.c.say("H-1", "답을 기다리는 말")  # asked for every 3 s while nothing can be heard
        context = self.browser.new_context(viewport={"width": 1440, "height": 850})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(15000)
        page.clock.install()
        if not hears:
            page.route("**/api/wait*", lambda r: r.fulfill(status=404))
        page.goto(self.url + "#chat/H-1")
        self.box(page).wait_for()
        page.clock.run_for(1500)
        self.until(True, lambda: page.evaluate("asking === 0"))
        held, gone = [], []
        page.on("requestfailed", lambda r: gone.append(r.url) if r.url.endswith("/api/state") else None)
        page.route("**/api/state", held.append)
        return page, held, gone

    def asked(self, page, held, n):
        self.until(n, lambda: (page.wait_for_timeout(20), len(held))[1])

    def test_an_answer_on_its_way_is_not_asked_for_again_and_is_given_up_after_a_minute(self):
        page, held, gone = self.timed(hears=False)
        page.clock.run_for(4000)
        self.asked(page, held, 1)
        for _ in range(11):
            page.clock.run_for(5000)
        page.wait_for_timeout(200)
        self.assertEqual((len(held), gone), (1, []))  # three by now before this
        page.clock.run_for(6000)
        self.asked(page, held, 2)
        self.until(1, lambda: (page.wait_for_timeout(20), len(gone))[1])  # the first is taken back: never two on their way
        held[-1].continue_()
        self.until(0, lambda: page.evaluate("asking"))
        self.assertEqual(self.shown(page, "답을 기다리는 말").count(), 1)

    def test_after_a_slow_answer_the_screen_rests_three_times_as_long_but_not_from_the_user(self):
        page, held, _ = self.timed(hears=False)
        page.clock.run_for(4000)
        self.asked(page, held, 1)
        page.clock.run_for(4000)
        held[0].continue_()
        self.until(0, lambda: page.evaluate("asking"))
        page.clock.run_for(10_000)
        page.wait_for_timeout(200)
        self.assertEqual(len(held), 1)  # it would be 3 s
        page.evaluate("(id) => { location.hash = `#chat/${id}`; }", self.branch)  # what the user opens is asked for at once
        self.asked(page, held, 2)
        held[1].continue_()
        self.until(0, lambda: page.evaluate("asking"))
        page.clock.run_for(11_000)
        self.asked(page, held, 3)

    def test_a_server_that_asks_to_be_left_alone_is_and_what_is_shown_stays(self):
        page, held, _ = self.timed(hears=False)
        page.clock.run_for(4000)
        self.asked(page, held, 1)
        held[0].fulfill(status=503, headers={"Retry-After": "30"}, json={"message": "밀려 있습니다."})
        self.until(True, lambda: page.evaluate("document.body.classList.contains('offline')"))
        self.assertEqual(self.shown(page, "답을 기다리는 말").count(), 1)
        page.clock.run_for(28_000)
        page.wait_for_timeout(200)
        self.assertEqual(len(held), 1)
        page.clock.run_for(3000)
        self.asked(page, held, 2)
        held[1].continue_()
        self.until(False, lambda: page.evaluate("document.body.classList.contains('offline')"))

    def test_when_one_half_of_an_answer_fails_the_other_is_not_left_running(self):
        page, held, _ = self.timed(hears=False)
        details, gone = [], []
        page.on("requestfailed", lambda r: gone.append(r.url) if "/api/chats/" in r.url else None)
        page.route("**/api/chats/*", details.append)
        page.clock.run_for(4000)
        self.asked(page, held, 1)
        self.asked(page, details, 1)
        held[0].fulfill(status=503, headers={"Retry-After": "5"}, json={"message": "밀려 있습니다."})
        self.until(1, lambda: (page.wait_for_timeout(20), len(gone))[1])
        self.until(0, lambda: page.evaluate("asking"))
        self.assertEqual(self.shown(page, "답을 기다리는 말").count(), 1)
        page.clock.run_for(6000)
        self.asked(page, details, 2)

    def test_news_waits_for_the_rest_and_is_not_lost(self):
        page, held, _ = self.timed()
        self.until(True, lambda: (page.clock.run_for(500), page.evaluate("hearing"))[1])
        self.tell("느린 때 온 말")
        self.until(1, lambda: (page.clock.run_for(500), len(held))[1])
        page.clock.run_for(5000)
        held[0].continue_()
        self.until(0, lambda: page.evaluate("asking"))
        self.tell("쉬는 동안 온 말")
        page.clock.run_for(10_000)
        page.wait_for_timeout(200)
        self.assertEqual(len(held), 1)
        page.clock.run_for(8000)
        self.asked(page, held, 2)
        held[1].continue_()
        self.shown(page, "쉬는 동안 온 말").wait_for()

    def test_a_server_that_gives_no_mark_is_never_waited_on(self):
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
    def test_what_is_being_written_stays_while_news_is_drawn(self):
        page = self.open()
        self.box(page).wait_for()
        self.listening(page)
        page.evaluate("""() => { const b = document.querySelector('.composer textarea'); window.mine = b; b.focus();
          b.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
          b.value = '쓰던 말 하'; b.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, inputType: 'insertCompositionText' })); }""")
        calls = self.watch(page)
        self.tell("쓰는 사이에 온 말")
        self.until(True, lambda: (page.wait_for_timeout(50), bool(self.states(calls)))[1])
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
