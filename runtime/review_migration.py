"""Offline v1 snapshot. Never imported by the server or used for live decisions."""
import json
import re
from collections import Counter
from contextlib import closing

import contracts as ct
import review as rv
from store import CARD, USER, Refused, clean, number
from chat import Chats, prepare, REVIEW_TERM, _command_target, _mentioned_task_ids

# Frozen v1 rules. Used only inside the offline snapshot transaction.
EXPLICIT_REVIEW = re.compile(
    r"(?:내가|제가|나한테|나에게)[^.!?]{0,8}?(?:(?:검수|검토|리뷰|확인|결정|판단|수락|승인)(?!한|했|해둔|해놓)|고를|고르|정할|볼게|볼래)|직접(?:볼|고를|정할|검수|(?:확인|검토|결정)하고싶)"
    r"|(?:검수|검토|리뷰|확인|결재|승인|허락|허가|컨펌|동의|수락)(?:을|를)?(?:받|필요|대기)"
    r"|(?:검수|검토|리뷰)(?:을|를)?요청|(?:검수|결정|판단|수락|승인)(?:을|를)?(?:할[게께래]|하겠|해볼게)|(?:확인|검토|리뷰)(?:할[게께]|해볼게)|검수(?:로|하게|해야)"
    r"|검사받|보여(?:주고(?:나서)?|준(?:뒤|후|다음)에?)(?:진행|반영|배포|적용|결정)|보고(?:정할|정하|결정|고를|판단)|물어보고|묻고(?:나서)?(?:진행|해)|(?:고를|정할|골라줄)[게께]|마음에(?:드|들)"
    r"|letme(?:review|check|see|decide|confirm)|i(?:'?ll|will)(?:review|check|decide|confirm)|(?:my|for)(?:review|approval)|review(?:is)?(?:required|requested)"
    r"|require[sd]?review|askme(?:first|before)|needs?(?:my)?approval|approval(?:first|required)|sign-?off", re.I)
# A prerequisite on excluded work ("승인 전") need not ask for review of a typed delivery.
JUDGES = re.compile(EXPLICIT_REVIEW.pattern + r"|(?:승인|허락|허가|컨펌|동의|결재)(?:을|를)?(?:한?[후뒤]|전)", re.I)
# '검수 받을 필요 없어', '미해결 문제 없음' say the opposite.
UNSAID = re.compile(r"^.{0,4}?(?:없|않|말고|말아|마라|생략|불필요|안해|안할|안하|안받|0건)")


def says(pattern, text):
    text = "".join(str(text).split())
    return any(not UNSAID.match(text[m.end():]) for m in pattern.finditer(text))


# The one approval that cannot be about something else: that this very work is ended only after the user approved, or not before. An approval of another action
# ('실거래 승인 전 하지 마') names that action and is left to what the contract says of it (`outside`). Like the two above it only vetoes, and it does not know every
# way to say so: whoever takes the work still has to say `required`.
_END = r"(?:완료(?!된|한|했|보고)|끝내|끝낼|끝맺|닫|종료(?!된|한)|마무리|마감)"
_YES = r"(?:(?:내가|제가|내|제)?(?:직접)?(?:승인|허락|허가|컨펌|동의|결재|수락)|(?:내가|제가|내|제)(?:직접)?(?:확인|검수|검토|리뷰|판단))(?:을|를)?"
_THIS = r"(?:꼭|반드시|그때)?(?:(?:이|그)?(?:작업|일|건|결과)(?:을|를|은|는|도)?)?"
_AFTER = _YES + r"(?:하고난|하고|한|받은|해준|난)?(?:그)?(?:이후|후|뒤|다음)(?:에야|에만|에|로)?(?:는|만)?"
_BEFORE = _YES + r"(?:(?:하기|받기|해주기)?전(?:에|엔|까지)?(?:는)?|할때까지(?:는)?)"
CLOSES_AFTER = re.compile(rf"{_AFTER}{_THIS}{_END}|{_YES}(?:하면|해주면|해야만?){_THIS}{_END}|{_END}(?:처리)?(?:하는것|하는건|하기|는것|는건|기)?(?:은|는)?{_AFTER}")
CLOSES_BEFORE = re.compile(rf"{_BEFORE}{_THIS}{_END}.{{0,6}}?(?:지(?:는|도)?(?:마|말|않)|면안|말(?:고|아|것)|금지)")


def keeps_open(text):
    """Do these words of the user keep the end of the work itself for their approval?"""
    clauses = [re.sub(r"\W", "", part) for part in re.split(r"[.!?\n;]+", str(text))]
    return any(CLOSES_BEFORE.search(c) or any(not UNSAID.match(c[m.end():]) for m in CLOSES_AFTER.finditer(c)) for c in clauses)


_ASIDE = re.compile(
    r"(?:아 *딴 *얘기인데 *)?(?P<clause>(?:다른|별도) *(?:프로젝트|작업|건)의? *"
    r"(?:배포|공개|전송|결제|삭제|구매)(?:는|은|를|을)? *(?:내일 *)?(?:내가|제가) *(?:승인|결정)할게(?:요)?)")


