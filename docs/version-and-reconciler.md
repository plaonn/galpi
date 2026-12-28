# Operational Snapshot Version Identification and Phase 2 Reconciler Design

This document specifies:

1. **Phase 1 (implemented in this repository):** launch-fixed operational snapshot identification, independent public OCI release metadata, streaming append-only deployment history without an arbitrary total cap, honest transition/gap reconstruction, authenticated read-only version APIs with bounded pagination, low-clutter owner UI, and synthetic handoff validation.
2. **Phase 2 (design only — NOT installed, NOT enabled, NO GVM write token, NO cloud/server mutation):** a lightweight 1-minute personal GVM reconciler with explicit per-PR deploy gating, coalescing, non-overlapping builds, maintenance pause without permanent deadlock, and safe code-only rollback.

All examples in this document are synthetic. No private hostnames, secrets, credentials, or live operational records appear here.

---

## Part 1: Phase 1 — Launch-Fixed Snapshot & History Contract (Implemented)

### Core invariants

1. **Fixed at launch:** The server reads and validates launch metadata once inside `VersionRegistry.from_launch(...)` during process startup and freezes it in memory for the lifetime of the process. Editing `--version-file` on disk after startup does not alter what the running process claims to be. Launch metadata may declare `deployed.outcome: "starting"` (with exact `started_at` and `succeeded_at: null`, `ended_at: null`) before post-launch health succeeds; once a unique validated terminal history record matching the full immutable launch identity (`schema_version`, `build_id`, `channel`, `personal`, `oci`, `rollback`, `deployed.started_at`) is appended to `history.jsonl`, `/api/version` projects that terminal outcome/time without mutating the frozen identity or requiring a second restart, failing closed on any mismatch, ambiguity, or invalid history. Legacy `succeeded`/`failed` launch files remain unchanged.
2. **No runtime `git` / `main` lookup:** `runtime/version_info.py` never runs `git`, never reads `.git/`, and never queries remote branches or APIs.
3. **Independent public OCI metadata:** Public OCI fields (`version`, `revision`, `digest`, `created_at`, `source`) are completely independent of personal build fields (`short_sha`, `full_sha`, `previous_sha`, `included_prs`). If no public OCI release was declared, `oci` is `null` — the runtime never invents a release tag.
4. **Fail-safe old/undeclared launch:** If neither `--version-file` / `GALPI_VERSION_FILE` nor `GALPI_BUILD_*` / `GALPI_OCI_*` variables are supplied, the server starts normally and reports `status: "unknown"`, `declared: false`, and its honest `process_started_at` timestamp. If a declared file or env value is malformed or oversized, the server still starts safely and reports `status: "invalid"` with a redacted machine-readable reason code (never leaking paths or raw contents).
5. **Streaming append-only history without arbitrary total cap:** Deployment history is supplied externally as a UTF-8 NDJSON file (`--version-history-file` or `GALPI_VERSION_HISTORY_FILE`), streamed line-by-line with a per-line bound (`4 KiB`) and bounded paginated API responses (`limit` default `50`, max `200`, plus `offset`). There is no arbitrary total-record or total-file cap that would hard-fail future appends or drop older history. When absent, `/api/version/history` reports `status: "unavailable"`, `entries: []` and never fabricates past deployments. A rollback is always appended as a **new** record (`rollback.is_rollback: true`) rather than rewriting or deleting earlier entries.
6. **Honest transition & gap reconstruction:** Point-in-time queries (`?at=...`) scan the full history stream and distinguish verified active intervals (`match_status: "verified_active"`, `certainty: "verified"`) from rollout/failure transition windows (`match_status: "transition_uncertain"`, `certainty: "uncertain"`, `snapshot: null`) and unrecorded history gaps (`match_status: "history_gap"`, `certainty: "unknown"`, `snapshot: null`).
7. **Safe file handling, owner-only defaults & serialized deploy appends:**
   - Metadata reads open files with `O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC` and verify `S_ISREG` before reading, preventing FIFO blocking hangs and final-component symlink escapes.
   - `write_current_file` and `append_history_record` default to owner-only permissions (`0600`), matching Galpi's service-owner boundary.
   - `append_history_record` serializes validate-then-append under an exclusive POSIX `fcntl.flock` lock (`<dir>/.<history>.lock` or explicit `--lock-file`) owned by the trusted single-host deploy process; it does not falsely claim lockless multi-host atomicity across network filesystems. Optional `--idempotent` (`idempotent=True`) allows intentional crash-safe retries only when the same `record_id` already exists with identical normalized full content, rejecting conflicting duplicates without overwrite and streaming with bounded per-line memory.
