"""What was chosen, answered and finished in one conversation, and its earlier words. Only reading.

Nothing here grants anything or changes a record, and nothing is kept: every call works it out from the records.
Which of them belong to a conversation is told in one place, `_found`, from ids and times alone, so that a count, the line on the
screen and the list cannot differ. Where each came from is looked up only for those that are handed out.

A task that was moved leaves behind what was chosen and written while it was there, as `Chats._there` tells it.
"""
import base64
from bisect import bisect_left, bisect_right
from collections import defaultdict
import hashlib
import hmac
import json
import secrets

from store import USER, Refused, norm, number, stamp

TEXT_LIMIT = 300  # of a value in a list
PAGE = 20  # items at once
WORDS_LIMIT = 2000  # messages one search reads at most, and of the latest ones counted: said after an item, or left out of a read
CHARS_LIMIT = 600000  # characters one search reads at most; a message is far shorter (`store.clean`), so it is read whole
MATCHES = 10
PART = 2000  # characters of one message at once
NEIGHBORS = 3
SKIP = 8  # words not yet received that are stepped over one by one; past that the last received one is taken
SYSTEM = "system"  # as in chat.py: the program itself
DECIDED = "‘{}’은(는) 이렇게 정했어: {}"  # what is said for the user when they choose; chat.py writes it, told back here
KINDS = {"D": "decisions", "C": "answers", "T": "ended_tasks"}  # in the order the screen picks its one line

# `notice` is on every answer. Where there is also a `note`, the note says what concerns later words and the notice does not say it twice.
# Together they are no longer than one paragraph of 96 characters, whichever the case.
THEN = '지금의 허락이 아닌 그때 기록입니다.'
THEIRS = THEN + ' 비서 글은 사용자의 뜻이 아닙니다.'  # where the assistant's own words may be in the answer
NOTICE = THEIRS + ' 뒤의 사용자 말이 다르면 뒤를 따르고 분명하지 않으면 물어보세요.'
NO_MATCH = '이 낱말이 없을 뿐, 안 정했거나 안 바뀌었다는 근거가 아닙니다. 다른 낱말로 찾거나 확인 못 했다고 하세요.'
MATCHED = '뒤에 다른 낱말로 바꿨을 수 있습니다. 다르면 뒤를 따르고 모르면 물으세요.'
MORE = ' 앞부분이 남았습니다.'
SAID_AFTER = '뒤에 사용자 말이 있으면 이 목록만으로 지금도 그렇다고 못 합니다. 다르면 뒤를, 모르면 물으세요.'
DENIED = '읽을 수 있는 내 대화가 아닙니다.'
BAD_CURSOR = 'cursor를 확인해 주세요.'


def _short(text):
    text = text or ""
    return text[:TEXT_LIMIT], len(text) > TEXT_LIMIT


def _list(values):
    """For `IN (SELECT value FROM json_each(?))`: one parameter, however many there are."""
    return json.dumps(list(values))


def _ends(db, tasks):
    """task -> (the event it last ended with, the result its assistant last wrote in that round or None).
    A round is over when the task is opened again, the result is handed back or the assistant takes it back."""
    ends = {}
    for e in db.execute("SELECT id,ref,at,actor,action,data FROM events WHERE ref IN (SELECT value FROM json_each(?))"
                        " AND action IN ('끝냄','거둠','다시 엶') ORDER BY id", (_list(f"T-{i}" for i in tasks),)):
        task = int(e["ref"][2:])
        if e["action"] != "끝냄":
            ends.pop(task, None)
            continue
        result, outcome = ends.get(task, (None, None))[1], json.loads(e["data"]).get("outcome")
        if outcome == "returned":
            result = None
        elif e["actor"] not in (USER, SYSTEM) and outcome in ("completed", "not_completed"):
            result = e
        ends[task] = e, result
    return ends


