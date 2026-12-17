"""Run real browser gestures against the admin UI with a synthetic catalog."""

import csv
import io
import json
import os
import secrets
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import uvicorn
from fastapi import HTTPException
from playwright.sync_api import expect, sync_playwright

from daw.api.admin import HOST, create_admin
from daw.config.models import HostSettings
from daw.config.store import SettingsStore
from daw.host.status import HostStatus
from daw.plugins.whitelist import Whitelist
from tests.fixtures import settings


def catalog(count=12, slots=63):
    names = ["Allowed", *(f"Keys {i:02d}" for i in range(1, count + 1)), "Reverb", "Missing"]
    return {
        "plugins": [
            {
                "id": f"plugin-{i:017d}",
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
        "serial": 1,
        "revision": 1,
        "check_limits": {"auto": 5, "cores": 8, "max_manual": 8},
        "work": {"active": [], "total": 0, "completed": 0, "failed": 0, "limit": 5, "items": []},
        "folders": [],
        "skipped": 0,
        "can_scan_drives": False,
    }


class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = cls.make_library()
        token = secrets.token_urlsafe(32)
        sock = cls.enterClassContext(socket.socket())
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        sock.listen()
        cls.url = f"http://{HOST}:{port}/#{token}"
        app = create_admin(
            token,
            port,
            cls.library,
            getattr(cls, "host", None),
            settings=getattr(cls, "store", None),
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM"), args=getattr(cls, "browser_args", [])
        )
        cls.addClassCleanup(cls.browser.close)


class ServerPageTest(BrowserTest):
    make_library = Mock

    def test_copy_uses_remote_address_and_disables_without_a_route(self):
        self.library.scan.return_value = catalog()
        monitor = self.host.dashboard
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        page.add_init_script(
            "Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => {"
            " window.copied = text; }}});"
        )
        page.goto(self.url)
        expect(page.locator("#serverAddress")).to_have_text(monitor.address)
        expect(page.locator("#serverAdapter")).to_have_text("Wi-Fi")
        page.locator("#checkNetwork").click()
        expect(page.locator("#networkHelp")).to_be_visible()
        page.locator("#copyTestAddress").click()
        expect(page.locator("#serverNotice")).to_contain_text("Test URL copied")
        self.assertEqual(page.evaluate("window.copied"), monitor.address + "/ai")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.locator("#copyInvite").click()
        expect(page.locator("#serverNotice")).to_contain_text("New AI link copied")
        self.assertEqual(page.evaluate("window.copied"), monitor.address + "/ai#token=test")
        with (
            patch.object(monitor, "address", ""),
            patch.object(
                monitor, "invite_error", "No remote AI link. Restart with --host <LAN IP>."
            ),
        ):
            expect(page.locator("#copyInvite")).to_be_disabled()
            expect(page.locator("#networkHelp")).to_be_hidden()
            expect(page.locator("#serverAddress")).to_have_text(monitor.invite_error)
            expect(page.locator("#instrumentLoads button").first).to_be_enabled()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_on_demand_activity_and_library_tabs(self):
        self.library.scan.return_value = catalog()
        monitor = self.host.dashboard
        page = self.browser.new_page(viewport={"width": 1280, "height": 850})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(err))
        page.goto(self.url)
        expect(page.locator("#serverView")).to_be_visible()
        expect(page.locator("#instrumentLoads button")).to_have_count(2)
        expect(page.locator("#loadTitle")).to_have_text("0 of 2 instruments loaded")
        started, release = threading.Event(), threading.Event()

        async def load(state, aliases):
            import asyncio

            self.assertEqual(aliases, ["piano"])
            monitor.update("piano", "queued", "")
            monitor.update("piano", "loading", "")
            started.set()
            await asyncio.to_thread(release.wait, 10)
            monitor.update("piano", "ready", "")

        with patch("daw.api.admin.load_instruments", side_effect=load):
            page.get_by_role("button", name="Load piano", exact=True).click()
            try:
                self.assertTrue(started.wait(2))
                expect(page.locator("#serverPhase")).to_have_text("Loading")
                expect(page.locator("#loadBar")).to_be_visible()
                page.locator("#toLibrary").click()
                page.locator("#query").fill("Keys 02")
            finally:
                release.set()
            page.locator("#toServer").click()
            expect(page.locator("#loadTitle")).to_have_text("1 of 2 instruments loaded")
            expect(page.locator("#loadPercent")).to_have_text("100%")
        page.locator('[data-load="ready"]').click()
        expect(page.locator("#instrumentLoads li")).to_have_count(1)
        page.locator("#toLibrary").click()
        expect(page.locator("#query")).to_have_value("Keys 02")
        page.locator("#toServer").click()
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertFalse(errors)

    @classmethod
    def setUpClass(cls):
        monitor = HostStatus()
        monitor.address = "http://192.168.1.23:8765"
        monitor.adapter = "Wi-Fi"
        monitor.begin(settings())
        cls.host = SimpleNamespace(dashboard=monitor, access=Mock(invite=lambda: "/ai#token=test"))
        super().setUpClass()


class SettingsPageTest(BrowserTest):
    @classmethod
    def make_library(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.store = SettingsStore(folder / "config.yaml")
        monitor = HostStatus()
        monitor.address = "http://192.168.1.23:8765"
        monitor.begin(settings())
        cls.host = SimpleNamespace(dashboard=monitor)
        return Mock(scan=Mock(return_value=catalog()))

    def setUp(self):
        self.store.path.unlink(missing_ok=True)
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 850})
        self.addCleanup(self.page.close)
        self.page.goto(self.url)
        self.page.locator("#toSettings").click()
        expect(self.page.locator("#max_duration_seconds")).to_have_value("180")

    def test_preview_validation_tab_draft_and_save(self):
        page = self.page
        duration = page.locator("#max_duration_seconds")
        save = page.locator("#saveSettings")
        expect(page.locator("#timelinePreview")).to_contain_text("2 min 59 sec")
        expect(save).to_be_disabled()
        for invalid in ["0", "601", ""]:
            duration.fill(invalid)
            expect(save).to_be_disabled()
            expect(duration).to_have_attribute("aria-invalid", "true")
        duration.fill("360")
        page.locator("#render_timeout_seconds").fill("500")
        page.locator("#max_tail_seconds").fill("0")
        page.locator("#sample_rate").fill("48000")
        page.locator("#bit_depth").select_option("16")
        page.locator("#limiter_release_ms").fill("65")
        page.locator("#max_saved_files").fill("0")
        expect(page.locator("#spacePreview")).to_contain_text("disabled")
        page.locator("#toLibrary").click()
        expect(page.locator("#settingsView")).to_be_hidden()
        page.locator("#toServer").click()
        page.locator("#toSettings").click()
        expect(duration).to_have_value("360")
        expect(page.locator("#timelinePreview")).to_contain_text("6 min of MIDI")
        expect(save).to_be_enabled()
        self.assertFalse(self.store.path.exists())
        save.click()
        expect(page.locator("#settingsMessage")).to_contain_text("Settings saved")
        config = self.store.read()
        self.assertEqual(config.max_duration_seconds, 360)
        self.assertEqual(config.render_timeout_seconds, 500)
        self.assertEqual(config.max_tail_seconds, 0)
        self.assertEqual(config.sample_rate, 48000)
        self.assertEqual(config.bit_depth, 16)
        self.assertEqual(config.master.limiter_release_ms, 65)
        self.assertEqual(config.max_saved_files, 0)
        page.reload()
        page.locator("#toSettings").click()
        expect(duration).to_have_value("360")
        page.locator("#resetSettings").click()
        expect(duration).to_have_value("180")
        self.assertEqual(self.store.read().max_duration_seconds, 360)
        page.locator("#reloadSettings").click()
        expect(duration).to_have_value("360")
        page.locator("#resetSettings").click()
        save.click()
        expect(page.locator("#settingsMessage")).to_contain_text("Settings saved")
        self.assertEqual(self.store.read(), HostSettings())

    def test_external_edits_and_small_screens(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 800})
        page.locator("#max_duration_seconds").fill("280")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.store.path.write_text("max_duration_seconds: 410\n")
        page.locator("#saveSettings").click()
        expect(page.locator("#settingsMessage")).to_contain_text("changed elsewhere")
        expect(page.locator("#max_duration_seconds")).to_have_value("280")
        self.assertEqual(self.store.read().max_duration_seconds, 410)
        page.locator("#reloadSettings").click()
        expect(page.locator("#max_duration_seconds")).to_have_value("410")


