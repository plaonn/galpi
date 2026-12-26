"""OAuth sign-in for assistants whose app cannot hold a plain token, next to the tokens in admin.py.

갈피 issues its own opaque tokens, good only for its own /mcp. Three questions are kept apart:
- Is this the owner? The Google sign-in proxy on this host answers, for the browser's cookie, and the address must be the one configured.
- Which app is this? One dynamic registration (RFC 7591) is one app. Its callback must be one in APPS, and that alone
  says whether it is ChatGPT or Claude: codes only ever go there, while the name an app gives itself proves nothing.
- Which assistant may it be? The owner picks on the consent page, only among the names in oauth.json that have no plain token.
An app that cannot register itself (Mobile) gets a public ID from the owner instead, under "preissued" in oauth.json. That entry
also fixes the one assistant it may be, which no other app may then be. That assistant may keep its plain token meanwhile.
Nothing the app says about itself decides the last one. Off unless DATA/oauth.json exists.
"""

from datetime import datetime, timezone
from html import escape
import os
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
from mcp.server.auth.provider import AuthorizationCode, AuthorizeError, RefreshToken, RegistrationError, TokenError
from mcp.server.auth.routes import create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from grants import ACCESS, CLIENT_ID, PREISSUED, Denied, Grants, digest, load_settings as load
from settings import CLIENT, LOGIN_COOKIE, ORIGINS
from web import HEADERS, page, stamp_day

SCOPE = "assistant"
PATH_PATTERNS = {  # each vendor's documented callback: the origin, and a pattern for all that follows it
    "ChatGPT": r"/(connector_platform_oauth_redirect|connector/oauth/[\w-]{1,150})",
    "Claude": r"/api/mcp/auth_callback",
}
UNKNOWN = ("알 수 없는", "")  # a registration kept from a version that knew other callbacks
CHALLENGE = re.compile(r"[\w-]{43}", re.ASCII)
APPS = {name: (ORIGINS[name], path) for name, path in PATH_PATTERNS.items() if name in ORIGINS}
WAIT, MOST = 300, 256  # seconds to approve or to redeem a code, and how many may be waiting
PATHS = ("/authorize", "/token", "/register", "/revoke", "/connect", "/connections")
DIAG_ENV = "GALPI_MOBILE_DIAG_UNTIL"  # optional UTC ISO-8601 expiry (YYYY-MM-DDTHH:MM:SSZ); off when absent/expired/>30m
DIAG_MAX_WINDOW = 1800  # hard cap: 30 minutes


