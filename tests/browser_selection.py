"""Run real browser gestures against the admin UI with a synthetic catalog."""

import csv
import io
import json
import os
import secrets
import socket
import threading
import unittest
from unittest.mock import Mock

import uvicorn
from playwright.sync_api import expect, sync_playwright

from admin import HOST, create_admin


def catalog(count=12, slots=63):
    names = ["Allowed", *(f"Keys {i:02d}" for i in range(1, count + 1)), "Reverb", "Missing"]
    return {
        "plugins": [
            {
                "id": f"plugin-{i}",
                "name": name,
                "kind": "effect" if name == "Reverb" else "instrument",
                "allowed": name == "Allowed",
                "present": name != "Missing",
                "vendor": "Test",
                "version": "1.0",
                "path": f"C:/VST3/{name}.vst3",
                "alias": "allowed" if name == "Allowed" else None,
            }
            for i, name in enumerate(names)
        ],
        "sample_rate": 44100,
        "bit_depth": 24,
        "slots_remaining": slots,
        "folders": [],
        "skipped": 0,
        "can_scan_drives": False,
    }


class SelectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = Mock()
        token = secrets.token_urlsafe(32)
        sock = cls.enterClassContext(socket.socket())
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        sock.listen()
        cls.url = f"http://{HOST}:{port}/#{token}"
        app = create_admin(token, port, cls.library)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.library.reset_mock()
        self.library.scan.return_value = catalog()
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 960})
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(err))
        self.page.goto(self.url)
        self.rows = self.page.locator("#rows tr")
        expect(self.rows).to_have_count(15)

    def tearDown(self):
        self.assertFalse(self.errors)
        self.library.change.assert_not_called()
        self.library.enable_many.assert_not_called()

    def row(self, index):
        return self.rows.nth(index)

    def check(self, *indices):
        expect(self.page.locator("#rows button[aria-pressed=true]")).to_have_text(
            [f"Keys {i:02d}" for i in indices], timeout=1500
        )
        if indices:
            expect(self.page.locator("#selectedCount")).to_have_text(str(len(indices)))
        else:
            expect(self.page.locator("#review")).to_be_disabled()

    def test_ranges_toggle_and_add(self):
        self.row(5).click()
        self.check(5)
        self.row(2).get_by_role("button").click(modifiers=["Shift"])
        self.check(2, 3, 4, 5)
        self.row(4).click(modifiers=["Shift"])
        self.check(4, 5)
        self.row(1).click(modifiers=["Control"])
        self.row(3).click(modifiers=["Control", "Shift"])
        self.check(1, 2, 3, 4, 5)
        self.row(2).click(modifiers=["Meta"])
        self.check(1, 3, 4, 5)
        self.row(3).click()
        self.check(3)
        expect(self.page.locator("#name")).to_have_text("Keys 03")
        self.page.keyboard.press("Escape")
        self.check()

    def test_filtered_ranges_and_select_all_without_checkboxes(self):
        expect(self.page.locator('input[type="checkbox"], [role="checkbox"]')).to_have_count(0)
        self.row(4).click()
        self.row(5).click(modifiers=["Control"])
        self.check(4, 5)
        self.page.locator("#query").fill("keys 1")
        expect(self.page.locator("#selectedCount")).to_have_text("2")
        self.page.locator("#selectAll").click()
        expect(self.page.locator("#selectedCount")).to_have_text("5")
        expect(self.page.locator("#selectAll")).to_have_text("Clear visible")
        self.page.locator("#selectAll").click()
        expect(self.page.locator("#selectedCount")).to_have_text("2")
        self.row(1).click(modifiers=["Shift"])
        self.check(11)
        self.page.locator("#query").fill("")
        self.row(9).click(modifiers=["Shift"])
        self.check(9, 10, 11)
        self.page.locator("#rescan").click()
        expect(self.page.locator("#review")).to_be_disabled()
        self.row(5).click(modifiers=["Shift"])
        self.check(5)

    def test_select_all_respects_eligibility_limits_and_text_inputs(self):
        self.row(1).click()
        self.page.keyboard.press("Control+a")
        self.check(*range(1, 13))
        self.row(0).click()
        self.row(13).click()
        self.row(14).click()
        self.check(*range(1, 13))
        self.page.locator("#clearSelection").click()
        self.check()
        self.page.locator("#query").focus()
        self.page.keyboard.press("Control+a")
        self.check()
        self.library.scan.return_value = catalog(slots=3)
        self.page.locator("#rescan").click()
        expect(self.page.locator("#busy")).not_to_be_visible()
        self.row(5).click()
        self.row(1).click(modifiers=["Shift"])
        self.check(3, 4, 5)
        expect(self.page.locator("#slotCount")).to_contain_text("limited")
        self.row(2).click()
        self.check(2)

    def test_context_menu_and_keyboard(self):
        self.row(1).click()
        self.page.keyboard.press("Shift+ArrowDown")
        self.check(1, 2)
        self.row(1).click(button="right")
        self.page.locator("#menuReview").click()
        expect(self.page.locator("#reviewList li")).to_have_count(2)
        self.page.keyboard.press("Escape")
        self.check(1, 2)
        self.row(3).click(button="right")
        self.check(3)
        self.page.locator("#menuClear").click()
        self.check()
        self.row(0).click(button="right")
        self.page.locator("#menuRemove").click()
        expect(self.page.locator("#confirm")).to_be_visible()
        self.page.keyboard.press("Escape")
        self.page.locator("#query").fill("keys 01")
        self.row(0).click()
        self.check(1)
        self.page.locator(".scroll").click(position={"x": 20, "y": 220})
        self.check()

    def test_drag_and_reverse(self):
        mouse = self.page.mouse

        def move(index):
            rect = self.row(index).bounding_box()
            mouse.move(rect["x"] + 90, rect["y"] + 30, steps=5)

        move(2)
        mouse.down()
        move(6)
        self.check(2, 3, 4, 5, 6)
        move(4)
        self.check(2, 3, 4)
        mouse.up()
        self.check(2, 3, 4)
        self.row(1).click(modifiers=["Shift"])
        self.check(1, 2)

    def test_drag_extends_past_viewport_and_adds_to_selection(self):
        self.row(1).click()
        start = self.row(4).bounding_box()
        viewport = self.page.locator(".scroll").bounding_box()
        x = start["x"] + 100
        mouse = self.page.mouse
        self.page.keyboard.down("Control")
        mouse.move(x, start["y"] + 28)
        mouse.down()
        mouse.move(x, viewport["y"] + viewport["height"] - 4)
        expect(self.row(12).locator("button")).to_have_attribute("aria-pressed", "true")
        mouse.up()
        self.page.keyboard.up("Control")
        self.check(1, *range(4, 13))
        self.page.keyboard.press("Escape")
        self.check()

    def test_aliases_survive_toggling_and_filtering(self):
        data = catalog()
        for plugin in data["plugins"][1:4]:
            plugin["name"] = "Piano"
        self.library.scan.return_value = data
        self.page.locator("#rescan").click()
        expect(self.row(1).locator("button")).to_have_text("Piano")
        self.row(1).click()
        self.row(2).click(modifiers=["Control"])
        expect(self.page.locator("#alias")).to_have_value("piano-2")
        self.row(1).click(modifiers=["Control"])
        self.row(3).click(modifiers=["Control"])
        self.page.locator("#alias").fill("custom")
        self.page.locator("#query").fill("Piano")
        self.page.locator("#review").click()
        inputs = self.page.locator("#reviewList input")
        expect(inputs).to_have_count(2)
        expect(inputs.nth(0)).to_have_value("piano-2")
        expect(inputs.nth(1)).to_have_value("custom")
        expect(self.page.locator("#enable")).to_be_enabled()

    def test_range_skips_missing_files_and_hidden_matches(self):
        data = catalog()
        data["plugins"][3]["present"] = False
        data["plugins"][4].update(name="Excluded", path="C:/VST3/Excluded.vst3")
        self.library.scan.return_value = data
        self.page.locator("#rescan").click()
        expect(self.row(4).locator("button")).to_have_text("Excluded")
        self.row(2).click()
        self.page.locator("#query").fill("Keys")
        expect(self.row(3).locator("button")).to_have_text("Keys 05")
        self.row(3).click(modifiers=["Shift"])
        self.page.locator("#query").fill("")
        self.check(2, 5)
        self.row(5).click(button="right")
        self.page.keyboard.press("Escape")
        self.check(2, 5)

    def download(self, kind):
        self.page.locator("#export").click()
        with self.page.expect_download(timeout=5000) as event:
            self.page.get_by_role("button", name="Download " + kind.upper()).click()
        self.assertEqual(event.value.suggested_filename, "daw-mcp-plugins." + kind)
        return event.value.path().read_bytes()

    def test_inventory_export_ignores_selection_filters_and_drafts(self):
        self.row(1).click()
        self.page.locator("#alias").fill("not-saved")
        self.page.locator("#query").fill("Keys 01")
        expect(self.rows).to_have_count(1)
        records = json.loads(self.download("json"))
        self.assertEqual(len(records), 15)
        self.assertEqual(
            set(records[0]),
            {
                "name",
                "vendor",
                "version",
                "kind",
                "alias",
                "access",
                "whitelisted",
                "present",
                "path",
            },
        )
        by_name = {record["name"]: record for record in records}
        self.assertEqual(by_name["Allowed"]["alias"], "allowed")
        self.assertTrue(by_name["Allowed"]["whitelisted"])
        self.assertIsNone(by_name["Keys 01"]["alias"])
        self.assertEqual(by_name["Reverb"]["access"], "View only")
        self.assertFalse(by_name["Missing"]["present"])
        self.assertEqual(by_name["Missing"]["access"], "Missing")
        self.check(1)
        expect(self.page.locator("#alias")).to_have_value("not-saved")
        self.page.locator("#query").fill("no matches")
        expect(self.rows).to_have_count(0)
        csv_data = self.download("csv")
        self.assertTrue(csv_data.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig"))))
        self.assertEqual([p["path"] for p in rows], [p["path"] for p in records])
        csv_by_name = {record["name"]: record for record in rows}
        self.assertEqual(csv_by_name["Allowed"]["whitelisted"], "true")
        self.assertEqual(csv_by_name["Missing"]["present"], "false")
        self.library.scan.assert_called_once()

    def test_export_handles_unicode_quotes_and_spreadsheet_formulas(self):
        data = catalog()
        row = data["plugins"][1]
        row.update(
            name='Synth "A", 音', vendor="  =1+1", version="+2", alias="saved", kind="unknown"
        )
        data["plugins"][2].update(name="@test", path=row["path"])
        self.library.scan.return_value = data
        self.page.locator("#rescan").click()
        expect(self.page.locator("#rows")).to_contain_text('Synth "A", 音')
        records = json.loads(self.download("json"))
        exported = next(r for r in records if r["alias"] == "saved")
        self.assertEqual(exported["vendor"], row["vendor"])
        self.assertEqual(exported["version"], row["version"])
        self.assertFalse(exported["whitelisted"])
        self.assertEqual(sum(r["path"] == row["path"] for r in records), 2)
        csv_rows = list(csv.DictReader(io.StringIO(self.download("csv").decode("utf-8-sig"))))
        saved = next(r for r in csv_rows if r["alias"] == "saved")
        self.assertEqual(saved["name"], row["name"])
        self.assertEqual(saved["vendor"], "'  =1+1")
        self.assertEqual(saved["version"], "'+2")
        self.assertIn("'@test", [r["name"] for r in csv_rows])

    def test_empty_scan_disables_export(self):
        self.library.scan.return_value = {**catalog(), "plugins": []}
        self.page.locator("#rescan").click()
        expect(self.rows).to_have_count(0)
        expect(self.page.locator("#export")).to_be_disabled()

    def test_touch_selection_without_modifier_keys(self):
        page = self.browser.new_page(has_touch=True, viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        page.goto(self.url)
        rows = page.locator("#rows tr")
        expect(rows).to_have_count(15)
        rows.nth(1).tap()
        rows.nth(3).tap()
        expect(page.locator("#selectedCount")).to_have_text("2")
        rows.nth(1).tap()
        expect(page.locator("#rows button[aria-pressed=true]")).to_have_text(["Keys 03"])
