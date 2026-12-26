"""Mobile: an app that cannot register itself, let in by one public ID that the owner wrote in oauth.json for one assistant.
Everything in test_oauth.py runs once more with that entry present, so what ChatGPT, Claude and plain tokens do must not change."""

from html import unescape
import re
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx

import admin
from admin import Tokens, write_private
from grants import ACCESS, GRACE, REFRESH, Grants, digest
import oauth
import test_oauth as base
from test_oauth import CLAUDE, COOKIE, HERE, OWNER, PLAIN, pkce, setUpModule  # noqa: F401 (setUpModule closes the way out here too)

CALLBACK = "https://agent.mobile.example/api/client/oauth/callback"
ID, HELD = "Synthetic_public-id_" + "0" * 12, "lark-" + "h" * 40
ID2 = "Synthetic_public-id_" + "2" * 12
MOBILE = {"client_id": ID, "redirect_uris": [CALLBACK]}
MOBILE2 = {"client_id": ID2, "redirect_uris": [CALLBACK]}
WHO = "나비서"
ENTRY = {"Mobile": {"client_id": ID, "assistant": WHO}}
ENTRY2 = {"Mobile": {"client_id": ID2, "assistant": WHO}}


def mobile_return(response):
    assert response.status_code == 200, response.status_code
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "location" not in response.headers
    target = response.headers["refresh"].removeprefix("2; url=")
    anchor = re.search(r'<a href="([^"]+)" rel="noreferrer">Mobile로 돌아가기</a>', response.text)
    assert anchor and unescape(anchor.group(1)) == target
    assert target.startswith(CALLBACK + "?")
    assert "form-action 'self';" in response.headers["content-security-policy"]
    return target