def _found(db, chat):
    """Everything that belongs to this conversation as (at, letter, number), the newest first. No texts, no sources.
    One statement for each table, however much there is; events are read only to place a finished task that was moved."""
    tasks = {r["id"]: r for r in db.execute(
        "SELECT id,chat,state,closed_at,created_at FROM tasks WHERE chat=?1 OR id IN (SELECT task FROM task_moves WHERE was=?1)", (chat,))}
    moves = defaultdict(list)
    for v in db.execute("SELECT task,was,decision,event FROM task_moves WHERE task IN (SELECT value FROM json_each(?)) ORDER BY id",
                        (_list(tasks),)):
        moves[v["task"]].append(v)

    def there(task, kind, ident):
        return next((v["was"] for v in moves.get(task, ()) if v[kind] >= ident), tasks[task]["chat"])

    keys = [(d["at"], "D", d["id"]) for d in db.execute(
        "SELECT id,task,COALESCE(decided_at,at) at FROM decisions WHERE choice IS NOT NULL AND task IN (SELECT value FROM json_each(?))",
        (_list(tasks),)) if there(d["task"], "decision", d["id"]) == chat]
    closed = [t for t in tasks.values() if t["state"] == "closed"]
    ends = _ends(db, [t["id"] for t in closed if t["id"] in moves])
    for t in closed:
        end, result = ends.get(t["id"], (None, None))
        written = result or end
        if (there(t["id"], "event", written["id"]) if written else t["chat"]) == chat:
            keys.append((t["closed_at"] or t["created_at"], "T", t["id"]))
    keys += [(q["at"], "C", q["id"]) for q in db.execute(
        "SELECT id,COALESCE(answered_at,at) at FROM contacts WHERE kind='question' AND status='answered' AND id IN"
        " (SELECT contact FROM messages WHERE chat=? AND sender<>? AND contact IS NOT NULL)", (chat, USER))]
    keys.sort(reverse=True)
    return keys


def _counted(keys):
    return {name: sum(k[1] == letter for k in keys) for letter, name in KINDS.items()}


def counts(db, chat):
    return _counted(_found(db, chat))


def omitted(db, chat, before):
    """What a read of the latest messages leaves out before `before`: how much, how much of it the user's and since when the conversation
    goes, or None. Only so far back is counted, and then `at_least` says so."""
    rows = db.execute("SELECT sender FROM messages WHERE chat=? AND id<? AND NOT (sender=? AND handled_at IS NULL) ORDER BY id DESC LIMIT ?",
                      (chat, before, USER, WORDS_LIMIT + 1)).fetchall()
    if not rows:
        return None
    more, rows = len(rows) > WORDS_LIMIT, rows[:WORDS_LIMIT]
    first = db.execute("SELECT at FROM messages WHERE chat=? ORDER BY id LIMIT 1", (chat,)).fetchone()
    return {"messages": len(rows), "from_user": sum(r["sender"] == USER for r in rows), "first_at": stamp(first["at"])} | (
        {"at_least": True} if more else {})


def summary(db, chat):
    """For the user's screen: the counts, a mark that changes when what is listed does, and the one item its line names."""
    keys = _found(db, chat)
    out = {"counts": _counted(keys), "mark": hashlib.sha256(_list(keys).encode()).hexdigest()[:16]}
    latest = next((k for letter in KINDS for k in keys if k[1] == letter), None)
    if latest:
        _, letter, ident = latest
        title, value = db.execute({"D": "SELECT title,choice FROM decisions WHERE id=?", "C": "SELECT about,answer FROM contacts WHERE id=?",
                                   "T": "SELECT title,'' FROM tasks WHERE id=?"}[letter], (ident,)).fetchone()
        value, cut = _short(value)
        out["latest"] = {"id": f"{letter}-{ident}", "title": title, "value": value, "cut": cut}
        if letter in ('D', 'C'):
            ref = f'{letter}-{ident}'
            event = ("SELECT data FROM events WHERE ref=(SELECT 'T-'||task FROM decisions WHERE id=?2) AND actor=?3 AND action='결정' AND json_extract(data,'$.decision')=?1 ORDER BY id DESC LIMIT 1" if letter == 'D' else
                     "SELECT CASE WHEN actor=?3 THEN data END FROM events WHERE ref=?1 AND action='답' ORDER BY id DESC LIMIT 1")
            permission, data = db.execute("SELECT EXISTS(SELECT 1 FROM events WHERE ref=?1 AND action='카드' AND json_extract(data,'$.kind')='permission'), (" + event + ")", (ref, ident, USER)).fetchone()
            if permission:
                out['latest'].update(permission_question=True, effect=json.loads(data).get('effect') if data else None)
    return out


