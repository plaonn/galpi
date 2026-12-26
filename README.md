# Galpi

English · [한국어](README.ko.md)

Galpi keeps conversations, tasks, decisions and review together while preserving who said what and who is responsible. See [the vision and development principles](VISION.md).

The [Galpi runtime](runtime/README.md) serves the web workspace and 38 MCP tools over HTTP. Start there for product development, configuration and [synthetic checks](runtime/README.md#verification).

## Original stdio prototype

The examples and measurements below describe the independent prototype under `src/galpi`. It uses its own database and protocol.

### How it works

- **Work view:** see the goal, next action, open questions, and confirmed decisions. Results are submitted for review; the task stays active until the user accepts them.
- **Conversation view:** keep the original messages in one or more threads linked to the task. A decision has a detailed view and a one-line checkpoint, both drawn from the same record.
- **Context retrieval:** `context_get` returns the selected thread’s unacknowledged messages and a compact work summary. Use `evidence_get` to look up specific messages or decisions when you need the original. Acknowledging one thread does not advance another.

The local MCP server uses SQLite and stdio. Its tools cover creating and reviewing work, creating and linking threads, posting and acknowledging messages, recording decisions, and fetching context or evidence.

### Run locally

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

### Status

The local prototype trial uses synthetic data. It measures MCP response size. It does not measure a connected assistant’s total input tokens. Use the stdio server only for local testing.

[MIT](LICENSE)