class SelectionTest(BrowserTest):
    make_library = Mock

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
        expect(self.page.locator("#rescan")).to_be_enabled()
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

    def test_type_sources_filter_search_and_export(self):
        data = catalog()
        for i, name in enumerate(
            [
                "SWAM Alto Flute 3",
                "FabFilter Pro-Q 3",
                "Youlean Loudness Meter 2",
                "Komplete Kontrol",
                "Custom synth",
            ],
            start=1,
        ):
            data["plugins"][i].update(name=name, kind="unknown")
        data["plugins"][6].update(name="Vital", kind="effect")
        self.library.scan.return_value = data
        page = self.page
        page.locator("#rescan").click()
        expect(page.locator("#rows")).to_contain_text("SWAM Alto Flute 3")
        for kind, name in [
            ("utility", "Youlean Loudness Meter 2"),
            ("host", "Komplete Kontrol"),
            ("unknown", "Custom synth"),
        ]:
            page.locator("#kind").select_option(kind)
            expect(self.rows).to_have_count(1)
            expect(self.row(0).locator("button")).to_have_text(name)
        page.locator("#kind").select_option("effect")
        expect(self.rows.locator("button")).to_have_text(["FabFilter Pro-Q 3", "Vital", "Reverb"])
        self.row(1).click()
        expect(page.locator("#type")).to_have_text("Effect")
        expect(page.locator("#typeSource")).to_have_text("VST3")
        expect(page.locator("#description")).to_be_hidden()
        expect(page.locator("#status")).to_have_text("View only")
        expect(page.locator("#edit")).to_be_hidden()
        page.locator("#kind").select_option("instrument")
        page.locator("#query").fill("breathier tone")
        expect(self.rows).to_have_count(1)
        self.row(0).click()
        expect(self.row(0).locator(".summary")).to_contain_text("breathier tone")
        expect(page.locator("#typeSource")).to_have_text("Catalog")
        expect(page.locator("#status")).to_have_text("Available")
        page.locator("#review").click()
        expect(page.locator("#reviewList")).to_contain_text("Instrument · Catalog")
        page.keyboard.press("Escape")
        records = json.loads(self.download("json"))
        flute = next(r for r in records if r["name"] == "SWAM Alto Flute 3")
        self.assertEqual(flute["kind"], "unknown")
        self.assertEqual(flute["display_kind"], "instrument")
        self.assertEqual(flute["kind_source"], "catalog")
        self.assertEqual(flute["category"], "Woodwinds")
        self.assertIn("breathier tone", flute["description"])
        self.assertFalse(flute["whitelisted"])
        csv_rows = csv.DictReader(io.StringIO(self.download("csv").decode("utf-8-sig")))
        self.assertEqual(next(r for r in csv_rows if r["name"] == "Vital")["kind_source"], "vst3")

    def test_checks_on_left_and_type_visible_at_all_sizes(self):
        page = self.page
        for width in [1280, 1024, 390]:
            page.set_viewport_size({"width": width, "height": 840})
            checks = page.locator("#checks").bounding_box()
            library = page.locator(".library").bounding_box()
            expect(page.get_by_role("columnheader", name="Description")).to_be_visible()
            expect(self.row(0).locator(".alias:visible")).to_have_text("allowed")
            if width > 920:
                self.assertLess(checks["x"], library["x"])
                expect(self.row(0).locator(".plugin-type")).to_be_visible()
            else:
                self.assertLess(checks["y"], library["y"])
                label = self.row(0).locator(".compact-type")
                expect(label).to_be_visible()
                expect(label).to_have_text("Instrument · VST3")

    def test_grid_categories_developers_search_and_selection(self):
        data = catalog()
        for row, name in zip(
            data["plugins"][1:5],
            ["TR5 CSR Hall", "TR5 CSR Plate", "FabFilter Pro-R", "FabFilter Pro-Q 3"],
            strict=True,
        ):
            row.update(name=name, vendor="", kind="unknown")
        data["plugins"][5].update(
            name="Custom Space", vendor="Local Audio", categories=["Reverb", "Stereo"]
        )
        data["plugins"][6].update(name="Vital", vendor="Other", categories=["Sampler", "Drum"])
        self.library.scan.return_value = data
        page = self.page
        page.locator("#rescan").click()
        expect(page.locator("#rows")).to_contain_text("Custom Space")
        grid = page.locator("#facetGrid")
        reverb = grid.get_by_role("button", name="Reverb 4")
        expect(reverb).to_be_visible()
        self.assertEqual(
            len(grid.evaluate("(e) => getComputedStyle(e).gridTemplateColumns.split(' ')")), 2
        )
        expect(grid.get_by_title("Synth", exact=True)).to_have_count(0)
        grid.get_by_title("Stereo", exact=True).click()
        expect(self.rows).to_have_count(1)
        expect(page.locator("#categoryTags")).to_contain_text("Stereo")
        expect(page.locator("#categoryTags")).to_contain_text("VST3")
        self.row(0).click()
        reverb.click()
        expect(self.rows).to_have_count(4)
        grid.get_by_title("EQ", exact=True).click()
        expect(self.rows).to_have_count(5)
        page.locator('[data-facet="developers"]').click()
        page.locator("#facetQuery").fill("multi")
        expect(grid.locator("button")).to_have_count(1)
        grid.get_by_title("IK Multimedia", exact=True).click()
        expect(self.rows.locator("button")).to_have_text(["TR5 CSR Hall", "TR5 CSR Plate"])
        expect(self.row(0).locator("td.desc-col")).to_contain_text("concert hall")
        expect(page.get_by_role("columnheader", name="Description")).to_be_visible()
        expect(page.locator("#selectedCount")).to_have_text("1")
        page.locator("#kind").select_option("effect")
        page.locator("#query").fill("hall")
        expect(self.rows).to_have_count(1)
        page.locator("#clearFacets").click()
        expect(page.locator("#query")).to_have_value("hall")
        expect(page.locator("#kind")).to_have_value("effect")
        page.locator("#query").fill("")
        page.locator("#kind").select_option("")
        expect(self.rows).to_have_count(15)
        expect(grid.get_by_title("Other", exact=True)).to_be_visible()
        expect(grid.get_by_title("Vital Audio", exact=True)).to_have_count(0)
        expect(self.rows.locator("button[aria-pressed=true]")).to_have_text("Custom Space")

    def test_editor_confirmation_effects_and_live_metadata(self):
        page = self.page
        page.locator("#query").fill("Reverb")
        self.row(0).click(button="right")
        page.locator("#menuOpen").click()
        expect(page.locator("#confirmTitle")).to_have_text("Open VST editor?")
        expect(page.locator("#confirmPath")).to_contain_text("Reverb.vst3")
        page.keyboard.press("Escape")
        self.library.open_editor.assert_not_called()
        expect(page.locator("#edit")).to_be_hidden()
        page.locator("#openEditor").click()
        key = catalog()["plugins"][13]["id"]
        result = catalog()
        result["editors"] = {
            key: {
                "status": "open",
                "metadata": {
                    "categories": ["Room", "Stereo"],
                    "kind": "effect",
                    "description": "Early reflections",
                },
            }
        }
        self.library.open_editor.return_value = result
        self.library.progress.return_value = result
        page.locator("#apply").click()
        expect(page.locator("#editorStatus")).to_contain_text("host desktop")
        expect(page.locator("#openEditor")).to_be_disabled()
        expect(page.locator("#description")).to_have_text("Early reflections")
        expect(page.locator("#facetGrid").get_by_title("Room", exact=True)).to_be_visible()
        self.library.open_editor.assert_called_once_with(key, None)
        page.locator("#query").fill("Keys 02")
        self.row(0).click()
        expect(page.locator("#openEditor")).to_be_enabled()
        page.locator("#alias").fill("my-keys")
        self.library.progress.return_value = {**result, "editors": {key: {"status": "closed"}}}
        expect(page.locator("#facetGrid").get_by_title("Room", exact=True)).to_have_count(0)
        expect(page.locator("#alias")).to_have_value("my-keys")
        page.locator("#query").fill("Missing")
        expect(page.locator("#openEditor")).to_be_disabled()

    def test_editorless_plugin_shows_read_only_controls(self):
        self.row(1).click()
        key = catalog()["plugins"][1]["id"]
        self.library.open_editor.return_value = {
            **catalog(),
            "editors": {
                key: {
                    "status": "parameters",
                    "parameters": [["attack", "5 ms"], ["gain", "-6 dB"]],
                }
            },
        }
        page = self.page
        page.locator("#openEditor").click()
        page.locator("#apply").click()
        expect(page.locator("#editorStatus")).to_contain_text("no editor window")
        expect(page.locator("#controls dt")).to_have_text(["attack", "gain"])
        expect(page.locator("#controls dd")).to_have_text(["5 ms", "-6 dB"])
        expect(page.locator("#controls input")).to_have_count(0)
        self.row(2).click()
        expect(page.locator("#controls")).to_be_hidden()

    def test_shell_member_selection_and_editor_errors(self):
        page = self.page
        self.row(1).click()
        key = catalog()["plugins"][1]["id"]
        choices = ["Room", "Hall"]
        self.library.open_editor.return_value = {
            **catalog(),
            "editors": {key: {"status": "choose", "choices": choices}},
        }
        page.locator("#openEditor").click()
        page.locator("#apply").click()
        expect(page.locator("#memberBox")).to_be_visible()
        page.locator("#member").select_option(label="Hall")
        self.library.open_editor.return_value = {
            **catalog(),
            "editors": {
                key: {
                    "status": "failed",
                    "choices": choices,
                    "member": "Hall",
                    "error": "Cannot open this editor.",
                }
            },
        }
        page.locator("#openEditor").click()
        expect(page.locator("#question")).to_contain_text("Hall")
        page.locator("#apply").click()
        expect(page.locator("#editorStatus")).to_have_text("Cannot open this editor.")
        expect(page.locator("#openEditor")).to_be_enabled()
        self.library.open_editor.assert_called_with(key, 1)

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
                "display_kind",
                "kind_source",
                "category",
                "description",
                "category_source",
                "developer",
                "developer_source",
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


