# Galpi Public Requirements Baseline

This baseline captures only confirmed public principles and boundaries from [`VISION.md`](../../VISION.md), [`VISION.ko.md`](../../VISION.ko.md), and [`AGENTS.md`](../../AGENTS.md). It does not invent feature-level constraints or claim undocumented historical user decisions. As [`AGENTS.md`](../../AGENTS.md) notes, the vision describes intended product direction rather than a claim that every capability is already implemented.

## ROOT-REQ-GALPI-WORKSPACE: Preserve conversation-centered human-assistant collaboration without losing work, decisions, or review responsibility

- Parent: none
- Root goal: Give people and AI assistants a personal workspace where natural conversation, delegated work, decisions, and review stay connected as views of one ongoing collaboration without turning into a generic messenger or another task-management app.
- Decision class: Durable Requirement
- Validity scope: Durable
- Requirement: Galpi must preserve the flow of conversation while keeping track of the work, decisions, ownership, review boundaries, reversible history, and privacy boundaries that emerge from collaboration between people and AI assistants.
- Rationale: People delegate work through natural discussion, but ordinary chat loses responsibility and decision state while standalone task trackers force manual administrative overhead.
- Failure prevented: Galpi drifts into a generic chat messenger that loses track of delegated work and decisions, or into a heavyweight task manager that shifts workflow administration back onto the person.
- Assumptions: Collaboration between people and AI assistants continues to originate in conversation and require explicit human judgment on intent and outcomes.
- Derived specs: [`VISION.md`](../../VISION.md) (vision statement and feature decision test), [`VISION.ko.md`](../../VISION.ko.md) (지향점 및 기능 추가 판단 기준), [`AGENTS.md`](../../AGENTS.md).
- Revisit when: Galpi's public vision or product boundary in `VISION.md` / `VISION.ko.md` is intentionally revised.

## REQ-PROVENANCE-OWNERSHIP-REVIEW: Preserve conversation provenance, explicit work ownership, recorded decisions, and user review

- Parent: ROOT-REQ-GALPI-WORKSPACE
- Decision class: Durable Requirement
- Validity scope: Durable
- Requirement: Discussions may branch and reconnect while preserving original conversation history and provenance; work must make explicit who owns a task, whose turn it is, what is completed, and what remains; decisions and user review must remain preserved even when the interface simplifies their presentation.
- Rationale: Simplified views only remain trustworthy when users and assistants can still tell who said what, who is responsible now, what was decided, and whether the user has accepted the outcome.
- Failure prevented: Simplifying the UI or branching discussions silently drops original conversation provenance, blurs task ownership or turn responsibility, or bypasses explicit user review of outcomes.
- Assumptions: Conversation, work, and decisions remain linked views of the same collaboration rather than disconnected records.
- Derived specs: [`VISION.md`](../../VISION.md) (Development principles 1, 2, 4), [`VISION.ko.md`](../../VISION.ko.md) (개발 원칙 1, 2, 4), [`AGENTS.md`](../../AGENTS.md) (provenance, ownership, decisions, and user review guidance).
- Revisit when: Public principles for conversation provenance, ownership, decisions, or user review change in `VISION.md` or `AGENTS.md`.

## REQ-ATTENTION-LOW-FRICTION: Surface only what needs user attention and keep routine administration with assistants

- Parent: ROOT-REQ-GALPI-WORKSPACE
- Decision class: Durable Requirement
- Validity scope: Durable
- Requirement: Galpi must stay quiet by default and surface decisions, review, and genuine blockers only when the person needs to act; natural conversation comes first, routine administration and technical verification stay with the assistant, and new features must reduce the person's work rather than adding another workflow state to manage.
- Rationale: The workspace exists to lower cognitive and operational overhead for the user, letting people focus on intent and outcome acceptance while assistants carry execution and verification.
- Failure prevented: Users are interrupted by routine assistant noise or forced to manually manage workflow states, procedures, or repeated technical verification.
- Assumptions: Assistants can verify changes through user-facing entry points with synthetic data and surface only actionable decisions, review items, or blockers.
- Derived specs: [`VISION.md`](../../VISION.md) (Development principles 3, 4; Feature decision test), [`VISION.ko.md`](../../VISION.ko.md) (개발 원칙 3, 4; 기능 추가 판단 기준), [`AGENTS.md`](../../AGENTS.md) (routine administration and user entry-point verification guidance).
- Revisit when: Galpi changes its human-assistant division of labor or its feature decision test in `VISION.md` / `VISION.ko.md`.

## REQ-REVERSIBLE-HISTORY-ACCESS-BOUNDARIES: Preserve reversible history, existing records, and access boundaries between assistants and conversations

- Parent: ROOT-REQ-GALPI-WORKSPACE
- Decision class: Durable Requirement
- Validity scope: Durable
- Requirement: Moving, archiving, and reopening work or conversations must stay lightweight without sacrificing reversibility, provenance, existing records, or access boundaries between assistants and conversations.
- Rationale: Users need low-friction organization without risking silent data loss, broken auditability, or cross-conversation / cross-assistant leakage.
- Failure prevented: Lightweight organization actions destroy history, overwrite existing records, or violate access boundaries between different assistants or conversation branches.
- Assumptions: Multiple assistants or conversation branches may coexist in the same workspace and require explicit boundary enforcement.
- Derived specs: [`VISION.md`](../../VISION.md) (Development principle 5), [`VISION.ko.md`](../../VISION.ko.md) (개발 원칙 5), [`AGENTS.md`](../../AGENTS.md) (preserve existing records and access boundaries).
- Revisit when: Galpi's public data-preservation or multi-assistant isolation principles change in `VISION.md` or `AGENTS.md`.

## REQ-PUBLIC-SYNTHETIC-PRIVACY: Keep public examples and verification data synthetic and exclude private conversations, deployment details, and credentials

- Parent: ROOT-REQ-GALPI-WORKSPACE
- Decision class: Durable Requirement
- Validity scope: Durable
- Requirement: Public examples, documentation, and verification data in this repository must remain synthetic; private conversations, private paths, deployment details, and credentials must never be published.
- Rationale: Galpi is a personal workspace developed in a public repository, so real personal or operational data must stay strictly separated from public code, docs, and tests.
- Failure prevented: Private user conversations, local private paths, live deployment details, or credentials leak into public commits, PR descriptions, test fixtures, or documentation.
- Assumptions: Synthetic fixtures and public examples are sufficient to document and verify public repository behavior.
- Derived specs: [`AGENTS.md`](../../AGENTS.md) (synthetic test data and public privacy boundary).
- Revisit when: Public repository disclosure boundaries in `AGENTS.md` are explicitly revised.

---

## Unknowns and unpromoted areas

Direct evidence is currently unavailable in the confirmed public baseline sources (`VISION.md`, `VISION.ko.md`, `AGENTS.md`) for the following areas; they are intentionally left unpromoted rather than inferred:

- **Feature-level durable requirements:** Specific UI layouts, component behaviors, attachment/card presentation details, and runtime HTTP/MCP schema contracts are not promoted as durable requirements here without an explicit user-confirmed requirement source.
- **Historical user decisions:** Any past user choices not documented in public repository sources have direct evidence unavailable here and are not reconstructed or claimed as baseline requirements.
- **Requirement satisfaction status:** Existing automated tests (`tests/` and `runtime/test_*.py`) verify specific implementations and regressions, but mapping complete requirement satisfaction across every durable requirement remains outside this initial baseline.
