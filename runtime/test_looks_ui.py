"""Setting how an assistant looks, from the real login page on, in Chrome and WebKit, wide and narrow. The server is the one server.py makes,
behind TLS made for this run; every picture and name is made up. Needs playwright, Chrome and openssl, and is skipped without them:
  See the test commands in README.md.
Set LOOKS_SHOTS to a folder to keep a picture of each step.
"""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

import uvicorn

from admin import Tokens, hash_password, write_private
from chat import Chats
from grants import Grants
from server import make_app
from store import Store
from test_looks import PASSWORD, png

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None

SHOTS = os.environ.get("LOOKS_SHOTS")
WIDTHS = {"wide": {"viewport": {"width": 1280, "height": 850}}, "narrow": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}}
JPEG = """() => { const c = document.createElement("canvas"); c.width = 640; c.height = 400; const p = c.getContext("2d");
  p.fillStyle = "#c01010"; p.fillRect(0, 0, 640, 400); p.fillStyle = "#10a010"; p.fillRect(220, 100, 200, 200); return c.toDataURL("image/jpeg", .92).split(",")[1]; }"""
MIDDLE = """(img) => { const c = document.createElement("canvas"); c.width = img.naturalWidth; c.height = img.naturalHeight; const p = c.getContext("2d");
  p.drawImage(img, 0, 0); return [img.naturalWidth, img.naturalHeight, [...p.getImageData(48, 48, 1, 1).data].slice(0, 3)]; }"""


def tagged(jpeg):
    """The same picture with a comment and an application block that say made-up things about it."""
    part = lambda mark, body: bytes((0xFF, mark)) + (len(body) + 2).to_bytes(2, "big") + body
    return jpeg[:2] + part(0xE1, b"Exif\0\0MM\0*\0\0\0\x08\0\0made-up-camera") + part(0xFE, b"made-up-place") + jpeg[2:]


