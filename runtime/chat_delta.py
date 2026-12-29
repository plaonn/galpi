"""Bounded, optional deltas between already-authorized conversation answers.

The server always builds the current answer and checks the session first. A missing
base, oversized entry, restart, or inefficient patch simply returns a full answer.
"""

from collections import OrderedDict
import json


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class ChatDeltas:
    def __init__(self, limit=8_000_000):
        self.limit = limit
        self.size = 0
        self.entries = OrderedDict()

    def answer(self, path, previous, tag, value, body):
        key = (path, previous)
        old = self.entries.get(key)
        patch = None
        if old is not None:
            self.entries.move_to_end(key)
            before = json.loads(old)
            old_messages = {m["id"]: m for m in before.get("messages", [])}
            messages = value.get("messages", [])
            if all("id" in m for m in messages):
                changed = {k: v for k, v in value.items() if k != "messages" and (k not in before or encode(before[k]) != encode(v))}
                removed = [k for k in before if k not in value]
                delta = {"set": changed, "remove": removed,
                         "messages": {"order": [m["id"] for m in messages],
                                      "set": [m for m in messages if m["id"] not in old_messages or encode(old_messages[m["id"]]) != encode(m)]}}
                candidate = encode(delta)
                if len(candidate) < len(body):
                    patch = candidate
        fresh = (path, tag)
        prior = self.entries.pop(fresh, None)
        if prior is not None:
            self.size -= len(prior)
        if len(body) <= self.limit:
            while self.entries and self.size + len(body) > self.limit:
                _, removed = self.entries.popitem(last=False)
                self.size -= len(removed)
            self.entries[fresh] = body
            self.size += len(body)
        return patch
