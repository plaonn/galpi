"""Synthetic tests for the temporary opt-in Mobile OAuth diagnostic (GALPI_MOBILE_DIAG_UNTIL).

All tests run locally with egress blocked (test_oauth.setUpModule) against temporary directories and fake clocks.
Every emitted `oauth_diag` line must contain only fixed ASCII enum tokens — never secrets, hashes, PII, or raw headers.
"""

from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx

from admin import Tokens, write_private
from grants import digest
import oauth
from test_oauth import CHATGPT, COOKIE, OWNER, pkce, setUpModule  # noqa: F401 (enforces egress guard)

CALLBACK = "https://agent.mobile.example/api/client/oauth/callback"
ID = "Synthetic_public-id_" + "0" * 12
HELD = "mobile-" + "h" * 40
WHO = "나비서"
ENTRY = {"Mobile": {"client_id": ID, "assistant": WHO}}
REAL_HTTPX_GET = httpx.AsyncClient.get
DIAG_LINE = re.compile(r"^oauth_diag event=[a-z_]+(?: [a-z_]+=[a-z_]+)+$", re.ASCII)


def utc_iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _FakeProxyResponse:
    def __init__(self, status_code, email=""):
        self.status_code = status_code
        self.headers = {"x-auth-request-email": email} if email else {}