@unittest.skipUnless(sync_playwright and shutil.which("openssl"), "playwright or openssl is not installed")
class Settings(unittest.TestCase):
    engine = "chromium"

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.tokens = Tokens(self.data / "tokens")
        for name in ("alpha", "beta"):
            self.tokens.issue(name)
        write_private(self.data / "web-password", hash_password(PASSWORD))
        write_private(self.data / "oauth.json", json.dumps({"base": "https://localhost", "owner": "owner@example.com", "assistants": ["alpha", "beta"],
                                                            "login_check": "http://127.0.0.1:1/oauth2/auth"}))  # for a sign-in beside a token
        store = Store(self.data / "handoff.sqlite3", lambda: {"alpha", "beta"})
        chats = Chats(store)
        home = {c["who"]: c["id"] for c in chats.state()["chats"]}
        for who, words in (("alpha", "지어낸 첫 말"), ("beta", "지어낸 둘째 말")):
            chats.say(home[who], words)
            chats.reply(who, home[who], [chats.read(home[who])["waiting"][-1]["id"]], "네, 알겠습니다.", "noted")
        self.home, self.task = home, store.create_task("alpha", "지어낸 작업", "목적", "기준", "beta")["task"]["id"]
        key, cert = self.data / "key.pem", self.data / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-keyout", key, "-out", cert],
                       check=True, capture_output=True)
        server = uvicorn.Server(uvicorn.Config(make_app(self.data, ["localhost"]), port=0, log_level="critical", ssl_keyfile=str(key), ssl_certfile=str(cert)))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        while not server.started:
            time.sleep(0.02)
        self.url = "https://localhost:%d" % server.servers[0].sockets[0].getsockname()[1]
        play = sync_playwright().start()
        self.addCleanup(play.stop)
        try:
            self.browser = getattr(play, self.engine).launch()
        except Error:
            self.skipTest(f"{self.engine} is not installed")
        self.addCleanup(self.browser.close)

    def open(self, width):
        context = self.browser.new_context(ignore_https_errors=True, **WIDTHS[width])
        self.addCleanup(context.close)
        context.add_init_script("window.__refused = []; addEventListener('securitypolicyviolation', (e) => __refused.push(e.violatedDirective + ' ' + e.blockedURI));")
        page = context.new_page()
        page.set_default_timeout(10_000)
        self.broken = []
        # leaving the record page, which asks for view transitions, for the app, which does not, is reported by Chrome: not ours to judge here
        page.on("pageerror", lambda error: "ViewTransition opt-in" in str(error) or self.broken.append(str(error)))
        page.goto(self.url + "/")
        page.fill("input[name=password]", PASSWORD)
        page.click("button")
        page.wait_for_selector("#main .head")
        return context, page

    def shot(self, page, name):
        self.assertEqual(page.evaluate("__refused"), [])  # before the picture: taking one puts a style into the page
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/{self.engine}-{name}.png")
            page.evaluate("__refused.length = 0")

    def settings(self, page, width, who=None):
        if width == "narrow":
            page.goto(self.url + "/#chats")
            page.locator("#main .looks-open").click()
        else:
            page.locator("#looks-open").click()
        page.locator("dialog[open] .looked").first.wait_for()
        if who:
            page.locator(f"dialog button[data-who='{who}']").click()
            page.wait_for_selector("dialog canvas.look-preview")

    def save(self, page):
        page.locator("dialog button[type=submit]").click()
        page.wait_for_selector("dialog", state="hidden")

    def faces(self, page, width):
        """The first circle of each assistant in the list of conversations."""
        if width == "narrow":
            page.goto(self.url + "/#chats")
            return lambda who: page.locator(f"#main section.who[aria-label='{who}'] .root .avatar")
        return lambda who: page.locator(f"#chats section.who[aria-label='{who}'] .root .avatar")

    def fits(self, page):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
        box = page.locator("dialog").bounding_box()
        self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= page.viewport_size["width"] + .5, box)
        self.assertEqual(page.evaluate("document.querySelector('dialog').scrollWidth - document.querySelector('dialog').clientWidth"), 0)
        small = page.evaluate("""() => [...document.querySelectorAll("dialog button, dialog .swatch, dialog input[type=file], dialog input[type=color]")]
            .filter((e) => e.getBoundingClientRect().height < 43.5).map((e) => e.outerHTML.slice(0, 80))""")
        self.assertEqual(small, [])

    def test_set_change_and_reset(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                self.flow(width)

    def flow(self, width):
        context, page = self.open(width)
        face = self.faces(page, width)
        self.assertEqual(face("alpha").inner_text(), "A")
        self.assertEqual(face("alpha").locator("img").count(), 0)

        self.settings(page, width)
        self.assertEqual(page.locator("dialog .looked small").all_inner_texts(), ["기본 모양", "기본 모양"])
        self.fits(page)
        self.shot(page, f"{width}-1-list")
        page.locator("dialog button[data-who='alpha']").click()
        page.wait_for_selector("dialog canvas.look-preview")
        chooser = page.locator("dialog input[type=file]")

        # a file that is not a picture of the two kinds is turned away and nothing is sent
        chooser.set_input_files({"name": "x.svg", "mimeType": "image/svg+xml", "buffer": b"<svg xmlns='http://www.w3.org/2000/svg'/>"})
        page.wait_for_selector("dialog .warn:has-text('PNG나 JPEG')")
        chooser.set_input_files({"name": "x.png", "mimeType": "image/png", "buffer": b"not a picture"})
        page.wait_for_selector("dialog .warn:has-text('읽지 못했어요')")

        jpeg = tagged(base64.b64decode(page.evaluate(JPEG)))
        chooser.set_input_files({"name": "made-up-name.jpg", "mimeType": "image/jpeg", "buffer": jpeg})
        page.wait_for_function("() => document.querySelector('dialog canvas').getContext('2d').getImageData(48, 48, 1, 1).data[1] > 120")
        page.locator("dialog .swatch", has_text="보라").click()
        self.fits(page)
        box = page.locator("dialog canvas").bounding_box()
        self.assertEqual((box["width"], box["height"]), (64, 64))  # a circle, not stretched by a rule meant for something else
        self.shot(page, f"{width}-2-edit")
        with page.expect_request(lambda r: r.url.endswith("/api/looks") and r.method == "POST") as posted:
            self.save(page)
        body = posted.value.post_data_json
        self.assertEqual(sorted(body), ["color", "picture", "registration", "who"])
        self.assertLess(len(posted.value.post_data), 60_000)

        face = self.faces(page, width)
        picture = face("alpha").locator("img")
        picture.wait_for()
        address = picture.get_attribute("src")
        self.assertRegex(address, r"^/look/[0-9a-f]{32}$")
        page.wait_for_function("(src) => [...document.querySelectorAll(`img[src='${src}']`)].some((i) => i.complete && i.naturalWidth)", arg=address)
        wide_, high, (r, g, b) = picture.evaluate(MIDDLE)
        self.assertEqual((wide_, high, g > 120 and r < 90), (96, 96, True))  # the middle of the wide picture
        kept = context.request.get(self.url + address)
        self.assertEqual((kept.status, kept.headers["cache-control"]), (200, "private, no-cache"))
        self.assertNotIn(b"made-up", kept.body())
        self.assertEqual(face("beta").locator("img").count(), 0)
        hue = page.evaluate("() => getComputedStyle(document.querySelector('section.who.own')).getPropertyValue('--hue').trim()")
        self.assertRegex(hue, r"^#[0-9a-f]{6}$")
        self.shot(page, f"{width}-3-list")

        page.goto(f"{self.url}/#chat/{self.home['alpha']}")
        page.locator(f"#main .head .avatar.own img[src='{address}']").wait_for()
        self.shot(page, f"{width}-4-chat")

        for path in ("/records", f"/{self.task}"):
            with page.expect_response(lambda r: r.url.endswith(address)) if path == "/records" else _nothing():
                page.goto(self.url + path)
            page.locator("svg.tint:visible", has=page.locator(f"image[href='{address}']")).first.wait_for()  # on a phone the list is put aside
        self.shot(page, f"{width}-5-record")

        page.goto(self.url + "/")  # a new page: what was saved is there, and only the colour is changed
        page.wait_for_selector("#main .head")
        self.settings(page, width, "alpha")
        page.wait_for_function("() => document.querySelector('dialog canvas').getContext('2d').getImageData(48, 48, 1, 1).data[1] > 120")
        page.locator("dialog .swatch", has_text="초록").click()
        self.save(page)
        face = self.faces(page, width)
        face("alpha").locator(f"img[src='{address}']").wait_for()

        self.settings(page, width, "alpha")  # without the picture: the initial on the colour
        page.locator("dialog button", has_text="그림 빼기").click()
        self.save(page)
        face = self.faces(page, width)
        page.wait_for_function("() => [...document.querySelectorAll('section.who[aria-label=alpha] .root .avatar')].some((a) => !a.querySelector('img') && a.classList.contains('tinted'))")
        self.assertEqual(face("alpha").inner_text(), "A")
        self.assertEqual(face("alpha").evaluate("(e) => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color]"), ["rgb(27, 127, 75)", "rgb(255, 255, 255)"])
        self.assertEqual(context.request.get(self.url + address).status, 404)
        self.shot(page, f"{width}-6-colour")

        self.settings(page, width, "alpha")
        page.locator("dialog button", has_text="기본 모양으로 되돌리기").click()
        page.wait_for_selector("dialog", state="hidden")
        face = self.faces(page, width)
        page.wait_for_function("() => !document.querySelector('.avatar.own')")
        self.assertEqual(face("alpha").inner_text(), "A")
        self.shot(page, f"{width}-7-reset")
        self.assertEqual(self.broken, [])

    def test_a_replaced_registration_loses_it_on_the_open_page(self):
        context, page = self.open("wide")
        self.settings(page, "wide", "alpha")
        page.locator("dialog input[type=file]").set_input_files({"name": "a.png", "mimeType": "image/png", "buffer": png(200, 120, (30, 90, 200))})
        page.wait_for_function("() => document.querySelector('dialog canvas').getContext('2d').getImageData(48, 48, 1, 1).data[2] > 150")
        self.save(page)
        face = self.faces(page, "wide")
        address = face("alpha").locator("img").get_attribute("src")

        self.settings(page, "wide", "alpha")  # drawn before the token is replaced
        self.tokens.issue("alpha")
        page.locator("dialog .swatch", has_text="분홍").click()
        page.locator("dialog button[type=submit]").click()
        page.wait_for_selector("dialog .warn:has-text('등록이 바뀌었어요')")
        page.locator("dialog button", has_text="취소").click()
        self.assertEqual(context.request.get(self.url + address).status, 404)
        page.wait_for_function("() => !document.querySelector('.avatar.own')", timeout=25_000)  # at the next look, by itself
        self.settings(page, "wide")
        self.assertIn("새로 등록돼 기본 모양이에요", page.locator("dialog button[data-who=alpha]").inner_text())
        page.locator("dialog button", has_text="닫기").click()

        names = self.tokens.load()  # taken away altogether: the setting that is left can be taken away
        names.pop("alpha")
        write_private(self.tokens.path, "".join(f"{n}:{d}\n" for n, d in names.items()))
        self.settings(page, "wide")
        page.locator("dialog button[data-who=alpha]", has_text="연결 끊김").click()
        page.locator("dialog button[type=submit]", has_text="저장한 모양 지우기").click()
        page.wait_for_selector("dialog", state="hidden")
        self.settings(page, "wide")
        self.assertEqual(page.locator("dialog .looked b").all_inner_texts(), ["beta"])
        self.assertEqual(self.broken, [])

    def test_a_token_and_a_sign_in_together_say_why_the_look_is_the_default(self):
        grants = Grants(self.data / "oauth.sqlite3")
        for app in ("made-up app a", "made-up app b"):
            grants.register(app, {})
        for width in WIDTHS:
            with self.subTest(width=width):
                context, page = self.open(width)
                press = (lambda it: it.tap()) if width == "narrow" else (lambda it: it.click())
                self.settings(page, width, "alpha")
                press(page.locator("dialog .swatch", has_text="분홍"))
                self.save(page)
                grants.connect("alpha", "made-up app a", "https://localhost/mcp")  # alpha has a saved look, beta none
                grants.connect("beta", "made-up app b", "https://localhost/mcp")
                for who, kept in (("alpha", True), ("beta", False)):
                    self.settings(page, width)
                    row = page.locator(f"dialog button[data-who={who}]")
                    self.assertIn("토큰과 OAuth가 모두 유효해 기본 모양이에요", row.inner_text())
                    press(row)
                    page.locator("dialog p", has_text="한 가지 등록만 유효할 때").or_(page.locator("dialog p", has_text="토큰과 OAuth가 모두 유효해요")).wait_for()
                    self.assertEqual(page.locator("dialog input, dialog canvas").count(), 0)  # nothing to set while it is not clear who
                    self.assertEqual(page.locator("dialog button[type=submit]").inner_text(), "저장한 모양 지우기" if kept else "닫기")
                    self.fits(page)
                    self.shot(page, f"{width}-dual-{who}")
                    press(page.locator("dialog button", has_text="취소"))
                for who in ("alpha", "beta"):
                    grants.disconnect(who)
                self.settings(page, width)
                self.assertIn("직접 정한 모양", page.locator("dialog button[data-who=alpha]").inner_text())
                context.close()
        self.assertEqual(self.broken, [])


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Webkit(Settings):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
