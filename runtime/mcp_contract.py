"""Offline MCP contract snapshots. No service, credentials or database needed."""

import asyncio
import hashlib
import json
import sys


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def snapshot():
    from server import build

    server = build(None, None, None)
    tools = asyncio.run(server.list_tools())
    by_name = {t.name: t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools}
    if len(by_name) != len(tools):
        raise ValueError("duplicate tool name")
    return {"tools": by_name, "instructions": server.instructions}


def fingerprints(snapshot):
    return {key: digest(value) for key, value in snapshot.items()}


MISSING = object()
CLASSES = ("unchanged", "description", "additive", "breaking")


def changes(old, new, path=()):
    """Keep exact differences. Only known safe shapes qualify as structural additions."""
    if old is not MISSING and new is not MISSING and canonical(old) == canonical(new):
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys()):
            yield from changes(old.get(key, MISSING), new.get(key, MISSING), (*path, key))
        return
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (left, right) in enumerate(zip(old, new)):
            yield from changes(left, right, (*path, index))
        return
    kind = "breaking"
    if path == ("instructions",) or (
        len(path) >= 3 and path[-1] == "description"
        and (len(path) == 3 or path[2] in ("inputSchema", "outputSchema"))
        and path[-2] not in ("properties", "$defs")
        and all(v is MISSING or isinstance(v, str) for v in (old, new))
    ):
        kind = "description"
    elif old is MISSING and path[0] == "tools" and (
        len(path) == 2 or (len(path) == 5 and path[2:4] == ("inputSchema", "properties"))
        or (len(path) in (4, 5) and path[2:4] == ("inputSchema", "$defs"))
    ):
        # A new required field also changes 'required', which is breaking.
        kind = "additive"
    entry = {"path": list(path), "class": kind}
    if old is not MISSING:
        entry["old"] = old
    if new is not MISSING:
        entry["new"] = new
    yield entry


def compare(old, new, *, semantics=()):
    """A wire comparison cannot infer behavior. Supply known semantic changes explicitly."""
    delta = list(changes(old, new))
    for name in sorted(set(semantics)):
        if name not in old["tools"] and name not in new["tools"]:
            raise ValueError("unknown tool for semantic review")
        delta.append({"path": ["tools", name], "class": "breaking", "reason": "semantics"})
    severity = max((CLASSES.index(d["class"]) for d in delta), default=0)
    return {"old": fingerprints(old), "new": fingerprints(new), "class": CLASSES[severity],
            "contract_review_required": bool(delta), "changes": delta}


if __name__ == "__main__":
    if len(sys.argv) == 1:
        result = snapshot()
    elif len(sys.argv) >= 3:
        with open(sys.argv[1]) as before, open(sys.argv[2]) as after:
            result = compare(json.load(before), json.load(after), semantics=sys.argv[3:])
    else:
        sys.exit("usage: mcp_contract.py [OLD.json NEW.json [SEMANTIC_TOOL ...]]")
    print(canonical(result))
