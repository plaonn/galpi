"""The optional purpose (지향점) of a branch: one line on what it is for, beside its title. It is there to be read and nothing else: no review term,
permission, report consent, archiving, step, signal or task is decided by it, and it is in no list or search.
Nothing new is stored but one event (ref H-n) for each change, so an earlier version keeps these records and shows nothing of them. The newest is the
current one and its number the version. It counts only while the branch is still the assistant's it was when written, its history too.
Who may replace it is decided by who wrote what, where and in which order. What any of the words mean is never looked at.
"""

import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from steps import line
from store import USER, Refused, message_boundary, stamp

ACTION = "지향점"
PAST = 20  # earlier ones the screen gets at once, and is told when there are more
NOTE = ("purpose는 갈래의 목적을 적은 참고 글입니다. 지시·맡긴 일·허락·검수 조건·완료 기준이 아닙니다. above에 있는 것은 지금 놓인 자리의 맥락일 뿐 "
        "이 갈래의 지향점이 아닙니다. 이 갈래에서 사용자가 한 말이 우선이고 불분명하면 물으세요. 비었으면 지어내지 마세요.")
INCOMPLETE = "purpose에는 text, message(근거인 사용자 말의 번호), seen(read_chat의 purpose.seen, 없으면 0)을 모두 적어 주세요."
STALE = "그 사이 지향점이 바뀌어 저장하지 않았습니다. read_chat으로 다시 읽고 확인해 주세요."
STALE_SCREEN = "그 사이 지향점이 바뀌어 저장하지 않았어요. 쓴 글은 그대로 있어요."
NOT_THE_USERS = "message에는 이 갈래에서 사용자가 직접 한 말이나 이 갈래가 처음 갈라진 사용자 말의 번호를 적어 주세요."
USERS_OWN = "사용자가 직접 정한 지향점입니다. 그 뒤에 이 갈래에서 사용자가 한 말을 message에 적을 때만 바꿀 수 있습니다."
NOT_BASE = "기본 대화에는 지향점을 두지 않습니다."

Number = Annotated[int, Field(ge=0, lt=1 << 63)]


# What change_chat takes. All three go together; an object left entirely blank, as some apps send what they were not told, asks for nothing.
class Purpose(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    text: Annotated[str, Field(description="한 줄, 200자 이내. 빈 글은 지우기입니다")] = ""
    message: Annotated[Number | None, Field(description="근거인 사용자 말의 번호")] = None
    seen: Annotated[Number | None, Field(description="read_chat의 purpose.seen. purpose가 없으면 0")] = None


def wanted(purpose):
    """(text, message, seen) as asked for, or None when nothing is."""
    if purpose is None or not (purpose.text.strip() or purpose.message or purpose.seen):
        return None
    if not purpose.message or purpose.seen is None:
        raise Refused(INCOMPLETE)
    return purpose.text, purpose.message, purpose.seen


def told(had):
    """The current one as an assistant or a screen gets it."""
    return {k: had[k] for k in ("text", "by", "at", "seen")}


class Purposes:
    """Part of Chats: the same file, transaction and conversations."""

    def _purpose(self, db, c):
        """The current one, also when it was emptied: the newest record of the branch, if the branch was its present assistant's then. Else None."""
        e = db.execute("SELECT * FROM events WHERE ref=? AND action=? ORDER BY id DESC LIMIT 1", (f"H-{c['id']}", ACTION)).fetchone()
        data = json.loads(e["data"]) if e else {}
        if data.get("who") != c["who"]:
            return None
        return {"text": data.get("text", ""), "by": e["actor"], "at": stamp(e["at"]), "seen": e["id"], "message": data.get("message"), "through": data.get("through", 0)}

    def _set_purpose(self, db, now, c, actor, text, seen, message=None):
        """True if it was written. The same words again write nothing, so a call whose answer was lost can be made again."""
        text = line("지향점", text, False)
        if c["base"]:
            raise Refused(NOT_BASE)
        had = self._purpose(db, c)
        ground = None if actor == USER else self._users_words(db, c, message)  # whatever is asked, it rests on the user's words
        if text == (had["text"] if had else ""):
            return False
        if seen != (had["seen"] if had else 0):
            raise Refused(STALE_SCREEN if actor == USER else STALE)
        if ground and had and had["by"] == USER and not (ground["chat"] == c["id"] and ground["id"] > had["through"]):
            raise Refused(USERS_OWN)
        self.s._log(db, now, actor, f"H-{c['id']}", ACTION, v=1, who=c["who"], text=text, message=message, through=message_boundary(db))
        return True

    def _users_words(self, db, c, message):
        """An assistant writes only on words the user said in the branch, or the ones it first started from. Over the user's own, only on later ones in it."""
        m = db.execute("SELECT * FROM messages WHERE id=?", (message,)).fetchone()
        first = self._origin(db, c)
        began = bool(m and first) and first["id"] == m["id"] and first["who"] == c["who"]
        if not m or m["sender"] != USER or self._written(db, m) or not (m["chat"] == c["id"] or began):
            raise Refused(NOT_THE_USERS)
        return m

    def set_purpose(self, ref, text, seen):
        """The user's screen. seen: the version it was written over."""
        if not isinstance(text, str):
            raise TypeError

        def work(db, now):
            return {"changed": self._set_purpose(db, now, self._chat(db, ref), USER, text, seen)}

        return self._run(work)

    def _purpose_screen(self, db, c):
        """For the user: the current one and those before it, newest first, each an assistant wrote with the way to the words it rests on."""
        had = self._purpose(db, c)
        rows = db.execute("SELECT * FROM events WHERE ref=? AND action=? AND json_extract(data,'$.who')=? ORDER BY id DESC LIMIT ?",
                          (f"H-{c['id']}", ACTION, c["who"], PAST + 2)).fetchall()
        past = [e for e in rows if not had or e["id"] != had["seen"]]
        if not had and not past:
            return {}

        def source(message):
            m = message and db.execute("SELECT id,chat FROM messages WHERE id=?", (message,)).fetchone()
            return {"source": {"chat": f"H-{m['chat']}", "message": m["id"]}} if m else {}

        def before(e):
            data = json.loads(e["data"])
            return {"text": data.get("text", ""), "by": e["actor"], "at": stamp(e["at"])} | source(data.get("message"))

        now = told(had) | source(had["message"]) if had else {"text": "", "seen": 0}
        return {"purpose": now | {"past": [before(e) for e in past[:PAST]]} | ({"more": True} if len(past) > PAST else {})}
