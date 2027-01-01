"""The user's web page: the login, the 갈피 screens (ui/) with the calls they make, and the read-only record pages."""

from contextlib import nullcontext
from contextvars import ContextVar
import asyncio
from datetime import datetime
import base64
import gzip
import hashlib
import hmac
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from app_icon import app_icon
from settings import PALETTES
from admin import hash_password
from changes import Busy, Changes
from chat_delta import ChatDeltas
from files import THUMB
import images
from kept import Kept
import latency
import look_back
from review_uploads import ReviewUploads
from store import KST, LOOK, USER, Refused
from turns import Crowded, Turns
from version_info import VersionMetadataError, VersionRegistry

COOKIE = "__Host-handoff"
SESSION = 30 * 86400
TRIES, TRY_WINDOW = 10, 600
HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' blob:; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}
PAGE = HEADERS | {"Content-Security-Policy": HEADERS["Content-Security-Policy"] + "; frame-src 'self'"}  # the one frame: /diagram
ORIGINAL = {  # a file the user put in is never a page here: saved rather than opened, run by nothing, and not for another site to draw
    "Content-Security-Policy": "default-src 'none'; sandbox; frame-ancestors 'none'", "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, no-store",  # not written to the browser's disk: the screen keeps what it shows in memory, for as long as it is open
}
PACKED = 1024  # an answer longer than this is sent compressed
WAIT = 25  # seconds a screen is kept waiting for news: below what proxies commonly allow a silent request
LOOK_WRITES = ("looks", "apply_looks", "dismiss_looks", "look_check")  # the paths that are about looks.py
READS = {"chats": 0, "tasks": 1, "look_back": 1, "refs": 1, "state": 2}  # what the screens read over and over, and which goes first: what was opened, then the list
CSS = """
:root{color-scheme:light dark;--bg:#f6f6f4;--card:#fff;--text:#1d1d1b;--dim:#63635e;--line:#deded8;--warn:#a13a12;--link:#1c5fa8;--new:#fff0b8}
@media(prefers-color-scheme:dark){:root{--bg:#171716;--card:#222220;--text:#ecece7;--dim:#a3a39b;--line:#3a3a36;--warn:#f0986f;--link:#8ab8ec;--new:#57491c}}
@view-transition{navigation:auto}::view-transition-old(root),::view-transition-new(root){animation-duration:.15s}
html[data-dir=forward]{--x:56px}html[data-dir=back]{--x:-56px}
html[data-dir]::view-transition-new(root){animation:come .2s ease-out}html[data-dir]::view-transition-old(root){animation:leave .2s ease-out both}
@keyframes come{from{opacity:0;transform:translateX(var(--x))}}@keyframes leave{to{opacity:0;transform:translateX(calc(var(--x)*-1))}}
@media(prefers-reduced-motion:reduce){@view-transition{navigation:none}nav::after{transition:none!important}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 system-ui,-apple-system,"Apple SD Gothic Neo",sans-serif}
main,header{max-width:760px;margin:0 auto;padding:20px 16px 60px}header{padding-bottom:0}header+main{padding-top:0}header p{margin:16px 0}header b{font-weight:400}
[data-open] #list,body:not([data-open]) #detail{display:none}#list,#detail{container-type:inline-size}
h1{font-size:1.3rem;margin:0 0 4px}h2{font-size:1.05rem;margin:32px 0 8px}
a{color:var(--link)}.dim{color:var(--dim);font-size:.88rem}.warn{color:var(--warn);font-weight:600}
.item{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:8px 0;overflow-wrap:anywhere}
.item p{margin:4px 0}.title{font-weight:600;text-decoration:none;color:var(--text)}.text{white-space:pre-wrap}
dl{margin:0}dt{color:var(--dim);font-size:.88rem;margin-top:10px}dd{margin:0}
input,button{font:inherit;padding:10px 12px;border-radius:8px;border:1px solid var(--line);width:100%;margin-top:10px}
button{background:var(--link);color:var(--bg);border:0}
button.no{background:none;color:var(--link);border:1px solid var(--line)}
input[type=radio],input[type=checkbox]{width:auto;margin:0 6px 0 0}
.own{--who:#80807a;--fill:transparent;--ink:inherit}
.lark,.chatgpt,.other,.claude,.spruce{--who:var(--text);--fill:var(--card);--ink:var(--text)}
nav{position:relative;display:flex;gap:4px;border-bottom:1px solid var(--line);margin:12px 0 16px}
nav a{padding:8px 14px;text-decoration:none;color:var(--dim);border-bottom:3px solid transparent;margin-bottom:-1px}
.tab{display:none;scroll-margin-top:100vh}
body:not([data-tab]) .tab:target,body:not([data-tab]):not(:has(.tab:target)) #tasks,[data-tab=tasks] #tasks,[data-tab=watches] #watches,[data-tab=memos] #memos{display:block}
nav a[aria-current],body:not([data-tab]):has(#tasks):not(:has(.tab:target)) nav a[href="/records#tasks"],body:not([data-tab]):has(#tasks:target) nav a[href="/records#tasks"],body:not([data-tab]):has(#watches:target) nav a[href="/records#watches"],body:not([data-tab]):has(#memos:target) nav a[href="/records#memos"]{color:var(--text);font-weight:650;border-color:var(--text)}
[data-tab] nav a[aria-current]{border-color:transparent}
[data-tab] nav::after{content:"";position:absolute;bottom:-1px;left:var(--at);width:var(--wide);height:3px;background:var(--text);transition:left .2s ease-out,width .2s ease-out}
nav .n{font-size:.82rem;font-weight:400;color:var(--dim)}
.count{font-size:1.1rem;margin:10px 0 18px}.count b{font-size:1.35rem}
.job{position:relative;background:var(--card);border:1px solid var(--dim);border-radius:10px;padding:10px 14px;margin:8px 0}
.node.root{margin:0 0 22px}.below{margin-left:30px}.below>.node{position:relative}
.below>.node::before{content:"";position:absolute;left:-16px;top:-8px;width:16px;height:32px;border:solid var(--dim);border-width:0 0 2px 2px;border-radius:0 0 0 8px}
.below>.node:not(:last-child)::after{content:"";position:absolute;left:-16px;top:0;bottom:-8px;border-left:2px solid var(--dim)}
.job .title::after{content:"";position:absolute;inset:0}
.job .next a{position:relative;z-index:1}.job:active{background:var(--bg);transform:scale(.99)}#list .item{position:relative}#list .item .title::after{content:"";position:absolute;inset:0}#list .item a:not(.title){position:relative;z-index:1}
.back{display:inline-block;padding:4px 12px 4px 0;margin-bottom:6px;text-decoration:none}
.back .close{display:none}
[data-stale] .asof::after{content:" · 갱신하지 못함";color:var(--warn);font-weight:600}
.job:hover .title{text-decoration:underline}
.line{display:flex;flex-wrap:wrap;gap:2px 14px;align-items:center;justify-content:space-between}
.line .title{flex:1 1 12rem;overflow-wrap:anywhere}.id{color:var(--dim);font-weight:400;font-size:.88rem;margin-right:4px}
.state{font-size:.9rem;color:var(--dim)}.state.warn{color:var(--warn)}
.job.stuck{border-color:var(--warn)}.job.ended,.job.closed{border-color:var(--line)}.job.ended{opacity:.62;--dim:var(--text)}.ended .who i{filter:saturate(.8)}
.next{margin:4px 0 0;color:var(--dim);font-size:.88rem;overflow-wrap:anywhere}
.people{display:inline-flex;align-items:center;gap:6px;font-size:.92rem;margin:6px 0 2px}
.who{display:inline-flex;align-items:center;gap:6px;color:var(--dim);padding:2px 10px 2px 3px;border-radius:99px;border:2px solid transparent}
.who i,.turn i{display:grid;place-items:center;width:22px;height:22px;flex:none;border-radius:50%;background:var(--fill);color:var(--ink);border:1px solid var(--who);font:600 11px/1 system-ui}
.who.own i,.turn.own i{border:0;overflow:hidden}.who svg.tint,.turn i svg.tint{width:22px;height:22px}.tint text{font:600 11px system-ui}.people>.who:first-child:not(.now){margin-left:-5px}.who.now{color:var(--text);font-weight:650;border-color:var(--who)}
.steps{display:inline-flex;font-size:.8rem;color:var(--dim)}
.steps span{position:relative;width:46px;text-align:center;padding-top:17px}
.steps span::before{content:"";position:absolute;top:1px;left:50%;width:14px;height:14px;margin-left:-7px;border-radius:50%;border:2px solid var(--mark,var(--dim));background:var(--card);color:var(--card);font:700 9px/10px system-ui;z-index:1}
.steps span+span::after{content:"";position:absolute;top:7px;right:50%;width:100%;height:2px;background:var(--line)}.steps .past+span::after{background:var(--dim)}
.steps .past::before{content:"✓";background:var(--dim)}.steps .got::before{background:radial-gradient(circle,var(--mark) 2.6px,var(--card) 3.2px)}
.steps .sent,.steps .got{--mark:var(--text);color:var(--text);font-weight:650}.stuck .steps .sent,.stuck .steps .got{--mark:var(--warn);color:var(--warn)}
@container(max-width:400px){.line .steps{flex:0 0 100%;margin-left:-10px}}
details.past-list{margin-top:28px}.past-list>summary{cursor:pointer;font-weight:600}
.job>.text{margin:10px 0 2px;overflow-wrap:anywhere}.job>dl{margin:12px 0 2px;padding-top:2px;border-top:1px solid var(--line)}
.turn{position:relative;display:grid;grid-template-columns:24px minmax(0,1fr) auto;gap:0 10px;padding-bottom:18px;overflow-wrap:anywhere}
.turn:not(:last-child)::before{content:"";position:absolute;left:11px;top:26px;bottom:2px;width:2px;background:var(--line)}
.turn time,.turn .got{font-size:.82rem;color:var(--dim)}.turn time{line-height:24px}.turn .said{grid-column:2/4}.turn .said p{margin:2px 0}
.turn.now i{box-shadow:0 0 0 2px var(--bg),0 0 0 4px var(--who)}.turn.now b{font-weight:650}.turn summary{cursor:pointer}
@media(min-width:900px) and (scripting:enabled){
body:has(#list){height:100dvh;overflow:hidden;display:grid;grid-template-rows:auto minmax(0,1fr)}
header{max-width:none;width:100%;display:flex;align-items:center;gap:24px;padding:0 20px;background:var(--card);border-bottom:1px solid var(--line)}
header p{display:contents}header b{font-weight:650;font-size:1rem;color:var(--text)}header .asof{order:2;margin-left:auto}
header nav{margin:0;border:0;align-self:stretch}header nav a{padding:13px 14px 10px}
header+main{max-width:none;width:100%;margin:0;padding:0;display:grid;grid-template-columns:clamp(360px,40vw,560px) minmax(0,1fr);overflow:hidden}
#list,#detail{display:block!important;overflow:auto;overscroll-behavior:contain;padding:12px 20px 40px}#list{border-right:1px solid var(--line)}#detail{padding-top:20px}#detail>*{max-width:760px}
#list .job:has(.title[aria-current]),#list .item:has(.title[aria-current]){border-color:var(--link);box-shadow:0 0 0 1px var(--link)}
body:not([data-open]) #detail{display:grid!important;place-items:center}body:not([data-open]) #detail::before{content:"카드를 누르면 여기에 표시됩니다";color:var(--dim)}
#detail .back{float:right;position:sticky;top:0;z-index:2;padding:4px 12px;margin:0 0 6px 12px;background:var(--card);border:1px solid var(--line);border-radius:99px;color:var(--text);font-size:.88rem}
.back .close{display:inline}.back .up{display:none}}
"""
KEPT = {}  # files anyone may fetch; they hold no records


