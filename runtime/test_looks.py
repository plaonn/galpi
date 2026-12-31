"""The picture and colour the owner sets for an assistant: what is taken, who sees it, and when it stops being that assistant's.
Every picture here is made up on the spot."""

import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

from starlette.testclient import TestClient

from admin import Tokens, hash_password, write_private
from chat import Chats
from grants import ACCESS, GRACE, REFRESH, Grants
import looks
from looks import Looks, look_registrations, registration_marks
from oauth import OAuth
from server import make_app
from store import Refused, Store
import web

HERE = Path(__file__).parent
PASSWORD = "test password only"


def chunk(kind, body, crc=None):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) if crc is None else crc)


def png(width=96, height=96, rgb=(40, 120, 200), *, depth=8, colour=6, interlaced=0, row=None, before=(), after=(), tail=b"", split=1):
    """A made-up picture of one colour. `before`/`after`: more chunks around the pixels."""
    channels = {2: 3, 6: 4, 0: 1, 3: 1}[colour]
    line = row if row is not None else b"\0" + (bytes(rgb) + b"\xff")[:channels] * width * (depth // 8)
    packed = zlib.compress(line * height)
    size = len(packed) // split + 1
    return (looks.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlaced)) + b"".join(before)
            + b"".join(chunk(b"IDAT", packed[i:i + size]) for i in range(0, len(packed), size)) + b"".join(after) + chunk(b"IEND", b"") + tail)


def sent(data):
    return base64.b64encode(data).decode()


def kinds(data):
    out, at = [], 8
    while at < len(data):
        length, kind = struct.unpack_from(">I4s", data, at)
        out.append(kind)
        at += 12 + length
    return out


def contrast(a, b):
    high, low = sorted((looks.luminance(bytes.fromhex(a[1:])), looks.luminance(bytes.fromhex(b[1:]))), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Pictures(unittest.TestCase):
    def test_only_the_pixels_are_kept(self):
        extras = [chunk(b"tEXt", b"Author\0made-up person"), chunk(b"eXIf", b"MM\0*made-up place"), chunk(b"iCCP", b"name\0\0x"),
                  chunk(b"acTL", struct.pack(">II", 2, 0))]
        for colour in (2, 6):
            with self.subTest(colour=colour):
                out = looks.picture(png(colour=colour, before=extras[:2], after=extras[2:], split=3))
                self.assertEqual(kinds(out), [b"IHDR", b"IDAT", b"IEND"])
                self.assertNotIn(b"made-up", out)
                self.assertEqual(looks.picture(out), out)  # what was written reads as what it is

    def test_anything_else_is_refused(self):
        good = png()
        noise = b"".join(chunk(b"teXt", bytes(1000)) for _ in range(60))
        cases = {
            "nothing": b"", "svg": b'<svg xmlns="http://www.w3.org/2000/svg" onload="x()"/>', "jpeg": b"\xff\xd8\xff\xe0" + bytes(100) + b"\xff\xd9",
            "gif": b"GIF89a" + bytes(40), "only the signature": looks.PNG, "cut": good[:-20], "bad crc": good[:29] + b"\0\0\0\0" + good[33:],
            "after the end": good + b"<script>", "a tail inside": png(tail=b"x"), "too small": png(95, 96), "too large": png(97, 97),
            "huge header, tiny data": looks.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 100000, 100000, 8, 6, 0, 0, 0)) + chunk(b"IEND", b""),
            "16 bit": png(depth=16), "palette": png(colour=3), "grey": png(colour=0), "interlaced": png(interlaced=1),
            "bomb": looks.PNG + good[8:33] + chunk(b"IDAT", zlib.compress(bytes(30_000_000))) + chunk(b"IEND", b""),
            "short of pixels": png(row=b"\0" + bytes(10)), "no such filter": png(row=b"\x09" + bytes(96 * 4)),
            "no header first": looks.PNG + chunk(b"tEXt", b"a\0b") + good[8:], "two headers": png(before=[good[8:33]]),
            "a part that must be understood": png(before=[chunk(b"ZzZz", b"x")]), "pixels apart": png(after=[chunk(b"tEXt", b"a\0b"), chunk(b"IDAT", b"")]),
            "end with something in it": good[:-12] + chunk(b"IEND", b"x"), "over the size": png(before=[noise]),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                looks.picture(data)

    def test_every_colour_can_be_read_on_and_seen_around(self):
        values = (0, 30, 80, 118, 119, 128, 170, 220, 255)
        for r in values:
            for g in values:
                for b in values:
                    color = f"#{r:02x}{g:02x}{b:02x}"
                    ink, line = looks.shades(color)
                    self.assertGreaterEqual(contrast(ink, color), 4.5, color)
                    for ground in ("#ffffff", "#faf8f4", "#f5f3ee", "#222220", "#171716"):
                        self.assertGreaterEqual(contrast(line, ground), 3, (color, line, ground))

    def test_shades_uses_ties_to_even_rounding_on_halfway_channels(self):
        expected = {
            "#e8960b": ("#000000", "#ae7008"),
            "#81aa4e": ("#000000", "#61803a"),
            "#b187f6": ("#000000", "#8565b8"),
            "#000000": ("#ffffff", "#808080"),
            "#ffffff": ("#000000", "#808080"),
        }
        for color, want in expected.items():
            with self.subTest(color=color):
                self.assertEqual(looks.shades(color), want)