def _enclosing_sentence(text, start, end):
    """Return (s0, s1, sentence) enclosing [start, end), keeping trailing sentence punctuation (?/？/./!)."""
    s0 = start
    while s0 > 0 and text[s0 - 1] not in "\n.!?。！？;":
        s0 -= 1
    while s0 < start and text[s0] in " \t":
        s0 += 1
    s1 = end
    while s1 < len(text) and text[s1] not in "\n.!?。！？;":
        s1 += 1
    while s1 < len(text) and text[s1] in ".!?。！？;":
        s1 += 1
    return s0, s1, text[s0:s1]


def _separate_clause(text, start, end):
    left, right, _ = _enclosing_sentence(text, start, end)
    clause = text[left:right].rstrip(".!。！;").strip()
    match = _ASIDE.fullmatch(clause)
    return match and text[start:end] in (clause, match["clause"])


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Snapshot(Chats):
    def __init__(self, store):
        self.s = store

    def alarms(self, db, t):
        ref, plan = f"T-{t['id']}", ct.plan_for(db, t["id"])
        terms = self._review_terms_eval(db, t)
        held, released, aside = set(), set(), {}
        for e in terms["entries"]:
            src = e["source"]
            if not src:
                continue
            mid = src["message"]
            if e["term"] == "hold":
                held.add(mid)
            if e["term"] == "release" and not e.get("lapsed_why"):
                released.add(mid)
            if e["term"] == "aside" and _separate_clause(src["full_text"], src["quote_start"], src["quote_end"]):
                aside.setdefault(mid, []).append((src["quote_start"], src["quote_end"]))

        def message(m, rule):
            return m["id"], dict(kind="message", id=m["id"], chat=f"H-{m['chat']}", text=m["text"],
                                 actor=USER, rule=rule, masked=aside.get(m["id"], []))

        asked = self._asked(db, t["id"])
        asked_ids = [m["id"] for m in asked]
        if plan and plan["plan"]["review"] == "report":
            for m in asked:
                if m["id"] in plan["sources"] and m["id"] not in held and (says(EXPLICIT_REVIEW, m["text"]) or keeps_open(m["text"])):
                    yield message(m, "plan")
        placed = self._placed(db, t)
        elsewhere = (f"(EXISTS(SELECT 1 FROM asked a WHERE a.message=messages.id AND a.task<>{t['id']}) OR EXISTS("
                     f"SELECT 1 FROM reply_edges r JOIN messages p ON p.id=r.parent WHERE r.message=messages.id AND p.task<>{t['id']}))")
        words = db.execute("SELECT id,chat,text FROM messages WHERE sender=? AND id>? AND (task=? OR id IN (SELECT message FROM asked WHERE task=?) OR task IS NULL AND NOT " + elsewhere + " AND (chat=? AND at>=? AND id>?"
                           " OR chat IN (?,?,?) AND id>?))", (USER, max(plan["sources"]) if plan and plan["plan"]["review"] == "report" else 0, t["id"], t["id"], t["chat"], t["created_at"], min(asked_ids, default=0),
                           t["chat"], placed and placed["source"], placed and placed["chat"], placed and placed["message"])).fetchall()
        def alarm(text):
            return says(JUDGES, text) or keeps_open(text)

        for m in words:
            chars = list(m["text"])
            for a, b in aside.get(m["id"], []):
                chars[a:b] = "\n" * (b-a)
            if m["id"] not in held | released and alarm("".join(chars)):
                yield message(m, "words")
        anchor = max(asked_ids, default=0)
        for e in db.execute("SELECT * FROM events WHERE ref=?", (ref,)):
            d = json.loads(e["data"])
            if e["action"] == "사용자의 답" or e["actor"] == USER and (
                    e["action"] == "다시 엶" or e["action"] == "끝냄" and d.get("outcome") == "returned"):
                pos = max(d["messages"]) if d.get("messages") else d.get("messages_through")
                if pos is None:
                    pos = self._msg_boundary_at(db, e["at"])
                fields = [("text", d.get("text")), ("summary", d.get("summary"))]
            elif not plan and e["action"] == "끝냄" and e["turn"] < t["turn"]:
                pos = anchor
                fields = [(f"check[{i}]", v) for i, v in enumerate(d.get("check", []))] + [("accept_if", d.get("accept_if"))]
            else:
                continue
            for key, value in fields:
                if value and alarm(value):
                    yield pos, dict(kind="event", id=e["id"], actor=e["actor"], field=key, text=value)
        for d in db.execute("SELECT * FROM decisions WHERE task=? AND choice IS NOT NULL", (t["id"],)):
            if alarm(d["choice"]):
                yield self._msg_boundary_at(db, d["decided_at"]), dict(kind="decision", id=d["id"], text=d["choice"])
        if not plan:
            for key in ("title", "goal", "done_when", "next_action"):
                if alarm(t[key]):
                    yield anchor, dict(kind="task", id=t["id"], field=key, text=t[key])

    def freeze(self):
        """Run once, offline, before the first v2 writer."""
        with closing(self.s._connect()) as db:
            prepare(db)
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM review_epoch").fetchone():
                raise Refused("이미 전환했습니다.")
            now = int(self.s.clock())
            db.execute("""INSERT INTO review_epoch SELECT 2, (SELECT COALESCE(MAX(id),0) FROM messages),
                          (SELECT COALESCE(MAX(id),0) FROM events),'system',?""", (now,))
            for t in db.execute("SELECT * FROM tasks WHERE requester=?", (USER,)).fetchall():
                for pos, evidence in self.alarms(db, t):
                    evidence["hash"] = rv.digest(evidence["text"])
                    basis = rv.digest(canonical([2, t["id"], t["turn"], pos, evidence]))
                    db.execute("INSERT INTO review_snapshot(task,turn,position,evidence,basis,actor,at) VALUES(?,?,?,?,?,'system',?)",
                               (t["id"], t["turn"], pos, canonical(evidence), basis, now))
            for m in db.execute("SELECT * FROM messages WHERE sender=? AND handled_at IS NULL", (USER,)).fetchall():
                if not self._written(db, m):
                    parent = db.execute("SELECT parent FROM reply_edges WHERE message=?", (m["id"],)).fetchone()
                    rv.route(db, m["id"], m["chat"], m["task"], parent and parent[0], _command_target(m["text"]),
                             _mentioned_task_ids(m["text"]))
            db.commit()