8. **Owner-only read-only disclosure:** `/api/version` and `/api/version/history` require an authenticated owner browser session (`__Host-handoff`), return `Cache-Control: no-store`, accept `GET` only, never echo local file paths, and are excluded from `/login`, static assets, `/mcp`, and `/new/...`.

### Schema v1: Launch metadata (`version.json`)

Bounded to `16 KiB` regular UTF-8 JSON file (mode `0600` by default). Unknown keys and non-standard JSON constants (`NaN`, `Infinity`) are rejected.

```json
{
  "schema_version": 1,
  "build_id": "personal-20261226T110500Z-abcdef0",
  "channel": "personal",
  "personal": {
    "full_sha": "abcdef0123456789abcdef0123456789abcdef01",
    "short_sha": "abcdef0",
    "previous_sha": "0123456789abcdef0123456789abcdef01234567",
    "included_prs": [5, 6, 7]
  },
  "oci": null,
  "deployed": {
    "outcome": "succeeded",
    "started_at": "2026-12-26T11:04:10Z",
    "succeeded_at": "2026-12-26T11:05:00Z",
    "ended_at": "2026-12-26T11:05:00Z"
  },
  "rollback": {
    "is_rollback": false,
    "from_build_id": null,
    "to_build_id": null,
    "reason_code": null
  }
}
```

When a public OCI release image is built/declared, `oci` is populated independently (with `channel: "public"` or `"mixed"`):

```json
"oci": {
  "version": "0.1.0",
  "revision": "abcdef0123456789abcdef0123456789abcdef01",
  "digest": "sha256:00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff",
  "created_at": "2026-12-26T11:00:00Z",
  "source": "https://code.example/org/galpi"
}
```

### Schema v1: Append-only deployment history (`history.jsonl`)

Streamed line-by-line (per-line bound `4 KiB`, no fixed total-record or total-file cap, mode `0600` by default). Each line is one compact JSON object matching Schema v1 plus a unique `record_id` and required terminal `deployed` timing block (`outcome: "succeeded"` or `"failed"`; launch-only `"starting"` is never allowed in history).

- **Succeeded deployments (`outcome: "succeeded"`):**
  - Sorted chronologically by `(deployed.succeeded_at, append_order)`, succeeded entry `i` owns the exact half-open verified serving interval `[succeeded_at[i], succeeded_at[i+1])`, and the latest succeeded entry owns `[succeeded_at[last], null)`.
  - During its rollout transition window `[started_at, succeeded_at)`, the running version is marked `transition_uncertain` (not falsely asserted as definitively the previous or incoming version).
- **Failed deployments (`outcome: "failed"`):**
  - Must have `succeeded_at: null`, `started_at` required, and optional `ended_at` (`>= started_at`) recording when the failed attempt terminated.
  - Do not replace the active serving interval.
  - When `ended_at` is supplied, `[started_at, ended_at]` is treated as `transition_uncertain` (with `prior_active_snapshot` and the failed rollout listed separately); timestamps strictly after `ended_at` return cleanly to `verified_active` on the surviving snapshot.
  - When `ended_at` is omitted (e.g., an unrecorded crash), the attempt is marked `transition_end_unknown: true` and remains `transition_uncertain` until a later succeeded deployment establishes a new verified cutover.
