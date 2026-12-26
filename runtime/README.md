# Galpi runtime

This directory contains the web UI, HTTP MCP server, SQLite stores, file journal, backup tools and synthetic tests. Start with the [vision](../VISION.md). The [original stdio prototype](../README.md#original-stdio-prototype) is a separate experiment. Never point either program at the other's data directory.

Use Python 3.13.14 in a dedicated environment. From the repository root, install `runtime/requirements.txt` for the service. The actual server entry point is `python runtime/server.py --data DIR serve --host-name HOST --require-card-order v1`. It listens on loopback. The browser needs an HTTPS origin and a secure cookie. The MCP endpoint is `/mcp`. Opening a data directory can initialize or upgrade it. For a local trial use the disposable fixtures in the checks below.

## Configuration

Keep all data outside the checkout. Both `admin.py` and `server.py` require an explicit `--data`. The record, consent and appearance stores retain their filenames (`handoff.sqlite3`, `oauth.sqlite3`, `looks.sqlite3`). Preserve the existing journal, key and independent checkpoint paths together. Never use a live data directory, mirror, login, external account or backup as a test fixture.

| Setting | Purpose |
| --- | --- |
| `GALPI_PORT`, `GALPI_SERVER_NAME` | Defaults are `8000` and `galpi`. An explicit `--port` wins. |
| `GALPI_CHATGPT_ORIGIN`, `GALPI_CLAUDE_ORIGIN` | Trusted HTTPS callback origins, without a path. Each dynamic registration route requires its own configured origin and matching callback path. |
| `GALPI_MOBILE_CLIENT`, `GALPI_MOBILE_CALLBACK` | Exact preissued client label and full HTTPS redirect URL. The default label is `Mobile`. A missing URL disables this registration type. |
| `GALPI_LOGIN_COOKIE` | Login proxy cookie prefix. Defaults to `__Host-galpi_login`. The browser session cookie is separate. |
| `GALPI_MOBILE_DIAG_UNTIL` | Optional UTC expiry for short-lived, redacted diagnostics. Disabled by default. |
| `GALPI_LARK_ALIAS`, `GALPI_SPRUCE_ALIAS` | Optional existing palette labels for the neutral and green palettes in `brands.json`. |
| `GALPI_AGE_BIN`, `GALPI_BACKUP_HOST` | Optional path to age and explicit SSH alias for a pull. A remote pull also requires `--remote-dir`. |
| `GALPI_VERSION_FILE`, `GALPI_VERSION_HISTORY_FILE` | Optional paths to launch-fixed version metadata JSON and append-only deployment history JSONL (`--version-file` / `--version-history-file` override). When omitted, the server starts normally and reports `status="unknown"` without reading `git` or `main`. |
| `GALPI_BUILD_ID`, `GALPI_COMMIT_SHA`, `GALPI_PREVIOUS_SHA`, `GALPI_INCLUDED_PRS`, `GALPI_DEPLOY_STARTED_AT`, `GALPI_DEPLOY_SUCCEEDED_AT`, `GALPI_ROLLBACK`, `GALPI_OCI_VERSION`, `GALPI_OCI_REVISION`, `GALPI_OCI_DIGEST` | Optional explicit launch environment injection when `GALPI_VERSION_FILE` is not used. Public OCI metadata is independent and never fabricated. See [version and reconciler contract](../docs/version-and-reconciler.md). |

The server and administrative commands must agree on these settings. Supply any existing client label, exact approved callback, login cookie prefix, port and integration name externally before attempting compatibility testing. Never infer them from a request. OAuth remains optional. Its private mode-0600 configuration contains the base origin, loopback login check, owner, assistant list and optional preissued entries. Test origins such as `https://chatgpt.example` are inert placeholders.

## Upgrading an existing installation

The consent, appearance, journal and backup formats are unchanged. The record store gains one table, `said`, by which a message sent again is recognised. It is made at the first start; the program from before it reads and writes the records and leaves it alone. Deployment values that were built into earlier private builds are now settings, so supply them before the first start. A missing value refuses the affected sign-in route or command.

- Pass `--data` to `admin.py` and `server.py`, and set `GALPI_PORT` if the previous port is not `8000`.
- Set the ChatGPT and Claude origins, the preissued client label and callback, and the login cookie prefix to the values the existing registrations use. `oauth.json` must name the same preissued label. A changed cookie prefix or callback ends that sign-in path.
- Set `GALPI_LARK_ALIAS` and `GALPI_SPRUCE_ALIAS` to the labels already stored in `brands.json`. Unknown labels show the default appearance.
- Pass `--host` to `pull_backups.py` or set `GALPI_BACKUP_HOST`, including in scheduled jobs.
- Point to age with `GALPI_AGE_BIN`. Diagnostics use `GALPI_MOBILE_DIAG_UNTIL`.

Server installation files, proxy settings, service units and restore scripts are not part of this repository.

## How open screens hear of changes, and stopping

A screen that is looked at keeps one `GET /api/wait?v=` request open. The server answers it when something has been committed, or after 25 seconds, with a version number and nothing else; the screen then asks for its data as before. It needs the owner's session, checked again when it is answered. At most 32 such requests wait at once, and further ones get 503.

- A proxy in front must allow a request that stays silent for 25 seconds and must not hold back its response. Without that, or with an older server, screens go back to asking every 3 to 10 seconds.
- Each visible window holds one connection. Over HTTP/1.1 a browser allows about six to one origin, so serve the origin over HTTP/2 where many windows are kept open.
- What another process writes to the data directory is not announced. Screens still ask for everything every 30 seconds.
- On SIGTERM waiting requests are answered at once. Uploads and writes under way are finished first and the server sets no time limit on them, so the service manager's stop timeout is what bounds a stop.

## Branch steps and task compatibility

Every task in a branch has one current home in `step_homes`, keyed by task ID. A step may own several tasks. `tasks.chat` remains the conversation pointer for older clients, history, access checks and movement. Base conversations retain direct tasks, and work without a conversation remains unplaced. Moving a task changes its home in the same transaction. The existing handoff rules determine whether the entire branch follows or the task returns to a base conversation.

- `read_steps` returns `owned_tasks` separately from the optional `task` reference. Multiple steps may refer to the same task. A reference retains its original `linked_chat` when work moves.
- The branch assistant uses the latest version with `change_steps`. Use `own` to group a task under another step in the same branch. Move all members before removing a step. A task arriving without a specified step gets a one-task default. An empty untouched default retires when that task leaves.
- Equal `sequence` numbers run in parallel. The earliest unfinished group determines `current_sequence`. Finish or drop earlier steps before explicitly starting or completing later ones. Existing task turns and reviews continue independently. Defaults and legacy references reflect task progress until customized. Recording a status never accepts, cancels or reopens work.
- Initialization backfills all branch tasks after legacy conversation placement, including closed and archived records. The 30-change request bound does not limit membership or list size. Changes to membership advance the list version. Reread on a stale write.
- A screen left open across the upgrade does not know `dropped` and would stop updating. The web answer for a conversation shows such a step as `stopped` unless the request sends `X-Step-Homes: 1`, as the current screen does. The record and the assistant tools keep `dropped`.

**Rollback boundary.** Schema changes for membership and the backfill commit together. On failure, correct the cause and retry initialization. For a binary downgrade, stop writers and preserve a consistent snapshot before changing versions. Earlier servers cannot maintain membership, parallel order or dropped status. Keep the upgraded copy and reconcile any later writes before restoring a pre-upgrade snapshot. Avoid mixed-version writers. Old client calls against the new server and a server downgrade have different compatibility guarantees.

## Verification

Use a fresh environment with `runtime/requirements-test.txt`, OpenSSL and age/age-keygen 1.4.0 for the focused checks. Run commands from the repository root.

```sh
python scripts/check.py focus
python scripts/check.py plan
```

The first command exercises the actual server subprocess, MCP initialization and tool fingerprints, host rejection, identity, web access, review, attachment isolation, older SQLite shapes and disposable encrypted recovery. The second imports tests and counts unique test IDs without running them. Python tests get an isolated home, temporary files, synthetic settings and a loopback-only socket audit hook inherited by Python subprocesses. This hook does not isolate native programs. Use an offline container for the full matrix.

## Linux CI matrix

Pull requests run this matrix through [the workflow](../.github/workflows/regression.yml) and [its test image](../.github/ci/Dockerfile). The `regression` check passes only when every job does. The steps below describe the same setup for another runner.

1. Pin the reviewed Git commit, runner image digest, Python 3.13.14, age 1.4.0, OpenSSL and Korean fonts. Use Linux x86-64. Install with `python -m pip install --only-binary=:all: --require-hashes -r runtime/requirements-linux.lock`. Set `PLAYWRIGHT_BROWSERS_PATH` to a dedicated absolute directory in the image, then run `python -m playwright install --with-deps chromium webkit` during the build. The pinned Playwright package selects the browser revisions.
2. Run tests as an unprivileged user in disposable containers with only loopback networking, `CI=true`, no credentials or user state, a read-only source tree and writable temporary storage. Keep the same browser path. Run `python scripts/check.py plan` before fan-out.
3. Run `python scripts/check.py JOB` once per row or listed shard. Bound concurrency on the runner. Fail on import errors, empty shards, skipped tests or test failures. Preserve the existing prototype job if already present.

| Job | Coverage |
| --- | --- |
| `prototype` | Original `PYTHONPATH=src python -W error -m unittest discover -s tests -v` suite |
| `core` | Store, conversations, ownership, contracts and review |
| `http` | MCP, registration, OAuth, access control, attachments and web routes |
| `recovery` | Journal, recovery and synthetic backup round trips |
| `browser-0`, `browser-1`, `browser-2`, `browser-3` | Chromium and WebKit tests split by SHA-256 of the test ID, including browser cases in mixed modules |

Checks that need earlier program versions or deployment files are not in this tree:

- Running an earlier program against newer records, or an earlier page against the current server and the reverse. Reopening a populated copy with the current program is covered.
- Upload size limits at the reverse proxy. The server's own limits are covered.
- A packaged restore script. The restore command line, including refused keys that are never echoed, is covered.

The matrix covers the tests in this tree. It does not certify reverse proxy configuration, installed service units, rollback against historical binaries, external identity providers or a live upgrade. Keep those checks separate. A matching tool fingerprint does not establish identical instructions or behavior.

Regenerate the lock inside `runtime/` with `uv pip compile --python-version 3.13.14 --python-platform x86_64-unknown-linux-gnu --only-binary :all: --generate-hashes --no-header --no-annotate requirements-test.txt -o requirements-linux.lock`. Review the lock and MCP snapshots together.