# Entries of a task's history that are progress only. Every other one, and every one of a kind added later, makes an approved list out of date.
ROUTINE = ("맡음", "기록", "추적으로 표시", "일반 작업으로 표시")
# The two answers of the card on which the user approves a list. A card with just these changes nothing about the task it is put on.
CARD_OPTIONS = ["이 목록의 검수 보류를 정리", "정리하지 않음"]
CARD_EFFECTS = ["grant", "deny"]  # what the screen shows beside the two
# How the user's words are tied to a task by where they were put or what they answer. Words merely said in its conversation ('unassigned') are not.
ABOUT = ("direct", "reply", "request", "command")


def target(db, task, approval=None):
    """What an approved item was listed against: who does the task, what it asks, its plan, its history and its decisions.
    Every decision counts, whatever its wording. Only when a list is being carried out is its one approval card, named by its exact
    decision id, left out: that card and the user's press on it are what put the list in effect, not something that happened to the task."""
    t = db.execute("SELECT requester,worker,holder,role,state,turn,title,goal,done_when FROM tasks WHERE id=?", (task,)).fetchone()
    ref = approval and f"D-{approval}"
    return rv.digest(canonical(dict(
        task=list(t), plan=ct.plan_for(db, task),
        history=[[e["id"], e["action"]] for e in db.execute("SELECT id,action,data FROM events WHERE ref=? ORDER BY id", (f"T-{task}",))
                 if e["action"] not in ROUTINE and not (ref and e["action"] == "결정" and json.loads(e["data"]).get("decision") == ref)],
        decisions=[[d["id"], d["choice"], d["decided_at"], d["gone_at"]] for d in db.execute("SELECT * FROM decisions WHERE task=? ORDER BY id", (task,))
                   if d["id"] != approval])))


def eligible(db, approval=None):
    """Only original, attributable direct messages in a conversation of the assistant who does the task. No synthetic or unknown source, no buttons."""
    gone = rv.retired(db)
    for row in db.execute("""SELECT s.*,t.worker FROM review_snapshot s JOIN tasks t ON t.id=s.task
                             WHERE t.turn=s.turn AND t.state='open' AND t.requester='user'
                             AND NOT EXISTS(SELECT 1 FROM review_snapshot u WHERE u.task=t.id
                                            AND json_extract(u.evidence,'$.kind')<>'message')
                             AND NOT EXISTS(SELECT 1 FROM events WHERE ref='T-'||t.id AND
                                (action IN ('내 일로 바꿈','보고 동의','보고 동의 취소','보고 허용') OR
                                 action=? AND (actor=? OR json_extract(data,'$.term') IN ('hold','release'))))
                             ORDER BY s.id""", (REVIEW_TERM, USER)):
        e = json.loads(row["evidence"])
        plan = ct.plan_for(db, row["task"])
        if row["basis"] in gone or e["kind"] != "message" or plan and plan["plan"]["review"] == "required":
            continue  # planned review holds by itself; retiring its words would change nothing
        mid = e["id"]
        m = db.execute("""SELECT * FROM messages WHERE id=? AND sender=? AND contact IS NULL AND about IS NULL
                          AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.task=messages.task AND d.decided_at=messages.at)
                          AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.id=messages.task AND t.closed_at=messages.at)
                          """, (mid, USER)).fetchone()
        if (not m or m["text"] != e["text"] or rv.digest(m["text"]) != e["hash"] or f"H-{m['chat']}" != e["chat"]
                or rv.digest(canonical([2, row["task"], row["turn"], row["position"], e])) != row["basis"]
                or not db.execute("SELECT 1 FROM chats WHERE id=? AND who=?", (m["chat"], row["worker"])).fetchone()
                or db.execute("SELECT 1 FROM events WHERE actor=? AND action IN ('보고 동의','보고 동의 취소') AND json_extract(data,'$.message')=?",
                              (USER, mid)).fetchone()):
            continue
        yield dict(task=f"T-{row['task']}", turn=row["turn"], chat=e["chat"], message=mid, source_hash=e["hash"], basis=row["basis"],
                   owner=row["worker"], target=target(db, row["task"], approval))


