"""What an assistant may read of how others look, and a proposal to change several at once: written only by the owner, all or nothing, and
not at all once anything it was made from has changed. Every name and picture here is made up."""

import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import urlsplit

from starlette.testclient import TestClient

from admin import Tokens, hash_password, write_private
from chat import Chats
from files import registration
from grants import GRACE, REFRESH, Grants
import looks
from looks import Looks, look_registrations, registration_marks
from oauth import OAuth
from server import make_app, registrations
from store import Refused, Store
from test_looks import PASSWORD, chunk, kinds, png, sent
import test_oauth as live
from test_oauth import COOKIE, PLAIN, setUpModule  # noqa: F401 (setUpModule closes the way out here too)

DUAL, HELD = "나비서", "lark-" + "h" * 40  # a name with a token that the one preissued app may also be let in as
MOBILE = {"client_id": "Synthetic_public-id_" + "0" * 12, "redirect_uris": ["https://agent.mobile.example/api/client/oauth/callback"]}


class World(unittest.TestCase):
    """The stores the server makes, with the very files that say who is registered."""

    NAMES = ("alpha", "beta", "gamma", "delta")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.tokens = Tokens(self.data / "tokens")
        for name in self.NAMES:
            self.tokens.issue(name)
        self.store = Store(self.data / "handoff.sqlite3", self.tokens.names)
        self.registered = registrations(self.tokens, None)
        self.chats = Chats(self.store, self.registered)
        self.chats.state()
        self.current = look_registrations(self.tokens)
        self.looks = Looks(self.data / "looks.sqlite3", self.current, registration_marks(self.tokens))

    # as the server does it

    def read(self, names=None):
        rows = self.looks.readable(names or self.store.members(), *self.chats.hiding())
        return {who: {"color": color, "picture": drawn, "seen": seen} for who, color, drawn, seen in rows}

    def change(self, who, **parts):
        return {"assistant": who, "seen": self.read()[who]["seen"]} | parts

    def propose(self, *changes, me="alpha", reason="지어낸 이유", key=None):
        key = key or self.registered(me)
        return self.chats.holding_hiding(lambda hidden, turned: self.looks.propose(
            me, key, list(changes), reason, self.store.members(), hidden, turned, self.registered))

    def apply(self, number):
        return self.chats.holding_hiding(lambda hidden, turned: self.looks.apply(number, hidden, turned, self.registered))

    def waiting(self):
        return self.looks.waiting(*self.chats.hiding(), self.registered)

    def mine(self, me="alpha"):
        return self.looks.mine(me, self.registered(me), *self.chats.hiding(), self.registered)

    def save(self, who, **changes):
        self.looks.save(who, self.current()[who], changes)

    def kept(self):
        """Every look as it is in the file."""
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            return db.execute("SELECT who,registration,color,picture,ident FROM looks ORDER BY who").fetchall()

    def records(self):
        with closing(self.store._connect()) as db:
            return list(db.iterdump())


