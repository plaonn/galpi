"""After records are put back from a backup, no assistant is told how others look until the owner has said on the screen who stays
hidden and the restore is confirmed; nothing proposed before is ever applied. Real backups and real recoveries of made-up records."""

from contextlib import closing
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import unittest
from unittest import mock

from admin import Tokens, hash_password, write_private
import backup_files
import recovery
from looks import registration_marks
from recovery_fixture import confirm, recover
from store import Refused
from test_look_proposals import MOBILE, World
from test_looks import PASSWORD, png, sent
import test_oauth as live
from test_oauth import PLAIN, setUpModule  # noqa: F401 (setUpModule closes the way out here too)

PHONE = "모바일비서"  # registered only through the preissued app


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class Restored(live.Live):
    """The real server, its real sign-in and endpoint. Records are copied by the real backup, put back by a real recovery into the data
    folder in use (credentials and looks stay as they are), and the server started again on them."""

    def prepare(self):
        root = self.data
        self.data = root / "data"
        self.data.mkdir(mode=0o700)
        for name in ("tokens", "oauth.json"):
            (root / name).rename(self.data / name)
        self.root = root
        self.key, self.recipients = root / "synth.key", root / "synth.pub"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        public = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout
        self.recipients.write_text(public)
        self.recipients.chmod(0o600)
        settings = json.loads((self.data / "oauth.json").read_text())
        write_private(self.data / "oauth.json", json.dumps(settings | {"preissued": {"Mobile": {"client_id": MOBILE["client_id"], "assistant": PHONE}}}))
        write_private(self.data / "web-password", hash_password(PASSWORD))
        self.tokens = Tokens(self.data / "tokens")
        self.beta = self.tokens.issue("beta")

    def setUp(self):
        super().setUp()
        signed = self.web.post("/login", data={"password": PASSWORD})
        self.session = signed.headers["set-cookie"].split(";")[0]
        self.web.cookies.clear()

    # the doors

    def tool(self, token, name, **arguments):
        got = self.web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})
        self.assertEqual(got.status_code, 200, got.text)
        return got.json()["result"]

    def read(self, token):
        """{name: what is told of it}, or the words of the refusal."""
        result = self.tool(token, "read_looks")
        if result.get("isError"):
            return result["content"][0]["text"]
        return {a["assistant"]: a for a in json.loads(result["content"][0]["text"])["assistants"]}

    def statuses(self, token):
        return {p["proposal"]: p["status"] for p in json.loads(self.tool(token, "read_looks")["content"][0]["text"])["proposals"]}

    def propose(self, token, who, color="#1f6fd6", seen=None):
        seen = seen or self.read(token)[who]["seen"]
        return self.tool(token, "propose_looks", changes=[{"assistant": who, "seen": seen, "color": color}], reason="지어낸 이유 " + color)

    def made(self, token, who, color="#1f6fd6"):
        result = self.propose(token, who, color)
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])["proposal"]

    def press(self, path, body=None, **headers):
        return self.web.post("/api/" + path, content=json.dumps(body or {}),
                             headers={"Origin": self.url, "Content-Type": "application/json", "Cookie": self.session} | headers)

    def screen(self, path="state"):
        return self.web.get("/api/" + path, headers={"Cookie": self.session}).json()

    def put(self, who, **changes):
        mine = {r["who"]: r for r in self.screen("looks")["looks"]}[who]["registration"]
        got = self.press("looks", {"who": who, "registration": mine} | changes)
        self.assertEqual(got.status_code, 200, got.text)

    def hide(self, who, hidden=True):
        got = self.press(f"hide/{who}", {"hidden": hidden})
        self.assertEqual(got.status_code, 200, got.text)

    def answer(self, asked=None, **hidden):
        """What the screen sends: every name asked about, hidden where named so."""
        asked = asked or self.screen("look_check")
        return self.press("look_check", {"basis": asked["basis"], "hidden": {a["who"]: hidden.get(a["who"], False) for a in asked["assistants"]}})

    # the records

    def lived(self):
        """Looks for a token and a signed-in assistant, and a backup of the records of that moment."""
        _, pair = self.connect()
        self.put("lark", color="#c0396b", picture=sent(png()))
        self.put("가비서", picture=sent(png(rgb=(1, 2, 3))))
        self.backup()
        return pair

    def backup(self):
        backup_files.backup(self.data, self.root / "repo", recipient_file=self.recipients, journal=self.root / "file-journal",
                            checkpoint=self.root / "file-checkpoint")

    def stop(self):
        self.process.terminate()
        self.process.wait()

    def start_again(self):
        self.start(int(self.url.rsplit(":", 1)[1]))

    def put_back(self, **said):
        """The server stopped, the records, their files and the mark of the restore moved into the folder in use, and started again."""
        self.stop()
        into = self.root / f"into-{os.urandom(4).hex()}"
        recover(self.root / "repo", into, self.key, journal=self.root / "file-journal", checkpoint=self.root / "file-checkpoint", **said)
        for old in self.data.glob("handoff.sqlite3*"):
            old.unlink()
        shutil.rmtree(self.data / "files", ignore_errors=True)
        for name in ("handoff.sqlite3", "files", "restored"):
            (into / name).rename(self.data / name)
        self.start_again()

    def confirmed(self):
        confirm(self.data)

    def kept(self):
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            return db.execute("SELECT who,registration,color,picture,ident FROM looks ORDER BY who").fetchall()

    def hidden(self):
        with closing(sqlite3.connect(self.data / "handoff.sqlite3")) as db:
            return sorted(r[0] for r in db.execute("SELECT who FROM hidden_assistants"))

    # what is promised

    def test_nothing_is_told_until_the_owner_says_who_stays_hidden(self):
        pair = self.lived()
        kept = self.kept()
        ready = self.made(self.beta, "lark")                       # waits, and would still apply
        lapsed = self.made(PLAIN, "beta")
        self.hide("beta")
        self.hide("beta", False)                                   # seems dead, and came back with the records before
        self.hide("lark")                                          # put out of sight after the backup
        seen = self.read(self.beta)["beta"]["seen"]
        self.put_back()
        self.assertEqual(self.hidden(), [])                        # the records of then know nothing of it
        self.assertEqual((self.screen()["look_check"], self.screen()["look_proposals"]), ("owner", 0))
        for confirmed in (False, True):                            # confirming the restore alone opens nothing
            if confirmed:
                self.confirmed()
            for token in (self.beta, PLAIN, pair["access_token"]):
                told = self.read(token)
                self.assertIn("숨길 비서를 확인", told)
                self.assertIn("숨길 비서를 확인", self.propose(token, "beta", seen=seen)["content"][0]["text"])
            for number in (ready, lapsed):
                refused = self.press(f"apply_looks/{number}")
                self.assertEqual(refused.status_code, 409, refused.text)
            self.assertFalse(any(p["ready"] for p in self.screen("looks")["proposals"]))
            self.assertEqual(self.screen()["look_check"], "owner")
        self.assertFalse(self.tool(PLAIN, "inbox").get("isError"))  # nothing else is shut

        asked = self.screen("look_check")
        self.assertEqual([(a["who"], a["hidden"], a["connected"]) for a in asked["assistants"]],
                         [("beta", False, True), ("lark", False, True), ("가비서", False, True)])
        self.assertEqual(asked["awaiting_confirm"], False)
        got = self.answer(asked, lark=True)
        self.assertEqual(got.status_code, 200, got.text)
        self.assertEqual((self.screen()["look_check"], self.hidden()), (None, ["lark"]))
        self.assertEqual(sorted(self.read(self.beta)), ["beta", "가비서"])
        self.assertEqual(self.screen("looks")["proposals"], [])
        self.assertEqual((self.statuses(self.beta)[ready], self.statuses(PLAIN)[lapsed]), ("stale", "stale"))
        self.hide("lark", False)
        self.assertEqual(self.press(f"apply_looks/{ready}").status_code, 409)
        self.assertEqual(self.kept(), kept)                        # every picture and whom it belongs to, as they were
        self.assertEqual(self.press(f"apply_looks/{self.made(self.beta, 'lark', '#227744')}").status_code, 200)

    def test_the_answer_may_come_before_the_restore_is_confirmed(self):
        self.lived()
        self.put_back()
        asked = self.screen("look_check")
        self.assertTrue(asked["awaiting_confirm"])
        self.assertEqual(self.answer(asked).status_code, 200)      # hiding nobody is an answer too
        self.assertEqual((self.screen()["look_check"], self.hidden()), ("confirm", []))
        self.assertIn("복원 확인이 끝나기 전", self.read(self.beta))
        replayed = self.answer(asked, lark=True)
        self.assertEqual((replayed.status_code, self.hidden()), (409, []), replayed.text)
        self.confirmed()
        self.assertEqual((self.screen()["look_check"], sorted(self.read(self.beta))), (None, ["beta", "lark", "가비서"]))

    def test_an_answer_counts_only_for_what_was_shown(self):
        self.lived()
        self.put_back()
        self.confirmed()
        changes = {
            "hidden": lambda: self.hide("lark"),
            "hidden and shown": lambda: (self.hide("beta"), self.hide("beta", False)),
            "a new token": lambda: Tokens(self.data / "tokens").issue("beta"),
            "a new assistant": lambda: Tokens(self.data / "tokens").issue("delta"),
            "a new consent": lambda: self.connect(who="라온"),
            "restored again": lambda: (self.put_back(), self.confirmed()),
        }
        for name, change in changes.items():
            with self.subTest(name):
                asked = self.screen("look_check")
                change()
                hidden = self.hidden()
                refused = self.answer(asked)
                self.assertEqual((refused.status_code, self.hidden()), (409, hidden), refused.text)
                self.assertEqual(self.screen()["look_check"], "owner")
        asked = self.screen("look_check")
        names = [a["who"] for a in asked["assistants"]]
        for wrong in ({}, None, [], {n: False for n in names[1:]}, {n: False for n in names} | {"없는비서": False},
                      {n: 0 for n in names}, {n: "false" for n in names}):
            with self.subTest(wrong=wrong):
                refused = self.press("look_check", {"basis": asked["basis"], "hidden": wrong})
                self.assertEqual((refused.status_code, self.screen()["look_check"]), (409, "owner"), refused.text)
        self.assertEqual(self.press("look_check", {"hidden": {n: False for n in names}}).status_code, 409)
        self.assertEqual(self.answer(asked).status_code, 200)
        self.assertEqual(self.answer(asked).status_code, 409)      # a second tab

    def test_every_restore_of_the_same_backup_closes_again(self):
        self.lived()
        keys = []
        for _ in range(2):
            self.put_back()
            self.confirmed()
            self.assertEqual(self.screen()["look_check"], "owner")
            self.assertIn("확인", self.read(self.beta))
            with closing(sqlite3.connect(self.data / "handoff.sqlite3")) as db:
                keys.append(recovery.restore_key(db))
            self.assertEqual(self.answer().status_code, 200)
            waiting = self.made(self.beta, "lark", "#227744")
        self.assertNotEqual(*keys)
        self.put_back()
        self.confirmed()
        self.assertEqual(self.answer().status_code, 200)
        self.assertEqual(self.statuses(self.beta)[waiting], "stale")

    def test_a_proposal_that_comes_back_in_the_file_does_not_apply(self):
        """Also one that is put into place after the owner has answered, so that nothing closed it: it was made before the restore."""
        self.lived()
        waiting = self.made(self.beta, "lark")
        aside = self.root / "looks-aside"
        self.stop()
        shutil.copy(self.data / "looks.sqlite3", aside)
        self.start_again()
        self.put_back()
        self.confirmed()
        self.assertEqual(self.answer().status_code, 200)
        self.stop()
        shutil.copy(aside, self.data / "looks.sqlite3")
        self.start_again()
        [back] = self.screen("looks")["proposals"]
        self.assertEqual((back["proposal"], back["ready"]), (waiting, False))
        self.assertEqual(self.press(f"apply_looks/{waiting}").status_code, 409)

    def test_nothing_is_applied_while_held(self):
        """Also a proposal whose marks still hold: applying is shut by itself, not only by what closed earlier proposals."""
        self.lived()
        self.put_back()
        self.confirmed()
        self.assertEqual(self.answer().status_code, 200)
        waiting = self.made(self.beta, "lark", "#227744")

        def recorded(column, value):
            with closing(sqlite3.connect(self.data / "handoff.sqlite3")) as db, db:
                db.execute(f"UPDATE recovery_state SET {column}=?", (value,))
        for column in ("looks_checked", "confirmed"):
            with self.subTest(column):
                recorded(column, 0)
                refused = self.press(f"apply_looks/{waiting}")
                self.assertEqual(refused.status_code, 409, refused.text)
                recorded(column, 1)
        self.assertEqual(self.press(f"apply_looks/{waiting}").status_code, 200)

    def test_the_preissued_app_and_a_new_consent_read_only_afterwards(self):
        self.lived()
        self.let_phone_in()
        self.backup()
        self.put_back()
        self.confirmed()
        self.assertIn("확인", self.read(self.let_phone_in()["access_token"]))
        self.assertIn(PHONE, [a["who"] for a in self.screen("look_check")["assistants"]])
        self.assertEqual(self.answer(**{PHONE: True}).status_code, 200)
        self.assertNotIn(PHONE, self.read(self.let_phone_in()["access_token"]))  # hidden itself, it still reads the others
        self.assertEqual(self.hidden(), [PHONE])

    def let_phone_in(self):
        verifier, challenge = live.pkce()
        answered = self.approve(self.ticket(MOBILE, challenge), PHONE)
        self.assertEqual(answered.status_code, 200, answered.text)
        got = self.redeem(MOBILE, answered.headers["refresh"].split("code=")[1].split("&")[0], verifier)
        self.assertEqual(got.status_code, 200, got.text)
        return got.json()

    def test_only_the_owners_own_page_answers(self):
        self.lived()
        self.put_back()
        asked = self.screen("look_check")
        body = {"basis": asked["basis"], "hidden": {a["who"]: False for a in asked["assistants"]}}
        for headers in ({}, {"Authorization": f"Bearer {PLAIN}"}):
            self.assertEqual(self.web.get("/api/look_check", headers=headers).status_code, 401)
            self.assertEqual(self.web.post("/api/look_check", json=body, headers={"Origin": self.url} | headers).status_code, 401)
        for headers in ({"Origin": "https://elsewhere.example"}, {"Origin": ""}, {"Content-Type": "text/plain"}):
            self.assertEqual(self.press("look_check", body, **headers).status_code, 403)
        self.assertEqual(self.screen()["look_check"], "owner")

    def test_an_exercise_never_tells_anything(self):
        self.lived()
        self.stop()
        into = self.root / "exercise-data"
        backup_files.restore(self.root / "repo", into, self.key, journal=self.root / "file-journal", checkpoint=self.root / "file-checkpoint",
                             expect_head=backup_files.head_line(json.loads(json.loads((self.root / "repo" / "head.json").read_text())["body"])),
                             exercise_journal=self.root / "exercise")
        for old in self.data.glob("handoff.sqlite3*"):
            old.unlink()
        (into / "handoff.sqlite3").rename(self.data / "handoff.sqlite3")
        self.start_again()
        self.assertEqual(self.answer().status_code, 200)
        with self.assertRaisesRegex(backup_files.Failed, "exercise"):
            confirm(self.data)
        self.assertIn("복원 확인이 끝나기 전", self.read(self.beta))