class CheckPanelTest(BrowserTest):
    @classmethod
    def make_library(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        for name in ["Pianoteq 7", "SWAM Alto Sax 3", "SWAM Violin 3", "Unknown", "Vital"]:
            (folder / (name + ".vst3")).touch()
        cls.enterClassContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[folder])
        )
        cls.enterClassContext(patch("daw.config.parallel.available_cores", return_value=8))
        return Whitelist(folder / "instruments.yaml")

    def test_live_work_while_selecting_other_instruments(self):
        release = threading.Event()

        def check(_, alias):
            if alias == "pianoteq-7":
                release.wait(25)
            elif alias == "swam-alto-sax-3":
                raise HTTPException(422, "Sample check failed")

        self.enterContext(patch("daw.plugins.whitelist.check_instrument", side_effect=check))
        self.addCleanup(release.set)
        page = self.browser.new_page(viewport={"width": 1280, "height": 820})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(err))
        page.goto(self.url)
        state = page.locator("#workState")
        limit = page.get_by_label("Parallel checks")
        expect(limit).to_be_enabled()
        expect(limit).to_have_value("auto")
        expect(limit.locator("option:checked")).to_have_text("Auto (5)")
        expect(state).to_have_text("Idle")
        limit.select_option("1")
        page.reload()
        expect(limit).to_have_value("1")
        expect(page.locator("#rows .catalog svg path")).to_have_count(4)
        expect(page.locator("#type")).to_have_text("Instrument")
        expect(page.locator("#typeSource")).to_have_text("Catalog")
        expect(page.locator("#rows .summary").first).to_be_visible()
        expect(page.locator("#description")).to_be_visible()
        rows = page.locator("#rows tr")
        rows.nth(0).click()
        rows.nth(1).click(modifiers=["Shift"])
        page.locator("#review").click()
        page.locator("#enable").click()
        expect(state).to_have_text("Working")
        expect(page.locator("dialog[open]")).to_have_count(0)
        expect(page.locator("#activeChecks [data-state=checking]")).to_contain_text("Pianoteq")
        expect(page.locator("#activeChecks [data-state=queued]")).to_contain_text("SWAM Alto")
        expect(page.locator("#rows tr[data-pending]")).to_have_count(2)
        expect(page.locator("#edit")).to_be_disabled()
        expect(page.locator("#openEditor")).to_be_disabled()
        page.locator("#selectAll").click()
        expect(page.locator("#selectedCount")).to_have_text("3")
        page.locator("#clearSelection").click()
        page.reload()
        expect(state).to_have_text("Working")
        expect(page.locator("#rows tr[data-pending]")).to_have_count(2)
        page.locator("#query").fill("Vital")
        rows.first.click()
        page.locator("#edit").click()
        page.locator("#apply").click()
        expect(page.locator("#activeChecks li")).to_have_count(3)
        expect(page.locator("dialog[open]")).to_have_count(0)
        limit.select_option("2")
        expect(page.locator("#progress")).to_have_text("2 of 3 checked")
        expect(page.locator("#activeChecks")).to_contain_text("Sample check failed")
        expect(page.locator("#checkBar")).to_have_attribute("value", "2")
        expect(page.locator("#query")).to_have_value("Vital")
        expect(rows.first).to_contain_text("Whitelisted")
        expect(page.locator("#typeSource")).to_have_text("Checked")
        page.locator("#query").fill("Violin")
        rows.first.click()
        page.locator("#alias").fill("violin-draft")
        release.set()
        expect(state).to_have_text("Idle")
        expect(page.locator("#percent")).to_have_text("100%")
        expect(page.locator("#checkCounts")).to_have_text("2 enabled · 1 failed")
        expect(page.locator("#alias")).to_have_value("violin-draft")
        expect(page.locator("#selectedCount")).to_have_text("1")
        expect(page.locator("#query")).to_have_value("Violin")
        expect(page.locator("dialog[open]")).to_have_count(0)
        page.locator("#query").fill("")
        expect(page.locator("#rows tr[data-pending]")).to_have_count(0)
        page.locator("#rows").get_by_text("Unknown", exact=True).click()
        expect(page.locator("#type")).to_have_text("Unverified")
        expect(page.locator("#typeSource")).to_be_empty()
        expect(page.locator("#description")).to_be_hidden()
        limit.select_option("auto")
        page.reload()
        expect(limit).to_have_value("auto")
        self.assertFalse(errors)
