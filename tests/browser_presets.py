"""Exercise the library with a real browser, host, editor subprocess and WAV path."""

import os
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from playwright.sync_api import expect

from daw.api import server
from daw.config.files import read_config
from daw.config.store import SettingsStore
from daw.host.status import HostStatus
from daw.plugins.whitelist import Whitelist
from tests.browser_selection import BrowserTest
from tests.test_pool import TestWorker
from tests.test_presets import ALIAS, Sampler, create_fixture, sample_capture


class SavedBrowserTest(BrowserTest):
    @classmethod
    def make_library(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        library = Whitelist(create_fixture(folder))
        cls.store = SettingsStore(folder / "config.yaml")
        cls.host = server.app.state
        token = secrets.token_urlsafe(32)
        cls.enterClassContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        cls.enterClassContext(patch.object(server, "CONFIG_FILE", cls.store.path))
        cls.enterClassContext(
            patch.object(server, "read_config", lambda: read_config(cls.store.path))
        )
        cls.enterClassContext(patch.object(cls.host, "dashboard", HostStatus(), create=True))
        cls.enterClassContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[folder])
        )
        cls.enterClassContext(patch("daw.plugins.presets.capture", sample_capture))
        cls.enterClassContext(patch("daw.plugins.instruments.VST3Plugin", Sampler))
        cls.enterClassContext(patch("daw.render.pool.RenderWorker", TestWorker))
        cls.api = cls.enterClassContext(
            TestClient(server.app, headers={"Authorization": "Bearer " + token})
        )
        return library

    def test_create_map_audition_edit_delete(self):
        page = self.browser.new_page(viewport={"width": 1280, "height": 850})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.set_default_timeout(12000)
        page.goto(self.url)
        page.click("#toPresets")
        expect(page.locator("#soundSource")).to_have_value("kontakt")
        page.fill("#soundAlias", ALIAS)
        page.fill("#soundDescription", "Cuba · Conga Set")
        page.click("#soundOpen")
        expect(page.locator("#soundStatus")).to_contain_text("Draft captured", timeout=12000)
        page.locator("#soundKeys button").nth(2).click()
        expect(page.locator("#soundMessage")).to_contain_text("Played D4")
        page.fill("#soundLabel", "Open tone")
        page.click("#soundMap")
        page.fill("#soundNote", "64")
        page.fill("#soundLabel", "Slap")
        page.click("#soundMap")
        page.click("#soundSave")
        expect(page.locator("#soundList")).to_contain_text(ALIAS)
        expect(page.locator("#soundMappings")).to_contain_text("62 · Open tone")
        expect(page.locator("#soundMappings")).to_contain_text("64 · Slap")
        page.get_by_role("button", name="64 · Slap").click()
        expect(page.locator("#soundMessage")).to_contain_text("Played E4")
        self.assertEqual(len(self.api.get("/instruments").json()[ALIAS]["articulations"]), 2)
        if folder := os.environ.get("DAW_TEST_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / "instruments.png"))
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        if folder:
            page.screenshot(path=str(Path(folder) / "instruments-mobile.png"), full_page=True)
        page.get_by_label("Remove mapping for 64").click()
        page.click("#soundSave")
        expect(page.locator("#soundList")).to_contain_text("1 mapped")
        page.click("#soundDelete")
        expect(page.locator("#soundCount")).to_have_text("0")
        self.assertNotIn(ALIAS, self.api.get("/instruments").json())
        self.assertFalse(errors)
