"""Cost of the conversation list, its change signals and background reads, over made-up records. Runs against whichever tree PYTHONPATH names.

    PYTHONPATH=<tree>/runtime:<tree>/scripts/guard python bench_view_signal.py server 60
    PYTHONPATH=<tree>/runtime:<tree>/scripts/guard python bench_view_signal.py browser 60

Nothing is intercepted in the browser (Playwright's routing turns the HTTP cache off); requests are only watched."""

from datetime import datetime, timedelta, timezone
import json
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

from chat import Chats
from store import Store

SOON = datetime.now(timezone.utc) + timedelta(hours=3)
AGREED = "지어낸 합의"


def build(folder, branches):
    """One assistant, `branches` branches under its base conversation: 20 to 200 messages each, every sixth with 320, every third with work."""
    s = Store(Path(folder) / "db", lambda: {"elm"})
    c = Chats(s)
    c.state()
    ids = []
    for n in range(branches):
        c.say("H-1", f"지어낸 갈래 {n}", cards=[])
        m = c.read("H-1")["waiting"][-1]["id"]
        c.reply("elm", "H-1", [m], "네", "noted")
        ids.append(c.start("elm", message=m, title=f"지어낸 갈래 {n}")["id"])
    for n, branch in enumerate(ids):
        ident, count = int(branch[2:]), 320 if n % 6 == 0 else 20 + (n * 37) % 180
        s._run(lambda db, now: db.executemany(
            "INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)",
            [(ident, "elm" if i % 2 else "user", f"지어낸 말 {i}. " * (1 + i % 5), now - 600, now - 600) for i in range(count)]))
        if n % 3 == 0:
            c.say(branch, "지어낸 부탁", cards=[])
            m = c.read(branch)["waiting"][-1]["id"]
            c.reply("elm", branch, [m], "맡을게요", "taking", f"지어낸 일 {n}", AGREED, SOON)
        c.seen(branch, 10**9)
    return s, c, ids


def signals(c, rows):
    """The signal as this tree computes it, or None where the tree has none."""
    if hasattr(c, "view_signals"):
        return c.view_signals([int(r["id"][2:]) for r in rows if not r["archived"]])
    try:
        import chat_revisions
    except ImportError:
        return None
    return chat_revisions.revisions(c, rows)


def timed(work, times=15):
    took = []
    for _ in range(times):
        began = time.perf_counter()
        work()
        took.append((time.perf_counter() - began) * 1000)
    return round(statistics.median(took), 2), round(max(took), 2)


def statements(s, work):
    """How many statements of the records a read runs."""
    ran, look = [], s._look

    def traced(inner):
        def inside(db, now):
            db.set_trace_callback(ran.append)
            try:
                return inner(db, now)
            finally:
                db.set_trace_callback(None)
        return look(inside)

    s._look = traced
    try:
        work()
    finally:
        s._look = look
    return len(ran)


def server(branches):
    with tempfile.TemporaryDirectory() as folder:
        s, c, ids = build(folder, branches)
        rows = c.state()["chats"]
        for branch in ids:  # as after warming: every conversation has been read once
            c.show(branch)
        out = {"branches": branches, "state_ms(median,max)": timed(c.state), "signal_ms": timed(lambda: signals(c, rows)),
               "signal_statements": statements(s, lambda: signals(c, rows)), "show_long_ms": timed(lambda: c.show(ids[0])),
               "show_short_ms": timed(lambda: c.show(ids[1]))}
        turn = [0]

        def write():
            turn[0] += 1
            c.say(ids[turn[0] % len(ids)], f"지어낸 새 말 {turn[0]}", cards=[])

        out["say_ms"] = timed(write, 30)
        out["say_then_signal_ms"] = timed(lambda: (write(), signals(c, rows)), 30)
        before = signals(c, rows)
        if before:
            write()
            after = signals(c, rows)
            out["changed_by_one_message"] = sum(before[k] != after[k] for k in after)
        s.close()
        print(json.dumps(out, ensure_ascii=False))


