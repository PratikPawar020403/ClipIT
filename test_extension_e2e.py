import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from playwright.sync_api import sync_playwright

MAIN_HTML = b"""<!DOCTYPE html>
<html>
<body>
  <p id="src">ClipIT_Text_1</p>
  <p id="multiline">LineOne\nLineTwo</p>
  <textarea id="ta"></textarea>
  <input id="inp" type="text" value="CopyFromInput" />
  <div id="ce" contenteditable="true" style="border:1px solid #000; min-height:30px;"></div>
  <div id="shadow-host"></div>
  <iframe id="subframe" src="/frame"></iframe>

  <script>
    const host = document.getElementById("shadow-host");
    const shadow = host.attachShadow({ mode: "open" });
    const sInput = document.createElement("input");
    sInput.id = "shadow-inp";
    sInput.type = "text";
    shadow.appendChild(sInput);
  </script>
</body>
</html>
"""

FRAME_HTML = b"""<!DOCTYPE html>
<html>
<body>
  <input id="frame-inp" type="text" />
</body>
</html>
"""


class _TestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = FRAME_HTML if self.path == "/frame" else MAIN_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestChromeExtensionE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _TestHandler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

        cls.ext_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "chrome-extension"
        )
        cls.user_data = tempfile.mkdtemp()
        cls.pw = sync_playwright().start()
        cls.ctx = cls.pw.chromium.launch_persistent_context(
            cls.user_data,
            channel="msedge",
            headless=False,
            args=[
                f"--disable-extensions-except={cls.ext_path}",
                f"--load-extension={cls.ext_path}",
            ],
        )
        time.sleep(0.5)
        cls.page = cls.ctx.new_page()
        cls.page.goto(f"http://127.0.0.1:{cls.port}/")
        cls.page.wait_for_load_state("networkidle")

    @classmethod
    def tearDownClass(cls):
        cls.ctx.close()
        cls.pw.stop()
        cls.srv.shutdown()

    def _select_element_text(self, selector):
        self.page.click(selector)
        self.page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                const range = document.createRange();
                range.selectNodeContents(el);
                const s = window.getSelection();
                s.removeAllRanges();
                s.addRange(range);
            }""",
            selector,
        )

    def _toast_text(self):
        loc = self.page.locator("#multiclip-toast")
        return loc.inner_text() if loc.count() else ""

    def test_1_copy_and_paste_textarea_input_contenteditable(self):
        self._select_element_text("#src")
        self.page.keyboard.press("Control+Alt+Digit1")
        time.sleep(0.4)
        self.assertEqual(self._toast_text(), "MultiClip: Saved to Slot 1")

        self.page.click("#ta")
        self.page.keyboard.press("Alt+Shift+Digit1")
        time.sleep(0.4)
        self.assertEqual(self.page.input_value("#ta"), "ClipIT_Text_1")

        self.page.fill("#inp", "")
        self.page.click("#inp")
        self.page.keyboard.press("Alt+Shift+Digit1")
        time.sleep(0.4)
        self.assertEqual(self.page.input_value("#inp"), "ClipIT_Text_1")

        self.page.click("#ce")
        self.page.keyboard.press("Alt+Shift+Digit1")
        time.sleep(0.4)
        self.assertEqual(self.page.locator("#ce").inner_text().strip(), "ClipIT_Text_1")

    def test_2_copy_from_selected_input_value(self):
        self.page.fill("#inp", "FromInputSlot2")
        self.page.evaluate(
            """() => {
                const el = document.getElementById("inp");
                el.focus();
                el.setSelectionRange(0, el.value.length);
            }"""
        )
        self.page.keyboard.press("Control+Alt+Digit2")
        time.sleep(0.4)
        self.assertEqual(self._toast_text(), "MultiClip: Saved to Slot 2")

        self.page.fill("#ta", "")
        self.page.click("#ta")
        self.page.keyboard.press("Alt+Shift+Digit2")
        time.sleep(0.4)
        self.assertEqual(self.page.input_value("#ta"), "FromInputSlot2")

    def test_3_paste_inside_iframe(self):
        self._select_element_text("#src")
        self.page.keyboard.press("Control+Alt+Digit3")
        time.sleep(0.4)

        frame = self.page.frame_locator("#subframe")
        frame.locator("#frame-inp").click()
        self.page.keyboard.press("Alt+Shift+Digit3")
        time.sleep(0.4)
        self.assertEqual(frame.locator("#frame-inp").input_value(), "ClipIT_Text_1")

    def test_4_paste_inside_shadow_dom(self):
        self._select_element_text("#src")
        self.page.keyboard.press("Control+Alt+Digit4")
        time.sleep(0.4)
        self.assertEqual(self._toast_text(), "MultiClip: Saved to Slot 4")

        self.page.locator("#shadow-inp").click()
        self.page.keyboard.press("Alt+Shift+Digit4")
        time.sleep(0.4)
        val = self.page.evaluate(
            """() => document.getElementById("shadow-host")
                .shadowRoot.getElementById("shadow-inp").value"""
        )
        self.assertEqual(val, "ClipIT_Text_1")

    def test_5_empty_slot_paste_shows_toast(self):
        self.page.fill("#ta", "")
        self.page.click("#ta")
        self.page.keyboard.press("Alt+Shift+Digit9")
        time.sleep(0.4)
        self.assertEqual(self._toast_text(), "MultiClip: Slot 9 is empty")
        self.assertEqual(self.page.input_value("#ta"), "")

    def test_6_persistence_across_page_reload(self):
        self._select_element_text("#src")
        self.page.keyboard.press("Control+Alt+Digit5")
        time.sleep(0.4)
        self.assertEqual(self._toast_text(), "MultiClip: Saved to Slot 5")

        self.page.reload()
        self.page.wait_for_load_state("networkidle")
        self.page.click("#ta")
        self.page.keyboard.press("Alt+Shift+Digit5")
        time.sleep(0.4)
        self.assertEqual(self.page.input_value("#ta"), "ClipIT_Text_1")

    def test_7_popup_paste_after_blur(self):
        self._select_element_text("#src")
        self.page.keyboard.press("Control+Alt+Digit6")
        time.sleep(0.4)

        self.page.fill("#ta", "")
        self.page.click("#ta")
        # Blur to simulate popup opening and stealing focus
        self.page.evaluate("() => document.activeElement.blur()")

        # Trigger PASTE_TEXT via extension background/popup API
        sw = self.ctx.service_workers[0]
        res = sw.evaluate(
            """async () => {
                const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
                return await chrome.tabs.sendMessage(tab.id, { type: "PASTE_TEXT", text: "PopupPasted" });
            }"""
        )
        self.assertTrue(res and res.get("ok"))
        self.assertEqual(self.page.input_value("#ta"), "PopupPasted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
