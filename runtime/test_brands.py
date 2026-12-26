"""Which assistant looks like which product: the owner says so by registered name, and nothing else does."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from starlette.testclient import TestClient

from chat import Chats
from store import Store
import web

HERE = Path(__file__).parent


class Brands(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "brands.json"
        self.names = {"alpha", "beta", "gamma"}
        self.s = Store(Path(folder.name) / "db", lambda: self.names)
        self.c = Chats(self.s)
        self.app = web.Web(self.s, Path(folder.name) / "none", chats=self.c, brands=self.file)
        self.app._logged_in = lambda request: True
        self.client = TestClient(self.app, base_url="https://testserver")

    def say(self, **mapping):
        self.file.write_text(json.dumps(mapping))

    def shown(self):
        return self.client.get("/api/state").json()["brands"]

    def turns(self, ref):
        """The faces down the record's page, one for each turn: (class, what is drawn in the circle)."""
        text = self.client.get("/" + ref).text
        return [(part.split('"')[0].split()[0], part.split('aria-hidden="true">')[1].split("</i>")[0]) for part in text.split('<div class="turn ')[1:]]

    def handed(self):
        ref = self.s.create_task("alpha", "제목", "목적", "기준", "beta", review=True)["task"]["id"]
        self.s.done("beta", ref, 1, "completed", "했습니다")
        return ref

    def test_only_a_name_written_down_gets_a_products_look(self):
        self.assertEqual(self.shown(), {})  # no file
        ref = self.handed()
        self.assertEqual(self.turns(ref)[0], ("other", "B"))
        self.say(beta="claude")
        self.assertEqual(self.shown(), {"beta": {"kind": "claude"}})  # without a restart
        self.assertEqual(self.turns(ref)[0], ("claude", "B"))  # its colour around its initial
        self.assertIn(("other", "A"), self.turns(ref))
        # a name that says a product is not taken for it
        self.names |= {"Claude", "chatgpt-helper"}
        self.assertEqual(list(self.shown()), ["beta"])
        other = self.s.create_task("alpha", "둘", "목적", "기준", "Claude")["task"]["id"]
        self.assertEqual(self.turns(other)[-1], ("other", "C"))

    def test_registering_others_changes_nothing_and_a_new_name_is_nobody_yet(self):
        self.say(beta="chatgpt", gamma="spruce")
        ref, before = self.handed(), self.shown()
        looks = self.turns(ref)
        self.names |= {"aaa"}  # sorts before all of them
        self.assertEqual((self.shown(), self.turns(ref)), (before, looks))
        self.names -= {"beta"}
        self.names |= {"beta-2"}
        renamed = self.s.create_task("alpha", "새 이름", "목적", "기준", "beta-2")["task"]["id"]
        self.assertNotIn("beta-2", self.shown())
        self.assertEqual(self.turns(renamed)[-1], ("other", "B"))
        self.assertEqual(self.turns(ref), looks)  # what the old name did keeps its look

    def test_a_mistake_in_the_file_leaves_the_plain_look_and_the_screens_up(self):
        ref = self.handed()
        for text in ('{"beta": ', '["beta"]', '"claude"', '{"beta": ["claude"]}', '{"beta": "Claude", "user": "claude", "system": "lark"}'):
            with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()):
                self.file.write_text(text)
                self.assertEqual(self.shown(), {})
                self.assertEqual(self.turns(ref)[0], ("other", "B"))
                self.assertEqual(self.client.get("/records").status_code, 200)

    def test_no_companys_mark_is_here_to_be_drawn_or_given_out(self):
        self.say(alpha="lark", beta="chatgpt", gamma="claude")
        ref = self.handed()
        self.assertFalse((HERE / "marks").exists())
        self.assertFalse((HERE / "icons.py").exists())
        self.assertEqual([path for path, (_, kind, _) in web.KEPT.items() if kind.startswith("image/")], ["/icon.png"])  # 갈피's own
        for path in (f"/{ref}", "/records"):
            text = self.client.get(path).text
            self.assertFalse(any(drawn in text for drawn in ("<svg", "<img", "<image", "<symbol", "<use")), path)
        for logged_in in (False, True):
            self.app._logged_in = lambda request: logged_in
            for name in ("lark.svg", "chatgpt.svg", "claude.svg", "spruce.png"):
                got = self.client.get(f"/mark-{name}", follow_redirects=False)
                self.assertFalse(got.headers.get("content-type", "").startswith("image/"), name)


if __name__ == "__main__":
    unittest.main()
