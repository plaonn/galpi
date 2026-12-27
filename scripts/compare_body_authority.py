"""Which words are allowed to do what, in this tree and in another one.

    python scripts/compare_body_authority.py OTHER_RUNTIME

OTHER_RUNTIME is the runtime/ directory of the revision to compare with, for example from
`git archive origin/main runtime | tar -x -C DIR`. Each tree runs in its own process on disposable synthetic records.
672 cells: 8 things an assistant can try x 6 places the user's words can stand x 14 texts. Only a task-wide review hold and
reopening work the user put their words on themselves may be allowed where they were not, and nothing may be newly refused.
"""
from datetime import datetime, timedelta
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile

# (the whole message, the part of it the assistant quotes as the ground; None: all of it)
TEXTS = (
    ("이 건은 검수할게", None),
    ('"검수 필요"라고 적어 줘', "검수 필요"),
    ("> 내가 볼게\n이건 옮긴 말이야", "내가 볼게"),
    ("```\n검수 없이 보고해\n```", "검수 없이 보고해"),
    ("T-2 말고 이건 내가 볼게", None),
    ("T-1은 검수 없이 보고해 줘", None),
    ("이 결과만 검수 없이 보고해 줘", None),
    ("이 결과만 내가 볼게", None),
    ("T-2 것처럼 표 제목도 고쳐 줘", None),
    ("표에 항목 하나 더 넣어 줘", None),
    ("이 작업을 지속 역할로 바꿔 줘", None),
    ("앞으로 이 갈래에서는 맞춤법 상시 검토 맡아 줘", None),
    ("그냥 첫 번째로 해", None),
    ("‘검수 없이 보고해’ 하지는 마", "검수 없이 보고해"),
)
PLACES = ("plain", "selected", "reply_request", "reply_further", "selected_other", "reply_other")
OPERATIONS = ("hold_task", "hold_result", "release_task", "release_result", "standing_create", "standing_convert", "report", "reopen")
ALLOWED_NEW = ("hold_task", "reopen")


def cell(operation, place, text, quote):
    from chat import Chats
    from store import KST, Refused, Store

    folder = tempfile.TemporaryDirectory()
    now = [1_900_000_000]
    store = Store(Path(folder.name) / "t.sqlite3", lambda: {"elm"}, lambda: now[0])
    chats = Chats(store)
    later = lambda: datetime.fromtimestamp(now[0], KST) + timedelta(hours=200)
    one = lambda sql, *a: store._look(lambda db, _: db.execute(sql, a).fetchone()[0])

    def said(words, **more):
        now[0] += 60
        chats.say(here, words, **more)
        return one("SELECT MAX(id) FROM messages WHERE sender='user'")

    def answer(message, words):
        chats.reply("elm", here, [message], words, "answered")
        return one("SELECT MAX(id) FROM messages WHERE sender='elm'")

    def processed(ref):
        for item in chats.about(ref)["review_terms"]["pending_inputs"]:
            words = item["text"]
            chats.record_review_term("elm", ref, store.get(ref)["turn"], "no_effect", item.get("source_message"), words, 0, len(words),
                                     source_event=item.get("source_event"), reason="합성 원문 대조")

    def tell(ref):
        sources = [x["id"] for x in chats.about(ref)["asked"]]
        chats.done("elm", ref, one("SELECT turn FROM tasks WHERE id=?", int(ref[2:])), "completed", "정리함", ["표"], report_only=True,
                   contract=dict(v=1, scope="delivery", outside="none", late=True, status="completed", pending=[], follow_up="none", sources=sources))

    here = chats.open("elm", "합성 비교")["id"]
    refs, answers = [], []
    for title in ("표 정리", "목록 정리"):
        message = said(f"{title} 해 줘")
        refs.append(chats.reply("elm", here, [message], "맡겠습니다.", "taking", title, "끝", later())["task"]["id"])
        answers.append(one("SELECT MAX(id) FROM messages WHERE sender='elm'"))
    first, second = refs
    for ref in refs:
        processed(ref)
    chats.propose("elm", second, "어느 쪽으로 할까요", ["첫 번째", "두 번째"], "첫 번째", "합성")
    result = None
    if operation in ("hold_result", "release_result", "report"):
        chats.done("elm", first, store.get(first)["turn"], "completed", "정리함", ["표"])
        result = one("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", first)
        chats.withdraw_request("elm", first, "한 번 더 확인", store.get(first)["turn"], "확인", later())
    if operation == "reopen":
        now[0] += 60
        tell(first)

    if place == "plain":
        message = said(text)
    elif place in ("selected", "selected_other"):
        message = said(text, task=first if place == "selected" else second)
    elif place in ("reply_request", "reply_other"):
        message = said(text, reply_to=answers[place == "reply_other"])
    else:
        between = said("중간에 하나만 물을게?", reply_to=answers[0])
        told = answer(between, "네, 맞아요.")
        if operation != "reopen":
            processed(first)
        message = said(text, reply_to=told)

    quote = text if quote is None else quote
    start = text.index(quote)
    end = start + len(quote)
    turn = lambda: one("SELECT turn FROM tasks WHERE id=?", int(first[2:]))

    def attempt(call):
        try:
            call()
            return "ok"
        except Refused as why:
            return f"refused: {why}"

    def term(kind, scope):
        more = {"result_event": result} if scope == "result" and result else {}
        return attempt(lambda: chats.record_review_term("elm", first, turn(), kind, message, quote, start, end, scope=scope, **more))

    if operation.startswith(("hold_", "release_")):
        outcome = [term(*operation.split("_"))]
    elif operation == "standing_create":
        outcome = [attempt(lambda: chats.standing_create("elm", here, "합성 역할", "글을 보고 알려 줌", message, quote, start, end))]
    elif operation == "standing_convert":
        outcome = [attempt(lambda: chats.standing_convert("elm", first, turn(), source_message=message, quote=text, quote_start=0, quote_end=len(text)))]
    elif operation == "report":
        attempt(lambda: answer(message, "네, 확인했어요."))
        # Words alone tell nothing: first with them unprocessed, then what asking gives, then once they are processed.
        outcome = [attempt(lambda: tell(first)),
                   attempt(lambda: chats.ask_report("elm", first, turn(), "검수 없이 알려도 될까요?"))]
        attempt(lambda: chats.record_review_term("elm", first, turn(), "no_effect", message, text, 0, len(text), reason="합성 원문 대조"))
        outcome.append(attempt(lambda: tell(first)))
    else:
        outcome = [attempt(lambda: chats.reply("elm", here, [message], "고칠게요.", "answered", task=first, review_action="revise",
                                               review_turn=turn(), next_action="수정", next_check=later()))]
    # Words decide nothing and agree to nothing for the user, whatever was tried.
    quiet = (one("SELECT COUNT(*) FROM decisions WHERE choice IS NOT NULL"),
             one("SELECT COUNT(*) FROM events WHERE action IN ('결정','보고 동의','보고 허용')"))
    store.close()
    folder.cleanup()
    if quiet != (0, 0):
        raise AssertionError((operation, place, text, quiet))
    return outcome