def cut_over(db):
    """A freeze that failed leaves its tables and no boundary: nothing is to be read off them."""
    if not (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_epoch'").fetchone()
            and db.execute("SELECT 1 FROM review_epoch WHERE v=2").fetchone()):
        raise Refused("전환하지 않은 저장소입니다. freeze를 먼저 실행하세요.")


def check(db, manifest, approval=None):
    """Every item of the list is exactly one of the candidates as they stand now, and none is there twice."""
    cut_over(db)
    rows = {canonical(r) for r in eligible(db, approval)}
    ct.require(type(manifest) is list and manifest and len({canonical(x) for x in manifest}) == len(manifest)
               and all(canonical(x) in rows for x in manifest), "지금의 후보와 정확히 일치하는 목록이 필요합니다. 대상이 바뀌었으면 새 목록을 만들어 새 승인 카드로 물어야 합니다.")


def approval_card(manifest):
    """What the assistant who does the work asks the user with `propose_decision`. The program words it from the list alone, and `apply_once`
    takes only a card that reads exactly so: the user is told the version, what is in the list and how far the approval goes."""
    digest = rv.digest(canonical(manifest))
    items = {}
    for x in manifest:
        items.setdefault(x["task"], []).append(str(x["message"]))
    reason = (f"예전 검수 규칙이 남긴 보류 {len(manifest)}건(작업 {len(items)}개)을 정리할지 정해 주세요.\n"
              f"대상: {', '.join(f'{t}(메시지 {chr(183).join(m)})' for t, m in items.items())}\n"
              "정리하면 이 보류만 더 적용하지 않습니다. 작업과 원문, 기록은 그대로이고 결과 수락이나 외부 실행 허가가 아닙니다.\n"
              f"검수 보류 정리 v3 · 목록 식별값 {digest}")
    ct.require(len(reason) <= 2000, "한 카드에 담기에는 목록이 깁니다. 나눠 주세요.")
    return dict(title=f"검수 보류 정리 승인 (목록 {digest[:12]})", options=list(CARD_OPTIONS), advice="", reason=clean("이유", reason, limit=2000), kind="permission",
                effects=list(CARD_EFFECTS))


def authorized(db, manifest, decision, worded=approval_card):
    """The user pressed the first button on the card of exactly this list, and nothing the user did since bears on it. Only the button of the
    screen records that. What was said of other things, here or elsewhere, is not looked at, and no words are read for their meaning."""
    card = worded(manifest)
    d = db.execute("SELECT * FROM decisions WHERE id=?", (number(decision, "D"),)).fetchone()
    ct.require(d and (d["title"], json.loads(d["options"]), d["advice"], d["reason"]) == (card["title"], card["options"], card["advice"], card["reason"]),
               "이 목록으로 만든 승인 카드가 아닙니다.")
    # The words alone are not the approval card: it has to be on record as asking for a permission. A choice, or an asking that says no kind, approves nothing.
    said = db.execute("SELECT data FROM events WHERE ref=? AND action=? ORDER BY id DESC LIMIT 1", (f"D-{d['id']}", CARD)).fetchone()
    said = json.loads(said["data"]) if said else {}
    ct.require(said.get("kind") == "permission", "허락을 묻는 카드(kind=permission)로 올린 것이 아니라서 승인이 아닙니다. 그 카드가 아직 기다리면 거두고, "
               "approval이 낸 card를 kind와 effects까지 그대로 propose_decision에 넣어 새 승인 카드를 올려 주세요.")
    # A card from before there were effects says nothing of them. One that says them has to say them as the list's card does.
    effects = said.get("effects")
    ct.require(effects is None or effects == card["effects"], "허용 여부를 뒤바꿔 표시한 카드는 이 목록의 승인 카드가 아닙니다.")
    worker = db.execute("SELECT worker FROM tasks WHERE id=?", (d["task"],)).fetchone()[0]
    ct.require(all(x["owner"] == d["actor"] == worker for x in manifest), "담당 비서가 자기 작업의 목록만 물을 수 있습니다.")
    ct.require(d["choice"] == card["options"][0] and d["gone_at"] is None, "사용자가 이 목록을 정리하기로 고르지 않았습니다.")
    e = db.execute("""SELECT e.* FROM events e CROSS JOIN review_epoch v WHERE e.ref=? AND e.actor=? AND e.action='결정' AND e.id>v.through_event
                      AND json_extract(e.data,'$.decision')=? AND json_extract(e.data,'$.choice')=?""",
                   (f"T-{d['task']}", USER, f"D-{d['id']}", d["choice"])).fetchone()
    ct.require(e, "화면에서 고른 승인 기록이 필요합니다.")
    # On a card that says what its buttons do, the press says it too. Older code takes the choice without showing that, and it approves nothing.
    ct.require(effects is None or json.loads(e["data"]).get("effect") == "grant", "허용 표시를 보고 고른 기록이 아닙니다. 새 승인 카드가 필요합니다.")
    prefix = d["title"] + ": "
    ct.require(not db.execute("SELECT 1 FROM events WHERE actor=? AND action='결정' AND id>? AND substr(json_extract(data,'$.text'),1,?)=?",
                              (USER, e["id"], len(prefix), prefix)).fetchone(), "이 승인 뒤에 같은 목록의 카드에서 다시 골랐습니다.")
    through = json.loads(e["data"])["messages_through"]
    ct.require(not db.execute("SELECT 1 FROM messages WHERE sender=? AND about=? AND id>?", (USER, f"D-{d['id']}", through)).fetchone(),
               "승인한 뒤에 사용자가 그 결정에 말했습니다. 새 승인 카드가 필요합니다.")
    for task in sorted({int(x["task"][2:]) for x in manifest} | {d["task"]}):
        ct.require(not db.execute(f"""SELECT 1 FROM review_inputs WHERE task=? AND message>? AND route IN ({','.join('?' * len(ABOUT))})""",
                                  (task, through, *ABOUT)).fetchone(), "승인 뒤에 대상 작업이나 승인 카드의 작업에 대한 사용자의 말이 있습니다. 새 승인 카드가 필요합니다.")
    return card, d, e