- **Rollbacks:** Append a new record with `rollback.is_rollback: true`, `from_build_id`, `to_build_id`, and `reason_code`, preserving the full timeline without rewriting or deleting earlier entries.
- **Unrecorded history gaps:** If the currently running process has a declared `build_id` that does not match the latest succeeded record in `history.jsonl`, queries at or after the running build's start boundary return `match_status: "history_gap"`, `certainty: "unknown"`, `snapshot: null` instead of falsely attributing that time to the stale history entry.

### Authenticated read-only HTTP API

- `GET /api/version`
  - Returns launch-fixed snapshot, `status` (`"ok" | "unknown" | "invalid"`), `declared`, `process_started_at` (exact `utc`, `kst`, `epoch`), `history` summary (`status`, `count`, `reason`), and `disclosure: {"audience": "owner_session", "read_only": true, "runtime_git_lookup": false}`.
- `GET /api/version/history` (optional query params: `limit=1..200` default `50`, `offset>=0` default `0`, `at=<ISO-8601 or 'YYYY-MM-DD HH:MM[:SS]' KST>`)
  - Returns bounded newest-first page (`entries`, `count`, `returned`, `limit`, `offset`, `has_more`, `next_offset`), each entry annotated with `interval: {active_from, active_until, is_latest_active}` in exact UTC and KST (`+09:00`).
  - When `at` is supplied, evaluates against the **entire** append-only history stream and returns `lookup`:
    - `queried_at` (exact UTC + KST + epoch)
    - `match_status`: `"verified_active" | "transition_uncertain" | "history_gap" | "before_history" | "history_empty" | "history_unavailable" | "history_invalid"`
    - `certainty`: `"verified" | "uncertain" | "unknown"`
    - `snapshot`: verified active deployment when `match_status == "verified_active"`, otherwise `null`
    - `prior_active_snapshot`: last verified active deployment prior to a transition or gap (clearly separated from `snapshot`)
    - `overlapping_rollouts`: rollouts or failed attempts overlapping `at` (each with `transition_end_unknown`)
    - `gap_reason`, `current_build_id`, `current_mismatch`

### Synthetic install / handoff validation CLI

`runtime/version_info.py` provides a self-contained stdlib CLI for trusted deploy pipelines and synthetic verification (does not touch any live server or SQLite store; writes owner-only `0600` files and serializes history appends under an exclusive POSIX lock):

```sh
# 1. Generate launch metadata atomically (mode 0600)
python runtime/version_info.py generate \
  --out /tmp/synth/version.json \
  --build-id personal-20261226T110500Z-abcdef0 \
  --full-sha abcdef0123456789abcdef0123456789abcdef01 \
  --previous-sha 0123456789abcdef0123456789abcdef01234567 \
  --included-prs 5,6,7 \
  --deploy-started-at 2026-12-26T11:04:10Z \
  --deploy-succeeded-at 2026-12-26T11:05:00Z

# 2. Append immutable deployment record under exclusive deploy lock
python runtime/version_info.py append-history \
  --history /tmp/synth/history.jsonl \
  --record-id dep-20261226T110500Z-abcdef0 \
  --build-id personal-20261226T110500Z-abcdef0 \
  --full-sha abcdef0123456789abcdef0123456789abcdef01 \
  --previous-sha 0123456789abcdef0123456789abcdef01234567 \
  --included-prs 5,6,7 \
  --deploy-started-at 2026-12-26T11:04:10Z \
  --deploy-succeeded-at 2026-12-26T11:05:00Z

# 2b. Record a failed attempt with terminal ended_at (does not replace active interval)
python runtime/version_info.py append-history \
  --history /tmp/synth/history.jsonl \
  --record-id dep-20261226T113000Z-failed \
  --build-id personal-20261226T113000Z-9999999 \
  --full-sha 9999999999999999999999999999999999999999 \
  --previous-sha abcdef0123456789abcdef0123456789abcdef01 \
  --deploy-outcome failed \
  --deploy-started-at 2026-12-26T11:30:00Z \
  --deploy-ended-at 2026-12-26T11:31:45Z

# 3. Verify metadata + history consistency + optional /api/version receipt JSON
python runtime/version_info.py verify-handoff \
  --version-file /tmp/synth/version.json \
  --history-file /tmp/synth/history.jsonl \
  --receipt-file /tmp/synth/receipt.json
```

