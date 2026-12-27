"""Sum up a latency record ("Latency record" in runtime/README.md) for one stretch of time, or set two side by side.

It reads files only, on the computer they are on, and prints numbers and the route names of the closed set. It opens no records of the service.

    python scripts/latency_report.py FOLDER [--from 2026-01-01T00:00Z] [--to 2026-01-02T00:00Z] [--against FOLDER_OR_SAME --against-from .. --against-to ..]

A figure an older program did not record is said to be missing ("-"), never counted as 0. Percentiles of windows cannot be added up, so the middle
and the worst of the windows' own 95th percentiles are given."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from statistics import median
import sys

ROUTE = re.compile(r"[A-Za-z_]{1,64}")
SUMS = ("count", "slow", "errors", "db_tx", "db_reads", "sent_bytes", "not_modified")
WORST = ("max_ms", "db_lock_max_ms", "db_exec_max_ms", "db_read_max_ms", "gate_max_ms")
SINCE = {"wal_max_bytes"}  # a window that has it was written by a program that records the newer figures too, and leaves out those that are 0
NEWER = {"db_tx", "db_reads", "sent_bytes", "not_modified", "db_read_max_ms", "gate_max_ms"}
WAITED = 50  # ms a read may wait to write in a window that counts as good


def at(text):
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def windows(folder, start=None, end=None):
    """The windows that lie wholly inside, oldest first. A line that is not one is passed over and counted."""
    out, bad = [], 0
    for path in sorted(Path(folder).glob("latency.jsonl*")):
        for line in path.read_text(errors="replace").splitlines():
            try:
                w = json.loads(line)
                if w["kind"] != "window":
                    continue
                if (start and at(w["start"]) < start) or (end and at(w["end"]) > end):
                    continue
                out.append(w)
            except (ValueError, KeyError, TypeError):
                bad += 1
    return sorted(out, key=lambda w: w["start"]), bad


def summary(found):
    routes = {}
    for w in found:
        knows = bool(SINCE & w.keys())
        for name, seen in w["routes"].items():
            if not ROUTE.fullmatch(name):
                continue
            r = routes.setdefault(name, {"windows": 0, "p95": [], "locked": 0} | {k: 0 for k in SUMS + WORST} | {"known": True})
            r["windows"] += 1
            r["known"] &= knows
            r["p95"].append(seen["p95_ms"])
            r["locked"] += seen.get("db_lock_max_ms", 0) > WAITED
            for k in SUMS:
                r[k] += seen.get(k, 0)
            for k in WORST:
                r[k] = max(r[k], seen.get(k, 0))
    out = {}
    for name, r in sorted(routes.items()):
        said = {k: (None if k in NEWER and not r["known"] else r[k]) for k in SUMS + WORST}
        out[name] = said | {"slow_per_1000": round(1000 * r["slow"] / r["count"], 2) if r["count"] else 0, "p95_mid_ms": median(r["p95"]), "p95_worst_ms": max(r["p95"]),
                            "lock_ok_share": round(1 - r["locked"] / r["windows"], 4)}
    newer = [w["wal_max_bytes"] for w in found if "wal_max_bytes" in w]
    return {"windows": len(found), "from": found[0]["start"] if found else None, "to": found[-1]["end"] if found else None,
            "minutes": round(sum((at(w["end"]) - at(w["start"])).total_seconds() for w in found) / 60, 1),
            "loop_lags": sum(w["loop_lags_over_slow"] for w in found), "loop_lag_max_ms": max((w["loop_lag_max_ms"] for w in found), default=0),
            "wal_max_bytes": max(newer) if newer and len(newer) == len(found) else None,
            "lines_dropped": sum(w["lines_dropped"] for w in found), "routes": out}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("folder")
    p.add_argument("--from", dest="start", type=at)
    p.add_argument("--to", dest="end", type=at)
    p.add_argument("--against", help="the folder of the time to compare with")
    p.add_argument("--against-from", type=at)
    p.add_argument("--against-to", type=at)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    asked = [("this", a.folder, a.start, a.end)] + ([("against", a.against, a.against_from, a.against_to)] if a.against else [])
    said = {}
    for name, folder, start, end in asked:
        found, bad = windows(folder, start, end)
        said[name] = summary(found) | {"unreadable_lines": bad}
        if not found:
            print(f"{name}: no window lies wholly inside that time", file=sys.stderr)
    if a.json:
        print(json.dumps(said, indent=1))
        return 0 if all(s["windows"] for s in said.values()) else 1
    show = lambda v: "-" if v is None else f"{v:g}" if isinstance(v, float) else str(v)
    for name, s in said.items():
        print(f"{name}: {s['from']} to {s['to']}, {s['windows']} windows, {show(s['minutes'])} minutes, loop lags {s['loop_lags']} (worst {show(s['loop_lag_max_ms'])} ms),"
              f" wal {show(s['wal_max_bytes'])} bytes, lines dropped {s['lines_dropped']}, unreadable {s['unreadable_lines']}")
    keys = ("count", "slow_per_1000", "p95_mid_ms", "p95_worst_ms", "db_lock_max_ms", "lock_ok_share", "db_exec_max_ms", "db_read_max_ms", "gate_max_ms", "sent_bytes", "not_modified")
    print("\nroute\t" + "\t".join(keys))
    for route in sorted({r for s in said.values() for r in s["routes"]}):
        for name, s in said.items():
            r = s["routes"].get(route)
            print(f"{route}{'' if name == 'this' else ' (' + name + ')'}\t" + "\t".join(show(r[k]) if r else "-" for k in keys))
    return 0 if all(s["windows"] for s in said.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
