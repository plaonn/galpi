"""The random mark each consent gets (grants.py), on a clock that stands still: what tells one registration from the next, and what
happens to a file of connections made before there were marks. All names and apps are made up."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from grants import ACCESS, GRACE, REFRESH, SCHEMA, Denied, Grants
from oauth import OAuth

BEFORE = SCHEMA[:SCHEMA.index("-- A random mark")]  # the file as the version before made it
# what the version before runs for a consent and for a disconnect
CONSENT = "INSERT INTO connections VALUES(?,?,?) ON CONFLICT(who) DO UPDATE SET client=excluded.client, at=excluded.at"
DISCONNECT = "DELETE FROM connections WHERE who=?"


class Marks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.now = Path(folder.name) / "oauth.sqlite3", 1_000_000  # the time moves only when a test moves it

    def grants(self):
        return Grants(self.path, lambda: self.now)

    def run_sql(self, *statement):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            return db.execute(*statement).fetchall()

    def rows(self):
        return {table: self.run_sql(f"SELECT * FROM {table} ORDER BY 1") for table in ("clients", "connections", "tokens")}

    def test_every_consent_is_another_even_in_the_same_second(self):
        grants, marks = self.grants(), []
        for happening in (lambda: grants.connect("elm", "app a", "aud"), lambda: grants.connect("elm", "app a", "aud"),
                          lambda: grants.connect("elm", "app b", "aud", replace=True),
                          lambda: (grants.disconnect("elm"), grants.connect("elm", "app b", "aud")),
                          lambda: (grants.disconnect("elm"), grants.connect("elm", "app a", "aud"))):
            happening()
            marks.append(grants.generation("elm"))
        self.assertEqual(self.run_sql("SELECT at FROM connections"), [(self.now,)])
        self.assertEqual((len(set(marks)), None in marks), (5, False))

    def test_a_refresh_keeps_it_also_after_the_access_token_ran_out(self):
        grants = self.grants()
        _, refresh, _ = grants.connect("elm", "app a", "aud")
        mark = grants.generation("elm")
        self.now += ACCESS + 1
        self.assertEqual(grants.generation("elm"), mark)
        _, second = grants.refresh(refresh, "app a")
        self.assertEqual(grants.generation("elm"), mark)
        self.now += GRACE  # the answer was lost and the app asks once more
        grants.refresh(refresh, "app a")
        self.assertEqual(grants.generation("elm"), mark)

    def test_no_token_alive_no_mark_and_the_next_consent_has_a_new_one(self):
        grants, seen = self.grants(), set()

        def signed_out(access, refresh):
            grants.give_up(access, "app a")

        def unused_for_a_month(access, refresh):
            self.now += REFRESH

        def a_used_token_comes_back(access, refresh):
            grants.refresh(refresh, "app a")
            self.now += GRACE + 1
            self.assertIsNone(grants.refresh(refresh, "app a"))

        def disconnected(access, refresh):
            grants.disconnect("elm")

        for happening in (signed_out, unused_for_a_month, a_used_token_comes_back, disconnected):
            with self.subTest(happening.__name__):
                access, refresh, _ = grants.connect("elm", "app a", "aud")
                mark = grants.generation("elm")
                self.assertNotIn(mark, seen | {None})
                seen.add(mark)
                happening(access, refresh)
                self.assertIsNone(grants.generation("elm"))

    def test_a_refused_consent_changes_nothing(self):
        grants = self.grants()
        grants.connect("elm", "app a", "aud")
        mark = grants.generation("elm")
        for who, client in (("elm", "app b"), ("lark", "app a")):
            with self.assertRaises(Denied):
                grants.connect(who, client, "aud")
        self.assertEqual((grants.generation("elm"), grants.generation("lark")), (mark, None))

    def test_a_name_the_settings_do_not_allow_has_none(self):
        grants = self.grants()
        grants.connect("elm", "app a", "aud")
        grants.connect("stranger", "app b", "aud")
        for client in ("app a", "app b"):
            grants.register(client, {})
        oauth = OAuth({"base": "https://testserver", "owner": "o@example.com", "assistants": ["elm"],
                       "login_check": "http://127.0.0.1:1"}, self.path, None, clock=grants.clock)
        self.assertIsNone(oauth.generation("elm"))  # a different audience
        oauth.aud = "aud"
        self.assertEqual(oauth.generation("elm"), grants.generation("elm"))
        self.assertIsNone(oauth.generation("stranger"))

    def test_connections_made_before_get_a_mark_and_no_row_of_theirs_changes(self):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.executescript(BEFORE)
        self.run_sql("INSERT INTO clients VALUES('app a', '{}', ?)", (self.now,))
        self.run_sql(CONSENT, ("elm", "app a", self.now))
        self.run_sql("INSERT INTO tokens VALUES(?, 'refresh', 'elm', 'app a', 'aud', ?, NULL)", ("made-up digest", self.now + REFRESH))
        before = self.rows()
        mark = self.grants().generation("elm")
        self.assertEqual(self.rows(), before)
        self.assertRegex(mark, r"^[0-9a-f]{32}$")
        self.assertEqual(self.grants().generation("elm"), mark)  # opened again: the same

    def test_the_version_before_still_moves_the_mark_when_it_is_put_back(self):
        self.grants().connect("elm", "app a", "aud")
        marks = lambda: self.run_sql("SELECT generation FROM generations WHERE who='elm'")
        first = marks()
        self.run_sql(CONSENT, ("elm", "app a", self.now))  # the same app, the same second
        second = marks()
        self.assertEqual((len(second), second != first), (1, True))
        self.run_sql(DISCONNECT, ("elm",))
        self.assertEqual(marks(), [])
        self.run_sql(CONSENT, ("elm", "app a", self.now))
        self.assertNotIn(marks(), ([], first, second))


if __name__ == "__main__":
    unittest.main()