---

## Part 2: Phase 2 — Personal GVM Reconciler Design (Design Only)

> **Status: Design only.** Phase 1 does **not** install systemd units, timers, cron jobs, webhook servers, or reconciler daemons, issues **no** GVM write tokens, and makes **no** changes to GVM or cloud resources. Any future activation requires separate explicit owner approval.

### Goals & constraints

- Check for new `main` commits every **1 minute** cheaply with minimal GitHub API usage.
- Deploy only commits whose entire range `(deployed_sha..target_sha]` passes **required CI (`regression`)** AND an **explicit machine-readable per-PR deploy gate**.
- **Never skip** blocked, unannotated, or high-risk PRs (`security`, `schema`, `auth`, `oauth`, `migration`, `backup/recovery`, dependency lock, or deploy-unit changes).
- **Coalesce** multiple consecutive safe PRs into one build/deploy while recording every included PR number.
- **No overlapping deployments** while building, switching, or paused for maintenance — and **never permanently deadlock** after crashes or transient unavailability.
- **Code-only rollback unless safe:** automatically revert code only when no irreversible schema/data migration occurred; otherwise pause for owner intervention.
- **Least privilege:** Phase 2 must never hold a GitHub write token on GVM; if authenticated GitHub API polling is used, scope it strictly to read-only repository metadata/checks (or public read-only tokenless `git ls-remote` for SHA polling + minimal read-only checks lookup).

### Architecture overview

```mermaid
flowchart TD
    Tick["1-min timer tick (level-triggered)"] --> Pause{"Maintenance pause<br/>or non-overlapping lock held?"}
    Pause -- Yes --> Skip["Skip tick cleanly (log reason, no overlap)"]
    Pause -- No --> Ready{"Runtime healthy &<br/>not mid-rollout?"}
    Ready -- No --> Hold["Hold new deploy (surface degraded health,<br/>never deadlock operator recovery)"]
    Ready -- Yes --> RefCheck["Cheap main SHA check<br/>(conditional If-None-Match / ETag)"]
    RefCheck --> Same{"target_sha ==<br/>deployed_sha?"}
    Same -- Yes --> Idle["Done (no API fan-out)"]
    Same -- No --> Range["Resolve PR range (deployed_sha..target_sha]<br/>& required 'regression' CI check"]
    Range --> Gate{"Every PR in range:<br/>explicit auto gate + green CI +<br/>no blocked/security/schema/auth?"}
    Gate -- No --> PauseGate["Pause at blocked_on_gate<br/>(record blocking PRs; never skip over them)"]
    Gate -- Yes --> Build["Coalesced build + atomic version.json<br/>(exclusive deploy lock, bounded timeout)"]
    Build --> Switch["Switch symlink/release + restart service"]
    Switch --> Verify["Post-switch loopback health +<br/>verify-handoff against /api/version receipt"]
    Verify -- Pass --> Record["Append succeeded record to history.jsonl<br/>(under same exclusive deploy lock)"]
    Verify -- Fail --> SafeRB{"Code-only rollback safe?<br/>(no irreversible schema/data change)"}
    SafeRB -- Yes --> Rollback["Append failed attempt (with ended_at),<br/>restore previous release + append rollback record"]
    SafeRB -- No --> Manual["Append failed attempt (with ended_at),<br/>enter paused_manual & alert owner"]
```

### 1. Lightweight 1-minute check & minimal API usage