def _button_lines(db, rows):
    """Of these messages of the user's, those the program wrote after a button, told as `Chats._written` tells it, all at once."""
    if not rows:
        return set()
    buttons = {r[0] for r in db.execute("SELECT m.id FROM messages m JOIN events e ON e.ref='C-'||m.contact AND json_extract(e.data,'$.message')=m.id"
                                      " WHERE m.id IN (SELECT value FROM json_each(?)) AND e.actor=? AND e.action='답'", (_list(m['id'] for m in rows), USER))}
    tasks = _list({m["task"] for m in rows})
    refs = _list(f"T-{i}" for i in {m["task"] for m in rows})
    typed = {r[0] for r in db.execute("SELECT message FROM review_inputs WHERE message IN (SELECT value FROM json_each(?))",
                                      (_list(m["id"] for m in rows),))}
    consent = {r[0] for r in db.execute(
        "SELECT json_extract(data,'$.message') FROM events WHERE ref IN (SELECT value FROM json_each(?)) AND actor=?"
        " AND action IN ('보고 동의','보고 동의 취소')", (refs, USER))}
    chosen = {(d["task"], d["decided_at"], DECIDED.format(d['title'], d['choice'])) for d in db.execute(
        "SELECT task,decided_at,title,choice FROM decisions WHERE decided_at IN (SELECT value FROM json_each(?))"
        " AND task IN (SELECT value FROM json_each(?))", (_list({m["at"] for m in rows}), tasks))}
    stopped = {t["id"]: (t["closed_at"], f"‘{t['title']}’은(는) 그만해도 돼.") for t in db.execute(
        "SELECT id,title,closed_at FROM tasks WHERE id IN (SELECT value FROM json_each(?)) AND state='closed' AND result='cancelled'", (tasks,))}

    def written(m):
        if not m['task'] or m['contact'] or m['about']:
            return False
        closed_at, line = stopped.get(m["task"], (None, None))
        return (m["id"] in consent or (m["task"], m["at"], m["said"]) in chosen or
                closed_at == m["at"] and m["said"].startswith(line))
    return {m["id"] for m in rows if m["id"] in buttons or m["id"] not in typed and written(m)}


def _later_words(db, chat):
    """(boundary, at) -> how much the user said after it. The latest messages are read once; of older ones it only says `at_least`."""
    rows = db.execute(
        "SELECT id,at,sender,task,contact,about,CASE WHEN sender=?1 THEN substr(text,1,1400) END said"
        " FROM messages WHERE chat=?2 ORDER BY id DESC LIMIT ?3", (USER, chat, WORDS_LIMIT + 1)).fetchall()
    bounded, rows = len(rows) > WORDS_LIMIT, rows[:WORDS_LIMIT]
    oldest = rows[-1] if rows else None
    lines = _button_lines(db, [m for m in rows if m["said"] is not None])
    words = [m for m in rows if m["sender"] == USER and m["id"] not in lines]
    ids, times = sorted(m["id"] for m in words), sorted(m["at"] for m in words)

    def after(boundary, at):
        if boundary is not None:
            return {"count": len(ids) - bisect_right(ids, boundary), "at_least": bounded and oldest["id"] > boundary}
        same = bisect_left(times, at) != bisect_right(times, at)  # within one second the order cannot be told
        return {"count": len(times) - bisect_right(times, at), "at_least": same or (bounded and oldest["at"] >= at)}
    return after


def _last_by(db, chat, at):
    """The id of the last message of this conversation said by `at`, or one before its first. Found by halving the index, so a few rows are
    read however long the conversation is. Where old records are not in the order of their times it lands elsewhere in this conversation."""
    first = db.execute("SELECT id FROM messages WHERE chat=? ORDER BY id LIMIT 1", (chat,)).fetchone()
    if not first:
        return None
    low, high = first[0] - 1, db.execute("SELECT id FROM messages WHERE chat=? ORDER BY id DESC LIMIT 1", (chat,)).fetchone()[0]
    while low < high:
        middle = (low + high + 1) // 2
        row = db.execute("SELECT id,at FROM messages WHERE chat=? AND id>=? ORDER BY id LIMIT 1", (chat, middle)).fetchone()
        if row["id"] <= high and row["at"] <= at:
            low = row["id"]
        else:
            high = middle - 1
    return low


