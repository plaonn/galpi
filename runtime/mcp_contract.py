"""Offline MCP contract snapshots. No service, credentials or database needed."""

import asyncio
import hashlib
import json
import re
import sys


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


CONTRACT_DIGEST_PREFIX = "도구 계약 다이제스트: "
CONTRACT_DIGEST_PLACEHOLDER = "<contract-digest>"
CONTRACT_DIGEST_PATTERN = re.compile(rf"{re.escape(CONTRACT_DIGEST_PREFIX)}([0-9a-f]{{64}})")
_NORMALIZE_DIGEST_PATTERN = re.compile(
    rf"{re.escape(CONTRACT_DIGEST_PREFIX)}(?:[0-9a-f]{{64}}|{re.escape(CONTRACT_DIGEST_PLACEHOLDER)})"
)

# Pinned normalized digest of the current tool contract, embedded as constant text in inbox's
# registered description. Callers with stale tool registrations (either a mismatched digest or
# no marker at all) compare it against inbox()["tool_contract"]["digest"] to detect drift.
# Updating any tool definition requires updating this pin; tests fail otherwise.
PINNED_TOOL_CONTRACT_DIGEST = "e0e87f3751517535c7f567d1023484893766dab8c2553ab6d345b7427f20aa1b"


def format_contract_marker(value=PINNED_TOOL_CONTRACT_DIGEST):
    return f"{CONTRACT_DIGEST_PREFIX}{value}"


def extract_contract_digests(description):
    if not isinstance(description, str):
        return []
    return CONTRACT_DIGEST_PATTERN.findall(description)


def tool_definitions(tools):
    by_name = {t.name: t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools}
    if len(by_name) != len(tools):
        raise ValueError("duplicate tool name")
    return by_name


def normalize_tool_definitions(definitions):
    """Replace only the self-referential digest marker in inbox's description with a placeholder."""
    inbox = definitions.get("inbox")
    if not isinstance(inbox, dict) or not isinstance(inbox.get("description"), str):
        return definitions
    description = inbox["description"]
    normalized_description, count = _NORMALIZE_DIGEST_PATTERN.subn(
        f"{CONTRACT_DIGEST_PREFIX}{CONTRACT_DIGEST_PLACEHOLDER}",
        description,
        count=1,
    )
    if not count or normalized_description == description:
        return definitions
    return {**definitions, "inbox": {**inbox, "description": normalized_description}}


def normalized_tool_digest(definitions):
    return digest(normalize_tool_definitions(definitions))


def inbox_contract(tools):
    """Identifies the running tool contract so callers with stale registrations can detect drift."""
    definitions = tool_definitions(tools)
    return {"digest": normalized_tool_digest(definitions), "tool_names": sorted(definitions)}


def snapshot():
    from server import build

    server = build(None, None, None)
    tools = asyncio.run(server.list_tools())
    return {"tools": tool_definitions(tools), "instructions": server.instructions}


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