def _parse_diag_until(raw, now):
    if not raw or not isinstance(raw, str):
        return None
    try:
        until = datetime.strptime(raw.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    return until if 0 < until - now <= DIAG_MAX_WINDOW else None


def _media_class(content_type):
    if not content_type:
        return "empty"
    kind = content_type.split(";", 1)[0].strip().lower()
    return {
        "application/x-www-form-urlencoded": "urlencoded",
        "multipart/form-data": "multipart",
        "application/json": "json",
        "text/plain": "text",
    }.get(kind, "other")


def _origin_class(origin, base):
    if origin is None or origin == "":
        return "missing"
    if origin == "null":
        return "null"
    return "match" if origin == base else "mismatch"


def _answer_class(value):
    if value is None or value == "":
        return "missing"
    return value if value in ("yes", "no") else "other"


def app_of(callback):
    """(name, origin) of the app that a callback belongs to."""
    for name, (origin, path) in APPS.items():
        if re.fullmatch(re.escape(origin) + path, callback, re.ASCII):
            return name, origin
    return UNKNOWN


class Elsewhere(Exception):
    """The answer is a page, not the one asked for."""

    def __init__(self, response):
        self.response = response


class OAuth:
    def __init__(self, settings, path, tokens, forget=lambda who: None, clock=time.time):
        self.base, self.owner, self.check_url = settings["base"], settings["owner"].lower(), settings["login_check"]
        self.allowed, self.tokens, self.forget, self.clock = tuple(settings["assistants"]), tokens, forget, clock
        self.preissued = {e["client_id"]: (app, e["assistant"]) for app, e in settings.get("preissued", {}).items()}
        self.aud, self.grants = self.base + "/mcp", Grants(path, clock)
        self.asked, self.codes = {}, {}  # digests -> what is waiting for the owner, and what is waiting to be redeemed
        self._diag_until = _parse_diag_until(os.environ.get(DIAG_ENV, ""), self.clock())
        self._asked_seen, self._codes_seen = {}, {}  # bounded in-memory tombstones only while diagnostic window is active
        self.challenge = f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource/mcp"'
        kept = [r for r in create_auth_routes(self, AnyHttpUrl(self.base), None, ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]))
                if not r.path.startswith("/.well-known/")]
        self.app = Starlette(routes=[
            Route("/.well-known/oauth-protected-resource", self.resource), Route("/.well-known/oauth-protected-resource/mcp", self.resource),
            Route("/.well-known/oauth-authorization-server", self.server), *kept,
            Route("/revoke", self.revoke, methods=["POST"]),
            Route("/connect", self.consent, methods=["GET", "POST"]), Route("/connections", self.connections, methods=["GET", "POST"]),
        ])

    def mine(self, path):
        return path in PATHS or path.startswith("/.well-known/")

    def names(self):
        """Membership survives sign-out. Only generations() answers who can use files and looks."""
        return {who for who, c in self.grants.connections().items() if who in self._choices(c["client"])}

    def identity(self, token):
        name, client, mark = self.grants.access(token, self.aud)
        return (name, mark) if name and name in self._choices(client) else (None, None)

    def who(self, token):
        return self.identity(token)[0]

    def confirm_use(self, token):
        """For drop-token (grants.py). A call that cannot be noted goes on all the same, and nothing is proven by it."""
        try:
            self.grants.confirm_use(token, self.aud)
        except sqlite3.Error as error:
            print(f"oauth receipt not noted: {type(error).__name__}", flush=True)

    def _choices(self, client):
        """The assistants this app may be. A preissued one has no say and no choice, and its assistant is nobody else's."""
        if client in self.preissued:
            return (self.preissued[client][1],)
        # Removing a preissued ID must not turn it into an ordinary registered app.
        return self.allowed if self.grants.client(client) is not None else ()

    def renew_generations(self):
        self.grants.renew_generations()

    def generations(self, who=None):
        return {name: mark for name, (client, mark) in self.grants.live_generations(self.aud, who).items()
                if name in self._choices(client)}

    def generation(self, who):
        """Of the connection that assistant has now and can still use. Kept through refreshes, another after every new consent."""
        return self.generations(who).get(who)

    def generation_of(self, token):
        """Of the connection this access token belongs to."""
        return self.identity(token)[1]

    # what apps read first

    async def resource(self, request):
        return JSONResponse({"resource": self.aud, "authorization_servers": [self.base], "scopes_supported": [SCOPE],
                             "bearer_methods_supported": ["header"], "resource_name": "갈피"}, headers={"Cache-Control": "no-store"})

    async def server(self, request):
        return JSONResponse({
            "issuer": self.base, "authorization_endpoint": self.base + "/authorize", "token_endpoint": self.base + "/token",
            "registration_endpoint": self.base + "/register", "revocation_endpoint": self.base + "/revoke",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"], "scopes_supported": [SCOPE],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"], "authorization_response_iss_parameter_supported": True,
        }, headers={"Cache-Control": "no-store"})

    # called by the SDK's /register, /authorize and /token, which check PKCE, the callback and the client

    async def get_client(self, client_id):
        if client_id in self.preissued:
            app = self.preissued[client_id][0]
            return OAuthClientInformationFull(client_id=client_id, redirect_uris=[PREISSUED[app]], client_name=app, token_endpoint_auth_method="none",
                                              grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope=SCOPE)
        info = await run_in_threadpool(self.grants.client, client_id)
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def register_client(self, info):
        uris = [str(u) for u in info.redirect_uris or []]
        if len(uris) != 1 or app_of(uris[0]) is UNKNOWN:
            raise RegistrationError("invalid_redirect_uri", "only one ChatGPT or Claude connector callback")
        if info.token_endpoint_auth_method != "none":
            raise RegistrationError("invalid_client_metadata", "token_endpoint_auth_method must be none")
        try:
            await run_in_threadpool(self.grants.register, info.client_id, {
                "client_id": info.client_id, "redirect_uris": uris, "client_name": (info.client_name or "")[:80], "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "scope": SCOPE})
        except Denied:
            raise RegistrationError("invalid_client_metadata", "too many registrations, try again tomorrow")

    def _is_mobile(self, client_id):
        return client_id in self.preissued and self.preissued[client_id][0] == CLIENT

    def _diag_on(self):
        if self._diag_until is None:
            return False
        if self.clock() >= self._diag_until:
            self._diag_until = None
            self._asked_seen.clear()
            self._codes_seen.clear()
            return False
        return True

    def _diag(self, event, **fields):
        if not self._diag_on():
            return
        parts = " ".join(f"{k}={v}" for k, v in fields.items())
        print(f"oauth_diag event={event}" + (f" {parts}" if parts else ""), flush=True)

    def _tombstone(self, seen, key_digest, state, is_mobile):
        if not self._diag_on():
            return
        now = self.clock()
        for k in [k for k, v in seen.items() if v[1] <= now]:
            del seen[k]
        seen[key_digest] = (state, now + WAIT, bool(is_mobile))
        while len(seen) > MOST:
            del seen[next(iter(seen))]

    def _status_of(self, waiting, seen, key):
        """(found_or_None, status_enum, scope_enum) using only fixed enum labels."""
        if not key:
            return None, "missing", "generic"
        key_digest = digest(key)
        now = self.clock()
        found = waiting.get(key_digest)
        if found:
            scope = "mobile" if self._is_mobile(found["client"]) else "other"
            if found["until"] > now:
                return found, "current", scope
            self._tombstone(seen, key_digest, "expired", scope == "mobile")
            return None, "expired", scope
        if self._diag_on():
            past = seen.get(key_digest)
            if past and past[1] > now:
                return None, past[0], "mobile" if past[2] else "other"
        return None, "unknown", "generic"

    def _keep(self, waiting, value, seen=None):
        now = self.clock()
        for key in [k for k, v in waiting.items() if v["until"] <= now]:
            if seen is not None:
                self._tombstone(seen, key, "expired", self._is_mobile(waiting[key]["client"]))
            del waiting[key]
        if len(waiting) >= MOST:
            raise AuthorizeError("temporarily_unavailable", "too many sign-ins are waiting")
        key = secrets.token_urlsafe(32)
        waiting[digest(key)] = value | {"until": now + WAIT}
        return key

    def _waiting(self, waiting, key):
        found = waiting.get(digest(key))
        return found if found and found["until"] > self.clock() else None

    async def authorize(self, client, params):
        is_mobile = self._is_mobile(client.client_id)
        if not params.state or len(params.state) > 2048 or not CHALLENGE.fullmatch(params.code_challenge):
            if is_mobile:
                self._diag("authorize", scope="mobile", outcome="rejected", reason="request")
            raise AuthorizeError("invalid_request", "state and an S256 code_challenge are required")
        if params.resource not in (None, self.aud):
            if is_mobile:
                self._diag("authorize", scope="mobile", outcome="rejected", reason="resource")
            raise AuthorizeError("invalid_request", "unknown resource")
        if params.scopes and set(params.scopes) != {SCOPE}:
            if is_mobile:
                self._diag("authorize", scope="mobile", outcome="rejected", reason="scope")
            raise AuthorizeError("invalid_scope", "unknown scope")
        if client.client_id in self.preissued and not params.redirect_uri_provided_explicitly:
            if is_mobile:
                self._diag("authorize", scope="mobile", outcome="rejected", reason="redirect_uri")
            raise AuthorizeError("invalid_request", "redirect_uri is required")
        try:
            ticket = self._keep(self.asked, {
                "client": client.client_id, "name": client.client_name or "", "callback": str(params.redirect_uri),
                "explicit": params.redirect_uri_provided_explicitly, "state": params.state, "challenge": params.code_challenge}, self._asked_seen)
        except AuthorizeError:
            if is_mobile:
                self._diag("authorize", scope="mobile", outcome="rejected", reason="queue_full")
            raise
        if is_mobile:
            self._diag("authorize", scope="mobile", outcome="accepted")
        return self.base + "/connect?ticket=" + ticket

    async def load_authorization_code(self, client, code):
        c, status, _ = self._status_of(self.codes, self._codes_seen, code)
        is_mobile = self._is_mobile(client.client_id)
        if not c or c["client"] != client.client_id:
            if is_mobile:
                self._diag("code_load", scope="mobile", status=("wrong_client" if c else status))
            return None
        if is_mobile:
            self._diag("code_load", scope="mobile", status="found")
        return AuthorizationCode(code=code, scopes=[SCOPE], expires_at=c["until"], client_id=c["client"], code_challenge=c["challenge"],
                                 redirect_uri=c["callback"], redirect_uri_provided_explicitly=c["explicit"], resource=self.aud)

    def _keep_signals(self, who, client):
        """Keep existing wake link and subscriptions only for the exact current preissued Mobile identity while it still holds a valid plain token."""
        return self.preissued.get(client) == (CLIENT, who) and who in self.tokens.names()

    async def exchange_authorization_code(self, client, code):
        is_mobile = self._is_mobile(client.client_id)
        key_digest = digest(code.code)
        c = self.codes.pop(key_digest, None)  # once only, also when two requests race
        if not c:
            if is_mobile:
                self._diag("exchange", scope="mobile", outcome="duplicate_code")
            raise TokenError("invalid_grant", "authorization code does not exist")
        self._tombstone(self._codes_seen, key_digest, "consumed", is_mobile)
        try:
            await run_in_threadpool(self._free, c["who"], c["client"])
            access, refresh, changed = await run_in_threadpool(self.grants.connect, c["who"], c["client"], self.aud, c["replace"])
        except Denied:
            if is_mobile:
                self._diag("exchange", scope="mobile", outcome="denied")
            raise TokenError("invalid_grant", "the assistant was connected elsewhere meanwhile")
        if changed and not await run_in_threadpool(self._keep_signals, c["who"], c["client"]):
            await run_in_threadpool(self.forget, c["who"])
        if is_mobile:
            self._diag("exchange", scope="mobile", outcome="ok")
        print("oauth connected", flush=True)
        return self._pair(access, refresh)

    def _pair(self, access, refresh):
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=ACCESS, scope=SCOPE)

    async def load_refresh_token(self, client, token):
        who = await run_in_threadpool(self.grants.refresh_owner, token, client.client_id)
        if who not in self._choices(client.client_id):
            return None
        return RefreshToken(token=token, client_id=client.client_id, scopes=[SCOPE], resource=self.aud)

    async def exchange_refresh_token(self, client, token, scopes):
        pair = await run_in_threadpool(self.grants.refresh, token.token, client.client_id, self._choices(client.client_id))
        if not pair:
            raise TokenError("invalid_grant", "refresh token does not exist")
        return self._pair(*pair)

    async def revoke(self, request: Request):
        """RFC 7009 for apps without a secret, which the SDK's own handler turns away. Unknown tokens answer the same."""
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 4096:
                return JSONResponse({"error": "invalid_request"}, 413)
        form = parse_qs(body.decode("latin1"))
        await run_in_threadpool(self.grants.give_up, form.get("token", [""])[0], form.get("client_id", [""])[0])
        return JSONResponse({}, headers={"Cache-Control": "no-store"})

    # the owner's pages

    def _free(self, who, client):
        if who not in self._choices(client) or (client not in self.preissued and who in self.tokens.names()):
            raise Denied("여기서 연결할 수 없는 비서입니다.")

    def _page(self, title, body, status=200, callback=""):
        out = page(title, f"<main><h1>{escape(title)}</h1>{body}</main>", status)
        # with no-referrer the form's Origin would be "null"; the origin alone gives nothing away
        out.headers["Referrer-Policy"] = "strict-origin"
        if callback:  # the browser applies form-action to the redirect after the form too
            out.headers["Content-Security-Policy"] = HEADERS["Content-Security-Policy"].replace("form-action 'self'", f"form-action 'self' {callback}")
        return out

    async def _owner(self, request, back, on_result=None):
        """Only the configured Google account gets past this. Asked anew on every request, and any doubt means no."""
        cookies = "; ".join(f"{k}={v}" for k, v in request.cookies.items() if k.startswith(LOGIN_COOKIE))
        status, email = 401, ""
        if cookies:
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as http:
                    answer = await http.get(self.check_url, headers={"Cookie": cookies, "X-Forwarded-Host": urlsplit(self.base).netloc, "X-Forwarded-Proto": "https"})
                status, email = answer.status_code, answer.headers.get("x-auth-request-email", "")
            except httpx.HTTPError:
                status = 503
        if status in (200, 202) and email.lower() == self.owner:
            if on_result:
                on_result("allow")
            return
        if status == 401 and request.method == "GET":
            if on_result:
                on_result("redirect_login")
            raise Elsewhere(RedirectResponse("/oauth2/start?rd=" + quote(back, safe=""), 303, HEADERS))
        if status in (200, 202, 403):
            if on_result:
                on_result("deny_account")
            raise Elsewhere(self._page("이 계정으로는 연결할 수 없습니다", "<p>갈피 주인의 Google 계정으로 로그인해 주세요.</p>"
                                       f'<p><a href="/oauth2/sign_out?rd={quote(back, safe="")}">다른 계정으로 로그인</a></p>', 403))
        if on_result:
            on_result("proxy_error" if status != 401 else "unauth")
        raise Elsewhere(self._page("로그인을 확인하지 못했습니다", "<p>잠시 뒤에 앱에서 다시 시작해 주세요.</p>", 503 if status != 401 else 401))

    async def _form(self, request, diag_consent=False):
        media = _media_class(request.headers.get("content-type", ""))
        origin = _origin_class(request.headers.get("origin"), self.base)
        if origin != "match":
            if diag_consent:
                self._diag("consent_post", scope="generic", outcome="origin_reject", media=media, origin=origin)
            raise Elsewhere(self._page("요청을 확인하지 못했습니다", "<p>앱에서 다시 시작해 주세요.</p>", 403))
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 4096:
                if diag_consent:
                    self._diag("consent_post", scope="generic", outcome="too_large", media=media)
                raise Elsewhere(self._page("요청이 너무 큽니다", "", 413))
        return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}

    async def consent(self, request: Request):
        is_post = request.method == "POST"
        media = _media_class(request.headers.get("content-type", "")) if is_post else "none"
        try:
            form = await self._form(request, diag_consent=True) if is_post else {}
            form_ticket = form.get("ticket", "") if is_post else ""
            query_ticket = request.query_params.get("ticket", "")
            ticket = form_ticket or query_ticket
            ticket_src = "form" if form_ticket else ("query" if query_ticket else "missing")
            asked, status, scope = self._status_of(self.asked, self._asked_seen, ticket)
            if not asked:
                if scope in ("mobile", "generic"):
                    if is_post:
                        self._diag("consent_post", scope=scope, media=media, ticket=("supplied" if ticket else "missing"),
                                   ticket_src=ticket_src, status=status, answer=_answer_class(form.get("answer")))
                    else:
                        self._diag("consent_get", scope=scope, ticket=("supplied" if ticket else "missing"), status=status)
                raise Elsewhere(self._page("연결 요청이 끝났습니다", "<p>5분이 지났거나 이미 쓴 요청입니다. 앱에서 다시 시작해 주세요.</p>", 400))
            owner_outcome = []
            try:
                await self._owner(request, "/connect?ticket=" + ticket, owner_outcome.append if scope == "mobile" else None)
            except Elsewhere:
                if scope == "mobile":
                    extra = {"media": media, "ticket_src": ticket_src} if is_post else {}
                    self._diag("consent_post" if is_post else "consent_get", scope="mobile", ticket="supplied", status="current",
                               owner=(owner_outcome[0] if owner_outcome else "deny"), **extra)
                raise
            if not is_post:
                resp = self._ask(ticket, asked)
                if scope == "mobile":
                    self._diag("consent_get", scope="mobile", ticket="supplied", status="current", owner="allow",
                               page=("ask" if resp.status_code == 200 else "no_free"))
                return resp
            ans = _answer_class(form.get("answer"))
            if form.get("answer") != "yes":
                popped = self.asked.pop(digest(ticket), None)
                if popped:
                    self._tombstone(self._asked_seen, digest(ticket), "consumed", scope == "mobile")
                if scope == "mobile":
                    self._diag("consent_post", scope="mobile", media=media, ticket="supplied", ticket_src=ticket_src,
                               status=("current" if popped else "consumed"), owner="allow", answer=ans, outcome="denied_by_user")
                return self._back(asked, error="access_denied")
            who, replace = form.get("who", ""), form.get("replace") == "yes"
            try:
                self._free(who, asked["client"])
                await run_in_threadpool(self.grants.check, who, asked["client"], replace)
            except Denied as e:
                if scope == "mobile":
                    self._diag("consent_post", scope="mobile", media=media, ticket="supplied", ticket_src=ticket_src,
                               status="current", owner="allow", answer="yes", outcome="conflict")
                return self._ask(ticket, asked, str(e), 409)
            if not self.asked.pop(digest(ticket), None):
                if scope == "mobile":
                    self._diag("consent_post", scope="mobile", media=media, ticket="supplied", ticket_src=ticket_src,
                               status="consumed", owner="allow", answer="yes", outcome="duplicate_race")
                raise Elsewhere(self._page("이미 처리한 요청입니다", "", 400))
            self._tombstone(self._asked_seen, digest(ticket), "consumed", scope == "mobile")
            try:
                code = self._keep(self.codes, {k: asked[k] for k in ("client", "callback", "explicit", "challenge")} | {"who": who, "replace": replace}, self._codes_seen)
            except AuthorizeError:
                if scope == "mobile":
                    self._diag("consent_post", scope="mobile", media=media, ticket="supplied", ticket_src=ticket_src,
                               status="current", owner="allow", answer="yes", outcome="queue_full")
                raise
            if scope == "mobile":
                self._diag("consent_post", scope="mobile", media=media, ticket="supplied", ticket_src=ticket_src,
                           status="current", owner="allow", answer="yes", outcome="code_issued")
            return self._back(asked, code=code)
        except Elsewhere as e:
            return e.response
        except AuthorizeError:
            return self._page("잠시 뒤에 다시 해 주세요", "", 503)

    def _back(self, asked, **result):
        target = asked["callback"] + "?" + urlencode(result | {"state": asked["state"], "iss": self.base})
        # Mobile's embedded browser may not follow the foreign redirect after a POST.
        # Only the exact preissued callback gets this response; the code is still one-use
        # and expires on the original clock. Never persist or accept a new target.
        if "code" in result and self._is_mobile(asked["client"]) and asked["callback"] == PREISSUED[CLIENT]:
            out = self._page("연결 허용 완료",
                             f'<p>{CLIENT}로 돌아가는 중입니다. 자동 이동하지 않으면 아래 링크를 눌러 주세요.</p>'
                             f'<p><a href="{escape(target, quote=True)}" rel="noreferrer">{CLIENT}로 돌아가기</a></p>'
                             '<p class="dim">5분 안에 앱으로 돌아가 주세요. 다시 허용할 필요는 없습니다.</p>')
            out.headers["Referrer-Policy"] = "no-referrer"
            out.headers["Refresh"] = "2; url=" + target
            return out
        return RedirectResponse(target, 303, HEADERS)

    def _app(self, connection):
        """The name of a connected app. A preissued one has no registration that would tell its callback."""
        return self.preissued[connection["client"]][0] if connection["client"] in self.preissued else app_of(connection["callback"])[0]

    def _ask(self, ticket, asked, message="", status=200):
        taken, linked, ours = self.tokens.names(), self.grants.connections(), asked["client"] in self.preissued
        free = [a for a in self._choices(asked["client"]) if ours or a not in taken]
        if not free:
            return self._page("연결할 수 있는 비서가 없습니다", "", 409)
        others = [a for a in free if a in linked and linked[a]["client"] != asked["client"]]
        same = [a for a in free if ours and a in linked and linked[a]["client"] == asked["client"]]
        app, origin = (self.preissued[asked["client"]][0], "https://" + urlsplit(asked["callback"]).netloc) if ours else app_of(asked["callback"])
        choices = "".join(
            f'<p><label><input type="radio" name="who" value="{escape(a)}" required{" checked" if len(free) == 1 else ""}> <b>{escape(a)}</b>'
            + (f' <span class="dim">· {stamp_day(linked[a]["at"])}부터 다른 앱({self._app(linked[a])})이 연결돼 있음</span>' if a in others
               else f' <span class="dim">· {stamp_day(linked[a]["at"])}부터 같은 {escape(app)} 앱이 OAuth로 연결돼 있음</span>' if a in same else "")
            + "</label></p>" for a in free)
        swap = ('<p class="warn">이미 연결된 앱이 있습니다. 직접 새로 만든 앱이 아니면 거절하세요.</p>'
                '<p><label><input type="checkbox" name="replace" value="yes"> 지금 연결을 끊고 이 앱으로 교체</label></p>') if others else (
                f'<p class="warn">이미 연결된 같은 {escape(app)} 앱의 OAuth 연결이 있습니다. 다시 허용하면 기존 OAuth 연결이 교체되고 이전 OAuth 토큰은 바로 끊깁니다.</p>') if same else ""
        body = (f'<p class="warn">{escape(message)}</p>' if message else "") + (
            f'<p>{app} 앱이 갈피에 연결하려고 합니다.</p><p class="dim">돌아갈 주소: {escape(urlsplit(asked["callback"]).netloc)}</p>'
            f'<p class="dim">앱이 밝힌 이름(확인 안 됨): {escape(asked["name"]) or "없음"}</p>'
            f'<form method="post" action="/connect"><input type="hidden" name="ticket" value="{escape(ticket)}"><h2>어느 비서인가요?</h2>{choices}{swap}'
            + ('<p class="dim">이 비서의 기존 토큰 연결은 그대로 남습니다. 옮긴 것을 확인한 뒤 따로 끊으세요.</p>' if ours and free[0] in taken else "") +
            "<p>허용하면 이 앱은 그 비서로서 모든 비서의 기록과 대화를 읽고, 자기 대화에 답하고, 일을 맡고 끝냅니다.</p>"
            '<p class="warn">방금 직접 시작한 연결일 때만 허용하세요.</p>'
            '<button name="answer" value="yes">연결 허용</button><button name="answer" value="no" class="no" formnovalidate>거절</button></form>')
        return self._page("비서 연결", body, status, origin)

    async def connections(self, request: Request):
        """Lists the connected apps, and ends one."""
        try:
            form = await self._form(request) if request.method == "POST" else {}
            await self._owner(request, "/connections")
            if form.get("who"):
                await run_in_threadpool(self.grants.disconnect, form["who"])
                print("oauth disconnected", flush=True)
                return RedirectResponse("/connections", 303, HEADERS)
            rows = "".join(
                f'<div class="item"><p><b>{escape(who)}</b> <span class="dim">{self._app(c)} 앱 · {stamp_day(c["at"])}부터</span></p><form method="post" action="/connections">'
                f'<input type="hidden" name="who" value="{escape(who)}"><button>연결 끊기</button></form></div>' for who, c in self.grants.connections().items())
            return self._page("연결된 비서", (rows or "<p>Google 로그인으로 연결된 비서가 없습니다.</p>")
                              + '<p class="dim">끊으면 그 앱은 바로 쓸 수 없게 됩니다. 기록과 대화는 남습니다. 토큰으로 연결한 비서는 여기에 나오지 않습니다.</p><p><a href="/">‹ 갈피</a></p>')
        except Elsewhere as e:
            return e.response