def apply_once(store, manifest, decision):
    """Manual only. The actor is system. No release event and no changes to the original evidence.
    A batch is added once and whole. Asking for the same list by the same decision again returns its receipt and writes nothing."""
    number(decision, "D")
    with closing(store._connect()) as db:
        cut_over(db)
        db.executescript(rv.SCHEMA)  # the tables of batches, where no newer server has run yet
        db.execute("BEGIN IMMEDIATE")
        cut_over(db)
        ct.require(type(manifest) is list and manifest and all(type(x) is dict and type(x.get("basis")) is str for x in manifest),
                   "목록을 확인해 주세요.")
        manifest_hash = rv.digest(canonical(manifest))
        done = db.execute("SELECT receipt FROM review_batches WHERE manifest_hash=?", (manifest_hash,)).fetchone()
        if done:
            done = json.loads(done[0])
            ct.require(done["decision"] == f"D-{number(decision, 'D')}" and canonical(done["manifest"]) == canonical(manifest),
                       "이미 다른 승인으로 이행한 목록입니다.")
            return done
        ct.require(not rv.retired(db) & {x["basis"] for x in manifest}, "이미 이행한 항목이 들어 있습니다.")
        ct.require(all(type(x.get("task")) is str and x.get("message") is not None and x.get("owner") is not None for x in manifest),
                   "목록을 확인해 주세요.")
        card, d, e = authorized(db, manifest, decision)
        check(db, manifest, d["id"])  # as the list stands now, but for the one card and press that approved it
        receipt = dict(manifest=manifest, decision=f"D-{d['id']}", task=f"T-{d['task']}", event=e["id"], choice=d["choice"],
                       messages_through=json.loads(e["data"])["messages_through"], hash=rv.digest(canonical(card)), at=d["decided_at"])
        batch = db.execute("INSERT INTO review_batches(actor,at,decided,manifest_hash,receipt) VALUES('system',?,?,?,?)",
                           (int(store.clock()), e["id"], manifest_hash, canonical(receipt))).lastrowid
        db.executemany("INSERT INTO review_retired VALUES(?,?)", [(x["basis"], batch) for x in manifest])
        db.commit()
        return receipt


# The one-time change of form. It decides nothing: a hold stays a hold and an approved retirement stays one. What it changes is which
# code of the server reads them, the ordinary one instead of `review.snapshots` and the reading of `review_cleanup`.
FORM = "form-v1"
FORM_OPTIONS = ["이 목록의 기록 형식을 이관", "이관하지 않음"]
FROZEN_REASON = "이전 버전에서 보류한 검수 조건입니다."  # as `review.snapshots` says it
QUOTE = 2000  # what a record of the present form quotes at most
# Each of these says why a record stays as it is.
NO_WORDS = "새 형식에 적을 대화 원문이 없음(작업 칸·결정·결과·답변 사건의 판정)"
CHANGED = "원문이나 판정 근거가 지금 기록과 다름"
INDIRECT = "대화에 직접 남긴 말이 아님(질문의 답·되물음·버튼 문장)"
UNQUOTABLE = "새 형식의 인용 한도를 넘거나 비밀 값으로 보이는 글이 있음"
CONSENT = "이번 차례의 보고 동의 기록이 있어, 사건을 더하면 그 동의의 효력이 달라짐"
PLAN_FIRST = "검수하기로 맡은 업무 범위와 같은 원문이라, 옮기면 화면의 출처와 이유가 업무 범위에서 옛 보류로 바뀜"
TOGETHER = "같은 작업에 옮길 수 없는 보류가 있어 함께 남김(일부만 옮기면 남은 것을 일괄 정리할 수 없게 됨)"
# What a held or ended piece of work stands as now, in the words of the card.
EFFECT = {("open", "held"): "검수 유지 중", ("open", "released"): "해제되어 지금은 막지 않음",
          ("closed", "held"): "끝난 작업(다시 열면 검수 유지)", ("closed", "released"): "끝난 작업(해제됨)"}


def remaining(db):
    """The condition for removing the two old readers, for one file. At 0, `review.snapshots` answers nothing there, and at 0 the reading of
    `review_cleanup` in `review.retired` adds nothing. A release does not count: what was released can hold again, only retiring sets it aside."""
    cut_over(db)
    gone = rv.retired(db)
    held = [r["task"] for r in db.execute("SELECT task,basis FROM review_snapshot") if r["basis"] not in gone]
    return {"frozen_holds": len(held), "tasks": len(set(held)), "first_form_receipts": len(_first_form(db))}


