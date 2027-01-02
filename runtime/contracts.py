"""Versioned assistant statements. Authority comes from the transaction that consumes them.

No backfill. A missing contract is a legacy call, never a statement of no work.
Receipts use the existing immutable event stream. Message IDs and event IDs,
unlike second-resolution timestamps or prose, order evidence and restorations.
"""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer

import review as rv
from store import Refused, USER, clean

ID = Annotated[int, Field(strict=True, gt=0, lt=1 << 63)]
Task = Annotated[str, Field(pattern=r"^T-[1-9][0-9]{0,17}$")]


class V1(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    v: Annotated[int, Field(ge=1, le=1)]


Objective = Literal["research", "measurement", "verification", "implementation"]


class Scoped(V1):
    scope: Literal["delivery", "external"]
    outside: Literal["none", "excluded", "awaiting_approval"]

    @model_serializer(mode="wrap")
    def receipt(self, serialize):
        # Old v1 receipts are compared exactly on retries and after user consent.
        data = serialize(self)
        for key in ("objective", "attestation", "findings", "late"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class Plan(Scoped):
    review: Literal["required", "unknown", "report"]
    warning: ID | None = None
    objective: Objective | None = None


class Reply(V1):
    responsibility: Literal["none", "take", "held", "resume", "deliver", "archive"]
    plan: Plan | None = None
    turn: ID | None = None


class Notice(V1):
    responsibility: Literal["none", "held", "deliver", "archive", "delivered"]
    turn: ID | None = None
    warning: ID | None = None


class Attestation(BaseModel):
    model_config = V1.model_config
    objective: Objective
    evidence_event: ID


class Result(Scoped):
    attestation: Attestation | None = None
    status: Literal["completed", "incomplete", "failed"]
    pending: Annotated[list[str], Field(max_length=20)]
    follow_up: Literal["none", "review"] | Task
    follow_turn: ID | None = None
    sources: Annotated[list[ID], Field(min_length=1, max_length=20)]
    consent: ID | None = None
    prior_event: ID | None = None
    findings: Annotated[list[str], Field(max_length=20)] | None = None
    late: bool | None = None


class Settlement(V1):
    revision: Annotated[int, Field(ge=0, lt=1 << 63)]
    event: ID


class Naming(V1):
    source: Literal["excerpt", "assistant"]


FIELDS = frozenset(name for model in (Plan, Reply, Notice, Attestation, Result, Settlement, Naming) for name in model.model_fields)


def parse(model, value):
    if value is None:
        return None
    try:
        return model.model_validate(value)
    except ValidationError as error:
        wrong = {}
        for e in error.errors(include_url=False, include_input=False):
            path = ".".join(x for x in e["loc"] if x in FIELDS)  # only names of the public schema
            path = f"contract.{path}" if path else "contract"
            wrong[path] = (f" (허용 값: {e['ctx']['expected']})" if e["type"] == "literal_error" else
                           " (필수)" if e["type"] == "missing" else
                           " (지원하지 않는 필드가 있음)" if e["type"] == "extra_forbidden" else "")
        raise Refused("contract의 버전, 필수 항목과 값의 형식을 확인하세요. 확인할 필드: "
                      + ", ".join(k + v for k, v in sorted(wrong.items()))) from None


def require(ok, why="업무 계약과 실제 기록이 다릅니다. 다시 확인해 주세요."):
    """Say `why` when it rests only on what the caller sent, or on work already shown to be the caller's own. Where the check is
    whether something is theirs at all, leave it out: the plain sentence tells nothing about what they may not see."""
    if not ok:
        raise Refused(why)


def check_ids(*ids):
    require(all(type(i) is int and 0 < i < 1 << 63 for i in ids), "올바른 번호가 필요합니다.")


def plan_for(db, ident):
    row = db.execute("SELECT data,id FROM events WHERE ref=? AND action='업무 범위' ORDER BY id LIMIT 1", (f"T-{ident}",)).fetchone()
    return json.loads(row[0]) | {"event": row["id"]} if row else None


def receipt(db, message):
    row = db.execute("SELECT id,data FROM events WHERE ref=? AND action='메시지 계약'", (f"message-{message}",)).fetchone()
    return json.loads(row["data"]) | {"event": row["id"]} if row else None


def revision(db, message):
    return db.execute("SELECT COALESCE(MAX(id),0) FROM loose_log WHERE message=?", (message,)).fetchone()[0]


def archive_event(db, chat):
    return db.execute("SELECT * FROM events WHERE ref=? AND action='갈래 보관' ORDER BY id DESC LIMIT 1", (f"H-{chat}",)).fetchone()


REPORT_MODE = 'contract.review와 report_only가 다릅니다. review="report"이면 report_only=true, "required"나 "unknown"이면 report_only를 빼거나 false로 적으세요.'
FUTURE = "next_check는 지금보다 뒤의 시각으로 적어 주세요."
# One sentence for every way a proof does not hold, so that it says nothing about whose a named record is or how it stands.
REPROOF = ("이 근거로는 경고를 정리할 수 없습니다. my_warnings의 revision·event를 다시 읽고, 연결할 내 작업은 get_record로 확인한 뒤 "
           "how, work, said, contract.event를 맞춰 주세요.")

# Why a moved task is not closed without review. Each names what did not hold; none of them is mended by making a record up.
UNPROVEN = "대화를 옮긴 기록이 처음 계약한 대화부터 지금 자리까지 빠짐없이 확인되지 않아 검수하세요."
UNASKED = "누가 옮기게 했는지 남지 않은 이동이 있어 검수하세요."
UNHEARD = "옮겨 다닌 대화에 이 작업에 대해 확인하지 못한 사용자의 말이 있어 검수하세요."
MOVED_LATE = "대화를 옮긴 작업의 후행 결과는 검수하세요."
# What changes who does a task, or whose it is, after it was taken on.
HANDED = ("다시 맡김", "승계", "내 일로 바꿈", "이전 작업 대체")

# A bare loose bit does not establish explicit responsibility. Use the same
# structural classification for display and report protection, so an inferred
# row cannot silently block a report while absent from the diagnostic view.
ACTIVE_WARNING = """(m.loose AND (
    EXISTS(SELECT 1 FROM events e WHERE e.ref='message-'||m.id AND e.action='메시지 계약'
           AND json_extract(e.data,'$.contract.responsibility') IN ('deliver','archive')) OR
    EXISTS(SELECT 1 FROM loose_log l WHERE l.message=m.id AND l.how='again' AND l.actor='user')))"""
BLOCKING_WARNING = ACTIVE_WARNING


class Contracts:
    def _plan(self, db, now, me, ident, asked, plan, report_only):
        t = self.s._task(db, ident)
        require(plan and report_only == (plan.review == "report"), REPORT_MODE)
        require(not plan.objective or plan.scope == "external",
                'contract.objective는 contract.scope="external"에서만 씁니다. 외부 조사·측정·검증·구현이면 scope를 "external"로, '
                '여기서 답만 전달하는 "delivery"면 objective를 빼세요.')
        require(not report_only or plan.scope == "delivery" or plan.objective,
                "보고로 끝낼 외부 조사·측정·검증·구현은 맡을 때 objective를 명시하세요.")
        # Words said elsewhere count only through the placement validated in this same transaction.
        origin = self._origin_of(db, t, asked)
        require(not origin or self._placed(db, t)["chat"] == t["chat"]
                and self._chat(db, f"H-{origin['chat']}")["who"] == me == self._chat(db, f"H-{t['chat']}")["who"])
        require(asked and len(asked) <= 20 and all(m["sender"] == USER
                and (m["chat"] == t["chat"] or origin and m["id"] in origin["messages"])
                and not self._written(db, m) for m in asked),
                "업무 계약의 원문은 작업이 속할 대화(또는 destination으로 보낸 말의 원래 대화)에서 사용자가 직접 한 말 1~20개여야 합니다. "
                "read_chat에서 번호와 대화를 확인하세요. 다른 대화의 말은 나눠 등록하세요.")
        if plan.warning:
            original = self._warning(db, me, plan.warning)
            rec = original and receipt(db, original["id"])
            require(plan.scope == "delivery", 'contract.warning으로 경고를 맡는 작업은 contract.scope="delivery"여야 합니다.')
            require(original and original["loose"] and original["chat"] == t["chat"] and rec
                    and rec["contract"]["responsibility"] == "deliver"
                    and any(db.execute("SELECT 1 FROM reply_edges WHERE message=? AND parent=? AND owner=?",
                                       (plan.warning, m["id"], me)).fetchone() for m in asked),
                    "contract.warning은 my_warnings에 남아 있는 같은 대화의 전달(deliver) 약속이어야 하고, user_messages에는 그 답의 원문을 적어야 합니다. "
                    "my_warnings와 read_chat을 다시 확인하세요.")
        if report_only:
            self._plan_report(db, now, me, ident, asked)
        self.s._log(db, now, me, f"T-{ident}", "업무 범위", 1, plan=plan.model_dump(),
                    sources=sorted(m["id"] for m in asked), chat=t["chat"], worker=me, **({"origin": origin} if origin else {}))

    def _rooted(self, db, t, me):
        """A task of mine with its contract and the moves, all borne out, from where it was taken on to where it is. None without them."""
        plan = plan_for(db, t["id"])
        if not plan or not plan["worker"] == t["worker"] == me:
            return None
        try:
            path = self._task_path(db, t)
        except Refused:  # a line not borne out holds nothing elsewhere; the caller says what it refuses
            return None
        return (plan, path) if (path[0]["was"] if path else t["chat"]) == plan["chat"] else None

    def _asked_here(self, db, t, me, chat, words):
        """Are these words the very ones a since moved task was taken on with, in the conversation that was in?"""
        root = self._rooted(db, t, me)
        return bool(root and root[0]["chat"] == chat and set(words) <= set(root[0]["sources"]))

    def _moved_apart(self, db, t, other, me):
        """Were two tasks taken on in one place, and has a move since set them apart?"""
        a, b = self._rooted(db, t, me), self._rooted(db, other, me)
        where = lambda plan: (plan["chat"], (plan.get("origin") or {}).get("chat"))
        return bool(a and b and (a[1] or b[1]) and where(a[0]) == where(b[0]))

    def _held_task(self, db, now, me, chat, ref, turn, words=(), beside=None):
        """words: the messages a reply answers. A task put into a branch, or moved from where it was taken on, is held there only
        towards that request. beside: a task whose result names this one as its follow-up; a move may have set the two apart."""
        require(ref and turn, "맡은 작업은 T-번호와 그 작업의 현재 turn을 함께 적어야 합니다. get_record로 확인하세요.")
        t = self.s._row(db, "tasks", ref, "T")
        self.s._my_turn(t, me, turn)
        origin = words and self._origin_of(db, t, self._asked(db, t["id"]))
        here = (t["chat"] == chat or origin and origin["chat"] == chat and set(words) <= set(origin["messages"])
                or words and self._asked_here(db, t, me, chat, words) or beside and self._moved_apart(db, t, beside, me))
        why = "지금 이 대화에서 맡고 있는 작업과 차례를 확인하세요."
        require(t["worker"] == me, why)
        ref = f"T-{t['id']}"
        require(t["acked_at"] is not None, f"{why} {ref}은(는) 아직 받지 않았습니다. get_record로 읽고 ack한 뒤 다시 호출하세요.")
        require((t["next_check"] or 0) > now,
                f"{why} {ref}의 다음 확인 시각이 없거나 지났습니다. add_note의 next_check를 지금보다 뒤로 고친 뒤 다시 호출하세요.")
        where = f" {ref}의 대화는 H-{t['chat']}입니다." if t["chat"] and self._chat(db, f"H-{t['chat']}")["who"] == me else ""
        require(here, f"{why}{where} get_record({ref})의 chat과 asked를 확인하세요.")
        return t

    def _check_reply(self, db, now, me, c, asked, r, result, task, nothing_left, action, check, next_action):
        self.s._member(me)
        kind = r.responsibility
        require(not nothing_left, "contract를 쓰는 답에는 nothing_left를 쓰지 않습니다. 남은 일이 있는지는 contract.responsibility로 적습니다.")
        require((kind == "take") == (result == "taking"),
                f'새로 맡을 때만 result="taking"과 contract.responsibility="take"를 함께 씁니다. 지금은 result="{result}", responsibility="{kind}"입니다.')
        require((result == "taking") == bool(r.plan), 'contract.plan은 responsibility="take"일 때 필수이고, 그 밖에는 빼야 합니다.')
        if action:
            expected = "resume" if action in ("verify", "revise") else "none"
            require(kind == expected and r.turn is None,
                    f'review_action="{action}"에는 contract.responsibility="{expected}"를 쓰고 contract.turn은 빼세요. 차례는 review_turn에 적습니다.')
            return
        require(kind != "resume", 'contract.responsibility="resume"은 review_action이 verify나 revise일 때만 씁니다.')
        require((kind == "held") == bool(task) == bool(r.turn),
                '맡은 작업에 관한 답은 task, contract.responsibility="held", contract.turn 세 가지를 함께 적고, 아니면 셋 다 쓰지 않습니다. '
                f'지금은 task {"있음" if task else "없음"}, responsibility="{kind}", contract.turn {"있음" if r.turn else "없음"}입니다. '
                "turn은 get_record(task)에서 확인하세요.")
        require(kind == "take" or not (check or next_action),
                "reply의 next_check와 next_action은 taking이나 verify·revise에만 씁니다. 맡은 작업의 것은 add_note로 고치세요.")
        require(result != "noted" or kind == "none", 'result="noted"에는 contract.responsibility="none"만 씁니다.')
        require(kind != "archive" or not c["base"], "기본 대화는 보관할 수 없어 archive 약속을 둘 수 없습니다.")
        if task:
            t = self._held_task(db, now, me, c["id"], task, r.turn, [m["id"] for m in asked])
            require(all(not m["task"] or m["task"] == t["id"] for m in asked),
                    "messages에 task와 다른 작업에 대해 한 말이 있습니다. read_chat에서 각 말의 task를 확인해 작업별로 답하세요.")
        if kind == "take":
            require(check > now, FUTURE)
        if kind in ("deliver", "archive"):
            require(not any(m["task"] or m["contact"] or m["about"] for m in asked),
                    "기존 일에 관한 약속은 해당 작업에 연결하세요.")

    def _message_contract(self, db, now, me, chat, message, contract):
        if not message or not contract:
            return {}
        data = dict(contract=contract.model_dump(), chat=chat, message=message)
        if isinstance(contract, Notice) and contract.warning:
            m = self._warning(db, me, contract.warning)
            require(m and m["loose"], "contract.warning은 my_warnings에 남아 있는 내 메시지 번호여야 합니다. my_warnings를 다시 읽으세요.")
            require(self._destination(db, m, chat),
                    f"이 경고의 결과는 원래 대화 H-{m['chat']}나 그 말에서 직접 나뉜 갈래에 알려야 합니다.")
            origin = receipt(db, m["id"])
            require(origin and origin["contract"]["responsibility"] == "deliver",
                    'contract.responsibility="delivered"는 전달(deliver) 약속으로 남긴 경고에만 씁니다. my_warnings를 다시 확인하세요.')
            data.update(revision=revision(db, m["id"]), seen=self._heard(db, m["chat"]))
        self.s._log(db, now, me, f"message-{message}", "메시지 계약", **data)
        return {"message": message, "event": receipt(db, message)["event"]}

    def _task_path(self, db, t):
        """The moves of a task, oldest first, and none for one that was never moved. Refused unless every entry of its history, every
        row and both messages of the program stand one to one, in an unbroken line that ends where the task is, each made by the user
        or its assistant, between conversations of that assistant."""
        ref = f"T-{t['id']}"
        rows = db.execute("SELECT * FROM task_moves WHERE task=? ORDER BY id", (t["id"],)).fetchall()
        events = db.execute("SELECT * FROM events WHERE ref=? AND action=? ORDER BY id", (ref, rv.SHIFTED)).fetchall()
        if not rows and not events:
            return []
        borne = db.execute(f"{rv.MOVES} WHERE v.task=?", (t["id"],)).fetchall()
        require(len(rows) == len(events) == len(borne), UNPROVEN)
        for i, (v, e) in enumerate(zip(rows, events)):
            require(v["event"] == e["id"] and v["actor"] in (USER, t["worker"]) and e["turn"] <= t["turn"]
                    and (not i or v["was"] == rows[i - 1]["chat"] and v["gone"] > rows[i - 1]["come"]
                         and e["turn"] >= events[i - 1]["turn"]), UNPROVEN)
        require(rows[-1]["chat"] == t["chat"] and all(self._chat(db, f"H-{c}")["who"] == t["worker"]
                                                      for c in {x for v in rows for x in (v["was"], v["chat"])}), UNPROVEN)
        return rows

    def _moved_report(self, db, t, me, plan, path):
        """What a report of a moved task needs beyond one that never moved, so that it passes only where that one would. Returns every
        conversation whose words and questions may be about it."""
        ref = f"T-{t['id']}"
        require(plan["plan"]["review"] == "report" and not plan["plan"]["warning"] and plan["worker"] == me == t["worker"],
                "보고로 끝내기로 맡은 작업이 아니라서, 대화를 옮긴 뒤에는 검수하세요.")
        require(path[0]["was"] == plan["chat"], UNPROVEN)
        require(not db.execute(f"SELECT 1 FROM events WHERE ref=? AND id>? AND action IN ({','.join('?' * len(HANDED))})",
                               (ref, plan["event"], *HANDED)).fetchone(), "맡은 뒤 담당이 바뀐 기록이 있어 검수하세요.")
        born, before = self._born(db, t), 0
        for v in path:
            event = db.execute("SELECT * FROM events WHERE id=?", (v["event"],)).fetchone()
            asked_by = json.loads(event["data"]).get("asked_by")
            if event["actor"] == USER:
                require(asked_by == {"actor": USER, "screen": True}, UNASKED)
            else:
                require(isinstance(asked_by, dict) and type(asked_by.get("message")) is int, UNASKED)
                m = db.execute("SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat WHERE m.id=? AND m.sender=? AND c.who=?",
                               (asked_by["message"], USER, me)).fetchone()
                require(m and asked_by == {"actor": USER, "message": m["id"], "chat": f"H-{m['chat']}"} and not m["about"]
                        and not m["contact"] and not self._written(db, m) and max(before, born) < m["id"] < v["gone"], UNASKED)
            before = v["come"]
        homes = {*self._homes(db, t), *(x for v in path for x in (v["was"], v["chat"]))}
        marks = ",".join("?" * len(homes))
        require(not db.execute(f"SELECT 1 FROM messages WHERE chat IN ({marks}) AND sender=? AND task IS NULL AND handled_at IS NULL",
                               (*homes, USER)).fetchone(), "옮겨 다닌 대화에 답하지 않은 메시지가 있습니다.")
        # Every word that could have been about it has to be among its review inputs, where it is classified like any other.
        # Words routed to other work only were never going to be.
        missing = """ AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND task=?)
                      AND NOT EXISTS(SELECT 1 FROM review_inputs WHERE message=m.id AND route IN ('direct','reply','command'))"""
        require(all(self._written(db, m) for m in self._words_in(db, t, homes, born, missing, t["id"])), UNHEARD)
        return homes

    def _moved_press(self, db, t, pressed, after):
        """A moved task with no contract is told only on the user's own button, pressed since its last move (event `pressed`), with
        nothing said after message `after`, and nothing left unanswered, in any place it was."""
        path = self._task_path(db, t)
        require(pressed > path[-1]["event"], "대화를 옮기기 전의 허용은 쓰지 않습니다. 검수하세요.")
        homes = {*self._homes(db, t), *(x for v in path for x in (v["was"], v["chat"]))}
        marks = ",".join("?" * len(homes))
        require(not self._words_in(db, t, homes, after) and not db.execute(
                    f"SELECT 1 FROM messages WHERE chat IN ({marks}) AND sender=? AND task IS NULL AND handled_at IS NULL", (*homes, USER)).fetchone(),
                "옮겨 다닌 대화에 허용 뒤의 말이나 답하지 않은 말이 있어 검수하세요.")

    def _words_in(self, db, t, homes, after, but="", *args):
        """The user's words after `after` in these conversations, all but those the user put on other work."""
        marks = ",".join("?" * len(homes))
        return db.execute(f"""SELECT m.* FROM messages m WHERE m.chat IN ({marks}) AND m.sender=? AND m.id>?
                              AND NOT EXISTS(SELECT 1 FROM own_tasks WHERE message=m.id AND task<>?){but}""",
                          (*homes, USER, after, t["id"], *args)).fetchall()

    def _observation(self, db, t, plan=None):
        """A worker's current evidence, never a certificate of what happened outside.
        Skips legitimate review-terms events while preserving exact note/evidence binding."""
        lower = plan["event"] if plan else 0
        row = None
        for row in db.execute("SELECT * FROM events WHERE ref=? AND id>? ORDER BY id DESC", (f"T-{t['id']}", lower)):
            if row["action"] != "검수 조건":
                break
            term = json.loads(row["data"])
            actor = row["actor"]
            if (type(term.get("v")) is not int or term["v"] not in (1, 2) or row["turn"] != t["turn"]
                    or term.get("scope") not in ("task", "result") or term.get("source_actor") != USER):
                return None
            if term["v"] == 1 and actor == USER and term.get("origin") == "user_button" and term.get("term") in ("hold", "release"):
                continue
            if (term["v"] == 2 and actor == "system" and term.get("origin") == "legacy_snapshot"
                    and term.get("term") == "hold" and term.get("scope") == "task"
                    and type(term.get("alarm")) is str and term["alarm"]
                    and type(term.get("boundary_message")) is int and term["boundary_message"] >= 0
                    and db.execute("SELECT 1 FROM review_retired WHERE basis=?", (term["alarm"],)).fetchone()
                    and db.execute("SELECT 1 FROM review_snapshot WHERE task=? AND basis=?", (t["id"], term["alarm"])).fetchone()):
                continue
            if not (actor == t["worker"] and term.get("origin") == "assistant_interpreted"
                    and (term.get("term") in ("hold", "release", "aside") or term["v"] == 2 and term.get("term") == "no_effect")
                    and (term.get("source_message") or term["v"] == 2 and term.get("source_event"))):
                return None
        if (row and row["actor"] == t["worker"]
                and row["turn"] == t["turn"] and row["action"] == "기록"):
            note = json.loads(row["data"])
            if note.get("summary") and note.get("evidence") and not note.get("next_action") and not note.get("next_check"):
                return row["id"], note

    def _external_report(self, db, now, t, plan, asked, summary, evidence, attestation):
        late = plan is None
        if late:
            # A missing plan cannot retroactively attest implementation.
            require(attestation and attestation.objective in ("research", "measurement", "verification")
                    and (t["next_check"] or 0) > now,
                    "초기 계약이 없는 외부 조회 보고는 research·measurement·verification 목적의 attestation과 유효한 확인 시각이 필요합니다.")
        else:
            require(attestation and plan["plan"].get("objective") == attestation.objective
                    and (t["next_check"] or 0) > now,
                    "맡을 때 정한 조사·측정·검증·구현 범위와 확인 시각을 확인하세요.")
        # Changing tracking mode, taking over somebody else's work or relaying an
        # answer leaves the original scope uncertain. What the user pressed does not.
        ref = f"T-{t['id']}"
        lower = plan["event"] if plan else 0
        require(not db.execute("SELECT 1 FROM events WHERE ref=? AND id>? AND (action IN ('내 일로 바꿈','이전 작업 대체','다시 맡김') OR action='사용자의 답' AND actor<>?)",
                               (ref, lower, USER)).fetchone()
                and not db.execute("SELECT 1 FROM kinds WHERE task=?", (t["id"],)).fetchone()
                and not db.execute("SELECT 1 FROM contacts WHERE ref=? AND kind='question' AND status='not_delivered'",
                                   (ref,)).fetchone(), "맡은 뒤 판단이나 범위가 달라진 일은 검수하세요.")
        observation = self._observation(db, t, plan)
        require(observation and observation[0] == attestation.evidence_event
                and observation[1]["summary"] == summary == t["summary"] and observation[1]["evidence"] == evidence,
                "담당 비서가 add_note로 남긴 최신 결과와 근거, work_contract.evidence_event가 일치해야 합니다.")
        until = observation[1].get("messages_through")
        if until is None:  # Older notes cannot prove order within their second.
            noted = db.execute("SELECT at FROM events WHERE id=?", (observation[0],)).fetchone()[0]
            until = db.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE at<?", (noted,)).fetchone()[0]
        require(not self._words_after(db, t, until), "이 결과를 남긴 뒤 사용자가 한 말이 있습니다. 그 말을 반영해 확인한 결과를 add_note로 다시 남기세요.")
        origin = plan.get("origin") if plan else None
        for m in asked:
            # A registration must actually have been answered for this task. Another
            # registration on the same request could still require a separate decision.
            require(m["sender"] == USER and m["task"] in (None, t["id"])
                    and (m["chat"] == (plan["chat"] if plan else t["chat"]) or origin and m["chat"] == origin["chat"] and m["id"] in origin["messages"])
                    and m["how"] in ("taken", "answered") and not self._written(db, m)
                    and not db.execute("SELECT 1 FROM asked WHERE message=? AND task<>?", (m["id"], t["id"])).fetchone(),
                    "원문과 연결된 작업과 답장을 확인하세요.")
            if late:
                require(m["contact"] is None and m["about"] is None
                        and db.execute("SELECT 1 FROM reply_edges r JOIN messages a ON a.id=r.message "
                                       "WHERE r.parent=? AND r.owner=? AND a.sender=r.owner AND a.task=? "
                                       "AND a.chat=? AND a.id<=?", (m["id"], t["worker"], t["id"], m["chat"], until)).fetchone(),
                        "원문에 대한 담당자의 작업 답장이 필요합니다.")
            else:
                require(db.execute("SELECT 1 FROM reply_edges r JOIN messages a ON a.id=r.message "
                                   "JOIN events e ON e.ref='message-'||a.id AND e.action='메시지 계약' AND e.actor=a.sender "
                                   "WHERE r.parent=? AND r.owner=? AND a.sender=r.owner AND a.task=? AND a.chat=? "
                                   "AND e.id>? AND e.id<? AND json_extract(e.data,'$.contract.responsibility') IN ('take','held')",
                                   (m["id"], t["worker"], t["id"], m["chat"], plan["event"], attestation.evidence_event)).fetchone(),
                        "원문과 연결된 작업과 답장을 확인하세요.")
        # A closed child can still have live descendants. A later child result
        # invalidates the observation even when both were written in one second.
        require(not db.execute("""
            WITH RECURSIVE below(id) AS (
                SELECT id FROM tasks WHERE parent=?
                UNION SELECT t.id FROM tasks t JOIN below b ON t.parent=b.id
            )
            SELECT 1 FROM below JOIN tasks t USING(id)
            WHERE t.state<>'closed' OR t.result IS NULL OR t.result NOT IN ('completed','accepted','cancelled')
               OR EXISTS (SELECT 1 FROM events WHERE ref='T-'||t.id AND id>?)
            LIMIT 1""", (t["id"], attestation.evidence_event)).fetchone(),
            "하위 작업의 완료 여부와 최신 결과를 확인하세요.")

    def _validate_result(self, db, now, t, me, outcome, evidence, r, grant=None, reporting=False, summary=None, notice=None):
        plan = plan_for(db, t["id"])
        if not plan and t["requester"] == USER and t["role"] == "worker" and t["turn"] > 1:
            prior = self._last_submitted_result(db, t)
            earlier = (prior or {}).get("contract") or {}
            if earlier.get("late"):
                require(r and r.late and (r.scope, r.outside, sorted(r.sources)) ==
                        (earlier["scope"], earlier["outside"], sorted(earlier["sources"])),
                        "이전 후행 계약의 범위와 원문을 그대로 유지하세요.")
        if not r:
            require(not plan, "이 작업에는 contract v1이 필요합니다.")
            return
        self.s._member(me)
        late = bool(r.late)
        if plan:
            require(not late, "이미 업무 계약이 있는 작업에는 late 결과를 쓰지 마세요.")
        else:
            require(r.late is True, "이 작업에는 초기 업무 계약이 없습니다. 구조화된 후행 결과를 내려면 late=true를 명시하세요.")
        between = (["비서끼리의 작업에는 done의 contract를 쓰지 않습니다. contract를 빼고 호출하세요."]
                   if t["worker"] == me and t["requester"] != USER else [])  # said of my own work only
        require(t["worker"] == me and t["requester"] == USER and t["role"] == "worker"
                and t["review"] and t["chat"] is not None and self._chat(db, f"H-{t['chat']}")["who"] == me, *between)
        if plan:
            require(r.scope == plan["plan"]["scope"] and r.outside == plan["plan"]["outside"],
                    f'contract.scope와 outside는 맡을 때와 같아야 합니다: scope="{plan["plan"]["scope"]}", outside="{plan["plan"]["outside"]}". '
                    "get_record의 work_contract.plan을 확인하세요.")
        asked = self._asked(db, t["id"])
        if plan:
            require(sorted(r.sources) == plan["sources"],
                    f'contract.sources는 get_record의 work_contract.sources와 같아야 합니다: {plan["sources"]}.')
            require(plan["sources"] == [m["id"] for m in asked],
                    "맡은 뒤 작업의 원문 연결이 달라져 이 계약으로는 끝낼 수 없습니다. get_record의 asked와 work_contract.sources를 확인하세요.")
            require(plan.get("origin") == self._origin_of(db, t, asked), "부탁받은 대화와 원문을 확인하세요.")
        else:
            require(asked and sorted(r.sources) == [m["id"] for m in asked], "작업의 원문 메시지 번호(sources)를 확인하세요.")
        require(not r.attestation or (reporting and r.scope == "external"),
                'contract.attestation은 done(report_only=true)에서 scope="external"일 때만 씁니다. 검수로 넘길 때는 빼세요.')
        complete = r.status == "completed"
        require(outcome == ("completed" if complete else "not_completed"),
                'outcome과 contract.status가 다릅니다. status="completed"는 outcome="completed", "incomplete"나 "failed"는 outcome="not_completed"입니다.')
        for item in r.pending:
            clean("미결 항목", item, limit=500)
        if r.findings is not None:
            for item in r.findings:
                clean("조사 결과", item, limit=2000)
        if complete:
            require(not r.pending and r.follow_up != "review",
                    'status="completed"이면 contract.pending=[]이고 follow_up은 "none"이나 T-번호여야 합니다.')
        else:
            require(r.pending and r.follow_up == "review", "남은 항목을 적고 사용자 검수로 넘기세요.")
        require(r.follow_up.startswith("T-") == bool(r.follow_turn),
                "contract.follow_up이 T-번호이면 follow_turn을 함께 적고, 아니면 follow_turn을 빼세요.")
        if r.follow_turn:
            other = self._held_task(db, now, me, t["chat"], r.follow_up, r.follow_turn, beside=t)
            require(other["id"] != t["id"] and other["requester"] == USER and
                    set(r.sources).intersection(m["id"] for m in self._asked(db, other["id"])),
                    "contract.follow_up에는 이 작업과 다르고 같은 원문(sources)에서 맡은 사용자 요청 작업을 적어야 합니다. get_record의 asked를 확인하세요.")
        if complete:
            require(evidence, "완료 근거를 적어 주세요.")
            but = (grant["message"] if grant else 0) if notice is None else notice
            require(not self._pending(db, t, but), "미답 메시지, 질문, 결정 또는 하위 작업이 남았습니다.")
        if not reporting:
            require(not r.consent and not r.prior_event, "contract.consent와 prior_event는 done(report_only=true) 보고에만 씁니다.")
            return
        require(complete and r.follow_up == "none", "현재 일과 후속 책임을 확인하세요.")
        path = self._task_path(db, t)
        require(plan or not path, MOVED_LATE)
        homes = self._moved_report(db, t, me, plan, path) if path else set(self._homes(db, t))
        require(not path or not grant, "대화를 옮긴 작업에는 앞선 보고 동의를 쓰지 않습니다. 검수하세요.")
        if r.scope == "external":
            require(not grant, 'scope="external" 결과는 앞선 보고 동의로 닫지 않습니다. report_only 없이 done으로 검수에 넘기세요.')
            if not plan:
                require(self._review_released(db, t, summary, evidence, r),
                        "초기 계약이 없는 외부 조회 보고는 현재 범위에 대한 사용자의 명시적 검수 해제 또는 화면 버튼이 필요합니다.")
            self._external_report(db, now, t, plan, asked, summary, evidence, r.attestation)
            if path:  # looked into after it came to where it is, and nothing said since in any place it was
                note = json.loads(db.execute("SELECT data FROM events WHERE id=?", (r.attestation.evidence_event,)).fetchone()[0])
                require(r.attestation.evidence_event > path[-1]["event"] and type(note.get("messages_through")) is int
                        and not self._words_in(db, t, homes, note["messages_through"]),
                        "옮긴 뒤에, 그리고 사용자의 마지막 말 뒤에 확인한 결과를 add_note로 다시 남기세요.")
        if plan:
            require(plan["worker"] == me and (path or t["chat"] == plan["chat"]),
                    "맡을 때 계약한 담당이나 대화와 지금이 달라 보고로 닫지 않습니다. get_record를 확인하고 report_only 없이 검수에 넘기세요.")
        homes = tuple(homes)
        marks = ",".join("?" * len(homes))
        require(not db.execute(f"SELECT 1 FROM contacts q JOIN messages m ON m.contact=q.id WHERE m.chat IN ({marks}) "
                               "AND q.status='open' AND q.gone_at IS NULL AND q.ref IS NULL", homes).fetchone(),
                "대화에 미답 질문이 있습니다.")
        require(not any(self._loose_ended(db, me, home) for home in homes), "답 없이 끝난 질문이 있습니다. 새로 묻거나 거두세요.")
        require(not db.execute(f"SELECT 1 FROM messages m WHERE chat IN ({marks}) AND {BLOCKING_WARNING}", homes).fetchone(),
                "정리되지 않은 약속이 있습니다.")
        if grant:
            prior = self._since_review(db, t)[0]
            if prior and prior.get("contract"):
                require(r.consent == grant["id"] and r.prior_event == prior["event"]
                        and prior.get("contract") == r.model_dump() | {"consent": None, "prior_event": None},
                        "동의한 결과의 계약과 다릅니다.")
            else:
                require(not plan and prior and r.consent == grant["id"] and r.prior_event == prior["event"],
                        "동의한 결과의 계약과 다릅니다.")
        else:
            # The reporting transaction checks pending inputs and independent review terms.
            require(not r.consent and not r.prior_event and (not plan or plan["plan"]["review"] != "required" or self._review_released(db, t, summary, evidence, r)),
                    "검수가 필요합니다. 사용자 동의를 대신할 수 없습니다.")
        require(not db.execute("SELECT 1 FROM tasks WHERE parent=? AND (result IS NULL OR result NOT IN ('accepted','completed','cancelled'))", (t["id"],)).fetchone(),
                "완료되지 않은 하위 작업을 확인하세요.")

    def _warning(self, db, me, ident):
        return db.execute("SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat WHERE m.id=? AND m.sender=? AND c.who=?",
                          (ident, me, me)).fetchone()

    def _destination(self, db, m, chat):
        if chat == m["chat"]:
            return True
        c = db.execute("SELECT * FROM chats WHERE id=? AND parent=? AND who=? AND NOT base",
                       (chat, m["chat"], m["sender"])).fetchone()
        return bool(c and not self._moved(db, chat) and (c["anchor"] == m["id"] or db.execute(
            "SELECT 1 FROM reply_edges WHERE message=? AND parent=? AND owner=?", (m["id"], c["anchor"], m["sender"])).fetchone()))

    def _proof(self, db, now, me, m, origin, proof, how, ref, later):
        why = "현재 경고와 일치하는 계약 근거가 필요합니다."
        require(how in ("done", "tracked"), f'{why} 업무 계약이 있는 경고는 how="done"이나 "tracked"로만 정리합니다.')
        require(origin and proof and proof.revision == revision(db, m["id"]),
                f"{why} contract.revision은 my_warnings의 현재 값이어야 합니다. 다시 읽어 주세요.")
        kind = origin["contract"]["responsibility"]
        require(origin["chat"] == m["chat"] and kind in ("deliver", "archive"), REPROOF)
        if how == "tracked" or (ref or "").startswith("T-"):
            require(kind == "deliver" and ref and ref.startswith("T-"),
                    'how="tracked"나 작업 근거는 전달(deliver) 약속에만 쓰며 work에 T-번호를 적어야 합니다. 보관 약속은 how="done"과 work=H-번호입니다.')
            t = self.s._row(db, "tasks", ref, "T")
            plan = plan_for(db, t["id"])
            require(plan and plan["plan"]["warning"] == m["id"] and plan["worker"] == me and t["chat"] == plan["chat"] == m["chat"] and not self._shift(db, t["id"])
                    and t["worker"] == me and t["requester"] == USER and any(db.execute(
                        "SELECT 1 FROM reply_edges WHERE message=? AND parent=? AND owner=?", (m["id"], i, me)).fetchone() for i in plan["sources"]), REPROOF)
            e = db.execute("SELECT * FROM events WHERE id=? AND ref=?", (proof.event, ref)).fetchone()
            require(e and proof.event > origin["event"] and not proof.revision, REPROOF)
            if how == "tracked":
                require(e["action"] == "업무 범위" and e["turn"] == t["turn"], REPROOF)
                self._held_task(db, now, me, m["chat"], ref, e["turn"])
            else:
                prior = self._since_review(db, t)[0]
                require(prior and prior["event"] > origin["event"] and prior["by"] == me and prior["outcome"] == "completed", REPROOF)
                require(e["action"] == "끝냄" and e["turn"] == t["turn"] and t["state"] == "closed"
                        and t["result"] == "accepted" and e["actor"] == USER and json.loads(e["data"])["outcome"] == "accepted", REPROOF)
            return
        require(not self._unanswered(db, m["chat"]) and not db.execute(
            "SELECT 1 FROM messages WHERE chat=? AND sender=? AND handled_at IS NULL", (m["chat"], USER)).fetchone(), REPROOF)
        if kind == "archive":
            e = archive_event(db, m["chat"])
            require(ref == f"H-{m['chat']}" and e and e["id"] == proof.event > origin["event"]
                    and e["actor"] in (me, USER) and self._chat(db, ref)["archived_at"] == e["at"]
                    and json.loads(e["data"])["through"] >= proof.revision
                    and not any(t["state"] == "open" for t in self._in(db, m["chat"])), REPROOF)
            return
        require(later and self._destination(db, m, later["chat"]) and not later["task"] and not later["loose"]
                and not self._said_loose(db, later["id"]) and not self._unanswered(db, later["chat"]), REPROOF)
        rec = receipt(db, later["id"])
        require(rec and rec["event"] == proof.event > origin["event"] and rec["chat"] == later["chat"]
                and rec["contract"]["responsibility"] == "delivered" and rec["contract"]["warning"] == m["id"]
                and rec["revision"] == proof.revision and rec["seen"] == self._heard(db, m["chat"]), REPROOF)
        require(db.execute("SELECT 1 FROM contacts WHERE id=? AND actor=? AND kind='notice' AND status='sent' AND text=? AND ref IS NULL",
                           (later["contact"], me, later["text"])).fetchone(), REPROOF)
        require(not db.execute(f"SELECT 1 FROM messages m WHERE chat=? AND (id>? OR ({BLOCKING_WARNING} AND id<>?) OR (sender=? AND handled_at IS NULL))",
                               (later["chat"], later["id"], m["id"], USER)).fetchone(), REPROOF)
        require(not db.execute("SELECT 1 FROM tasks WHERE chat IN (?,?) AND state='open'", (m["chat"], later["chat"])).fetchone(), REPROOF)