class MobileDiag(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.now = 1_800_000_000
        write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        self.settings = {
            "base": "https://h.example",
            "owner": OWNER,
            "assistants": ["가비서"],
            "login_check": "http://127.0.0.1:9/x",
            "preissued": ENTRY,
        }
        self.proxy_status, self.proxy_email = 202, OWNER

    async def make_client(self, diag_env=None):
        env_patch = mock.patch.dict(os.environ, {oauth.DIAG_ENV: diag_env} if diag_env is not None else {}, clear=False)
        env_patch.start()
        if diag_env is None and oauth.DIAG_ENV in os.environ:
            os.environ.pop(oauth.DIAG_ENV, None)
        self.addCleanup(env_patch.stop)
        provider = oauth.OAuth(self.settings, self.data / "oauth.sqlite3", Tokens(self.data / "tokens"), lambda _w: None, lambda: self.now)

        async def fake_get(client_self, url, headers=None, **kw):
            if str(url) != self.settings["login_check"]:
                return await REAL_HTTPX_GET(client_self, url, headers=headers, **kw)
            if self.proxy_status == "error":
                raise httpx.ConnectError("simulated proxy down")
            cookie = (headers or {}).get("Cookie", "")
            if f"{COOKIE}=owner" in cookie:
                return _FakeProxyResponse(self.proxy_status, self.proxy_email)
            if f"{COOKIE}=other" in cookie:
                return _FakeProxyResponse(202, "other@example.com")
            return _FakeProxyResponse(401)

        proxy_patch = mock.patch.object(httpx.AsyncClient, "get", fake_get)
        proxy_patch.start()
        self.addCleanup(proxy_patch.stop)
        web = httpx.AsyncClient(transport=httpx.ASGITransport(provider.app), base_url="https://h.example")
        self.addAsyncCleanup(web.aclose)
        return provider, web

    async def capture(self, coro):
        buf = io.StringIO()
        with redirect_stdout(buf):
            res = await coro
        lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("oauth_diag ")]
        return res, lines

    async def start_mobile(self, web, state="state-secret-token-xyz"):
        verifier, challenge = pkce()
        r, lines = await self.capture(web.get("/authorize", params={
            "client_id": ID, "redirect_uri": CALLBACK, "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "state": state, "scope": "assistant", "resource": "https://h.example/mcp",
        }))
        self.assertEqual(r.status_code, 302)
        ticket = parse_qs(urlsplit(r.headers["location"]).query)["ticket"][0]
        return ticket, verifier, challenge, state, lines

    def assert_strict_and_clean(self, lines, secrets_list):
        for ln in lines:
            self.assertRegex(ln, DIAG_LINE)
            for s in secrets_list:
                if s:
                    self.assertNotIn(s, ln)

    async def test_disabled_when_absent_invalid_expired_or_over_30min_and_auto_disables_at_expiry(self):
        for bad in (None, "", "not-a-date", "2027-01-15T08:00:00+00:00", utc_iso(self.now), utc_iso(self.now - 10), utc_iso(self.now + 1801)):
            provider, web = await self.make_client(bad)
            self.assertFalse(provider._diag_on(), repr(bad))
            _, _, _, _, lines = await self.start_mobile(web)
            self.assertEqual(lines, [], repr(bad))
            self.assertEqual((len(provider._asked_seen), len(provider._codes_seen)), (0, 0))

        # Valid 15-minute window: active before expiry, auto-disabled and tombstones cleared at expiry
        provider, web = await self.make_client(utc_iso(self.now + 900))
        self.assertTrue(provider._diag_on())
        ticket, _, _, _, lines = await self.start_mobile(web)
        self.assertEqual(lines, ["oauth_diag event=authorize scope=mobile outcome=accepted"])
        r, lines = await self.capture(web.post(
            "/connect", data={"ticket": ticket, "who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(provider._asked_seen), 1)
        self.now += 900
        self.assertFalse(provider._diag_on())
        self.assertEqual((len(provider._asked_seen), len(provider._codes_seen)), (0, 0))
        _, _, _, _, after_lines = await self.start_mobile(web)
        self.assertEqual(after_lines, [])

    async def test_full_flow_double_post_missing_field_media_expiry_owner_and_pkce_boundary(self):
        provider, web = await self.make_client(utc_iso(self.now + 1200))
        all_lines = []
        forbidden = [ID, WHO, OWNER, "other@example.com", HELD, CALLBACK, "super-secret-media-x", "https://evil-origin.example", "raw-cookie-val"]

        # 1. Happy path + owner redirect -> allow -> code_issued -> code_load -> exchange ok
        ticket, verifier, challenge, state, lines = await self.start_mobile(web)
        all_lines += lines
        forbidden += [ticket, verifier, challenge, state, digest(ticket)]
        self.assertEqual(lines, ["oauth_diag event=authorize scope=mobile outcome=accepted"])

        r, lines = await self.capture(web.get("/connect", params={"ticket": ticket}))
        self.assertEqual(r.status_code, 303)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_get scope=mobile ticket=supplied status=current owner=redirect_login"])

        r, lines = await self.capture(web.get("/connect", params={"ticket": ticket}, headers={"Cookie": f"{COOKIE}=owner"}))
        self.assertEqual(r.status_code, 200)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_get scope=mobile ticket=supplied status=current owner=allow page=ask"])

        r, lines = await self.capture(web.post(
            "/connect", data={"ticket": ticket, "who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        from test_preissued import mobile_return
        code = parse_qs(urlsplit(mobile_return(r)).query)["code"][0]
        forbidden += [code, digest(code)]
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile media=urlencoded ticket=supplied ticket_src=form status=current owner=allow answer=yes outcome=code_issued"])

        # 2. Double POST with the already-consumed ticket -> status=consumed (attributed to mobile via tombstone)
        r, lines = await self.capture(web.post(
            "/connect", data={"ticket": ticket, "who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile media=urlencoded ticket=supplied ticket_src=form status=consumed answer=yes"])

        # 3. PKCE boundary: wrong code_verifier loads code (status=found) but never reaches exchange
        r, lines = await self.capture(web.post("/token", data={
            "grant_type": "authorization_code", "code": code, "code_verifier": pkce()[0],
            "client_id": ID, "redirect_uri": CALLBACK, "resource": "https://h.example/mcp",
        }))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=code_load scope=mobile status=found"])

        # 4. Valid exchange -> code_load found + exchange ok; replay -> code_load consumed
        r, lines = await self.capture(web.post("/token", data={
            "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
            "client_id": ID, "redirect_uri": CALLBACK, "resource": "https://h.example/mcp",
        }))
        self.assertEqual(r.status_code, 200)
        pair = r.json()
        forbidden += [pair["access_token"], pair["refresh_token"], digest(pair["access_token"]), digest(pair["refresh_token"])]
        all_lines += lines
        self.assertEqual(lines, [
            "oauth_diag event=code_load scope=mobile status=found",
            "oauth_diag event=exchange scope=mobile outcome=ok",
        ])

        r, lines = await self.capture(web.post("/token", data={
            "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
            "client_id": ID, "redirect_uri": CALLBACK, "resource": "https://h.example/mcp",
        }))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=code_load scope=mobile status=consumed"])

        # 5. Missing ticket field & non-urlencoded media types & unknown ticket -> scope=generic
        r, lines = await self.capture(web.post(
            "/connect", data={"who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=generic media=urlencoded ticket=missing ticket_src=missing status=missing answer=yes"])

        r, lines = await self.capture(web.post(
            "/connect", content=b"--b\r\nContent-Disposition: form-data; name=\"ticket\"\r\n\r\nabc\r\n--b--\r\n",
            headers={"Origin": "https://h.example", "Content-Type": "multipart/form-data; boundary=b", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=generic media=multipart ticket=missing ticket_src=missing status=missing answer=missing"])

        r, lines = await self.capture(web.post(
            "/connect", content=b'{"ticket":"abc"}',
            headers={"Origin": "https://h.example", "Content-Type": "application/json", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=generic media=json ticket=missing ticket_src=missing status=missing answer=missing"])

        r, lines = await self.capture(web.post(
            "/connect", data={"ticket": "unknown-ticket-value", "who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        forbidden.append("unknown-ticket-value")
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=generic media=urlencoded ticket=supplied ticket_src=form status=unknown answer=yes"])

        # 6. Origin rejection with custom media header -> classified only, no raw header values
        r, lines = await self.capture(web.post(
            "/connect", content=b"x=1",
            headers={"Origin": "https://evil-origin.example", "Content-Type": "application/x-super-secret-media-x"},
        ))
        self.assertEqual(r.status_code, 403)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=generic outcome=origin_reject media=other origin=mismatch"])

        # 7. Expired ticket -> status=expired (scope=mobile)
        exp_ticket, _, _, _, _ = await self.start_mobile(web, state="state-exp")
        forbidden += [exp_ticket, digest(exp_ticket), "state-exp"]
        self.now += oauth.WAIT
        r, lines = await self.capture(web.post(
            "/connect", data={"ticket": exp_ticket, "who": WHO, "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        self.assertEqual(r.status_code, 400)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile media=urlencoded ticket=supplied ticket_src=form status=expired answer=yes"])

        # 8. Owner deny_account / unauth / proxy_error & user denial
        t2, _, _, _, _ = await self.start_mobile(web, state="state-owner")
        forbidden += [t2, digest(t2), "state-owner"]
        r, lines = await self.capture(web.post("/connect", data={"ticket": t2, "who": WHO, "answer": "yes"},
                                               headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=other"}))
        self.assertEqual(r.status_code, 403)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile ticket=supplied status=current owner=deny_account media=urlencoded ticket_src=form"])

        r, lines = await self.capture(web.post("/connect", data={"ticket": t2, "who": WHO, "answer": "yes"},
                                               headers={"Origin": "https://h.example"}))
        self.assertEqual(r.status_code, 401)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile ticket=supplied status=current owner=unauth media=urlencoded ticket_src=form"])

        self.proxy_status = "error"
        r, lines = await self.capture(web.post("/connect", data={"ticket": t2, "who": WHO, "answer": "yes"},
                                               headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner; raw-cookie-val=1"}))
        self.assertEqual(r.status_code, 503)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile ticket=supplied status=current owner=proxy_error media=urlencoded ticket_src=form"])
        self.proxy_status = 202

        r, lines = await self.capture(web.post("/connect", data={"ticket": t2, "who": WHO, "answer": "no"},
                                               headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"}))
        self.assertEqual(r.status_code, 303)
        all_lines += lines
        self.assertEqual(lines, ["oauth_diag event=consent_post scope=mobile media=urlencoded ticket=supplied ticket_src=form status=current owner=allow answer=no outcome=denied_by_user"])

        self.assert_strict_and_clean(all_lines, forbidden)

    async def test_non_mobile_traffic_is_silent_and_tombstones_stay_bounded(self):
        provider, web = await self.make_client(utc_iso(self.now + 1800))
        reg = await web.post("/register", json={
            "redirect_uris": [CHATGPT], "client_name": "ChatGPT", "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        })
        self.assertEqual(reg.status_code, 201)
        cid = reg.json()["client_id"]
        verifier, challenge = pkce()
        r, lines1 = await self.capture(web.get("/authorize", params={
            "client_id": cid, "redirect_uri": CHATGPT, "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "s", "scope": "assistant",
        }))
        ticket = parse_qs(urlsplit(r.headers["location"]).query)["ticket"][0]
        _, lines2 = await self.capture(web.get("/connect", params={"ticket": ticket}, headers={"Cookie": f"{COOKIE}=owner"}))
        r, lines3 = await self.capture(web.post(
            "/connect", data={"ticket": ticket, "who": "가비서", "answer": "yes"},
            headers={"Origin": "https://h.example", "Cookie": f"{COOKIE}=owner"},
        ))
        code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
        r, lines4 = await self.capture(web.post("/token", data={
            "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
            "client_id": cid, "redirect_uri": CHATGPT, "resource": "https://h.example/mcp",
        }))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(lines1 + lines2 + lines3 + lines4, [])

        # Bounded tombstones cap at MOST (256)
        for i in range(oauth.MOST + 40):
            provider._tombstone(provider._asked_seen, f"d{i}", "consumed", True)
        self.assertLessEqual(len(provider._asked_seen), oauth.MOST)


if __name__ == "__main__":
    unittest.main()