def browser(branches):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from web import Web

    with tempfile.TemporaryDirectory() as folder:
        s, c, ids = build(folder, branches)
        web = Web(s, Path(folder) / "none", chats=c)
        web._logged_in = lambda request: True
        app, served = web.app, []

        async def timing(scope, receive, send):
            began = time.perf_counter()
            await app(scope, receive, send)
            if scope["type"] == "http" and scope["path"].startswith(("/api/state", "/api/chats/")):
                served.append((scope["path"].split("/")[2], (time.perf_counter() - began) * 1000))

        web.app = timing
        running = uvicorn.Server(uvicorn.Config(web, port=0, log_level="error"))
        thread = threading.Thread(target=running.run)
        thread.start()
        while not running.started:
            time.sleep(0.02)
        url = "http://127.0.0.1:%d/" % running.servers[0].sockets[0].getsockname()[1]
        try:
            with sync_playwright() as play:
                chromium = play.chromium.launch()
                for width in (390, 1280):
                    page = chromium.new_page(viewport={"width": width, "height": 844})
                    done = []
                    page.on("requestfinished", lambda r: done.append(r) if "/api/" in r.url and "/api/wait" not in r.url else None)

                    def quiet(seconds=2.0):
                        """Until nothing has been asked for that long."""
                        count, since, until = -1, time.monotonic(), time.monotonic() + 120
                        while time.monotonic() < until:
                            page.wait_for_timeout(100)
                            if len(done) != count:
                                count, since = len(done), time.monotonic()
                            elif time.monotonic() - since >= seconds:
                                return since
                        raise RuntimeError("never quiet")

                    def measured(label, act, seconds=2.0):
                        del done[:], served[:]
                        began = time.monotonic()
                        act()
                        settled = quiet(seconds)
                        sizes = [r.sizes() for r in done]
                        by = lambda word: sum(word in r.url for r in done)
                        out = {"width": width, "step": label, "requests": len(done), "chat_reads": by("/api/chats/"), "state_reads": by("/api/state"),
                               "seen": by("/api/seen/"), "body_bytes": sum(x["responseBodySize"] for x in sizes),
                               "header_bytes": sum(x["responseHeadersSize"] for x in sizes), "settled_ms": round((settled - began) * 1000),
                               "server_ms": {k: round(sum(t for w, t in served if w == k)) for k in ("state", "chats")}}
                        print(json.dumps(out), flush=True)

                    def load():
                        page.goto(url + "#chat/H-1")
                        page.locator(".composer [type=submit]:not([disabled])").wait_for()

                    measured("first load and warming", load, 4.0)

                    def change():
                        c.say(ids[5], f"지어낸 바깥 변화 {width}", cards=[])
                        s.changes.bump()
                        page.wait_for_timeout(1500)

                    measured("one message elsewhere", change, 4.0)

                    def opening(branch, title, label):
                        def act():
                            page.evaluate("""([id, title]) => {
                              window.__first = null; window.__top = null; const began = performance.now();
                              const look = () => {
                                const last = document.querySelector('#main .scroll li:last-child .bubble');
                                if (last && document.querySelector('#main .head h1')?.textContent.includes(title)) { window.__first = performance.now() - began; window.__top = last.getBoundingClientRect().top; }
                                else requestAnimationFrame(look);
                              };
                              location.hash = '#chat/' + id; requestAnimationFrame(look);
                            }""", [branch, title])
                            page.wait_for_function("() => window.__first !== null")
                            first, top = page.evaluate("() => [window.__first, window.__top]")
                            page.locator("#main .composer [type=submit]:not([disabled])").wait_for()
                            page.wait_for_timeout(300)
                            moved = page.evaluate("() => document.querySelector('#main .scroll li:last-child .bubble').getBoundingClientRect().top") - top
                            print(json.dumps({"width": width, "step": label, "first_visible_ms": round(first), "anchor_moved_px": round(moved, 1)}), flush=True)
                        measured(label, act)

                    opening(ids[0], "지어낸 갈래 0", "open a long branch")
                    opening(ids[1], "지어낸 갈래 1", "open a short branch")
                    print(json.dumps({"width": width, "held": page.evaluate("() => ({ answers: [...answers.keys()].length, bytes: [...answers.values()].reduce((n, a) => n + 2 * a.text.length, 0) })")
                                      if page.evaluate("() => typeof answers !== 'undefined'") else None}), flush=True)
                    page.close()
                chromium.close()
        finally:
            running.should_exit = True
            thread.join()


if __name__ == "__main__":
    {"server": server, "browser": browser}[sys.argv[1]](int(sys.argv[2]))