def answered(request, value, deltas=None):
    """The answer to one of the screen's questions. It is marked by what it says apart from the time it was said: what has not changed since
    the screen last asked is not sent again, only the time. The session was checked and the answer made anew before anything is compared."""
    plain = lambda v: json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    tag = f'W/"{hashlib.sha256(plain({k: v for k, v in value.items() if k != "now"})).hexdigest()[:32]}"'
    headers = HEADERS | {"ETag": tag, "Vary": "Accept-Encoding"}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers | ({"X-Now": value["now"]} if "now" in value else {}))
    body = plain(value)
    if deltas is not None and request.headers.get("X-Chat-Delta") == "1":
        path = str(request.url.path) + "?" + str(request.url.query)
        patch = deltas.answer(path, request.headers.get("if-none-match"), tag, value, body)
        if patch is not None:
            body, headers = patch, headers | {"X-Chat-Delta": "1"}
    if len(body) > PACKED and "gzip" in request.headers.get("accept-encoding", ""):
        body, headers = gzip.compress(body, 6, mtime=0), headers | {"Content-Encoding": "gzip"}
    return Response(body, headers=headers, media_type="application/json")


def keep(path, content, kind):
    """A changed file gets a new address, so browsers may keep the old one."""
    query = f"v={hashlib.sha256(content).hexdigest()[:12]}"
    KEPT[path] = (content, kind, query.encode("ascii"))
    return f"{path}?{query}"


HERE = Path(__file__).parent


def diagram_frame():
    """The page that draws Mermaid diagrams, in a frame of /. Its two scripts are inline and pinned by hash.
    The sandbox gives it an opaque origin even opened by itself. See ui/vendor/README.md for CSP limits. Mermaid writes style sheets while it draws: allowed here and nowhere else."""
    scripts = [(HERE / "ui" / name).read_text() for name in ("vendor/mermaid.min.js", "diagram.js")]
    hashes = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in scripts)
    policy = f"default-src 'none'; script-src {hashes}; style-src 'unsafe-inline'; sandbox allow-scripts; frame-ancestors 'self'"
    page = '<!doctype html><meta charset="utf-8">' + "".join(f"<script>{s}</script>" for s in scripts)
    return page.encode(), {"Content-Security-Policy": policy}


OWN_HEADERS = {}  # kept files that go out under headers of their own
PACKED_ONCE = {}  # path -> (content, the same compressed): for what is large enough to be worth it
DIAGRAM, OWN_HEADERS["/diagram"] = diagram_frame()
DIAGRAM_AT = keep("/diagram", DIAGRAM, "text/html")
PACKED_ONCE["/diagram"] = (DIAGRAM, gzip.compress(DIAGRAM, 9, mtime=0))
STYLE_AT = keep("/style.css", CSS.encode(), "text/css")
SCRIPT_AT = keep("/app.js", (HERE / "app.js").read_bytes(), "text/javascript")
ICON_AT = keep("/icon.png", app_icon(), "image/png")
APP_AT = keep("/app.webmanifest", json.dumps({  # lets a phone install the page as an app
    "id": "/", "start_url": "/", "scope": "/", "display": "standalone", "lang": "ko", "name": "갈피", "short_name": "갈피",
    "background_color": "#f6f6f4", "theme_color": "#f6f6f4",
    "icons": [{"src": ICON_AT, "sizes": "512x512", "type": "image/png", "purpose": p} for p in ("any", "maskable")],
}, ensure_ascii=False).encode(), "application/manifest+json")
UI = (HERE / "ui" / "index.html").read_text()
for mark, name, kind in (("UI_CSS", "ui.css", "text/css"), ("UI_JS", "ui.js", "text/javascript"), ("RICH_JS", "rich.js", "text/javascript"),
                         ("MATH_CSS", "vendor/temml.css", "text/css"), ("MATH_JS", "vendor/temml.min.js", "text/javascript")):
    UI = UI.replace(mark, keep(f"/{name.removeprefix('vendor/')}", (HERE / "ui" / name).read_bytes(), kind))
UI = UI.replace("APP_AT", APP_AT).replace("ICON_AT", ICON_AT).replace("DIAGRAM_AT", DIAGRAM_AT)
# These public, versioned files contain no conversation data. Compress once at
# startup, not per request; keep the identity bytes for clients that need them.
for path in ("/ui.js", "/rich.js", "/temml.min.js", "/ui.css", "/temml.css"):
    content = KEPT[path][0]
    PACKED_ONCE[path] = (content, gzip.compress(content, 6, mtime=0))


def accepts_gzip(header):
    """Respect an explicit gzip refusal, including when a wildcard is present."""
    choices = {}
    for item in header.split(","):
        name, *params = item.split(";")
        name = name.strip().lower()
        if name not in ("gzip", "*"):
            continue
        quality = 1.0
        for param in params:
            key, sep, value = param.strip().partition("=")
            if key.lower() == "q" and sep:
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0
                if not 0 <= quality <= 1:
                    quality = 0
        choices[name] = quality
    return choices.get("gzip", choices.get("*", 0)) > 0

# Product classes identify an assistant; unset appearance colours follow the page theme.
# No company's mark is in the code: a picture is the owner's to add on the screen (looks.py).
BRANDS = ContextVar("brands", default={})  # name -> product, for the record page being drawn
LOOKS = ContextVar("looks", default={})  # name -> the owner's own setting (looks.py), which goes before the product's