def _near(db, chat, upto, boundary, at):
    """The message of this conversation where something was chosen or written, to read the talk around it. Not a message that says it.
    upto: the assistant's read mark, past which nothing of the user's is pointed at; None for the user."""
    place = boundary if boundary is not None else _last_by(db, chat, at)
    if place is None:
        return None

    def received(query, *values):
        return next((m["id"] for m in db.execute(query, values) if upto is None or m["sender"] != USER or m["id"] <= upto), None)
    back = "SELECT id,sender FROM messages WHERE chat=? AND id<=? ORDER BY id DESC LIMIT ?"
    found = received(back, chat, place, SKIP)
    if found is None and upto is not None:  # nothing but words not yet received right there
        found = received(back, chat, min(place, upto), 1)
    return found or received("SELECT id,sender FROM messages WHERE chat=? AND id>? ORDER BY id LIMIT ?", chat, place, SKIP)


def _handed(db, chat, tasks):
    """"T-n" -> when it was last given to another assistant, asked only of a base conversation. No move is written then (reassignment,
    succession), so the talk of a record made before that may be elsewhere and nothing here is pointed at as it. A branch takes such a
    task only when the whole branch goes along, words and all. (A reminder of the same turn is written without a summary.)"""
    if not tasks:
        return {}
    return dict(db.execute(
        "SELECT ref,MAX(at) FROM events WHERE ref IN (SELECT value FROM json_each(?2))"
        " AND (action='승계' AND NOT COALESCE(json_extract(data,'$.requester_only'),0) OR action='다시 맡김' AND json_extract(data,'$.summary') IS NOT NULL)"
        " AND EXISTS (SELECT 1 FROM chats WHERE id=?1 AND base) GROUP BY ref", (chat, _list(tasks))).fetchall())


def _decisions(db, ids):
    """id -> (what it says, the boundary of the choice)."""
    rows = db.execute("SELECT d.id,d.task,d.title,d.choice,d.options,d.decided_at,d.at,t.state FROM decisions d JOIN tasks t ON t.id=d.task"
                      " WHERE d.id IN (SELECT value FROM json_each(?))", (_list(ids),)).fetchall()
    tasks = _list(f"T-{i}" for i in {d["task"] for d in rows})
    cards = _list(f"D-{i}" for i in ids)
    chosen, effects = {}, {}
    for e in db.execute("SELECT actor,data FROM events WHERE ref IN (SELECT value FROM json_each(?)) AND action='결정'"
                        " AND json_extract(data,'$.decision') IN (SELECT value FROM json_each(?)) ORDER BY id", (tasks, cards)):
        data = json.loads(e["data"])
        chosen[data["decision"]] = e["actor"], data
        if e['actor'] == USER:
            effects[data['decision']] = data.get('effect')
    permission = {r[0] for r in db.execute("SELECT ref FROM events WHERE ref IN (SELECT value FROM json_each(?)) AND action='카드'"
                                           " AND json_extract(data,'$.kind')='permission'", (cards,))}
    same = db.execute("SELECT id,task,title FROM decisions WHERE choice IS NOT NULL AND task IN (SELECT value FROM json_each(?))"
                      " AND title IN (SELECT value FROM json_each(?)) ORDER BY id",
                      (_list({d["task"] for d in rows}), _list({d["title"] for d in rows}))).fetchall()
    out = {}
    for d in rows:
        actor, data = chosen.get(f"D-{d['id']}", (None, {}))
        later = next((x["id"] for x in same if x["id"] > d["id"] and (x["task"], x["title"]) == (d["task"], d["title"])), None)
        value, cut = _short(d["choice"])
        item = dict(kind="decision", title=d["title"], value=value, cut=cut, task=f"T-{d['task']}", task_state=d["state"],
                            message=None, source="사용자가 선택" if actor == USER else "모름",  # only the event says who chose
                            same_title_later=later and f"D-{later}", permission_question=f"D-{d['id']}" in permission)
        if item['permission_question']:
            item['effect'] = effects.get(f"D-{d['id']}")
        if d['choice'] not in json.loads(d['options']):
            item['_notice'] = (d['decided_at'], DECIDED.format(d['title'], d['choice']))  # not the task: the user can make one of the notice
        out[d["id"]] = item, data.get("messages_through")
    return out


