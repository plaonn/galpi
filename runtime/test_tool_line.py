"""Tools run off the event loop, in a line of their own: one at a time, in the order they came. Everything here is made up.

A tool is held at a gate inside the records, and the test goes on from there. A gate opens by itself in the end, so that a test
that fails is not left hanging."""

import asyncio
from contextlib import closing
import functools
import hashlib
import json
from pathlib import Path
import queue
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.lowlevel.server import request_ctx
from mcp.shared.context import RequestContext
import uvicorn

from admin import hash_password, write_private
from files import registration
import latency
import mcp_contract
import server
from store import Store
from test_server import PASSWORD, TEST_TOKENS, register

HERE = Path(__file__).resolve().parent
PATIENCE = 10  # seconds for what should happen at once
HELD = "held"  # the word that keeps a call at its gate


def until(test, happened, what):
    deadline = time.monotonic() + PATIENCE
    while not happened():
        test.assertLess(time.monotonic(), deadline, what)
        time.sleep(0.01)


class Records:
    """Stands in for one method of the store: notes who is in and in what order, and holds the call that says HELD."""

    def __init__(self, test, *names):
        self.entered, self.released, self.order, self.inside, self.most, self.guard = threading.Event(), threading.Event(), [], 0, 0, threading.Lock()
        for name in names:
            test.enterContext(mock.patch.object(Store, name, self._wrap(name, getattr(Store, name))))

    def _wrap(self, name, real):
        def call(store, *args):
            words = [a for a in args if isinstance(a, str)]
            with self.guard:
                self.inside += 1
                self.most = max(self.most, self.inside)
                self.order.append(next((w for w in words if w.startswith(("held", "next"))), name))
            try:
                if HELD in words:
                    self.entered.set()
                    self.released.wait(PATIENCE * 3)
                return real(store, *args)
            finally:
                with self.guard:
                    self.inside -= 1

        return call