def read_brands(file):
    """The owner's own list, {"registered name": "product"}, kept beside the tokens and never in the code. Only a name written there
    gets a product's look: nothing is guessed from what a name says or from the order of registration. A renamed assistant is a new name."""
    if not file or not file.exists():
        return {}
    try:
        given = json.loads(file.read_text())
        return {name: PALETTES[product] for name, product in given.items() if isinstance(product, str) and product in PALETTES and name not in (USER, "system")}
    except (OSError, ValueError, AttributeError) as error:  # a mistake in it must not take the screens down
        print(f"{file.name} is not used: {type(error).__name__}", file=sys.stderr)
        return {}


LINK = re.compile(r"https?://[^\s<>\"'`]+|\b[TMWC]-\d+\b")
RESULT = {"completed": "완료", "not_completed": "끝내지 못함", "accepted": "검수 후 완료", "returned": "고쳐 달라고 함", "cancelled": "취소"}
LABEL = {
    "text": "내용", "summary": "상황", "evidence": "근거", "reason": "이유", "outcome": "결과", "to": "받는 비서", "from": "넘긴 비서",
    "next_action": "다음 행동", "next_check": "다음 확인", "user_quote": "사용자 발언", "source": "출처", "note": "메모", "until": "종료 예정", "run": "실행",
    "about": "주제", "check": "확인할 것", "accept_if": "수락 기준", "repeat_reason": "다시 알린 이유", "contact": "질문·알림", "title": "제목", "body": "본문", "tags": "태그", "version": "버전", "effect": "허용 여부", "effects": "선택별 허용 여부",
}
SOURCE = {"web_ui": "사용자 화면"}
HIDDEN_DETAIL = {"once", "basis", "still_run_by_retired", "requester_only"}


def rich(text):
    """Escape everything; link only http(s) addresses and record IDs."""
    out, at, text = [], 0, str(text)
    for m in LINK.finditer(text):
        word = m.group().rstrip(".,;:!?)]}")
        href = word if word.startswith("http") else "/" + word
        out += [escape(text[at:m.start()]), f'<a href="{escape(href)}" rel="noreferrer">{escape(word)}</a>']
        at = m.start() + len(word)
    return "".join(out) + escape(text[at:])


def disposition(how, name):
    """The name twice: plain letters for what reads only those, and the whole of it encoded. No quote, line break or path gets into the header."""
    return f"{how}; filename=\"{re.sub(r'[^A-Za-z0-9._ -]', '_', name)}\"; filename*=UTF-8''{quote(name, safe='')}"


def pieces(f):
    with f:
        while piece := f.read(65536):
            yield piece


def when(value):
    return escape(value[5:16].replace("T", " ")) if value else "-"


def page(title, body, status=200, script=False, mark=""):
    return HTMLResponse(
        f'<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<title>{escape(title)}</title><link rel="stylesheet" href="{STYLE_AT}"><link rel="manifest" href="{APP_AT}"><link rel="icon" href="{ICON_AT}"><link rel="apple-touch-icon" href="{ICON_AT}">'
        f'<meta name="theme-color" content="#f6f6f4"><meta name="theme-color" content="#171716" media="(prefers-color-scheme:dark)">{f'<script src="{SCRIPT_AT}" defer></script>' if script else ""}<body{mark}>{body}</body></html>',
        status, HEADERS,
    )


def stamp_day(at):
    return datetime.fromtimestamp(at, KST).strftime("%-m월 %-d일")


def version(*facts):
    """Changes when the card means something new, not when a time on it moves on. The script marks such cards."""
    return f' data-v="{hashlib.sha256(repr(facts).encode()).hexdigest()[:8]}"'


def item(ref, title, lines, *facts):
    return f'<div class="item"{version(*facts)}><a class="title" href="/{ref}">{escape(title)}</a>' + "".join(f"<p{c}>{t}</p>" for c, t in lines) + "</div>"


DIM, WARN, TEXT = ' class="dim"', ' class="warn"', ' class="text"'


def short(text, size=160):
    return rich(text if len(text) <= size else text[:size] + "…")


def called(name):
    return {"system": "자동", "user": "나"}.get(name) or escape(name)


def brand(name):
    return BRANDS.get().get(name, "other")


def kind(name):
    look = LOOKS.get().get(name)
    if not look:
        return brand(name)
    return "own" if look["color"] else f"own {brand(name)}"


def own_face(name, look):
    """Drawn with SVG: its colours are attributes there, while the content security policy allows no style in the page."""
    inside = (f'<circle cx="11" cy="11" r="11" fill="#fff"/><image href="{look["picture"]}" width="22" height="22"/>' if look["picture"] else
              f'<circle cx="11" cy="11" r="11" fill="{look["color"]}"/><text x="11" y="15" text-anchor="middle" fill="{look["ink"]}">{escape(name[:1].upper())}</text>')
    ring = f'<circle cx="11" cy="11" r="10.25" fill="none" stroke="{look["line"] if look["color"] else "var(--who)"}" stroke-width="1.5"/>'
    return f'<i aria-hidden="true"><svg class="tint" viewBox="0 0 22 22">{inside}{ring}</svg></i>'


def face(name):
    if name in LOOKS.get():
        return own_face(name, LOOKS.get()[name])
    return f'<i aria-hidden="true">{escape(name[:1].upper())}</i>'


def who(name, now=False):
    return f'<span class="who {kind(name)}{" now" if now else ""}"{TURN if now else ""}>{face(name)}{called(name)}</span>'


TURN = ' title="지금 차례"'


def lasted(start, end):
    minutes = max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}분"
    return f"{minutes // 60}시간" if minutes < 48 * 60 else f"{minutes // 1440}일"