def _answers(db, chat, ids):
    """id -> (what it says, the user's own message of the answer or None, the question in this conversation)."""
    rows = db.execute("SELECT id,about,answer,answered_at FROM contacts WHERE id IN (SELECT value FROM json_each(?))", (_list(ids),)).fetchall()
    words = sorted(db.execute("SELECT id,contact,sender,task,at FROM messages WHERE chat=? AND contact IN (SELECT value FROM json_each(?))",
                              (chat, _list(ids))).fetchall(), key=lambda m: m["id"])  # sorted here, so that the index of the contacts is taken
    refs = _list(f"C-{i}" for i in ids)
    answerer = {r["ref"]: (r["actor"], json.loads(r["data"])) for r in db.execute(
        "SELECT ref,actor,data FROM events WHERE ref IN (SELECT value FROM json_each(?)) AND action='답' ORDER BY id", (refs,))}
    permission = {r[0] for r in db.execute("SELECT ref FROM events WHERE ref IN (SELECT value FROM json_each(?)) AND action='카드'"
                                           " AND json_extract(data,'$.kind')='permission'", (refs,))}
    asked = {}
    for m in words:
        if m["sender"] != USER:
            asked.setdefault(m["contact"], m)
    states = dict(db.execute("SELECT id,state FROM tasks WHERE id IN (SELECT value FROM json_each(?))",
                             (_list({m["task"] for m in asked.values() if m["task"]}),)).fetchall())
    out = {}
    for q in rows:
        (by, data), question = answerer.get(f"C-{q['id']}", (None, {})), asked[q["id"]]
        own = [m["id"] for m in words if m["contact"] == q["id"] and m["sender"] == USER and m["at"] == q["answered_at"]]
        message = own[0] if by == USER and len(own) == 1 else None
        value, cut = _short(q["answer"])
        item = dict(kind="answer", title=q["about"], value=value, cut=cut, task=question["task"] and f"T-{question['task']}",
                            task_state=states.get(question["task"]), message=None if by == USER and data.get('message') == message else message,
                            source="사용자가 답함" if by == USER else "비서가 옮긴 답" if by else "모름",
                            permission_question=f"C-{q['id']}" in permission)
        if item['permission_question']:
            item['effect'] = data.get('effect') if by == USER else None
        out[q["id"]] = item, message, question["id"]
    return out


def _tasks(db, chat, ids):
    """id -> (what it says, the boundary of what was written, when that was)."""
    rows = db.execute("SELECT id,title,state,result,closed_at,created_at FROM tasks WHERE id IN (SELECT value FROM json_each(?))", (_list(ids),)).fetchall()
    ends = _ends(db, ids)
    out = {}
    for t in rows:
        end, result = ends.get(t["id"], (None, None))
        written = result or end
        data = json.loads(written["data"]) if written else {}
        value, cut = _short(data.get("summary", "") if result else "")  # what is not the assistant's result is not shown as one
        source = ("비서가 쓴 결과" if result else "모름" if not end or end["actor"] == SYSTEM
                  else "사용자가 끝냄" if end["actor"] == USER else "비서가 끝냄")
        report = data.get("report_message")
        if report and not db.execute("SELECT 1 FROM messages WHERE id=? AND chat=?", (report, chat)).fetchone():
            report = None
        closed = t["closed_at"] or t["created_at"]
        item = dict(kind="ended_task", title=t["title"], value=value, cut=cut, task=f"T-{t['id']}", task_state=t["state"],
                    message=report, source=source, task_result=t["result"])
        if result and result["at"] != closed:
            item["result_at"] = stamp(result["at"])
        out[t["id"]] = item, data.get("messages_through"), written["at"] if written else closed
    return out


def _unread(db, chat, upto, notices):
    """Of these choices, those whose notice (what was said for the user when they chose) is in this conversation past the read mark.
    notices: {decision: (messages_through of the choice or None, second, words)}. SQLite compares the words. It looks at one message where the
    record names the place and else at those of that second, never at all that is unread or at the whole conversation."""
    first, ranges, found = None, {}, set()
    for ident, (boundary, at, words) in notices.items():
        if boundary is not None:  # the notice was written next, in the same transaction: the first message here past the boundary
            hit = db.execute("SELECT id>? AND sender=? AND at=? AND text=? FROM messages WHERE chat=? AND id>? ORDER BY id LIMIT 1",
                             (upto, USER, at, words, chat, boundary)).fetchall()
        else:  # an older record: found by its second. Where seconds are out of order too it can be missed; get_record gives the same value
            if first is None:
                first = db.execute("SELECT at FROM messages WHERE chat=? AND id>? ORDER BY id LIMIT 1", (chat, upto)).fetchall()
            if not first or first[0][0] > at:  # nothing unread, or only of later seconds
                continue
            if at not in ranges:
                ranges[at] = max(upto, _last_by(db, chat, at - 1)), _last_by(db, chat, at)
            hit = db.execute("SELECT EXISTS(SELECT 1 FROM messages WHERE chat=? AND id>? AND id<=? AND sender=? AND at=? AND text=?)",
                             (chat, *ranges[at], USER, at, words)).fetchall()
        if hit and hit[0][0]:
            found.add(ident)
    return found


