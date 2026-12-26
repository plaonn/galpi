"""An attached file stays with the registration it was shown to: the same name under another token or app reads nothing until the user shares
it again. Tried against the real server, with made-up files and a stand-in for the Google sign-in; nothing leaves this computer."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from urllib.parse import quote

from admin import Tokens, write_private, hash_password
from files import registration
from grants import ACCESS, GRACE, REFRESH, Grants
from server import make_app, registrations
import test_oauth
import test_server

setUpModule = test_oauth.setUpModule  # nothing may connect anywhere but this computer
NAME, TEXT = "비밀-계획.txt", "made-up words of the file"
AUD = "https://x.example/mcp"


class Marks(unittest.TestCase):
    """What a name stands for, straight from the two files that say who is registered."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.now = Path(folder.name), 1_700_000_000
        self.path = self.data / "oauth.sqlite3"
        self.grants = Grants(self.path, lambda: self.now)  # the clock stands still unless moved: everything is in the same second

    def test_an_oauth_connection_keeps_its_mark_through_refreshes_only(self):
        g = self.grants
        access, refresh, _ = g.connect("elm", "app a", AUD)
        first = g.generation("elm")
        self.assertEqual((bool(first), g.generation_of(access, AUD)), (True, first))
        access, refresh = g.refresh(refresh, "app a")
        self.assertEqual((g.generation("elm"), g.generation_of(access, AUD)), (first, first))
        self.now += ACCESS
        self.assertEqual((g.generation("elm"), g.generation_of(access, AUD)), (first, None))  # an expired access token stands for nothing

        seen = [first]
        other, _, _ = g.connect("elm", "app b", AUD, replace=True)
        seen.append(g.generation("elm"))
        self.assertIsNone(g.generation_of(access, AUD))
        self.assertEqual(g.generation_of(other, AUD), seen[-1])
        g.disconnect("elm")
        self.assertIsNone(g.generation("elm"))
        for client in ("app b", "app b", "app a"):  # again after a disconnect, the same app agreed to once more, and the first one back
            g.connect("elm", client, AUD, replace=True)
            seen.append(g.generation("elm"))
        self.assertEqual(len(set(seen)), len(seen), seen)

    def test_a_connection_that_cannot_be_used_stands_for_nothing(self):
        g = self.grants
        access, refresh, _ = g.connect("elm", "app a", AUD)
        g.give_up(refresh, "app a")  # signed out by the app itself; the connection row stays
        self.assertEqual((g.generation("elm"), "elm" in g.connections()), (None, True))
        access, refresh, _ = g.connect("elm", "app a", AUD)
        g.refresh(refresh, "app a")
        self.now += GRACE + 1
        self.assertIsNone(g.refresh(refresh, "app a"))  # a used token again: taken for a leak, all of them end
        self.assertIsNone(g.generation("elm"))
        g.connect("elm", "app a", AUD)
        self.now += REFRESH
        self.assertIsNone(g.generation("elm"))  # a month unused

    def test_the_version_before_changes_the_mark_too_and_what_was_there_gets_one(self):
        """Its statements as they are, on the same file: a return to it and back must not leave an old mark on a new app."""
        old = self.data / "old.sqlite3"
        with closing(sqlite3.connect(old, isolation_level=None)) as db:
            db.executescript("CREATE TABLE connections(who TEXT PRIMARY KEY, client TEXT NOT NULL UNIQUE, at INTEGER NOT NULL);"
                             "INSERT INTO connections VALUES('elm','app a',1);")
        grants = Grants(old)  # first start of this version
        first = lambda: self.mark(old)
        was = first()
        self.assertEqual((bool(was), first() if Grants(old) else None), (True, was))  # and it stays at every later start
        connect = "INSERT INTO connections VALUES(?,?,?) ON CONFLICT(who) DO UPDATE SET client=excluded.client, at=excluded.at"
        with closing(sqlite3.connect(old, isolation_level=None)) as db:
            db.execute(connect, ("elm", "app a", 1))  # the same app and second once more
            anew = first()
            db.execute("DELETE FROM connections WHERE who='elm'")
            self.assertIsNone(first())
            db.execute(connect, ("elm", "app a", 1))
        self.assertEqual(len({was, anew, first()}), 3)

    def test_after_a_restore_every_connection_gets_a_new_mark_once(self):
        write_private(self.data / "tokens", "")
        write_private(self.data / "oauth.json", json.dumps({"base": "http://localhost:1", "owner": "o@example.com", "assistants": ["elm"],
                                                            "login_check": "http://127.0.0.1:2/oauth2/auth"}))
        grants = Grants(self.path)
        grants.connect("elm", "app a", AUD)
        was = grants.generation("elm")
        make_app(self.data, ["localhost"])  # an ordinary start changes nothing
        self.assertEqual(grants.generation("elm"), was)
        (self.data / "restored").write_bytes(b"")
        make_app(self.data, ["localhost"])
        now = grants.generation("elm")
        self.assertEqual((bool(now), now == was, (self.data / "restored").exists()), (True, False, False))
        make_app(self.data, ["localhost"])
        self.assertEqual(grants.generation("elm"), now)

    def mark(self, path):
        with closing(sqlite3.connect(path)) as db:
            row = db.execute("SELECT generation FROM generations WHERE who='elm'").fetchone()
        return row and row[0]

    def test_a_token_replaced_or_a_name_reused_is_another_registration(self):
        tokens = Tokens(self.data / "tokens")
        of, seen = registrations(tokens, None), []
        for step in ("issued", "replaced", "removed and issued again"):
            if step == "removed and issued again":
                write_private(tokens.path, "")
                self.assertIsNone(of("elm"))
            token = tokens.issue("elm")
            seen.append(of("elm"))
            digest = hashlib.sha256(token.encode()).hexdigest()
            self.assertEqual(seen[-1], registration("token", digest), step)
            self.assertNotIn(digest, seen[-1])
        self.assertEqual(len(set(seen)), 3)
        self.assertIsNone(of("lark"))

        class Both:
            generation = staticmethod(lambda who: "a connection")

        self.assertIsNone(registrations(tokens, Both)("elm"))  # a token and a connection for one name: not clear which
        self.assertEqual(registrations(tokens, Both)("lark"), registration("oauth", "a connection"))