for name in [n for n in dir(live.Live) if n.startswith("test_")]:  # its own tests run where they are
    setattr(Restored, name, None)


class Answering(World):
    """The answer itself, on the stores: all of it or nothing, and once."""

    def setUp(self):
        super().setUp()
        self.save("beta", color="#c0396b")
        self.number = self.propose(self.change("gamma", color="#227744"))["proposal"]
        recovery.prepare_restore(self.store.path, real_recovery=True)
        recovery.confirm_restore(self.store.path)
        self.looks.marks = looks_marks(self)

    def ask(self):
        asked = self.chats.look_check(self.looks)
        return asked["basis"], {a["who"]: a["who"] == "beta" for a in asked["assistants"]}

    def state(self):
        with closing(sqlite3.connect(self.data / "looks.sqlite3")) as db:
            waiting = db.execute("SELECT status FROM proposals WHERE id=?", (self.number,)).fetchone()[0]
        return self.chats.hiding()[0], self.chats.looks_held(), waiting

    def test_a_failure_leaves_it_to_be_answered_again(self):
        untouched = (set(), "owner", "pending")
        with mock.patch.object(self.looks, "end_waiting", side_effect=Refused("지어낸 실패")):
            with self.assertRaises(Refused):
                self.chats.check_looks(self.looks, *self.ask())
        self.assertEqual(self.state(), untouched)
        with mock.patch.object(recovery, "mark_looks_checked", side_effect=RuntimeError("made-up crash")):
            with self.assertRaises(RuntimeError):
                self.chats.check_looks(self.looks, *self.ask())
        self.assertEqual(self.state(), (set(), "owner", "stale"))   # closed early is safe; nothing else was kept
        self.chats.check_looks(self.looks, *self.ask())
        self.assertEqual(self.state(), ({"beta"}, None, "stale"))

    def test_a_file_of_looks_that_cannot_be_written_keeps_it_shut(self):
        path = self.data / "looks.sqlite3"
        path.chmod(0o400)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.W_OK):
            self.skipTest("this user writes what is not writable")
        with self.assertRaisesRegex(Refused, "저장하지 않았어요"):
            self.chats.check_looks(self.looks, *self.ask())
        self.assertEqual(self.chats.looks_held(), "owner")

    def test_two_answers_at_once_count_once(self):
        answer, said = self.ask(), []

        def press():
            try:
                said.append(self.chats.check_looks(self.looks, *answer))
            except Refused as e:
                said.append(str(e))
        threads = [threading.Thread(target=press) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(type(x).__name__ for x in said), ["dict", "str"])

    def test_one_backup_put_back_twice_in_one_second_is_told_apart(self):
        """The number of a restore is the time or the one before plus one, so two restores of one backup can share it."""
        keys = []
        for name in ("once", "twice"):
            copy = self.data / name  # the same records, as each restore of one backup finds them
            with closing(sqlite3.connect(self.store.path)) as db, closing(sqlite3.connect(copy)) as into:
                db.backup(into)
            recovery.prepare_restore(copy, real_recovery=True, now=1)
            with closing(sqlite3.connect(copy)) as db:
                keys.append(recovery.restore_key(db))
        self.assertEqual(keys[0].split(":")[0], keys[1].split(":")[0])
        self.assertNotEqual(*keys)

    def test_records_an_earlier_program_put_back_are_asked_about(self):
        """Its restore writes the row anew without what it does not know of."""
        self.chats.check_looks(self.looks, *self.ask())
        self.assertIsNone(self.chats.looks_held())
        with closing(sqlite3.connect(self.store.path)) as db, db:
            row = db.execute("SELECT epoch,link_generation FROM recovery_state").fetchone()
            db.execute("DELETE FROM recovery_state")
            db.execute("INSERT INTO recovery_state(id,epoch,confirmed,purpose,link_generation) VALUES(1,?,1,'recovery',?)", (row[0] + 1, row[1] + 1))
        self.assertEqual(self.chats.looks_held(), "owner")
        with self.assertRaises(Refused):
            self.chats.sharing()
        self.chats.check_looks(self.looks, *self.ask())
        self.assertIsNone(self.chats.looks_held())

    def test_records_restored_before_this_was_kept_are_asked_once(self):
        """Their row of the restore has no place for the answer until it is given, and nothing at the start makes one."""
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("ALTER TABLE recovery_state DROP COLUMN looks_checked")
            db.execute("ALTER TABLE recovery_state DROP COLUMN restore_id")
        self.assertEqual(self.chats.looks_held(), "owner")
        self.chats.check_looks(self.looks, *self.ask())
        self.assertIsNone(self.chats.looks_held())
        self.assertEqual(recovery.restore_status(self.store.path)["looks_checked"], True)

    def test_records_never_restored_keep_their_marks_and_are_never_asked(self):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("DELETE FROM recovery_state")
        plain = registration_marks(self.tokens)()("alpha")
        self.assertEqual(registration_marks(self.tokens, None, self.chats.restore_key)()("alpha"), plain)
        self.assertEqual((self.chats.looks_held(), self.chats.look_check(self.looks)), (None, {"held": None}))
        with self.assertRaises(Refused):
            self.chats.check_looks(self.looks, "made-up", {})
        self.assertEqual(self.chats.sharing(), self.chats.hiding())


def looks_marks(world):
    return registration_marks(world.tokens, None, world.chats.restore_key)


if __name__ == "__main__":
    unittest.main()
