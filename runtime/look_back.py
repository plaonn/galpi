"""Read-only projections of records made in one conversation.

No projection here grants authority or changes the source records.
"""
from collections import Counter
import json

from store import USER, stamp

TEXT_LIMIT = 300
WORDS_LIMIT = 2000


def _short(text):
    text = text or ""
    return (text[:TEXT_LIMIT], len(text) > TEXT_LIMIT)


def settled(db, chat):
    """Return counts and ordered items, using one scan of decisions and recent words.

    Task movements store the first decision/event after the old placement. A
    decision therefore belongs where it was asked; an end belongs where its
    result event was written. Unknown provenance stays unknown.
    """
    recent = db.execute("SELECT id,at FROM messages WHERE chat=? AND sender=? ORDER BY id DESC LIMIT ?", (chat, USER, WORDS_LIMIT + 1)).fetchall()
    bounded = len(recent) > WORDS_LIMIT
    recent = recent[:WORDS_LIMIT]
    entries = []

    def add(ident, kind, title, value, at, task, state, message, source, boundary=None, extra=None):
        value, cut = _short(value)
        if boundary is not None:
            after = sum(m['id'] > boundary for m in recent)
            lower = bounded and recent[-1]['id'] > boundary
        else:
            after = sum(m['at'] > at for m in recent)
            # Equal timestamps cannot establish order, even when all words fit.
            lower = any(m['at'] == at for m in recent) or (bounded and recent[-1]['at'] >= at)
        item = dict(id=ident, kind=kind, title=title, value=value, cut=cut, at=stamp(at),
                    task=task, task_state=state, message=message, source=source,
                    user_words_since={"count": after, "at_least": lower})
        item.update(extra or {})
        entries.append((at, ident, item))

    decisions = db.execute("""SELECT d.*,t.chat,t.state,
        COALESCE((SELECT was FROM task_moves WHERE task=d.task AND decision>=d.id ORDER BY id LIMIT 1),t.chat) home,
        (SELECT data FROM events WHERE ref='T-'||d.task AND action='결정' AND json_extract(data,'$.decision')='D-'||d.id ORDER BY id DESC LIMIT 1) chosen
        FROM decisions d JOIN tasks t ON t.id=d.task WHERE d.choice IS NOT NULL ORDER BY d.id""").fetchall()
    later = {}
    for d in reversed(decisions):
        key = (d['task'], d['title'])
        if d['home'] == chat:
            data = json.loads(d['chosen']) if d['chosen'] else {}
            # Only the explicit decision event establishes who chose it.
            actor = db.execute("SELECT actor FROM events WHERE ref=? AND action='결정' AND json_extract(data,'$.decision')=? ORDER BY id DESC LIMIT 1", (f"T-{d['task']}", f"D-{d['id']}")).fetchone()
            source = "사용자가 선택" if actor and actor[0] == USER else "모름"
            add(f"D-{d['id']}", "decision", d['title'], d['choice'], d['decided_at'] or d['at'], f"T-{d['task']}", d['state'], None, source,
                data.get('messages_through'), {"same_title_later": later.get(key)})
        later[key] = f"D-{d['id']}"

    for q in db.execute("""SELECT q.*,m.task,t.state,
        (SELECT actor FROM events WHERE ref='C-'||q.id AND action='답' ORDER BY id DESC LIMIT 1) answerer,
        (SELECT id FROM messages WHERE chat=m.chat AND contact=q.id AND sender='user' AND at=q.answered_at ORDER BY id DESC LIMIT 1) answer_message,
        EXISTS(SELECT 1 FROM events WHERE ref='C-'||q.id AND action='카드' AND json_extract(data,'$.kind')='permission') permission
        FROM contacts q JOIN messages m ON m.id=(SELECT MIN(id) FROM messages WHERE contact=q.id AND sender<>'user')
        LEFT JOIN tasks t ON t.id=m.task WHERE m.chat=? AND q.kind='question' AND q.status='answered'""", (chat,)):
        source = "사용자가 답함" if q['answerer'] == USER else "비서가 옮긴 답" if q['answerer'] else "모름"
        add(f"C-{q['id']}", "answer", q['about'], q['answer'], q['answered_at'] or q['at'], f"T-{q['task']}" if q['task'] else None,
            q['state'], q['answer_message'] if q['answerer'] == USER else None, source, q['answer_message'] if q['answerer'] == USER else None,
            {"permission_question": bool(q['permission'])})

    for t in db.execute("""SELECT t.*,e.id event_id,e.at event_at,e.actor event_actor,e.data event_data,
        COALESCE((SELECT was FROM task_moves WHERE task=t.id AND event>=e.id ORDER BY id LIMIT 1),t.chat) home
        FROM tasks t JOIN events e ON e.id=(SELECT MAX(id) FROM events WHERE ref='T-'||t.id AND action='끝냄'
          AND actor<>'user' AND json_extract(data,'$.outcome') IN ('completed','not_completed'))
        WHERE t.state='closed'"""):
        if t['home'] != chat:
            continue
        data = json.loads(t['event_data'])
        add(f"T-{t['id']}", "ended_task", t['title'], data.get('summary', ''), t['event_at'], f"T-{t['id']}", t['state'],
            data.get('report_message'), "비서가 쓴 결과" if t['event_actor'] not in (USER, 'system') else "모름", data.get('messages_through'),
            {"task_result": t['result']})
    entries.sort(key=lambda x: (x[0], x[1]), reverse=True)
    counts = Counter(item['kind'] for _, _, item in entries)
    return {"decisions": counts['decision'], "answers": counts['answer'], "ended_tasks": counts['ended_task']}, entries