class Served:
    """The service as main() builds it, served in this process so that a test can hold a tool and look at its line."""

    def __init__(self, test, **more):
        temp = tempfile.TemporaryDirectory()
        test.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "data"
        self.data.mkdir(mode=0o700)
        register(self.data, TEST_TOKENS)
        write_private(self.data / "web-password", hash_password(PASSWORD))
        self.started = test.enterContext(mock.patch.object(server.Hooks, "start", autospec=True))  # the bell is left for the test to read
        built, real = [], server.build
        with mock.patch.object(server, "build", lambda *args: built.append(real(*args)) or built[-1]):
            self.app = server.make_app(self.data, ["localhost"], **more)
        self.mcp = built[0]
        self.server = server.Served(uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="critical"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        test.addCleanup(self.stop)
        until(test, lambda: self.server.started, "the server did not start")
        self.url = "http://localhost:%d" % self.server.servers[0].sockets[0].getsockname()[1]

    def stop(self):
        self.server.should_exit = True
        self.thread.join(PATIENCE * 4)

    def waiting(self):
        return self.mcp.line.statistics().tasks_waiting

    def browser(self, test):
        client = httpx.Client(base_url=self.url, timeout=PATIENCE)
        test.addCleanup(client.close)
        cookie = client.post("/login", data={"password": PASSWORD}).headers["set-cookie"].split(";")[0]
        client.headers.update({"Cookie": cookie, "Origin": self.url})
        return client

    def session(self, work, who="elm"):
        async def go():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {TEST_TOKENS[who]}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return await work(session)

        return asyncio.run(go())


def message(name, arguments):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def headers(who):
    return {"Authorization": f"Bearer {TEST_TOKENS[who]}", "Accept": "application/json, text/event-stream"}


class Call:
    """One tool call over HTTP from a thread of its own, so that the test goes on while it is held."""

    def __init__(self, test, served, name, who="elm", **arguments):
        self.test, self.answer = test, None

        def ask():
            self.answer = httpx.post(served.url + "/mcp", headers=headers(who), json=message(name, arguments), timeout=PATIENCE * 4).json()

        self.thread = threading.Thread(target=ask, daemon=True)
        self.thread.start()

    def result(self):
        self.thread.join(PATIENCE)
        self.test.assertFalse(self.thread.is_alive(), "not answered")
        result = self.answer["result"]
        self.test.assertFalse(result.get("isError"), result["content"])
        return json.loads(result["content"][0]["text"])


def memo(title):
    return {"title": title, "body": "made up", "tags": ["x"]}


def titles(data):
    with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
        return [row[0] for row in db.execute("SELECT title FROM memos ORDER BY id")]


class OffTheLoop(unittest.TestCase):
    def test_a_held_tool_holds_up_no_screen_no_wait_and_no_tool_list(self):
        records, served = Records(self, "search"), Served(self)
        client = served.browser(self)
        held = Call(self, served, "search", query=HELD)
        self.addCleanup(records.released.set)
        self.assertTrue(records.entered.wait(PATIENCE))

        self.assertEqual(client.get("/api/state").status_code, 200)
        v, woken = client.get("/api/wait").json()["v"], []
        waiting = threading.Thread(target=lambda: woken.append(client.get("/api/wait", params={"v": v}).json()), daemon=True)
        waiting.start()
        self.assertEqual(client.post("/api/give", json={"who": "elm", "text": "합성 일"}).status_code, 200)
        waiting.join(PATIENCE)
        self.assertNotEqual(woken[0]["v"], v)
        tools = served.session(lambda session: session.list_tools()).tools
        self.assertEqual(len(tools), 45)

        self.assertTrue(held.thread.is_alive())  # all of that happened while the tool was still inside
        records.released.set()
        held.result()

    def test_only_one_tool_runs_at_a_time_and_they_end_in_the_order_they_came(self):
        records, served = Records(self, "search", "save_memo"), Served(self)
        calls = [Call(self, served, "search", query=HELD)]
        self.addCleanup(records.released.set)
        self.assertTrue(records.entered.wait(PATIENCE))
        for n, (name, arguments) in enumerate((("save_memo", memo("next 1")), ("search", {"query": "next 2"}), ("save_memo", memo("next 3")),
                                               ("search", {"query": "next 4"})), 1):
            calls.append(Call(self, served, name, **arguments))
            until(self, lambda: served.waiting() == n, f"call {n} did not stand in line")
        self.assertEqual(records.order, [HELD])
        records.released.set()
        for call in calls:
            call.result()
        self.assertEqual(records.order, [HELD, "next 1", "next 2", "next 3", "next 4"])
        self.assertEqual(records.most, 1)
        self.assertEqual(titles(served.data), ["next 1", "next 3"])

    def test_overlapping_assistants_keep_their_own_names_and_registrations(self):
        records = Records(self, "search")
        self.enterContext(mock.patch.object(server.Chats, "attachments", lambda chats, me, chat, presented: {"me": me, "presented": presented}))
        served = Served(self)
        first = Call(self, served, "search", query=HELD)
        self.addCleanup(records.released.set)
        self.assertTrue(records.entered.wait(PATIENCE))
        asked = []
        for who, name, arguments in (("lark", "list_attachments", {}), ("elm", "list_attachments", {}),
                                     ("lark", "save_memo", memo("lark")), ("elm", "save_memo", memo("elm"))):
            asked.append((who, name, Call(self, served, name, who, **arguments)))
            until(self, lambda: served.waiting() == len(asked), "not in line")
        records.released.set()
        first.result()
        for who, name, call in asked:
            out = call.result()
            if name == "list_attachments":
                expected = registration("token", hashlib.sha256(TEST_TOKENS[who].encode()).hexdigest())
                self.assertEqual(out, {"me": who, "presented": expected})
        with closing(sqlite3.connect(served.data / "handoff.sqlite3")) as db:
            self.assertEqual(list(db.execute("SELECT title,owner FROM memos ORDER BY id")), [("lark", "lark"), ("elm", "elm")])

    def test_a_tools_write_wakes_a_waiting_screen(self):
        served = Served(self)
        client, changes = served.browser(self), served.app.stopping.__self__
        v, woken = client.get("/api/wait").json()["v"], []
        waiting = threading.Thread(target=lambda: woken.append(client.get("/api/wait", params={"v": v}).json()), daemon=True)
        waiting.start()
        until(self, lambda: len(changes.waiting) == 1, "the screen is not waiting")
        Call(self, served, "create_task", title="합성 일", goal="g", done_when="d", worker="lark").result()
        waiting.join(PATIENCE)
        self.assertNotEqual(woken[0]["v"], v)

    def test_answers_the_contract_and_the_bell_are_as_before(self):
        real = Store.search

        def search(store, query, *args):
            if query == "boom":
                raise KeyError("made up")
            return real(store, query, *args)

        self.enterContext(mock.patch.object(Store, "search", search))
        served = Served(self)
        bell = served.started.call_args.args[0].bell
        cases = (
            ("search", {}, False, "", True),
            ("search", {"unheard_of": 1}, True, "Error executing tool search: 지원하지 않는 인자가 있어 실행하지 않았습니다.", False),
            ("get_record", {"ref": "T-999"}, True, "Error executing tool get_record: 없는 기록입니다: T-999", True),
            ("search", {"limit": "many"}, True, "Error executing tool search: 1 validation error for Checked\nlimit\n", True),
            ("search", {"query": "boom"}, True, "Error executing tool search: 'made up'", True),
            ("search", {}, False, "", True),  # the line is free again after an error
        )

        async def go(session):
            for name, arguments, failed, text, rings in cases:
                with self.subTest(name=name, arguments=arguments):
                    bell.clear()
                    result = await session.call_tool(name, arguments)
                    self.assertEqual((result.isError, bell.is_set()), (failed, rings))
                    if failed:
                        self.assertTrue(result.content[0].text.startswith(text), result.content[0].text)
            return (await session.list_tools()).tools

        self.assertEqual(mcp_contract.inbox_contract(served.session(go))["digest"], mcp_contract.PINNED_TOOL_CONTRACT_DIGEST)

    def test_the_wait_in_line_and_the_lock_are_written_on_the_request_itself(self):
        self.enterContext(mock.patch.object(latency, "Recorder", functools.partial(latency.Recorder, slow=0.2)))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "latency"
        records, served = Records(self, "search"), Served(self, latency_dir=str(folder))
        first = Call(self, served, "search", query=HELD)
        self.addCleanup(records.released.set)
        self.assertTrue(records.entered.wait(PATIENCE))
        second = Call(self, served, "save_memo", **memo("next"))
        until(self, lambda: served.waiting() == 1, "not in line")
        time.sleep(0.4)  # the time in line that has to show
        records.released.set()
        first.result(), second.result()
        served.stop()
        lines = [json.loads(line) for line in (folder / latency.NAME).read_text().splitlines()]
        one, = [r for r in lines if r["kind"] == "slow" and r["route"] == "mcp_tool_save_memo"]
        self.assertGreaterEqual(one["queue_ms"], 390)
        self.assertIn("db_lock_ms", one)


class Recorder:
    """Records, chats, hooks and looks that do nothing but note which thread asked."""

    def __init__(self):
        self.threads, self.bell = [], threading.Event()

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.threads.append(threading.get_ident())
            if name == "attachment":
                return {"mime": "text/plain"}, None
            return {"worker": "elm", "history": []}

        return call


def made_up(schema, defs):
    """The smallest value that an input schema takes."""
    if "$ref" in schema:
        return made_up(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
    if "anyOf" in schema:
        return made_up(schema["anyOf"][0], defs)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema["type"]
    if kind == "object":
        return {name: made_up(schema["properties"][name], defs) for name in schema.get("required", ())}
    if kind == "string":
        return "2099-01-01T09:00:00+09:00" if schema.get("format") == "date-time" else "x"
    return {"integer": 1, "boolean": False, "array": []}[kind]


class EveryTool(unittest.TestCase):
    def test_every_registered_tool_runs_off_the_event_loop(self):
        records = Recorder()
        records.s = records
        mcp = server.build(records, records, records, records)
        request = SimpleNamespace(scope={"assistant": "elm"})

        async def go():
            token = request_ctx.set(RequestContext(1, None, None, None, request=request))
            try:
                for tool in mcp._tool_manager.list_tools():
                    with self.subTest(name=tool.name):
                        records.threads.clear()
                        arguments = made_up(tool.parameters, tool.parameters.get("$defs", {}))
                        if tool.name == 'look_back':
                            arguments['chat'] = 'H-1'
                        if tool.name == "succeed":
                            # This compatibility tool now refuses before touching any record.
                            # Observe the actual refusal on its worker thread instead.
                            refused_threads = []
                            real_refused = server.Refused

                            def refused(*args):
                                refused_threads.append(threading.get_ident())
                                return real_refused(*args)

                            with mock.patch.object(server, "Refused", side_effect=refused):
                                with self.assertRaisesRegex(ToolError, "비서 승계는 비서 도구로 실행할 수 없습니다"):
                                    await mcp.call_tool(tool.name, arguments)
                            self.assertEqual(records.threads, [])
                            self.assertEqual(len(refused_threads), 1)
                            self.assertNotIn(threading.get_ident(), refused_threads)
                        else:
                            try:
                                await mcp.call_tool(tool.name, arguments)
                            except ToolError:
                                pass  # what a tool makes of the made-up answer does not matter here, only where it asked
                            self.assertTrue(records.threads, "the tool did not get as far as the records")
                            self.assertNotIn(threading.get_ident(), records.threads)
            finally:
                request_ctx.reset(token)

        asyncio.run(go())


class Cancelled(unittest.TestCase):
    """A request given up by the server, as the ASGI task that serves it being cancelled. A client that only hangs up cancels nothing."""

    def setUp(self):
        self.records = Records(self, "save_memo")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        register(self.data, TEST_TOKENS)
        write_private(self.data / "web-password", hash_password(PASSWORD))
        self.enterContext(mock.patch.object(server.Hooks, "start", autospec=True))
        built, real = [], server.build
        with mock.patch.object(server, "build", lambda *args: built.append(real(*args)) or built[-1]):
            self.app = server.make_app(self.data, ["localhost"])
        self.line = built[0].line

    async def request(self, title):
        body = json.dumps(message("save_memo", memo(title))).encode()
        asked, sent = [{"type": "http.request", "body": body}], []

        async def receive():
            if asked:
                return asked.pop()
            await asyncio.Event().wait()

        async def send(part):
            sent.append(part)

        given = headers("elm") | {"Host": "localhost", "Content-Type": "application/json"}
        await self.app({"type": "http", "method": "POST", "path": "/mcp", "query_string": b"", "scheme": "http",
                        "headers": [(k.lower().encode(), v.encode()) for k, v in given.items()]}, receive, send)
        return sent

    def serve(self, work):
        async def go():
            started, stop = asyncio.Event(), asyncio.Event()
            events = [{"type": "lifespan.startup"}]

            async def receive():
                if events:
                    return events.pop()
                await stop.wait()
                return {"type": "lifespan.shutdown"}

            async def send(part):
                started.set()

            lifespan = asyncio.create_task(self.app({"type": "lifespan"}, receive, send))
            await asyncio.wait_for(started.wait(), PATIENCE)
            try:
                await work()
            finally:
                self.records.released.set()
                stop.set()
                await asyncio.wait_for(lifespan, PATIENCE)

        asyncio.run(go())

    async def until(self, happened, what):
        deadline = time.monotonic() + PATIENCE
        while not happened():
            self.assertLess(time.monotonic(), deadline, what)
            await asyncio.sleep(0.01)

    def test_a_tool_that_had_started_is_finished_and_keeps_the_line_until_then(self):
        async def work():
            first = asyncio.create_task(self.request(HELD))
            await self.until(self.records.entered.is_set, "not started")
            first.cancel()
            second = asyncio.create_task(self.request("next"))
            await self.until(lambda: self.line.statistics().tasks_waiting == 1, "the line was given away while the tool was still inside")
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(first, PATIENCE)
            self.assertEqual((self.records.order, self.line.statistics().borrowed_tokens), ([HELD], 1))
            self.records.released.set()
            await asyncio.wait_for(second, PATIENCE)

        self.serve(work)
        self.assertEqual(titles(self.data), [HELD, "next"])
        self.assertEqual(self.records.most, 1)

    def test_a_tool_cancelled_in_line_never_runs_and_gives_up_its_place(self):
        async def work():
            first = asyncio.create_task(self.request(HELD))
            await self.until(self.records.entered.is_set, "not started")
            second = asyncio.create_task(self.request("next 2"))
            await self.until(lambda: self.line.statistics().tasks_waiting == 1, "not in line")
            third = asyncio.create_task(self.request("next 3"))
            await self.until(lambda: self.line.statistics().tasks_waiting == 2, "not in line")
            second.cancel()
            await self.until(lambda: self.line.statistics().tasks_waiting == 1, "its place was kept")
            self.records.released.set()
            await asyncio.wait_for(asyncio.gather(first, third), PATIENCE)
            self.assertEqual(self.line.statistics().borrowed_tokens, 0)

        self.serve(work)
        self.assertEqual(titles(self.data), [HELD, "next 3"])


class HangingUp(unittest.TestCase):
    def test_a_client_that_hangs_up_while_its_tool_runs_loses_nothing_of_the_write(self):
        records, served = Records(self, "save_memo"), Served(self)
        body = json.dumps(message("save_memo", memo(HELD))).encode()
        port = int(served.url.rsplit(":", 1)[1])
        given = headers("elm") | {"Host": f"localhost:{port}", "Content-Type": "application/json", "Content-Length": str(len(body))}
        with socket.create_connection(("127.0.0.1", port), timeout=PATIENCE) as sock:
            sock.sendall(("POST /mcp HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in given.items()) + "\r\n").encode() + body)
            self.addCleanup(records.released.set)
            self.assertTrue(records.entered.wait(PATIENCE))
        after = Call(self, served, "save_memo", **memo("next"))
        records.released.set()
        after.result()
        self.assertEqual(titles(served.data), [HELD, "next"])


# The service as it is started, with save_memo held until a line is written to it. It says when a tool is asked for and when it
# begins to stop, so that the test signals and lets go in that order and not by the clock.
STARTED = """
import asyncio, sys
sys.path.insert(0, sys.argv.pop(1))
import latency, server
from store import Store

save, queued, stop, build = Store.save_memo, latency.queued, server.Served.shutdown, server.build
asked_count = 0

class ObservedLine:
    def __init__(self, line):
        self.line = line

    async def __aenter__(self):
        # Once acquire yields, inspect the real limiter on its own loop.
        asyncio.get_running_loop().call_soon(self.observe)
        return await self.line.__aenter__()

    def observe(self):
        if self.line.statistics().tasks_waiting == 1:
            print("waiting-2", flush=True)

    async def __aexit__(self, *args):
        return await self.line.__aexit__(*args)

def observed_build(*args):
    mcp = build(*args)
    mcp.line = ObservedLine(mcp.line)
    return mcp

def held(store, me, title, *args):
    if title == "held":
        print("inside", flush=True)
        sys.stdin.readline()
    return save(store, me, title, *args)

def asked(work):
    global asked_count
    asked_count += 1
    print(f"asked-{asked_count}", flush=True)
    return queued(work)

async def shutdown(self, sockets=None):
    print("stopping", flush=True)
    await stop(self, sockets)

Store.save_memo, latency.queued, server.Served.shutdown, server.build = held, asked, shutdown, observed_build
server.main()
"""


class Stopping(unittest.TestCase):
    def test_told_to_stop_it_saves_what_runs_and_what_stands_in_line_and_then_ends(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        register(data, TEST_TOKENS)
        write_private(data / "web-password", hash_password(PASSWORD))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, "-c", STARTED, str(HERE), "--data", str(data), "serve", "--require-card-order", "v1", "--host-name", "localhost",
             "--port", str(port)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        said, seen = queue.Queue(), []
        threading.Thread(target=lambda: [said.put(line.strip()) for line in process.stdout], daemon=True).start()

        def hear(word):
            while True:
                try:
                    seen.append(said.get(timeout=PATIENCE * 2))
                except queue.Empty:
                    self.fail(f"never said {word}: {seen}")
                if seen[-1] == word:
                    return

        served = SimpleNamespace(url=f"http://localhost:{port}")
        deadline = time.monotonic() + PATIENCE * 2
        while True:
            try:
                httpx.get(served.url + "/login")
                break
            except httpx.TransportError:
                self.assertTrue(process.poll() is None and time.monotonic() < deadline, seen)
                time.sleep(0.05)
        first = Call(self, served, "save_memo", **memo(HELD))
        hear("asked-1")
        hear("inside")
        second = Call(self, served, "save_memo", **memo("next"))
        hear("asked-2")
        hear("waiting-2")
        process.send_signal(signal.SIGTERM)
        hear("stopping")
        self.assertEqual((process.poll(), titles(data)), (None, []))
        process.stdin.write("\n")
        process.stdin.flush()
        first.result(), second.result()
        process.wait(PATIENCE * 2)
        self.assertEqual(titles(data), [HELD, "next"])


if __name__ == "__main__":
    unittest.main()