- **Fast path (unchanged `main`, >99% of ticks):**
  - Store `last_etag` and `last_seen_sha` in reconciler state.
  - Issue one conditional request (`GET /repos/{owner}/{repo}/commits/main` with `If-None-Match: <last_etag>`).
  - **Rate-limit qualification:** Under GitHub's official REST API rules, properly formed conditional requests (`If-None-Match` / `If-Modified-Since`) that return `304 Not Modified` do not count against the primary rate limit; however, `200` responses, secondary rate limits, and ETag misses still count, and **unauthenticated** IP-based requests have a much lower primary quota (60 requests/hour shared by IP), so relying on unauthenticated 1-minute REST polling can hit limits whenever `main` moves or an IP is shared. Phase 2 should either use a **strictly read-only** fine-grained/public-read credential for GitHub REST checks (never a GVM write token) or pair tokenless `git ls-remote` SHA polling with bounded read-only API calls only when the SHA changes.
  - **Missed-event periodic safety:** Periodic 1-minute ticks act as level-triggered reconciliation — if any push/merge event were missed (no webhook dependency), the next tick observes the updated `main` SHA automatically.
- **Changed path (only when `target_sha != deployed_sha`):**
  - Fetch commit comparison `compare/{deployed_sha}...{target_sha}` (1 call) to enumerate commits and merge PRs in order.
  - Fetch combined check-runs for `target_sha` (1 call) verifying the required `regression` job is `completed` + `success`.
  - If CI is still `queued` / `in_progress`, persist `pending_sha = target_sha` and exit cleanly; subsequent ticks back off once stuck >15 min.

### 2. Explicit machine-readable per-PR deploy gate & no skipping

Every PR merged in `(deployed_sha..target_sha]` MUST be evaluated in chronological merge order. No heuristic guessing from free-form prose:

```json
{
  "schema_version": 1,
  "pr": 12,
  "deploy_gate": "auto",
  "risk_classes": [],
  "schema_change": "none",
  "rollback_mode": "code_only",
  "blocked": false
}
```

- **Allowed values:**
  - `deploy_gate`: `"auto"` | `"manual"` (missing or unparseable -> **fail closed** as `"manual"`).
  - `risk_classes`: subset of `["security", "schema", "auth", "backup_recovery", "dependencies", "deploy_unit"]`.
  - `schema_change`: `"none"` | `"additive_backward_compatible"` | `"breaking"`.
  - `rollback_mode`: `"code_only"` | `"manual_only"`.
- **Static path cross-check (defense in depth):** The reconciler also checks changed files of each PR in `(deployed_sha..target_sha]` against a protected path list (`runtime/oauth.py`, `runtime/grants.py`, `runtime/admin.py`, `runtime/store.py` schema migrations, `runtime/backup*.py`, `runtime/recovery*.py`, `runtime/requirements-linux.lock`, `.github/`). Any match overrides `deploy_gate` to `"manual"` unless an explicit owner-signed approval record for that exact SHA/PR is present.
- **No-skip invariant:** Because `main` is linear/cumulative, deploying PR `N+1` necessarily deploys code from PR `N`. Therefore, if PR `N` is `blocked`, `manual`, or in a protected `risk_classes` category (`security`, `schema`, `auth`), the reconciler **must never skip PR `N`** to deploy `N+1`. It pauses the range at `blocked_on_gate`, records the exact blocking PR number(s) and reason(s), and waits for explicit owner resolution.
- **Coalescing:** If PRs `N, N+1, N+2` are ALL `deploy_gate: "auto"`, `blocked: false`, `risk_classes: []`, `rollback_mode: "code_only"`, and `target_sha` (at `N+2`) has green `regression` CI, the reconciler coalesces them into a single build/deploy with `included_prs: [N, N+1, N+2]` and `previous_sha: deployed_sha`. If `N` and `N+1` are auto-safe while `N+2` is manual/blocked, the reconciler may deploy up to `N+1` (if `N+1` itself has green `regression` CI) or pause before `N+2` — never advancing past `N+2`.

### 3. Non-overlapping deployment, lock ownership & maintenance pause (no permanent deadlock)