class Mobile(base.Live):
    def prepare(self):
        with open(self.data / "tokens", "a") as f:
            f.write(f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        self.settings(preissued=ENTRY)

    def code(self, app, who="가비서", **more):
        if app["redirect_uris"] != [CALLBACK]:
            return super().code(app, who, **more)
        verifier, challenge = pkce()
        back = parse_qs(urlsplit(mobile_return(self.approve(self.ticket(app, challenge), who, **more))).query)
        self.assertEqual((back["state"], back["iss"]), (["s1"], [self.url]))
        return back["code"][0], verifier

    def settings(self, **more):
        s = json.loads((self.data / "oauth.json").read_text())
        write_private(self.data / "oauth.json", json.dumps({k: v for k, v in (s | more).items() if v is not None}))

    def restart(self, **more):
        self.process.terminate()
        self.process.wait()
        self.settings(**more)
        self.start(urlsplit(self.url).port)

    def admin(self, *args):
        return subprocess.run([sys.executable, HERE / "admin.py", "--data", self.data, *args], capture_output=True, text=True).returncode

    def proven(self, pair, app=MOBILE):
        """What drop-token asks for: two refreshes, then a call with the newest access token."""
        for _ in range(2):
            answer = self.again(app, pair["refresh_token"])
            self.assertEqual(answer.status_code, 200)
            pair = answer.json()
        self.assertEqual(self.status(pair["access_token"]), 200)
        return pair

    def count(self, table, file="oauth.sqlite3"):
        with sqlite3.connect(self.data / file) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_lark_signs_in_beside_its_plain_token_and_refreshes(self):
        link = self.call(HELD, "new_work_link")
        _, pair = self.connect(MOBILE, WHO)
        self.assertEqual((pair["expires_in"], pair["scope"]), (ACCESS, "assistant"))
        self.assertEqual([self.call(t, "inbox")["me"] for t in (pair["access_token"], HELD, PLAIN)], [WHO, WHO, "lark"])
        self.assertEqual(self.call(pair["access_token"], "new_work_link"), link)  # the signal it already waits on still works
        new = self.again(MOBILE, pair["refresh_token"])
        self.assertEqual(new.status_code, 200)
        self.assertEqual(self.call(new.json()["access_token"], "inbox")["me"], WHO)
        self.assertEqual(self.count("clients"), 0)
        self.assertIn(f"<b>{WHO}</b> <span class=\"dim\">Mobile 앱", self.page("/connections").text)

    def test_a_preissued_client_without_a_secret_may_send_resource_without_scope(self):
        """Scope and resource with /authorize, resource but no scope with /token, no secret and no Basic header."""
        verifier, challenge = pkce()
        self.assertEqual(self.ask(MOBILE, challenge).status_code, 302)
        r = self.web.get("/authorize", params={"client_id": ID, "redirect_uri": CALLBACK, "response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1"})
        back = mobile_return(self.approve(parse_qs(urlsplit(r.headers["location"]).query)["ticket"][0], WHO))
        self.assertTrue(back.startswith(CALLBACK + "?"))
        self.assertEqual(self.redeem(MOBILE, parse_qs(urlsplit(back).query)["code"][0], verifier).status_code, 200)

    def test_the_page_offers_lark_only_its_own_assistant(self):
        ticket = self.ticket(MOBILE, pkce()[1])
        page = self.page("/connect", ticket=ticket)
        self.assertEqual([page.text.count(f'value="{a}"') for a in (WHO, "가비서", "라온", "lark")], [1, 0, 0, 0])
        self.assertIn("Mobile 앱이 갈피에 연결하려고 합니다.", page.text)
        self.assertIn("돌아갈 주소: agent.mobile.example", page.text)
        self.assertIn(f"<b>{WHO}</b>", page.text)
        self.assertIn("이 비서의 기존 토큰 연결은 그대로 남습니다. 옮긴 것을 확인한 뒤 따로 끊으세요.", page.text)
        self.assertNotIn("기존 OAuth 연결이 교체", page.text)
        self.assertNotIn("style=", page.text)
        self.assertIn("form-action 'self' https://agent.mobile.example;", page.headers["content-security-policy"] + ";")
        for who in ("가비서", "라온", "lark", "없는 이름", ""):
            self.assertEqual(self.approve(ticket, who, replace="yes").status_code, 409, who)
        self.assertEqual(self.count("connections"), 0)

    def test_same_lark_reauthorization_shows_oauth_replacement_and_preserves_bearer_notice(self):
        """F4: re-allowing the same Mobile app warns that it replaces the existing OAuth connection while keeping bearer preservation clear."""
        _, first = self.connect(MOBILE, WHO)
        first_rot = self.again(MOBILE, first["refresh_token"]).json()
        page = self.page("/connect", ticket=self.ticket(MOBILE, pkce()[1]))
        self.assertEqual(page.status_code, 200)
        self.assertIn("Mobile 앱이 갈피에 연결하려고 합니다.", page.text)
        self.assertIn(f"<b>{WHO}</b>", page.text)
        self.assertIn("부터 같은 Mobile 앱이 OAuth로 연결돼 있음", page.text)
        self.assertIn("이미 연결된 같은 Mobile 앱의 OAuth 연결이 있습니다. 다시 허용하면 기존 OAuth 연결이 교체되고 이전 OAuth 토큰은 바로 끊깁니다.", page.text)
        self.assertIn("이 비서의 기존 토큰 연결은 그대로 남습니다. 옮긴 것을 확인한 뒤 따로 끊으세요.", page.text)
        self.assertNotIn("style=", page.text)
        _, second = self.connect(MOBILE, WHO)
        self.assertEqual([self.status(t) for t in (first["access_token"], first_rot["access_token"], second["access_token"], HELD)], [401, 401, 200, 200])
        self.assertEqual(self.again(MOBILE, first_rot["refresh_token"]).status_code, 400)
        # Re-authorizing starts a new connection lineage, so drop-token stays blocked until the new connection rotates.
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual(self.status(HELD), 200)
        self.proven(second)
        self.assertEqual(self.admin("drop-token", WHO), 0)
        after = self.page("/connect", ticket=self.ticket(MOBILE, pkce()[1]))
        self.assertIn("이미 연결된 같은 Mobile 앱의 OAuth 연결이 있습니다.", after.text)
        self.assertNotIn("기존 토큰", after.text)

    def test_no_other_app_may_be_the_assistant_of_lark(self):
        for app in (self.app(), self.app(CLAUDE), self.app(client_name="Mobile")):
            ticket = self.ticket(app, pkce()[1])
            page = self.page("/connect", ticket=ticket).text
            self.assertNotIn(WHO, page)
            self.assertNotIn("Mobile 앱이", page)
            self.assertEqual(self.approve(ticket, WHO, replace="yes").status_code, 409)
        _, pair = self.connect(MOBILE, WHO)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # no rotation yet
        self.proven(pair)
        self.assertEqual(self.admin("drop-token", WHO), 0)  # also once it holds no plain token
        self.assertEqual(self.approve(self.ticket(self.app(), pkce()[1]), WHO, replace="yes").status_code, 409)

    def test_only_the_exact_callback_and_only_with_the_id(self):
        _, challenge = pkce()
        for bad in (CALLBACK + "/", CALLBACK + "?x=1", CALLBACK + "#x", CALLBACK.replace("https", "http"), CALLBACK.replace("agent.", "agent.mobile.example."), CALLBACK.replace("mobile.example", "mobile.example:444"),
                    CALLBACK.replace("//", "//x@"), CALLBACK.replace("client", "Client"), CALLBACK.replace("/callback", "%2Fcallback"), "https://chatgpt.example/connector/oauth/abc", CLAUDE, ""):
            r = self.ask(MOBILE, challenge, redirect_uri=bad)
            self.assertEqual((r.status_code, r.headers.get("location")), (400, None), bad)
            self.assertEqual(self.register(bad if "mobile" in bad else CALLBACK).status_code, 400)
        for same in (CALLBACK.replace("/client", "/x/../client"), CALLBACK.replace("agent.mobile.example", "AGENT.mobile.example")):  # other spellings of the same address
            ticket = parse_qs(urlsplit(self.ask(MOBILE, challenge, redirect_uri=same).headers["location"]).query)["ticket"][0]
            self.assertTrue(mobile_return(self.approve(ticket, WHO)).startswith(CALLBACK + "?"))
        given = {"client_id": ID, "response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1"}
        self.assertNotIn("ticket=", self.web.get("/authorize", params=given).headers.get("location", ""))
        for other in (ID[:-1] + "1", ID.lower(), ID + "0"):
            self.assertEqual(self.ask(MOBILE | {"client_id": other}, challenge).status_code, 400)
        self.assertEqual(self.ask(self.app(), challenge, redirect_uri=CALLBACK).status_code, 400)

    def test_state_challenge_scope_and_resource_are_required_as_for_the_others(self):
        _, challenge = pkce()
        for more in ({"state": ""}, {"code_challenge": ""}, {"code_challenge": "short"}, {"code_challenge_method": "plain"}, {"scope": "probe:read"}, {"scope": "assistant admin"},
                     {"resource": "https://other.example/mcp"}, {"response_type": "token"}):
            r = self.ask(MOBILE, challenge, **more)
            where = r.headers.get("location", "")
            self.assertNotIn("ticket=", where, more)
            self.assertTrue(r.status_code == 400 or where.startswith(CALLBACK + "?") and "error=" in where, more)

    def test_a_code_is_for_lark_its_verifier_its_callback_and_once(self):
        other = self.app()
        for more in ({"code_verifier": pkce()[0]}, {"client_id": other["client_id"]}, {"redirect_uri": CLAUDE}, {"redirect_uri": other["redirect_uris"][0]}, {"resource": "https://other.example/mcp"}):
            code, verifier = self.code(MOBILE, WHO)
            self.assertGreaterEqual(self.redeem(MOBILE, code, verifier, **more).status_code, 400, more)
        self.assertEqual(self.count("connections"), 0)
        code, verifier = self.code(MOBILE, WHO)
        self.assertEqual([r.status_code for r in base.at_once(lambda _: self.redeem(MOBILE, code, verifier), range(4))].count(200), 1)
        theirs, code_of = other, self.code(other)
        self.assertEqual(self.redeem(MOBILE | {"redirect_uris": theirs["redirect_uris"]}, *code_of).status_code, 400)

    def test_only_the_owner_lets_lark_in(self):
        _, challenge = pkce()
        ticket = self.ticket(MOBILE, challenge)
        r = self.web.get("/connect", params={"ticket": ticket})
        self.assertEqual((r.status_code, r.headers["location"].split("?")[0]), (303, "/oauth2/start"))
        self.assertEqual([self.approve(ticket, WHO, login=who).status_code for who in ("other", None, "broken")], [403, 401, 503])
        self.assertEqual(self.approve(ticket, WHO, origin="https://agent.mobile.example").status_code, 403)
        self.assertIn("error=access_denied", self.approve(ticket, WHO, answer="no").headers["location"])
        self.assertEqual((self.approve(ticket, WHO).status_code, self.count("connections")), (400, 0))

    def test_three_apps_side_by_side_do_not_touch_each_other(self):
        chatgpt, a = self.connect(self.app(), "가비서")
        claude, b = self.connect(self.app(CLAUDE), "라온")
        _, c = self.connect(MOBILE, WHO)
        who = lambda: [self.call(p["access_token"], "inbox")["me"] for p in (a, b, c)]
        self.assertEqual(who(), ["가비서", "라온", WHO])
        for app, theirs in ((MOBILE, a), (MOBILE, b), (chatgpt, c), (claude, c)):
            self.assertEqual(self.again(app, theirs["refresh_token"]).status_code, 400)
            self.web.post("/revoke", data={"token": theirs["refresh_token"], "client_id": app["client_id"]})
        self.assertEqual(who(), ["가비서", "라온", WHO])
        self.web.post("/revoke", data={"token": c["refresh_token"], "client_id": ID})
        self.assertEqual([self.status(t) for t in (a["access_token"], b["access_token"], c["access_token"], HELD, PLAIN)], [200, 200, 401, 200, 200])

    def test_moving_off_the_plain_token_and_ending_it_all(self):
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # bearer-only: no OAuth connection
        self.assertEqual(self.call(HELD, "inbox")["me"], WHO)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # bearer-only usage is not rotation proof
        _, pair = self.connect(MOBILE, WHO)
        self.assertEqual(self.call(pair["access_token"], "inbox")["me"], WHO)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # connected but never rotated
        self.assertNotEqual(self.admin("drop-token", "lark"), 0)
        self.assertEqual(self.again(MOBILE, pair["refresh_token"]).status_code, 200)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # that answer may never have arrived
        _, pair = self.connect(MOBILE, WHO)
        new_pair = self.proven(pair)
        self.assertEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual([self.status(t) for t in (HELD, new_pair["access_token"], PLAIN)], [401, 200, 200])
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.assertNotIn("기존 토큰", self.page("/connect", ticket=self.ticket(MOBILE, pkce()[1])).text)

    def test_drop_token_rejects_revoked_past_different_client_and_bad_config(self):
        """F1: connections row alone never suffices; revoked, disconnected/reconnected, swapped client, non-Mobile, or bad config all fail closed."""
        # 1. Revoked after rotation (/revoke leaves connections row but wipes tokens & rotations)
        _, pair = self.connect(MOBILE, WHO)
        rot = self.proven(pair)
        self.assertEqual(self.web.post("/revoke", data={"token": rot["refresh_token"], "client_id": ID}).status_code, 200)
        self.assertEqual(self.count("connections"), 1)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual(self.status(HELD), 200)

        # 2. Disconnected then reconnected without new rotation (past lineage proof does not carry over)
        _, pair = self.connect(MOBILE, WHO)
        self.proven(pair)
        self.web.post("/connections", data={"who": WHO}, headers={"Origin": self.url, "Cookie": f"{COOKIE}=owner"})
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.connect(MOBILE, WHO)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual(self.status(HELD), 200)

        # 3. Client ID changed in oauth.json: old rotated connection fails; reconnected without new rotation fails; rotated new client succeeds
        _, pair = self.connect(MOBILE, WHO)
        self.proven(pair)
        self.restart(preissued=ENTRY2)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # DB still holds old ID, oauth.json expects ID2
        self.assertEqual(self.status(HELD), 200)
        _, pair2 = self.connect(MOBILE2, WHO, replace="yes")
        self.assertNotEqual(self.admin("drop-token", WHO), 0)  # ID2 connected, not rotated yet
        self.assertEqual(self.status(HELD), 200)

        # 4. Other assistant (ChatGPT) rotated, even if given a synthetic plain token entry, is rejected by drop-token
        chat, chat_pair = self.connect(self.app(), "가비서")
        self.assertEqual(self.again(chat, chat_pair["refresh_token"]).status_code, 200)
        with open(self.data / "tokens", "a") as f:
            f.write(f"가비서:{hashlib.sha256(b'elm-static').hexdigest()}\n")
        self.assertNotEqual(self.admin("drop-token", "가비서"), 0)

        # 5. Misconfigured / missing oauth.json or assistant mismatch fails closed
        self.proven(pair2, MOBILE2)
        saved = (self.data / "oauth.json").read_text()
        for broken in (None, "{not-json", json.dumps(json.loads(saved) | {"preissued": {"Mobile": {"client_id": ID2, "assistant": "다른 비서"}}}),
                       json.dumps(json.loads(saved) | {"base": "https://other.example"})):
            if broken is None:
                (self.data / "oauth.json").unlink()
            else:
                write_private(self.data / "oauth.json", broken)
            self.assertNotEqual(self.admin("drop-token", WHO), 0, broken)
            self.assertEqual(self.status(HELD), 200)
        write_private(self.data / "oauth.json", saved)
        os.chmod(self.data / "oauth.json", 0o644)
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        os.chmod(self.data / "oauth.json", 0o600)
        self.assertEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual(self.status(HELD), 401)

    def test_dual_bearer_client_replacement_and_reconnect_preserve_wake_subs_and_records(self):
        """F2: during dual-bearer, Mobile client_id rotation or disconnect+reconnect preserves wake link, subs, and records; without static bearer, forget still runs."""
        link = self.call(HELD, "new_work_link")["url"]
        key = link.rsplit("/new/", 1)[1]
        memo = self.call(HELD, "save_memo", title="유지 메모", body="본문", tags=["keep"])["memo"]
        with sqlite3.connect(self.data / "handoff.sqlite3") as db:
            db.execute("INSERT INTO subs VALUES('sub_lark',?,'https://hooks.example/m','whsec_x',NULL,NULL,1,4102444800,1)", (WHO,))
            db.execute("INSERT INTO subs VALUES('sub_elm','가비서','https://hooks.example/d','whsec_x',NULL,NULL,1,4102444800,1)")
        self.assertEqual(self.web.get(f"/new/{key}").json(), {"seq": 0})

        # Initial connect during dual-bearer preserves link + sub + records
        _, pair1 = self.connect(MOBILE, WHO)
        self.assertEqual(self.call(pair1["access_token"], "new_work_link")["url"], link)
        self.assertEqual(self.web.get(f"/new/{key}").status_code, 200)
        self.assertEqual(self.count("subs", "handoff.sqlite3"), 2)

        # Client ID swap during dual-bearer (ID -> ID2 with replace=yes) preserves link + sub + records
        self.restart(preissued=ENTRY2)
        _, pair2 = self.connect(MOBILE2, WHO, replace="yes")
        self.assertEqual(self.call(pair2["access_token"], "new_work_link")["url"], link)
        self.assertEqual(self.web.get(f"/new/{key}").status_code, 200)
        self.assertEqual(self.count("subs", "handoff.sqlite3"), 2)
        self.assertEqual(self.call(pair2["access_token"], "get_record", ref=memo["id"])["title"], "유지 메모")

        # Owner disconnect + reconnect during dual-bearer also preserves link + sub + records
        self.web.post("/connections", data={"who": WHO}, headers={"Origin": self.url, "Cookie": f"{COOKIE}=owner"})
        _, pair3 = self.connect(MOBILE2, WHO)
        self.assertEqual(self.call(pair3["access_token"], "new_work_link")["url"], link)
        self.assertEqual(self.web.get(f"/new/{key}").status_code, 200)
        self.assertEqual(self.count("subs", "handoff.sqlite3"), 2)

        # Non-Mobile replacement (ChatGPT -> Claude for 가비서) still forgets 가비서's sub/link while leaving Mobile intact
        _, elm_pair = self.connect(self.app(), "가비서")
        elm_link = self.call(elm_pair["access_token"], "new_work_link")["url"]
        elm_key = elm_link.rsplit("/new/", 1)[1]
        self.connect(self.app(CLAUDE), "가비서", replace="yes")
        self.assertEqual(self.web.get(f"/new/{elm_key}").status_code, 404)
        self.assertEqual(self.web.get(f"/new/{key}").status_code, 200)
        self.assertEqual(self.count("subs", "handoff.sqlite3"), 1)

        # After drop-token (no static bearer left), swapping client_id forgets old link & sub
        self.proven(pair3, MOBILE2)
        self.assertEqual(self.admin("drop-token", WHO), 0)
        self.restart(preissued=ENTRY)
        _, pair4 = self.connect(MOBILE, WHO, replace="yes")
        self.assertEqual(self.web.get(f"/new/{key}").status_code, 404)
        self.assertEqual(self.count("subs", "handoff.sqlite3"), 0)
        self.assertNotEqual(self.call(pair4["access_token"], "new_work_link")["url"], link)
        self.assertEqual(self.call(pair4["access_token"], "get_record", ref=memo["id"])["title"], "유지 메모")

    def test_the_owner_can_end_only_the_sign_in_and_the_admin_both(self):
        _, pair = self.connect(MOBILE, WHO)
        self.web.post("/connections", data={"who": WHO}, headers={"Origin": self.url, "Cookie": f"{COOKIE}=owner"})
        self.assertEqual([self.status(t) for t in (pair["access_token"], HELD)], [401, 200])
        self.assertEqual(self.again(MOBILE, pair["refresh_token"]).status_code, 400)
        _, pair = self.connect(MOBILE, WHO)
        self.assertEqual(self.admin("revoke", WHO), 0)
        self.assertEqual([self.status(t) for t in (pair["access_token"], HELD, PLAIN)], [401, 401, 200])

    def test_taking_the_entry_out_or_changing_the_id_shuts_lark_out(self):
        chatgpt, other = self.connect(self.app(), "가비서")
        _, pair = self.connect(MOBILE, WHO)
        all_of = lambda: [self.status(t) for t in (pair["access_token"], HELD, other["access_token"])]
        for entry in (None, {"Mobile": {"client_id": "x" * 32, "assistant": WHO}}, {"Mobile": {"client_id": ID, "assistant": "다른 비서"}}):
            self.restart(preissued=entry)
            self.assertEqual(all_of(), [401, 200, 200], entry)
            if entry is None:
                self.assertEqual((self.ask(MOBILE, pkce()[1]).status_code, self.again(MOBILE, pair["refresh_token"]).status_code), (400, 401))
            elif entry["Mobile"]["client_id"] == ID:
                self.assertEqual(self.again(MOBILE, pair["refresh_token"]).status_code, 400)
        self.restart(preissued=ENTRY)
        self.assertEqual(all_of(), [200, 200, 200])

    def test_nothing_of_lark_is_kept_or_printed(self):
        verifier, challenge = pkce()
        ticket = self.ticket(MOBILE, challenge)
        code = parse_qs(urlsplit(mobile_return(self.approve(ticket, WHO))).query)["code"][0]
        pair = self.redeem(MOBILE, code, verifier).json()
        new = self.again(MOBILE, pair["refresh_token"]).json()
        kept = b"".join(f.read_bytes() for f in self.data.rglob("*") if f.is_file() and f.name != "oauth.json").decode("latin1")
        for secret in (ticket, code, verifier, HELD, OWNER, *(p[k] for p in (pair, new) for k in ("access_token", "refresh_token"))):
            self.assertNotIn(secret, kept)


class Clock(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data, self.now = Path(temp.name), 1_800_000_000
        write_private(data / "tokens", "")
        self.forgot = []
        self.oauth = oauth.OAuth({"base": "https://h.example", "owner": OWNER, "assistants": ["가비서"], "login_check": "http://127.0.0.1:9/x", "preissued": ENTRY},
                                 data / "oauth.sqlite3", Tokens(data / "tokens"), self.forgot.append, lambda: self.now)
        patch = mock.patch.object(self.oauth, "_owner", mock.AsyncMock())
        patch.start()
        self.addCleanup(patch.stop)
        self.web = httpx.AsyncClient(transport=httpx.ASGITransport(self.oauth.app), base_url="https://h.example")
        self.addAsyncCleanup(self.web.aclose)

    async def ticket(self, challenge):
        r = await self.web.get("/authorize", params={"client_id": ID, "redirect_uri": CALLBACK, "response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256", "state": "s"})
        return parse_qs(urlsplit(r.headers["location"]).query)["ticket"][0]

    async def allow(self, ticket):
        return await self.web.post("/connect", data={"ticket": ticket, "who": WHO, "answer": "yes"}, headers={"Origin": "https://h.example"})

    async def token(self, **form):
        return await self.web.post("/token", data={"client_id": ID, "redirect_uri": CALLBACK} | form)

    async def test_lark_success_page_exact_destination_escaped_and_single_use(self):
        verifier, challenge = pkce()
        state = '\r\n";<script>bad</script>&next=https://evil.invalid/'
        r = await self.web.get("/authorize", params={"client_id": ID, "redirect_uri": CALLBACK,
            "response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
        ticket = parse_qs(urlsplit(r.headers["location"]).query)["ticket"][0]
        response = await self.allow(ticket)
        target = mobile_return(response)
        parsed = urlsplit(target)
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path), ("https", "agent.mobile.example", "/api/client/oauth/callback"))
        self.assertEqual(set(parse_qs(parsed.query)), {"code", "state", "iss"})
        self.assertEqual(parse_qs(parsed.query)["state"], [state])
        self.assertNotIn("<script>bad", response.text)
        self.assertNotIn("\r", response.headers["refresh"])
        self.assertNotIn("\n", response.headers["refresh"])
        code = parse_qs(parsed.query)["code"][0]
        self.assertEqual((await self.allow(ticket)).status_code, 400)
        self.assertEqual((await self.token(grant_type="authorization_code", code=code, code_verifier=verifier)).status_code, 200)
        self.assertEqual((await self.token(grant_type="authorization_code", code=code, code_verifier=verifier)).status_code, 400)

    async def test_stale_requests_codes_and_tokens(self):
        verifier, challenge = pkce()
        ticket = await self.ticket(challenge)
        self.now += oauth.WAIT
        self.assertEqual((await self.allow(ticket)).status_code, 400)
        code = lambda r: parse_qs(urlsplit(mobile_return(r)).query)["code"][0]
        old = code(await self.allow(await self.ticket(challenge)))
        self.now += oauth.WAIT
        self.assertEqual((await self.token(grant_type="authorization_code", code=old, code_verifier=verifier)).status_code, 400)
        pair = (await self.token(grant_type="authorization_code", code=code(await self.allow(await self.ticket(challenge))), code_verifier=verifier)).json()
        self.assertEqual(self.forgot, [WHO])  # without a plain token there is no earlier Mobile whose signals to keep
        self.now += ACCESS
        self.assertIsNone(self.oauth.who(pair["access_token"]))
        new = (await self.token(grant_type="refresh_token", refresh_token=pair["refresh_token"])).json()
        self.assertEqual(self.oauth.who(new["access_token"]), WHO)
        self.now += GRACE + 1
        self.assertEqual((await self.token(grant_type="refresh_token", refresh_token=pair["refresh_token"])).status_code, 400)
        self.assertIsNone(self.oauth.who(new["access_token"]))  # a refresh token used twice ends the whole connection's tokens
        pair = (await self.token(grant_type="authorization_code", code=code(await self.allow(await self.ticket(challenge))), code_verifier=verifier)).json()
        self.now += REFRESH
        self.assertEqual((await self.token(grant_type="refresh_token", refresh_token=pair["refresh_token"])).status_code, 400)


class DropTokenGuards(unittest.TestCase):
    """F1 unit/race/partial-failure tests on exact rotation proof, expiration, used tokens, legacy DB, and concurrent transitions."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.now = 1_800_000_000
        self.aud = "https://h.example/mcp"
        write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        write_private(self.data / "oauth.json", json.dumps({
            "base": "https://h.example", "owner": OWNER, "assistants": ["가비서"], "login_check": "http://127.0.0.1:9/x", "preissued": ENTRY,
        }))
        self.g = Grants(self.data / "oauth.sqlite3", lambda: self.now)

    def proven(self, refresh):
        """Rotated twice and a call with the newest access token; (that access token, its refresh token)."""
        _, second = self.g.refresh(refresh, ID)
        access, third = self.g.refresh(second, ID)
        self.g.confirm_use(access, self.aud)
        return access, third

    def test_rotation_ready_rejects_unrotated_expired_used_replayed_revoked_and_past_lineage(self):
        # Connected, no rotation
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Two rotations and a call with the newest access token -> ready, for this client and audience only
        _, r3 = self.proven(r1)
        self.assertTrue(self.g.rotation_ready(WHO, ID, self.aud))
        self.assertFalse(self.g.rotation_ready(WHO, ID2, self.aud))
        self.assertFalse(self.g.rotation_ready(WHO, ID, "https://other.example/mcp"))

        # A grace-period retry of an earlier token leaves a live refresh token nobody has shown to hold
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        _, r2 = self.g.refresh(r1, ID)
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Replay after grace wipes tokens and proof
        self.now += GRACE + 1
        self.assertIsNone(self.g.refresh(r1, ID))
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Expired rotated refresh token fails
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        self.assertTrue(self.g.rotation_ready(WHO, ID, self.aud))
        self.now += REFRESH
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Used-only refresh token (no live unused refresh) fails
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        _, r3 = self.proven(r1)
        with sqlite3.connect(self.g.path) as db:
            db.execute("UPDATE tokens SET used=? WHERE digest=?", (self.now, digest(r3)))
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Past lineage (same-second reconnect with same client) wipes the proof
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        self.assertTrue(self.g.rotation_ready(WHO, ID, self.aud))
        self.g.connect(WHO, ID, self.aud)  # same timestamp, same client
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # /revoke (give_up) with access token also wipes the proof
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        access, _ = self.proven(r1)
        self.assertTrue(self.g.rotation_ready(WHO, ID, self.aud))
        self.g.give_up(access, ID)
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

        # Direct SQL connection update triggers wipe a stale proof
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        self.assertTrue(self.g.rotation_ready(WHO, ID, self.aud))
        with sqlite3.connect(self.g.path) as db:
            db.execute("UPDATE connections SET at=at+1 WHERE who=?", (WHO,))
        self.assertFalse(self.g.rotation_ready(WHO, ID, self.aud))

    def test_legacy_db_without_rotations_table_fails_closed(self):
        legacy = self.data / "legacy"
        legacy.mkdir()
        write_private(legacy / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        write_private(legacy / "oauth.json", (self.data / "oauth.json").read_text())
        with sqlite3.connect(legacy / "oauth.sqlite3") as db:
            db.executescript(
                "CREATE TABLE clients(id TEXT PRIMARY KEY, info TEXT NOT NULL, at INTEGER NOT NULL);"
                "CREATE TABLE connections(who TEXT PRIMARY KEY, client TEXT NOT NULL UNIQUE, at INTEGER NOT NULL);"
                "CREATE TABLE tokens(digest TEXT PRIMARY KEY, kind TEXT NOT NULL, who TEXT NOT NULL, client TEXT NOT NULL, aud TEXT NOT NULL, until INTEGER NOT NULL, used INTEGER);"
            )
            db.execute("INSERT INTO connections VALUES(?,?,?)", (WHO, ID, self.now))
            db.execute("INSERT INTO tokens VALUES(?, 'refresh', ?, ?, ?, ?, NULL)", (digest("r"), WHO, ID, self.aud, self.now + REFRESH))
        (legacy / "oauth.sqlite3").chmod(0o600)
        with self.assertRaises(SystemExit):
            admin.drop_token(legacy, WHO, lambda: self.now)
        self.assertIn(WHO, Tokens(legacy / "tokens").names())

    def test_drop_token_rejects_expired_and_used_refresh_via_admin_entrypoint(self):
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        _, r2 = self.proven(r1)
        # Expired at now + REFRESH
        with self.assertRaises(SystemExit):
            admin.drop_token(self.data, WHO, lambda: self.now + REFRESH)
        self.assertIn(WHO, Tokens(self.data / "tokens").names())
        # Used-only (no unused live refresh)
        with sqlite3.connect(self.g.path) as db:
            db.execute("UPDATE tokens SET used=? WHERE digest=?", (self.now, digest(r2)))
        with self.assertRaises(SystemExit):
            admin.drop_token(self.data, WHO, lambda: self.now)
        self.assertIn(WHO, Tokens(self.data / "tokens").names())

    def test_drop_token_partial_write_failure_keeps_plain_token_and_cleans_temp(self):
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        before = (self.data / "tokens").read_text()
        with mock.patch("admin.Path.replace", side_effect=OSError("disk full")):
            with self.assertRaises(SystemExit):
                admin.drop_token(self.data, WHO, lambda: self.now)
        self.assertEqual((self.data / "tokens").read_text(), before)
        self.assertEqual(list(self.data.glob("tokens.*.new")), [])
        # Missing oauth.sqlite3 fails closed without creating a stray database file
        empty = self.data / "no_db"
        empty.mkdir()
        write_private(empty / "tokens", before)
        write_private(empty / "oauth.json", (self.data / "oauth.json").read_text())
        with self.assertRaises(SystemExit):
            admin.drop_token(empty, WHO, lambda: self.now)
        self.assertFalse((empty / "oauth.sqlite3").exists())
        self.assertEqual((empty / "tokens").read_text(), before)
        # Corrupt oauth.sqlite3 fails closed without modifying tokens
        corrupt = self.data / "corrupt"
        corrupt.mkdir()
        write_private(corrupt / "tokens", before)
        write_private(corrupt / "oauth.json", (self.data / "oauth.json").read_text())
        write_private(corrupt / "oauth.sqlite3", "not a sqlite database")
        with self.assertRaises(SystemExit):
            admin.drop_token(corrupt, WHO, lambda: self.now)
        self.assertEqual((corrupt / "tokens").read_text(), before)

    def test_drop_token_race_with_revoke_is_serialized_and_fail_closed(self):
        """Concurrent drop-token and give_up: if revoke wins first, drop-token fails closed and keeps static bearer."""
        for _ in range(10):
            write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
            _, r1, _ = self.g.connect(WHO, ID, self.aud)
            _, r2 = self.proven(r1)

            def try_drop():
                try:
                    admin.drop_token(self.data, WHO, lambda: self.now)
                    return "dropped"
                except SystemExit:
                    return "refused"

            def try_revoke():
                self.g.give_up(r2, ID)
                return "revoked"

            res_drop, res_rev = base.at_once(lambda f: f(), [try_drop, try_revoke])
            self.assertEqual(res_rev, "revoked")
            if res_drop == "refused":
                self.assertIn(WHO, Tokens(self.data / "tokens").names())
            else:
                self.assertNotIn(WHO, Tokens(self.data / "tokens").names())
        # Two concurrent drop-token calls: exactly one succeeds, never leaves corrupt file or stray temp
        write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)

        def once(_):
            try:
                admin.drop_token(self.data, WHO, lambda: self.now)
                return True
            except SystemExit:
                return False

        self.assertEqual(base.at_once(once, range(4)).count(True), 1)
        self.assertEqual(list(self.data.glob("tokens.*.new")), [])

    def test_drop_token_under_a_held_read_tx_succeeds_and_blocks_writers(self):
        """a held SQLite read transaction blocks COMMIT (reproduced), yet drop_token never needs one while it is held, and still blocks writers.

        The reader lets go only after every check, so this does not depend on how long SQLite waits for a lock."""
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        held, release = threading.Event(), threading.Event()

        def hold_reader():
            con = sqlite3.connect(self.g.path, isolation_level=None)
            try:
                con.execute("BEGIN")
                con.execute("SELECT COUNT(*) FROM connections").fetchone()
                held.set()
                release.wait(timeout=60)
            finally:
                con.execute("ROLLBACK")
                con.close()

        reader = threading.Thread(target=hold_reader)
        reader.start()
        try:
            self.assertTrue(held.wait(timeout=5))
            # Reproduce the exact SQLite condition: BEGIN IMMEDIATE + COMMIT fails with database is locked under a held read tx
            probe = sqlite3.connect(self.g.path, timeout=0.1, isolation_level=None)
            try:
                probe.execute("BEGIN IMMEDIATE")
                probe.execute("SELECT COUNT(*) FROM connections").fetchone()
                with self.assertRaises(sqlite3.OperationalError):
                    probe.execute("COMMIT")
            finally:
                if probe.in_transaction:
                    probe.execute("ROLLBACK")
                probe.close()

            # Real drop_token succeeds cleanly without hitting COMMIT lock failure or misreporting state
            admin.drop_token(self.data, WHO, lambda: self.now)
            self.assertNotIn(WHO, Tokens(self.data / "tokens").names())

            # Prove write serialization is preserved while guard_drop holds BEGIN IMMEDIATE
            write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
            blocked = []

            def check_writer_blocked():
                w = sqlite3.connect(self.g.path, timeout=0.1, isolation_level=None)
                try:
                    with self.assertRaises(sqlite3.OperationalError):
                        w.execute("BEGIN IMMEDIATE")
                    blocked.append(True)
                finally:
                    w.close()

            self.g.guard_drop(WHO, lambda: (ID, self.aud), check_writer_blocked)
            self.assertEqual(blocked, [True])
            self.assertTrue(reader.is_alive())  # all of it happened while the read transaction was held
        finally:
            release.set()
            reader.join(timeout=15)

    def test_drop_token_write_lock_timeout_and_rollback_before_drop(self):
        """a >10s held write lock fails closed before touching tokens and accurately reports 'plain token kept' without exposing hashes."""
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        token_hash = hashlib.sha256(HELD.encode()).hexdigest()
        locked, release = threading.Event(), threading.Event()

        def hold_writer():
            con = sqlite3.connect(self.g.path, isolation_level=None)
            try:
                con.execute("BEGIN IMMEDIATE")
                locked.set()
                release.wait(timeout=15)
            finally:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                con.close()

        writer = threading.Thread(target=hold_writer)
        writer.start()
        try:
            self.assertTrue(locked.wait(timeout=5))
            t0 = time.monotonic()
            with self.assertRaises(SystemExit) as ctx:
                admin.drop_token(self.data, WHO, lambda: self.now)
            waited = time.monotonic() - t0
        finally:
            release.set()
            writer.join(timeout=5)

        msg = str(ctx.exception)
        self.assertGreaterEqual(waited, 9.5)
        self.assertIn("plain token kept", msg)
        self.assertIn("OperationalError", msg)
        self.assertNotIn("already removed", msg)
        self.assertNotIn(HELD, msg)
        self.assertNotIn(token_hash, msg)
        self.assertIn(WHO, Tokens(self.data / "tokens").names())

        # Rollback before drop leaves DB unlocked for immediate subsequent writes
        with self.assertRaises(SystemExit):
            with mock.patch("admin.Path.replace", side_effect=OSError("disk full")):
                admin.drop_token(self.data, WHO, lambda: self.now)
        self.assertIn(WHO, Tokens(self.data / "tokens").names())
        self.g.disconnect(WHO)  # succeeds immediately (no leaked transaction/lock)

    def test_drop_token_error_guidance_matches_actual_token_file_state_without_hash_leak(self):
        """error guidance checks actual value-free presence in tokens and distinguishes kept, already removed, and unclear without leaking hashes."""
        _, r1, _ = self.g.connect(WHO, ID, self.aud)
        self.proven(r1)
        token_hash = hashlib.sha256(HELD.encode()).hexdigest()

        # 1. Pre-drop failure -> actual token still present -> reports 'plain token kept'
        with mock.patch("admin.Path.replace", side_effect=OSError("disk full")):
            with self.assertRaises(SystemExit) as ctx:
                admin.drop_token(self.data, WHO, lambda: self.now)
        msg = str(ctx.exception)
        self.assertIn("plain token kept", msg)
        self.assertIn("OSError", msg)
        self.assertNotIn(HELD, msg)
        self.assertNotIn(token_hash, msg)
        self.assertIn(WHO, Tokens(self.data / "tokens").names())

        # 2. Post-drop SQLite failure (e.g., failed COMMIT/ROLLBACK after write_private) -> reports 'plain token already removed'
        real_guard = Grants.guard_drop

        def guard_fail_after_drop(inst, who, expected, action):
            real_guard(inst, who, expected, action)
            raise sqlite3.OperationalError("database is locked")

        with mock.patch.object(Grants, "guard_drop", guard_fail_after_drop):
            with self.assertRaises(SystemExit) as ctx:
                admin.drop_token(self.data, WHO, lambda: self.now)
        msg = str(ctx.exception)
        self.assertIn("plain token already removed", msg)
        self.assertNotIn("plain token kept", msg)
        self.assertIn("OperationalError", msg)
        self.assertNotIn(HELD, msg)
        self.assertNotIn(token_hash, msg)
        self.assertNotIn(WHO, Tokens(self.data / "tokens").names())

        # 3. Indeterminate state (bad mode 0644 or malformed tokens file) -> reports 'plain token state unclear', never leaks hash
        write_private(self.data / "tokens", f"{WHO}:{token_hash}\n")
        os.chmod(self.data / "tokens", 0o644)
        with self.assertRaises(SystemExit) as ctx:
            admin.drop_token(self.data, WHO, lambda: self.now)
        msg = str(ctx.exception)
        self.assertIn("plain token state unclear", msg)
        self.assertNotIn("plain token kept", msg)
        self.assertNotIn("already removed", msg)
        self.assertNotIn(token_hash, msg)

        os.chmod(self.data / "tokens", 0o600)
        write_private(self.data / "tokens", f"malformed:{token_hash}:extra\n")
        with self.assertRaises(SystemExit) as ctx:
            admin.drop_token(self.data, WHO, lambda: self.now)
        msg = str(ctx.exception)
        self.assertIn("plain token state unclear", msg)
        self.assertNotIn(token_hash, msg)
        self.assertNotIn("malformed", msg)

        # 4. Post-drop failure when tokens file also becomes unreadable before inspection -> reports 'plain token state unclear'
        write_private(self.data / "tokens", f"{WHO}:{token_hash}\n")

        def guard_fail_after_drop_and_corrupt_mode(inst, who, expected, action):
            real_guard(inst, who, expected, action)
            os.chmod(self.data / "tokens", 0o644)
            raise sqlite3.OperationalError("database is locked")

        with mock.patch.object(Grants, "guard_drop", guard_fail_after_drop_and_corrupt_mode):
            with self.assertRaises(SystemExit) as ctx:
                admin.drop_token(self.data, WHO, lambda: self.now)
        msg = str(ctx.exception)
        self.assertIn("plain token state unclear", msg)
        self.assertIn("OperationalError", msg)
        self.assertNotIn(token_hash, msg)


class Settings(unittest.TestCase):
    def test_the_entry_says_exactly_which_id_and_which_assistant(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            good = {"base": "https://h.example", "owner": OWNER, "assistants": ["가비서"], "login_check": "http://127.0.0.1:8080/x"}

            def load(entry):
                write_private(data / "oauth.json", json.dumps(good | {"preissued": entry}))
                return oauth.load(data)
            self.assertEqual(load(ENTRY)["preissued"], ENTRY)
            self.assertEqual(load({})["preissued"], {})
            e = ENTRY["Mobile"]
            for bad in (None, [], [e], {"Other": e}, {"lark": e}, {"Mobile": None}, {"Mobile": {"client_id": ID}}, {"Mobile": e | {"redirect_uri": CALLBACK}}, {"Mobile": e | {"client_id": "short"}},
                        {"Mobile": e | {"client_id": ID + "\n"}}, {"Mobile": e | {"client_id": 1}}, {"Mobile": e | {"assistant": ""}}, {"Mobile": e | {"assistant": ["가비서"]}}, {"Mobile": e | {"assistant": "가비서"}}):
                with self.assertRaisesRegex(RuntimeError, "oauth.json"):
                    load(bad)


if __name__ == "__main__":
    unittest.main()
