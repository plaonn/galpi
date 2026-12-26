"""Offline v1 snapshot. Never imported by the server or used for live decisions."""
import json
import re
from contextlib import closing

import contracts as ct
import review as rv
from store import USER, Refused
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


def eligible(db):
    """Only original, attributable direct messages. No synthetic or unknown source, no buttons."""
    for row in db.execute("""SELECT s.* FROM review_snapshot s JOIN tasks t ON t.id=s.task
                             WHERE t.turn=s.turn AND t.state='open' AND t.requester='user'
                             AND NOT EXISTS(SELECT 1 FROM review_cleanup)
                             AND NOT EXISTS(SELECT 1 FROM review_snapshot u WHERE u.task=t.id
                                            AND json_extract(u.evidence,'$.kind')<>'message')
                             AND NOT EXISTS(SELECT 1 FROM events WHERE ref='T-'||t.id AND
                                (action IN ('내 일로 바꿈','보고 동의','보고 동의 취소','보고 허용') OR
                                 action=? AND (actor=? OR json_extract(data,'$.term') IN ('hold','release'))))
                             ORDER BY s.id""", (REVIEW_TERM, USER)):
        e = json.loads(row["evidence"])
        plan = ct.plan_for(db, row["task"])
        if e["kind"] != "message" or plan and plan["plan"]["review"] == "required":
            continue  # planned review holds by itself; retiring its words would change nothing
        mid = e["id"]
        m = db.execute("""SELECT * FROM messages WHERE id=? AND sender=? AND contact IS NULL AND about IS NULL
                          AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.task=messages.task AND d.decided_at=messages.at)
                          AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.id=messages.task AND t.closed_at=messages.at)
                          """, (mid, USER)).fetchone()
        if (not m or m["text"] != e["text"] or rv.digest(m["text"]) != e["hash"] or f"H-{m['chat']}" != e["chat"]
                or rv.digest(canonical([2, row["task"], row["turn"], row["position"], e])) != row["basis"]
                or db.execute("SELECT 1 FROM events WHERE actor=? AND action IN ('보고 동의','보고 동의 취소') AND json_extract(data,'$.message')=?",
                              (USER, mid)).fetchone()):
            continue
        yield dict(task=f"T-{row['task']}", turn=row["turn"], chat=e["chat"], message=mid, source_hash=e["hash"], basis=row["basis"])


def cut_over(db):
    """A freeze that failed leaves its tables and no boundary: nothing is to be read off them."""
    if not (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_epoch'").fetchone()
            and db.execute("SELECT 1 FROM review_epoch WHERE v=2").fetchone()):
        raise Refused("전환하지 않은 저장소입니다. freeze를 먼저 실행하세요.")


def check(db, manifest):
    """Every item of the list is exactly one of the candidates as they stand now, and none is there twice."""
    cut_over(db)
    rows = {canonical(r) for r in eligible(db)}
    ct.require(type(manifest) is list and manifest and len({canonical(x) for x in manifest}) == len(manifest)
               and all(canonical(x) in rows for x in manifest), "지금의 후보와 정확히 일치하는 목록이 필요합니다.")


def approval_command(manifest):
    return "approve-review-cleanup-v2 " + rv.digest(canonical(manifest))


def apply_once(store, manifest, approval):
    """Manual only. The actor is system. No release event and no changes to the original evidence."""
    ct.check_ids(approval)
    with closing(store._connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        cut_over(db)
        if db.execute("SELECT 1 FROM review_cleanup").fetchone():
            raise Refused("이미 이행했습니다.")
        check(db, manifest)
        m = db.execute("""SELECT m.* FROM messages m JOIN said s ON s.message=m.id CROSS JOIN review_epoch v
                          WHERE m.id=? AND m.id>v.through_message AND m.sender=? AND m.task IS NULL
                          AND m.contact IS NULL AND m.about IS NULL
                          AND NOT EXISTS(SELECT 1 FROM reply_edges WHERE message=m.id)
                          AND NOT EXISTS(SELECT 1 FROM asked WHERE message=m.id)""", (approval, USER)).fetchone()
        ct.require(m and m["text"] == approval_command(manifest)
                   and not db.execute("SELECT 1 FROM messages WHERE sender=? AND id>?", (USER, approval)).fetchone(),
                   "정확한 목록에 대한 사용자의 최신 직접 승인 원문이 필요합니다.")
        receipt = dict(manifest=manifest, chat=f"H-{m['chat']}", message=approval, hash=rv.digest(m["text"]), at=m["at"])
        db.execute("INSERT INTO review_cleanup VALUES(2,'system',?,?,?)", (int(store.clock()), approval, canonical(receipt)))
        db.commit()
        return receipt
