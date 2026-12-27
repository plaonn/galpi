"""The latency record: what a slow request leaves behind, and what it must never hold. Everything here is made up."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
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

from admin import hash_password, write_private
import latency
from test_server import PASSWORD, TEST_TOKENS, register

HERE = Path(__file__).resolve().parent
SECRET = "canary7f3a"  # put wherever a caller can put words; it may not come out anywhere in the record
STILL = 1_000_000_200.0  # a moment on a five-minute boundary; a clock kept here never passes into another window


def written(folder):
    return [json.loads(line) for path in sorted(folder.glob("latency.jsonl*")) for line in path.read_text().splitlines()]


def windows(records, route):
    return [w["routes"][route] for w in records if w["kind"] == "window" and route in w["routes"]]


def folder_for(test):
    temp = tempfile.TemporaryDirectory()
    test.addCleanup(temp.cleanup)
    return Path(temp.name)


class Running(unittest.TestCase):
    """The service as it is started, with a real lock held on its records."""

    def start(self, **env):
        root = folder_for(self)
        data = root / "data"
        data.mkdir(mode=0o700)
        register(data, TEST_TOKENS)
        write_private(data / "web-password", hash_password(PASSWORD))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url, out = f"http://localhost:{port}", open(root / "out", "w+")
        self.addCleanup(out.close)
        env = {k: v.replace("@", str(root)) for k, v in env.items()}
        process = subprocess.Popen(
            [sys.executable, HERE / "server.py", "--data", data, "serve", "--require-card-order", "v1", "--host-name", "localhost",
             "--port", str(port)], stdout=out, stderr=out, env={k: v for k, v in os.environ.items() if k != "GALPI_LATENCY_DIR"} | env)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(url + "/login")
                return root, url, process
            except httpx.TransportError:
                self.assertTrue(process.poll() is None and time.monotonic() < deadline, (root / "out").read_text())
                time.sleep(0.05)

    def tools(self, url, *calls):
        async def go():
            async with streamablehttp_client(url + "/mcp", headers={"Authorization": f"Bearer {TEST_TOKENS['elm']}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return [await session.call_tool(name, args) for name, args in calls]
        return asyncio.run(go())

    def browser(self, url):
        client = httpx.Client(base_url=url, timeout=30)
        self.addCleanup(client.close)
        cookie = client.post("/login", data={"password": PASSWORD}).headers["set-cookie"].split(";")[0]
        client.headers.update({"Cookie": cookie, "Origin": url})
        return client

    def stop(self, process):
        process.send_signal(signal.SIGTERM)
        process.wait(20)

    def test_without_the_setting_nothing_is_recorded(self):
        root, url, process = self.start()
        self.assertFalse(self.tools(url, ("inbox", {}))[0].isError)
        self.stop(process)
        self.assertEqual(list(root.rglob("latency*")), [])

    def test_a_folder_among_the_records_turns_it_off_and_the_service_still_starts(self):
        root, url, process = self.start(GALPI_LATENCY_DIR="@/data/latency")
        self.assertFalse(self.tools(url, ("inbox", {}))[0].isError)
        self.stop(process)
        self.assertEqual(list(root.rglob("latency*")), [])
        self.assertIn("latency recording is off", (root / "out").read_text())

    def test_slow_requests_are_told_apart_from_asked_waits_and_hold_no_words_of_the_caller(self):
        root, url, process = self.start(GALPI_LATENCY_DIR="@/latency")
        client = self.browser(url)

        # asked to be held: woken by a write after longer than what counts as slow
        v, answer = client.get("/api/wait").json()["v"], []
        held = threading.Thread(target=lambda: answer.append(client.get("/api/wait", params={"v": v})))
        held.start()
        time.sleep(1.3)
        self.assertFalse(self.tools(url, ("create_task", dict(title=SECRET, goal=SECRET, done_when=SECRET, worker="lark")))[0].isError)
        held.join(10)
        self.assertEqual(answer[0].status_code, 200)

        # somebody else writing: a tool call is kept from its answer, and it alone
        results = []
        with closing(sqlite3.connect(root / "data" / "handoff.sqlite3", isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            blocked = threading.Thread(target=lambda: results.extend(self.tools(url, ("inbox", {}))))
            blocked.start()
            time.sleep(2.5)
            read = client.get("/api/version")  # a tool waiting for the records holds up nobody else
            still_waiting = blocked.is_alive()
            other.execute("COMMIT")
        blocked.join(20)
        self.assertEqual((read.status_code, still_waiting), (200, True))
        self.assertFalse(results[0].isError)

        # words of a caller everywhere a request takes them
        client.get(f"/{SECRET}?q={SECRET}", headers={"X-Extra": SECRET, "Cookie": f"a={SECRET}"})
        client.get(f"/api/{SECRET}/{SECRET}")
        client.get(f"/api/chats/{SECRET}?since={SECRET}")
        client.request("PROPFIND", f"/files/{SECRET}")
        httpx.post(url + "/mcp", headers={"Authorization": f"Bearer {SECRET}"}, json={"method": SECRET})
        self.tools(url, (SECRET, {"a": SECRET}))
        self.stop(process)

        folder = root / "latency"
        text = "".join(p.read_text() for p in folder.iterdir())
        for word in (SECRET, TEST_TOKENS["elm"], PASSWORD, "Cookie", "handoff", str(root), "?"):
            self.assertNotIn(word, text)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "latency.jsonl").stat().st_mode), 0o600)

        records = written(folder)
        slow = [r for r in records if r["kind"] == "slow"]
        self.assertEqual([r["route"] for r in slow], ["mcp_tool_inbox"])  # the held wait is not among them
        one = slow[0]
        self.assertGreater(one["db_lock_ms"], 1500)
        self.assertGreaterEqual(one["active_ms"], one["db_lock_ms"])
        self.assertLess(one["db_exec_ms"], 1000)
        self.assertEqual((one["status"], one["outcome"], one["pid"]), (200, "ok", process.pid))
        self.assertGreaterEqual(one["db_tx"], 2)
        self.assertRegex(one["start"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertGreater(one["sent_bytes"], 0)
        self.assertIn("queue_ms", one)  # a tool stands in a line of its own, off the event loop
        self.assertGreater(max(r["wal_max_bytes"] for r in records if r["kind"] == "window"), 0)  # something was written, and seen before it was emptied
        waits = windows(records, "wait")  # one window, or two when a five-minute boundary fell between the two waits
        self.assertEqual(sum(w["count"] for w in waits), 2)
        self.assertEqual(sum(w["slow"] for w in waits), 0)
        held = [w["wait_max_ms"] for w in waits if "wait_max_ms" in w]  # 0 is left out: the wait answered at once says nothing
        self.assertEqual(len(held), 1)
        self.assertGreater(held[0], 1200)
        self.assertLess(max(w["max_ms"] for w in waits), 1000)
        for route in ("mcp_tool_create_task", "mcp_tool_unknown", "mcp_initialize", "login", "other", "api_other", "api_GET_chats", "file", "mcp"):
            self.assertTrue(windows(records, route), route)


async def request(app, path="/api/x", method="GET", body=b""):
    sent, asked = [], [{"type": "http.request", "body": body}]

    async def receive():
        if asked:
            return asked.pop()
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    await app({"type": "http", "path": path, "method": method, "headers": []}, receive, send)
    return sent


async def answer(send, status=200, kind=b"text/plain"):
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", kind)]})
    await send({"type": "http.response.body", "body": b""})


class Recording(unittest.TestCase):
    def recorder(self, **more):
        folder = folder_for(self) / "latency"
        record = latency.Recorder(folder, **more)
        self.addCleanup(record.close)
        return folder, record

    def test_a_failed_or_dropped_request_is_recorded_and_fails_as_it_did(self):
        folder, record = self.recorder(slow=0)

        async def broken(scope, receive, send):
            if scope["path"] == "/files/x":
                await asyncio.sleep(10)
            raise KeyError(SECRET)

        app = latency.timed(broken, record)

        async def go():
            with self.assertRaises(KeyError):
                await request(app)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(request(app, "/files/x"), 0.05)

        asyncio.run(go())
        record.close()
        records = written(folder)
        self.assertEqual([(r["route"], r["outcome"], r["status"]) for r in records if r["kind"] == "slow"],
                         [("api_other", "error", None), ("file", "cancelled", None)])
        self.assertEqual([windows(records, name)[0]["errors"] for name in ("api_other", "file")], [1, 1])
        self.assertNotIn(SECRET, json.dumps(records))

    def test_a_lock_that_is_never_given_is_named_by_its_step(self):
        folder, record = self.recorder(slow=0.1)
        records_file = folder.parent / "records.sqlite3"

        async def app(scope, receive, send):
            with closing(sqlite3.connect(records_file, timeout=0.2, isolation_level=None)) as db:
                try:
                    with latency.stage("db_lock"):
                        db.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    return await answer(send, 409)

        with closing(sqlite3.connect(records_file, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            asyncio.run(request(latency.timed(app, record)))
        record.close()
        one = written(folder)[0]
        self.assertEqual((one["db_failed"], one["db_tx"], one["status"]), ("db_lock", 0, 409))
        self.assertGreater(one["db_lock_ms"], 150)

    def test_requests_at_once_keep_their_own_times_on_threads_too(self):
        folder, record = self.recorder(slow=0.5)

        def work(seconds):
            with latency.stage("db_exec"):
                time.sleep(seconds)

        async def app(scope, receive, send):
            slow = scope["path"] == "/login"
            latency.route("slow_one" if slow else "quick_one")
            await asyncio.to_thread(latency.queued(lambda: work(0.7 if slow else 0)))
            await answer(send)

        wrapped = latency.timed(app, record)

        async def go():
            # room for every slow one and more: a quick one that queued behind them would rightly be slow too
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(32))
            await asyncio.gather(*(request(wrapped, "/login" if i % 25 == 0 else "/") for i in range(200)))

        asyncio.run(go())
        record.close()
        records = written(folder)
        slow = [r for r in records if r["kind"] == "slow"]
        self.assertEqual({r["route"] for r in slow}, {"slow_one"})
        self.assertEqual(len(slow), 8)
        self.assertTrue(all(r["db_exec_ms"] >= 690 and "queue_ms" in r for r in slow))
        self.assertEqual(sum(w["count"] for w in windows(records, "quick_one")), 192)
        self.assertEqual(record.inflight, 0)

    def test_a_stream_is_timed_to_its_first_answer(self):
        folder, record = self.recorder(slow=0.2)

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
            await asyncio.sleep(0.3)
            await send({"type": "http.response.body", "body": b""})

        asyncio.run(request(latency.timed(app, record), "/mcp"))
        record.close()
        self.assertEqual([r["kind"] for r in written(folder)], ["window"])

    def test_a_flood_stays_within_its_files_and_lines(self):
        folder, record = self.recorder(slow=0, size=3000, clock=lambda: STILL)  # the limits are those of one window

        def flood(n):
            for _ in range(n):
                record.started()
                record.finished(latency.Trace("wait"), 0, 0, 0.001, "GET", 200, "ok", 1, 0.001, False)

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(flood, [2500] * 8))
        record.close()
        records = written(folder)
        files = list(folder.iterdir())
        self.assertLessEqual(len(files), latency.FILES)
        self.assertTrue(all(p.stat().st_size <= 3000 for p in files))
        window = [r for r in records if r["kind"] == "window"][-1]
        self.assertEqual(window["routes"]["wait"]["count"], 20000)
        self.assertEqual(window["lines_over_limit"], 20000 - latency.SLOW_PER_WINDOW)
        self.assertEqual(record.inflight, 0)

    def test_windows_fall_on_utc_boundaries_and_percentiles_on_steps(self):
        now = [STILL]
        folder, record = self.recorder(clock=lambda: now[0])
        for ms in [8] * 90 + [400] * 9 + [2400]:
            record.started()
            record.finished(latency.Trace("app"), 0, now[0], ms / 1000, "GET", 200, "ok", 1, None, False)
        now[0] += 301
        record.lagged(0)
        record.close()
        first = [r for r in written(folder) if r["kind"] == "window"][0]
        self.assertEqual((first["start"][-10:], first["end"][-10:]), ("50:00.000Z", "55:00.000Z"))
        self.assertEqual(first["routes"]["app"], {"count": 100, "slow": 1, "errors": 0, "p50_ms": 10, "p95_ms": 500, "max_ms": 2400.0})

    def test_a_window_without_a_held_wait_leaves_the_figure_out(self):
        now = [STILL]
        folder, record = self.recorder(clock=lambda: now[0])
        for held in (0.0, 1.3):  # the first answered at once; the second was held, in the window after
            trace = latency.Trace("wait")
            trace.wait = held
            record.started()
            record.finished(trace, 0, now[0], held + 0.001, "GET", 200, "ok", 1, held + 0.001, False)
            now[0] += 300
        record.close()
        first, second = windows(written(folder), "wait")
        self.assertEqual((first["count"], first["slow"], "wait_max_ms" in first), (1, 0, False))
        self.assertEqual((second["count"], second["slow"], second["wait_max_ms"]), (1, 0, 1300.0))

    def test_reads_turns_and_bytes_are_counted_by_window(self):
        folder, record = self.recorder(slow=0.2, clock=lambda: STILL)  # both requests in one window
        file = folder.parent / "records.sqlite3"
        keep = sqlite3.connect(file, isolation_level=None)
        self.addCleanup(keep.close)
        keep.execute("PRAGMA journal_mode=WAL")
        keep.execute("CREATE TABLE x(a)")

        async def app(scope, receive, send):
            latency.route("api_GET_state")
            if scope["path"] == "/same":
                return await answer(send, 304)
            with latency.stage("gate"):
                await asyncio.sleep(0.25)
            with latency.stage("db_read"):
                keep.execute("SELECT * FROM x").fetchall()
                time.sleep(0.01)
            latency.wal(file)
            latency.wal(folder / SECRET)  # nothing there: nothing is said
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"12345", "more_body": True})
            await send({"type": "http.response.body", "body": b"678"})

        wrapped = latency.timed(app, record)
        asyncio.run(request(wrapped))
        asyncio.run(request(wrapped, "/same"))
        record.close()
        slow, window = written(folder)
        self.assertGreaterEqual(slow["gate_ms"], 240)
        self.assertEqual((slow["db_reads"], slow["db_tx"], slow["sent_bytes"]), (1, 0, 8))
        self.assertGreater(slow["wal_bytes"], 0)
        self.assertEqual(window["wal_max_bytes"], slow["wal_bytes"])
        route = window["routes"]["api_GET_state"]
        self.assertGreaterEqual(route["gate_max_ms"], 240)
        self.assertLess(route["db_read_max_ms"], 200)
        self.assertEqual([route.get(k) for k in ("count", "db_reads", "db_tx", "sent_bytes", "not_modified")], [2, 1, None, 8, 1])
        self.assertNotIn(SECRET, json.dumps([slow, window]))

    def test_the_report_adds_up_windows_and_says_what_an_older_program_did_not_record(self):
        folder = folder_for(self)
        window = lambda minute, routes, **more: json.dumps({"kind": "window", "start": f"2026-01-01T00:{minute:02}:00.000Z", "end": f"2026-01-01T00:{minute + 5:02}:00.000Z",
                                                            "loop_lag_max_ms": 5.0, "loop_lags_over_slow": 1, "lines_dropped": 0, "routes": routes} | more)
        seen = lambda **more: {"count": 100, "slow": 1, "errors": 0, "p50_ms": 5, "p95_ms": 10, "max_ms": 1200.0} | more
        (folder / "latency.jsonl.1").write_text("\n".join([window(0, {"api_GET_state": seen(db_lock_max_ms=900.0)}), "{broken", json.dumps({"kind": "slow"})]) + "\n")
        (folder / "latency.jsonl").write_text("\n".join([
            window(5, {"api_GET_state": seen(db_read_max_ms=40.0, sent_bytes=10, not_modified=3)}, wal_max_bytes=0),
            window(10, {"api_GET_state": seen(p95_ms=30, db_read_max_ms=70.0, sent_bytes=5)}, wal_max_bytes=4096),
            window(15, {"api_GET_state": seen(), f"api {SECRET}": seen()}, wal_max_bytes=9)]) + "\n")
        run = lambda *more: json.loads(subprocess.run([sys.executable, HERE.parent / "scripts" / "latency_report.py", folder, "--json", *more],
                                                      capture_output=True, text=True, check=True).stdout)
        out = run("--from", "2026-01-01T00:05Z", "--to", "2026-01-01T00:15Z", "--against", str(folder), "--against-to", "2026-01-01T00:05Z")
        new, old = out["this"], out["against"]
        self.assertEqual((new["windows"], new["minutes"], new["loop_lags"], new["wal_max_bytes"]), (2, 10, 2, 4096))
        self.assertEqual({k: new["routes"]["api_GET_state"][k] for k in ("count", "slow_per_1000", "p95_mid_ms", "p95_worst_ms", "db_read_max_ms", "gate_max_ms", "sent_bytes", "not_modified", "lock_ok_share")},
                         {"count": 200, "slow_per_1000": 10, "p95_mid_ms": 20, "p95_worst_ms": 30, "db_read_max_ms": 70, "gate_max_ms": 0, "sent_bytes": 15, "not_modified": 3, "lock_ok_share": 1})
        self.assertEqual((old["windows"], old["unreadable_lines"], old["wal_max_bytes"]), (1, 1, None))
        self.assertEqual({k: old["routes"]["api_GET_state"][k] for k in ("db_lock_max_ms", "lock_ok_share", "db_read_max_ms", "sent_bytes")},
                         {"db_lock_max_ms": 900, "lock_ok_share": 0, "db_read_max_ms": None, "sent_bytes": None})
        self.assertNotIn(SECRET, json.dumps(run()))

    def test_a_disk_that_fails_does_not_fail_a_request(self):
        folder, record = self.recorder(slow=0)

        async def app(scope, receive, send):
            await answer(send)

        with mock.patch.object(record, "_append", side_effect=OSError(28, SECRET)), mock.patch("builtins.print") as said:
            for _ in range(3):
                self.assertEqual(asyncio.run(request(latency.timed(app, record)))[0]["status"], 200)
            deadline = time.monotonic() + 5
            while record.dropped < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
        said.assert_called_once_with("latency record could not be written", flush=True)
        record.close()
        self.assertEqual(written(folder)[-1]["lines_dropped"], 3)
        with mock.patch.object(record, "finished", side_effect=RuntimeError):
            self.assertEqual(asyncio.run(request(latency.timed(app, record)))[0]["status"], 200)

    def test_a_folder_that_cannot_be_used_is_refused_quietly(self):
        root = folder_for(self)
        (root / "file").write_text("")
        (root / "linked").mkdir()
        (root / "linked" / latency.NAME).symlink_to(root / "elsewhere")
        with mock.patch("builtins.print"):
            for folder in ("relative", str(root / "file"), str(root / "data"), str(root / "data" / "in"), str(root / "linked")):
                self.assertIsNone(latency.recorder(folder, root / "data"), folder)
        self.assertFalse((root / "elsewhere").exists())
        self.assertIsNone(latency.recorder("", root / "data"))

    def test_outside_a_recorded_request_the_marks_do_nothing(self):
        call = lambda: 1
        self.assertIs(latency.queued(call), call)
        with latency.stage("db_lock"):
            latency.route("x")
            latency.waited(1)

    def test_a_loop_that_answers_late_is_written_and_named_on_the_request(self):
        folder, record = self.recorder(slow=0.2)

        async def app(scope, receive, send):
            if scope["type"] == "lifespan":
                while (await receive())["type"] != "lifespan.shutdown":
                    await send({"type": "lifespan.startup.complete"})
                return await send({"type": "lifespan.shutdown.complete"})
            await asyncio.sleep(0)  # the watch is waiting for its next look
            time.sleep(latency.TICK + 0.3)  # work that never gives the loop back
            await asyncio.sleep(0.05)  # the watch looks before this request is over
            await answer(send)

        wrapped = latency.timed(app, record)

        async def go():
            events, started = asyncio.Queue(), asyncio.Event()

            async def send(message):
                started.set()

            events.put_nowait({"type": "lifespan.startup"})
            lifespan = asyncio.create_task(wrapped({"type": "lifespan"}, events.get, send))
            await started.wait()
            await request(wrapped)
            events.put_nowait({"type": "lifespan.shutdown"})
            await lifespan

        asyncio.run(go())
        records = written(folder)
        late = [r for r in records if r["kind"] == "loop_lag"]
        self.assertTrue(late and late[0]["lag_ms"] >= 250, records)
        self.assertEqual(late[0]["inflight"], 1)
        self.assertGreaterEqual(next(r for r in records if r["kind"] == "slow")["loop_lag_ms"], 250)


if __name__ == "__main__":
    unittest.main()