class Served(unittest.TestCase):
    """The real process. Borrows the app's side of the sign-in tests."""

    prepare, start = test_oauth.Live.prepare, test_oauth.Live.start
    register, app, ask, ticket, approve, code, redeem, connect, again, status, call, page = (
        getattr(test_oauth.Live, n) for n in ("register", "app", "ask", "ticket", "approve", "code", "redeem", "connect", "again", "status", "call", "page"))

    def setUp(self):
        test_oauth.Live.setUp(self)
        write_private(self.data / "web-password", hash_password(test_server.PASSWORD))

    def browser(self):
        return test_server.Live.browser(self)

    def post(self, path, **data):
        return self.owner.post("/api/" + path, json=data, headers={"Origin": self.url})

    def attach(self, chat, text="이 파일을 봐 줘"):
        up = self.owner.post("/api/upload/" + chat, content=TEXT.encode(), headers={"Origin": self.url, "Content-Type": "application/octet-stream", "X-File-Name": quote(NAME)})
        if up.status_code != 200:
            return up
        return self.post("say/" + chat, text=text, files=[up.json()["id"]])

    def on_screen(self, chat):
        shown = self.owner.get("/api/chats/" + chat)
        self.assert_no_secrets(shown.text)
        return shown.json()["messages"][0]["files"][0]

    def assert_no_secrets(self, text):
        with closing(sqlite3.connect(self.data / "handoff.sqlite3")) as db:
            marks = [r[0] for r in db.execute("SELECT registration FROM files UNION SELECT registration FROM file_grants")]
        if (self.data / "oauth.sqlite3").exists():
            with closing(sqlite3.connect(self.data / "oauth.sqlite3")) as db:
                marks += [r[0] for r in db.execute("SELECT generation FROM generations")]
        for mark in marks:
            self.assertNotIn(mark, text)

    def reads(self, token, chat):
        told = self.call(token, "read_attachment", file="F-1")
        listed = self.call(token, "list_attachments")
        seen = self.call(token, "read_chat", chat=chat)
        self.assert_no_secrets(json.dumps([told, listed, seen]))
        if isinstance(told, str):  # refused: then nothing else may show it either
            self.assertEqual((told.endswith("읽을 수 있는 첨부가 아닙니다."), listed), (True, {"total": 0, "files": []}))
            self.assertNotIn(NAME, json.dumps(seen, ensure_ascii=False))
            return False
        self.assertEqual((told["name"], listed["total"]), (NAME, 1))
        self.assertIn(NAME, json.dumps(seen, ensure_ascii=False))
        return True

    def test_oauth_refresh_keeps_it_and_another_consent_does_not(self):
        self.owner = self.browser()
        app, pair = self.connect()
        chat = self.call(pair["access_token"], "open_chat", title="첨부 갈래")["id"]
        self.assertEqual(self.attach(chat).status_code, 200)
        self.assertTrue(self.reads(pair["access_token"], chat))
        pair = self.again(app, pair["refresh_token"]).json()
        self.assertTrue(self.reads(pair["access_token"], chat))

        other, second = self.connect(self.app(), replace="yes")  # another app takes the name
        self.assertEqual(self.status(pair["access_token"]), 401)
        self.assertFalse(self.reads(second["access_token"], chat))
        self.assertEqual((self.on_screen(chat)["readers"], self.on_screen(chat)["again"]), ([], ["가비서"]))
        self.assertEqual(self.post("share/F-1", who="가비서", on=True).json()["readers"], ["가비서"])
        self.assertTrue(self.reads(second["access_token"], chat))

        self.page("/connections")
        gone = self.web.post("/connections", data={"who": "가비서"}, headers={"Origin": self.url, "Cookie": f"{test_oauth.COOKIE}=owner"})
        self.assertEqual(gone.status_code, 303, gone.text)
        self.assertEqual(self.status(second["access_token"]), 401)
        self.assertEqual(self.post("share/F-1", who="가비서", on=True).status_code, 409)  # nobody to bind it to
        _, third = self.connect(other)  # the very same app back
        self.assertFalse(self.reads(third["access_token"], chat))
        self.post("share/F-1", who="가비서", on=True)
        self.assertTrue(self.reads(third["access_token"], chat))

        self.web.post("/revoke", data={"token": third["refresh_token"], "client_id": other["client_id"]})  # the app signs itself out
        refused = self.attach(chat)
        self.assertEqual(refused.status_code, 409)
        self.assertIn("확인할 수 없어", refused.json()["message"])
        self.assertEqual(self.on_screen(chat)["readers"], [])
        _, fourth = self.connect(other)
        self.assertFalse(self.reads(fourth["access_token"], chat))
        self.assert_no_secrets((self.data / "log").read_text())

    def test_a_static_token_issued_again_has_to_be_let_again(self):
        self.owner = self.browser()
        chat = self.call(test_oauth.PLAIN, "open_chat", title="첨부 갈래")["id"]
        self.assertEqual(self.attach(chat).status_code, 200)
        self.assertTrue(self.reads(test_oauth.PLAIN, chat))
        token = Tokens(self.data / "tokens").issue("lark")
        self.assertEqual(self.status(test_oauth.PLAIN), 401)
        self.assertFalse(self.reads(token, chat))
        self.assertEqual(self.on_screen(chat)["again"], ["lark"])
        self.post("share/F-1", who="lark", on=True)
        self.assertTrue(self.reads(token, chat))
        other = self.call(token, "my_chats")
        self.assertIn(chat, json.dumps(other))  # the conversation and the rest go by the name, as before


if __name__ == "__main__":
    unittest.main()