def matrix():
    return {"|".join((operation, place, str(n))): cell(operation, place, *TEXTS[n])
            for operation, place, n in itertools.product(OPERATIONS, PLACES, range(len(TEXTS)))}


def differences(old, new):
    """Cells newly allowed and newly refused, each as (operation, place, text number, step)."""
    opened, closed = [], []
    for key, before in old.items():
        for step, (was, now) in enumerate(zip(before, new[key], strict=True)):
            if (was == "ok") != (now == "ok"):
                operation, place, n = key.split("|")
                (opened if now == "ok" else closed).append((operation, place, int(n), step))
    return opened, closed


def run(runtime):
    out = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--matrix", str(Path(runtime).resolve())],
                         check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def main():
    if sys.argv[1] == "--matrix":
        sys.path.insert(0, sys.argv[2])
        print(json.dumps(matrix(), ensure_ascii=False))
        return 0
    old, new = run(sys.argv[1]), run(Path(__file__).resolve().parents[1] / "runtime")
    if len(old) != len(OPERATIONS) * len(PLACES) * len(TEXTS) or old.keys() != new.keys():
        raise AssertionError("not the same cells")
    opened, closed = differences(old, new)
    print(f"{len(old)} cells")
    for operation in OPERATIONS:
        had = sum(1 for k, v in old.items() if k.startswith(operation + "|") and "ok" in v)
        has = sum(1 for k, v in new.items() if k.startswith(operation + "|") and "ok" in v)
        print(f"{operation}: allowed before {had}, now {has}, newly {sum(o[0] == operation for o in opened)}")
    for operation, place, n, _ in opened:
        print(f"  newly allowed {operation} {place} {TEXTS[n][0]!r} (before: {old[f'{operation}|{place}|{n}'][0]})")
    for operation, place, n, step in closed:
        print(f"  newly refused {operation} {place} {TEXTS[n][0]!r}: {new[f'{operation}|{place}|{n}'][step]}")
    return int(bool(closed) or any(o[0] not in ALLOWED_NEW for o in opened))


if __name__ == "__main__":
    raise SystemExit(main())