class Reading(World):
    def test_only_the_looks_of_those_not_hidden(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        self.save("beta", color="#1b7f4b")
        self.save("gamma", color="#7c4dbd", picture=sent(png(rgb=(1, 2, 3))))
        self.chats.hide("gamma", True)
        out = self.read()
        self.assertEqual(sorted(out), ["alpha", "beta", "delta"])
        self.assertEqual((out["alpha"]["color"], kinds(out["alpha"]["picture"])), ("#c0396b", [b"IHDR", b"IDAT", b"IEND"]))
        self.assertEqual((out["beta"]["color"], out["beta"]["picture"]), ("#1b7f4b", None))
        self.assertEqual((out["delta"]["color"], out["delta"]["picture"], bool(out["delta"]["seen"])), (None, None, True))
        self.chats.hide("gamma", False)
        self.assertEqual(self.read()["gamma"]["color"], "#7c4dbd")  # the picture set before all this is still there

    def test_nothing_of_an_earlier_registration_is_read(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        self.tokens.issue("alpha")
        self.assertEqual((self.read()["alpha"]["color"], self.read()["alpha"]["picture"]), (None, None))

    def test_reading_writes_nothing_and_makes_no_file(self):
        before = self.records()
        self.assertEqual(self.read()["alpha"]["color"], None)
        self.assertEqual(self.mine(), [])
        self.assertEqual(self.waiting(), [])
        self.assertFalse((self.data / "looks.sqlite3").exists())
        self.assertEqual(self.records(), before)


class Proposing(World):
    def test_a_proposal_changes_nothing_until_the_owner_applies_all_of_it(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        self.save("beta", color="#1b7f4b", picture=sent(png(rgb=(4, 5, 6))))
        self.save("delta", color="#8a5a2b")
        before, records, shown = self.kept(), self.records(), self.looks.shown()
        made = self.propose(self.change("alpha", color="#1F6FD6"), self.change("beta", picture=""),
                            self.change("gamma", color="#0f7c8c", picture=sent(png(rgb=(7, 8, 9)))))
        self.assertEqual((made["created"], made["status"], made["assistants"]), (True, "pending", ["alpha", "beta", "gamma"]))
        self.assertEqual((self.kept(), self.looks.shown(), self.records()), (before, shown, records))
        [waits] = self.waiting()
        self.assertEqual((waits["by"], waits["reason"], waits["ready"]), ("alpha", "지어낸 이유", True))
        preview = {c["who"]: c for c in waits["changes"]}
        self.assertEqual([preview[n]["what"] for n in ("alpha", "beta", "gamma")], [["색 바꿈"], ["그림 빼기"], ["색 바꿈", "그림 넣기"]])
        self.assertEqual(preview["alpha"]["before"], shown["alpha"])
        self.assertIsNone(preview["gamma"]["before"])
        proposed = preview["gamma"]["after"]["picture"].removeprefix("/look/")
        self.assertEqual(kinds(self.looks.image(proposed)), [b"IHDR", b"IDAT", b"IEND"])

        self.apply(made["proposal"])
        after = self.looks.shown()
        for name in ("alpha", "beta", "gamma"):
            self.assertEqual(after[name], preview[name]["after"], name)  # what was shown is what was written
        self.assertEqual(after["delta"], shown["delta"])
        self.assertEqual(self.looks.image(after["alpha"]["picture"][6:]), before[0][3])  # a part left out stays, byte for byte
        self.assertEqual(after["alpha"]["picture"], shown["alpha"]["picture"])
        self.assertEqual((self.waiting(), self.mine()[0]["status"], self.records()), ([], "applied", records))

    def test_taking_both_away_takes_the_row_out(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        made = self.propose(self.change("alpha", color="", picture=""))
        self.assertIsNone(self.waiting()[0]["changes"][0]["after"])
        self.apply(made["proposal"])
        self.assertEqual((self.kept(), self.looks.shown()), ([], {}))

    def test_one_that_cannot_be_leaves_no_proposal(self):
        self.save("alpha", color="#c0396b")
        self.chats.hide("delta", True)
        good = lambda: self.change("alpha", color="#000000")
        beta = lambda **parts: self.change("beta", **parts)
        oversized = png(before=[chunk(b"teXt", bytes(1000)) for _ in range(60)])
        bad = {
            "hidden": {"assistant": "delta", "seen": "x", "color": "#000000"}, "nobody": {"assistant": "nobody", "seen": "x", "color": "#000000"},
            "the owner": {"assistant": "user", "seen": "x", "color": "#000000"}, "a path": {"assistant": "../alpha", "seen": "x", "color": "#000000"},
            "no seen": beta(color="#000000") | {"seen": ""}, "another's seen": beta(color="#000000") | {"seen": self.read()["gamma"]["seen"]},
            "a css injection": beta(color="#000000;x:url(//x)"), "a word": beta(color="red"), "svg": beta(picture=sent(b"<svg onload='x()'/>")),
            "not base64": beta(picture="!!"), "a data url": beta(picture="data:image/png;base64," + sent(png())),
            "another size": beta(picture=sent(png(95, 96))), "too large a file": beta(picture=sent(oversized)),
            "a bomb": beta(picture=sent(looks.PNG + png()[8:33] + chunk(b"IDAT", __import__("zlib").compress(bytes(30_000_000))) + chunk(b"IEND", b""))),
            "nothing to change": beta(), "the same as now": beta(color=""), "twice": good(),
        }
        for name, change in bad.items():
            with self.subTest(name), self.assertRaises(Refused):
                self.propose(good(), change)
        for changes in ([], [good()] * 51):
            with self.subTest(len(changes)), self.assertRaises(Refused):
                self.propose(*changes)
        with self.assertRaises(Refused):
            self.propose(good(), reason="가" * 201)
        self.assertEqual((self.waiting(), self.mine()), ([], []))

    def test_a_hidden_one_is_refused_in_the_same_words_as_an_unknown_one(self):
        self.chats.hide("delta", True)
        told = []
        for who in ("delta", "nobody"):
            with self.assertRaises(Refused) as refused:
                self.propose({"assistant": who, "seen": "x", "color": "#000000"})
            told.append(str(refused.exception).replace(who, "?"))
        self.assertEqual(told[0], told[1])

    def test_only_one_who_is_clearly_registered_proposes(self):
        with self.assertRaisesRegex(Refused, "내 연결"):
            self.propose(self.change("beta", color="#000000"), key=registration("token", "f" * 64))
        with self.assertRaisesRegex(Refused, "내 연결"):
            self.chats.holding_hiding(lambda hidden, turned: self.looks.propose(
                "alpha", None, [self.change("beta", color="#000000")], "", self.store.members(), hidden, turned, self.registered))

    def test_only_the_pixels_of_a_proposed_picture_are_kept(self):
        made = self.propose(self.change("beta", picture=sent(png(before=[chunk(b"tEXt", b"Author\0made-up person")]))))
        self.assertNotIn(b"made-up person", (self.data / "looks.sqlite3").read_bytes())
        self.apply(made["proposal"])
        self.assertEqual(kinds(self.kept()[0][3]), [b"IHDR", b"IDAT", b"IEND"])


class SinceThen(World):
    """Anything a proposal was made from changes: none of it is written, then or later."""

    def arranged(self):
        self.save("alpha", color="#c0396b")
        self.save("beta", color="#1b7f4b", picture=sent(png()))
        return self.propose(self.change("beta", color="#000000"), self.change("gamma", color="#111111"), me="alpha")["proposal"]

    def refused(self, number, after):
        self.assertEqual([p["ready"] for p in self.waiting()], [False])
        self.assertEqual(self.mine()[0]["status"] if self.mine() else "stale", "stale")
        with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
            self.apply(number)
        self.assertEqual(self.kept(), after)
        self.assertEqual(self.waiting(), [])
        with self.assertRaisesRegex(Refused, "이미 처리됐거나"):
            self.apply(number)
        self.assertEqual(self.kept(), after)

    def test_each_kind_of_change(self):
        def forget_token(name):
            names = self.tokens.load()
            names.pop(name)
            write_private(self.tokens.path, "".join(f"{n}:{d}\n" for n, d in names.items()))

        def turned_back(who, **first):
            now = self.looks.shown().get(who, {}).get("color")
            self.save(who, **first)
            self.save(who, color=now)

        happenings = {
            "a new token": lambda: self.tokens.issue("gamma"),
            "a connection taken away": lambda: forget_token("gamma"),
            "a colour": lambda: self.save("gamma", color="#222222"),
            "a picture": lambda: self.save("beta", picture=sent(png(rgb=(3, 3, 3)))),
            "the other part of one": lambda: self.save("beta", picture=None),
            "a reset": lambda: self.looks.reset("beta"),
            "changed and changed back": lambda: turned_back("beta", color="#222222"),
            "set and taken away again": lambda: (self.save("gamma", color="#222222"), self.looks.reset("gamma")),
            "hidden": lambda: self.chats.hide("gamma", True),
            "hidden and shown again": lambda: (self.chats.hide("beta", True), self.chats.hide("beta", False)),
            "the proposer registered anew": lambda: self.tokens.issue("alpha"),
        }
        for name, happen in happenings.items():
            with self.subTest(name):
                self.setUp()
                number = self.arranged()
                happen()
                self.refused(number, self.kept())

    def test_what_has_nothing_to_do_with_it_does_not_end_it(self):
        number = self.arranged()
        self.save("delta", color="#222222")
        self.save("alpha", color="#333333")  # the proposer's own look is not one of its targets
        self.save("beta", color="#1b7f4b")  # saved again as it was
        self.looks.reset("gamma")  # nothing to take away
        self.chats.hide("delta", True)
        self.chats.hide("beta", False)  # was not hidden
        self.assertTrue(self.waiting()[0]["ready"])
        self.apply(number)
        self.assertEqual(self.looks.shown()["beta"]["color"], "#000000")
        self.assertEqual(self.looks.shown()["gamma"]["color"], "#111111")

    def test_nothing_of_an_earlier_registration_comes_along(self):
        self.save("beta", color="#1b7f4b", picture=sent(png()))
        self.tokens.issue("beta")
        made = self.propose(self.change("beta", color="#000000"))
        self.apply(made["proposal"])
        self.assertEqual(self.looks.shown()["beta"]["picture"], None)

    def test_a_failure_in_the_middle_writes_none_of_it(self):
        number = self.arranged()
        before = self.kept()
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            db.execute("CREATE TRIGGER fails BEFORE INSERT ON looks WHEN new.who='gamma' BEGIN SELECT RAISE(ABORT, 'made up'); END")
            db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply(number)  # beta is written first, then this
        self.assertEqual((self.kept(), self.waiting()[0]["ready"]), (before, True))
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            db.execute("DROP TRIGGER fails")
        self.apply(number)
        self.assertEqual(self.looks.shown()["gamma"]["color"], "#111111")

    def test_two_presses_at_once_apply_it_once(self):
        number = self.arranged()
        start, told = threading.Barrier(4), []

        def press():
            start.wait(10)
            try:
                self.apply(number)
                told.append("applied")
            except Refused:
                told.append("refused")

        threads = [threading.Thread(target=press) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(told), ["applied", "refused", "refused", "refused"])
        self.assertEqual(self.mine()[0]["status"], "applied")

    def test_hiding_waits_until_applying_is_done(self):
        number = self.arranged()
        inside, go_on, read = threading.Event(), threading.Event(), self.looks.registrations

        def slow():
            if threading.current_thread().name == "applying" and not inside.is_set():
                inside.set()
                go_on.wait(10)
            return read()

        self.looks.registrations = slow
        applying = threading.Thread(name="applying", target=self.apply, args=(number,))
        applying.start()
        self.assertTrue(inside.wait(10))
        hiding = threading.Thread(target=self.chats.hide, args=("gamma", True))
        hiding.start()
        hiding.join(0.5)
        self.assertTrue(hiding.is_alive())  # nobody is hidden between the check and the write
        go_on.set()
        applying.join(10)
        hiding.join(20)
        self.assertEqual(self.looks.shown()["gamma"]["color"], "#111111")
        self.assertEqual(self.chats.hiding()[0], {"gamma"})


class Again(World):
    def test_the_same_request_is_the_same_proposal_whatever_became_of_it(self):
        change = self.change("beta", color="#000000")
        first = self.propose(change)
        self.assertEqual(self.propose(dict(change))["proposal"], first["proposal"])
        self.assertFalse(self.propose(dict(change))["created"])
        self.apply(first["proposal"])
        self.save("beta", color="#222222")
        again = self.propose(dict(change))
        self.assertEqual((again["proposal"], again["status"], again["created"]), (first["proposal"], "applied", False))
        self.assertEqual(self.looks.shown()["beta"]["color"], "#222222")  # sent again, it does not put anything back
        self.assertEqual(self.waiting(), [])

        second = self.propose(self.change("beta", color="#333333"))
        self.looks.dismiss(second["proposal"])
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            asked = db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
        self.assertEqual(self.propose(self.change("beta", color="#333333"))["status"], "dismissed")  # turned down is turned down
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0], asked)

    def test_a_new_one_takes_the_place_of_the_one_that_waits_and_only_of_ones_own(self):
        others = self.propose(self.change("delta", color="#444444"), me="beta")
        first, wanted = self.propose(self.change("gamma", color="#000000")), self.change("gamma", color="#111111")
        second = self.propose(wanted)
        self.assertEqual([p["proposal"] for p in self.waiting()], [others["proposal"], second["proposal"]])
        self.assertEqual([p["status"] for p in self.mine()], ["pending", "replaced"])
        self.assertEqual([p["proposal"] for p in self.mine("beta")], [others["proposal"]])  # nobody reads another's
        with self.assertRaisesRegex(Refused, "새 제안으로"):
            self.apply(first["proposal"])
        late = self.propose(self.change("gamma", color="#000000"))  # the first one, sent again, stays what became of it
        self.assertEqual((late["proposal"], late["status"], late["created"]), (first["proposal"], "replaced", False))
        self.assertEqual([p["proposal"] for p in self.waiting()], [others["proposal"], second["proposal"]])

    def test_the_same_words_from_another_are_another_proposal(self):
        change = self.change("gamma", color="#000000")
        first, other = self.propose(change, me="alpha"), self.propose(dict(change), me="beta")
        self.assertNotEqual(first["proposal"], other["proposal"])
        self.apply(first["proposal"])
        self.assertEqual([p["ready"] for p in self.waiting()], [False])  # what the other was made from has changed

    def test_a_name_registered_anew_has_no_proposals(self):
        self.propose(self.change("gamma", color="#000000"))
        self.tokens.issue("alpha")
        self.assertEqual(self.mine(), [])

    def test_what_no_longer_waits_leaves_no_picture_and_the_oldest_are_forgotten(self):
        pictures = []
        for n in range(14):
            made = self.propose(self.change("gamma", picture=sent(png(rgb=(n, 100, 200)))))
            pictures.append(looks.picture(png(rgb=(n, 100, 200))))
            if n % 2:
                self.looks.dismiss(made["proposal"])
        left = (self.data / "looks.sqlite3").read_bytes()
        self.assertEqual([p[33:-12] in left for p in pictures], [False] * 14)
        self.assertLessEqual(len(self.mine()), 10)

    def test_a_file_from_before_gets_the_new_tables_and_keeps_every_look(self):
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:  # as the version before made it
            db.execute("CREATE TABLE looks(who TEXT PRIMARY KEY, registration TEXT NOT NULL, color TEXT, picture BLOB, ident TEXT UNIQUE)")
            db.execute("INSERT INTO looks VALUES('alpha',?,?,?,?)", (self.current()["alpha"], "#c0396b", looks.picture(png()), "a" * 32))
            db.commit()
        before = self.kept()
        self.assertEqual(self.read()["alpha"]["picture"], looks.picture(png()))
        self.assertEqual((self.looks.shown()["alpha"]["picture"], self.kept()), ("/look/" + "a" * 32, before))
        made = self.propose(self.change("beta", color="#000000"))
        self.apply(made["proposal"])
        self.assertEqual(self.kept()[0], before[0])


class WentAndCameBack(World):
    """A registration says what a name stands for now, so it can come again. What waits to be applied must not come again with it."""

    def setUp(self):
        super().setUp()
        self.now = 1_700_000_000
        self.grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        oauth = OAuth({"base": "https://testserver", "owner": "o@example.com", "assistants": ["elm"], "login_check": "http://127.0.0.1:1",
                       "preissued": {"Mobile": {"client_id": MOBILE["client_id"], "assistant": "beta"}}},
                      self.grants.path, self.tokens, clock=lambda: self.now)
        oauth.aud = "aud"
        self.store = Store(self.data / "handoff.sqlite3", lambda: self.tokens.names() | oauth.names())
        self.registered = registrations(self.tokens, oauth)
        self.chats = Chats(self.store, self.registered)
        self.current = look_registrations(self.tokens, oauth)
        self.looks = Looks(self.data / "looks.sqlite3", self.current, registration_marks(self.tokens, oauth))

    def let_in(self):
        """beta has a token, and the preissued app is let in as beta: two registrations, which is none."""
        before = self.current()["beta"]
        pair = self.grants.connect("beta", MOBILE["client_id"], "aud")
        self.assertNotIn("beta", self.current())
        return before, pair

    def assert_stale(self, number):
        self.assertEqual(([p["ready"] for p in self.waiting()], self.mine()[0]["status"]), ([False], "stale"))
        with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
            self.apply(number)
        self.assertEqual(self.looks.shown(), {})

    def test_every_way_the_second_registration_ends(self):
        def refresh_used_again(pair):
            self.grants.refresh(pair[1], MOBILE["client_id"])
            self.now += GRACE + 1
            self.assertIsNone(self.grants.refresh(pair[1], MOBILE["client_id"]))

        def run_out(pair):
            self.now += REFRESH + 1

        for name, end in {"disconnected": lambda pair: self.grants.disconnect("beta"),
                          "signed out": lambda pair: self.grants.give_up(pair[0], MOBILE["client_id"]),
                          "a used refresh token": refresh_used_again, "run out": run_out}.items():
            for who in ("target", "proposer"):
                with self.subTest(name, who=who):
                    self.setUp()
                    number = self.propose(self.change("beta" if who == "target" else "gamma", color="#000000"),
                                          me="alpha" if who == "target" else "beta")["proposal"]
                    before, pair = self.let_in()  # and nothing is read while it is so
                    end(pair)
                    self.assertEqual(self.current()["beta"], before)
                    if who == "proposer":
                        self.assertEqual(self.mine("beta")[0]["status"], "stale")
                        with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
                            self.apply(number)
                        self.assertEqual(self.looks.shown(), {})
                    else:
                        self.assert_stale(number)

    def test_a_token_that_was_there_for_a_while(self):
        """A name that is signed in gets a token line and loses it again, as when the file is edited: it is the same connection as before."""
        self.grants.register("app a", {})
        self.grants.connect("elm", "app a", "aud")
        number = self.propose(self.change("elm", color="#000000"))["proposal"]
        kept, before = (self.data / "tokens").read_text(), self.current()["elm"]
        write_private(self.data / "tokens", kept + f"elm:{'0' * 64}\n")
        write_private(self.data / "tokens", kept)
        self.assertEqual(self.current()["elm"], before)
        self.assert_stale(number)

    def test_the_token_file_written_again_for_another_name_ends_it_too(self):
        """The file keeps no history of a name, so any writing of it closes what waits."""
        number = self.propose(self.change("gamma", color="#000000"))["proposal"]
        self.tokens.issue("delta")
        self.assert_stale(number)

    def test_a_consent_for_another_name_does_not_end_it(self):
        self.grants.register("app a", {})
        number = self.propose(self.change("gamma", color="#000000"))["proposal"]
        self.grants.connect("elm", "app a", "aud")
        self.let_in()
        self.apply(number)

    def test_a_file_of_connections_made_anew_has_another_mark(self):
        number = self.propose(self.change("beta", color="#000000"))["proposal"]
        self.let_in()
        self.grants.path.unlink()
        Grants(self.grants.path, lambda: self.now)
        self.assert_stale(number)

    def test_what_changes_while_it_is_applied(self):
        """Before the marks are read it ends the proposal. After, it is a change that came after the applying."""
        for when in ("before", "after"):
            with self.subTest(when):
                self.setUp()
                number = self.propose(self.change("beta", color="#000000"))["proposal"]
                before = self.current()["beta"]

                def change():
                    self.let_in()
                    self.grants.disconnect("beta")

                real_marks, real_write = self.looks.marks, Looks._write
                if when == "before":  # between the reading of the registrations and that of the marks
                    with mock.patch.object(self.looks, "marks", lambda: change() or real_marks()):
                        self.assert_refused(number)
                    self.assertEqual(self.looks.shown(), {})
                else:
                    with mock.patch.object(Looks, "_write", staticmethod(lambda *a: change() or real_write(*a))):
                        self.apply(number)
                    self.assertEqual((self.current()["beta"], self.looks.shown()["beta"]["color"]), (before, "#000000"))

    def assert_refused(self, number):
        with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
            self.apply(number)

    def test_the_look_itself_is_shown_again_with_the_old_registration(self):
        self.save("beta", color="#222222")
        self.let_in()
        self.assertEqual(self.looks.shown(), {})
        self.grants.disconnect("beta")
        self.assertEqual(self.looks.shown()["beta"]["color"], "#222222")

    def test_registrations_that_cannot_be_read_apply_nothing_and_close_nothing(self):
        number = self.propose(self.change("beta", color="#000000"))["proposal"]
        for broken in ("registrations", "marks"):
            with self.subTest(broken), mock.patch.object(self.looks, broken, mock.Mock(side_effect=sqlite3.OperationalError("locked"))):
                with self.assertRaisesRegex(Refused, "잠시 뒤"):
                    self.apply(number)
                self.assertEqual((self.mine()[0]["status"], [p["ready"] for p in self.waiting()]), ("pending", [False]))
        self.assertEqual(self.looks.shown(), {})
        self.apply(number)

    def test_hiding_the_one_who_proposed_changes_nothing_about_it(self):
        """What is hidden is left out as a target and from what is read; who asked is not one of those."""
        number = self.propose(self.change("beta", color="#000000"))["proposal"]
        self.chats.hide("alpha", True)
        self.assertTrue(self.waiting()[0]["ready"])
        self.apply(number)

    def test_a_hiding_that_fails_leaves_neither_the_hiding_nor_its_count(self):
        number = self.propose(self.change("beta", color="#000000"))["proposal"]
        with closing(self.store._connect()) as db:
            db.execute("CREATE TRIGGER made_to_fail AFTER INSERT ON hidden_turns BEGIN SELECT RAISE(ABORT, 'made to fail'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.chats.hide("beta", True)
        self.assertEqual(self.chats.hiding(), (set(), {}))
        self.apply(number)

    def test_the_counts_only_go_up_however_the_row_is_written(self):
        counts = []
        self.save("gamma", color="#000000")  # the file and its triggers are there
        for color in ("#000001", "#000002", "#000001"):
            with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db, db:  # as the program before this one saved
                db.execute("INSERT OR REPLACE INTO looks(who,registration,color,picture,ident) VALUES('beta','r',?,NULL,NULL)", (color,))
                counts.append(db.execute("SELECT n FROM revisions WHERE who='beta'").fetchone()[0])
        self.assertEqual(counts, [1, 2, 3])


class BothWays(live.Live):
    """The real server, its real sign-in and its real endpoint. A preissued app may be let in as a name that has a token: the name then has
    two registrations, which is none, and when the app goes it has the very registration it had before."""

    def prepare(self):
        with open(self.data / "tokens", "a") as f:
            f.write(f"{DUAL}:{hashlib.sha256(HELD.encode()).hexdigest()}\n")
        settings = json.loads((self.data / "oauth.json").read_text())
        write_private(self.data / "oauth.json", json.dumps(settings | {"preissued": {"Mobile": {"client_id": MOBILE["client_id"], "assistant": DUAL}}}))
        write_private(self.data / "web-password", hash_password(PASSWORD))

    def setUp(self):
        super().setUp()
        signed = self.web.post("/login", data={"password": PASSWORD})
        self.session = signed.headers["set-cookie"].split(";")[0]
        self.web.cookies.clear()

    def tool(self, token, name, **arguments):
        got = self.web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})
        self.assertEqual(got.status_code, 200, got.text)
        return got.json()["result"]

    def propose(self, token, *targets, reason="지어낸 이유"):
        seen = {a["assistant"]: a.get("seen") for a in json.loads(self.tool(token, "read_looks")["content"][0]["text"])["assistants"]}
        result = self.tool(token, "propose_looks", changes=[{"assistant": who, "seen": seen[who], "color": "#1f6fd6"} for who in targets], reason=reason)
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    def press(self, path, **body):
        return self.web.post("/api/" + path, content=json.dumps(body), headers={"Origin": self.url, "Content-Type": "application/json", "Cookie": self.session})

    def screen(self, path="state"):
        return self.web.get("/api/" + path, headers={"Cookie": self.session}).json()

    def let_in(self):
        answer = self.redeem(MOBILE, *self.signed_back(DUAL))
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def signed_back(self, who):
        verifier, challenge = live.pkce()
        answered = self.approve(self.ticket(MOBILE, challenge), who)
        self.assertEqual(answered.status_code, 200, answered.text)
        return answered.headers["refresh"].split("code=")[1].split("&")[0], verifier

    def disconnect(self, pair):
        self.assertEqual(self.web.post("/connections", data={"who": DUAL}, headers={"Origin": self.url, "Cookie": f"{COOKIE}=owner"}).status_code, 303)

    def sign_out(self, pair):
        self.assertEqual(self.web.post("/revoke", data={"token": pair["refresh_token"], "client_id": MOBILE["client_id"]}).status_code, 200)

    def assert_ended(self, proposer, made):
        refused = self.press(f"apply_looks/{made['proposal']}")
        self.assertEqual((refused.status_code, self.screen()["looks"]), (409, {}), refused.text)
        [told] = [p for p in json.loads(self.tool(proposer, "read_looks")["content"][0]["text"])["proposals"] if p["proposal"] == made["proposal"]]
        self.assertEqual(told["status"], "stale")

    def test_a_target_that_had_two_registrations_and_has_the_old_one_again(self):
        for leave in (self.disconnect, self.sign_out):  # nothing is read in between: the change is not one somebody has to have seen
            with self.subTest(leave.__name__):
                made = self.propose(PLAIN, DUAL, "lark", reason=leave.__name__)
                leave(self.let_in())
                self.assert_ended(PLAIN, made)
                again = self.propose(PLAIN, DUAL, "lark", reason=leave.__name__ + " 다시")  # read anew, it can be proposed anew
                self.assertEqual(again["status"], "pending")

    def test_a_proposer_that_had_two_registrations_and_has_the_old_one_again(self):
        made = self.propose(HELD, "lark")
        self.sign_out(self.let_in())
        self.assert_ended(HELD, made)

    def test_hiding_and_showing_while_the_appearance_file_cannot_be_written(self):
        made = self.propose(PLAIN, "lark")
        path = self.data / "looks.sqlite3"
        path.chmod(0o400)
        try:
            for hidden in (True, False):  # hiding itself does not depend on that file
                self.assertEqual(self.press("hide/lark", hidden=hidden).status_code, 200)
        finally:
            path.chmod(0o600)
        self.assert_ended(PLAIN, made)


for name in [n for n in dir(live.Live) if n.startswith("test_")]:  # its own tests run where they are
    setattr(BothWays, name, None)


class Served(unittest.TestCase):
    """Through the two doors there are: the assistants' endpoint with a token, and the owner's page with a session."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        tokens = Tokens(self.data / "tokens")
        self.keys = {name: tokens.issue(name) for name in ("alpha", "beta", "gamma")}
        write_private(self.data / "web-password", hash_password(PASSWORD))
        store = Store(self.data / "handoff.sqlite3", lambda: set(self.keys))
        Chats(store).state()
        self.app = make_app(self.data, ["testserver"])
        self.client = TestClient(self.app, base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.owner = TestClient(self.app, base_url="https://testserver")
        self.assertEqual(self.owner.post("/login", data={"password": PASSWORD}, follow_redirects=False).status_code, 303)

    def tool(self, who, name, **arguments):
        got = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                               headers={"Authorization": f"Bearer {self.keys[who]}", "Accept": "application/json, text/event-stream"})
        return got.json()["result"]

    def looked(self, who="alpha"):
        result = self.tool(who, "read_looks")
        self.assertFalse(result.get("isError"), result)
        told = json.loads(result["content"][0]["text"])
        told["seen"] = {a["assistant"]: a.get("seen") for a in told["assistants"]}
        told["pictures"] = {result["content"][i]["text"].removesuffix("의 그림"): base64.b64decode(result["content"][i + 1]["data"])
                            for i in range(1, len(result["content"]), 2)}
        return told

    def press(self, path, client=None, body=None, **headers):
        return (client or self.owner).post("/api/" + path, content=json.dumps(body or {}),
                                           headers={"Origin": "https://testserver", "Content-Type": "application/json"} | headers)

    def state(self):
        return self.owner.get("/api/state").json()

    def put(self, who, **changes):
        mine = {r["who"]: r for r in self.owner.get("/api/looks").json()["looks"]}[who]["registration"]
        self.assertEqual(self.press("looks", body={"who": who, "registration": mine} | changes).status_code, 200)

    def test_read_propose_preview_and_apply(self):
        self.put("beta", color="#c0396b", picture=sent(png()))
        told = self.looked()
        self.assertEqual([a["assistant"] for a in told["assistants"]], ["alpha", "beta", "gamma"])
        self.assertEqual(set(told["assistants"][1]), {"assistant", "color", "picture", "changeable", "seen"})  # nothing else is told of anyone
        self.assertEqual((kinds(told["pictures"]["beta"]), list(told["pictures"])), ([b"IHDR", b"IDAT", b"IEND"], ["beta"]))
        changes = [{"assistant": "beta", "seen": told["seen"]["beta"], "color": "#1f6fd6"},
                   {"assistant": "gamma", "seen": told["seen"]["gamma"], "picture": sent(png(rgb=(1, 2, 3)))}]
        made = json.loads(self.tool("alpha", "propose_looks", changes=changes, reason="맞춰 보기")["content"][0]["text"])
        self.assertEqual((made["created"], made["status"]), (True, "pending"))
        self.assertEqual(self.state()["looks"]["beta"]["color"], "#c0396b")
        self.assertEqual(self.state()["look_proposals"], 1)

        [waits] = self.owner.get("/api/looks").json()["proposals"]
        proposed = {c["who"]: c["after"] for c in waits["changes"]}
        address = proposed["gamma"]["picture"]
        self.assertEqual(self.owner.get(address).status_code, 200)
        nobody = TestClient(self.app, base_url="https://testserver")
        bearer = {"Authorization": f"Bearer {self.keys['alpha']}"}
        for headers in ({}, bearer):
            self.assertEqual(nobody.get(address, headers=headers).status_code, 401)
            for path in (f"apply_looks/{made['proposal']}", f"dismiss_looks/{made['proposal']}"):
                self.assertEqual(self.press(path, nobody, **headers).status_code, 401, path)
        self.assertEqual(self.press(f"apply_looks/{made['proposal']}", Origin="https://evil.example").status_code, 403)
        self.assertEqual(self.press(f"apply_looks/{made['proposal']}", **{"Content-Type": "text/plain"}).status_code, 403)
        self.assertEqual(self.owner.get(f"/api/apply_looks/{made['proposal']}").status_code, 404)
        for wrong, status in (("apply_looks/x", 400), ("apply_looks/999", 409), ("apply_looks/999999999999999999999999", 400)):
            self.assertEqual(self.press(wrong).status_code, status, wrong)
        self.assertEqual(self.state()["looks"]["beta"]["color"], "#c0396b")

        version = self.owner.get("/api/wait").json()["v"]
        self.assertEqual(self.press(f"apply_looks/{made['proposal']}").status_code, 200)
        self.assertNotEqual(self.owner.get("/api/wait").json()["v"], version)
        state = self.state()
        self.assertEqual((state["looks"]["beta"], state["looks"]["gamma"], state["look_proposals"]), (proposed["beta"], proposed["gamma"], 0))
        self.assertEqual(self.press(f"apply_looks/{made['proposal']}").status_code, 409)
        self.assertEqual(self.looked()["proposals"][0]["status"], "applied")
        self.assertEqual(self.looked("beta")["proposals"], [])

    def test_hiding_on_the_screen_ends_it(self):
        told = self.looked()
        made = json.loads(self.tool("alpha", "propose_looks", changes=[{"assistant": n, "seen": told["seen"][n], "color": "#1f6fd6"}
                                                                       for n in ("beta", "gamma")])["content"][0]["text"])
        self.assertEqual(self.press("hide/gamma", body={"hidden": True}).status_code, 200)
        self.assertEqual([a["assistant"] for a in self.looked()["assistants"]], ["alpha", "beta"])
        self.assertEqual(self.state()["look_proposals"], 0)
        self.assertEqual(self.press("hide/gamma", body={"hidden": False}).status_code, 200)
        refused = self.press(f"apply_looks/{made['proposal']}")
        self.assertEqual((refused.status_code, self.state()["looks"]), (409, {}))
        self.assertEqual(self.looked()["proposals"][0]["status"], "stale")

    def test_the_owner_turns_one_down(self):
        told = self.looked()
        made = json.loads(self.tool("alpha", "propose_looks", changes=[{"assistant": "beta", "seen": told["seen"]["beta"], "color": "#1f6fd6"}])["content"][0]["text"])
        self.assertEqual(self.press(f"dismiss_looks/{made['proposal']}").status_code, 200)
        self.assertEqual((self.state()["looks"], self.state()["look_proposals"], self.looked()["proposals"][0]["status"]), ({}, 0, "dismissed"))

    def test_one_hidden_while_the_looks_are_read_is_left_out(self):
        self.put("beta", color="#c0396b")
        store, real = Store(self.data / "handoff.sqlite3", lambda: set(self.keys)), Looks.readable
        for shown_again in (False, True):
            def meanwhile(looks_, *args):
                self.assertEqual(self.press("hide/beta", body={"hidden": True}).status_code, 200)
                self.put("beta", color="#123456", picture=sent(png()))  # set for one that is out of sight
                if shown_again:
                    self.assertEqual(self.press("hide/beta", body={"hidden": False}).status_code, 200)
                return real(looks_, *args)

            with self.subTest(shown_again=shown_again), mock.patch.object(Looks, "readable", meanwhile):
                result = self.tool("alpha", "read_looks")
                told = json.loads(result["content"][0]["text"])
                self.assertEqual(([a["assistant"] for a in told["assistants"]], len(result["content"])), (["alpha", "gamma"], 1))
            self.press("hide/beta", body={"hidden": False})

    def test_a_late_copy_of_an_earlier_request_does_not_take_the_later_ones_place(self):
        seen = self.looked()["seen"]["beta"]
        a, b = ({"changes": [{"assistant": "beta", "seen": seen, "color": color}], "reason": "지어낸 이유"} for color in ("#111111", "#222222"))
        ask = lambda arguments: json.loads(self.tool("alpha", "propose_looks", **arguments)["content"][0]["text"])
        first, second = ask(a), ask(b)
        late = ask(a)
        self.assertEqual((late["proposal"], late["status"], late["created"]), (first["proposal"], "replaced", False))
        self.assertEqual([p["proposal"] for p in self.owner.get("/api/looks").json()["proposals"]], [second["proposal"]])
        anew = ask(a | {"reason": "처음 것으로 다시"})  # meant again, it is said anew
        self.assertEqual((anew["status"], anew["created"]), ("pending", True))

    def test_what_an_earlier_program_changed_and_changed_back_is_counted(self):
        self.put("beta", color="#c0396b")
        for name, statements, path in (
                ("the look", ["UPDATE looks SET color='#000000' WHERE who='beta'", "UPDATE looks SET color='#c0396b' WHERE who='beta'"], "looks.sqlite3"),
                ("hiding", ["INSERT INTO hidden_assistants VALUES('beta',0)", "DELETE FROM hidden_assistants WHERE who='beta'"], "handoff.sqlite3")):
            with self.subTest(name):
                told = self.looked()
                made = json.loads(self.tool("alpha", "propose_looks", changes=[{"assistant": "beta", "seen": told["seen"]["beta"], "color": "#1f6fd6"}],
                                            reason=name)["content"][0]["text"])
                for statement in statements:  # as a program that knows nothing of proposals writes
                    with closing(sqlite3.connect(self.data / path)) as db, db:
                        db.execute(statement)
                self.assertEqual(self.press(f"apply_looks/{made['proposal']}").status_code, 409)
                self.assertEqual(self.state()["looks"]["beta"]["color"], "#c0396b")

    def test_no_tool_applies_one_and_no_argument_is_taken_for_it(self):
        listed = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                  headers={"Authorization": f"Bearer {self.keys['alpha']}", "Accept": "application/json, text/event-stream"}).json()
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        self.assertEqual(sorted(n for n in tools if "look" in n), ["look_back", "propose_looks", "read_looks"])
        self.assertEqual(sorted(tools["propose_looks"]["inputSchema"]["properties"]), ["changes", "reason"])
        seen = self.looked()["seen"]["beta"]
        change = {"assistant": "beta", "seen": seen, "color": "#1f6fd6"}
        for arguments in ({"changes": [change], "apply": True}, {"changes": [change | {"registration": "x"}]}, {"changes": [change | {"reset": True}]}):
            self.assertTrue(self.tool("alpha", "propose_looks", **arguments)["isError"], arguments)
        self.assertEqual(self.state()["look_proposals"], 0)


class SignedIn(unittest.TestCase):
    """The same for connections made by signing in: a new consent is a new registration, for a target and for the one who proposed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.now = Path(folder.name), 1_700_000_000
        self.tokens = Tokens(self.data / "tokens")
        write_private(self.data / "tokens", "")
        self.grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        oauth = OAuth({"base": "https://testserver", "owner": "o@example.com", "assistants": ["elm", "fir"], "login_check": "http://127.0.0.1:1"},
                      self.grants.path, self.tokens, clock=lambda: self.now)
        oauth.aud = "aud"
        for app in ("app a", "app b"):
            self.grants.register(app, {})
        self.access = self.grants.connect("elm", "app a", "aud")[0]
        self.grants.connect("fir", "app b", "aud")
        self.store = Store(self.data / "handoff.sqlite3", oauth.names)
        self.registered = registrations(self.tokens, oauth)
        self.chats = Chats(self.store, self.registered)
        self.looks = Looks(self.data / "looks.sqlite3", look_registrations(self.tokens, oauth), registration_marks(self.tokens, oauth))

    def proposed(self):
        rows = {who: seen for who, _, _, seen in self.looks.readable(self.store.members(), set(), {})}
        return self.looks.propose("elm", self.registered("elm"), [{"assistant": "fir", "seen": rows["fir"], "color": "#000000"}], "",
                                  self.store.members(), set(), {}, self.registered)["proposal"]

    def test_a_new_consent_or_a_sign_out_ends_it(self):
        for name, happen in {"the target's": lambda: self.grants.connect("fir", "app b", "aud"),
                             "the proposer's": lambda: self.grants.connect("elm", "app a", "aud"),
                             "a sign out": lambda: self.grants.disconnect("fir")}.items():
            with self.subTest(name):
                self.setUp()
                number = self.proposed()
                happen()
                with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
                    self.looks.apply(number, set(), {}, self.registered)
                self.assertEqual(self.looks.shown(), {})


if __name__ == "__main__":
    unittest.main()
