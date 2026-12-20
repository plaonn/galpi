"""SQLite-backed store for works, threads, messages, and decision checkpoints."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import (
    DECISION_STATUSES,
    DecisionRecord,
    MessageRecord,
    ThreadRecord,
    WorkRecord,
    derive_thread_decision_detail,
    derive_work_decision_line,
)

DEFAULT_EVIDENCE_MAX_ITEMS = 10
HARD_EVIDENCE_MAX_ITEMS = 50


class GalpiError(Exception):
    """Base error for galpi domain and storage operations."""


class ValidationError(GalpiError):
    """Raised when caller input violates an explicit contract invariant."""


class NotFoundError(GalpiError):
    """Raised when an explicitly referenced entity does not exist."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_str(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string or null")
    stripped = value.strip()
    return stripped if stripped else None


def _string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValidationError(f"{field} must be a list of strings")
    return [x.strip() for x in value if x.strip()]


class GalpiStore:
    """Minimal persistent store implementing scoped context retrieval and acked delivery."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "GalpiStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS works (
                work_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                next_action TEXT NOT NULL DEFAULT '',
                open_questions_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'open',
                submitted_summary TEXT NOT NULL DEFAULT '',
                submitted_at TEXT NULL,
                accepted_note TEXT NOT NULL DEFAULT '',
                accepted_by TEXT NOT NULL DEFAULT '',
                accepted_at TEXT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS threads (
                thread_id TEXT PRIMARY KEY,
                work_id TEXT NULL REFERENCES works(work_id) ON DELETE SET NULL,
                title TEXT NOT NULL DEFAULT '',
                acked_seq INTEGER NOT NULL DEFAULT 0,
                latest_seq INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_threads_work_id ON threads(work_id);

            CREATE TABLE IF NOT EXISTS messages (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL REFERENCES threads(thread_id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                client_msg_id TEXT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(thread_id, seq),
                UNIQUE(thread_id, client_msg_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_thread_seq ON messages(thread_id, seq);

            CREATE TABLE IF NOT EXISTS decisions (
                decision_id TEXT PRIMARY KEY,
                work_id TEXT NULL REFERENCES works(work_id) ON DELETE SET NULL,
                thread_id TEXT NULL REFERENCES threads(thread_id) ON DELETE SET NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                rationale TEXT NOT NULL DEFAULT '',
                options_json TEXT NOT NULL DEFAULT '[]',
                source_message_ids_json TEXT NOT NULL DEFAULT '[]',
                decided_by TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                decided_at TEXT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_decisions_work_status ON decisions(work_id, status);
            CREATE INDEX IF NOT EXISTS idx_decisions_thread ON decisions(thread_id);
            """
        )

    def _begin_immediate(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _row_to_work(self, row: sqlite3.Row) -> WorkRecord:
        return WorkRecord(
            work_id=row["work_id"],
            title=row["title"],
            summary=row["summary"],
            next_action=row["next_action"],
            open_questions=tuple(json.loads(row["open_questions_json"])),
            status=row["status"],
            submitted_summary=row["submitted_summary"],
            submitted_at=row["submitted_at"],
            accepted_note=row["accepted_note"],
            accepted_by=row["accepted_by"],
            accepted_at=row["accepted_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_thread(self, row: sqlite3.Row) -> ThreadRecord:
        return ThreadRecord(
            thread_id=row["thread_id"],
            work_id=row["work_id"],
            title=row["title"],
            acked_seq=int(row["acked_seq"]),
            latest_seq=int(row["latest_seq"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_message(self, row: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            message_id=row["message_id"],
            thread_id=row["thread_id"],
            seq=int(row["seq"]),
            role=row["role"],
            content=row["content"],
            client_msg_id=row["client_msg_id"],
            created_at=row["created_at"],
        )

    def _row_to_decision(self, row: sqlite3.Row) -> DecisionRecord:
        return DecisionRecord(
            decision_id=row["decision_id"],
            work_id=row["work_id"],
            thread_id=row["thread_id"],
            title=row["title"],
            status=row["status"],
            summary=row["summary"],
            rationale=row["rationale"],
            options=tuple(json.loads(row["options_json"])),
            source_message_ids=tuple(json.loads(row["source_message_ids_json"])),
            decided_by=row["decided_by"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            decided_at=row["decided_at"],
        )

    def _get_work_or_raise(self, work_id: str) -> WorkRecord:
        row = self._conn.execute("SELECT * FROM works WHERE work_id = ?", (work_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"work not found: {work_id}")
        return self._row_to_work(row)

    def _get_thread_or_raise(self, thread_id: str) -> ThreadRecord:
        row = self._conn.execute(
            "SELECT * FROM threads WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"thread not found: {thread_id}")
        return self._row_to_thread(row)

    def _work_compact_dict(self, work: WorkRecord) -> dict[str, Any]:
        approved_rows = self._conn.execute(
            """
            SELECT * FROM decisions
            WHERE work_id = ? AND status = 'approved'
            ORDER BY COALESCE(decided_at, updated_at) ASC, decision_id ASC
            """,
            (work.work_id,),
        ).fetchall()
        approved_decisions = [
            derive_work_decision_line(self._row_to_decision(row)) for row in approved_rows
        ]
        thread_rows = self._conn.execute(
            """
            SELECT thread_id, title, acked_seq, latest_seq
            FROM threads
            WHERE work_id = ?
            ORDER BY created_at ASC, thread_id ASC
            """,
            (work.work_id,),
        ).fetchall()
        linked_threads = [
            {
                "thread_id": r["thread_id"],
                "title": r["title"],
                "unacked_count": max(0, int(r["latest_seq"]) - int(r["acked_seq"])),
            }
            for r in thread_rows
        ]
        return {
            "work_id": work.work_id,
            "title": work.title,
            "summary": work.summary,
            "status": work.status,
            "active": work.active,
            "awaiting_user_acceptance": work.awaiting_user_acceptance,
            "submitted_summary": work.submitted_summary,
            "next_action": work.next_action,
            "open_questions": list(work.open_questions),
            "approved_decisions": approved_decisions,
            "linked_threads": linked_threads,
            "updated_at": work.updated_at,
        }

    # --- Work operations ---

    def work_upsert(
        self,
        *,
        work_id: str | None = None,
        title: str | None = None,
        summary: str | None = None,
        next_action: str | None = None,
        open_questions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a work (without requiring any conversation) or update an existing work."""
        now = _utc_now()
        self._begin_immediate()
        try:
            existing = None
            if work_id is not None:
                work_id = _require_non_empty_str(work_id, "work_id")
                row = self._conn.execute(
                    "SELECT * FROM works WHERE work_id = ?", (work_id,)
                ).fetchone()
                if row is not None:
                    existing = self._row_to_work(row)

            if existing is None:
                resolved_id = work_id or _new_id("wrk")
                resolved_title = _require_non_empty_str(title, "title")
                resolved_summary = summary.strip() if isinstance(summary, str) else ""
                if summary is not None and not isinstance(summary, str):
                    raise ValidationError("summary must be a string")
                resolved_next = next_action.strip() if isinstance(next_action, str) else ""
                if next_action is not None and not isinstance(next_action, str):
                    raise ValidationError("next_action must be a string")
                resolved_questions = _string_list(open_questions, "open_questions")
                self._conn.execute(
                    """
                    INSERT INTO works (
                        work_id, title, summary, next_action, open_questions_json,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?)
                    """,
                    (
                        resolved_id,
                        resolved_title,
                        resolved_summary,
                        resolved_next,
                        json.dumps(resolved_questions, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                created = True
            else:
                resolved_id = existing.work_id
                resolved_title = (
                    _require_non_empty_str(title, "title") if title is not None else existing.title
                )
                if summary is not None and not isinstance(summary, str):
                    raise ValidationError("summary must be a string")
                resolved_summary = summary.strip() if summary is not None else existing.summary
                if next_action is not None and not isinstance(next_action, str):
                    raise ValidationError("next_action must be a string")
                resolved_next = (
                    next_action.strip() if next_action is not None else existing.next_action
                )
                resolved_questions = (
                    _string_list(open_questions, "open_questions")
                    if open_questions is not None
                    else list(existing.open_questions)
                )
                self._conn.execute(
                    """
                    UPDATE works
                    SET title = ?, summary = ?, next_action = ?, open_questions_json = ?, updated_at = ?
                    WHERE work_id = ?
                    """,
                    (
                        resolved_title,
                        resolved_summary,
                        resolved_next,
                        json.dumps(resolved_questions, ensure_ascii=False),
                        now,
                        resolved_id,
                    ),
                )
                created = False

            work = self._get_work_or_raise(resolved_id)
            result = self._work_compact_dict(work)
            result["created"] = created
            self._conn.execute("COMMIT")
            return result
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def work_transition(
        self,
        *,
        work_id: str,
        action: str,
        summary: str | None = None,
        note: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Transition work between open, submitted (still active), and accepted (closed)."""
        work_id = _require_non_empty_str(work_id, "work_id")
        action = _require_non_empty_str(action, "action")
        if action not in ("submit", "accept", "reopen"):
            raise ValidationError("action must be one of: submit, accept, reopen")

        now = _utc_now()
        self._begin_immediate()
        try:
            work = self._get_work_or_raise(work_id)
            if action == "submit":
                submitted_summary = (
                    _require_non_empty_str(summary, "summary")
                    if summary is not None
                    else work.submitted_summary
                )
                self._conn.execute(
                    """
                    UPDATE works
                    SET status = 'submitted', submitted_summary = ?, submitted_at = ?, updated_at = ?
                    WHERE work_id = ?
                    """,
                    (submitted_summary, now, now, work_id),
                )
            elif action == "accept":
                accepted_note = note.strip() if isinstance(note, str) else ""
                if note is not None and not isinstance(note, str):
                    raise ValidationError("note must be a string")
                accepted_by = actor.strip() if isinstance(actor, str) else "user"
                if actor is not None and not isinstance(actor, str):
                    raise ValidationError("actor must be a string")
                self._conn.execute(
                    """
                    UPDATE works
                    SET status = 'accepted', accepted_note = ?, accepted_by = ?, accepted_at = ?, updated_at = ?
                    WHERE work_id = ?
                    """,
                    (accepted_note, accepted_by, now, now, work_id),
                )
            elif action == "reopen":
                self._conn.execute(
                    """
                    UPDATE works
                    SET status = 'open', updated_at = ?
                    WHERE work_id = ?
                    """,
                    (now, work_id),
                )

            updated = self._get_work_or_raise(work_id)
            result = self._work_compact_dict(updated)
            result["previous_status"] = work.status
            self._conn.execute("COMMIT")
            return result
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def works_list(self, *, include_accepted: bool = False) -> dict[str, Any]:
        """List works with compact metadata only (never loads conversation bodies)."""
        if not isinstance(include_accepted, bool):
            raise ValidationError("include_accepted must be a boolean")
        if include_accepted:
            rows = self._conn.execute(
                "SELECT * FROM works ORDER BY updated_at DESC, work_id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM works WHERE status != 'accepted' ORDER BY updated_at DESC, work_id ASC"
            ).fetchall()

        works = []
        for row in rows:
            work = self._row_to_work(row)
            works.append(self._work_compact_dict(work))
        return {
            "include_accepted": include_accepted,
            "count": len(works),
            "works": works,
        }

    # --- Thread operations ---

    def thread_open(
        self,
        *,
        thread_id: str | None = None,
        work_id: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Open a new conversation thread. work_id is optional (conversation without work)."""
        now = _utc_now()
        resolved_work_id = _optional_str(work_id, "work_id")
        if title is not None and not isinstance(title, str):
            raise ValidationError("title must be a string")
        resolved_title = title.strip() if title is not None else ""

        self._begin_immediate()
        try:
            if resolved_work_id is not None:
                self._get_work_or_raise(resolved_work_id)

            resolved_id = (
                _require_non_empty_str(thread_id, "thread_id")
                if thread_id is not None
                else _new_id("thr")
            )
            exists = self._conn.execute(
                "SELECT 1 FROM threads WHERE thread_id = ?", (resolved_id,)
            ).fetchone()
            if exists is not None:
                raise ValidationError(f"thread already exists: {resolved_id}")

            self._conn.execute(
                """
                INSERT INTO threads (thread_id, work_id, title, acked_seq, latest_seq, created_at, updated_at)
                VALUES (?, ?, ?, 0, 0, ?, ?)
                """,
                (resolved_id, resolved_work_id, resolved_title, now, now),
            )
            thread = self._get_thread_or_raise(resolved_id)
            self._conn.execute("COMMIT")
            return {
                "thread_id": thread.thread_id,
                "work_id": thread.work_id,
                "title": thread.title,
                "acked_seq": thread.acked_seq,
                "latest_seq": thread.latest_seq,
                "created_at": thread.created_at,
            }
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def thread_link(
        self,
        *,
        thread_id: str,
        work_id: str | None,
    ) -> dict[str, Any]:
        """Attach an existing thread to a work (or detach with work_id=null).

        When an unlinked thread is linked to a work, any unowned decisions (work_id IS NULL)
        recorded on that thread are attached to the same work so pre-work decisions carry over.
        """
        thread_id = _require_non_empty_str(thread_id, "thread_id")
        resolved_work_id = _optional_str(work_id, "work_id")
        now = _utc_now()

        self._begin_immediate()
        try:
            thread = self._get_thread_or_raise(thread_id)
            if resolved_work_id is not None:
                self._get_work_or_raise(resolved_work_id)

            self._conn.execute(
                "UPDATE threads SET work_id = ?, updated_at = ? WHERE thread_id = ?",
                (resolved_work_id, now, thread_id),
            )

            attached_decisions = 0
            if thread.work_id is None and resolved_work_id is not None:
                cur = self._conn.execute(
                    """
                    UPDATE decisions
                    SET work_id = ?, updated_at = ?
                    WHERE thread_id = ? AND work_id IS NULL
                    """,
                    (resolved_work_id, now, thread_id),
                )
                attached_decisions = cur.rowcount

            updated = self._get_thread_or_raise(thread_id)
            self._conn.execute("COMMIT")
            return {
                "thread_id": updated.thread_id,
                "previous_work_id": thread.work_id,
                "work_id": updated.work_id,
                "attached_decision_count": attached_decisions,
            }
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    # --- Message routing & ack ---

    def message_post(
        self,
        *,
        thread_id: str,
        role: str,
        content: str,
        client_msg_id: str | None = None,
    ) -> dict[str, Any]:
        """Route a new conversation message strictly to the explicitly named thread_id."""
        thread_id = _require_non_empty_str(thread_id, "thread_id")
        role = _require_non_empty_str(role, "role")
        if not isinstance(content, str) or not content.strip():
            raise ValidationError("content must be a non-empty string")
        resolved_client_msg_id = _optional_str(client_msg_id, "client_msg_id")
        now = _utc_now()

        self._begin_immediate()
        try:
            thread = self._get_thread_or_raise(thread_id)

            if resolved_client_msg_id is not None:
                existing_row = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE thread_id = ? AND client_msg_id = ?
                    """,
                    (thread_id, resolved_client_msg_id),
                ).fetchone()
                if existing_row is not None:
                    existing_msg = self._row_to_message(existing_row)
                    if existing_msg.role != role or existing_msg.content != content:
                        raise ValidationError(
                            f"client_msg_id already used with different payload: {resolved_client_msg_id}"
                        )
                    self._conn.execute("COMMIT")
                    out = existing_msg.to_dict()
                    out["work_id"] = thread.work_id
                    out["deduplicated"] = True
                    return out

            next_seq = thread.latest_seq + 1
            message_id = _new_id("msg")
            self._conn.execute(
                """
                INSERT INTO messages (message_id, thread_id, seq, role, content, client_msg_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (message_id, thread_id, next_seq, role, content, resolved_client_msg_id, now),
            )
            self._conn.execute(
                "UPDATE threads SET latest_seq = ?, updated_at = ? WHERE thread_id = ?",
                (next_seq, now, thread_id),
            )
            if thread.work_id is not None:
                self._conn.execute(
                    "UPDATE works SET updated_at = ? WHERE work_id = ?",
                    (now, thread.work_id),
                )

            msg_row = self._conn.execute(
                "SELECT * FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
            msg = self._row_to_message(msg_row)
            self._conn.execute("COMMIT")
            out = msg.to_dict()
            out["work_id"] = thread.work_id
            out["deduplicated"] = False
            return out
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def messages_ack(self, *, thread_id: str, upto_seq: int) -> dict[str, Any]:
        """Acknowledge processing of messages up to upto_seq (inclusive, idempotent)."""
        thread_id = _require_non_empty_str(thread_id, "thread_id")
        if isinstance(upto_seq, bool) or not isinstance(upto_seq, int) or upto_seq < 0:
            raise ValidationError("upto_seq must be a non-negative integer")

        now = _utc_now()
        self._begin_immediate()
        try:
            thread = self._get_thread_or_raise(thread_id)
            if upto_seq > thread.latest_seq:
                raise ValidationError(
                    f"upto_seq ({upto_seq}) exceeds thread latest_seq ({thread.latest_seq})"
                )
            new_acked = max(thread.acked_seq, upto_seq)
            if new_acked != thread.acked_seq:
                self._conn.execute(
                    "UPDATE threads SET acked_seq = ?, updated_at = ? WHERE thread_id = ?",
                    (new_acked, now, thread_id),
                )
            updated = self._get_thread_or_raise(thread_id)
            self._conn.execute("COMMIT")
            return {
                "thread_id": updated.thread_id,
                "previous_acked_seq": thread.acked_seq,
                "acked_seq": updated.acked_seq,
                "latest_seq": updated.latest_seq,
                "remaining_unacked_count": updated.unacked_count,
            }
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    # --- Decision checkpoints (single record -> detail & one-line views) ---

    def decision_upsert(
        self,
        *,
        decision_id: str | None = None,
        work_id: str | None = None,
        thread_id: str | None = None,
        title: str | None = None,
        status: str | None = None,
        summary: str | None = None,
        rationale: str | None = None,
        options: list[str] | None = None,
        source_message_ids: list[str] | None = None,
        decided_by: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a single decision checkpoint record and return both derived views."""
        now = _utc_now()
        self._begin_immediate()
        try:
            existing: DecisionRecord | None = None
            if decision_id is not None:
                decision_id = _require_non_empty_str(decision_id, "decision_id")
                row = self._conn.execute(
                    "SELECT * FROM decisions WHERE decision_id = ?", (decision_id,)
                ).fetchone()
                if row is not None:
                    existing = self._row_to_decision(row)

            explicit_thread_id = _optional_str(thread_id, "thread_id")
            explicit_work_id = _optional_str(work_id, "work_id")

            resolved_thread_id = (
                explicit_thread_id
                if thread_id is not None
                else (existing.thread_id if existing else None)
            )
            thread_obj = (
                self._get_thread_or_raise(resolved_thread_id)
                if resolved_thread_id is not None
                else None
            )

            if work_id is not None:
                resolved_work_id = explicit_work_id
            elif existing is not None:
                resolved_work_id = existing.work_id
            elif thread_obj is not None:
                resolved_work_id = thread_obj.work_id
            else:
                resolved_work_id = None

            if resolved_work_id is not None:
                self._get_work_or_raise(resolved_work_id)

            if existing is None:
                resolved_id = decision_id or _new_id("dec")
                resolved_title = _require_non_empty_str(title, "title")
                resolved_status = status if status is not None else "proposed"
                if resolved_status not in DECISION_STATUSES:
                    raise ValidationError(
                        f"status must be one of: {', '.join(DECISION_STATUSES)}"
                    )
                resolved_summary = _require_non_empty_str(summary, "summary")
                if rationale is not None and not isinstance(rationale, str):
                    raise ValidationError("rationale must be a string")
                resolved_rationale = rationale.strip() if rationale is not None else ""
                resolved_options = _string_list(options, "options")
                resolved_sources = _string_list(source_message_ids, "source_message_ids")
                if decided_by is not None and not isinstance(decided_by, str):
                    raise ValidationError("decided_by must be a string")
                resolved_decided_by = decided_by.strip() if decided_by is not None else ""
                decided_at = now if resolved_status == "approved" else None

                self._conn.execute(
                    """
                    INSERT INTO decisions (
                        decision_id, work_id, thread_id, title, status, summary,
                        rationale, options_json, source_message_ids_json,
                        decided_by, created_at, updated_at, decided_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        resolved_id,
                        resolved_work_id,
                        resolved_thread_id,
                        resolved_title,
                        resolved_status,
                        resolved_summary,
                        resolved_rationale,
                        json.dumps(resolved_options, ensure_ascii=False),
                        json.dumps(resolved_sources, ensure_ascii=False),
                        resolved_decided_by,
                        now,
                        now,
                        decided_at,
                    ),
                )
                created = True
            else:
                resolved_id = existing.decision_id
                resolved_title = (
                    _require_non_empty_str(title, "title") if title is not None else existing.title
                )
                resolved_status = status if status is not None else existing.status
                if resolved_status not in DECISION_STATUSES:
                    raise ValidationError(
                        f"status must be one of: {', '.join(DECISION_STATUSES)}"
                    )
                resolved_summary = (
                    _require_non_empty_str(summary, "summary")
                    if summary is not None
                    else existing.summary
                )
                if rationale is not None and not isinstance(rationale, str):
                    raise ValidationError("rationale must be a string")
                resolved_rationale = (
                    rationale.strip() if rationale is not None else existing.rationale
                )
                resolved_options = (
                    _string_list(options, "options")
                    if options is not None
                    else list(existing.options)
                )
                resolved_sources = (
                    _string_list(source_message_ids, "source_message_ids")
                    if source_message_ids is not None
                    else list(existing.source_message_ids)
                )
                if decided_by is not None and not isinstance(decided_by, str):
                    raise ValidationError("decided_by must be a string")
                resolved_decided_by = (
                    decided_by.strip() if decided_by is not None else existing.decided_by
                )
                if resolved_status == "approved":
                    decided_at = existing.decided_at or now
                else:
                    decided_at = existing.decided_at

                self._conn.execute(
                    """
                    UPDATE decisions
                    SET work_id = ?, thread_id = ?, title = ?, status = ?, summary = ?,
                        rationale = ?, options_json = ?, source_message_ids_json = ?,
                        decided_by = ?, updated_at = ?, decided_at = ?
                    WHERE decision_id = ?
                    """,
                    (
                        resolved_work_id,
                        resolved_thread_id,
                        resolved_title,
                        resolved_status,
                        resolved_summary,
                        resolved_rationale,
                        json.dumps(resolved_options, ensure_ascii=False),
                        json.dumps(resolved_sources, ensure_ascii=False),
                        resolved_decided_by,
                        now,
                        decided_at,
                        resolved_id,
                    ),
                )
                created = False

            if resolved_work_id is not None:
                self._conn.execute(
                    "UPDATE works SET updated_at = ? WHERE work_id = ?",
                    (now, resolved_work_id),
                )

            row = self._conn.execute(
                "SELECT * FROM decisions WHERE decision_id = ?", (resolved_id,)
            ).fetchone()
            record = self._row_to_decision(row)
            self._conn.execute("COMMIT")
            return {
                "decision_id": record.decision_id,
                "created": created,
                "thread_view": derive_thread_decision_detail(record),
                "work_view": derive_work_decision_line(record),
            }
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    # --- Compact context retrieval ---

    def context_get(
        self,
        *,
        thread_id: str | None = None,
        work_id: str | None = None,
        view: str = "compact",
    ) -> dict[str, Any]:
        """Return compact scoped context for a thread and/or work without consuming messages."""
        resolved_thread_id = _optional_str(thread_id, "thread_id")
        resolved_work_id = _optional_str(work_id, "work_id")
        if resolved_thread_id is None and resolved_work_id is None:
            raise ValidationError("at least one of thread_id or work_id is required")
        if view not in ("compact", "thread_detail"):
            raise ValidationError("view must be 'compact' or 'thread_detail'")

        thread_obj: ThreadRecord | None = None
        if resolved_thread_id is not None:
            thread_obj = self._get_thread_or_raise(resolved_thread_id)
            if resolved_work_id is not None and thread_obj.work_id != resolved_work_id:
                raise ValidationError(
                    f"thread {resolved_thread_id} is linked to work {thread_obj.work_id!r}, "
                    f"not {resolved_work_id!r}"
                )
            resolved_work_id = thread_obj.work_id

        work_payload: dict[str, Any] | None = None
        if resolved_work_id is not None:
            work_obj = self._get_work_or_raise(resolved_work_id)
            work_payload = self._work_compact_dict(work_obj)

        thread_payload: dict[str, Any] | None = None
        if thread_obj is not None:
            msg_rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE thread_id = ? AND seq > ?
                ORDER BY seq ASC
                """,
                (thread_obj.thread_id, thread_obj.acked_seq),
            ).fetchall()
            new_messages = [self._row_to_message(r).to_dict() for r in msg_rows]
            ack_upto_seq = (
                int(msg_rows[-1]["seq"]) if msg_rows else thread_obj.acked_seq
            )
            thread_payload = {
                "thread_id": thread_obj.thread_id,
                "title": thread_obj.title,
                "work_id": thread_obj.work_id,
                "acked_seq": thread_obj.acked_seq,
                "latest_seq": thread_obj.latest_seq,
                "ack_upto_seq": ack_upto_seq,
                "new_messages": new_messages,
            }

            if thread_obj.work_id is None:
                unlinked_approved = self._conn.execute(
                    """
                    SELECT * FROM decisions
                    WHERE thread_id = ? AND work_id IS NULL AND status = 'approved'
                    ORDER BY COALESCE(decided_at, updated_at) ASC, decision_id ASC
                    """,
                    (thread_obj.thread_id,),
                ).fetchall()
                thread_payload["approved_decisions"] = [
                    derive_work_decision_line(self._row_to_decision(r))
                    for r in unlinked_approved
                ]

            if view == "thread_detail":
                dec_rows = self._conn.execute(
                    """
                    SELECT * FROM decisions
                    WHERE thread_id = ?
                    ORDER BY created_at ASC, decision_id ASC
                    """,
                    (thread_obj.thread_id,),
                ).fetchall()
                thread_payload["decision_cards"] = [
                    derive_thread_decision_detail(self._row_to_decision(r))
                    for r in dec_rows
                ]

        return {
            "view": view,
            "work": work_payload,
            "thread": thread_payload,
        }

    # --- Bounded raw evidence lookup by explicit IDs ---

    def evidence_get(
        self,
        *,
        message_ids: list[str] | None = None,
        decision_ids: list[str] | None = None,
        max_items: int = DEFAULT_EVIDENCE_MAX_ITEMS,
        max_chars_per_item: int | None = None,
    ) -> dict[str, Any]:
        """Fetch raw evidence ONLY for explicitly requested message/decision IDs within a bound."""
        msg_ids = list(dict.fromkeys(_string_list(message_ids, "message_ids")))
        dec_ids = list(dict.fromkeys(_string_list(decision_ids, "decision_ids")))
        if not msg_ids and not dec_ids:
            raise ValidationError("at least one explicit message_id or decision_id is required")

        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
            raise ValidationError("max_items must be an integer >= 1")
        if max_items > HARD_EVIDENCE_MAX_ITEMS:
            raise ValidationError(
                f"max_items ({max_items}) exceeds hard limit ({HARD_EVIDENCE_MAX_ITEMS})"
            )

        if max_chars_per_item is not None:
            if (
                isinstance(max_chars_per_item, bool)
                or not isinstance(max_chars_per_item, int)
                or max_chars_per_item < 1
            ):
                raise ValidationError("max_chars_per_item must be an integer >= 1")

        total_requested = len(msg_ids) + len(dec_ids)
        if total_requested > max_items:
            raise ValidationError(
                f"requested {total_requested} items exceeds max_items bound ({max_items})"
            )

        messages_out: list[dict[str, Any]] = []
        not_found_messages: list[str] = []
        if msg_ids:
            placeholders = ",".join("?" for _ in msg_ids)
            rows = self._conn.execute(
                f"""
                SELECT m.*, t.work_id AS thread_work_id
                FROM messages m
                JOIN threads t ON t.thread_id = m.thread_id
                WHERE m.message_id IN ({placeholders})
                """,
                msg_ids,
            ).fetchall()
            by_id = {r["message_id"]: r for r in rows}
            for mid in msg_ids:
                row = by_id.get(mid)
                if row is None:
                    not_found_messages.append(mid)
                    continue
                item = self._row_to_message(row).to_dict()
                item["work_id"] = row["thread_work_id"]
                if max_chars_per_item is not None and len(item["content"]) > max_chars_per_item:
                    item["original_chars"] = len(item["content"])
                    item["content"] = item["content"][:max_chars_per_item]
                    item["truncated"] = True
                else:
                    item["truncated"] = False
                messages_out.append(item)

        decisions_out: list[dict[str, Any]] = []
        not_found_decisions: list[str] = []
        if dec_ids:
            placeholders = ",".join("?" for _ in dec_ids)
            rows = self._conn.execute(
                f"SELECT * FROM decisions WHERE decision_id IN ({placeholders})",
                dec_ids,
            ).fetchall()
            by_id = {r["decision_id"]: r for r in rows}
            for did in dec_ids:
                row = by_id.get(did)
                if row is None:
                    not_found_decisions.append(did)
                    continue
                detail = derive_thread_decision_detail(self._row_to_decision(row))
                if max_chars_per_item is not None and len(detail["rationale"]) > max_chars_per_item:
                    detail["original_rationale_chars"] = len(detail["rationale"])
                    detail["rationale"] = detail["rationale"][:max_chars_per_item]
                    detail["truncated"] = True
                else:
                    detail["truncated"] = False
                decisions_out.append(detail)

        return {
            "max_items": max_items,
            "requested_count": total_requested,
            "messages": messages_out,
            "decisions": decisions_out,
            "not_found_message_ids": not_found_messages,
            "not_found_decision_ids": not_found_decisions,
        }

    # --- Local benchmark / inspection helper (NOT exposed as default MCP context) ---

    def export_raw_corpus(self, *, work_id: str | None = None) -> dict[str, Any]:
        """Export full raw stored records for local size comparison benchmarks only."""
        if work_id is not None:
            work_rows = self._conn.execute(
                "SELECT * FROM works WHERE work_id = ? ORDER BY created_at ASC", (work_id,)
            ).fetchall()
            thread_rows = self._conn.execute(
                "SELECT * FROM threads WHERE work_id = ? ORDER BY created_at ASC", (work_id,)
            ).fetchall()
            thread_ids = [r["thread_id"] for r in thread_rows]
            if thread_ids:
                placeholders = ",".join("?" for _ in thread_ids)
                msg_rows = self._conn.execute(
                    f"SELECT * FROM messages WHERE thread_id IN ({placeholders}) ORDER BY thread_id ASC, seq ASC",
                    thread_ids,
                ).fetchall()
            else:
                msg_rows = []
            dec_rows = self._conn.execute(
                "SELECT * FROM decisions WHERE work_id = ? ORDER BY created_at ASC", (work_id,)
            ).fetchall()
        else:
            work_rows = self._conn.execute(
                "SELECT * FROM works ORDER BY created_at ASC"
            ).fetchall()
            thread_rows = self._conn.execute(
                "SELECT * FROM threads ORDER BY created_at ASC"
            ).fetchall()
            msg_rows = self._conn.execute(
                "SELECT * FROM messages ORDER BY thread_id ASC, seq ASC"
            ).fetchall()
            dec_rows = self._conn.execute(
                "SELECT * FROM decisions ORDER BY created_at ASC"
            ).fetchall()

        return {
            "works": [dict(r) for r in work_rows],
            "threads": [dict(r) for r in thread_rows],
            "messages": [self._row_to_message(r).to_dict() for r in msg_rows],
            "decisions": [
                derive_thread_decision_detail(self._row_to_decision(r)) for r in dec_rows
            ],
        }
