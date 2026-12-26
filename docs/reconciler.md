# Reconciler core and synthetic entry point

This implementation is **not activated**. `reconciler_cli.py` refuses operation unless invoked with synthetic `--fixture` data. The GitHub, approval and release adapters described below exist as source with synthetic tests only; no entry point imports them, no transport or credential is supplied, and the host's own steps are injected. The example systemd files are not installed or enabled and their service exits blocked. The core is independent of public release automation.

`reconciler.reconcile` accepts fixed typed read-only GitHub, approval, service, and deploy interfaces, pinned approval-authority and CI-issuer identities, an explicit history path, and a private state directory. No config value is interpreted as a command, import path, or shell. An adapter is trusted code: it must validate the remote identity and signatures itself; an authority string supplied by a PR, an unauthenticated API result, or a fixture is not evidence of trust. The approval source and credential mechanism have **not been selected**. Until an owner chooses and reviews them, production must remain blocked. No approval is inferred from this code or from a PR label.

Every commit in the exact base-to-target range must be mapped in order to a complete set of PRs by the GitHub adapter. The core refuses incomplete/empty ranges, duplicate PRs, missing or non-auto gates, protected paths, a stale base or target, and a non-successful `regression` result from the configured issuer on the exact target. Every approval must authenticate the same base, target, PR, and gate under the configured authority. A protected path is always manual in this implementation; no signature override is implemented. Protected paths include authentication, stores and their journal, backup and recovery, version records, dependency files, the reconciler itself, `scripts/` and `.github/`. A path list cannot recognise every risky change, for example access checks inside the web or MCP server. Main, the running receipt, comparison, CI, and all approvals are checked again immediately before the switch. A trusted adapter must handle pagination, branch ancestry, unmapped direct commits, check identity and freshness, and unavailable permissions by raising or returning incomplete. No adapter in this repository establishes those facts for GitHub.

The engine serializes one tick with a nonblocking kernel lock. All deployment writers must share that exact lock; a separate private installation must establish and verify this integration. It journals an in-progress marker before calling the deployer and never retries an uncertain effect. Failed target SHAs are suppressed until a deliberate operator recovery of the private state. A new safe target requires a fresh complete range and approvals. A successful transaction appends using the existing `version_info` history API. Failed attempts after a switch are recorded with unknown end until a later verified rollback entry establishes a serving version; this avoids falsely asserting the prior version after a crash. No history is rewritten.

Adapter timeout parameters are mandatory wall-clock deadlines enforced by the adapter itself. An adapter must raise on timeout, unknown results, or lost acknowledgements. The core latches `paused_manual` on any such exception and does not assume rollback or retry is safe. `activate=False` means the adapter has positively verified no switch occurred; if it cannot prove that, it must raise. A post-switch definite health failure triggers rollback only after code-only gates and previous-artifact checks; rollback is successful only after the adapter separately verifies the prior version receipt. Deploy adapters must use the existing reviewed journaled deployment procedure, retain its backups and locks, and never restore databases automatically. The protocol does not itself execute that procedure or enforce an adapter's deadline.

Run the synthetic one-shot entry point with `python3 runtime/reconciler_cli.py --fixture <synthetic-json> --state-dir <disposable-directory>`. See `runtime/test_reconciler_fixture.py` for the fixed synthetic schema. Without `--fixture`, it reports `production_adapters_not_configured`. Tests are `cd runtime && python3.13 -m unittest -v test_reconciler_fixture test_reconciler_adapters`.

## Unbound adapters

| Module | Reads or does | Blocks when |
| --- | --- | --- |
| `reconciler_github.py` | Walks `main`'s first parents from the target to the running commit; one merged PR per step. Reads the gate from one fenced `galpi-deploy-gate` JSON block in the PR body. Accepts only a successful `regression` job of a `push` run of `regression.yml` for the exact commit. | A direct, squashed or rebased commit, 300 or more files in one step, more than 30 steps, a missing or repeated gate block, no such run. |
| `reconciler_approval.py` | Candidate source: an owner-only NDJSON ledger of approvals and revocations, each bound to repository, base, target and per-PR gates. | No single live approval for the exact range, or a ledger that is not private, complete and well formed. |
| `reconciler_scoped_approval.py` | Unbound adapter for an authenticated policy decision covering the repository, exact base and main SHA, ordered PR/path/gate manifest digest, and unchanged data format and permissions with code-only rollback. | An unavailable, revoked or ambiguous decision, a different scope, SHA, manifest or gate. Its injected reader is responsible for authentication and independent assessment; the included tests use synthetic records only. |
| `reconciler_release.py` | `releases/<build_id>` and a `current` symlink. Prepare: fetch, install, launch metadata, release digest, backup, schema fingerprint. Then switch, restart, check the `/api/version` answer. | A current release it cannot verify, a process that disagrees with the link, a failed backup, a maintenance pause. |

