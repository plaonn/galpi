# Galpi

English · [한국어](README.ko.md)

Galpi is a work conversation prototype for people and AI assistants. Start chatting without creating a task. If the conversation turns into work, attach it to a task so the assistant can pick up the current decision and next action without rereading every conversation.

Galpi's goal is to preserve the flow of conversation without losing track of the work, decisions, and responsibilities that emerge from it. See [the vision and development principles](VISION.md).

## How it works

- **Work view:** see the goal, next action, open questions, and confirmed decisions. Results are submitted for review; the task stays active until the user accepts them.
- **Conversation view:** keep the original messages in one or more threads linked to the task. A decision has a detailed view and a one-line checkpoint, both drawn from the same record.
- **Context retrieval:** `context_get` returns the selected thread’s unacknowledged messages and a compact work summary. Use `evidence_get` to look up specific messages or decisions when you need the original. Acknowledging one thread does not advance another.

The local MCP server uses SQLite and stdio. Its tools cover creating and reviewing work, creating and linking threads, posting and acknowledging messages, recording decisions, and fetching context or evidence.

## Run locally

Python 3.11 or newer. No third-party dependencies are required.

```sh
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
PYTHONPATH=src python3 -m galpi.mcp_server --db /tmp/galpi-local.db
```

To reproduce the synthetic A/B trial:

```sh
PYTHONPATH=src python3 -m galpi.trial \
  --md-out docs/local-trial-report.md \
  --json-out docs/local-trial-result.json
```

See the [local trial report](docs/local-trial-report.md) and [raw results](docs/local-trial-result.json).

## Status

This is a local prototype tested with synthetic data. It is **not connected to ChatGPT Dot**. The trial measures how much data the MCP server returns; it does not measure a Dot session’s total input tokens. The stdio server is for local testing, not an authenticated multi-user service.

[MIT](LICENSE)
