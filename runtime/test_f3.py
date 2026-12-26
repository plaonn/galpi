"""Registration changes across the actual loopback MCP, owner and admin paths. All data is synthetic."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from admin import hash_password, write_private
from grants import Grants
import test_looks
import test_oauth
import test_preissued as lark
import test_registration
import test_server

setUpModule = test_oauth.setUpModule
WHO = lark.WHO


class RegistrationBoundary(unittest.TestCase):
    def setUp(self):
        # Use one server for the two existing client fixtures.
        self.app = app = lark.Mobile()
        self.addCleanup(app.doCleanups)
        app.setUp()
        write_private(app.data / "web-password", hash_password(test_server.PASSWORD))
        self.files = files = test_registration.Served()
        self.addCleanup(files.doCleanups)
        files.url, files.data = app.url, app.data
        files.owner = files.browser()
        self.chat = app.call(lark.HELD, "open_chat", title="예시")["id"]

    def row(self):
        return next((r for r in self.files.owner.get("/api/looks").json()["looks"] if r["who"] == WHO), {})

    def save(self):
        seen = self.row()["registration"]
        self.assertEqual(self.files.post("looks", who=WHO, registration=seen, color="#003366",
                                         picture=test_looks.sent(test_looks.png())).status_code, 200)
        return seen, self.row()["look"]["picture"]

    def share(self, on, status=200):
        self.assertEqual(self.files.post("share/F-1", who=WHO, on=on).status_code, status)

    def oauth_only(self):
        _, pair = self.app.connect(lark.MOBILE, WHO)
        self.assertNotEqual(self.app.admin("drop-token", WHO), 0)
        rotated = self.app.proven(pair)
        self.assertEqual(self.app.admin("drop-token", WHO), 0)
        self.assertEqual(self.app.status(lark.HELD), 401)
        return rotated

    def test_dual_blocks_both_but_keeps_records_and_the_unchanged_static_registration(self):
        a, f = self.app, self.files
        self.assertEqual(f.attach(self.chat).status_code, 200)
        seen, picture = self.save()
        link = a.call(lark.HELD, "new_work_link")
        _, pair = a.connect(lark.MOBILE, WHO)
        for token in (lark.HELD, pair["access_token"]):
            self.assertEqual(a.call(token, "inbox")["me"], WHO)
            self.assertEqual(a.call(token, "new_work_link"), link)
            self.assertFalse(f.reads(token, self.chat))
        self.assertTrue(self.row()["dual"])
        self.assertIsNone(self.row()["registration"])
        self.assertEqual(f.owner.get(picture).status_code, 404)
        self.assertEqual(f.post("looks", who=WHO, registration=seen, color="#000000").status_code, 409)
        self.assertEqual(f.on_screen(self.chat)["suspended"], [WHO])
        self.assertEqual(f.attach(self.chat).status_code, 409)
        self.share(True, 409)
        rotated = a.again(lark.MOBILE, pair["refresh_token"]).json()
        self.assertFalse(f.reads(rotated["access_token"], self.chat))
        a.restart(preissued=lark.ENTRY2)
        self.assertEqual(a.status(rotated["access_token"]), 401)
        self.assertTrue(f.reads(lark.HELD, self.chat))
        self.assertEqual(f.owner.get(picture).status_code, 200)
        a.restart(preissued=lark.ENTRY)
        self.share(False)
        a.web.post("/revoke", data={"token": rotated["refresh_token"], "client_id": lark.ID})
        self.assertEqual(a.status(rotated["access_token"]), 401)
        self.assertFalse(f.reads(lark.HELD, self.chat))
        self.assertEqual(self.row()["registration"], seen)
        self.share(True)
        self.assertTrue(f.reads(lark.HELD, self.chat))

    def test_oauth_only_needs_its_own_grant_and_look_and_keeps_them_across_refresh_only(self):
        a, f = self.app, self.files
        self.assertEqual(f.attach(self.chat).status_code, 200)
        first, old_picture = self.save()
        pair = self.oauth_only()
        self.assertFalse(f.reads(pair["access_token"], self.chat))
        self.assertEqual(f.owner.get(old_picture).status_code, 404)
        self.assertNotEqual(self.row()["registration"], first)
        self.assertIsNone(self.row()["look"])
        self.share(True)
        seen, picture = self.save()
        rotated = a.again(lark.MOBILE, pair["refresh_token"]).json()
        token = rotated["access_token"]
        self.assertEqual(self.row()["registration"], seen)
        self.assertTrue(f.reads(token, self.chat))
        self.assertFalse(f.reads(test_oauth.PLAIN, self.chat))
        for path in ("/api/looks", picture):
            self.assertEqual(a.web.get(path, headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        _, new = a.connect(lark.MOBILE, WHO)
        self.assertEqual(a.status(token), 401)
        self.assertEqual(a.again(lark.MOBILE, rotated["refresh_token"]).status_code, 400)
        self.assertFalse(f.reads(new["access_token"], self.chat))
        self.assertEqual(f.owner.get(picture).status_code, 404)
        self.assertNotEqual(self.row()["registration"], seen)
        self.share(True)
        self.assertTrue(f.reads(new["access_token"], self.chat))
        a.restart(preissued=lark.ENTRY2)
        _, replacement = a.connect(lark.MOBILE2, WHO, replace="yes")
        self.assertFalse(f.reads(replacement["access_token"], self.chat))
        self.assertEqual(f.attach(self.chat).status_code, 200)
        self.assertEqual(a.call(replacement["access_token"], "list_attachments")["total"], 1)

    def test_disabled_removed_and_withdrawn_are_distinct(self):
        a, f = self.app, self.files
        token = self.oauth_only()["access_token"]
        self.assertEqual(f.attach(self.chat).status_code, 200)
        _, picture = self.save()
        for withdraw in (False, True):
            a.restart(preissued=None, assistants=["가비서", WHO])  # old ID is not a registered ordinary app
            self.assertEqual(a.status(token), 401)
            self.assertNotIn(WHO, f.owner.get("/api/state").json()["assistants"])
            self.assertEqual(f.owner.get(picture).status_code, 404)
            self.share(True, 409)
            if withdraw:
                self.share(False)
            a.restart(preissued=lark.ENTRY, assistants=["가비서"])
            self.assertEqual(f.reads(token, self.chat), not withdraw)
            self.assertEqual(f.owner.get(picture).status_code, 200)
        self.share(True)
        self.assertEqual(a.admin("revoke", WHO), 0)
        self.assertEqual(a.status(token), 401)
        self.assertEqual(f.owner.get(picture).status_code, 404)
        self.share(False)
        self.assertNotIn("again", f.on_screen(self.chat))

    def test_records_put_back_end_the_grants_the_look_and_the_proof_of_rotation(self):
        a, f = self.app, self.files
        token = self.oauth_only()["access_token"]
        self.assertEqual(f.attach(self.chat).status_code, 200)
        seen, picture = self.save()
        grants = Grants(a.data / "oauth.sqlite3")
        aud = a.url + "/mcp"
        self.assertTrue(grants.rotation_ready(WHO, lark.ID, aud))
        (a.data / "restored").touch()  # what a restore leaves
        a.restart()
        self.assertEqual(a.status(token), 200)  # still signed in, as another registration
        self.assertFalse(grants.rotation_ready(WHO, lark.ID, aud))
        self.assertFalse(f.reads(token, self.chat))
        self.assertEqual(f.owner.get(picture).status_code, 404)
        self.assertNotEqual(self.row()["registration"], seen)
        self.share(True)
        self.assertTrue(f.reads(token, self.chat))

    def test_other_tool_apps_need_their_own_grant(self):
        a, f = self.app, self.files
        self.assertEqual(f.attach(self.chat).status_code, 200)
        self.assertEqual(f.attach(self.chat, "공유하지 않을 파일").status_code, 200)
        _, first = a.connect(a.app(), "가비서")
        _, second = a.connect(a.app(test_oauth.CLAUDE), "라온")

        def refusal(token, tool, **args):
            told = a.call(token, tool, **args)
            self.assertIsInstance(told, str, (tool, args))
            return told

        def shared(token, on):
            """Another assistant, through the attachment tools only: the one file let to it and nothing of the conversation it is in."""
            listed = a.call(token, "list_attachments")
            if on:
                self.assertEqual([x["id"] for x in listed["files"]], ["F-1"])
                told = a.call(token, "read_attachment", file="F-1")
                for seen in (listed["files"][0], told):
                    self.assertFalse({"chat", "message"} & set(seen), seen)
                f.assert_no_secrets(json.dumps([listed, told]))
            else:
                self.assertEqual(listed, {"total": 0, "files": []})
                self.assertEqual(refusal(token, "read_attachment", file="F-1"), refusal(token, "read_attachment", file="F-999"))
            self.assertEqual(refusal(token, "read_attachment", file="F-2"), refusal(token, "read_attachment", file="F-999"))
            self.assertEqual(refusal(token, "read_chat", chat=self.chat), refusal(token, "read_chat", chat="H-999999"))  # a grant opens a file, not a conversation

        def owner():
            """The assistant whose conversation it is: both files, on the tools and on its own words, whatever is let to others."""
            self.assertEqual([x["id"] for x in a.call(lark.HELD, "list_attachments")["files"]], ["F-2", "F-1"])
            seen = a.call(lark.HELD, "read_chat", chat=self.chat)
            self.assertEqual([x["id"] for m in seen["waiting"] for x in m["files"]], ["F-1", "F-2"])

        for on in (False, True, False, True):
            self.assertEqual(f.post("share/F-1", who="가비서", on=on).status_code, 200)
            shared(first["access_token"], on)
            shared(second["access_token"], False)
            owner()
        _, again = a.connect(a.app(), "가비서", replace="yes")  # another app takes the name: what was let stays behind
        self.assertEqual(a.status(first["access_token"]), 401)
        shared(again["access_token"], False)
        self.assertEqual(f.post("share/F-1", who="가비서", on=True).status_code, 200)
        shared(again["access_token"], True)
        owner()


class EarlierShapes(unittest.TestCase):
    """oauth.sqlite3 as the two branches that met here left it, and an earlier program writing to it afterwards. The clock stands still."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "oauth.sqlite3"

    def grants(self):
        return Grants(self.path, lambda: 1_800_000_000)

    def drop(self, table, triggers):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            for trigger in triggers:
                db.execute(f"DROP TRIGGER {trigger}")
            db.execute(f"DROP TABLE {table}")

    def rotated(self):
        _, refresh, _ = self.grants().connect("elm", "app", "aud")
        _, second = self.grants().refresh(refresh, "app")
        access, _ = self.grants().refresh(second, "app")
        self.grants().confirm_use(access, "aud")
        self.assertTrue(self.grants().rotation_ready("elm", "app", "aud"))

    def test_a_file_with_rotations_only_gets_marks_and_proves_nothing_until_new_rotations(self):
        self.rotated()
        self.drop("generations", ("generation_made", "generation_anew", "generation_ended"))
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("DROP TABLE receipts")
        grants = self.grants()
        self.assertTrue(grants.generation("elm"))
        self.assertFalse(grants.rotation_ready("elm", "app", "aud"))

    def test_a_file_with_marks_only_keeps_them_and_proves_no_rotation_by_itself(self):
        self.rotated()
        mark = self.grants().generation("elm")
        self.drop("rotations", ("rotations_inserted", "rotations_updated", "rotations_deleted"))
        self.assertEqual(self.grants().generation("elm"), mark)
        self.assertFalse(self.grants().rotation_ready("elm", "app", "aud"))

    def test_a_consent_in_the_same_second_from_either_program_ends_both(self):
        self.rotated()
        first = self.grants().generation("elm")
        self.rotated()
        second = self.grants().generation("elm")
        self.assertNotEqual(first, second)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:  # the statement every earlier version connects with
            db.execute("INSERT INTO connections VALUES('elm','app',1800000000) ON CONFLICT(who) DO UPDATE SET client=excluded.client, at=excluded.at")
        self.assertNotIn(self.grants().generation("elm"), (first, second, None))
        self.assertFalse(self.grants().rotation_ready("elm", "app", "aud"))