def _items(db, chat, keys, me, upto):
    """The items of these keys, in their order. me: the assistant reading, or None for the user."""
    of = defaultdict(list)
    for _, letter, ident in keys:
        of[letter].append(ident)
    decisions = _decisions(db, of["D"]) if of["D"] else {}
    notices = {ident: (boundary, *item.pop('_notice')) for ident, (item, boundary) in decisions.items() if '_notice' in item}
    unread = _unread(db, chat, upto, notices) if me is not None else ()
    answers = _answers(db, chat, of["C"]) if of["C"] else {}
    tasks = _tasks(db, chat, of["T"]) if of["T"] else {}
    after = _later_words(db, chat) if keys else None
    handed = _handed(db, chat, {item["task"] for item, *_ in [*decisions.values(), *tasks.values()]})
    mark = None if me is None else upto
    out = []
    for at, letter, ident in keys:
        asked = written = None
        if letter == "D":
            item, boundary = decisions[ident]
            if ident in unread:
                item |= {'value': '', 'cut': False, 'unread': True}
        elif letter == "C":
            item, boundary, asked = answers[ident]
            if me is not None and item["source"] != "비서가 옮긴 답" and (not boundary or boundary > upto):
                item |= {"value": "", "cut": False, "unread": True, "message": None}
                if item['permission_question']:
                    item['effect'] = None
        else:
            item, boundary, written = tasks[ident]
        since = after(boundary, written or at)
        if not item["message"]:  # where to read the talk, kept apart from a message that holds the words themselves
            if letter == "C":  # the question itself was asked here
                near = asked
            else:
                when = written or at
                near = handed.get(item["task"], when - 1) < when and _near(db, chat, mark, boundary, when)
            if near:
                item["near"] = near
        out.append({"id": f"{letter}-{ident}", "at": stamp(at), "user_words_since": since} | item)
    return out


# Cursor integrity is scoped to the running server: cursors end with a restart and never give access to a conversation.
_CURSOR_KEY = secrets.token_bytes(32)


def _cursor(payload):
    raw = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()
    mac = hmac.digest(_CURSOR_KEY, raw, 'sha256')
    return base64.urlsafe_b64encode(mac + raw).decode().rstrip('=')


def _uncursor(token, expected):
    try:
        if not isinstance(token, str) or len(token) > 4096:
            raise ValueError
        data = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        if base64.urlsafe_b64encode(data).decode().rstrip('=') != token:
            raise ValueError
        mac, raw = data[:32], data[32:]
        if not hmac.compare_digest(mac, hmac.digest(_CURSOR_KEY, raw, 'sha256')):
            raise ValueError
        payload = json.loads(raw)
        if any(payload.get(k) != v for k, v in expected.items()):
            raise ValueError
        return payload
    except (ValueError, TypeError, UnicodeError):
        raise Refused(BAD_CURSOR) from None


