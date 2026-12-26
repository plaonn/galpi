"""Synthetic paste events through the real composer and disposable local server."""
import base64
import unittest

import test_ui
from test_ui import Page, sync_playwright
from test_images import png


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class PastedImages(Page):
    names = {"elm", "lark"}
    engines, at = test_ui.AskedAgain.engines, test_ui.AskedAgain.at

    def paste(self, box, specs, text=""):
        return box.evaluate("""(box, arg) => {
          const d = new DataTransfer();
          if (arg.text) d.items.add(arg.text, 'text/plain');
          for (const s of arg.specs) {
            const bytes = Uint8Array.from(atob(s.data), c => c.charCodeAt(0));
            d.items.add(new File([bytes], s.name, {type: s.type}));
          }
          return box.dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true}));
        }""", {"specs": specs, "text": text})

    def test_paste_in_real_composer(self):
        self.c.registered = lambda who: "synthetic " + who
        chats = {c["who"]: c["id"] for c in self.c.state()["chats"]}
        data = base64.b64encode(png(2, 2)).decode()
        image = {"name": "same.png", "type": "image/png", "data": data}
        other = {"name": "note.txt", "type": "text/plain", "data": "eA=="}
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    errors = []
                    page = self.at(browser, width, f"#chat/{chats['elm']}", errors)
                    box = page.locator(".composer textarea")
                    box.fill("한글 초안")
                    self.assertTrue(self.paste(box, [], "ordinary text"))
                    self.assertTrue(self.paste(box, [other], "text"))
                    self.assertEqual(page.locator(".tray li").count(), 0)
                    self.assertTrue(self.paste(box, [image, image, other], "mixed text"))
                    page.locator(".tray button").nth(1).wait_for()
                    self.assertEqual(box.input_value(), "한글 초안")  # synthetic paste has no native insertion
                    self.assertEqual(page.locator(".tray li").count(), 2)
                    self.assertEqual([f["name"] for f in self.c.show(chats["elm"])["staged"]], ["same.png", "same.png"])
                    page.locator(".tray button").first.click()
                    self.until(1, lambda: page.locator(".tray button").count())
                    box.fill("")
                    page.get_by_role("button", name="보내기").click()
                    page.get_by_text("파일과 함께 보낼 말을 적어 주세요.").wait_for()
                    box.fill(f"전송 {engine} {width}")
                    page.get_by_role("button", name="보내기").click()
                    page.locator(".message", has_text=f"전송 {engine} {width}").locator(".files li").wait_for()
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_boundaries_and_errors(self):
        self.c.registered = lambda who: "synthetic " + who
        chats = {c["who"]: c["id"] for c in self.c.state()["chats"]}
        data = base64.b64encode(png(2, 2)).decode()
        image = {"name": "image.png", "type": "image/png", "data": data}
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                page = self.at(browser, 390, f"#chat/{chats['elm']}", [])
                box = page.locator(".composer textarea")
                box.fill("작성 중")
                self.paste(box, [image] * 6)
                page.get_by_text("한 번에 5개까지").wait_for()
                self.assertEqual(page.locator(".tray li").count(), 0)
                self.paste(box, [{"name": "bad.png", "type": "image/png", "data": "eA=="}])
                page.get_by_text("내용이 확장자와 다릅니다").wait_for()
                page.locator(".tray").wait_for(state="detached")
                # A readonly or unfocused box cannot start an upload.
                box.evaluate("e => e.readOnly = true")
                self.paste(box, [image])
                box.evaluate("e => { e.readOnly = false; e.blur(); }")
                self.paste(box, [image])
                page.wait_for_timeout(100)
                self.assertEqual(self.c.show(chats["elm"]).get("staged", []), [])
                box.focus()
                box.evaluate("e => e.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}))")
                self.paste(box, [image])
                self.assertEqual(box.input_value(), "작성 중")
                box.evaluate("e => e.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}))")
                page.locator(".tray button").wait_for()
                page.locator(".tray button").click()
                page.locator(".tray").wait_for(state="detached")
                # Some clipboard implementations expose only files, without a name.
                box.focus()
                box.evaluate("""(box, data) => {
                  const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
                  const event = new Event('paste', {bubbles: true, cancelable: true});
                  Object.defineProperty(event, 'clipboardData', {value: {items: [], files: [new File([bytes], '', {type: 'image/png'})]}});
                  box.dispatchEvent(event);
                }""", data)
                page.get_by_role("button", name="‘붙여넣은 이미지 1.png’ 빼기").wait_for()
                page.locator(".tray button").click()
                page.locator(".tray").wait_for(state="detached")
                page.evaluate(f"location.hash = '#chat/{chats['lark']}'")
                page.locator(".composer textarea").wait_for()
                self.assertEqual(self.c.show(chats["lark"]).get("staged", []), [])
                page.context.close()