def took(start, end):
    minutes = max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 60))
    parts = [(minutes // 1440, "일"), (minutes // 60 % 24, "시간"), (minutes % 60, "분")]
    return (" ".join([f"{n}{unit}" for n, unit in parts if n][:2]) or "1분 미만") + " 소요"


def status(t, now):
    """(text, is it stuck)"""
    if t["state"] == "closed":
        return {"cancelled": "완료 · 그만둠", "not_completed": "완료 · 끝내지 못함"}.get(t["result"], "완료"), False
    if t.get("wanted"):
        return "입력 필요", False
    if t.get("stalled") == "아직 받지 않음":
        return f"진행 중 · ⚠ {lasted(t['handed_at'], now)}째 안 받음", True
    if t.get("stalled") == "다음 확인 시각이 지남":
        return f"진행 중 · ⚠ 확인 예정보다 {lasted(t['next_check'], now)} 지남", True
    if t.get("stalled"):
        return "진행 중 · ⚠ " + t["stalled"], True
    if t["role"] == "reviewer":
        return "검수 대기", False
    return ("진행 중" if t["acked"] else "진행 중 · 받기 전"), False


def people(t):
    holder, pair = t.get("holder"), list(dict.fromkeys([t["requester"], t["worker"]]))
    if holder and holder not in pair:
        pair.append(holder)
    return '<span class="people">' + '<span aria-label="에게 맡김">→</span>'.join(who(n, n == holder) for n in pair) + "</span>"


def steps(t):
    """One marker per turn. Like a messenger's read mark, the marker itself goes from sent to received to done."""
    names = ["담당"]
    if t["review"] or t.get("role") == "reviewer" or t.get("result") in ("accepted", "cancelled"):
        names.append("검수")
    at = len(names) if t["state"] == "closed" else names.index("검수" if t["role"] == "reviewer" else "담당")
    here = ("got", "받음") if t.get("acked") else ("sent", "받기 전")
    marks = [("past", "끝냄") if i < at else here if i == at else ("later", "차례 전") for i in range(len(names))]
    return '<span class="steps">' + "".join(f'<span class="{css}" title="{n}: {said}">{n}</span>' for n, (css, said) in zip(names, marks)) + "</span>"


def job(t, now, link=True):
    text, stuck = status(t, now)
    title = f'<a class="title" href="/{t["id"]}">{escape(t["title"])}</a>' if link else ""
    below = t.get("below", [])
    if below and link:
        text += f" · 하위 {sum(c['state'] == 'closed' for c in below)}/{len(below)} 완료"
    ended = t["state"] == "closed"
    line = f'<p class="next">다음: {short(t["next_action"], 90)}</p>' if not ended and t["next_action"] and (t["holder"], t["next_action"]) != (USER, LOOK) else ""
    if ended and link:
        line = f'<p class="next">{when(t["closed_at"])} · {short(t["summary"])}</p>'
    if not link:  # the record's own page: the result or the situation in full, then what was asked
        start, background = t["created_at"], t["history"][0].get("summary")
        if ended:
            text += f" · {when(t['closed_at'])} · {took(start, t['closed_at'])}"
        else:
            text += f" · {when(start)}부터"
        if not ended and t["next_check"]:
            line += f'<p class="next">다음 확인: {when(t["next_check"])}</p>'
        line = (f'<div class="text">{rich(t["summary"])}</div>' if t["summary"] else "") + line + "<dl>" + "".join(
            f'<dt>{k}</dt><dd class="text">{rich(v)}</dd>' for k, v in (("목적", t["goal"]), ("완료 기준", t["done_when"]), ("배경", background if background != t["summary"] else ""), ("추적", t.get("watch"))) if v) + "</dl>"
    facts = version(*(t.get(k) for k in ("state", "result", "turn", "holder", "acked", "stalled", "wanted", "next_action")))
    return (f'<div class="job{" stuck" if stuck else " ended" if ended and link else " closed" if ended else ""}"{facts}><div class="line">{title}<span class="state{" warn" if stuck else ""}">{escape(text)}</span></div>'
            f'<div class="line">{people(t)}{steps(t)}</div>{line}</div>')


def tree(t, now, css=" root"):
    """Every task is its own card; a line ties a subtask to the card above it."""
    below = "".join(tree(c, now, "") for c in t["below"])
    return f'<div class="node{css}">{job(t, now)}' + (f'<div class="below">{below}</div>' if below else "") + "</div>"


def walk(r):
    """Turn the history into (event, label, who, new holder). Passing a turn on is normal, so only a change of hands is named."""
    out = []
    for e in r["history"]:
        kind, actor, label = e["action"], e["actor"], e["action"]
        if kind == "요청":
            continue  # the card shows who asked whom, when, and with what background
        if kind == "맡음":
            label = "받음"
        elif kind == "끝냄":
            label = {"completed": "결과", "not_completed": "끝내지 못함", "accepted": "검수 완료", "returned": "고쳐 달라고 함", "cancelled": "취소"}[e["outcome"]]
        elif kind == "승계":
            actor = e["from"]
            if e.get("requester_only"):
                label = "검수만 승계"
        out.append((e, label, actor, e["to"] if kind in ("다시 맡김", "승계") and e["to"] != actor else None))
    return out


def flow(r):
    """The history as one thread, one entry per turn: its receipt and the notes left meanwhile are lines inside it."""
    moves, taken, got = walk(r), {}, None  # taken: entry -> the receipt shown inside it; got: receipt of the turn still running
    for i, (e, _, actor, _) in enumerate(moves):
        if e["action"] == "맡음":
            got = i
        elif e["action"] == "끝냄":
            taken[i], got = got, None
        elif e["action"] in ("다시 맡김", "종료 보고로 이어 씀") or (
                e["action"] == "승계" and not e.get("requester_only") and got is not None and e["from"] == moves[got][2]):
            got = None  # that turn never finished, so its receipt stays an entry of its own
    if r["state"] == "open":
        taken[len(moves)] = got
    inside, day, rows, notes = set(taken.values()), None, [], []

    def stamped(value):
        nonlocal day
        text, day = when(value) if value[:10] != day else value[11:16], value[:10]
        return text

    def row(name, head, time, said="", css=""):
        icon = face(name) if name != "system" else "<i>·</i>"
        return f'<div class="turn {kind(name)}{css}">{icon}<span>{head}</span><time>{time}</time><div class="said">{said}</div></div>'

    def extras(e):
        def shown(k):
            v = e[k]
            if k == "source":
                return SOURCE.get(v, v)
            return ", ".join(map(str, v)) if isinstance(v, list) else v

        return "".join(f'<p class="dim">{LABEL[k]}: {rich(shown(k))}</p>'
                       for k in ("check", "accept_if", "evidence", "user_quote", "source", "contact", "next_action") if e.get(k))

    def said_in(e, *keys):  # the card above already shows the current summary
        return "\n".join(dict.fromkeys(e[k] for k in keys if e.get(k) and e[k] != r["summary"]))

    def meanwhile(name):
        out = ""
        for e in notes:
            head = f'{stamped(e["at"])} {called(e["actor"]) + ": " if e["actor"] != name else ""}'
            more = (f'<div class="text">{rich(e["text"])}</div>' if len(e["text"]) > 90 else "") + (
                f'<div class="text">{rich(said_in(e, "summary"))}</div>' if said_in(e, "summary") else "") + extras(e)
            out += f'<details class="got"><summary>{head}{short(e["text"], 90)}</summary>{more}</details>' if more else f'<p class="got">{head}{rich(e["text"])}</p>'
        notes.clear()
        return out

    for i, (e, label, a, b) in enumerate(moves):
        if e["action"] == "기록":
            notes.append(e)
        if i in inside or e["action"] == "기록":
            continue
        head = f"<b>{called(a)}</b> {escape(label)}" + (f" → {called(b)}" if b else "")
        time, said = stamped(e["at"]), ""
        if taken.get(i) is not None:
            start = moves[taken[i]][0]["at"]
            said += f'<p class="got">받음 {stamped(start)} · {took(start, e["at"])}</p>' if start != e["at"] else ""
        if e["action"] != "맡음":
            said += meanwhile(a)
        text = said_in(e, "reason", "summary")
        if text:
            said += f'<div class="text">{rich(text)}</div>' if len(text) <= 300 else f'<details><summary>{short(text)}</summary><div class="text">{rich(text)}</div></details>'
        rows.append([a, head, time, said + extras(e)])
    if r["state"] == "open":
        start = moves[got][0]["at"] if got is not None else None
        said = f"받음 {stamped(start)}" if start else "받음" if r["acked"] else "아직 받지 않음"
        rows.append([r["holder"], f"<b>{called(r['holder'])}</b> 차례 · {lasted(r['handed_at'], r['now'])}째", "지금", f'<p class="got">{said}</p>' + meanwhile(r["holder"]), " now"])
    elif notes:  # left after it was closed
        rows[-1][3] += meanwhile(rows[-1][0])
    rows = [row(*x) for x in rows]
    return "<h2>진행 과정</h2>" + "".join(rows)


def watch(w, link=True):
    r = w["run"]
    if not r["running"]:
        state, bad = escape(f"끝남 · {r['end_reason']}"), False
    else:
        bad = not r["healthy"] or bool(r["last_error"])
        state = ("⚠ 조회 끊김" if not r["healthy"] else "⚠ 조회 오류") if bad else "정상"
    title = f'<a class="title" href="/{w["id"]}"><span class="id">{w["id"]}</span> {escape(w["title"])}</a>' if link else ""
    end = f"{when(r['until'])}까지" if r["running"] else f"{when(r['ended_at'])} 종료"
    lines = ([f"대상: {short(w['target'], 300)}"] if w["target"] != w["title"] else []) + [f"조건: {short(w['condition'])}"]
    if r["last_error"]:
        lines.append("마지막 오류: " + short(r["last_error"]))
    if r["unseen"]:
        lines.append("확인하지 못한 구간: " + ", ".join(f"{when(a)} ~ {when(b)}" for a, b in r["unseen"]))
    facts = version(r["id"], r["running"], r["healthy"], r["last_error"], r["unseen"], w["title"])
    return (f'<div class="job{" stuck" if bad else "" if r["running"] else " ended"}"{facts}><div class="line">{title}<span class="state{" warn" if bad else ""}">{state}</span></div>'
            f'<div class="line"><span class="people">{who(r["owner"])}</span><span class="state">마지막 확인 {when(r["last_success"])} · {end}</span></div>'
            + "".join(f'<p class="next">{t}</p>' for t in lines) + "</div>")


def contact(c):
    state = {"open": "답을 기다림", "answered": "답함", "sent": "알림", "not_delivered": "전달 실패", "withdrawn": "비서가 거둠", "expired": "답 없이 끝남"}[c["status"]]
    if c.get("answered_by", "user") != "user":
        state += f" · {called(c['answered_by'])} 비서가 전함"
    lines = [(TEXT, rich(c["text"]))] + ([(TEXT, "답: " + rich(c["answer"]))] if c["answer"] else []) + ([(TEXT, ("끝난 까닭: " if c["status"] == "expired" else "거둔 이유: ") + rich(c["why"]))] if c.get("why") else [])
    return item(c["id"], c["about"], lines + [(DIM, f"{called(c['by'])} · {when(c['at'])} · {state}")], state)


def memo(m):
    return item(m["id"], m["title"], [(DIM, f"{called(m['owner'])} · {when(m['updated_at'])} · " + escape(" ".join("#" + t for t in m["tags"])))], m["version"])


def section(title, cards, empty=None):
    return f"<h2>{title}{f' {len(cards)}' if cards else ''}</h2>" + ("".join(cards) or f'<p class="dim">{empty}</p>') if cards or empty else ""


def fields(pairs):
    return '<div class="item"><dl>' + "".join(f'<dt>{k}</dt><dd class="text">{v}</dd>' for k, v in pairs if v) + "</dl></div>"


TABS = {"T": ("tasks", "작업", "stalled"), "W": ("watches", "추적", "broken"), "M": ("memos", "메모", None)}


def framed(title, o, body, tab=None, status=200):
    """The tab bar, the list and one record. The server fills only one of the two; the script shows them together."""
    live = {"T": o["stalled"] + o["moving"], "W": sum(w["run"]["running"] for w in o["watches"]), "M": len(o["memos"])}

    def one(key, name, label, alert):
        n = o[alert] if alert else 0
        mark = (f' <span class="n">{live[key]}</span>' if live[key] else "") + (f' <span class="warn">⚠ {n}</span>' if n else "")
        return f'<a href="/records#{name}"{' aria-current="page"' if key == tab else ""}>{label}{mark}</a>'

    if tab:
        body = f'<a class="back" href="/records#{TABS[tab][0]}"><span class="up">‹ {TABS[tab][1]}</span><span class="close">✕ 닫기</span></a>{body}'
    parts = f'<section id="list">{"" if tab else body}</section><section id="detail">{body if tab else ""}</section>'
    bar = f'<header><p class="dim"><a href="/">‹ 갈피</a> · <b>전체 기록</b> <span class="asof">{when(o["now"])} 기준</span></p><nav>{"".join(one(k, *v) for k, v in TABS.items())}</nav></header>'
    return page(title, f"{bar}<main>{parts}</main>", status, script=True, mark=" data-open" if tab else "")


def past(title, cards):
    return f'<details class="past-list"><summary>{title} {len(cards)}</summary>{"".join(cards)}</details>' if cards else ""


def overview(o):
    """All three tabs in one page, so changing tabs needs no request."""
    warn = ' class="warn"' if o["stalled"] else ""
    live = sorted((w for w in o["watches"] if w["run"]["running"]), key=lambda w: w["run"]["healthy"])
    tabs = {
        "tasks": f'<p class="count">끝나지 않은 작업 <b>{o["stalled"] + o["moving"]}</b> · <span{warn}>소식이 늦음 <b>{o["stalled"]}</b></span> · 오늘 완료 <b>{o["closed_today"]}</b></p>'
                 + ("".join(tree(t, o["now"]) for t in o["groups"]) or '<p class="dim">진행 중인 작업이 없습니다.</p>')
                 + past("완료한 작업", [job(t, o["now"]) for t in o["closed"]]),
        "watches": ("".join(map(watch, live)) or '<p class="dim">진행 중인 추적이 없습니다.</p>')
                   + past("끝난 추적", [watch(w) for w in o["watches"] if not w["run"]["running"]]),
        "memos": ("".join(map(memo, o["memos"])) or '<p class="dim">메모가 없습니다.</p>')
                 + past("비서가 이미 묻거나 알린 내용", [contact(c) for c in o["contacts"]]),
    }
    return framed("비서 협업 기록", o, "".join(f'<section class="tab" id="{k}">{v}</section>' for k, v in tabs.items()))


def detail(ref, r, o):
    body, kind = "", ref[0]
    if kind == "T":
        body += "".join(f'<p class="dim">상위 작업: <a href="/{t["id"]}">{escape(t["title"])}</a></p>' for t in r["above"][:1])
        body += f'<h1>{escape(r["title"])}</h1>' + job(r, r["now"], link=False)
        if r["below"]:
            body += '<h2>하위 작업</h2>' + "".join(job(t, r["now"]) for t in r["below"])
        body += flow(r)
        return framed(ref, o, body, "T")
    if kind == "M":
        body += f"<h1>{escape(r['title'])}</h1>" + memo(r) + fields([("본문", rich(r["body"]))])
    elif kind == "W":
        body += f"<h1><span class='id'>{ref}</span> {escape(r['title'])}</h1>" + watch(r, link=False) + fields([("요청한 비서", called(r["requester"])), ("열린 작업", rich(", ".join(r["open_tasks"])))])
    else:
        body += f"<h1>{escape(r['about'])}</h1>" + contact(r) + fields([("관련 기록", rich(r["ref"] or ""))])
    log = []
    for e in reversed(r["history"]):
        rows = []
        for key, value in e.items():
            if key in ("at", "actor", "action") or (e["action"] == "승계" and key in HIDDEN_DETAIL):
                continue
            value = RESULT.get(value, value) if key == "outcome" else SOURCE.get(value, value) if key == "source" else value
            if key in ("next_check", "until"):
                rows.append((LABEL[key], when(value)))
            else:
                rows.append((LABEL.get(key, escape(key)), rich("\n".join(map(str, value)) if isinstance(value, list) else value)))
        log.append(f'<div class="item"><p><b>{escape(e["action"])}</b> <span class="dim">{called(e["actor"])} · {when(e["at"])}</span></p><dl>'
                   + "".join(f'<dt>{k}</dt><dd class="text">{v}</dd>' for k, v in rows) + "</dl></div>")
    return framed(ref, o, body + section("이력", log), "W" if kind == "W" else "M")


def login_page(message="", status=200):
    return page("로그인", f'<main><h1>갈피</h1><p class="warn">{message}</p><form method="post" action="/login">'
                '<input type="password" name="password" aria-label="비밀번호" placeholder="비밀번호" autocomplete="current-password" autofocus required>'
                "<button>로그인</button></form></main>", status)


class Web:
    """Until a password is set, nobody can log in. Changing it ends every session."""

    def __init__(self, store, password_file, clock=time.time, chats=None, wrote=lambda: None, brands=None, looks=None, version=None):
        self.chat_deltas = ChatDeltas()
        self.store, self.file, self.clock, self.failed = store, password_file, clock, []
        self.brands = brands  # the file read_brands reads, each time: a change needs no restart
        self.looks = looks  # looks.py: what the owner set on the screen
        self.version = version if version is not None else VersionRegistry.from_launch(environ={}, clock=clock)
        self.chats, self.wrote = chats, wrote
        self.changes, self.patience = store.changes if store else Changes(), WAIT  # without records nothing is ever written
        self.turns = Turns()  # of what READS names
        self.list_now = Kept()  # the list, for more than one screen or question at once
        self.app = Starlette(routes=[
            Route("/", self.app_page), Route("/records", self.home), Route("/api/upload/{ref}", self.upload, methods=["POST"]),
            Route("/api/thumb/{ref}", self.thumbnail, methods=["POST"]), Route("/api/wait", self.wait),
            # the review forms' own files (review_uploads.py); a conversation's files come in above
            Route("/api/review-upload", self.review_upload, methods=["POST"]),
            Route("/api/review-thumb/{batch}/{slot:int}", self.review_thumbnail, methods=["POST"]),
            Route("/api/{what:path}", self.api, methods=["GET", "POST"]),
            Route("/files/{ref}", self.original), Route("/files/{ref}/preview", self.picture), Route("/files/{ref}/thumb", self.small), Route("/login", self.login, methods=["GET", "POST"]),
            *(Route(path, self.kept) for path in KEPT),
            Route("/look/{ident}", self.look),  # the owner's pictures: not among the kept files, which anyone may fetch
            *(Route(f"/{name}", lambda r, name=name: RedirectResponse(f"/records#{name}", 303, HEADERS)) for name in ("watches", "memos")), Route("/{ref}", self.record),
        ])

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)

    def _secret(self):
        if not self.file.exists():
            return None
        if self.file.stat().st_mode & 0o077:
            raise RuntimeError("web-password file must be mode 0600")
        return self.file.read_text().strip()

    def _sign(self, secret, expires):
        return hmac.new(secret.encode(), f"session:{expires}".encode(), "sha256").hexdigest()

    def _logged_in(self, request):
        secret, (expires, _, mark) = self._secret(), request.cookies.get(COOKIE, "").partition(".")
        return bool(secret and re.fullmatch(r"\d{1,12}", expires) and int(expires) > self.clock()
                    and hmac.compare_digest(mark.encode(), self._sign(secret, expires).encode()))

    async def login(self, request: Request):
        if request.method == "GET":
            return RedirectResponse("/", 303, HEADERS) if self._logged_in(request) else login_page()
        now = self.clock()
        self.failed = [t for t in self.failed if t > now - TRY_WINDOW]
        if len(self.failed) >= TRIES:
            return login_page("시도가 많아 잠시 막았습니다. 10분 뒤에 다시 해 주세요.", 429)
        self.failed.append(now)  # counted before the slow check so parallel guesses are limited too
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 4096:
                return login_page("비밀번호가 맞지 않습니다.", 401)
        given, secret = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0], self._secret()
        good = secret and hmac.compare_digest(await run_in_threadpool(hash_password, given, secret.split(":")[0]), secret)
        if not good:
            return login_page("비밀번호가 맞지 않습니다.", 401)
        self.failed.clear()
        expires = str(int(now) + SESSION)
        response = RedirectResponse("/", 303, HEADERS)
        response.set_cookie(COOKIE, f"{expires}.{self._sign(secret, expires)}", max_age=SESSION, path="/",
                            secure=True, httponly=True, samesite="lax")
        return response

    async def kept(self, request: Request):
        path = request.url.path
        content, kind, query = KEPT[path]
        headers = HEADERS | OWN_HEADERS.get(path, {})
        if request.scope["query_string"] == query:
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        # Otherwise an old page may still need this file. Never pin today's bytes to yesterday's URL.
        plain, packed = PACKED_ONCE.get(path, (None, None))
        if content is plain:
            headers["Vary"] = "Accept-Encoding"
            if accepts_gzip(request.headers.get("accept-encoding", "")):
                content, headers["Content-Encoding"] = packed, "gzip"
        return Response(content, media_type=kind, headers=headers)

    async def look(self, request: Request):
        """One picture the owner set, for the owner's session alone. A browser may hold it, but asks again before every use."""
        if not self._logged_in(request):
            return Response("", 401, HEADERS, "text/plain")
        ident = request.path_params["ident"]
        data = await run_in_threadpool(self.looks.image, ident) if self.looks else None
        if data is None:
            return Response("없는 그림입니다.", 404, HEADERS, "text/plain")
        headers = HEADERS | {"Cache-Control": "private, no-cache", "Vary": "Cookie", "ETag": f'"{ident}"', "Cross-Origin-Resource-Policy": "same-origin"}
        if request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
        return Response(data, headers=headers, media_type="image/png")

    async def app_page(self, request: Request):
        return HTMLResponse(UI, headers=PAGE) if self._logged_in(request) else RedirectResponse("/login", 303, HEADERS)

    @staticmethod
    def _from_here(request, kind):
        """A write has to say it comes from this very page, with a kind of content another site cannot send unasked."""
        origin = urlsplit(request.headers.get("origin", ""))
        return bool(origin.netloc) and origin.netloc == request.headers.get("host") and request.headers.get("content-type", "").split(";")[0] == kind

    async def upload(self, request: Request):
        """One file as the whole body, written to disk as it comes. Room is taken for it before any of it is read."""
        def say(value, status=200):
            return JSONResponse(value, status, HEADERS)

        if not self._logged_in(request):
            return say({"message": "다시 로그인해 주세요."}, 401)
        if not self._from_here(request, "application/octet-stream"):
            return say({"message": "이 화면에서 보낸 요청이 아닙니다."}, 403)
        size = request.headers.get("content-length", "")
        if not re.fullmatch(r"\d{1,12}", size):
            return say({"message": "파일 크기를 알 수 없어 받지 않았습니다."}, 411)
        name, c = unquote(request.headers.get("x-file-name", ""), errors="replace"), self.chats
        try:
            held = await run_in_threadpool(c.reserve, request.path_params["ref"], name, int(size))
        except Refused as e:
            return say({"message": str(e)}, 409)
        done = False
        try:
            got = 0
            with open(os.open(c.part_path(held["stored"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as part:
                async for chunk in request.stream():
                    got += len(chunk)
                    if got > held["size"]:
                        raise Refused("알린 크기보다 큰 파일입니다.")
                    part.write(chunk)
            out = await run_in_threadpool(c.stage, held)
            done = True
            return say(out)
        except Refused as e:
            return say({"message": str(e)}, 409)
        except ClientDisconnect:
            return say({"message": "파일을 끝까지 받지 못했습니다."}, 400)
        except OSError:
            return say({"message": "파일을 저장하지 못했습니다. 잠시 뒤 다시 올려 주세요."}, 507)
        finally:
            if not done:
                c.release(held)  # not awaited: it has to happen when the request is cut off too

    async def thumbnail(self, request: Request):
        """The small picture the screen made of a picture it just uploaded."""
        def say(value, status=200):
            return JSONResponse(value, status, HEADERS)

        if not self._logged_in(request):
            return say({"message": "다시 로그인해 주세요."}, 401)
        if not self._from_here(request, "image/jpeg"):
            return say({"message": "이 화면에서 보낸 요청이 아닙니다."}, 403)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > THUMB:
                return say({"message": "작은 그림이 너무 큽니다."}, 413)
        try:
            await run_in_threadpool(self.chats.set_thumbnail, request.path_params["ref"], body)
        except Refused as e:
            return say({"message": str(e)}, 409)
        except OSError:
            return say({"message": "작은 그림을 저장하지 못했습니다."}, 507)
        return say({"ok": True})

    async def review_upload(self, request: Request):
        """One file of a review's submission as the whole body. It waits apart from every conversation's files until the button's request is saved."""
        def say(value, status=200):
            return JSONResponse(value, status, HEADERS)

        if not self._logged_in(request):
            return say({"message": "다시 로그인해 주세요."}, 401)
        if not self._from_here(request, "application/octet-stream"):
            return say({"message": "이 화면에서 보낸 요청이 아닙니다."}, 403)
        size = request.headers.get("content-length", "")
        if not re.fullmatch(r"\d{1,12}", size):
            return say({"message": "파일 크기를 알 수 없어 받지 않았습니다."}, 411)
        name, drafts = unquote(request.headers.get("x-file-name", ""), errors="replace"), ReviewUploads(self.chats)
        try:
            review = json.loads(unquote(request.headers.get("x-review-draft", "")))
            held = await run_in_threadpool(drafts.reserve, review, name, int(size))
        except Refused as e:
            return say({"message": str(e)}, 409)
        except (ValueError, TypeError):
            return say({"message": "첨부할 검수 대상을 확인해 주세요."}, 400)
        except OSError:
            return say({"message": "파일을 저장하지 못했습니다. 잠시 뒤 다시 올려 주세요."}, 507)
        done = False
        try:
            got = 0
            with open(os.open(drafts.part_path(held), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as part:
                async for chunk in request.stream():
                    got += len(chunk)
                    if got > held["size"]:
                        raise Refused("알린 크기보다 큰 파일입니다.")
                    part.write(chunk)
            out = await run_in_threadpool(drafts.stage, held)
            done = True
            return say(out)
        except Refused as e:
            return say({"message": str(e)}, 409)
        except ClientDisconnect:
            return say({"message": "파일을 끝까지 받지 못했습니다."}, 400)
        except OSError:
            return say({"message": "파일을 저장하지 못했습니다. 잠시 뒤 다시 올려 주세요."}, 507)
        finally:
            if not done:
                drafts.release(held)  # not awaited: it has to happen when the request is cut off too

    async def review_thumbnail(self, request: Request):
        """The small picture the screen made of a picture it just uploaded for a review."""
        def say(value, status=200):
            return JSONResponse(value, status, HEADERS)

        if not self._logged_in(request):
            return say({"message": "다시 로그인해 주세요."}, 401)
        if not self._from_here(request, "image/jpeg"):
            return say({"message": "이 화면에서 보낸 요청이 아닙니다."}, 403)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > THUMB:
                return say({"message": "작은 그림이 너무 큽니다."}, 413)
        try:
            await run_in_threadpool(ReviewUploads(self.chats).set_thumbnail, request.path_params["batch"], request.path_params["slot"], body)
        except Refused as e:
            return say({"message": str(e)}, 409)
        except OSError:
            return say({"message": "작은 그림을 저장하지 못했습니다."}, 507)
        return say({"ok": True})

    async def original(self, request: Request, drawn=""):
        """An original, for the owner's session only. Saved as a download; a picture of the safe kinds can also be drawn, whole or small."""
        if not self._logged_in(request):
            return RedirectResponse("/login", 303, HEADERS)
        opened = None
        try:
            f = await run_in_threadpool(self.chats.original, request.path_params["ref"])
            if drawn and (f["kind"] != "image" or f["mime"] not in images.DRAWN or drawn == "thumb" and not f["thumb"]):
                raise Refused("미리 볼 수 없는 파일입니다.")
            if drawn == "thumb" and f["source"] == "assistant":
                drawn = "preview"  # only bounded stills were marked as their own thumbnail
            tag = f'"{f["sha256"]}{f"-{drawn[0]}" if drawn else ""}"'
            headers = HEADERS | ORIGINAL | {"ETag": tag, "Content-Disposition": disposition("inline" if drawn else "attachment", f["name"])}
            if request.headers.get("if-none-match") == tag:
                return Response(status_code=304, headers=headers)
            if request.method == "HEAD":  # the screen asking whether what it holds may still be shown
                return Response(headers=headers)
            if drawn == "thumb":
                data = await run_in_threadpool(self.chats.read_thumbnail, f["stored"])
            elif drawn:  # drawn only while it is still the very bytes that were looked at when it came in
                data = await run_in_threadpool(self.chats.read_original, f["stored"])
                if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
                    raise Refused("원본이 올릴 때와 다릅니다.")
            elif f["source"] == "assistant":  # stream-verify on the opened handle without buffering up to 20 MiB
                opened = await run_in_threadpool(self.chats.open_verified_original, f["stored"], f["size"], f["sha256"])
            else:
                opened = await run_in_threadpool(self.chats.open_original, f["stored"])
            await run_in_threadpool(self.chats.original, request.path_params["ref"])  # asked again with the bytes in hand: deleted meanwhile, nothing goes
        except (Refused, OSError):
            if opened:
                opened.close()
            return Response("없는 파일입니다.", 404, HEADERS, "text/plain")
        if drawn:
            return Response(data, headers=headers, media_type="image/jpeg" if drawn == "thumb" else f["mime"])
        headers["Content-Length"] = str(os.fstat(opened.fileno()).st_size)
        return StreamingResponse(pieces(opened), headers=headers, media_type="application/octet-stream")

    async def picture(self, request: Request):
        return await self.original(request, "preview")

    async def small(self, request: Request):
        return await self.original(request, "thumb")

    async def wait(self, request: Request):
        """Held until something is written, or for a while. It answers with the number of the version alone: nothing is read, marked or received."""
        def say(value, status=200, more=()):
            return JSONResponse(value, status, HEADERS | dict(more))

        async def gone():
            while (await request.receive())["type"] != "http.disconnect":
                pass

        away = {"message": "다시 로그인해 주세요."}
        if not self._logged_in(request):
            return say(away, 401)
        try:
            version = await self.changes.wait(request.query_params.get("v", ""), self.patience, gone)
        except Busy:
            return say({"message": "지금은 새 소식을 기다리게 할 수 없습니다."}, 503, {"Retry-After": "10"})
        if not self._logged_in(request):  # the session ran out or the password was changed while it waited
            return say(away, 401)
        return say({"v": version})

    async def api(self, request: Request):
        """What the 갈피 screens read and write. A write needs the session, JSON and this very page as its origin."""
        def say(value, status=200):
            return JSONResponse(value, status, HEADERS)

        if not self._logged_in(request):
            return say({"message": "다시 로그인해 주세요."}, 401)
        what, data = request.path_params["what"].split("/"), {}
        if request.method == "POST":
            origin = urlsplit(request.headers.get("origin", ""))
            if not origin.netloc or origin.netloc != request.headers.get("host") or request.headers.get("content-type", "").split(";")[0] != "application/json":
                return say({"message": "이 화면에서 보낸 요청이 아닙니다."}, 403)
            body = b""
            async for chunk in request.stream():
                body += chunk
                if len(body) > 100_000:
                    return say({"message": "내용이 너무 깁니다."}, 413)
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return say({"message": "내용을 읽을 수 없습니다."}, 400)
        c, text = self.chats, lambda key: str(data.get(key) or "")
        hiding, registered = (c.hiding, c.registered) if c else (lambda: (set(), {}), lambda who: None)
        given = lambda key: text(key) if data.get(key) is not None else None  # a page from before does not know of it
        if "naming" in data and (type(data["naming"]) is not int or data["naming"] != 1):
            return say({"message": "대화 이름 버전을 확인하세요."}, 400)
        moved = []
        calls = {
            ("GET", "state", 1): lambda: (again[1] if again else self._list_of_all(mark)) | {"brands": {
                name: {"kind": product} for name, product in read_brands(self.brands).items()},
                "looks": self.looks.shown() if self.looks else {},
                "look_proposals": sum(p["ready"] for p in self.looks.waiting(*hiding(), registered)) if self.looks else 0,
                "look_check": c.looks_held() if self.looks and c else None,
                "succession_counts": self.store.succession_counts() if self.store else {}},
            ("GET", "succession", 2): lambda: self.store.succession_preview(what[1]),
            ("POST", "succession", 1): lambda: self._succeed(data),
            ("GET", "looks", 1): lambda: {"looks": self.looks.settings(), "proposals": self.looks.waiting(*hiding(), registered)},
            ("GET", "version", 1): lambda: self.version.current_payload(),
            ("POST", "looks", 1): lambda: (self.looks.reset(text("who")) if data.get("reset") is True else
                                           self.looks.save(text("who"), text("registration"), data)) or {},
            ("POST", "apply_looks", 2): lambda: c.holding_sharing(lambda away, turned: self.looks.apply(self._numbered(what[1]), away, turned, registered)) or {},
            ("GET", "look_check", 1): lambda: c.look_check(self.looks),
            ("POST", "look_check", 1): lambda: c.check_looks(self.looks, text("basis"), data.get("hidden")),
            ("POST", "dismiss_looks", 2): lambda: self.looks.dismiss(self._numbered(what[1])) or {},
            ("GET", "chats", 2): lambda: c.show(what[1], int(request.query_params.get("since") or 0)),
            ("GET", "completion", 2): lambda: c.completion_preview(what[1]),
            ("GET", "refs", 2): lambda: c.reference_titles(what[1], self._reference_ids(request.query_params)),
            ("GET", "look_back", 2): lambda: look_back.lookup(self.store, what[1], cursor=request.query_params.get('cursor')),
            ("GET", "tasks", 2): lambda: c.task(what[1]),
            ("POST", "say", 2): lambda: c.say(what[1], text("text"), text("task"), data.get("reply_to"), data.get("files"), naming=data.get("naming"), cards=data.get("cards"), once=data.get("once")),
            ("GET", "sent", 2): lambda: c.sent(what[1]),
            ("POST", "unstage", 2): lambda: c.unstage(what[1]),
            ("POST", "delete", 2): lambda: c.delete(what[1]),
            ("POST", "share", 2): lambda: c.share(what[1], text("who"), self._sure(data["on"])),
            ("POST", "seen", 2): lambda: c.seen(what[1], data["upto"], moved.append),
            ("POST", "hide", 2): lambda: c.hide(what[1], self._sure(data.get("hidden"))),
            ("POST", "pin", 2): lambda: c.pin(what[1], self._sure(data.get("pinned"))),
            ("POST", "manage_assistant", 2): lambda: c.manage_assistant(what[1], text("seen"), text("action")),
            ("POST", "chats", 1): lambda: c.start(text("who"), text("text"), data.get("message"), text("title"), text("parent"), text("project"), text("once"), data.get("naming")),
            ("POST", "projects", 1): lambda: c.project(text("who"), text("name"), text("parent"), guide=given("guide")),
            ("POST", "projects", 2): lambda: c.project("", text("name"), text("parent"), what[1], self._yes(data.get("gone")), given("guide"), given("guide_was")),
            ("POST", "chats", 2): lambda: c.change("user", what[1], text("title"), data.get("archived"), data.get("anyway") is True, data.get("put_away"),
                                                       self._list(data.get("unanswered")), data.get("seen")),
            ("POST", "completion", 2): lambda: self._completion(what[1], data),
            ("POST", "purpose", 2): lambda: c.set_purpose(what[1], data["text"], self._whole(data["seen"])),
            ("POST", "order", 2): lambda: c.reorder(what[1], text("parent"), text("seen"), text("action")),
            ("POST", "move", 2): lambda: c.move(what[1], text("to"), text("from"), self._whole(data["seen"])),
            ("POST", "place", 2): lambda: c.shift(what[1], text("to"), text("from"), self._whole(data["turn"]), self._whole(data["seen"])),
            ("POST", "track", 2): lambda: c.track(what[1], self._whole(data["turn"]), self._sure(data["tracking"])),
            ("POST", "unmove", 2): lambda: c.move_back(what[1], self._whole(data["seen"])),
            ("POST", "answer", 2): lambda: c.answer(what[1], text("text"), data.get("effect"), data.get("seen")) if data.get("card") is True else self._old_page(),
            ("POST", "ask", 2): lambda: c.ask(what[1], text("text")),
            ("POST", "decide", 2): lambda: c.decide(what[1], text("choice"), data.get("seen"), data.get("despite") or (), data.get("effect")),
            ("POST", "give", 1): lambda: c.give(text("who"), text("text"), text("title")),
            ("POST", "take", 2): lambda: c.give_message(what[1], text("title"), naming=data.get("naming")),
            ("POST", "dismiss", 2): lambda: c.dismiss(what[1]),
            ("POST", "flag", 2): lambda: c.flag(what[1]),
            ("POST", "talk", 2): lambda: c.say_on_task(what[1], text("text"), naming=data.get("naming"), cards=self._list(data["cards"]) if data.get("cards") is not None else None),
            ("POST", "adopt", 1): lambda: c.adopt(data["tasks"]),
            ("POST", "supersede", 2): lambda: c.supersede(what[1], self._whole(data["turn"]), text("to"), self._whole(data["target_turn"])),
            ("POST", "standing", 1): lambda: c.standing_create("user", text("chat"), text("title"), text("role"), user_direct=True),
            ("POST", "standing", 2): lambda: c.standing_end("user", what[1], text("reason"), user_direct=True),
            ("POST", "tasks", 2): lambda: c.act(what[1], data["turn"], text("action"), text("text"), text("to"),
                                                    self._list(data["despite"]) if data.get("despite") is not None else None,
                                                    text("scope"), text("basis"), data.get("seen"), data.get("consent"), text("card"),
                                                    text("term"), data.get("reverts"), text("title")),
            ("POST", "review-submit", 2): lambda: ReviewUploads(c).submit(what[1], text("action"), data.get("turn"), text("text"), text("card"),
                                                                          data.get("batch"), data.get("files")),
            ("POST", "review-discard", 2): lambda: ReviewUploads(c).discard(what[1]),
        }
        call = calls.get((request.method, what[0], len(what)))
        if not call and request.method == "GET" and what == ["version", "history"]:
            call = lambda: self._version_history(request.query_params)
        if not call or what[0] in LOOK_WRITES and not (self.looks and c) or what[0] == "succession" and not self.store:
            return say({"message": "없는 주소입니다."}, 404)
        mark = again = None
        try:
            latency.route(f"api_{request.method}_{what[0]}")  # both are words of the table above, which the call was found in
            if request.method == "GET" and what[0] == "look_back":
                started = False
                async def history_read():
                    nonlocal started
                    async with self.turns.turn(READS['look_back']):
                        if not self._logged_in(request):
                            return None
                        version = self.changes.version()
                        started = True
                        return version, await run_in_threadpool(latency.queued(call))
                reading = asyncio.create_task(history_read())
                try:
                    result = await asyncio.shield(reading)
                except asyncio.CancelledError:
                    if not started:
                        reading.cancel()
                    reading.add_done_callback(lambda done: None if done.cancelled() else done.exception())
                    raise
                if result is None:
                    return say({"message": "다시 로그인해 주세요."}, 401)
                mark, out = result
            elif request.method == "GET" and what[0] in READS:
                again = what[0] == "state" and self._still()
                rank = 3 if what[0] == "chats" and request.headers.get("X-Background") == "1" else READS[what[0]]
                async with nullcontext() if again else self.turns.turn(rank):
                    if not self._logged_in(request):  # the session ran out, or the password was changed, while it waited
                        return say({"message": "다시 로그인해 주세요."}, 401)
                    # taken before reading: what is written meanwhile may be in the answer, and is then asked for once more, never missed
                    mark = again[0] if again else self.changes.version()
                    out = await run_in_threadpool(latency.queued(call))
            else:
                out = await run_in_threadpool(latency.queued(call))
        except Crowded:
            return JSONResponse({"message": "지금은 불러오는 일이 밀려 있습니다. 잠시 뒤 다시 불러옵니다."}, 503, HEADERS | {"Retry-After": "5"})
        except Refused as e:
            return say({"message": str(e)} | ({"left": e.left} if e.left else {}), 409 if request.method == "POST" else 404)
        except VersionMetadataError as e:
            if e.code == "invalid_query_timestamp":
                return say({"message": "시각 형식이 올바르지 않습니다. 예: 2026-12-26 20:05:12 또는 ISO-8601(시간대 포함)"}, 400)
            return say({"message": "내용이 올바르지 않습니다."}, 400)
        except (KeyError, ValueError, TypeError):
            return say({"message": "내용이 올바르지 않습니다."}, 400)
        if request.method == "POST":
            if what[0] in LOOK_WRITES:  # kept in a file of its own
                self.changes.bump()
            self.wrote()  # wake the assistants' signals now, not at the next tick
            with latency.stage("encode"):
                response = say(out)
            if moved:
                response.headers["X-Moved"] = moved[0]
            return response
        # A tab already open during an upgrade only knows the legacy terminal
        # "stopped" badge. An unknown status prevents it rendering the entire chat.
        if what[0] == "chats" and out.get("steps") and request.headers.get("X-Step-Homes") != "1":
            for step in out["steps"]["steps"]:
                if step["status"] == "dropped":
                    step["status"] = "stopped"
        with latency.stage("encode"):
            response = answered(request, out, self.chat_deltas if what[0] == "chats" else None)
        if mark:
            response.headers["X-Mark"] = mark
        return response

    def _still(self):
        """The kept list with the version it was read at, if it is what would be read now."""
        return self.list_now.get(self.changes.version(), self.store.members(), int(self.store.clock()))

    def _list_of_all(self, mark):
        """On a thread, with the turn to read. Whoever waited behind the one that read takes what that one made."""
        again = self._still()
        if again and again[0] == mark:
            return again[1]
        members, out = self.store.members(), self.chats.state()
        signals = self.chats.view_signals([int(row["id"][2:]) for row in out["chats"] if not row["archived"]])
        for row in out["chats"]:
            if row["id"] in signals:
                row["cache_revision"] = signals[row["id"]]
        self.list_now.put(mark, members, getattr(out, "holds", 0), out)
        return out

    @staticmethod
    def _reference_ids(params):
        value = params.get("ids", "")
        return value.split(",") if len(value) <= 479 else []

    @staticmethod
    def _numbered(part):
        if not re.fullmatch(r"\d{1,12}", part):
            raise ValueError
        return int(part)

    @staticmethod
    def _whole(value):
        if type(value) is not int:
            raise ValueError
        return value

    def _completion(self, ref, data):
        completed = self._sure(data.get("completed"))
        version = self._whole(data.get("version"))
        witness = data.get("witness")
        if completed and (not isinstance(witness, dict) or set(witness) != {"events", "messages", "registered"}
                          or type(witness["registered"]) is not bool
                          or any(type(witness[k]) is not int or witness[k] < 0 for k in ("events", "messages"))):
            raise ValueError("completion requires a preview")
        if not completed and witness is not None:
            raise ValueError("resume does not take a preview")
        return self.chats.set_completion(USER, ref, completed, version, witness)

    def _succeed(self, data):
        allowed = {"retired", "successor", "basis", "once"}
        if set(data) != allowed or not all(isinstance(data[k], str) for k in allowed):
            raise ValueError("invalid succession request")
        return self.store.succeed(
            USER,
            data["retired"],
            data["successor"],
            basis=data["basis"],
            once=data["once"],
            source="web_ui",
        )

    def _version_history(self, params):
        raw_limit = params.get("limit")
        limit = None
        if raw_limit not in (None, ""):
            if not re.fullmatch(r"\d{1,4}", raw_limit):
                raise ValueError("invalid limit")
            limit = int(raw_limit)
        raw_offset = params.get("offset")
        offset = 0
        if raw_offset not in (None, ""):
            if not re.fullmatch(r"\d{1,7}", raw_offset):
                raise ValueError("invalid offset")
            offset = int(raw_offset)
        return self.version.history_payload(at=params.get("at"), limit=limit, offset=offset)

    @staticmethod
    def _sure(value):
        if type(value) is not bool:
            raise ValueError
        return value

    @staticmethod
    def _yes(value):
        if value not in (None, True, False) or type(value) is int:
            raise ValueError
        return value

    def _list(self, value):
        if value is not None and not isinstance(value, list):
            raise TypeError
        return value or ()

    def _old_page(self):
        """A page opened before answers had a card of their own takes any message for one."""
        raise Refused("갈피 화면이 바뀌었습니다. 새로고침한 뒤 질문 카드에서 답해 주세요. 쓴 글은 먼저 복사해 두세요.")

    def _wanted(self, r):
        """Mark the tasks that wait for the user's choice or answer, so this page names their state as the app does."""
        now = self.chats.state() if self.chats else {"mine": [], "moving": []}
        mine = now["mine"]
        ids = {t["id"] for t in now["moving"] if "review_talk" not in t and (t["talking"] or t["asked_back"])} | {i["task"]["id"] for i in mine if i["kind"] == "decision"} | {i["question"]["ref"] for i in mine if i["kind"] == "question"}

        def mark(t):
            t["wanted"] = t["state"] == "open" and t["id"] in ids
            for below in t.get("below", []):
                mark(below)

        for t in r["groups"] + r["closed"] if "groups" in r else [r] if "below" in r else []:
            mark(t)
        return r

    def _dress(self):
        """What the record page being drawn shows each assistant as."""
        BRANDS.set(read_brands(self.brands))
        LOOKS.set(self.looks.shown() if self.looks else {})

    async def home(self, request: Request):
        if not self._logged_in(request):
            return RedirectResponse("/login", 303, HEADERS)
        self._dress()
        return overview(self._wanted(self.store.overview()))

    async def record(self, request: Request):
        if not self._logged_in(request):
            return RedirectResponse("/login", 303, HEADERS)
        ref = request.path_params["ref"].upper()
        self._dress()
        try:
            return detail(ref, self._wanted(self.store.get(ref)), self.store.overview())
        except Refused:
            return framed("없음", self.store.overview(), "<h1>없는 기록입니다</h1>", ref[0] if ref[0] in TABS else "M", 404)