The gate in a PR body is the author's declaration. It can stop a deploy but never authorises one. This branch adds a `main` push trigger to `regression.yml`, with a separate concurrency group for each push SHA so a later push does not cancel its predecessor. Until this branch is integrated, main does not have that trigger.

The scoped adapter is a verification boundary, not a source of policy decisions. It does not classify code changes or generate an authenticated decision. In particular, a path list and an author's declaration cannot establish that data format, permission semantics, and rollback are unchanged. A later trusted policy source must assess those facts independently, bind each resulting exact manifest to the standing approved scope, and supply a revocation-aware authenticated reader. Until that is connected, ordinary PRs do not automatically qualify, and the production entry point remains blocked. The existing per-range ledger is not proof of an independent authority.

An adoption step is required before the first tick: the release adapter only trusts releases it has a digest for, so a release installed by hand reads as unverified and blocks. No adoption command exists. After a later manual deploy, the same applies.

### Data, backup, history and rollback

- The adapter never writes to the data directory and never restores a database.
- `existing_backup` calls the existing `backup_job.run_job` with pruning off. A failed or busy backup stops before the switch, and the core then suppresses that target until an operator clears it.
- A code-only rollback is refused when table or index definitions or `user_version` differ from those read before the switch. It leaves the new release in place and pauses. Rewritten rows do not show in this check; the declared `schema_change` gate is the only guard for them.
- History is the existing append-only file. Attempts, failures and rollbacks are appended; nothing is rewritten.

### Not yet connected

The reviewed manual deployment procedure is not in this repository, so the following are assumptions to check against it, not facts about any installation: its release layout, the steps behind `fetch`, `install`, `backup`, `restart`, `healthy` and `idle`, and the lock it takes (it must share `deploy.lock`). The receipt route needs the owner's browser session; how a deployer reads it without widening access is undecided. The adapter deadlines for host steps are the hooks' duty. An unchanged-`main` tick costs one API request, which alone uses up GitHub's unauthenticated hourly limit at one tick per minute, so the transport needs a read-only credential or conditional requests.

## Choices still open

**Approval source**

| Choice | For | Against |
| --- | --- | --- |
| Approval of each exact range (recommended first) | One record, exact match, everything else blocks. No merge can ride on an older approval. | The owner acts for every deploy. A merge after approval voids it. |
| Standing approval of the auto-gate policy | No action per deploy. | The PR author's own gate and the path list become the only filter. |
| Reuse of past approval or deploy history | No new record. | History shows what was allowed then, not this range. Not usable as authority. |

A ledger file is procedural: any process of the same user can write it. A signature with a key that assistants do not hold would prove the writer, at the price of creating and keeping that key.

**CI proof**

| Choice | For | Against |
| --- | --- | --- |
| Run `regression` on the exact `main` commit (recommended) | Proves the deployed commit itself, with one comparison and no assumption about merge method or branch rules. | Runs the same suite again and delays each deploy by the run's length. Needs a `push` trigger that does not cancel earlier `main` runs. |
| Reuse the PR run when the merge tree equals the PR head tree | No second run or delay. | Must prove for every step that the trees are equal, that the head contains the first parent and that the run belongs to this head. Breaks on direct or bypass pushes. |

## Before activation

Provide the independently authenticated policy source and decision producer, bind a transport and a read-only credential, implement the host hooks from the reviewed manual procedure, decide the receipt check and adoption step, share the deployment lock, and run the whole transaction in disposable staging. Installing a timer, adding credentials and changing a host are separate operations that need their own approval. To back out, disable the scheduler, settle any unfinished journal without blind retry, keep history and backups, and restore only a verified compatible release. None of this is executed here.