def _first_form(db):
    """Bases that only a receipt of the first form sets aside."""
    have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "review_cleanup" not in have:
        return []
    now = {r[0] for r in db.execute("SELECT basis FROM review_retired")} if "review_retired" in have else set()
    old = {x["basis"] for r in db.execute("SELECT receipt FROM review_cleanup") for x in json.loads(r[0])["manifest"]}
    return sorted(old - now)


def _source(row):
    """Which record a frozen hold came from, by its number only."""
    e = json.loads(row["evidence"])
    return {"message": f"메시지 {e['id']}", "event": f"사건 {e['id']}", "decision": f"결정 D-{e['id']}",
            "task": f"작업 칸 {e.get('field')}"}[e["kind"]]


def _bound(snap, db, t, row, kind, approval):
    """What an approval of one record stands on: its source and whether it holds now, its owner and turn, the work's record,
    its latest result, what the user said to it, and what is still unsettled. Nothing of it is changed."""
    ref = f"T-{t['id']}"
    result = db.execute("""SELECT MAX(id) FROM events WHERE ref=? AND (action='끝냄' AND actor<>?
                           OR action='기록' AND json_extract(data,'$.evidence') IS NOT NULL)""", (ref, USER)).fetchone()[0]
    said = db.execute(f"SELECT message FROM review_inputs WHERE task=? AND route IN ({','.join('?' * len(ABOUT))}) ORDER BY message",
                      (t["id"], *ABOUT)).fetchall()
    unsettled = ([f"D-{r[0]}" for r in db.execute("SELECT id FROM decisions WHERE task=? AND choice IS NULL AND gone_at IS NULL ORDER BY id", (t["id"],))]
                 + [f"C-{r[0]}" for r in db.execute("SELECT id FROM contacts WHERE ref=? AND status='open' AND gone_at IS NULL ORDER BY id", (ref,))]
                 + [f"T-{r[0]}" for r in db.execute("SELECT id FROM tasks WHERE parent=? AND state='open' ORDER BY id", (t["id"],))])
    effect = EFFECT[t["state"], snap._review_terms_eval(db, t)["state"]] if kind == "hold" else None
    return dict(form=FORM, kind=kind, task=ref, source=_source(row), effect=effect, turn=t["turn"], state=t["state"], basis=row["basis"],
                owner=t["worker"], target=target(db, t["id"], approval), result=result, inputs=[r[0] for r in said], unsettled=unsettled)


def has_non_message(manifest):
    """Whether any moved hold in this manifest comes from a non-message source (requires the upgraded-reader fence)."""
    return any(x.get("kind") == "hold" and not str(x.get("source", "")).startswith("메시지 ") for x in manifest)


def _has_forged_legacy(db, task_id):
    """Any REVIEW_TERM claiming legacy_snapshot that is not a system row backed by immutable snapshot + retired basis."""
    for row in db.execute("SELECT actor,data FROM events WHERE ref=? AND action=? AND json_extract(data,'$.origin')='legacy_snapshot'",
                          (f"T-{task_id}", REVIEW_TERM)):
        d = json.loads(row["data"])
        alarm, bmsg = d.get("alarm"), d.get("boundary_message")
        if not (row["actor"] == "system" and d.get("term") == "hold" and d.get("scope") == "task"
                and type(bmsg) is int and bmsg >= 0 and type(alarm) is str and alarm
                and db.execute("SELECT 1 FROM review_snapshot WHERE task=? AND basis=? AND position=?", (task_id, alarm, bmsg)).fetchone()
                and db.execute("SELECT 1 FROM review_retired WHERE basis=?", (alarm,)).fetchone()):
            return True
    return False


def _unportable(snap, db, t, row):
    """Why this frozen hold cannot be written in the present form exactly, or None."""
    if _has_forged_legacy(db, t["id"]):
        return CHANGED
    e = json.loads(row["evidence"])
    if (type(row["position"]) is not int or row["position"] < 0
            or e.get("text") is None or rv.digest(e["text"]) != e.get("hash")
            or rv.digest(canonical([2, row["task"], row["turn"], row["position"], e])) != row["basis"]):
        return CHANGED
    kind = e.get("kind")
    if kind == "message":
        m = db.execute("SELECT * FROM messages WHERE id=? AND sender=?", (e["id"], USER)).fetchone()
        if not m or m["text"] != e["text"] or f"H-{m['chat']}" != e["chat"] or row["position"] != m["id"]:
            return CHANGED
    elif kind in ("task", "decision", "event"):
        table = {"task": "tasks", "decision": "decisions", "event": "events"}[kind]
        if type(e.get("id")) is not int or not db.execute(f"SELECT 1 FROM {table} WHERE id=?", (e["id"],)).fetchone():
            return CHANGED
    else:
        return CHANGED
    plan = ct.plan_for(db, row["task"])
    if plan and plan["plan"]["review"] == "required" and max(plan["sources"]) == row["position"]:
        # The two stand at one place in the talk, and the one listed first is shown: the plan now, a written term afterwards.
        return PLAN_FIRST
    if t["state"] == "open" and db.execute("SELECT 1 FROM events WHERE ref=? AND turn=? AND action IN ('보고 허용','보고 동의','보고 동의 취소','보고 동의 요청')",
                                           (f"T-{t['id']}", t["turn"])).fetchone():
        return CONSENT


