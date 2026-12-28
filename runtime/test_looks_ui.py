"""Setting how an assistant looks, from the real login page on, in Chrome and WebKit, wide and narrow. The server is the one server.py makes,
behind TLS made for this run; every picture and name is made up. Needs playwright, Chrome and openssl, and is skipped without them:
  See the test commands in README.md.
Set LOOKS_SHOTS to a folder to keep a picture of each step.
"""

import base64
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

import httpx
import uvicorn

from admin import Tokens, hash_password, write_private
from chat import Chats
from grants import Grants
import looks
import recovery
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
        self.keys = {name: self.tokens.issue(name) for name in ("alpha", "beta")}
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
        page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .calm")
        return context, page

    def shot(self, page, name):
        self.assertEqual(page.evaluate("__refused"), [])  # before the picture: taking one puts a style into the page
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/{self.engine}-{name}.png")
            page.evaluate("__refused.length = 0")

    def settings(self, page, width, who=None, navigate=True):
        if width == "narrow":
            if navigate:
                page.goto(self.url + "/#chats")
            page.locator("#main .settings-open").click()
        else:
            page.locator("#settings-open").click()
        page.locator("dialog.settings-dialog[open] .looks-open").click()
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

    def test_management_order_and_hiding(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                context, page = self.open(width)
                self.settings(page, width)
                page.locator('dialog [aria-label="beta 위로"]').focus()
                page.keyboard.press('Enter')
                page.wait_for_function("() => document.querySelector('dialog .looked')?.dataset.who === 'beta'")
                self.assertEqual(page.evaluate("document.activeElement.getAttribute('aria-label')"), 'beta 숨기기')
                hide = page.locator('dialog [aria-label="alpha 숨기기"]')
                hide.tap() if width == 'narrow' else hide.click()
                page.locator('dialog [aria-label="alpha 다시 보이기"]').wait_for()
                self.assertEqual(page.locator('dialog .looked').count(), 2)
                self.fits(page)
                self.shot(page, f'{width}-management-hidden-reordered')
                page.reload()
                self.settings(page, width)
                self.assertEqual(page.locator('dialog .looked').first.get_attribute('data-who'), 'beta')
                show = page.locator('dialog [aria-label="alpha 다시 보이기"]')
                show.tap() if width == 'narrow' else show.click()
                page.locator('dialog [aria-label="alpha 숨기기"]').wait_for()
                page.locator('dialog [aria-label="alpha 위로"]').click()
                page.wait_for_function("() => document.querySelector('dialog .looked')?.dataset.who === 'alpha'")
                context.close()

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
        page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .calm")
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

    def tool(self, name, **arguments):
        """As the assistant alpha calls it: its own token, the same server."""
        got = self.called(name, **arguments)
        self.assertFalse(got.get("isError"), got)
        return json.loads(got["content"][0]["text"])

    def called(self, name, **arguments):
        return httpx.post(self.url + "/mcp", verify=False, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                          headers={"Authorization": f"Bearer {self.keys['alpha']}", "Accept": "application/json, text/event-stream"}).json()["result"]

    def propose(self, **parts):
        seen = {a["assistant"]: a["seen"] for a in self.tool("read_looks")["assistants"]}
        return self.tool("propose_looks", reason="지어낸 이유: 한눈에 가리게", changes=[{"assistant": who, "seen": seen[who]} | part for who, part in parts.items()])

    def test_the_owner_sees_what_is_proposed_and_applies_it_once(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                self.proposed(width)

    def proposed(self, width):
        context, page = self.open(width)
        press = (lambda it: it.tap()) if width == "narrow" else (lambda it: it.click())
        entry = page.locator("#main .settings-open" if width == "narrow" else "#settings-open")
        for who in ("alpha", "beta"):  # each width starts from the default, also when the one before stopped half way
            self.assertEqual(context.request.post(self.url + "/api/looks", headers={"Origin": self.url}, data={"who": who, "reset": True}).status, 200)
        if width == "narrow":
            page.goto(self.url + "/#chats")
        self.assertEqual(entry.get_attribute("aria-label"), "설정")

        made = self.propose(alpha={"color": "#7c4dbd", "picture": base64.b64encode(png(rgb=(30, 90, 200))).decode()}, beta={"color": "#1b7f4b"})
        page.locator(f"{'#main .settings-open' if width == 'narrow' else '#settings-open'}[aria-label*='제안 1']").wait_for(timeout=25_000)  # the open page hears of it by itself
        press(entry)
        looks_entry = page.locator("dialog.settings-dialog[open] .looks-open")
        looks_entry.filter(has_text="제안 1").wait_for()
        press(looks_entry)
        waits = page.locator(f"dialog section.proposal[data-proposal='{made['proposal']}']")
        waits.wait_for()
        self.assertIn("연결된 비서들도 읽을 수 있어요", page.locator("dialog").inner_text())
        self.assertNotIn("나에게만", page.locator("dialog").inner_text())
        self.assertEqual((waits.locator("h3").inner_text(), waits.locator("li b").all_inner_texts()), ("alpha의 제안", ["alpha", "beta"]))
        self.assertEqual(waits.locator("li small").all_inner_texts(), ["색 바꿈 · 그림 넣기", "색 바꿈"])
        after = waits.locator("li").first.locator(".avatar.own img")
        page.wait_for_function("() => { const i = document.querySelector('dialog .proposal img'); return i && i.complete && i.naturalWidth === 96; }")
        address = after.get_attribute("src")
        box = waits.locator("li .avatar").first.bounding_box()
        self.assertEqual((box["width"], box["height"]), (40, 40))
        self.fits(page)
        self.assertEqual(page.evaluate("document.activeElement.id"), "dialog-title")  # Enter right away neither applies nor puts away
        self.shot(page, f"{width}-8-proposal")
        self.assertEqual(context.request.get(self.url + "/api/state").json()["looks"], {})  # seeing it changes nothing

        with page.expect_request(lambda r: "/api/apply_looks/" in r.url and r.method == "POST") as posted:
            press(waits.locator("button", has_text="2명 모양 적용"))
        self.assertEqual(posted.value.post_data_json, {})
        page.wait_for_selector("dialog", state="hidden")
        face = self.faces(page, width)
        face("alpha").locator(f"img[src='{address}']").wait_for()
        page.wait_for_function("() => [...document.querySelectorAll('section.who[aria-label=beta] .root .avatar')].some((a) => a.classList.contains('tinted'))")
        self.assertEqual(entry.get_attribute("aria-label"), "설정")
        self.shot(page, f"{width}-9-applied")

        # changed while the preview is open: the press is refused, nothing is written, and what is there now is shown
        stale = self.propose(alpha={"color": "#c4633f"}, beta={"color": "#c0396b"})
        press(entry)
        press(page.locator("dialog.settings-dialog[open] .looks-open"))
        waits = page.locator(f"dialog section.proposal[data-proposal='{stale['proposal']}']")
        waits.locator("button", has_text="모양 적용").wait_for()
        rows = {r["who"]: r for r in context.request.get(self.url + "/api/looks").json()["looks"]}
        self.assertEqual(context.request.post(self.url + "/api/looks", headers={"Origin": self.url},
                                              data={"who": "beta", "registration": rows["beta"]["registration"], "color": "#8a5a2b"}).status, 200)
        press(waits.locator("button", has_text="모양 적용"))
        page.locator("#toast", has_text="아무것도 바꾸지 않았어요").wait_for()
        waits.wait_for(state="detached")  # the toast comes before the list is read again; until then the old window is still there
        page.locator("dialog[open] .looked").first.wait_for()
        self.assertEqual(page.locator("dialog section.proposal").count(), 0)
        looks = context.request.get(self.url + "/api/state").json()["looks"]
        self.assertEqual((looks["alpha"]["color"], looks["beta"]["color"]), ("#7c4dbd", "#8a5a2b"))
        press(page.locator("dialog button", has_text="닫기"))

        # changed before it is opened: it says so and offers only to put it away
        late = self.propose(alpha={"picture": ""})
        rows = {r["who"]: r for r in context.request.get(self.url + "/api/looks").json()["looks"]}
        context.request.post(self.url + "/api/looks", headers={"Origin": self.url},
                             data={"who": "alpha", "registration": rows["alpha"]["registration"], "color": "#1f6fd6"})
        press(entry)
        press(page.locator("dialog.settings-dialog[open] .looks-open"))
        waits = page.locator(f"dialog section.proposal[data-proposal='{late['proposal']}']")
        waits.locator(".warn", has_text="적용할 수 없어요").wait_for()
        self.assertEqual(waits.locator("button").all_inner_texts(), ["버리기"])
        self.fits(page)
        self.shot(page, f"{width}-10-stale")
        press(waits.locator("button", has_text="버리기"))
        page.wait_for_selector("dialog", state="hidden")
        self.assertEqual(context.request.get(self.url + "/api/looks").json()["proposals"], [])
        self.assertEqual(self.broken, [])
        context.close()

    def test_after_a_restore_the_owner_says_who_stays_hidden(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                self.restored(width)

    def restored(self, width):
        context, page = self.open(width)
        press = (lambda it: it.tap()) if width == "narrow" else (lambda it: it.click())
        records = self.data / "handoff.sqlite3"
        state = lambda: context.request.get(self.url + "/api/state").json()

        def post(path, data):
            self.assertEqual(context.request.post(self.url + path, headers={"Origin": self.url}, data=data).status, 200)

        recovery.prepare_restore(records, real_recovery=True)  # what a recovery leaves in the records; the server reads them anew
        page.goto(self.url + "/")
        card = page.locator("#main section.look-check")
        card.wait_for()
        self.assertIn("숨길 비서를 확인", self.called("read_looks")["content"][0]["text"])
        self.shot(page, f"{width}-restore-1-now")
        press(card.locator("button", has_text="숨길 비서 확인하기"))
        asked = page.locator("dialog[open] fieldset[data-who]")
        asked.first.wait_for()
        self.assertEqual(asked.locator("legend").all_inner_texts(), ["alpha", "beta"])
        self.assertEqual(page.locator("dialog input:checked").count(), 0)  # nothing is chosen for the owner
        self.fits(page)
        self.assertEqual([h for h in page.locator("dialog .choices span").evaluate_all("(all) => all.map((e) => e.getBoundingClientRect().height)") if h < 43.5], [])
        self.shot(page, f"{width}-restore-2-asked")
        sent = []
        page.on("request", lambda r: r.method == "POST" and r.url.endswith("/api/look_check") and sent.append(r.url))
        go = page.locator("dialog button[type=submit]")

        def pick(who, label):
            press(page.locator(f"dialog fieldset[data-who={who}] label", has_text=label))

        press(go)  # nothing chosen, then only one: nothing is sent
        pick("alpha", "숨기기")
        press(go)
        page.wait_for_timeout(300)
        self.assertEqual((sent, asked.count()), ([], 2))

        pick("beta", "보이기")
        post("/api/hide/beta", {"hidden": True})  # hidden from another tab while this one is open
        press(go)
        page.locator("dialog[open] [role=alert]", has_text="바뀌었거나 다시 복원됐어요").wait_for()  # said where the dialog does not cover it
        page.locator("dialog[open] fieldset[data-who=beta]", has_text="복원된 기록: 숨김").wait_for()
        self.assertEqual((page.locator("dialog input:checked").count(), state()["hidden"], state()["look_check"]), (0, ["beta"], "owner"))
        self.shot(page, f"{width}-restore-3-changed")
        pick("alpha", "숨기기")
        pick("beta", "보이기")
        press(go)
        page.wait_for_selector("dialog", state="hidden")
        self.assertEqual((state()["hidden"], state()["look_check"]), (["alpha"], "confirm"))
        card.wait_for(state="detached")

        if width == "narrow":
            page.goto(self.url + "/#chats")
        press(page.locator("#main .settings-open" if width == "narrow" else "#settings-open"))
        press(page.locator("dialog.settings-dialog[open] .looks-open"))
        page.locator("dialog[open] .warn", has_text="복원 확인이 끝나기 전").wait_for()
        self.fits(page)
        self.shot(page, f"{width}-restore-4-confirming")
        press(page.locator("dialog button", has_text="닫기"))
        recovery.confirm_restore(records)
        self.assertEqual([a["assistant"] for a in self.tool("read_looks")["assistants"]], ["beta"])
        post("/api/hide/alpha", {"hidden": False})  # the next width starts from nobody hidden
        self.assertEqual(self.broken, [])
        context.close()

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

    def test_disconnected_history_without_look_is_management_only(self):
        names = self.tokens.load()
        names.pop("alpha")
        write_private(self.tokens.path, "".join(f"{n}:{d}\n" for n, d in names.items()))
        context, page = self.open("wide")
        self.settings(page, "wide")
        row = page.locator('dialog .assistant-manage', has=page.locator('[data-who="alpha"]'))
        self.assertIn("연결 끊김 · 대화 기록이 있어요", row.inner_text())
        self.assertNotIn("저장해 둔 모양", row.inner_text())
        self.assertEqual(row.locator('button[data-who="alpha"], .assistant-edit').count(), 0)
        self.assertEqual(page.locator("dialog .looked b").all_inner_texts(), ["beta"])
        row.locator('[aria-label="alpha 위로"]').click()
        page.wait_for_function("() => document.querySelector('dialog .assistant-manage [data-who]')?.dataset.who === 'alpha'")
        page.locator('dialog [aria-label="alpha 숨기기"]').click()
        page.locator('dialog [aria-label="alpha 다시 보이기"]').wait_for()
        page.reload()
        self.settings(page, "wide")
        self.assertEqual(page.locator('dialog .assistant-manage [data-who]').first.get_attribute('data-who'), 'alpha')
        page.locator('dialog [aria-label="alpha 다시 보이기"]').click()
        page.locator('dialog [aria-label="alpha 숨기기"]').wait_for()
        self.assertEqual(page.locator('dialog button[data-who="alpha"]').count(), 0)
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

    def test_default_color_sample_preview_and_stem_agree(self):
        store = Store(self.data / "handoff.sqlite3", lambda: {"alpha", "beta"})
        chats = Chats(store)
        last = chats.show(self.home["beta"])["messages"][-1]["id"]
        branch = chats.start("beta", message=last, title="지어낸 갈래")["id"]
        brands = self.data / "brands.json"
        for width in WIDTHS:
            for scheme in ("light", "dark"):
                with self.subTest(width=width, scheme=scheme):
                    brands.write_text(json.dumps({"beta": "chatgpt"}))
                    context = self.browser.new_context(ignore_https_errors=True, color_scheme=scheme, **WIDTHS[width])
                    self.addCleanup(context.close)
                    context.add_init_script("window.__refused = []; addEventListener('securitypolicyviolation', (e) => __refused.push(e.violatedDirective + ' ' + e.blockedURI));")
                    page = context.new_page()
                    page.set_default_timeout(10_000)
                    self.broken = []
                    page.on("pageerror", lambda error: "ViewTransition opt-in" in str(error) or self.broken.append(str(error)))
                    page.goto(self.url + "/")
                    page.fill("input[name=password]", PASSWORD)
                    page.click("button")
                    page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .calm")
                    press = (lambda it: it.tap()) if width == "narrow" else (lambda it: it.click())

                    def post_look(data):
                        self.assertEqual(context.request.post(self.url + "/api/looks", headers={"Origin": self.url}, data=data).status, 200)

                    def rows():
                        return {r["who"]: r for r in context.request.get(self.url + "/api/looks").json()["looks"]}

                    def read_sidebar(expect_own=False, navigate=True):
                        if width == "narrow":
                            if navigate:
                                page.goto(self.url + "/#chats")
                            scope = "#main"
                        else:
                            if navigate:
                                page.goto(f"{self.url}/#chat/{branch}")
                            scope = "#chats"
                        page.locator(f"{scope} section.who[aria-label=beta]{'.own' if expect_own else ''}").wait_for()
                        return page.evaluate(f"""() => {{
                          const sec = document.querySelector("{scope} section.who[aria-label=beta]");
                          const av = sec.querySelector(".root .avatar");
                          const line = sec.querySelector(".branches .branches > li.on > .branch-row");
                          return {{
                            classes: sec.className,
                            hue: getComputedStyle(sec).getPropertyValue("--hue").trim(),
                            stem: line ? getComputedStyle(line, "::before").borderLeftColor : null,
                            ring: getComputedStyle(av).borderTopColor,
                            bg: getComputedStyle(av).backgroundColor,
                          }};
                        }}""")

                    def read_editor():
                        return page.evaluate("""() => {
                          const sw = [...document.querySelectorAll("dialog .swatch")];
                          const defSw = sw[0], ownSw = sw.at(-1);
                          const picker = document.querySelector("dialog input[type=color]");
                          const cv = document.querySelector("dialog canvas.look-preview");
                          return {
                            defaultChecked: defSw.querySelector("input").checked,
                            defaultSample: getComputedStyle(defSw.querySelector(".swatchSample")).backgroundColor,
                            split: getComputedStyle(defSw.querySelector(".swatchSample")).backgroundImage.includes("linear-gradient"),
                            stemPreview: getComputedStyle(document.querySelector(".look-stem")).backgroundColor,
                            stemHeight: document.querySelector(".look-stem").getBoundingClientRect().height,
                            adjacent: ownSw.contains(picker) && !ownSw.querySelector(".swatchSample") && ownSw.querySelector("label")?.htmlFor === picker.id,
                            borderWidth: parseFloat(getComputedStyle(cv).borderTopWidth),
                            ownChecked: ownSw.querySelector("input[type=radio]").checked,
                            picker: picker.value,
                            border: getComputedStyle(cv).borderTopColor,
                            corner: [...cv.getContext("2d").getImageData(4, 4, 1, 1).data].slice(0, 3),
                            note: document.querySelector("dialog fieldset .dim")?.textContent || "",
                          };
                        }""")

                    post_look({"who": "beta", "reset": True})
                    # 1) Branded assistant (chatgpt = #1f6fd6) with picture only (color=None / 기본):
                    #    keeps the theme colour on stem, avatar ring, list, editor default swatch & preview.
                    post_look({"who": "beta", "registration": rows()["beta"]["registration"], "picture": base64.b64encode(png(rgb=(30, 90, 200))).decode(), "color": None})
                    page.reload()
                    page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .calm")
                    side = read_sidebar()
                    self.assertIn("own", side["classes"].split())
                    self.assertIn("brand-chatgpt", side["classes"].split())
                    self.assertEqual((side["hue"], side["ring"]), ("#1c1b18", "rgb(28, 27, 24)"))
                    if width == "wide":
                        self.assertEqual(side["stem"], "rgb(28, 27, 24)")
                    self.settings(page, width, "beta")
                    page.wait_for_function("() => document.querySelector('dialog canvas').getContext('2d').getImageData(48, 48, 1, 1).data[2] > 150")
                    ed = read_editor()
                    self.assertEqual((ed["defaultChecked"], ed["defaultSample"], ed["border"], ed["picker"]),
                                     (True, "rgb(28, 27, 24)", "rgb(28, 27, 24)", "#1c1b18"))
                    self.assertIn("화면 테마", ed["note"])
                    self.assertIn("갈래 줄기", ed["note"])
                    self.fits(page)
                    self.shot(page, f"{width}-{scheme}-default-brand-pic")
                    press(page.locator("dialog button", has_text="취소"))

                    # Record page keeps brand ring & light/dark contrast for picture-only look
                    page.goto(f"{self.url}/{self.task}")
                    ring, ground = page.locator(".who.own.chatgpt svg circle").last.evaluate(
                        "(c) => [getComputedStyle(c).stroke, getComputedStyle(document.body).backgroundColor]")
                    self.assertEqual(ring, "rgb(236, 236, 231)" if scheme == "dark" else "rgb(29, 29, 27)")
                    light = lambda c: sum(w * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) for w, v in zip(
                        (0.2126, 0.7152, 0.0722), (int(n) / 255 for n in re.findall(r"\d+", c)[:3])))
                    low, high = sorted((light(ring), light(ground)))
                    self.assertGreaterEqual((high + 0.05) / (low + 0.05), 3)
                    self.shot(page, f"{width}-{scheme}-record-brand-pic")

                    # 2) Proposal adding picture only preserves brand ring in preview and after apply
                    post_look({"who": "beta", "reset": True})
                    made = self.propose(beta={"picture": base64.b64encode(png(rgb=(30, 90, 200))).decode()})
                    page.goto(self.url + "/#chats")
                    self.settings(page, width)
                    waits = page.locator(f"dialog section.proposal[data-proposal='{made['proposal']}']")
                    waits.wait_for()
                    after_ring = waits.locator("li .avatar").last.evaluate("(e) => getComputedStyle(e).borderTopColor")
                    self.assertEqual(after_ring, "rgb(28, 27, 24)")
                    press(waits.locator("button", has_text="1명 모양 적용"))
                    page.wait_for_selector("dialog", state="hidden")
                    side = read_sidebar(expect_own=True)
                    self.assertEqual((side["hue"], side["ring"]), ("#1c1b18", "rgb(28, 27, 24)"))

                    # 3) Unbranded assistant (beta = index 1 -> hue-1 orange #1c1b18 / tone-1 #fbe3d0):
                    #    "기본" sample, custom picker initial value, preview fill/border, and stem all agree.
                    brands.unlink()
                    post_look({"who": "beta", "reset": True})
                    page.goto(self.url + "/")
                    page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .calm")
                    side = read_sidebar()
                    self.assertEqual((side["hue"], side["bg"]), ("#1c1b18", "rgb(255, 255, 255)"))
                    if width == "wide":
                        self.assertEqual(side["stem"], "rgb(28, 27, 24)")
                    self.settings(page, width, "beta")
                    ed = read_editor()
                    self.assertEqual((ed["defaultChecked"], ed["defaultSample"], ed["picker"], ed["border"], ed["corner"]),
                                     (True, "rgb(28, 27, 24)", "#1c1b18", "rgb(28, 27, 24)", [255, 255, 255]))
                    self.assertIn("화면 테마", ed["note"])
                    self.assertTrue(ed["split"] and ed["adjacent"])
                    self.assertEqual(ed["stemPreview"], ed["border"])
                    self.assertGreaterEqual(ed["stemHeight"], 8)
                    self.assertGreaterEqual(ed["borderWidth"], 4)
                    self.fits(page)
                    self.shot(page, f"{width}-{scheme}-default-turn")

                    # Custom color picker selects custom and updates preview; switching back to "기본" restores default preview
                    page.locator("dialog input[type=color]").evaluate("(e) => { e.value = '#228844'; e.dispatchEvent(new Event('input', { bubbles: true })); }")
                    picked = read_editor()
                    self.assertEqual((picked["ownChecked"], picked["picker"], picked["corner"]), (True, "#228844", [34, 136, 68]))
                    press(page.locator("dialog .swatch", has_text="기본"))
                    back = read_editor()
                    self.assertEqual((back["defaultChecked"], back["border"], back["corner"]), (True, "rgb(28, 27, 24)", [255, 255, 255]))

                    # Explicitly choosing 파랑 changes stem to blue while "기본" sample still follows the theme
                    press(page.locator("dialog .swatch", has_text="파랑"))
                    self.save(page)
                    side = read_sidebar(expect_own=True)
                    self.assertEqual(side["hue"], "#1f6fd6")
                    if width == "wide":
                        self.assertEqual(side["stem"], "rgb(31, 111, 214)")
                    self.settings(page, width, "beta")
                    explicit = read_editor()
                    self.assertEqual((explicit["defaultChecked"], explicit["defaultSample"], explicit["corner"]),
                                     (False, "rgb(28, 27, 24)", [31, 111, 214]))
                    press(page.locator("dialog button", has_text="취소"))
                    # The main UI is currently light, but when its theme variables change,
                    # an unset colour follows them rather than the OS preference alone.
                    post_look({"who": "beta", "reset": True})
                    page.goto(self.url + "/#chats")
                    page.reload()
                    page.locator(("#main" if width == "narrow" else "#chats") + " section.who[aria-label=beta]:not(.own)").wait_for()
                    # Navigate before injecting a test theme. WebKit can reload a page
                    # even when goto targets the current hash, discarding inline styles.
                    read_sidebar()
                    page.evaluate("() => { document.documentElement.style.setProperty('--text', '#eeeeee'); document.documentElement.style.setProperty('--surface', '#222222'); }")
                    side = read_sidebar(navigate=False)
                    self.assertEqual((side["hue"], side["ring"]), ("#eeeeee", "rgb(238, 238, 238)"))
                    # Already on the right page: opening settings must not reload
                    # away the injected theme on narrow WebKit.
                    self.settings(page, width, "beta", navigate=False)
                    dark = read_editor()
                    self.assertEqual((dark["picker"], dark["border"], dark["stemPreview"], dark["corner"]), ("#eeeeee", "rgb(238, 238, 238)", "rgb(238, 238, 238)", [34, 34, 34]))
                    press(page.locator("dialog button", has_text="취소"))
                    self.assertEqual(self.broken, [])
                    context.close()
        brands.unlink(missing_ok=True)

    def test_custom_color_shade_parity_with_server_and_saved_ring(self):
        store = Store(self.data / "handoff.sqlite3", lambda: {"alpha", "beta"})
        chats = Chats(store)
        last = chats.show(self.home["beta"])["messages"][-1]["id"]
        branch = chats.start("beta", message=last, title="지어낸 대비 갈래")["id"]
        rng = random.Random(187)
        colors = ["#e8960b", "#81aa4e", "#b187f6", "#000000", "#ffffff", "#777777", "#767676", "#1f6fd6", "#c2622d"]
        colors += [f"#{rng.randrange(256):02x}{rng.randrange(256):02x}{rng.randrange(256):02x}" for _ in range(4096)]
        colors = list(dict.fromkeys(colors))
        expected = {c: list(looks.shades(c)) for c in colors}

        context, page = self.open("wide")
        actual = page.evaluate("(list) => Object.fromEntries(list.map((c) => { const s = shadeOf(c); return [c, [s.ink, s.line]]; }))", colors)
        mismatches = [(c, expected[c], actual[c]) for c in colors if expected[c] != actual[c]]
        self.assertEqual(mismatches, [], f"{len(mismatches)} mismatches, first: {mismatches[:5]}")

        # Real UI flow on a ties-to-even custom colour (#e8960b -> line #ae7008):
        # swatch sample keeps raw colour, preview ring matches server-adjusted line, and saved sidebar stem/ring match preview.
        want_line = looks.shades("#e8960b")[1]
        want_rgb = "rgb(%d, %d, %d)" % tuple(bytes.fromhex(want_line[1:]))
        page.goto(f"{self.url}/#chat/{branch}")
        self.settings(page, "wide", "beta")
        page.locator("dialog input[type=color]").evaluate("(e) => { e.value = '#e8960b'; e.dispatchEvent(new Event('input', { bubbles: true })); }")
        preview = page.evaluate("""() => {
          const ownSw = [...document.querySelectorAll("dialog .swatch")].at(-1);
          const picker = ownSw.querySelector("input[type=color]");
          const cv = document.querySelector("dialog canvas.look-preview");
          return {
            duplicateSample: Boolean(ownSw.querySelector(".swatchSample")),
            ownChecked: ownSw.querySelector("input[type=radio]").checked,
            pickerValue: picker.value,
            pickerShadow: getComputedStyle(picker).boxShadow,
            previewFill: [...cv.getContext("2d").getImageData(4, 4, 1, 1).data].slice(0, 3),
            previewRing: getComputedStyle(cv).borderTopColor,
            note: document.querySelector("dialog fieldset .dim")?.textContent || "",
          };
        }""")
        self.assertFalse(preview["duplicateSample"])
        self.assertTrue(preview["ownChecked"])
        self.assertEqual(preview["pickerValue"], "#e8960b")
        self.assertNotEqual(preview["pickerShadow"], "none")
        self.assertEqual(preview["previewFill"], [232, 150, 11])
        self.assertEqual(preview["previewRing"], want_rgb)
        self.assertIn("대비", preview["note"])
        self.save(page)

        page.goto(f"{self.url}/#chat/{branch}")
        page.locator("section.who[aria-label=beta].own").wait_for()
        saved = page.evaluate("""() => {
          const sec = document.querySelector("section.who[aria-label=beta]");
          const av = sec.querySelector(".root .avatar");
          const line = sec.querySelector(".branches .branches > li.on > .branch-row");
          return {
            hue: getComputedStyle(sec).getPropertyValue("--hue").trim(),
            stem: getComputedStyle(line, "::before").borderLeftColor,
            ring: getComputedStyle(av).borderTopColor,
            bg: getComputedStyle(av).backgroundColor,
          };
        }""")
        self.assertEqual(saved, {"hue": want_line, "stem": want_rgb, "ring": want_rgb, "bg": "rgb(232, 150, 11)"})
        self.assertEqual(self.broken, [])
        context.close()

    def test_custom_color_swatch_opens_picker_and_keeps_keyboard_touch_and_cancel(self):
        want_line = looks.shades("#228844")[1]
        want_rgb = "rgb(%d, %d, %d)" % tuple(bytes.fromhex(want_line[1:]))
        for width in WIDTHS:
            with self.subTest(width=width):
                context, page = self.open(width)
                press = (lambda it: it.tap()) if width == "narrow" else (lambda it: it.click())
                self.assertEqual(context.request.post(self.url + "/api/looks", headers={"Origin": self.url}, data={"who": "beta", "reset": True}).status, 200)
                self.settings(page, width, "beta")

                # Single square native color input in the swatches list (no circular duplicate sample), 44px touch targets.
                layout = page.evaluate("""() => {
                  const custom = document.querySelector("dialog .custom-swatch");
                  const radio = custom.querySelector("input[type=radio]");
                  const picker = custom.querySelector("input[type=color]");
                  const label = custom.querySelector("label.custom-label");
                  const pBox = picker.getBoundingClientRect(), lBox = label.getBoundingClientRect();
                  return {
                    inSwatches: custom.parentElement.classList.contains("swatches"),
                    duplicateSamples: custom.querySelectorAll(".swatchSample").length,
                    labelFor: label.htmlFor,
                    pickerId: picker.id,
                    labelText: label.textContent,
                    radioLabel: radio.getAttribute("aria-label"),
                    pickerLabel: picker.getAttribute("aria-label"),
                    pickerSize: [pBox.width, pBox.height],
                    labelHeight: lBox.height,
                  };
                }""")
                self.assertTrue(layout["inSwatches"])
                self.assertEqual((layout["duplicateSamples"], layout["labelFor"], layout["labelText"], layout["radioLabel"], layout["pickerLabel"]),
                                 (0, layout["pickerId"], "직접", "직접", "직접 고른 색"))
                self.assertTrue(layout["pickerSize"][0] >= 43.5 and layout["pickerSize"][1] >= 43.5, layout["pickerSize"])
                self.assertGreaterEqual(layout["labelHeight"], 43.5)
                self.fits(page)

                # Clicking/tapping the "직접" text label selects custom and natively activates the color input (which opens the picker).
                page.evaluate("""() => {
                  window.__pickerClicks = 0;
                  const picker = document.querySelector("dialog input[type=color]");
                  picker.addEventListener("click", (e) => { window.__pickerClicks += 1; e.preventDefault(); });
                }""")
                press(page.locator("dialog label.custom-label"))
                after_label = page.evaluate("""() => {
                  const custom = document.querySelector("dialog .custom-swatch");
                  const picker = custom.querySelector("input[type=color]");
                  return {
                    clicks: window.__pickerClicks,
                    checked: custom.querySelector("input[type=radio]").checked,
                    shadow: getComputedStyle(picker).boxShadow,
                    previewText: document.querySelector("dialog .look-color-value").textContent,
                  };
                }""")
                self.assertEqual((after_label["clicks"], after_label["checked"]), (1, True))
                self.assertNotEqual(after_label["shadow"], "none")
                self.assertFalse(after_label["previewText"].startswith("기본"))
                self.shot(page, f"{width}-custom-selected")

                # Changing colour updates preview immediately; switching back to 기본 restores default; 취소 discards.
                page.locator("dialog input[type=color]").evaluate("(e) => { e.value = '#228844'; e.dispatchEvent(new Event('input', { bubbles: true })); }")
                updated = page.evaluate("""() => {
                  const cv = document.querySelector("dialog canvas.look-preview");
                  return {
                    fill: [...cv.getContext("2d").getImageData(4, 4, 1, 1).data].slice(0, 3),
                    ring: getComputedStyle(cv).borderTopColor,
                    stem: getComputedStyle(document.querySelector("dialog .look-stem")).backgroundColor,
                    text: document.querySelector("dialog .look-color-value").textContent,
                  };
                }""")
                self.assertEqual(updated, {"fill": [34, 136, 68], "ring": want_rgb, "stem": want_rgb, "text": f"줄기 색 {want_line.upper()}"})
                self.shot(page, f"{width}-custom-picked")

                press(page.locator("dialog .swatch", has_text="기본"))
                self.assertTrue(page.locator("dialog .look-color-value").inner_text().startswith("기본"))
                press(page.locator("dialog label.custom-label"))
                page.locator("dialog input[type=color]").evaluate("(e) => { e.value = '#228844'; e.dispatchEvent(new Event('input', { bubbles: true })); }")
                press(page.locator("dialog button", has_text="취소"))
                page.wait_for_selector("dialog", state="hidden")
                self.assertEqual(context.request.get(self.url + "/api/state").json()["looks"], {})

                # Keyboard navigation + showPicker/click fallback + Enter on color input (does not submit form).
                self.settings(page, width, "beta")
                page.evaluate("""() => {
                  window.__shown = 0; window.__clicks = 0;
                  const picker = document.querySelector("dialog input[type=color]");
                  picker.addEventListener("click", (e) => { window.__clicks += 1; e.preventDefault(); });
                  picker.showPicker = () => { window.__shown += 1; };
                }""")
                grey_radio = page.locator("dialog .swatch", has_text="회색").locator("input[type=radio]")
                grey_radio.focus()
                page.keyboard.press("ArrowRight")
                nav = page.evaluate("""() => {
                  const custom = document.querySelector("dialog .custom-swatch");
                  const radio = custom.querySelector("input[type=radio]");
                  return { focused: document.activeElement === radio, checked: radio.checked, shown: window.__shown, clicks: window.__clicks };
                }""")
                self.assertEqual(nav, {"focused": True, "checked": True, "shown": 0, "clicks": 0})
                page.keyboard.press(" ")
                self.assertEqual(page.evaluate("[window.__shown, window.__clicks]"), [1, 0])

                # When showPicker is unsupported or blocked by a gesture restriction, fall back cleanly to picker.click().
                page.evaluate("""() => {
                  const picker = document.querySelector("dialog input[type=color]");
                  picker.showPicker = () => { throw new DOMException("blocked", "NotAllowedError"); };
                }""")
                page.keyboard.press(" ")
                self.assertEqual(page.evaluate("[window.__shown, window.__clicks]"), [1, 1])

                picker_el = page.locator("dialog input[type=color]")
                picker_el.focus()
                page.keyboard.press("Enter")
                self.assertTrue(page.locator("dialog").is_visible())  # Enter opens picker instead of submitting the form
                self.assertEqual(page.evaluate("[window.__shown, window.__clicks]"), [1, 2])

                # Save persists custom colour and re-opening keeps custom checked with the saved colour.
                picker_el.evaluate("(e) => { e.value = '#228844'; e.dispatchEvent(new Event('input', { bubbles: true })); }")
                self.save(page)
                self.assertEqual(context.request.get(self.url + "/api/state").json()["looks"]["beta"]["color"], "#228844")
                self.settings(page, width, "beta")
                reopened = page.evaluate("""() => {
                  const custom = document.querySelector("dialog .custom-swatch");
                  return [custom.querySelector("input[type=radio]").checked, custom.querySelector("input[type=color]").value];
                }""")
                self.assertEqual(reopened, [True, "#228844"])
                press(page.locator("dialog button", has_text="취소"))
                self.assertEqual(self.broken, [])
                context.close()


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Webkit(Settings):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
