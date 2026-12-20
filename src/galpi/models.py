"""Core domain records and single-source view derivations for galpi."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

WORK_STATUSES = ("open", "submitted", "accepted")
DECISION_STATUSES = ("proposed", "approved", "superseded", "rejected")


def _single_line(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class WorkRecord:
    work_id: str
    title: str
    summary: str
    next_action: str
    open_questions: tuple[str, ...]
    status: str
    submitted_summary: str
    submitted_at: str | None
    accepted_note: str
    accepted_by: str
    accepted_at: str | None
    created_at: str
    updated_at: str

    @property
    def active(self) -> bool:
        """A work stays active until the user explicitly accepts it."""
        return self.status != "accepted"

    @property
    def awaiting_user_acceptance(self) -> bool:
        return self.status == "submitted"


@dataclass(frozen=True)
class ThreadRecord:
    thread_id: str
    work_id: str | None
    title: str
    acked_seq: int
    latest_seq: int
    created_at: str
    updated_at: str

    @property
    def unacked_count(self) -> int:
        return max(0, self.latest_seq - self.acked_seq)


@dataclass(frozen=True)
class MessageRecord:
    message_id: str
    thread_id: str
    seq: int
    role: str
    content: str
    client_msg_id: str | None
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "thread_id": self.thread_id,
            "seq": self.seq,
            "role": self.role,
            "content": self.content,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class DecisionRecord:
    decision_id: str
    work_id: str | None
    thread_id: str | None
    title: str
    status: str
    summary: str
    rationale: str
    options: tuple[str, ...]
    source_message_ids: tuple[str, ...]
    decided_by: str
    created_at: str
    updated_at: str
    decided_at: str | None


def derive_work_decision_line(record: DecisionRecord) -> dict[str, Any]:
    """Derive compact one-line work-view status from the single decision record."""
    title = _single_line(record.title)
    summary = _single_line(record.summary)
    one_line = f"[{record.status}] {title}: {summary}" if summary else f"[{record.status}] {title}"
    return {
        "decision_id": record.decision_id,
        "status": record.status,
        "one_line": one_line,
    }


def derive_thread_decision_detail(record: DecisionRecord) -> dict[str, Any]:
    """Derive detailed conversation-view decision card from the same decision record."""
    return {
        "decision_id": record.decision_id,
        "work_id": record.work_id,
        "thread_id": record.thread_id,
        "title": record.title,
        "status": record.status,
        "summary": record.summary,
        "rationale": record.rationale,
        "options": list(record.options),
        "source_message_ids": list(record.source_message_ids),
        "decided_by": record.decided_by,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "decided_at": record.decided_at,
        "one_line": derive_work_decision_line(record)["one_line"],
    }