def forms(store, db, approval=None):
    """Every record still read by a reader of its own: what an approval stands on, or, of one that stays, why. Reads only.
    The holds of one piece of work move together or not at all."""
    cut_over(db)
    snap, gone = Snapshot(store), rv.retired(db)

    def task(ident):
        return db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()

    held = [(task(row["task"]), row) for row in db.execute("SELECT * FROM review_snapshot ORDER BY id").fetchall() if row["basis"] not in gone]
    why = {row["basis"]: _unportable(snap, db, t, row) for t, row in held}
    blocked = {t["id"] for t, row in held if why[row["basis"]]}
    for t, row in held:
        if t["id"] in blocked:
            yield dict(form=FORM, kind="stays", task=f"T-{t['id']}", source=_source(row), basis=row["basis"], owner=t["worker"],
                       why=why[row["basis"]] or TOGETHER)
        else:
            yield _bound(snap, db, t, row, "hold", approval)
    for basis in _first_form(db):
        row = db.execute("SELECT * FROM review_snapshot WHERE basis=?", (basis,)).fetchone()
        if row:  # a receipt of something never frozen here sets nothing aside
            yield _bound(snap, db, task(row["task"]), row, "receipt", approval)


def form_card(manifest):
    """The card of one list, worded from the list alone like `approval_card`: which records it moves, from which source,
    whether each holds now, and which of this assistant's stay."""
    ct.require(len({x["owner"] for x in manifest}) == 1, "담당 비서가 한 명인 목록만 카드 하나로 승인합니다. form-list --owner로 나눠 주세요.")
    moved, stays = [x for x in manifest if x["kind"] != "stays"], [x for x in manifest if x["kind"] == "stays"]
    ct.require(moved, "이 목록에는 옮길 수 있는 기록이 없습니다.")
    digest = rv.digest(canonical(manifest))

    def lines(rows, label):
        groups = {}
        for x in rows:
            groups.setdefault(label(x), {}).setdefault(x["task"], []).append(x["source"])
        return "".join(f"\n- {name} {sum(map(len, tasks.values()))}건: "
                       + ", ".join(f"{t}({chr(183).join(tasks[t])})" for t in sorted(tasks, key=lambda ref: int(ref[2:])))
                       for name, tasks in sorted(groups.items()))

    reason = ("예전 형식의 검수 기록을 지금 형식으로 옮길지 정해 주세요.\n"
              f"옮길 기록 {len(moved)}건:" + lines(moved, lambda x: x["effect"] or "이미 승인해 정리함")
              + (f"\n사유가 있어 남기는 기록 {len(stays)}건:" + lines(stays, lambda x: "남김") if stays else "")
              + "\n목록에 없거나 남기는 기록은 바뀌지 않습니다. 옮겨도 지금 상태는 그대로이고, 결과 수락이나 외부 실행 허가가 아닙니다.\n"
              "옮긴 보류는 일괄 정리 대상에서 빠지며, 풀려면 그 작업의 검수 조건에서 해제하세요(끝난 작업은 다시 연 뒤).\n"
              + ("비원문(작업 칸·결정·사건) 이관은 이전 서버로 코드만 되돌릴 수 없으며, 새 기록이 쓰이기 전에 백업(form-restore)으로만 복구합니다.\n"
                 if has_non_message(manifest) else "")
              + f"검수 기록 형식 이관 v2 · 목록 식별값 {digest}")
    ct.require(len(reason) <= 2000, "한 카드에 담기에는 목록이 깁니다. form-list --task로 작업을 나눠 주세요.")
    return dict(title=f"검수 기록 형식 이관 승인 (목록 {digest[:12]})", options=list(FORM_OPTIONS), advice="", reason=clean("이유", reason, limit=2000),
                kind="permission", effects=list(CARD_EFFECTS))


def check_forms(store, db, manifest, approval=None):
    """Exactly as the records stand, with every record of each piece of work that is in the list: none of it moved by halves."""
    now = [x for x in forms(store, db, approval)]
    rows = {canonical(x) for x in now}
    listed = {canonical(x) for x in manifest} if type(manifest) is list else set()
    ct.require(listed and len(listed) == len(manifest) and listed <= rows
               and all(canonical(x) in listed for x in now if x["task"] in {y["task"] for y in manifest}),
               "지금의 기록과 정확히 일치하고 작업마다 빠짐없는 목록이 필요합니다. 새 목록을 만들어 새 승인 카드로 물어야 합니다.")


def _standing(snap, db, ident):
    """What must be the same after the change: whether it is held, from which point of the talk, what is shown as the
    ground of that and why, and what waits to be read. Only the number of the record that says so may differ."""
    t = db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()
    terms = snap._review_terms_eval(db, t)
    source = terms["source"] or {}
    shown = [terms.get(k) for k in ("state", "_pos", "scope", "origin", "by", "reason", "alarm", "result_event")]
    return shown, source.get("message"), source.get("source_hash"), rv.pending(db, t, terms, ct.plan_for(db, ident))


