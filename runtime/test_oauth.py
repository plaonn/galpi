"""The OAuth sign-in against the real process, with a stand-in for the Google sign-in proxy. Nothing here leaves this computer:
both this process and the server it starts refuse to resolve or connect anywhere but loopback (GUARD), so not even a made-up
code can reach a vendor's callback."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from admin import write_private
from grants import ACCESS, GRACE, REFRESH, Denied, Grants, digest
from oauth import UNKNOWN, app_of

HERE = Path(__file__).parent
OWNER, PLAIN = "owner@example.com", "lark-" + "m" * 40
COOKIE = "__Host-galpi_login"
CHATGPT, CLAUDE = "https://chatgpt.example/connector/oauth/abc", "https://claude.example/api/mcp/auth_callback"
GUARD = """
import socket
from ipaddress import ip_address

_real = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

def _here(host):
    host = host.decode() if isinstance(host, bytes) else host
    if host in (None, "localhost"):
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False

def _check(host):
    if not _here(host):
        raise OSError("egress guard: a test may not reach " + str(host))

def _connect(sock, address):
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        _check(address[0])
    return _real[0](sock, address)

def _connect_ex(sock, address):
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        _check(address[0])
    return _real[1](sock, address)

def _resolve(host, *args, **more):
    _check(host)
    return _real[2](host, *args, **more)

def restore():
    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = _real

socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = _connect, _connect_ex, _resolve
"""
SERVE = GUARD + "import os, runpy, sys; del sys.argv[0]; sys.path.insert(0, os.path.dirname(sys.argv[0])); runpy.run_path(sys.argv[0], run_name='__main__')"


def setUpModule():
    guard = {}
    exec(GUARD, guard)
    unittest.addModuleCleanup(guard["restore"])


class Login(BaseHTTPRequestHandler):
    """Answers like oauth2-proxy's /oauth2/auth. The cookie's value says who is signed in."""
    seen = []

    def do_GET(self):
        cookie = self.headers.get("cookie", "")
        Login.seen.append(cookie)
        who = {f"{COOKIE}=owner": "Owner@example.com", f"{COOKIE}=other": "other@example.com"}.get(cookie)
        self.send_response(500 if cookie == f"{COOKIE}=broken" else 202 if who else 401)
        if who:
            self.send_header("X-Auth-Request-Email", who)
        self.end_headers()

    def log_message(self, *args):
        pass


def at_once(work, items):
    """The answers to calls made at the same moment, from as many threads."""
    gate = threading.Barrier(len(items))

    def go(item):
        gate.wait()
        return work(item)

    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(go, items))


def pkce():
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


class Live(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        login = HTTPServer(("127.0.0.1", 0), Login)
        threading.Thread(target=login.serve_forever, daemon=True).start()
        self.addCleanup(login.server_close)
        self.addCleanup(login.shutdown)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://localhost:{port}"
        write_private(self.data / "tokens", f"lark:{hashlib.sha256(PLAIN.encode()).hexdigest()}\n")
        write_private(self.data / "oauth.json", json.dumps({
            "base": self.url, "owner": OWNER, "assistants": ["가비서", "라온", "lark"], "login_check": f"http://127.0.0.1:{login.server_port}/oauth2/auth"}))
        self.prepare()
        self.start(port)

    def prepare(self):
        """For a class that needs more in the data directory."""

    def start(self, port):
        log = open(self.data / "log", "a")
        self.addCleanup(log.close)
        self.process = subprocess.Popen([sys.executable, "-W", "ignore", "-c", SERVE, HERE / "server.py", "--data", self.data, "serve", "--host-name", "localhost", "--port", str(port)],
                                        stdout=log, stderr=log)
        self.addCleanup(self.process.wait)
        self.addCleanup(self.process.terminate)
        self.web = httpx.Client(base_url=self.url, timeout=15)
        self.addCleanup(self.web.close)
        for _ in range(200):
            try:
                self.web.get("/login")
                break
            except httpx.TransportError:
                time.sleep(0.1)

    # the app's side

    def register(self, callback=None, **more):
        body = {"redirect_uris": [callback or "https://chatgpt.example/connector/oauth/" + secrets.token_hex(6)], "client_name": "앱", "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]} | more
        return self.web.post("/register", json=body)

    def app(self, callback=None, **more):
        r = self.register(callback, **more)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertNotIn("client_secret", {k for k, v in r.json().items() if v})
        return r.json()

    def ask(self, app, challenge, **more):
        r = self.web.get("/authorize", params={"client_id": app["client_id"], "redirect_uri": app["redirect_uris"][0], "response_type": "code", "code_challenge": challenge,
                                               "code_challenge_method": "S256", "state": "s1", "scope": "assistant", "resource": self.url + "/mcp"} | more)
        return r

    def ticket(self, app, challenge):
        return parse_qs(urlsplit(self.ask(app, challenge).headers["location"]).query)["ticket"][0]

    def test_page_needs_no_inline_style(self):
        """The page's own policy blocks inline styles, and refusing must not look like allowing."""
        page = self.web.get("/connect", params={"ticket": self.ticket(self.app(), pkce()[1])}, headers={"Cookie": f"{COOKIE}=owner"})
        self.assertIn("비서 연결", page.text)
        self.assertNotIn("style=", page.text)
        self.assertIn('class="no"', page.text)

    def page(self, path, **params):
        return self.web.get(path, params=params, headers={"Cookie": f"{COOKIE}=owner"})

    def approve(self, ticket, who="가비서", login="owner", origin=None, **more):
        return self.web.post("/connect", data={"ticket": ticket, "who": who, "answer": "yes"} | more,
                             headers={"Origin": origin or self.url} | ({"Cookie": f"{COOKIE}={login}"} if login else {}))

    def code(self, app, who="가비서", **more):
        verifier, challenge = pkce()
        r = self.approve(self.ticket(app, challenge), who, **more)
        self.assertEqual(r.status_code, 303, r.text)
        self.assertTrue(r.headers["location"].startswith(app["redirect_uris"][0] + "?"))
        back = parse_qs(urlsplit(r.headers["location"]).query)
        self.assertEqual((back["state"], back["iss"]), (["s1"], [self.url]))
        return back["code"][0], verifier

    def redeem(self, app, code, verifier, **more):
        return self.web.post("/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "client_id": app["client_id"],
                                             "redirect_uri": app["redirect_uris"][0], "resource": self.url + "/mcp"} | more)

    def connect(self, app=None, who="가비서", **more):
        app = app or self.app()
        r = self.redeem(app, *self.code(app, who, **more))
        self.assertEqual(r.status_code, 200, r.text)
        return app, r.json()

    def again(self, app, refresh, **more):
        return self.web.post("/token", data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": app["client_id"]} | more)

    def status(self, token):
        return self.web.post("/mcp", headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
                             json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code

    def call(self, token, tool, **args):
        async def go():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    x = await s.call_tool(tool, args)
                    return x.content[0].text if x.isError else json.loads(x.content[0].text)
        return asyncio.run(go())

    # what is checked

    def test_nothing_can_leave_this_computer(self):
        """With names and an address reserved for documentation, so that a broken guard would still reach nobody."""
        for host in ("claude.example.invalid", "192.0.2.1"):
            with self.assertRaisesRegex(OSError, "egress guard"):
                socket.create_connection((host, 443), timeout=1)
            child = subprocess.run([sys.executable, "-c", GUARD + f"socket.create_connection(({host!r}, 443), timeout=1)"], capture_output=True, text=True)
            self.assertIn("egress guard", child.stderr)
        with self.assertRaisesRegex(httpx.ConnectError, "egress guard"):
            self.web.get("https://claude.example.invalid/api/mcp/auth_callback")
        self.assertFalse(self.web.follow_redirects)  # the redirect that carries a code is read here, never followed

    def test_from_discovery_to_the_right_assistant_beside_plain_tokens(self):
        r = self.web.post("/mcp", json={})
        self.assertEqual(r.status_code, 401)
        where = re.search(r'resource_metadata="([^"]+)"', r.headers["www-authenticate"])[1]
        about = self.web.get(where).json()
        self.assertEqual((about["resource"], about["authorization_servers"]), (self.url + "/mcp", [self.url]))
        server = self.web.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual((server["issuer"], server["token_endpoint_auth_methods_supported"]), (self.url, ["none"]))
        self.assertEqual(self.web.get("/.well-known/openid-configuration").status_code, 404)
        _, pair = self.connect()
        self.assertEqual((pair["token_type"], pair["scope"], pair["expires_in"]), ("Bearer", "assistant", ACCESS))
        self.assertEqual(self.call(pair["access_token"], "inbox")["me"], "가비서")
        self.assertEqual(self.call(PLAIN, "inbox")["me"], "lark")
        self.assertEqual(self.status(pair["refresh_token"]), 401)  # a refresh token opens nothing by itself
        out = self.web.post("/mcp", headers={"Authorization": f"Bearer {pair['access_token']}"}, json={"jsonrpc": "2.0", "id": 1, "method": "events/list"}).json()
        self.assertEqual(out["result"]["events"][0]["name"], "inbox.changed")

    def test_only_the_owner_can_approve(self):
        app, (_, challenge) = self.app(), pkce()
        ticket = self.ticket(app, challenge)
        page = lambda login: self.web.get("/connect", params={"ticket": ticket}, headers={"Cookie": f"{COOKIE}={login}; __Host-handoff=x"} if login else {})
        for login in (None, "expired"):
            r = page(login)
            self.assertEqual((r.status_code, r.headers["location"].split("?")[0]), (303, "/oauth2/start"))
        self.assertEqual((page("other").status_code, page("broken").status_code), (403, 503))
        r = page("owner")
        self.assertEqual(r.status_code, 200)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertNotIn("handoff", "".join(Login.seen))  # the page's own session is not handed to the sign-in proxy
        for login, status in ((None, 401), ("expired", 401), ("other", 403), ("broken", 503)):
            self.assertEqual(self.approve(ticket, login=login).status_code, status)
        for origin in ("https://chatgpt.example", "null"):
            self.assertEqual(self.approve(ticket, origin=origin).status_code, 403)
        spoofed = self.web.post("/connect", data={"ticket": ticket, "who": "가비서", "answer": "yes"}, headers={"Origin": self.url, "X-Auth-Request-Email": OWNER, "X-Edge-User": OWNER})
        self.assertEqual(spoofed.status_code, 401)
        self.assertEqual(self.approve(ticket).status_code, 303)
        self.assertEqual(self.approve(ticket).status_code, 400)  # one ticket, one answer

    def test_the_owner_can_say_no(self):
        app, (_, challenge) = self.app(), pkce()
        ticket = self.ticket(app, challenge)
        back = parse_qs(urlsplit(self.approve(ticket, answer="no").headers["location"]).query)
        self.assertEqual(back["error"], ["access_denied"])
        self.assertNotIn("code", back)

    def test_only_the_documented_claude_callback(self):
        for bad in (CLAUDE + "/", CLAUDE + "/x", CLAUDE + "?next=x", CLAUDE + "?", CLAUDE + "#x", CLAUDE + "%0a", CLAUDE.replace("https", "http"), CLAUDE.replace("https", "claude"),
                    CLAUDE.replace("claude.example", "claude.example.evil.example"), CLAUDE.replace("claude.example", "claude.example@evil.example"), CLAUDE.replace("claude.example", "x@claude.example"),
                    CLAUDE.replace("claude.example", "claude.example:8443"), CLAUDE.replace("claude.example", "evil-claude.example"), CLAUDE.replace("claude.example", "www.claude.example"),
                    CLAUDE.replace("claude.example", "claudexai"), CLAUDE.replace("claude.example", "claude.other.example"), CLAUDE.replace("claude", "cl\u0430ude"), "https://evil.example/" + CLAUDE,
                    "https://claude.example/connector/oauth/a", "https://claude.example/", "https://chatgpt.example/api/mcp/auth_callback", "http://localhost:8080/callback", "http://127.0.0.1/callback",
                    "https://claude.example/api/mcp/auth_callback/../../../x", "javascript:alert(1)//" + CLAUDE):
            r = self.register(bad, client_name="Claude")
            self.assertEqual(r.status_code, 400, bad)
            self.assertNotIn("client_id", r.json())
        for uris in ([CHATGPT, CLAUDE], [CLAUDE, CLAUDE], [CLAUDE, "https://evil.example/cb"], []):
            self.assertEqual(self.register(redirect_uris=uris).status_code, 400, uris)
        for method in ("client_secret_post", "client_secret_basic", None):
            self.assertEqual(self.register(CLAUDE, token_endpoint_auth_method=method).status_code, 400, method)
        self.assertEqual(self.app("https://CLAUDE.example:443/api/mcp/./auth_callback")["redirect_uris"], [CLAUDE])  # what is kept is what was checked
        for mine, other in ((CLAUDE, CHATGPT), (CHATGPT, CLAUDE), (CLAUDE, "https://evil.example/cb"), (CLAUDE, CLAUDE + "/")):
            r = self.ask(self.app(mine), pkce()[1], redirect_uri=other)
            self.assertEqual((r.status_code, r.headers.get("location")), (400, None), (mine, other))

    def test_claude_works_beside_chatgpt_and_plain_tokens(self):
        chat, chat_pair = self.connect()
        app, pair = self.connect(self.app(CLAUDE, client_name="Claude"), "라온")
        self.assertEqual((pair["token_type"], pair["scope"], pair["expires_in"]), ("Bearer", "assistant", ACCESS))
        me = lambda *tokens: [self.call(t, "inbox")["me"] for t in tokens]
        self.assertEqual(me(chat_pair["access_token"], pair["access_token"], PLAIN), ["가비서", "라온", "lark"])
        for one, other, mine in ((app, chat, pair), (chat, app, chat_pair)):  # neither app can use or end the other's tokens
            self.assertEqual(self.again(other, mine["refresh_token"]).json()["error"], "invalid_grant")
            self.web.post("/revoke", data={"token": mine["refresh_token"], "client_id": other["client_id"]})
            self.assertEqual(self.status(mine["access_token"]), 200)
            self.assertEqual(self.again(one, mine["refresh_token"], resource="https://claude.example/mcp").json()["error"], "invalid_target")
        pair, chat_pair = self.again(app, pair["refresh_token"], resource=self.url + "/mcp").json(), self.again(chat, chat_pair["refresh_token"]).json()
        self.assertEqual(me(chat_pair["access_token"], pair["access_token"]), ["가비서", "라온"])
        self.assertEqual(self.web.post("/revoke", data={"token": pair["access_token"], "client_id": app["client_id"]}).status_code, 200)
        self.assertEqual([self.status(t) for t in (pair["access_token"], chat_pair["access_token"], PLAIN)], [401, 200, 200])
        self.assertEqual(self.again(app, pair["refresh_token"]).json()["error"], "invalid_grant")
        _, pair = self.connect(app, "라온")
        self.web.post("/connections", data={"who": "라온"}, headers={"Origin": self.url, "Cookie": f"{COOKIE}=owner"})
        self.assertEqual([self.status(t) for t in (pair["access_token"], chat_pair["access_token"], PLAIN)], [401, 200, 200])

    def test_claude_needs_its_own_state_resource_verifier_and_code(self):
        app, chat, (verifier, challenge) = self.app(CLAUDE), self.app(), pkce()
        for more in ({"resource": "https://claude.example/mcp"}, {"resource": self.url}, {"scope": "claudeai"}, {"code_challenge": "short"}, {"code_challenge_method": "plain"}, {"state": ""}, {"state": "s" * 2049}):
            self.assertNotIn("/connect?", self.ask(app, challenge, **more).headers.get("location", ""), more)
        state = 'a&code=evil&iss=x#"><b>%0d%0aSet-Cookie: x\r\n가'
        ticket = parse_qs(urlsplit(self.ask(app, challenge, state=state).headers["location"]).query)["ticket"][0]
        self.assertNotIn("<b>%0d", self.page("/connect", ticket=ticket).text)
        r = self.approve(ticket)
        back = parse_qs(urlsplit(r.headers["location"]).query)
        self.assertTrue(r.headers["location"].startswith(CLAUDE + "?code="))
        self.assertEqual((back["state"], back["iss"], len(back["code"]), "set-cookie" in r.headers), ([state], [self.url], 1, False))
        code = back["code"][0]
        for who, more in ((app, {"code_verifier": pkce()[0]}), (chat, {"redirect_uri": CLAUDE}), (app, {"redirect_uri": CHATGPT}), (app, {"resource": "https://claude.example/mcp"})):
            self.assertEqual(self.redeem(who, code, verifier, **more).status_code, 400, more)
        self.assertEqual(self.redeem(app, code, verifier).status_code, 200)
        self.assertEqual(self.redeem(app, code, verifier).json()["error"], "invalid_grant")

    def test_the_pages_name_the_app_by_its_callback_not_its_claim(self):
        def shown(app):
            page = self.page("/connect", ticket=self.ticket(app, pkce()[1]))
            rule = next(d.strip() for d in page.headers["content-security-policy"].split(";") if d.strip().startswith("form-action"))
            return page.text, rule

        for callback, name, host, lie in ((CLAUDE, "Claude", "claude.example", "ChatGPT"), (CHATGPT, "ChatGPT", "chatgpt.example", "Claude")):
            app = self.app(callback, client_name=lie + "</p><b>주인 확인됨</b>")
            text, rule = shown(app)
            self.assertIn(f"<p>{name} 앱이 갈피에 연결하려고 합니다.</p>", text)
            self.assertIn(f"돌아갈 주소: {host}</p>", text)
            self.assertNotIn(f"{lie} 앱이", text)
            self.assertNotIn("<b>주인", text)
            self.assertEqual(rule, f"form-action 'self' https://{host}")
            self.connect(app, replace="yes")
            listed = self.page("/connections")
            self.assertIn(f'<b>가비서</b> <span class="dim">{name} 앱 · ', listed.text)
            self.assertNotIn(lie, listed.text)
            self.assertNotIn(host, listed.headers["content-security-policy"])
            self.assertIn(f"부터 다른 앱({name})이 연결돼 있음", shown(self.app(CLAUDE))[0])  # what a newcomer would replace

    def test_claude_and_chatgpt_replace_each_other_only_with_a_tick(self):
        old, pair = self.connect()
        for callback, name in ((CLAUDE, "Claude"), (CHATGPT, "ChatGPT"), (CLAUDE, "Claude"), (CLAUDE, "Claude")):  # the last is Claude registered anew
            app = self.app(callback)
            self.call(pair["access_token"], "new_work_link")
            self.assertEqual(self.approve(self.ticket(app, pkce()[1])).status_code, 409)
            self.assertEqual(self.status(pair["access_token"]), 200)
            _, new = self.connect(app, replace="yes")
            self.assertEqual((self.status(pair["access_token"]), self.again(old, pair["refresh_token"]).json()["error"]), (401, "invalid_grant"))
            self.assertEqual(self.call(new["access_token"], "inbox")["me"], "가비서")
            self.assertIn(f"{name} 앱 · ", self.page("/connections").text)
            with sqlite3.connect(self.data / "handoff.sqlite3") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM links").fetchone()[0], 0)  # the earlier app gets no more signals
            old, pair = app, new

    def test_requests_at_the_same_moment(self):
        app, (verifier, challenge) = self.app(CLAUDE), pkce()
        ticket = self.ticket(app, challenge)
        answers = at_once(lambda _: self.approve(ticket), range(8))
        self.assertEqual(sorted(r.status_code for r in answers), [303] + [400] * 7)
        code = parse_qs(urlsplit(next(r for r in answers if r.status_code == 303).headers["location"]).query)["code"][0]
        self.assertEqual(sorted(r.status_code for r in at_once(lambda _: self.redeem(app, code, verifier), range(8))), [200] + [400] * 7)
        # both were allowed while the assistant was free: the first to finish has it, and nothing is replaced unasked
        apps = [self.app(CLAUDE), self.app(CHATGPT)]
        codes = [self.code(a, "라온") for a in apps]
        answers = at_once(lambda n: self.redeem(apps[n], *codes[n]), range(2))
        self.assertEqual(sorted(r.status_code for r in answers), [200, 400])
        won = next(n for n in range(2) if answers[n].status_code == 200)
        self.assertEqual(self.call(answers[won].json()["access_token"], "inbox")["me"], "라온")
        self.assertIn(f'<b>라온</b> <span class="dim">{("Claude", "ChatGPT")[won]} 앱', self.page("/connections").text)

    def test_only_chatgpt_callbacks(self):
        for bad in ("https://evil.example/cb", "http://chatgpt.example/connector/oauth/a", "https://chatgpt.example.evil.example/connector/oauth/a", "https://chatgpt.example/connector/oauth/a/../../x",
                    "https://chatgpt.example@evil.example/connector/oauth/a", "https://chatgpt.example/connector/oauth/a?next=x", "https://chatgpt.example/connector/oauth/a#x", "https://chatgpt.example/"):
            self.assertEqual(self.register(bad).status_code, 400, bad)
        self.assertEqual(self.register(redirect_uris=["https://chatgpt.example/connector/oauth/a", "https://chatgpt.example/connector/oauth/b"]).status_code, 400)
        self.assertEqual(self.register(token_endpoint_auth_method="client_secret_post").status_code, 400)
        app, (_, challenge) = self.app(), pkce()
        self.assertEqual(self.ask(app, challenge, redirect_uri="https://chatgpt.example/connector/oauth/other").status_code, 400)

    def test_scope_resource_and_challenge_are_checked(self):
        app, (verifier, challenge) = self.app(), pkce()
        for more in ({"resource": "https://alternate.example/mcp"}, {"scope": "other:write"}, {"code_challenge": "short"}, {"code_challenge_method": "plain"}, {"state": ""}):
            r = self.ask(app, challenge, **more)
            self.assertNotIn("/connect?", r.headers.get("location", ""), more)
        code, verifier = self.code(app)
        self.assertEqual(self.redeem(app, code, verifier, resource="https://alternate.example/mcp").json()["error"], "invalid_target")

    def test_a_code_works_once_for_its_own_app_and_verifier(self):
        app, other = self.app(), self.app()
        code, verifier = self.code(app)
        self.assertEqual(self.redeem(app, code, pkce()[0]).status_code, 400)
        self.assertEqual(self.redeem(other, code, verifier, redirect_uri=app["redirect_uris"][0]).status_code, 400)
        self.assertEqual(self.redeem(app, code, verifier).status_code, 200)
        self.assertEqual(self.redeem(app, code, verifier).status_code, 400)

    def test_the_owner_not_the_app_says_which_assistant(self):
        r = self.register(client_name="<b>lark</b>")
        verifier, challenge = pkce()
        ticket = self.ticket(r.json(), challenge)
        shown = self.web.get("/connect", params={"ticket": ticket}, headers={"Cookie": f"{COOKIE}=owner"}).text
        self.assertNotIn("<b>lark</b>", shown)
        self.assertNotIn('value="lark"', shown)  # keeps its plain token, so it is not offered
        for who in ("lark", "없는비서", "user", ""):
            self.assertEqual(self.approve(ticket, who).status_code, 409, who)
        app, first = self.connect()
        verifier, challenge = pkce()
        self.assertEqual(self.approve(self.ticket(app, challenge), "라온").status_code, 409)  # one app, one assistant
        _, second = self.connect(who="라온")
        self.assertEqual([self.call(t["access_token"], "inbox")["me"] for t in (first, second)], ["가비서", "라온"])

    def test_replacing_needs_a_tick_and_ends_the_earlier_app(self):
        old, pair = self.connect()
        self.call(pair["access_token"], "new_work_link")
        app, (verifier, challenge) = self.app(), pkce()
        ticket = self.ticket(app, challenge)
        self.assertEqual(self.approve(ticket).status_code, 409)
        self.assertEqual(self.status(pair["access_token"]), 200)
        _, new = self.connect(app, replace="yes")
        self.assertEqual((self.status(pair["access_token"]), self.again(old, pair["refresh_token"]).status_code), (401, 400))
        self.assertEqual(self.call(new["access_token"], "inbox")["me"], "가비서")
        with sqlite3.connect(self.data / "handoff.sqlite3") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM links").fetchone()[0], 0)

    def test_refresh_belongs_to_its_app_and_signing_out_ends_all(self):
        app, pair = self.connect()
        self.assertEqual(self.again(self.app(), pair["refresh_token"]).status_code, 400)
        self.assertEqual(self.again(app, pair["refresh_token"], resource="https://other.example/mcp").status_code, 400)
        new = self.again(app, pair["refresh_token"]).json()
        self.assertEqual(self.status(new["access_token"]), 200)
        self.web.post("/revoke", data={"token": new["refresh_token"], "client_id": "someone-else"})
        self.assertEqual(self.status(new["access_token"]), 200)
        self.assertEqual(self.web.post("/revoke", data={"token": new["refresh_token"], "client_id": app["client_id"]}).status_code, 200)
        self.assertEqual([self.status(t["access_token"]) for t in (pair, new)], [401, 401])
        self.assertEqual(self.connect(app)[1]["scope"], "assistant")  # the same app may sign in again without replacing

    def test_the_owner_and_the_admin_can_cut_it_at_once(self):
        admin = lambda *a: subprocess.run([sys.executable, HERE / "admin.py", "--data", self.data, *a], capture_output=True, text=True)
        app, pair = self.connect()
        r = lambda login: self.web.post("/connections", data={"who": "가비서"}, headers={"Origin": self.url, "Cookie": f"{COOKIE}={login}"}).status_code
        self.assertEqual((r("other"), self.status(pair["access_token"])), (403, 200))
        self.assertEqual((r("owner"), self.status(pair["access_token"])), (303, 401))
        _, pair = self.connect(app)
        self.assertEqual(admin("revoke", "가비서").returncode, 0)
        self.assertEqual((self.status(pair["access_token"]), self.status(PLAIN)), (401, 200))

    def test_foreign_tokens_and_leaks(self):
        jwt = ".".join(base64.urlsafe_b64encode(json.dumps(p).encode()).decode().rstrip("=") for p in ({"alg": "none", "typ": "at+jwt"}, {"iss": "https://auth.example", "aud": self.url + "/mcp", "actor": "가비서"})) + "."
        self.assertEqual([self.status(t) for t in (jwt, "x" * 43)], [401] * 2)
        app = self.app()
        code, verifier = self.code(app)
        pair = self.redeem(app, code, verifier).json()
        kept = (self.data / "log").read_text() + (self.data / "oauth.sqlite3").read_bytes().decode("latin1") + (self.data / "handoff.sqlite3").read_bytes().decode("latin1")
        for secret in (code, verifier, pair["access_token"], pair["refresh_token"], OWNER):
            self.assertNotIn(secret, kept)
        self.assertEqual((self.data / "oauth.sqlite3").stat().st_mode & 0o077, 0)


class Rules(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = 1_800_000_000
        self.g = Grants(Path(temp.name) / "g.sqlite3", lambda: self.now)

    def test_times(self):
        access, refresh, changed = self.g.connect("elm", "app", "here")
        self.assertTrue(changed)
        self.assertEqual((self.g.who(access, "here"), self.g.who(access, "elsewhere")), ("elm", None))
        self.now += ACCESS
        self.assertIsNone(self.g.who(access, "here"))
        access, refresh = self.g.refresh(refresh, "app")
        self.assertEqual(self.g.who(access, "here"), "elm")
        self.now += REFRESH
        self.assertIsNone(self.g.refresh(refresh, "app"))
        self.assertEqual(list(self.g.connections()), ["elm"])  # still that assistant, it only has to sign in again

    def test_a_used_refresh_token_ends_everything_after_the_grace(self):
        _, first, _ = self.g.connect("elm", "app", "here")
        _, second = self.g.refresh(first, "app")
        self.now += GRACE
        retried, _ = self.g.refresh(first, "app")  # the answer got lost
        self.assertEqual(self.g.who(retried, "here"), "elm")
        self.now += 1
        self.assertIsNone(self.g.refresh(first, "app"))
        self.assertIsNone(self.g.who(retried, "here"))
        self.assertIsNone(self.g.refresh(second, "app"))

    def test_connections_made_before_there_were_two_kinds(self):
        """The file needs no change: rows as the earlier version wrote them say what they are, and their tokens go on."""
        with sqlite3.connect(self.g.path) as db:
            db.execute("INSERT INTO clients VALUES('old',?,?)", (json.dumps({"client_id": "old", "redirect_uris": [CHATGPT], "client_name": "앱"}), self.now))
            db.execute("INSERT INTO clients VALUES('odd','{}',?)", (self.now,))
            db.executemany("INSERT INTO connections VALUES(?,?,?)", [("elm", "old", self.now), ("lost", "gone", self.now), ("lark", "odd", self.now)])
            db.executemany("INSERT INTO tokens VALUES(?,?,'elm','old','here',?,NULL)", [(digest("a"), "access", self.now + 9), (digest("r"), "refresh", self.now + 9)])
        before = db.execute("SELECT * FROM sqlite_master").fetchall()
        db.close()
        g = Grants(self.g.path, lambda: self.now)
        self.assertEqual({w: app_of(c["callback"])[0] for w, c in g.connections().items()}, {"elm": "ChatGPT", "lost": UNKNOWN[0], "lark": UNKNOWN[0]})
        self.assertEqual((g.who("a", "here"), g.who(g.refresh("r", "old")[0], "here")), ("elm", "elm"))
        with sqlite3.connect(self.g.path) as db:
            self.assertEqual(db.execute("SELECT * FROM sqlite_master").fetchall(), before)
        db.close()

    def test_a_replaced_app_cannot_refresh_its_way_back(self):
        """However a refresh and a replacement interleave, only the new app's tokens are left."""
        _, refresh, _ = self.g.connect("elm", "app0", "here")
        for n in range(1, 30):
            kept, new = at_once(lambda f: f(), [lambda: self.g.refresh(refresh, f"app{n - 1}"), lambda: self.g.connect("elm", f"app{n}", "here", True)])
            for token in kept or ():
                self.assertEqual((self.g.who(token, "here"), self.g.holds(token, f"app{n - 1}")), (None, False))
            self.assertIsNone(self.g.refresh(refresh, f"app{n - 1}"))
            self.assertEqual((self.g.who(new[0], "here"), self.g.connections()["elm"]["client"]), ("elm", f"app{n}"))
            refresh = new[1]
        self.assertIsNone(self.g.refresh(refresh, "app0"))  # nor with the new app's own token
        self.assertTrue(self.g.holds(refresh, "app29"))

    def test_unapproved_registrations_do_not_pile_up(self):
        for n in range(200):
            self.g.register(f"a{n}", {})
        self.g.connect("elm", "a0", "here")
        with self.assertRaises(Denied):
            self.g.register("more", {})
        self.now += 86401
        self.g.register("more", {})
        self.assertEqual([self.g.client(c) is None for c in ("a0", "a1", "more")], [False, True, False])


if __name__ == "__main__":
    unittest.main()
