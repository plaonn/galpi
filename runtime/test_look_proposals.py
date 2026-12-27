"""What an assistant may read of how others look, and a proposal to change several at once: written only by the owner, all or nothing, and
not at all once anything it was made from has changed. Every name and picture here is made up."""

import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from starlette.testclient import TestClient

from admin import Tokens, hash_password, write_private
from chat import Chats
from files import registration
from grants import Grants
import looks
from looks import Looks, look_registrations
from oauth import OAuth
from server import make_app, registrations
from store import Refused, Store
from test_looks import PASSWORD, chunk, kinds, png, sent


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
        self.looks = Looks(self.data / "looks.sqlite3", self.current)
        self.chats.hid = self.looks.turned

    # as the server does it

    def read(self, names=None):
        rows = self.looks.readable(names or self.store.members(), self.chats.hidden())
        return {who: {"color": color, "picture": drawn, "seen": seen} for who, color, drawn, seen in rows}

    def change(self, who, **parts):
        return {"assistant": who, "seen": self.read()[who]["seen"]} | parts

    def propose(self, *changes, me="alpha", reason="지어낸 이유", key=None):
        key = key or self.registered(me)
        return self.chats.holding_hidden(lambda hidden: self.looks.propose(me, key, list(changes), reason, self.store.members(), hidden, self.registered))

    def apply(self, number):
        return self.chats.holding_hidden(lambda hidden: self.looks.apply(number, hidden, self.registered))

    def waiting(self):
        return self.looks.waiting(self.chats.hidden(), self.registered)

    def mine(self, me="alpha"):
        return self.looks.mine(me, self.registered(me), self.chats.hidden(), self.registered)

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
            self.chats.holding_hidden(lambda hidden: self.looks.propose("alpha", None, [self.change("beta", color="#000000")], "", self.store.members(), hidden, self.registered))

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
        self.tokens.issue("delta")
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
        self.assertEqual(self.chats.hidden(), {"gamma"})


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
        third = self.propose(self.change("gamma", color="#000000"))  # the first one, asked for again, is a proposal again
        self.assertTrue(third["created"])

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
        self.looks = Looks(self.data / "looks.sqlite3", look_registrations(self.tokens, oauth))

    def proposed(self):
        rows = {who: seen for who, _, _, seen in self.looks.readable(self.store.members(), set())}
        return self.looks.propose("elm", self.registered("elm"), [{"assistant": "fir", "seen": rows["fir"], "color": "#000000"}], "",
                                  self.store.members(), set(), self.registered)["proposal"]

    def test_a_new_consent_or_a_sign_out_ends_it(self):
        for name, happen in {"the target's": lambda: self.grants.connect("fir", "app b", "aud"),
                             "the proposer's": lambda: self.grants.connect("elm", "app a", "aud"),
                             "a sign out": lambda: self.grants.disconnect("fir")}.items():
            with self.subTest(name):
                self.setUp()
                number = self.proposed()
                happen()
                with self.assertRaisesRegex(Refused, "아무것도 바꾸지 않았어요"):
                    self.looks.apply(number, set(), self.registered)
                self.assertEqual(self.looks.shown(), {})


if __name__ == "__main__":
    unittest.main()