def apply_forms(store, manifest, decision):
    """Manual only, once per list, whole or not at all. The old rows stay as they are; each is set aside by a batch of
    `system` and, for a hold, written anew as a review term that says where it came from."""
    number(decision, "D")
    snap = Snapshot(store)
    with closing(store._connect()) as db:
        cut_over(db)
        db.executescript(rv.SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        ct.require(type(manifest) is list and manifest and all(type(x) is dict and x.get("form") == FORM and type(x.get("basis")) is str
                   and x.get("kind") in ("hold", "receipt", "stays") and type(x.get("task")) is str and x.get("owner") is not None for x in manifest),
                   "목록을 확인해 주세요.")
        manifest_hash = rv.digest(canonical(manifest))
        done = db.execute("SELECT receipt FROM review_batches WHERE manifest_hash=?", (manifest_hash,)).fetchone()
        if done:
            done = json.loads(done[0])
            ct.require(done["decision"] == f"D-{number(decision, 'D')}" and canonical(done["manifest"]) == canonical(manifest),
                       "이미 다른 승인으로 이행한 목록입니다.")
            return done
        card, d, e = authorized(db, manifest, decision, form_card)
        check_forms(store, db, manifest, d["id"])
        tasks = sorted({int(x["task"][2:]) for x in manifest})
        before = [_standing(snap, db, i) for i in tasks]
        now, written = int(store.clock()), {}
        for x in manifest:
            if x["kind"] != "hold":
                continue
            row = db.execute("SELECT * FROM review_snapshot WHERE basis=?", (x["basis"],)).fetchone()
            src = json.loads(row["evidence"])
            legacy_source = {"kind": src["kind"], "id": src["id"], "hash": src["hash"]}
            if src.get("field") is not None:
                legacy_source["field"] = src["field"]
            payload = dict(v=2, term="hold", scope="task", origin="legacy_snapshot", source_actor=USER, reason=FROZEN_REASON,
                           alarm=row["basis"], boundary_message=row["position"], legacy_source=legacy_source)
            if src["kind"] == "message":
                m = db.execute("SELECT * FROM messages WHERE id=?", (src["id"],)).fetchone()
                if m["contact"] is not None or m["about"] is not None or snap._written(db, m):
                    legacy_source["indirect"] = True
                # Reference the original message by id and hash only; never copy original words or secrets into events.
                payload.update(source_message=src["id"], chat=src["chat"], source_hash=src["hash"],
                               quote="", quote_start=None, quote_end=None)
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)",
                       (now, "system", x["task"], REVIEW_TERM, x["turn"], json.dumps(payload, ensure_ascii=False)))
            written[x["basis"]] = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        receipt = dict(form=FORM, manifest=manifest, written=written, typed_non_message=has_non_message(manifest),
                       decision=f"D-{d['id']}", task=f"T-{d['task']}", event=e["id"],
                       choice=d["choice"], messages_through=json.loads(e["data"])["messages_through"], hash=rv.digest(canonical(card)), at=d["decided_at"])
        batch = db.execute("INSERT INTO review_batches(actor,at,decided,manifest_hash,receipt) VALUES('system',?,?,?,?)",
                           (now, e["id"], manifest_hash, canonical(receipt))).lastrowid
        db.executemany("INSERT INTO review_retired VALUES(?,?)", [(x["basis"], batch) for x in manifest if x["kind"] != "stays"])
        ct.require([_standing(snap, db, i) for i in tasks] == before, "옮기면 검수 상태가 달라지는 작업이 있어 아무것도 바꾸지 않았습니다.")
        db.commit()
        return receipt


def rows(db):
    """Every row of every table, to tell two files apart whatever order or pages they have."""
    return {name: Counter(tuple(r) for r in db.execute(f'SELECT * FROM "{name}"'))
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def only_that_move(now, before):
    """Is `now` the file `before` with one committed move and nothing else? Read off the batch that move committed with
    its own rows, so it holds however the command that made it ended."""
    new, old = rows(now), rows(before)
    added = {name: new.get(name, Counter()) - old.get(name, Counter()) for name in new | old}
    lost = {name: old.get(name, Counter()) - new.get(name, Counter()) for name in new | old}
    if len(list(added.get("review_batches", Counter()).elements())) != 1:
        return False
    batch = now.execute("SELECT id,receipt FROM review_batches WHERE id NOT IN (SELECT value FROM json_each(?))",
                        (json.dumps([r[0] for r in old.get("review_batches", Counter())]),)).fetchone()
    receipt = json.loads(batch["receipt"])
    if receipt.get("form") != FORM:
        return False
    written = set(receipt["written"].values())
    moved = Counter((x["basis"], batch["id"]) for x in receipt["manifest"] if x["kind"] != "stays")
    events = added.get("events", Counter())
    if added.get("review_retired", Counter()) != moved or {r[0] for r in events} != written or len(list(events.elements())) != len(written):
        return False
    # The count of event numbers moves with the events written, and nothing else moves.
    for name in new | old:
        if name == "sqlite_sequence":
            if written and ({k for k, _ in added[name]}, {k for k, _ in lost[name]} - {"events"}) != ({"events"}, set()):
                return False
            if written and dict(added[name].elements())["events"] != max(written) or not written and (added[name] or lost[name]):
                return False
        elif lost[name] or added[name] and name not in ("events", "review_batches", "review_retired"):
            return False
    return True