class Registrations(unittest.TestCase):
    """With the very files that say who is registered."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.now = Path(folder.name), 1_700_000_000
        self.tokens = Tokens(self.data / "tokens")
        self.tokens.issue("alpha")
        self.tokens.issue("beta")
        self.current = look_registrations(self.tokens)
        self.looks = Looks(self.data / "looks.sqlite3", self.current, registration_marks(self.tokens))

    def save(self, who, **changes):
        self.looks.save(who, self.current().get(who), changes)

    def address(self, who):
        return self.looks.shown()[who]["picture"].removeprefix("/look/")

    def revoke(self, name):
        """As `admin.py revoke` does it: the real command."""
        subprocess.run([sys.executable, HERE / "admin.py", "--data", self.data, "revoke", name], check=True, capture_output=True)

    def test_what_is_saved_is_that_ones_alone_and_reset_takes_it_out_of_the_file(self):
        self.assertEqual((self.looks.shown(), (self.data / "looks.sqlite3").exists()), ({}, False))
        self.save("alpha", color="#1F6FD6", picture=sent(png()))
        self.assertEqual(list(self.looks.shown()), ["alpha"])
        self.assertEqual(self.looks.shown()["alpha"]["color"], "#1f6fd6")
        self.assertEqual((self.data / "looks.sqlite3").stat().st_mode & 0o777, 0o600)
        ident = self.address("alpha")
        stored = self.looks.image(ident)
        self.assertIn(stored, (self.data / "looks.sqlite3").read_bytes())
        self.looks.reset("alpha")
        self.assertEqual((self.looks.shown(), self.looks.image(ident)), ({}, None))
        self.assertNotIn(stored[33:-12], (self.data / "looks.sqlite3").read_bytes())
        self.assertEqual(sorted(p.name for p in self.data.iterdir()), ["looks.sqlite3", "tokens"])

    def test_each_part_is_changed_or_left_by_itself(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        first = self.address("alpha")
        self.save("alpha", color="#1b7f4b")
        self.assertEqual((self.address("alpha"), self.looks.shown()["alpha"]["color"]), (first, "#1b7f4b"))
        self.save("alpha", picture=sent(png(rgb=(1, 2, 3))))
        second = self.address("alpha")
        self.assertNotEqual(second, first)
        self.assertIsNone(self.looks.image(first))
        self.save("alpha", picture=None)
        self.assertEqual(self.looks.shown()["alpha"] | {"ink": 0, "line": 0}, {"color": "#1b7f4b", "picture": None, "ink": 0, "line": 0})
        self.assertIsNone(self.looks.image(second))
        self.save("alpha", color=None)
        self.assertEqual(self.looks.shown(), {})

    def test_bad_values_change_nothing(self):
        self.save("alpha", color="#c0396b")
        for changes in ({"color": "red"}, {"color": "#fff"}, {"color": "#12345g"}, {"color": "#000000;x:url(//x)"}, {"color": 5},
                        {"picture": "not base64!"}, {"picture": 5}, {"picture": sent(b"<svg/>")}, {"color": "#000000", "picture": sent(png(9, 9))}):
            with self.subTest(changes=changes), self.assertRaises(Refused):
                self.save("alpha", **changes)
        self.assertEqual(self.looks.shown()["alpha"]["color"], "#c0396b")
        for who in ("gamma", "user", "system"):
            with self.assertRaises(Refused):
                self.save(who, color="#000000")

    def test_a_new_token_a_reused_name_or_a_new_name_starts_with_the_default(self):
        def new_token():
            self.tokens.issue("alpha")

        def revoked_and_issued_again():
            self.revoke("alpha")
            self.assertEqual(self.looks.shown().get("alpha"), None)  # unregistered
            self.tokens.issue("alpha")

        for happening in (new_token, revoked_and_issued_again):
            with self.subTest(happening.__name__):
                self.save("alpha", color="#c0396b", picture=sent(png()))
                ident, before = self.address("alpha"), self.current()["alpha"]
                happening()
                self.assertEqual((self.looks.shown(), self.looks.image(ident)), ({}, None))
                row = {r["who"]: r for r in self.looks.settings()}["alpha"]
                self.assertEqual((row["look"], row["old"]), (None, True))
                with self.assertRaises(Refused):  # a screen drawn before it
                    self.looks.save("alpha", before, {"color": "#000000"})
                self.save("alpha", color="#1b7f4b")  # nothing of the earlier one comes along
                self.assertEqual((self.looks.shown()["alpha"]["picture"], self.looks.image(ident)), (None, None))
        # renamed: a new name has nothing, and the old setting waits to be taken away
        self.revoke("alpha")
        self.tokens.issue("alpha-2")
        self.tokens.issue("new one")
        self.assertEqual(self.looks.shown(), {})
        rows = {r["who"]: r for r in self.looks.settings()}
        self.assertEqual(rows["alpha"], {"who": "alpha", "registration": None, "look": None, "old": True})
        self.assertEqual([rows[n]["old"] for n in ("alpha-2", "beta", "new one")], [False] * 3)
        self.looks.reset("alpha")
        self.assertNotIn("alpha", [r["who"] for r in self.looks.settings()])

    def test_a_connection_keeps_it_through_refreshes_and_not_through_a_new_consent(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)

        self.connected(grants)
        _, refresh, _ = grants.connect("elm", "app a", "aud")
        self.save("elm", color="#c0396b")
        self.now += ACCESS + 1  # the access token ran out; the connection has not
        self.assertIn("elm", self.looks.shown())
        grants.refresh(refresh, "app a")
        self.assertIn("elm", self.looks.shown())
        for happening in (lambda: grants.connect("elm", "app a", "aud"), lambda: grants.connect("elm", "app b", "aud", replace=True),
                          lambda: (grants.disconnect("elm"), grants.connect("elm", "app b", "aud"))):
            self.save("elm", color="#c0396b")
            happening()  # within the same second: the clock stands still
            self.assertNotIn("elm", self.looks.shown())
        self.save("elm", color="#c0396b")
        grants.disconnect("elm")
        self.assertEqual((self.looks.shown(), self.current().get("elm")), ({}, None))
        grants.connect("stranger", "app c", "aud")
        self.assertNotIn("stranger", self.current())  # not one the settings allow
        grants.connect("elm", "app d", "aud")
        self.tokens.issue("other")
        write_private(self.tokens.path, self.tokens.path.read_text().replace("other:", "elm:"))
        self.assertNotIn("elm", self.current())  # a token and a connection for one name: not clear which

    def connected(self, grants):
        """The looks as the server would have them, with `elm` allowed to connect."""
        for client in ("app a", "app b", "app c", "app d"):
            grants.register(client, {})
        settings = OAuth({"base": "https://testserver", "owner": "o@example.com", "assistants": ["elm"],
                          "login_check": "http://127.0.0.1:1"}, grants.path, self.tokens, clock=grants.clock)
        settings.aud = "aud"
        self.current = look_registrations(self.tokens, settings)
        self.looks = Looks(self.data / "looks.sqlite3", self.current, registration_marks(self.tokens, settings))

    def test_a_new_consent_in_the_same_second_gets_nothing_of_the_earlier_one(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        self.connected(grants)
        grants.connect("elm", "app a", "aud")
        earlier = self.current()["elm"]
        self.save("elm", color="#c0396b", picture=sent(png()))
        ident = self.address("elm")
        grants.connect("elm", "app a", "aud")
        row = next(r for r in self.looks.settings() if r["who"] == "elm")
        self.assertNotEqual(row["registration"], earlier)
        self.assertEqual((row["look"], row["old"], self.looks.shown(), self.looks.image(ident)), (None, True, {}, None))
        with self.assertRaisesRegex(Refused, "등록이 바뀌었어요"):
            self.looks.save("elm", earlier, {"color": "#000000"})
        self.looks.save("elm", row["registration"], {"color": "#1f6fd6"})  # nothing of the earlier picture comes along
        self.assertEqual(self.looks.shown()["elm"]["picture"], None)

    def test_a_connection_with_no_token_alive_has_no_look(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        self.connected(grants)

        def signed_out(access, refresh):
            grants.give_up(access, "app a")

        def unused_for_a_month(access, refresh):
            self.now += REFRESH

        def a_used_token_comes_back(access, refresh):
            grants.refresh(refresh, "app a")
            self.now += GRACE + 1
            grants.refresh(refresh, "app a")

        for happening in (signed_out, unused_for_a_month, a_used_token_comes_back):
            with self.subTest(happening.__name__):
                access, refresh, _ = grants.connect("elm", "app a", "aud")
                drawn = self.current()["elm"]
                self.save("elm", color="#c0396b", picture=sent(png()))
                ident = self.address("elm")
                happening(access, refresh)
                self.assertIn("elm", grants.connections())  # the row of the connection is still there
                self.assertEqual((self.current().get("elm"), self.looks.shown(), self.looks.image(ident)), (None, {}, None))
                self.assertIn({"who": "elm", "registration": None, "look": None, "old": True}, self.looks.settings())
                with self.assertRaisesRegex(Refused, "연결돼 있지 않은"):
                    self.looks.save("elm", drawn, {"color": "#000000"})

    def test_a_token_keeps_its_look_beside_a_connection_that_is_dead(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        self.connected(grants)
        self.tokens.issue("other")
        write_private(self.tokens.path, self.tokens.path.read_text().replace("other:", "elm:"))
        self.save("elm", color="#c0396b")
        access, _, _ = grants.connect("elm", "app a", "aud")
        self.assertNotIn("elm", self.looks.shown())  # two live ones: not clear which
        grants.give_up(access, "app a")
        self.assertIn("elm", self.looks.shown())  # the token's own registration, unchanged

    def test_a_consent_while_saving_leaves_nothing_shown(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        self.connected(grants)
        grants.connect("elm", "app a", "aud")
        drawn, read, calls = self.current()["elm"], self.looks.registrations, []

        def consented_just_after():
            out = read()
            calls.append(1)
            if len(calls) == 2:  # the check made holding the file: the last one before the row is written
                grants.connect("elm", "app a", "aud")
            return out

        self.looks.registrations = consented_just_after
        self.looks.save("elm", drawn, {"color": "#c0396b"})
        self.looks.registrations = read
        self.assertEqual((len(calls), self.looks.shown()), (2, {}))

    def test_a_save_drawn_before_a_new_consent_cannot_replace_one_made_after_it(self):
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now)
        self.connected(grants)
        grants.connect("elm", "app a", "aud")
        drawn, read, calls = self.current()["elm"], self.looks.registrations, []
        holding, go_on = threading.Event(), threading.Event()

        def slow():
            out = read()
            if threading.current_thread().name == "earlier":
                calls.append(1)
                if len(calls) == 2:
                    holding.set()
                    go_on.wait(10)
            return out

        self.looks.registrations = slow
        earlier = threading.Thread(name="earlier", target=self.looks.save, args=("elm", drawn, {"color": "#c0396b"}))
        earlier.start()
        self.assertTrue(holding.wait(10))
        grants.connect("elm", "app a", "aud")
        later = threading.Thread(target=self.looks.save, args=("elm", read()["elm"], {"color": "#1f6fd6"}))
        later.start()
        later.join(0.5)
        self.assertTrue(later.is_alive())  # waiting for the file
        go_on.set()
        earlier.join(10)
        later.join(10)
        self.assertEqual(self.looks.shown()["elm"]["color"], "#1f6fd6")

    def test_when_who_is_registered_cannot_be_read_nobody_has_a_look_and_nothing_breaks(self):
        self.save("alpha", color="#c0396b", picture=sent(png()))
        ident = self.address("alpha")
        self.tokens.path.chmod(0o644)
        self.assertEqual((self.looks.shown(), self.looks.image(ident)), ({}, None))
        self.tokens.path.chmod(0o600)
        self.assertIn("alpha", self.looks.shown())
        (self.data / "looks.sqlite3").write_bytes(b"not a database" * 100)
        self.assertEqual((self.looks.shown(), self.looks.image(ident)), ({}, None))


class Served(unittest.TestCase):
    """The app the server makes, with a real login and the real session cookie."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # the signals' thread of a started app outlives its test
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.public_files = {path: body for path, (body, _, _) in web.KEPT.items()}
        tokens = Tokens(self.data / "tokens")
        self.keys = {name: tokens.issue(name) for name in ("alpha", "beta")}
        write_private(self.data / "web-password", hash_password(PASSWORD))
        store = Store(self.data / "handoff.sqlite3", lambda: {"alpha", "beta"})
        Chats(store)
        self.task = store.create_task("alpha", "지어낸 작업", "목적", "기준", "beta")["task"]["id"]
        self.app = make_app(self.data, ["testserver"])
        self.owner = self.client()
        self.assertEqual(self.owner.post("/login", data={"password": PASSWORD}, follow_redirects=False).status_code, 303)

    def client(self):
        return TestClient(self.app, base_url="https://testserver")

    def write(self, client=None, body=None, **headers):
        return (client or self.owner).post("/api/looks", content=json.dumps(body), headers={"Origin": "https://testserver", "Content-Type": "application/json"} | headers)

    def rows(self):
        return {r["who"]: r for r in self.owner.get("/api/looks").json()["looks"]}

    def put(self, who, **changes):
        response = self.write(body={"who": who, "registration": self.rows()[who]["registration"]} | changes)
        self.assertEqual(response.status_code, 200, response.text)
        return self.owner.get("/api/state").json()["looks"].get(who)

    def test_nobody_but_the_owners_session_reads_or_writes(self):
        address = self.put("alpha", color="#c0396b", picture=sent(png()))["picture"]
        mine = self.rows()["alpha"]["registration"]
        bearers = [{}, {"Authorization": f"Bearer {self.keys['alpha']}"}, {"Cookie": "__Host-handoff=9999999999.forged"}]
        for headers in bearers:
            nobody = self.client()
            with self.subTest(headers=headers):
                for method in ("GET", "HEAD"):
                    got = nobody.request(method, address, headers=headers | {"If-None-Match": f'"{address[6:]}"'})
                    self.assertEqual((got.status_code, got.headers["cache-control"], got.content), (401, "no-store", b""))
                self.assertEqual(nobody.get("/api/looks", headers=headers).status_code, 401)
                self.assertEqual(nobody.post('/api/manage_assistant/alpha', headers=headers | {'Origin': 'https://testserver'}, json={'seen': 'x', 'action': 'hide'}).status_code, 401)
                for body in ({"who": "alpha", "reset": True}, {"who": "alpha", "registration": mine, "color": "#000000"}):
                    self.assertEqual(self.write(nobody, body, **headers).status_code, 401)
        self.assertEqual(self.put("alpha")["color"], "#c0396b")

    def test_a_write_from_elsewhere_is_refused(self):
        self.put("alpha", color="#c0396b")
        body = {"who": "alpha", "reset": True}
        for headers in ({"Origin": "https://evil.example"}, {"Origin": ""}, {"Origin": "null"}, {"Content-Type": "text/plain"},
                        {"Content-Type": "application/x-www-form-urlencoded"}, {"Content-Type": "multipart/form-data; boundary=x"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.write(body=body, **headers).status_code, 403)
        self.assertEqual(self.owner.get("/api/looks/alpha").status_code, 404)
        seen = self.owner.get('/api/state').json()['assistant_order']['seen']
        self.assertEqual(self.owner.post('/api/manage_assistant/alpha', headers={'Origin': 'https://evil.example'}, json={'seen': seen, 'action': 'hide'}).status_code, 403)
        self.assertIn("alpha", self.owner.get("/api/state").json()["looks"])
        self.assertEqual(self.write(body={"who": "alpha", "registration": "x", "picture": "A" * 200_000}).status_code, 413)
        self.assertEqual(self.write(body={"who": "alpha", "registration": "x", "color": "#000000"}).status_code, 409)

    def test_the_picture_is_private_asked_about_each_time_and_gone_with_the_session_or_the_setting(self):
        first = self.put("alpha", picture=sent(png()))["picture"]
        got = self.owner.get(first)
        self.assertEqual((got.status_code, got.headers["content-type"], got.headers["cache-control"], got.headers["vary"],
                          got.headers["cross-origin-resource-policy"], got.headers["x-content-type-options"]),
                         (200, "image/png", "private, no-cache", "Cookie", "same-origin", "nosniff"))
        self.assertEqual(kinds(got.content), [b"IHDR", b"IDAT", b"IEND"])
        again = self.owner.get(first, headers={"If-None-Match": got.headers["etag"]})
        self.assertEqual((again.status_code, again.content), (304, b""))
        second = self.put("alpha", picture=sent(png(rgb=(9, 9, 9))))["picture"]
        self.assertNotEqual(second, first)
        self.assertEqual(self.owner.get(first, headers={"If-None-Match": got.headers["etag"]}).status_code, 404)
        self.assertEqual(self.write(body={"who": "alpha", "reset": True}).status_code, 200)
        self.assertEqual((self.owner.get(second).status_code, self.owner.get("/api/state").json()["looks"]), (404, {}))
        third = self.put("alpha", picture=sent(png()))["picture"]
        write_private(self.data / "web-password", hash_password("another made-up password"))  # every session ends
        self.assertEqual(self.owner.get(third, headers={"If-None-Match": f'"{third[6:]}"'}).status_code, 401)

    def test_it_is_in_no_file_anyone_may_fetch(self):
        nobody = self.client()

        def public(path):
            got = nobody.get(path, follow_redirects=False)
            self.assertEqual(got.status_code, 200, path)
            return got.content

        before = {path: public(path) for path in web.KEPT}
        self.assertTrue(before == self.public_files)
        hidden = "synthetic-hidden-73915"
        Tokens(self.data / "tokens").issue(hidden)
        address = self.put("alpha", color="#123456", picture=sent(png()))["picture"]
        other = self.put(hidden, color="#345671", picture=sent(png(rgb=(30, 90, 200))))["picture"]
        seen = self.owner.get("/api/state").json()["assistant_order"]["seen"]
        hide = self.owner.post("/api/manage_assistant/" + hidden, headers={"Origin": "https://testserver"}, json={"seen": seen, "action": "hide"})
        self.assertEqual(hide.status_code, 200)
        self.assertIn(hidden, self.owner.get("/api/state").json()["hidden"])
        self.assertNotIn(address, web.KEPT)
        self.assertEqual(set(before), set(web.KEPT))

        def unchanged(path):
            body = public(path)
            # Compare all bytes, including files containing the ordinary library word "alpha".
            self.assertTrue(body == before[path], path)
            for secret in (b"#123456", address.encode(), hidden.encode(), b"#345671", other.encode()):
                self.assertFalse(secret in body, path)

        for path in before:
            unchanged(path)
        # Prove that even an identity alone added to a vendor file trips the same check.
        for path in ("/diagram", "/temml.min.js", "/temml.css"):
            body, kind, query = web.KEPT[path]
            for identity in (b"alpha", hidden.encode()):
                with patch.dict(web.KEPT, {path: (body + identity, kind, query)}), self.assertRaisesRegex(AssertionError, path):
                    unchanged(path)
        for path in ("/look/", "/look/../data/looks.sqlite3", "/looks.sqlite3", "/api/looks"):
            got = nobody.get(path)
            self.assertEqual((got.headers["content-type"].startswith("image/"), b"SQLite" in got.content), (False, False), path)

    def test_the_record_pages_draw_it_and_who_did_what_stays(self):
        before = self.owner.get(f"/{self.task}").text
        self.assertNotIn("/look/", before)
        address = self.put("alpha", color="#c0396b", picture=sent(png()))["picture"]
        self.put("beta", color="#1b7f4b")
        for path in ("/records", f"/{self.task}"):
            text = self.owner.get(path).text
            self.assertIn(f'<image href="{address}"', text)
            self.assertIn('fill="#1b7f4b"', text)
            self.assertIn('class="who own', text)
            self.assertNotIn("style=", text)  # the policy would refuse it
        self.put("alpha", color=None)  # the picture alone: still on white, also on the dark screen
        self.assertIn(f'fill="#fff"/><image href="{address}"', self.owner.get(f"/{self.task}").text)
        after = self.owner.get(f"/{self.task}").text
        self.assertEqual([part in after for part in (">alpha</span>", ">beta</span>")], [True, True])
        self.write(body={"who": "alpha", "reset": True})
        self.write(body={"who": "beta", "reset": True})
        self.assertEqual(self.owner.get(f"/{self.task}").text, before)

    def test_picture_only_look_keeps_brand_and_default_ring_on_record_pages(self):
        (self.data / "brands.json").write_text(json.dumps({"beta": "chatgpt"}))
        alpha_pic = self.put("alpha", picture=sent(png(rgb=(40, 120, 200))))["picture"]
        beta_pic = self.put("beta", picture=sent(png(rgb=(30, 90, 200))))["picture"]
        for path in ("/records", f"/{self.task}"):
            text = self.owner.get(path).text
            self.assertIn('class="who own other', text, path)
            self.assertIn('class="who own chatgpt', text, path)
            self.assertIn(f'<image href="{alpha_pic}"', text, path)
            self.assertIn(f'<image href="{beta_pic}"', text, path)
            self.assertIn('stroke="var(--who)"', text, path)
            self.assertNotIn("style=", text, path)
        custom = self.put("beta", color="#1b7f4b")
        detail = self.owner.get(f"/{self.task}").text
        self.assertIn('class="who own now"', detail)
        self.assertNotIn('class="who own chatgpt', detail)
        self.assertIn(f'stroke="{custom["line"]}"', detail)
        self.put("beta", color=None)
        detail = self.owner.get(f"/{self.task}").text
        self.assertIn('class="who own chatgpt now"', detail)
        self.assertIn('stroke="var(--who)"', detail)
        self.assertNotIn("style=", detail)

    def test_assistants_only_read_and_propose(self):
        with self.client() as client:
            got = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                              headers={"Authorization": f"Bearer {self.keys['alpha']}", "Accept": "application/json, text/event-stream"})
        tools = {t["name"]: t for t in got.json()["result"]["tools"]}
        names = list(tools)
        self.assertIn("inbox", names)
        # `look_back` reads a conversation's history: "look" as in looking, not the looks. That one name and no other, and it only reads.
        self.assertEqual(sorted(n for n in names if n != "look_back" and any(word in n for word in ("look", "brand", "avatar", "icon", "color", "theme"))),
                         ["propose_looks", "read_looks"])  # none that writes a look: see test_look_proposals
        self.assertTrue(tools["look_back"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["read_looks"]["annotations"]["readOnlyHint"])


class ServedConnection(unittest.TestCase):
    """The same, for an assistant that signed in: the server's own settings and file of connections, the real login and session cookie."""
    client, write, rows, put = Served.client, Served.write, Served.rows, Served.put

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        write_private(self.data / "tokens", "")
        write_private(self.data / "web-password", hash_password(PASSWORD))
        write_private(self.data / "oauth.json", json.dumps({"base": "https://testserver", "login_check": "http://127.0.0.1:1/oauth2/auth",
                                                            "owner": "owner@example.com", "assistants": ["elm"]}))
        self.app = make_app(self.data, ["testserver"])
        second = int(time.time())  # every consent below carries this same second
        self.grants = Grants(self.data / "oauth.sqlite3", lambda: second)
        self.grants.register("app a", {})
        self.owner = self.client()
        self.assertEqual(self.owner.post("/login", data={"password": PASSWORD}, follow_redirects=False).status_code, 303)

    def consent(self):
        return self.grants.connect("elm", "app a", "https://testserver/mcp")[0]

    def test_a_new_consent_or_a_sign_out_ends_the_look_on_the_screen(self):
        for happening in (lambda access: self.consent(), lambda access: self.grants.give_up(access, "app a")):
            access = self.consent()
            drawn = self.rows()["elm"]["registration"]
            address = self.put("elm", color="#c0396b", picture=sent(png()))["picture"]
            self.assertEqual(self.owner.get(address).status_code, 200)
            happening(access)
            self.assertNotIn("elm", self.owner.get("/api/state").json()["looks"])
            self.assertEqual(self.owner.get(address, headers={"If-None-Match": f'"{address[6:]}"'}).status_code, 404)
            refused = self.write(body={"who": "elm", "registration": drawn, "color": "#000000"})
            self.assertEqual(refused.status_code, 409, refused.text)


if __name__ == "__main__":
    unittest.main()
