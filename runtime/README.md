# Galpi runtime

This directory contains the web UI, HTTP MCP server, SQLite stores, file journal, backup tools and synthetic tests. Start with the [vision](../VISION.md). The [original stdio prototype](../README.md#original-stdio-prototype) is a separate experiment. Never point either program at the other's data directory.

`read_chat` reports when earlier messages were omitted, counting at most the latest 2,000 of them (`at_least` beyond that). `look_back` reads recorded choices, answered questions, finished work, or bounded searches of one conversation. It never marks messages read; user messages not yet delivered to the assistant are counted rather than exposed. Its cursors apply only to the same conversation, reader and query and expire on server restart. The web conversation shows a compact context line and loads its pages only when opened. These historical records are not present permission or instructions; later user words may differ. Search answers, and lists with words said after an item, carry a short `note` saying so: finding nothing is not evidence that nothing was decided or changed.

Nothing of this is stored: every call derives it from the records. There is no new table, column or record. One partial index is added to the existing `messages` table, `messages_contact` on `(chat, contact, sender) WHERE contact IS NOT NULL`, without which every `read_chat` that omits earlier messages would walk the whole conversation. It is built once, on the first open (on synthetic data about 2 ms for 20,000 messages, 20 ms for 200,000 and 0.1 s for a million), and adds to writes only for messages that carry a question or notice. Going back to older code needs no step: it opens the file, reads and writes it, and keeps the index up. A task that was moved leaves behind what was chosen and written while it was there; one that went to another assistant by reassignment or succession takes its choices along, as on the screen. A finished task's value is its assistant's result only: one handed back, taken back or reopened is not shown as the result. An item's `message` holds the words themselves. `near`, given only where there is none, is a place to read the talk of that time; a base conversation leaves it out when the task has changed hands since, because the talk may be elsewhere. The screens' `look_back` requests are served one at a time and answered 503 with `Retry-After` when busy.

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
| `GALPI_LATENCY_DIR` | Optional folder for the local [latency record](#latency-record). Disabled by default. |
| `GALPI_AGE_BIN`, `GALPI_BACKUP_HOST` | Optional path to age and explicit SSH alias for a pull. A remote pull also requires `--remote-dir`. |
| `GALPI_VERSION_FILE`, `GALPI_VERSION_HISTORY_FILE` | Optional paths to launch-fixed version metadata JSON and append-only deployment history JSONL (`--version-file` / `--version-history-file` override). When omitted, the server starts normally and reports `status="unknown"` without reading `git` or `main`. |
| `GALPI_BUILD_ID`, `GALPI_COMMIT_SHA`, `GALPI_PREVIOUS_SHA`, `GALPI_INCLUDED_PRS`, `GALPI_DEPLOY_STARTED_AT`, `GALPI_DEPLOY_SUCCEEDED_AT`, `GALPI_ROLLBACK`, `GALPI_OCI_VERSION`, `GALPI_OCI_REVISION`, `GALPI_OCI_DIGEST` | Optional explicit launch environment injection when `GALPI_VERSION_FILE` is not used. Public OCI metadata is independent and never fabricated. See [version and reconciler contract](../docs/version-and-reconciler.md). |

The server and administrative commands must agree on these settings. Supply any existing client label, exact approved callback, login cookie prefix, port and integration name externally before attempting compatibility testing. Never infer them from a request. OAuth remains optional. Its private mode-0600 configuration contains the base origin, loopback login check, owner, assistant list and optional preissued entries. Test origins such as `https://chatgpt.example` are inert placeholders.

## Latency record

Set `GALPI_LATENCY_DIR` to an absolute path outside the data directory to see where slow requests spend their time. The parent folder must exist and the service user must be able to write there. Without the setting nothing is timed or written. With a path that cannot be used, the service starts and says that recording is off. Removing the setting and restarting turns it off. An older program ignores it.

The folder holds `latency.jsonl` and up to three rotated files of at most 1 MB each, mode 0600. Nothing is sent anywhere. Times are UTC and durations are in milliseconds, measured on the monotonic clock.

| `kind` | When | What it holds |
| --- | --- | --- |
| `slow` | A request took 1 second or more of its own time | `start`, `end`, `pid`, `route`, `method`, `status`, `outcome`, `active_ms`, `total_ms`, `wait_ms`, the steps below |
| `loop_lag` | The event loop answered 1 second or more late | `end`, `lag_ms`, `inflight` |
| `window` | Every 5 minutes with traffic, and at a clean stop | Per route: `count`, `slow`, `errors`, `p50_ms`, `p95_ms`, `max_ms`, the largest wait, lock, execution, read and gate times, `db_tx` and `db_reads`, `sent_bytes` and `not_modified`. A figure that is 0 is left out. Also the largest loop lag, `wal_max_bytes` and how many lines were left out |

`route` is one of a closed set: a screen call (`api_GET_chats`), an MCP tool (`mcp_tool_inbox`) or a fixed category such as `wait` or `login`. No path, query, header, cookie, user or assistant name, message, tool argument, error text or traceback is recorded.

- `wait_ms` is the time `GET /api/wait` was asked to hold the request. It is left out of `active_ms`, the slow threshold and the percentiles.
- `recv_ms` is time waiting for the request body, so a slow upload shows here. `to_response_ms` runs until the response starts and `send_ms` from there to its end.
- `auth_ms` is finding who the token belongs to and may contain database steps. `queue_ms` is waiting for a thread (screen calls and MCP tools; for a tool this includes the tools ahead of it). `encode_ms` is making the response.
- `db_open_ms`, `db_lock_ms` (waiting to write), `db_exec_ms`, `db_commit_ms` and `db_read_ms` are summed over a request's transactions in the record and sign-in stores. A read's lock wait is inside `db_read_ms`. `db_failed` names the step where SQLite raised.
- `gate_ms` is waiting for a turn to read, where reading is limited. `db_reads` counts transactions that only read and `db_tx` those that may write. `sent_bytes` is what the answer held after packing, without its headers, and `not_modified` counts answers of 304.
- `wal_bytes` is the largest write-ahead log a request met in the record store, looked at before its connection closed: the last connection to close empties the file. What is written outside a request is not looked at.
- MCP tools run on a thread, one at a time in the order they came. A tool that waits for a lock or the disk holds up the tools behind it, which shows as their `queue_ms`, but not screens or other requests. Finding who a token belongs to and the `/records` pages still run on the event loop: what holds that up waits before it can be timed, so look for a `loop_lag` line or a `loop_lag_ms` on a slow line.
- A failed MCP tool call answers 200, so `errors` counts it only if SQLite raised.

Percentiles are the top of the histogram step they fall in. At most 120 `slow` and `loop_lag` lines are written per window; all requests are still counted. A request still running when the process is killed leaves nothing. To compare with host metrics sampled every 30 seconds, round `start` and `end` down to 30 seconds. Time spent in the proxy or on the network is not measured.

`python scripts/latency_report.py FOLDER --from TIME --to TIME` sums up such a folder, and `--against` sets another stretch of time beside it. It only reads these files. Compare stretches with a similar number of requests, a day or more each, and set apart the ones in which the host itself was short of memory or disk. A figure from before a program recorded it is shown as missing.

## Reading for the screens

Message and card references can use a bounded, owner-session-only title lookup for at most 32 task or watch IDs in the confirmed conversation. It returns titles only for that conversation's registered, visible assistant: the task's worker, or both the watch requester and its latest run owner, must match. Other IDs get no entry. The screen keeps the original text, and a view change discards an outstanding answer. `runs_by_watch` is created on store initialization so the latest run can be found without scanning the runs table; the index adds initialization and write cost and does not change records or history.

The first screen, a conversation and a task are read from a snapshot that never waits for a write and holds none up. A write that was answered before the request arrived is always in it; one that is still under way is not, and the screen asks again when it is told of it. What has to be settled first, such as a deadline that passed, is looked for in the same snapshot, and only then is a write made.

One such read runs at a time, the others wait their turn: a conversation first, then a task, then the list, but whoever has waited 2 seconds goes before all who came later. Requests of the screens are answered 503 with `Retry-After` after 10 seconds of waiting, or at once when 16 are waiting already. MCP tools and everything that is written take no turn. The numbers are in `turns.py`.

The list is kept in memory as it was last made and given again to whoever may see it, while nothing was written since, the registered assistants are the same and no moment has passed at which the same records would be told differently. It is never older than 10 seconds, because what a program beside the server writes is not noticed otherwise. Signing in is looked at for every request. See `kept.py`.

## Upgrading an existing installation

Existing consents stay valid and the journal and backup formats are unchanged. The record store gains `said`, by which a message sent again is recognised, and `hidden_turns`; the files of connections and appearance gain tables too ([How assistants look](#how-assistants-look)). They are made at the first start; the program from before reads and writes the records and leaves them alone. Deployment values that were built into earlier private builds are now settings, so supply them before the first start. A missing value refuses the affected sign-in route or command.

- Pass `--data` to `admin.py` and `server.py`, and set `GALPI_PORT` if the previous port is not `8000`.
- Set the ChatGPT and Claude origins, the preissued client label and callback, and the login cookie prefix to the values the existing registrations use. `oauth.json` must name the same preissued label. A changed cookie prefix or callback ends that sign-in path.
- Set `GALPI_LARK_ALIAS` and `GALPI_SPRUCE_ALIAS` to the labels already stored in `brands.json`. Unknown labels show the default appearance.
- Pass `--host` to `pull_backups.py` or set `GALPI_BACKUP_HOST`, including in scheduled jobs.
- Point to age with `GALPI_AGE_BIN`. Diagnostics use `GALPI_MOBILE_DIAG_UNTIL`.

Server installation files, proxy settings, service units and restore scripts are not part of this repository.

## Inbox webhooks

An `inbox.changed` event is a prompt to read the inbox. A 2xx acknowledges receipt. A 410 or 413 ends just that delivery. Other failures retry the same event with a fresh signing timestamp and signature after 30 seconds, 2 minutes, 10 minutes, 30 minutes, 1 hour and 2 hours. Three workers serve subscriptions. A connection failure, timeout, 429 or 5xx stops that subscription for the pass and puts it after the others next time. Each HTTPS request has ten seconds in all, name lookup included. A lookup that hangs cannot be stopped, so its thread is left behind and sends nothing later. Until it returns, new requests to that host are held back, as are all requests while 32 request threads are running. A delivery takes its place and thread before it opens the write transaction, so other writes do not wait for a thread, and checks there that what it planned still holds. A held-back one writes nothing, uses no attempt and waits as it was. Stopping the server does not wait for a pass.

One hour after delivery ends, each subscription gets at most one further signal per outstanding item. Unanswered messages, untaken turns, overdue checks and results unseen in the inbox qualify. One new event covers the eligible items together. Its pointer stays on the oldest item through retries, even when another member is the only one still waiting. Always read the inbox for current work. Link counts are unchanged. A subscription that expired and is resumed keeps its reminders; unsubscribing or revoking the assistant ends them.

The record store adds `outbox.ended`, `outbox.reminder`, `reminders` and `recovery_notice.gone`. Old completed deliveries start their hour when first observed still outstanding. Each attempt commits its retry budget before sending. A crash after that commit may spend an attempt, and losing the result can repeat the same ID within the seven attempts. The last reservation closes the budget even on a crash. Recovery notices retain their separate rule of stopping on an uncertain outcome. A 410 excludes that subscription for that notice only; the notice waits for another one, asked again or new, which gets every retry.

Stop writers before a binary rollback. Older servers can deliver originals and ignore the added state. They retain their former 410 and retry behavior, cannot send reminders or honor recovery refusals, and may delete a subscription on 410. Returning to this version preserves recorded groups for surviving subscriptions. Never run mixed writers.

## How open screens hear of changes, and stopping

A screen that is looked at keeps one `GET /api/wait?v=` request open. The server answers it when something has been committed, or after 25 seconds, with a version number and nothing else; the screen then asks for its data as before. It needs the owner's session, checked again when it is answered. At most 32 such requests wait at once, and further ones get 503.

- A proxy in front must allow a request that stays silent for 25 seconds and must not hold back its response. Without that, or with an older server, screens go back to asking every 3 to 10 seconds.
- Each visible window holds one connection. Over HTTP/1.1 a browser allows about six to one origin, so serve the origin over HTTP/2 where many windows are kept open.
- What another process writes to the data directory is not announced. Screens still ask for everything every 30 seconds.
- On SIGTERM waiting requests are answered at once. Uploads and writes under way are finished first and the server sets no time limit on them, so the service manager's stop timeout is what bounds a stop.

## The record store's open connection

From its first read the server keeps one connection to `handoff.sqlite3` open for reading, so `handoff.sqlite3-wal` and `handoff.sqlite3-shm` stay beside the file while it runs.

- The file alone can be behind what was answered as saved. Copy a running server with `backup_files.py`, never by copying `handoff.sqlite3`.
- Put another database file in its place only with the server stopped. A log left beside it would be read into the new file.
- Usually about once a minute, after the settling of overdue watches, the server tries to empty the log without waiting for a read or write under way, so that deleted or shortened words do not stay in it. A busy loop can delay the next try to nearly two minutes; slow deliveries or a busy database can delay it longer. A minute without writes writes nothing. A restored copy that awaits confirmation is left alone.
- A normal stop waits up to 5 seconds for the background loop, closes the connection and removes both files. After a kill they stay and the next start reads the log.
- If background work does not finish within 5 seconds, the server stops without waiting for it; records already answered as saved remain, and any remaining log is read at the next start.

## Explicit user branch completion

`GET /api/completion/H-N` previews unanswered messages, questions and active work with a branch-scoped witness, including whether its assistant is registered. The owner session and the existing same-origin JSON write checks protect `POST /api/completion/H-N`; completion requires the returned version and witness, and resume requires the completion event's version. Concurrent branch activity or a newer completion rejects a stale request. Other branches' activity does not invalidate the preview. The completion write does not settle overdue watches or reconcile unrelated tasks. The UI asks the user before completing and keeps pending work, questions, permissions and reviews intact.

Completion and resume are append-only events (`사용자 갈래 완료`, `사용자 갈래 재개`); a meaningful arrival records `새 소식으로 갈래 재개`. New legacy archive transitions also record `기존 보관 상태 변경`, so an older tab cannot undo a completion across an archive/reopen cycle. Event IDs provide concurrency evidence even when timestamps match. `completion` in user and assistant branch views is independent of the existing `archived` field: existing `archived_at` and old archive history are not converted to completion. Legacy user archive/reopen calls remain supported. If both states overlap, a version-checked user resume clears both in one transaction and retains the legacy timestamp in the event. Assistants may still change titles and purposes but `change_chat` rejects either value of `archived`. Like an archived one, a completed conversation takes no moved branch, moved task or new branch below it until the user resumes it, and it is not counted as open below its parent; branches still open under it are.

Older servers ignore the new events and cannot project the completion state or maintain its reopen and conflict checks. Do not run mixed-version writers; a downgrade needs a separately reviewed reconciliation plan. No user completion is an acceptance, approval, cancellation, or change to a task, review or permission.

## Branch steps and task compatibility

Every task in a branch has one current home in `step_homes`, keyed by task ID. A step may own several tasks. `tasks.chat` remains the conversation pointer for older clients, history, access checks and movement. Base conversations retain direct tasks, and work without a conversation remains unplaced. Moving a task changes its home in the same transaction. The existing handoff rules determine whether the entire branch follows or the task returns to a base conversation.

- `read_steps` returns `owned_tasks` separately from the optional `task` reference. Multiple steps may refer to the same task. A reference retains its original `linked_chat` when work moves.
- The branch assistant uses the latest version with `change_steps`. Use `own` to group a task under another step in the same branch. Move all members before removing a step. A task arriving without a specified step gets a one-task default. An empty untouched default retires when that task leaves.
- Equal `sequence` numbers run in parallel. The earliest unfinished group determines `current_sequence`. Finish or drop earlier steps before explicitly starting or completing later ones. Existing task turns and reviews continue independently. Defaults and legacy references reflect task progress until customized. Recording a status never accepts, cancels or reopens work.
- Initialization backfills all branch tasks after legacy conversation placement, including closed and archived records. The 30-change request bound does not limit membership or list size. Changes to membership advance the list version. Reread on a stale write.
- A screen left open across the upgrade does not know `dropped` and would stop updating. The web answer for a conversation shows such a step as `stopped` unless the request sends `X-Step-Homes: 1`, as the current screen does. The record and the assistant tools keep `dropped`.

**Rollback boundary.** Schema changes for membership and the backfill commit together. On failure, correct the cause and retry initialization. For a binary downgrade, stop writers and preserve a consistent snapshot before changing versions. Earlier servers cannot maintain membership, parallel order or dropped status. Keep the upgraded copy and reconcile any later writes before restoring a pre-upgrade snapshot. Avoid mixed-version writers. Old client calls against the new server and a server downgrade have different compatibility guarantees.

## The work view of the inbox

`inbox` without `view` (or `view="full"`) is the inbox as before, in the same order. `view="work"` is one list of what the assistant has in front of it, made by `work_view.py`.

- **Rows:** `lane`, `act`, `ref`, `turn`, `chat` (only one of the caller's own), `since`; for a task `title` (60 characters) and `next` (80); `asks`, `on`, `by`, `wake`, `late`, `new` where they apply. No message text and no conversation title.
- **Order:** `do`, `wait`, `info`. In `do`, replies come first, in branch order only: branches below before the branch they hang under, siblings as on the user's screen, the base conversation last. The rest follows with late work first, then branch order; nothing comes before work it waits for.
- **Acts in `do`:** `reply`, `receive`, `review`, `check` (own work past its next check), `continue`, `step` (steps nobody is coming back to), `ask_again` (a talked-over review), `unstick` (a request that has stopped), `look` (tracking or a watch that is due, failing or past its end). Rows of `wait` and `info` say `look`.
- **Dependencies:** an open subtask, or a step somebody added or moved ahead. Where a branch hangs is none, nor is the place the program gave an arriving task. An open decision, or a question the caller asked, is listed in `asks` and alone holds nothing back; work whose turn is the user's waits. Waiting for somebody outside is not recorded yet: such work stays in `do`.
- **Times:** `wake` of a row is its next recorded time; `wake` of the answer is the earliest one ahead. `oldest` is the row of `do` or `wait` with the earliest `since`, also when it is on another page.
- **Pages:** 15 rows by default, 200 at most, with `total`, `remaining` and `counts`. `next` names how many rows were read and a fingerprint of their `(ref, turn, act, lane)`; pass it as `after`. If those changed or moved, the answer starts from the head with `restarted: true` and at least 100 rows. A row may be given twice; none is passed over.
- **Read only:** the view runs where SQLite refuses writes. It does not settle an overdue watch, mark anything read, seen or received, or wake the delivery loop. A recent result stays `new` until the full inbox is read. Signing in is recorded as for any call.

## Closing a success

A plain `done` with `completed` on work the user asked for, by the assistant doing it, tells the result in the task's conversation and closes the task as `completed`. It is the assistant's end of the work: not the user's acceptance, and no permission to do anything. `done` with `report_only` judges the same way but refuses, writing nothing, where the plain call would hand the result to review.

These do not keep a result open: a plan that says `review="required"` or `"unknown"`, a hold an earlier version guessed from wording, a thin or missing contract, a notice, note or `next_action` after the evidence, no separate evidence note, and new words in the same branch that name no work and answer nothing of it. Words nobody has recorded with `record_review_term` are listed in `pending_inputs` and hold nothing.

These still go to review: the user's review hold, by button or by their quoted words, and work they made their own; an open decision, question or permission of the task, or open work below it; unanswered words put on the task, naming it or replying to it; an unanswered question of the conversation that names no task, or an unsettled promise there; a consent that no longer matches; a follow-up left to another task; a success with no evidence; watch runs and tracked work; a task that changed hands since it was taken on; and, for external work, a changed judgment or a request shared with other work. After the user returned it, asked to change it or opened it again, only new evidence closes it. A result that is not completed, and work between assistants, end as before.

## Words about a moved task

What the user says is asked about for a task in every conversation it is in or was moved through, as long as that conversation belongs to the assistant who does it. A past move counts only when the task's history and both program messages bear it out. When a task arrives somewhere, what the user already said there since asking for it is asked about too, except words the user put on other work. What the program wrote as the user's after a button is left out, even when it names the task.

`move_task` takes an optional `user_message`: the number of the message the assistant says asked for the move. The program checks that the user wrote it, in one of that assistant's conversations, after the task and its last move, and not about other work. It does not read what the message says, so which words asked for the move is the assistant's claim, not proof that they did: any such message is accepted. It is written into the move's history entry (`asked_by`) in the same transaction; a move pressed on the screen records that instead. It records where the move came from and permits nothing. Moves made earlier carry no such record and none is added.

**Answering after a move.** A request still unanswered in the conversation the contract was made in can be answered there with `responsibility="held"`, towards that task only and only with the words it was taken on with. Likewise a result may name as `follow_up` a task from those words that was taken on in the same conversation, when a move has since set the two apart. Both need every move from that conversation to where the task is to be borne out as below, apart from `asked_by`: neither submits, accepts or permits anything, and the follow-up result goes to ordinary review as before. The present turn, hands, acknowledgement and next check are required as for any held task. A held notice through `contact_user` still needs the task's own conversation.

**Reporting a moved task.** A moved task is closed by telling its result only when, beside what any task needs, every move stands one to one in the history, the move table and both program messages, in an unbroken line to where the task is, and each records the user's button or the user's words (`asked_by`); with a plan, that line starts in the conversation the contract was made in and the task has not changed hands since. Otherwise the result goes to ordinary review. Unanswered words that name the task hold it from any conversation it is or was in.

Limits: a task with a move recorded before this program (no `asked_by`) always goes to review. Contract consent reports of moved tasks are still refused. A moved task on the user's consent or release button with no contract (from before contracts) is told only if it was pressed after the last move and nothing was said or left unanswered since in any of those conversations. A review release by the user's direct words is still not accepted after a move.

## What is left of a branch

`inbox` keeps its fields and order; `orphans` is added only when there is something to name (below). No new argument. The tool contract digest changed, so clients compare it and refresh their tool list.

`branches.Branch` and `Branches.left` read the records below. They write nothing, and nothing in them is a permission to act. The wording of a message is never read.

**`left`.** The results of `reply`, `done`, `add_note` and `change_steps` carry `left` when the conversation of the call is the caller's own, the base conversation and one with nothing recorded included: `version` (of the list, 0 without one), `now` (unfinished step ids of the current group), `later` (how many wait behind it), `mine` (`T-n`: open tasks there whose turn is the caller's), `user` (`D-n`, `C-n` or `T-n`: decisions, questions, and reviews or consents the user's cards show there, of the caller's own work), `one_step` (`T-n`: tasks of `mine` whose only step is still the default one) and `note` (not a permission). The other fields of the result are as before, and reading it marks nothing seen. A task that belongs to no conversation gets no `left`.

**Steps left to nobody.** Each written step of the current group stands on its own. It is waited for when an open task it owns or refers to is the user's turn, has a decision or question the user has not answered, or was taken by a registered assistant that named a next check. Work handed on and not taken, other work in the branch, a question about no task or another task, and an unanswered message cover no step. A step that refers to no task cannot show that somebody outside is being waited for; hold such a wait as a task with a next check and give the step to it. Default steps follow their own task and are not counted.

The assistant is told with a `due` event whose `ref` is the branch (`H-n`; a task's `due` keeps `T-n`), and once more an hour after that was delivered if it still holds. The epoch is read from the branch's step log and the ends of its work: records within an hour of the first share it. It is told at once when the user accepted work in the epoch, and otherwise after an hour without such a record. The full `inbox` names the same branches in `orphans` (`chat`, `steps`) once they are due, only when there are any.

**The user's screen.** A branch is listed under delays and diagnostics when the receiver answered 2xx to both the signal and its reminder and the steps are still there. Otherwise it is listed two hours after the signal was due and says delivery is not confirmed (`delivered: false`): no subscription, a refusal (410, 413), every try failing, a retry a restore disarmed, or a signal that is still being retried. The nullable `received_at` of `outbox` and `reminders` holds when the receiver answered 2xx; `tries` stays the number of tries. NULL means not known: rows written before the column are not filled in. The state the screen reads carries it in `orphans`, apart from `stalled`, which an older page reads as messages.

**Putting away.** An assistant cannot put away a branch with a written step that is neither done nor given up (a step that only follows tracking work is counted like that work). The refusal and `read_chat`'s `put_away` name the steps. Putting away by the user is as before.

**Held and begun.** A step in `doing` also carries `begun`: true when doing was recorded on the step with evidence, or when the worker left a note with evidence in the current turn. False means the turn was only taken. The screen does not show the difference yet.

**Restore and rollback.** A restore records the epochs that could be read from the records then there, so their signals are not sent again. A backup keeps `received_at` as recorded. An older program ignores the column and never produces these entries, so rows left in `outbox` or `reminders` are not delivered; what it sends itself leaves no receipt.

## Pinned branches

The user can pin a branch from its menu as a shortcut to keep its context (`pins`, one row per branch). A pin changes no parent, order, read mark, review, responsibility, or completion policy. Archiving, completion and reopening preserve the pin by default, and the user can unpin at any time. Under a folded branch the list surfaces, flat and once each with a parent hint, what is below that waits for the user, is unread or is pinned without duplicating counts or changing read/expanded state. An older database gains an empty `pins` table on upgrade without data loss; older code ignores the table, and backup/restore preserves it with the records database.

## How assistants look

The owner manages assistant visibility, order, colour and picture on the screen (`비서 관리`). Order is kept in the records database; an older database gains an empty `assistant_order` table on upgrade. New assistants follow the saved order, and disconnected assistants with conversations retain their place. A records restore also restores the order from that backup. Older code ignores the table and shows its own default order; returning to this version uses the saved order again. Colours and pictures are kept in `looks.sqlite3`, which is not backed up. `read_looks` gives every connected assistant the name, colour and picture of each registered assistant the owner has **not** hidden, including pictures set before this tool existed, and nothing else about anyone. A hidden assistant is left out and cannot be proposed for.

An assistant hidden or shown while `read_looks` runs is left out of that answer.

`propose_looks` puts changes for several assistants together and changes no look. Only the owner applies it, on the same screen, after seeing each one as it is and as it would be. All of it is written in one transaction or none: not if a target's or the proposer's registration, a target's colour or picture, or a target's hiding changed since it was proposed, also when it was changed back. Hiding the proposer alone does not end it. A refused one is closed. A new proposal takes the place of that assistant's waiting one. The same request sent again answers with the proposal made then, in its present state, and brings nothing back; to ask for the same changes again, read anew and give another reason. There is no tool that applies or turns down a proposal. A given picture passes the same check as one chosen on the screen (96×96 PNG, written anew from its pixels).

A registration can be the same again after it was something else, so a proposal also keeps marks that do not come back. The file of connections records every new consent for a name (`consented`). The token file and `oauth.json` keep no history: **any** later writing of either, for whatever name, ends every waiting proposal. Hiding is counted in the record store (`hidden_turns`) and looks in the appearance file (`revisions`), by database triggers in the same transaction, so what an earlier version of the program changes is counted once this version has opened the file. What that version did before then, and edits that bypass or remove the triggers, are not; nor is a clock set back that brings an expired connection to life.

The appearance file gains the tables `revisions`, `proposals` and `proposal_looks` at first use; the `looks` table is unchanged and an earlier program reads and writes it as before. After upgrading, refresh the connector's tool list and reload open screens.

### After records are restored

Who is hidden is part of the records, so a restore brings back the list of the backup: an assistant hidden since then would show again, and a proposal made before could apply again. After `backup_files.py restore`:

- `read_looks`, `propose_looks` and applying a proposal are refused until the owner has chosen on the screen, for every registered and every hidden assistant, whether it is shown or hidden, **and** the restore is confirmed (`backup_files.py confirm`). The two can happen in either order. Nothing is chosen ahead, and hiding nobody is an answer. A restore exercise cannot be confirmed, so it never tells anything.
- The answer counts only for what was shown. If a registration, a consent or a hiding changed after the screen was opened, or the records were restored again, it is refused and asked anew.
- No proposal made before the restore is ever applied. Pictures, colours and registrations are not touched.
- Every restore asks again: also the same backup restored twice, and a restore made by an earlier program. **An installation that was restored before this version is asked once after upgrading** (nothing tells whether its list is current), and its waiting proposals end.
- Everything else behaves as before, and records never restored see no difference.

Limits. Only a restore through `backup_files.py restore` is known: a database file or volume snapshot copied into place by hand carries no mark of it. An earlier program does not hold anything back, so one that has `read_looks`, run on restored records, tells and applies as before; do not roll back to it before the owner has answered. On a new host `looks.sqlite3` is not restored, so there are no pictures, and the owner is still asked, about the assistants registered there. An assistant registered after the answer is shown, like any new one. With no assistant registered or hidden, no answer is taken.

## Assistant file drafts

Use a client that can read the actual bytes and compute SHA-256. Model-generated base64 is unreliable and consumes context for every chunk. The synthetic loopback test in `test_outbound.Transport` measures JSON-RPC requests to the local HTTP server. External connector limits and access to generated files remain unverified.

1. Call `prepare_upload(chat, filename, size, sha256)` with the exact byte count and lowercase hex digest. Keep its `file` reference. Retrying with the same actor, registration, chat, filename, size, and digest before any chunk arrives safely reuses the untouched draft; once chunks arrive, a new call reserves a separate draft. A reused draft has at least 60 seconds left: its deadline is extended once, to 16 minutes from creation. After that the call asks to retry in a minute, when a new draft is made.
2. Call `append_upload(chat, file, offset, data, sha256)` from byte zero, using canonical padded standard base64 and the digest of the decoded chunk. Use the returned offset. The first chunk fixes the chunk size up to 48 KiB. Only the last can be shorter. A retry must match an entire previous chunk. If the call fails because the records are busy, send the same chunk again: bytes this server process already wrote are checked, not written twice.
3. Call `finish_upload(chat, file)` once all bytes are uploaded. Forward chunk progress extends the 15-minute idle deadline up to a 2-hour total ceiling from creation. To discard an unfinished or finished draft use `abort_upload(chat, file)`. A crash, restart or failed disk write that leaves disk bytes ahead of the committed offset requires abort or expiry.
4. Within 24 hours, pass `files` (one to five finished references), the same explicit `chat`, and a unique `request_key` to `reply` or `contact_user` with the normal message arguments. Task routing must resolve to that chat. A suppressed contact posts nothing. Retry an uncertain send with the same arguments and key. A committed retry for the same valid actor returns the original message ID and `replayed` (even after archive, re-registration, or conversation owner change) without reapplying grants or creating a new effect.

Each step requires the same current assistant registration and owned open conversation (except committed replay receipts, which verify the current actor registration and exact request fingerprint). Drafts stay out of the web composer, backups, and user view/wait signals until attached. The original and its initial sender-only grant follow the existing deletion, sharing and journal rules. The authenticated thumbnail endpoint can display a verified still PNG or JPEG up to 64 KiB and 400 pixels per side directly. Larger stills use the open-on-demand preview. No URL import or public file link is provided.

The web and MCP paths share the 20 MiB file limit, 2 GiB aggregate quota and 1 GiB disk reserve. MCP POST bodies have a separate 4 MiB ceiling, including streamed bodies. The web upload endpoint retains its own limit.

The migration adds `source`, `received`, `stride`, and `ready` to `files` and records successful sends in `file_sends`. Existing files retain their web origin. Completed assistant drafts remain in `state='uploading'` with `ready=1` until attached, so rolling back to earlier servers (`36f5b4d` / `e7c5e04`) keeps them hidden from the user composer, downloads, and `say` attachments.

Those earlier servers still count hidden drafts toward the five uploads of a conversation, so leftover drafts can refuse the user's own uploads until they expire (up to 24 hours when finished). Before a planned rollback, stop new assistant uploads and check for leftovers in the records, read-only:

```sql
SELECT chat, who, ready, COUNT(*), MAX(expires_at) FROM files WHERE source='assistant' AND state='uploading' GROUP BY chat, who, ready;
```

Send them or discard them with `abort_upload` while this version still runs, or wait for the latest expiry and restart this version once so that its startup cleanup removes them. Roll back when the query returns nothing. Do not edit or delete the rows or files by hand.

## Assistant succession

Transferring an assistant's open tasks, memos and watch requests to another registered assistant is a logged-in user screen action only, reached from the assistant menu (`⋯`) when that assistant has at least one movable item (including disconnected assistants). Before confirming, the screen shows both assistants, the movable items, any watches still run by the retiring assistant (not transferred), an active-connection warning when the assistant is still registered, and that conversations and registrations stay untouched. Execution validates a server-computed snapshot `basis` and request `once` token inside one SQLite transaction, records append-only `승계` events with `actor="user"` and `source="web_ui"`, and adds no tables or columns.

A succession cannot make a current or former worker the requester of a task that requires a check or awaits a decision. The server reads the task history across reassignments and successive transfers. A refusal stops the whole transfer. The confirmation dialog shows the reason and affected IDs so the user can pick another assistant. On ordinary tasks the requester may still take over the work, as with `reassign`. The user's own reviews stay with the user.

An active watch requires separate review if requested up front, if a lookup failure remains unresolved, or if there is an uncovered interval. The preview and transfer check this against the active run, including any open repair that will become its report. A healthy watch without a review requirement may still pass to its runner. Ending without a single successful lookup also requires review. A repair that becomes the end report keeps its ID and history and starts a new worker turn, so an old repair decision cannot accept the report.

If a later failure makes review mandatory, `done` leaves the task open whenever the requester ran the watch or worked on the task. No replacement is chosen automatically. The user can transfer the requester's responsibilities from the assistant menu to an eligible registered assistant. When the same assistant holds both roles on such a task, the preview explicitly says that only review moves for that item. The event records `requester_only`, the worker stays assigned, and the worker can submit for the new requester's review. The rest of the previewed items move together as usual. With no eligible assistant, the task stays open.

The MCP `succeed` tool keeps its name and arguments for older clients, is annotated read-only/idempotent, makes no state change, and refuses with instructions to use the web assistant menu. Existing `승계` events from earlier versions remain readable unchanged. Earlier server binaries (such as `375c1b8`) can open a database containing new `승계` events without schema or rendering errors, but rolling back to an earlier binary re-exposes the old MCP `succeed` write path.

## Permission cards

A permission comes only from a button the user presses. A decision asked with `propose_decision(kind="permission")` needs `effects`, one `grant` or `deny` per option; a question asked with `contact_user(asks="permission")` gets two fixed buttons. Written text on such a card is a question back to the assistant, not an answer. Work between assistants cannot be completed while a permission card is still waiting. An MCP call has to name `kind` for a decision and `asks` for a question about a task. A succession keeps what holds a task: whoever now does the work records that nothing was done. Records made before this have no effect (`null`) and are not reinterpreted. See [the rules and rollback limits](../docs/review-boundary.md#권한-카드의-효과) (Korean).

After upgrading, refresh the connector's tool list and reload open screens.

## Formulas, diagrams and pictures in messages

Messages and card bodies are drawn from the text as it was written; what is stored, sent to assistants and copied whole stays that text. Message bodies draw against the shared formula and automatic SVG budgets from newest to oldest, before cards. The timeline stays chronological.

- Markdown blockquotes use `>` at the start of a line, including nested quotes, paragraphs and ordinary lazy paragraph continuation. Quotes and lists share an eight-level nesting limit; the original Markdown remains available when a whole message or card body is copied.
- Mathematics uses local Temml and native MathML for `$…$`, `\(…\)`, `$$…$$` and `\[…\]`. Rules, explicit negative spacing, deeply nested and oversized formulas stay as text. The formula box clips paint and long blocks scroll horizontally. A synchronous redraw has a shared allowance of 320 attempts, 12,000 input characters and 4,000 output elements, with at most 40 attempts per message.
- Fenced JavaScript/TypeScript, Python, JSON and shell code gets lightweight local token colouring on a fixed high-contrast light code surface. It is not a full parser; unrecognised languages and blocks over 20,000 characters stay plain. Copy always uses the original text. No new library or network service is used.
- A closed `mermaid` block starts as source. Up to two very small, visible, simple flowcharts per redraw are automatically requested after layout; other kinds, complex or off-screen blocks stay as source. Eligible off-screen blocks are observed and can be requested when scrolled into view; observation is capped at 64 candidates per page and stops when they are removed or the redraw budget is used. Candidates beyond the cap remain source; without IntersectionObserver only the initial visible check runs. **그림** requests an occurrence manually. The latest 64 requests are cached in the page by route, message where available, source and occurrence. An automatic or manual request loads the local renderer. Samples in `test_rich_ui.py` cover flowchart, sequence, class, state, ER, pie, Gantt, mindmap, timeline, git graph, quadrant and XY chart. Support is partial. Limits include 1,500 characters, 40 lines, 256 characters and 64 words per line, 200 words total and Mermaid's 40-edge setting. Custom styling, directives, markup other than simple line breaks, formulas, fan-out syntax, Gantt exclusions and long flowchart links can prevent drawing. Gantt charts omit the clock-dependent today line.
- A closed `svg` block is drawn immediately only for a small static subset. Examples include basic shapes, absolute M/L/H/V/Q/C paths, simple dashed lines, leaf reuse, small arrowheads, gradients and clips. There are limits on size, coordinates, paint area, parts and cumulative geometry including references. A dashed picture with any round or square line cap stays as source, even across different shapes or styles. Simple font names, root image or presentation roles, root aspect alignment (meet or none) and a single bounded translation on a top-level group, shape or text are supported. Unsupported features include general CSS, other transforms, relative paths, mid markers, masks, filters, animations and group reuse. Up to six figures per message are considered. Automatic SVG processing shares a redraw budget of 32 candidates, six million intrinsic pixels and a weighted geometry limit.

Refusals and failures leave the source available. These are work limits, not a browser scheduling guarantee. The diagram frame can share the UI thread and its eight-second response timer cannot interrupt synchronous layout. A proxy that forbids framing `/diagram` prevents drawing. See [the vendored libraries](ui/vendor/README.md) for licensing, the advisory inventory, WebKit preconnect behavior and limits of the loopback tests.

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
