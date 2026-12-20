"""Minimal MCP JSON-RPC 2.0 stdio server for galpi prototype."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, TextIO

from .models import DECISION_STATUSES
from .store import DEFAULT_EVIDENCE_MAX_ITEMS, GalpiError, GalpiStore, ValidationError

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {
    "name": "galpi-context-prototype",
    "version": "0.1.0",
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "work_upsert",
        "description": "Create or update a work card (works may exist without any conversation).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_id": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "next_action": {"type": "string"},
                "open_questions": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "work_transition",
        "description": (
            "Transition work status: submit keeps work active until user accept; "
            "accept resolves/deactivates; reopen sets open."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["work_id", "action"],
            "properties": {
                "work_id": {"type": "string"},
                "action": {"type": "string", "enum": ["submit", "accept", "reopen"]},
                "summary": {"type": "string"},
                "note": {"type": "string"},
                "actor": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "works_list",
        "description": "List works with compact status only (active works by default; no message bodies).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_accepted": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "thread_open",
        "description": "Start a new conversation thread. work_id is optional so conversations can start without a work card.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "work_id": {"type": ["string", "null"]},
                "title": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "thread_link",
        "description": "Link an existing conversation thread to a work (or pass work_id=null to unlink).",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id", "work_id"],
            "properties": {
                "thread_id": {"type": "string"},
                "work_id": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "message_post",
        "description": "Append a new conversation message routed strictly to the explicitly given thread_id.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id", "role", "content"],
            "properties": {
                "thread_id": {"type": "string"},
                "role": {"type": "string"},
                "content": {"type": "string"},
                "client_msg_id": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "messages_ack",
        "description": "Acknowledge processed messages up to upto_seq (inclusive) for a thread.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id", "upto_seq"],
            "properties": {
                "thread_id": {"type": "string"},
                "upto_seq": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "decision_upsert",
        "description": (
            "Create or update a single decision checkpoint record and return both "
            "the detailed conversation view and compact one-line work view derived from it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "string"},
                "work_id": {"type": ["string", "null"]},
                "thread_id": {"type": ["string", "null"]},
                "title": {"type": "string"},
                "status": {"type": "string", "enum": list(DECISION_STATUSES)},
                "summary": {"type": "string"},
                "rationale": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
                "source_message_ids": {"type": "array", "items": {"type": "string"}},
                "decided_by": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "context_get",
        "description": (
            "Get compact scoped context: linked work's approved decisions (1-line), "
            "next_action, open_questions, and only unacknowledged new messages for the selected thread. "
            "Read-only; does not ack messages."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": ["string", "null"]},
                "work_id": {"type": ["string", "null"]},
                "view": {
                    "type": "string",
                    "enum": ["compact", "thread_detail"],
                    "default": "compact",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "evidence_get",
        "description": "Bounded lookup of raw message/decision evidence strictly by explicit IDs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_ids": {"type": "array", "items": {"type": "string"}},
                "decision_ids": {"type": "array", "items": {"type": "string"}},
                "max_items": {
                    "type": "integer",
                    "minimum": 1,
                    "default": DEFAULT_EVIDENCE_MAX_ITEMS,
                },
                "max_chars_per_item": {"type": ["integer", "null"], "minimum": 1},
            },
            "additionalProperties": False,
        },
    },
]

_TOOL_ALLOWED_ARGS: dict[str, set[str]] = {
    tool["name"]: set(tool["inputSchema"]["properties"].keys()) for tool in TOOL_DEFINITIONS
}


class GalpiMcpServer:
    """Minimal JSON-RPC 2.0 MCP server dispatching to GalpiStore."""

    def __init__(self, store: GalpiStore) -> None:
        self.store = store

    def _dispatch_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in _TOOL_ALLOWED_ARGS:
            raise ValidationError(f"unknown tool: {name}")
        unknown = sorted(set(arguments.keys()) - _TOOL_ALLOWED_ARGS[name])
        if unknown:
            raise ValidationError(f"unexpected arguments for {name}: {', '.join(unknown)}")

        handler = getattr(self.store, name)
        return handler(**arguments)

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
            }

        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message

        if not isinstance(method, str):
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32600, "message": "Missing method"},
            }

        if method == "notifications/initialized":
            return None

        if is_notification:
            return None

        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "params must be an object"},
            }

        if method == "initialize":
            client_version = params.get("protocolVersion")
            negotiated = client_version if isinstance(client_version, str) else MCP_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": TOOL_DEFINITIONS},
            }

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            if not isinstance(tool_name, str) or not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32602,
                        "message": "tools/call requires string 'name' and object 'arguments'",
                    },
                }
            try:
                payload = self._dispatch_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
                        ],
                        "structuredContent": payload,
                        "isError": False,
                    },
                }
            except GalpiError as exc:
                err_payload = {"error": type(exc).__name__, "message": str(exc)}
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}
                        ],
                        "structuredContent": err_payload,
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                response: dict[str, Any] | None = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            else:
                response = self.handle_message(request)

            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
                out_stream.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run minimal galpi MCP JSON-RPC 2.0 stdio server.")
    parser.add_argument(
        "--db",
        default=":memory:",
        help="Path to isolated SQLite database file (default: :memory:).",
    )
    args = parser.parse_args(argv)

    with GalpiStore(args.db) as store:
        server = GalpiMcpServer(store)
        server.serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