- **Exclusive single-flight deploy lock:** The trusted deploy/reconciler process acquires a kernel-managed `fcntl.flock(LOCK_EX | LOCK_NB)` on a dedicated host-local deploy lockfile (mode `0600`, outside the SQLite data directory) with PID + start timestamp. All builds, symlink switches, restarts, and `history.jsonl` appends happen inside this single-host lock (`append_history_record` also acquires the sibling history lock as defense-in-depth). If another 1-minute tick finds the lock held, it exits `0` immediately (`no overlap`). If a reconciler process crashes or is SIGKILLed, the OS kernel releases `flock` immediately — preventing stale-lock deadlocks.
- **Bounded execution timeouts:** Build, test/smoke, restart, and post-switch verification each have explicit wall-clock timeouts (e.g., build 10m, restart 60s, receipt check 30s). A timed-out build records a failed attempt with `ended_at`, cleans up temp artifacts, and releases the lock.
- **Operational readiness check vs deadlock:**
  - Before starting a new deploy, verify the current service is operational (active unit + loopback probe).
  - While the service is actively starting/restarting (`activating`/`reloading`) or down (`not operational`), skip starting a *new* automated deploy so the reconciler never piles new releases onto an unhealthy host.
  - This is a **non-overlapping suppression**, NOT a permanent latch: once the service returns to `active` (or an operator runs an explicit manual recovery/deploy), subsequent 1-minute ticks resume automatically without needing to delete hidden state.
- **Explicit maintenance pause:**
  - Presence of an operator-controlled `maintenance.pause` JSON file (`{"reason": "...", "set_at": "...", "expires_at": "..."}`) suppresses automatic reconciliation cleanly.
  - Optional `expires_at` prevents forgotten pauses from becoming permanent; removing the file resumes reconciliation immediately on the next tick.

### 4. Deployment, receipt verification, and code-only rollback

1. **Prepare isolated release directory** (`releases/<build_id>/`): fetch exact `target_sha`, install pinned wheels from `runtime/requirements-linux.lock` into release venv, never mutating the running release or `data/` directory.
2. **Generate launch metadata:** run `version_info.py generate` (mode `0600`) with `build_id`, `full_sha`, `short_sha`, `previous_sha`, `included_prs`, `deploy_started_at`, and `oci: null` (unless deploying a declared public OCI artifact).
3. **Record pre-switch safety snapshot:** confirm `schema_change == "none"` and `rollback_mode == "code_only"` across all coalesced PRs before switching.
4. **Atomic switch & restart:** point `current` symlink to `releases/<build_id>`, write final launch metadata, restart service unit.
5. **Post-switch receipt verification:**
   - Probe loopback service readiness and verify `/api/version` receipt via `version_info.py verify-handoff`.
   - On **pass:** append `"succeeded"` record to `history.jsonl` under the deploy lock (never rewriting prior lines).
   - On **fail:**
     - Append `"failed"` attempt record with exact `started_at` AND terminal `ended_at` to `history.jsonl` (so post-mortem queries accurately show the failure transition window without falsely asserting active stability during it).
     - **Code-only rollback condition:** execute automatic rollback **only if** every PR in the batch declared `schema_change == "none"` and `rollback_mode == "code_only"` AND the previous release artifact is intact.
     - Rollback switches `current` back to `previous_build_id`, generates launch metadata with `rollback.is_rollback: true`, `from_build_id`, `to_build_id`, `reason_code`, restarts the service, verifies `/api/version` receipt matches the rolled-back build, and **appends** a new rollback record to `history.jsonl`.
     - If rollback safety is NOT guaranteed (e.g., schema or auth state changed), do **not** downgrade code automatically: write `paused_manual` state and notify the owner.

### 5. Future Phase 2 rollout steps (not executed in Phase 1)

1. Owner reviews and approves this Phase 2 design, the exact per-PR gate source, and the read-only polling credential choice (no GVM write token).
2. Implement reconciler script + synthetic unit/failure-injection tests (coalesce, blocked PR no-skip, crash/lock recovery, maintenance pause expiry, code-only rollback vs unsafe-schema manual pause).
3. Run dry-run against a disposable synthetic staging directory (no live data, no live service restart).
4. Separate owner approval before installing any service unit, timer, or credential on GVM.
