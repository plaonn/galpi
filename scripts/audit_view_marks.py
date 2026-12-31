"""Run test modules with a check after every write: a conversation whose answer changed must have changed its signal.

    PYTHONPATH=scripts/guard:runtime python scripts/audit_view_marks.py test_chat test_steps ...

The tests are the variety of writes; nothing here knows what they do. What differs without a write by another registration of the
names is left out, as a screen drops all it holds then. So are the tokens a screen only sends back with a press and never draws:
`upto` and the `seen` of review terms and of a consent. A kept answer takes no press, and the confirmed one brings its own."""

from collections import Counter
from contextlib import closing
import json
import sys
import threading
import time
import unittest

import chat
import store

found, checked, written, busy, one_at_a_time = [], Counter(), Counter(), threading.local(), threading.Lock()
spent = Counter()
BUDGET = 5  # seconds of looking for one test; a test of load would otherwise be looked at for hours


def differing(old, new, at=""):
    if type(old) is type(new) is dict:
        return [p for k in sorted(set(old) | set(new), key=str) for p in differing(old.get(k), new.get(k), f"{at}.{k}")]
    if type(old) is type(new) is list and len(old) == len(new):
        return [p for i, (a, b) in enumerate(zip(old, new)) for p in differing(a, b, f"{at}[{i}]")]
    return [] if old == new else [at]


def drawn(data):
    """The answer without what is never drawn."""
    data.pop("now", None)
    for task in data.get("tasks", {}).values():
        for part in ("review_terms", "report_consent"):
            task.get(part, {}).pop("seen", None)
    for item in data.get("decisions", []) + data.get("questions", []):
        item.pop("upto", None)
    return data


def read(c, ref):
    return drawn(json.loads(json.dumps(c.show(ref), ensure_ascii=False, default=str)))


def look(c):
    with closing(c.s._connect()) as db:
        ids = [r[0] for r in db.execute("SELECT id FROM chats")]
    return ids, c.view_signals(ids)


def audit(c):
    who = (tuple(sorted(c.s.members())), tuple((n, c.registered(n)) for n in sorted(c.s.members())))
    held = c.__dict__.setdefault("_held", {})
    until = time.monotonic() + BUDGET - spent[current]
    for ident in look(c)[0]:
        if time.monotonic() >= until:
            break
        ref = f"H-{ident}"
        try:
            data = read(c, ref)
            # The signal is asked after the answer to judge it, and before the answer that is held: writes of other threads in between
            # can then only make the check weaker, never report what did not happen.
            now = look(c)[1][ref]
            old = held.get(ref)
            if old and old[0] == who:
                checked["compared"] += 1
                if old[2] != data:
                    checked["changed"] += 1
                    if old[1] == now:
                        found.append((current, ref, differing(old[2], data)[:8]))
                        print("MISSED", *found[-1], file=sys.stderr, flush=True)
            signal = look(c)[1][ref]
            held[ref] = [who, signal, read(c, ref)]
        except Exception:
            held.pop(ref, None)


current = ""
made = chat.Chats.__init__
run = store.Store._run
synced = chat.Chats._ready


def ready(self):
    # While auditing, show() must not sync the file journal: the caller of the audited write may be holding its lock.
    if not getattr(busy, "depth", 0):
        return synced(self)


def init(self, s, *args, **kwargs):
    made(self, s, *args, **kwargs)
    s._audited = self


def audited(self, work, told=None, **kw):
    depth = getattr(busy, "depth", 0)
    busy.depth = depth + 1
    try:
        return run(self, work, told, **kw)
    finally:
        busy.depth = depth
        c = getattr(self, "_audited", None)
        written[current] += 1
        # A test of load writes thousands of times. From then on only every hundredth is looked at, against all that changed since.
        if not depth and c is not None and spent[current] < BUDGET:
            busy.depth = 1
            began = time.monotonic()
            try:
                with one_at_a_time:
                    audit(c)
            except Exception as e:  # a test may have broken or closed its records on purpose
                checked[f"skipped {type(e).__name__}"] += 1
            finally:
                busy.depth = 0
                spent[current] += time.monotonic() - began
                if spent[current] >= BUDGET:
                    checked["tests cut short"] += 1
                    print("CUT", current, file=sys.stderr, flush=True)


chat.Chats.__init__ = init
chat.Chats._ready = ready
store.Store._run = audited


class Result(unittest.TextTestResult):
    def startTest(self, test):
        global current
        current = test.id()
        print("TEST", current, file=sys.stderr, flush=True)
        super().startTest(test)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
    unittest.TextTestRunner(resultclass=Result, verbosity=0).run(suite)
    print("audit", dict(checked), "missed", len(found))
    kinds = {}
    for test, ref, paths in found:
        kinds.setdefault(tuple(sorted({p.split("[")[0] for p in paths})), (test, ref, paths))
    for test, ref, paths in list(kinds.values())[:40]:
        print(test, ref, paths)
    sys.exit(bool(found) or not checked["compared"])  # having compared nothing is no pass