def lookup(store, ref, me=None, query=None, message=None, cursor=None):
    """One snapshot, no writes. me=None is the authenticated user screen."""
    if query is not None and message is not None:
        raise Refused('query와 message는 함께 쓸 수 없습니다.')
    if query is not None:
        if not isinstance(query, str) or len(query) > 200 or not (terms := norm(query).split()) or len(terms) > 8:
            raise Refused('검색어는 200자와 여덟 낱말 이내로 적어 주세요.')
        query = ' '.join(terms)
    if message is not None and (type(message) is not int or not 0 < message < 1 << 63):
        raise Refused('메시지 번호를 확인해 주세요.')
    mode = 'query' if query is not None else 'message' if message is not None else 'settled'
    try:
        ident = number(ref, 'H')
        if not 0 < ident < (1 << 63):
            raise ValueError
    except (ValueError, TypeError):
        raise Refused(DENIED) from None
    expected = {'chat': ident, 'mode': mode, 'query': query, 'message': message, 'reader': me}
    page = _uncursor(cursor, expected) if cursor is not None else {}

    def work(db, now):
        c = db.execute('SELECT * FROM chats WHERE id=?', (ident,)).fetchone()
        if not c or me is not None and c['who'] != me:
            raise Refused(DENIED)
        parent = db.execute('SELECT * FROM chats WHERE id=?', (c['parent'],)).fetchone() if c['parent'] else None
        up = None if not parent else {'chat': f"H-{parent['id']}", 'archived': bool(parent['archived_at']), 'has_parent': bool(parent['parent'])}
        if parent and (me is None or parent['who'] == me):
            up['title'] = parent['title']
        mark = db.execute('SELECT upto FROM reads WHERE chat=? AND who=?', (ident, c['who'])).fetchone()
        upto = mark[0] if mark else 0

        def hidden(m):
            return me is not None and m['sender'] == USER and m['id'] > upto

        def view(m, offset=0):
            part = m['text'][offset:offset + PART]
            return {'id': m['id'], 'from': m['sender'], 'at': stamp(m['at']), 'text': part, 'cut': offset + len(part) < len(m['text'])}

        out = {'chat': f'H-{ident}', 'parent': up, 'notice': NOTICE}
        if mode == 'settled':
            keys = _found(db, ident)
            rest = [k for k in keys if k < tuple(page['after'])] if 'after' in page else keys
            out |= {'settled': _counted(keys), 'total': len(keys), 'items': _items(db, ident, rest[:PAGE], me, upto)}
            if len(rest) > PAGE:
                out['cursor'] = _cursor(expected | {'after': rest[PAGE - 1]})
            if any(i['user_words_since']['count'] or i['user_words_since']['at_least'] for i in out['items']):
                out |= {'notice': THEIRS, 'note': SAID_AFTER}
            return out
        if mode == 'message':
            m = db.execute('SELECT * FROM messages WHERE id=? AND chat=?', (message, ident)).fetchone()
            if not m or hidden(m):
                raise Refused('이 대화에서 볼 수 있는 메시지가 아닙니다.')
            offset = page.get('offset', 0)
            out['message'] = view(m, offset)
            out['message']['reply_to'] = [p[0] for p in db.execute('SELECT parent FROM reply_edges WHERE message=? AND owner=? ORDER BY position', (message, c['who']))]
            if offset + PART < len(m['text']):
                out['cursor'] = _cursor(expected | {'offset': offset + PART})
            if not offset:  # by the index, from both sides: never the whole conversation
                around = [*db.execute('SELECT * FROM messages WHERE chat=? AND id<? ORDER BY id DESC LIMIT ?', (ident, message, NEIGHBORS)),
                          *db.execute('SELECT * FROM messages WHERE chat=? AND id>? ORDER BY id LIMIT ?', (ident, message, NEIGHBORS))]
                neighbors = sorted(around, key=lambda x: abs(x['id'] - message))[:NEIGHBORS]
                out['unread'] = sum(hidden(x) for x in neighbors)
                out['neighbors'] = [view(x) for x in sorted(neighbors, key=lambda x: x['id']) if not hidden(x)]
            return out
        # Whole messages, newest first. Each limit is looked at before the next one is taken.
        scanned = chars = unread = 0
        matches = []
        for m in db.execute('SELECT id,sender,at,substr(text,1,?) text FROM messages WHERE chat=? AND id<=? ORDER BY id DESC',
                            (CHARS_LIMIT, ident, page.get('before', (1 << 63) - 1))):
            size = 0 if hidden(m) else len(m['text'])
            if scanned >= WORDS_LIMIT or len(matches) >= MATCHES or scanned and chars + size > CHARS_LIMIT:
                out['cursor'] = _cursor(expected | {'before': m['id']})
                break
            scanned += 1
            if hidden(m):  # counted, never looked into: neither a word nor a length of it can be tried out
                unread += 1
                continue
            chars += size
            text = norm(m['text'])
            if all(term in text for term in terms):
                matches.append(view(m))
        note = (MATCHED if matches else NO_MATCH) + (MORE if 'cursor' in out else '')
        return out | {'notice': THEIRS if matches else THEN, 'note': note, 'messages': matches, 'unread': unread, 'scanned': scanned, 'scanned_chars': chars,
                      'searched_to_start': 'cursor' not in out}
    return store._look(work)
