"""Exercise the library with a real browser, host, editor subprocess and WAV path."""

import multiprocessing
import os
import secrets
import tempfile
from functools import partial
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
from tests.test_presets import ALIAS, Sampler, create_fixture, sample_capture, slow_capture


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
        expect(page.locator("#soundOpen")).to_have_text("Reopen VST editor")
        with page.expect_response("**/api/presets/reopen") as response:
            page.click("#soundOpen")
        self.assertTrue(response.value.ok)
        expect(page.locator("#soundStatus")).to_contain_text("Draft captured", timeout=12000)
        expect(page.locator("#soundAlias")).to_have_value(ALIAS)
        expect(page.locator("#soundDescription")).to_have_value("Cuba · Conga Set")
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

    def test_editor_loading_stages_and_reopen(self):
        page = self.browser.new_page(viewport={"width": 1280, "height": 850})
        self.addCleanup(page.close)
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(self.url)
        page.click("#toPresets")
        expect(page.locator("#soundSource")).to_have_value("kontakt")
        page.fill("#soundAlias", "cuba-salsa-ensemble")
        page.click("#soundOpen")
        status = page.locator("#soundStatus")
        expect(status).to_contain_text("Draft captured", timeout=12000)
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("plugin", "restoring", "open")}
        with patch("daw.plugins.presets.capture", partial(slow_capture, gates=gates)):
            page.click("#soundOpen")
            expect(status).to_have_text("Loading the VST…", timeout=12000)
            step = page.locator("#soundSteps [aria-current=step]")
            expect(step).to_have_text("Plugin")
            expect(page.locator("#soundTimer")).not_to_have_text("0s elapsed")
            gates["plugin"].set()
            expect(status).to_have_text("Restoring the saved sound…")
            expect(step).to_have_text("Sound")
            self.assertEqual(
                page.locator("#soundSteps").evaluate(
                    "list => new Set(Array.from(list.children, li => li.offsetTop)).size"
                ),
                1,
            )
            expect(page.locator("#soundSave")).to_be_disabled()
            expect(page.locator("#soundDiscard")).to_be_enabled()
            expect(page.locator("#soundAlias")).to_have_value("cuba-salsa-ensemble")
            if folder := os.environ.get("DAW_TEST_SCREENSHOTS"):
                page.screenshot(path=str(Path(folder) / "editor-progress.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if folder:
                page.screenshot(
                    path=str(Path(folder) / "editor-progress-mobile.png"), full_page=True
                )
            gates["restoring"].set()
            expect(status).to_contain_text("wait for samples")
            expect(page.locator("#soundSteps")).to_be_hidden()
            gates["open"].set()
            expect(status).to_contain_text("Draft captured", timeout=12000)
            expect(page.locator("#soundTimer")).to_be_hidden()
        page.click("#soundDiscard")
        expect(page.locator("#soundDiscard")).to_be_hidden()

    def test_studio_reopens_a_saved_vst_for_just_one_track(self):
        page = self.browser.new_page(viewport={"width": 1280, "height": 850})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.set_default_timeout(12000)
        delayed = []
        page.route("**/api/studio/instruments", lambda route: delayed.append(route), times=1)
        page.goto(self.url)
        page.click("#toStudio")
        page.click("#stBlank")
        page.click("#stAccept")
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        page.click("#stRealtime")
        page.click("#stFirstTrack")
        page.select_option("#stDialog select[name=voice]", "pad")
        delayed[0].continue_()
        expect(page.locator("#stDialog option[value='vst:kontakt']")).to_have_count(1)
        expect(page.locator("#stDialog select[name=voice]")).to_have_value("pad")
        page.select_option("#stDialog select[name=voice]", "vst:kontakt")
        page.click("#stAccept")
        page.click("#stInspector .st-edit-vst")
        status = page.locator("#soundStatus")
        expect(status).to_contain_text("Draft captured", timeout=12000)
        expect(page.locator("#soundAlias")).to_have_value("kontakt-2")
        page.fill("#soundAlias", "track-conga")
        page.fill("#soundLabel", "Slap")
        page.click("#soundMap")
        page.click("#soundSave")
        sound = page.locator("#stInspector [aria-label=Sound]")
        expect(sound).to_have_value("vst:track-conga")
        page.click("#stAddTrack")
        page.select_option("#stDialog select[name=voice]", "vst:track-conga")
        page.click("#stAccept")
        expect(page.locator("#stHeaders .st-edit-vst")).to_have_count(2)
        page.click("[data-pane=mix]")
        page.locator("#stMix .st-edit-vst").last.click()
        expect(status).to_contain_text("Draft captured", timeout=12000)
        expect(page.locator("#soundTarget")).to_contain_text("Other tracks will keep track-conga")
        expect(page.locator("#soundAlias")).to_have_value("track-conga-2")
        expect(page.locator("#soundMappings")).to_contain_text("60 · Slap")
        page.click("#soundSave")
        expect(sound).to_have_value("vst:track-conga-2")
        headers = page.locator("#stHeaders .st-edit-vst")
        expect(headers).to_have_text(["track-conga", "track-conga-2"])
        page.click("#stUndo")
        expect(headers).to_have_text(["track-conga", "track-conga"])
        headers.first.click()
        expect(status).to_contain_text("Draft captured", timeout=12000)
        page.click("#soundDiscard")
        expect(page.locator("#stHeaders")).to_be_visible()
        expect(headers).to_have_text(["track-conga", "track-conga"])
        self.assertFalse(errors)
