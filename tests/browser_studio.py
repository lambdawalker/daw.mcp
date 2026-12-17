"""Playwright interaction with the real shared edit routes and Web Audio output."""

import multiprocessing
import os
import secrets
import tempfile
import wave
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from playwright.sync_api import expect

from daw.api import server
from daw.config.files import read_config
from daw.config.store import SettingsStore
from daw.host.status import HostStatus
from daw.realtime.worker import Worker
from daw.studio.models import Song
from daw.studio.store import Studio
from tests.browser_selection import BrowserTest, catalog
from tests.fixtures import ensemble
from tests.test_live_parallel import controlled_owner
from tests.test_studio import example


class StudioBrowserTest(BrowserTest):
    browser_args = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]

    @classmethod
    def make_library(cls):
        secret = secrets.token_urlsafe(32)
        cls.enterClassContext(patch.dict(os.environ, DAW_API_TOKEN=secret))
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.store = SettingsStore(folder / "config.yaml")
        cls.store.path.write_text("sample_rate: 16000\n")
        cls.enterClassContext(patch.object(server, "CONFIG_FILE", cls.store.path))
        cls.enterClassContext(
            patch.object(server, "read_config", lambda: read_config(cls.store.path))
        )
        monitor = HostStatus()
        monitor.address = "http://192.168.1.23:8765"
        cls.host = server.app.state
        cls.enterClassContext(patch.object(cls.host, "dashboard", monitor, create=True))
        cls.ai = cls.enterClassContext(TestClient(server.app))
        link = cls.ai.post("/ai/invite", headers={"Authorization": "Bearer " + secret}).json()[
            "link"
        ]
        token = cls.ai.post(
            "/session", headers={"Authorization": "Bearer " + link.split("#token=")[1]}
        ).json()["access_token"]
        cls.ai.headers["Authorization"] = "Bearer " + token
        return Mock(scan=Mock(return_value=catalog()))

    def setUp(self):
        self.host.studio = Studio(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.page = self.browser.new_page(viewport={"width": 1420, "height": 960})
        self.errors = []
        self.addCleanup(self.assertEqual, self.errors, [])
        self.addCleanup(self.page.close)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(self.url)
        self.page.locator("#toStudio").click()
        expect(self.page.locator("#stDemo")).to_be_visible()

    def test_resize_studio_panels(self):
        page = self.page
        page.click("#stDemo")
        expect(page.locator("#stGrid")).to_be_visible()

        def size(panel, axis="width"):
            return page.locator("#st" + panel).bounding_box()[axis]

        def drag(handle, dx=0, dy=0):
            box = page.locator("#stResize" + handle).bounding_box()
            x = box["x"] + box["width"] / 2
            y = box["y"] + box["height"] / 2
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + dx, y + dy, steps=5)
            page.mouse.up()

        tracks, side = size("Headers"), size("Inspector")
        timeline, height = size("Timeline"), size("Timeline", "height")
        piano = size("Piano", "height")
        drag("Tracks", dx=64)
        drag("Inspector", dx=-52)
        drag("Dock", dy=-54)
        self.assertEqual(size("Headers"), tracks + 64)
        self.assertEqual(size("Inspector"), side + 52)
        self.assertEqual(size("Timeline"), timeline - 116)
        self.assertEqual(size("Timeline", "height"), height - 54)
        self.assertEqual(size("Piano", "height"), piano + 54)
        if folder := os.environ.get("DAW_TEST_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / "studio-panels.png"))
        page.click("[data-pane=mix]")
        mixer = size("Mix", "height")
        drag("Dock", dy=26)
        self.assertEqual(size("Mix", "height"), mixer - 26)
        page.click("[data-pane=history]")
        history = size("History", "height")
        page.locator("#stResizeDock").press("ArrowUp")
        self.assertEqual(size("History", "height"), history + 10)
        page.reload()
        page.click("#toStudio")
        expect(page.locator("#stPiano")).to_be_visible()
        self.assertEqual(size("Piano", "height"), piano + 54)
        self.assertEqual(size("Headers"), tracks + 64)
        self.assertEqual(size("Inspector"), side + 52)
        page.click("[data-pane=mix]")
        self.assertEqual(size("Mix", "height"), mixer - 26)
        page.click("[data-pane=history]")
        self.assertEqual(size("History", "height"), history + 10)
        page.click("#stInspectorButton")
        expect(page.locator("#stResizeInspector")).to_be_hidden()
        page.click("#stInspectorButton")
        self.assertEqual(size("Inspector"), side + 52)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("#stInspector")).to_be_hidden()
        self.assertGreaterEqual(size("Timeline"), 142)
        page.click("#stInspectorButton")
        expect(page.locator("#stInspector")).to_be_visible()
        overlay = size("Inspector")
        drag("Inspector", dx=30)
        self.assertEqual(size("Inspector"), overlay - 30)
        page.set_viewport_size({"width": 1420, "height": 960})
        expect(page.locator("#stHeaders")).to_have_css("width", f"{tracks + 64:g}px")
        page.locator("#stResizeTracks").dblclick()
        self.assertEqual(size("Headers"), tracks)
        page.locator("#stResizeDock").press("Enter")
        self.assertEqual(size("History", "height"), history)

    def test_agent_session_updates_the_browser_and_mix(self):
        page = self.page
        page.locator("#stDemo").click()
        expect(page.locator(".st-track")).to_have_count(5)
        self.assertFalse(self.ai.get("/studio/projects").json()["projects"])
        page.locator("#stShare").click()
        page.locator("#stAccept").click()
        expect(page.locator("#stShare")).to_have_text("Shared with AI")
        (doc,) = self.ai.get("/studio/projects").json()["projects"]
        url = "/studio/projects/" + doc["id"]
        result = self.ai.post(
            url + "/edit",
            json={
                "revision": doc["revision"],
                "operations": [{"op": "set_song", "values": {"name": "From the AI", "bpm": 115}}],
            },
        )
        self.assertEqual(result.status_code, 200)
        expect(page.locator("#stBpm")).to_have_value("115")
        expect(page.locator("#stSaved")).to_contain_text("AI")
        page.locator("#stFollow").click()
        expect(page.locator("#stFollow")).to_have_attribute("aria-pressed", "true")
        page.wait_for_function(
            "document.querySelector('#stFollow').getAttribute('aria-pressed') === 'true'"
        )
        for _ in range(25):
            if self.ai.get(url + "/transport").json()["enabled"]:
                break
            page.wait_for_timeout(100)
        self.assertEqual(
            self.ai.post(
                url + "/transport", json={"revision": 3, "action": "play", "beat": 0}
            ).status_code,
            200,
        )
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause", timeout=12000)
        expect(page.locator("#stClock")).not_to_have_text("0:00.000")
        page.locator("#stStop").click()
        page.locator("[data-pane=mix]").click()
        page.locator("#stRealtime").click()
        page.locator("#stLive").click()
        page.locator("#stPlay").click()
        expect(page.locator("#stOperation")).to_contain_text("Live mix", timeout=15000)
        page.locator("#stMix .mute").first.click()
        expect(page.locator("#stSaved")).to_contain_text("Rev 4")
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        self.assertTrue(self.ai.get(url).json()["song"]["tracks"][0]["mute"])
        page.locator("#stStop").click()
        page.locator("#stUndo").click()
        expect(page.locator("#stMix .mute").first).to_have_attribute("aria-pressed", "false")
        for width in (850, 390):
            page.set_viewport_size({"width": width, "height": 850})
            expect(page.locator("#stInspector")).to_be_hidden()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))

    def test_edit_mixer_and_inspector_readouts(self):
        page = self.page
        song = Song.model_validate(example()["song"])
        song.tracks[1].gain_db = -8
        project = self.host.studio.create(True, song)["id"]
        expect(page.locator("#stPerformance")).to_be_visible(timeout=12000)
        page.click("[data-pane=mix]")
        strips = page.locator("#stMix .st-strip")
        level = strips.nth(1).get_by_role("spinbutton", name="dB")
        expect(level).to_have_value("-8")
        level.click()
        page.keyboard.type("-3.25")
        page.keyboard.press("Enter")
        expect(page.locator("#stSaved")).to_contain_text("Rev 2")
        expect(strips.nth(1).locator(".fader")).to_have_value("-3.25")
        expect(page.locator("#stTrackList [aria-label=Volume]").nth(1)).to_have_value("-3.25")
        expect(strips.first).to_have_class("st-strip current")
        self.assertEqual(self.host.studio.snapshot(True, project).tracks[1].gain_db, -3.25)
        level.click()
        page.keyboard.type("-4")
        page.keyboard.press("Escape")
        expect(level).to_have_value("-3.25")
        level.fill("99")
        level.press("Enter")
        self.assertFalse(level.evaluate("e => e.checkValidity()"))
        level.press("Escape")
        page.click("#stUndo")
        expect(level).to_have_value("-8")

        master = strips.last.get_by_role("spinbutton", name="dB")
        master.click()
        page.keyboard.type("-2.7")
        page.keyboard.press("Tab")
        expect(page.locator("#stInspector [aria-label='Master dB']")).to_have_value("-2.7")
        expect(strips.last.locator(".fader")).to_be_focused()
        self.assertEqual(self.host.studio.snapshot(True, project).master_db, -2.7)
        inspector = page.locator("#stInspector")
        pan = inspector.get_by_role("spinbutton", name="Pan")
        pan.click()
        page.keyboard.type("0.36")
        page.keyboard.press("Enter")
        expect(strips.first.locator("[aria-label=Pan]")).to_have_value("0.36")
        strips.first.locator("[aria-label=Pan]").press("ArrowLeft")
        expect(pan).to_have_value("0.35")
        low = inspector.get_by_role("spinbutton", name="Low")
        low.click()
        page.keyboard.type("-1")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        expect(inspector.locator("[aria-label=Low]")).to_have_value("-1.5")
        self.assertEqual(self.host.studio.snapshot(True, project).tracks[0].fx.low_db, -1.5)
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#stNotice")).to_be_hidden()
        if folder := os.environ.get("DAW_TEST_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / "studio-values.png"))

    def test_draw_move_duplicate_export_and_undo(self):
        page = self.page
        page.locator("#stBlank").click()
        page.locator("#stAccept").click()
        page.locator("#stFirstTrack").click()
        page.locator("#stAccept").click()
        expect(page.locator("#stKeys")).to_be_visible()
        page.locator("#stKeys").click(position={"x": 90, "y": 112})
        expect(page.locator("#stSaved")).to_contain_text("Rev 3")
        expect(page.locator("#stInspector")).to_contain_text("1 note · 0 controller events")
        page.click("#stVelocityText")
        page.keyboard.type("111")
        page.keyboard.press("Enter")
        expect(page.locator("#stSaved")).to_contain_text("Rev 4")
        expect(page.locator("#stVelocity")).to_have_value("111")
        box = page.locator("#stGrid").bounding_box()
        x, y = box["x"] + 40, box["y"] + 75
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 108, y, steps=5)
        page.mouse.up()
        expect(page.locator('#stInspector [aria-label="Start"]')).to_have_value("4")
        page.locator("#stDuplicate").click()
        expect(page.locator('#stInspector [aria-label="Start"]')).to_have_value("8")
        page.locator("#stUndo").click()
        expect(page.locator("#stSaved")).to_contain_text("Rev 7")
        for fmt, magic in [("midi", b"MThd"), ("mix", b"RIFF")]:
            page.locator("#stExport").click()
            page.locator("#stForm select").select_option(fmt)
            with page.expect_download() as download:
                page.locator("#stAccept").click()
            self.assertEqual(download.value.path().read_bytes()[:4], magic)
        page.locator("#stFiles").set_input_files(
            {"name": "test.mid", "mimeType": "audio/midi", "buffer": ensemble()}
        )
        expect(page.locator(".st-track")).to_have_count(3)

    def test_keyboard_and_microphone_recording(self):
        page = self.page
        page.locator("#stBlank").click()
        page.locator("#stAccept").click()
        for i, mode in enumerate(("keyboard", "mic"), 1):
            page.locator("#stRec").click()
            page.locator("#stForm select").select_option(mode)
            page.locator("#stAccept").click()
            expect(page.locator("#stOperation")).to_contain_text("Recording")
            if mode == "keyboard":
                page.keyboard.press("a", delay=170)
                page.keyboard.press("d", delay=200)
            else:
                page.wait_for_timeout(900)
            page.locator("#stStop").click()
            expect(page.locator(".st-track")).to_have_count(i, timeout=8000)
        expect(page.locator("#stInspector")).to_contain_text("Audio clip")
        doc = self.host.studio.get(True, self.host.studio.listing(True)[0]["id"])
        self.assertEqual(len(doc["song"]["tracks"][0]["clips"][0]["notes"]), 2)
        self.assertGreater(doc["assets"][0]["seconds"], 0.1)

    def test_review_limits_and_retry_without_restarting(self):
        page = self.page
        self.addCleanup(self.store.path.write_bytes, self.store.path.read_bytes())
        self.store.path.write_text("sample_rate: 16000\nmax_parts: 2\nmax_events: 100\n")
        page.locator("#stDemo").click()
        expect(page.locator("#stNotice")).to_contain_text("Live playback exceeds")
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "false")
        page.locator("#stShare").click()
        page.locator("#stAccept").click()
        expect(page.locator("#stShare")).to_have_text("Shared with AI")
        page.locator("#stPlay").click()
        expect(page.locator("#stNotice")).to_contain_text("Maximum parts from 2 to at least 5")
        page.locator("#stReviewLimits").click()
        expect(page.locator("#requiredLimits")).to_contain_text("5 parts")
        expect(page.locator("#max_parts")).to_have_value("2")
        expect(page.locator("#saveSettings")).to_be_disabled()
        page.locator("#max_events").fill("4000")
        page.locator("#max_duration_seconds").fill("300")
        page.locator("#toServer").click()
        doc = self.ai.get("/studio/projects").json()["projects"][0]
        url = "/studio/projects/" + doc["id"] + "/render"
        response = self.ai.post(url, json={"revision": doc["revision"]})
        self.assertEqual(response.status_code, 422)
        page.locator("#requests .review-limits").first.click()
        page.locator("#useRequiredLimits").click()
        expect(page.locator("#max_parts")).to_have_value("5")
        expect(page.locator("#max_events")).to_have_value("4000")
        expect(page.locator("#max_duration_seconds")).to_have_value("300")
        self.assertEqual(self.store.read().max_parts, 2)
        page.locator("#saveSettings").click()
        expect(page.locator("#settingsMessage")).to_contain_text("Settings saved")
        self.assertEqual(self.store.read().max_parts, 5)
        # Press Play before the dashboard finishes refreshing the saved limits.
        waiting = []
        page.route("**/api/studio/projects", lambda route: waiting.append(route), times=1)
        with page.expect_request("**/api/studio/projects"):
            page.locator("#toStudio").click()
        page.locator("#stPlay").click()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Cancel playback")
        waiting[0].continue_()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause", timeout=12000)
        expect(page.locator("#stPerformance")).to_be_visible()
        page.locator("#stStop").click()

    def test_export_uses_current_host_settings_after_playback(self):
        page = self.page
        page.locator("#stDemo").click()
        page.locator("#stRealtime").click()
        page.locator("#stPlay").click()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause", timeout=12000)
        page.locator("#stStop").click()
        original = self.host.settings
        self.addCleanup(self.host.worker.configure, original)
        settings = original.model_copy(update={"bit_depth": 16})
        with patch.object(self.host, "settings", settings):
            self.host.worker.configure(settings)
            self.host.config_revision += 1
            page.locator("#stExport").click()
            with page.expect_download() as download:
                page.locator("#stAccept").click()
            with wave.open(str(download.value.path()), "rb") as wav:
                self.assertEqual(wav.getsampwidth(), 2)

    def test_parallel_track_progress_and_early_play(self):
        page = self.page
        self.addCleanup(self.store.path.write_bytes, self.store.path.read_bytes())
        self.store.path.write_text("sample_rate: 16000\nparallel_loads: 2\n")
        path = self.store.path.with_name("instruments.yaml")
        self.addCleanup(path.unlink, missing_ok=True)
        path.write_text("instruments:\n  piano: {vst3: piano.vst3}\n  bass: {vst3: bass.vst3}\n")
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("piano", "bass")}
        worker = partial(Worker, owner=partial(controlled_owner, gates=gates))
        self.enterContext(patch("daw.api.realtime.Worker", worker))
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:bass"
        song.tracks[1].clips[0].start = 0
        song.tracks[1].clips[0].length = 16
        song.tracks[1].clips[0].notes[0].length = 16
        song.tracks.append(song.tracks[0].model_copy(update={"id": "third", "name": "Keys"}))
        self.host.studio.create(True, song)
        badges = page.locator("#stTrackList .st-vst")
        expect(page.locator("#stTrackList [data-state=loading]")).to_have_count(2, timeout=10000)
        expect(badges.last).to_have_attribute("data-state", "queued")
        expect(page.locator("#stOperation")).to_have_text("Loading 2 instruments")
        page.locator("[data-pane=mix]").click()
        page.locator("#stPlay").click()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        expect(page.locator("#stClock")).not_to_have_text("0:00.000")
        expect(page.locator("#stOperation")).to_contain_text("Playing · Loading")
        gates["bass"].set()
        expect(badges.nth(1)).to_have_attribute("data-state", "ready")
        expect(badges.last).to_have_attribute("data-state", "loading")
        expect(page.locator("#stMix [data-state=loading]")).to_have_count(2)
        expect(page.locator("#stPeak")).not_to_have_text("– dB")
        gates["piano"].set()
        expect(page.locator("#stMix [data-state=ready]")).to_have_count(3)
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        expect(page.locator("#stPeak")).not_to_have_text("– dB")
        page.locator("#stStop").click()

    def test_serial_play_while_loading_stop_and_failure_isolation(self):
        page = self.page
        self.addCleanup(self.store.path.write_bytes, self.store.path.read_bytes())
        self.store.path.write_text("sample_rate: 16000\nparallel_loads: 1\n")
        path = self.store.path.with_name("instruments.yaml")
        self.addCleanup(path.unlink, missing_ok=True)
        path.write_text(
            "instruments:\n  piano: {vst3: piano.vst3}\n  bass: {vst3: bass.vst3}\n  broken: {vst3: broken.vst3}\n"
        )
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("piano", "bass", "broken")}
        gates["broken"].set()
        worker = partial(Worker, owner=partial(controlled_owner, gates=gates))
        self.enterContext(patch("daw.api.realtime.Worker", worker))
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:bass"
        self.host.studio.create(True, song)
        badges = page.locator("#stTrackList .st-vst")
        expect(badges.first).to_have_attribute("data-state", "loading", timeout=10000)
        expect(badges.last).to_have_attribute("data-state", "queued")
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Play")
        expect(page.locator("#stInspector")).not_to_contain_text("Load controls")
        page.locator("[data-pane=mix]").click()
        name = page.locator("#stInspector [aria-label=Name]")
        name.focus()
        gates["piano"].set()
        expect(badges.first).to_have_attribute("data-state", "ready")
        expect(badges.last).to_have_attribute("data-state", "loading")
        expect(page.locator("#stInspector [aria-label=dynamics]")).to_be_visible()
        expect(name).to_be_focused()
        expect(page.locator("#stMix .st-vst").first).to_have_attribute("data-state", "ready")
        page.locator("#stPlay").click()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        expect(page.locator("#stPeak")).not_to_have_text("– dB")
        page.locator("#stStop").click()
        gates["bass"].set()
        expect(badges.last).to_have_attribute("data-state", "ready")
        expect(page.locator("#stPerformance")).to_be_visible()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Play")
        expect(page.locator("#stClock")).to_have_text("0:00.000")
        page.locator("#stPlay").click()
        expect(page.locator("#stPeak")).not_to_have_text("– dB")
        page.locator("#stStop").click()
        page.locator("#stInspector [aria-label=Sound]").select_option("vst:broken")
        expect(badges.first).to_have_attribute("data-state", "failed")
        expect(badges.last).to_have_attribute("data-state", "ready")
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#stNotice")).to_contain_text("Could not load broken")
        page.locator("#stUndo").click()
        expect(page.locator("#stSaved")).to_contain_text("Rev 3")
        expect(badges.first).to_have_attribute("data-state", "ready")
        expect(badges.last).to_have_attribute("data-state", "ready")

    def test_navigation_preserves_ready_and_loading_instruments(self):
        page = self.page
        path = self.store.path.with_name("instruments.yaml")
        self.addCleanup(path.unlink, missing_ok=True)
        path.write_text("instruments:\n  piano: {vst3: piano.vst3}\n  bass: {vst3: bass.vst3}\n")
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("piano", "bass")}
        gates["piano"].set()
        factory = Mock(side_effect=partial(Worker, owner=partial(controlled_owner, gates=gates)))
        self.enterContext(patch("daw.api.realtime.Worker", factory))
        self.library.presets.return_value = (read_config(self.store.path), "v1")
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:bass"
        self.host.studio.create(True, song)
        badges = page.locator("#stTrackList .st-vst")
        expect(badges.first).to_have_attribute("data-state", "ready", timeout=12000)
        expect(badges.last).to_have_attribute("data-state", "loading")
        page.click("[data-pane=mix]")
        page.click("#toPresets")
        page.click("#toServer")
        gates["bass"].set()
        expect(badges.last).to_have_attribute("data-state", "ready")
        page.click("#toStudio")
        expect(page.locator("#stMix [data-state=ready]")).to_have_count(2)
        expect(page.locator("#stOperation")).to_contain_text("Live preview · Ready")
        page.click("#stPlay")
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        factory.assert_called_once()

    def test_switch_projects_and_return_with_automatic_preview(self):
        page = self.page
        page.locator("#stDemo").click()
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#stFollow")).to_be_hidden()
        expect(page.locator(".st-vst")).to_have_count(0)
        first = page.locator("#stProjects").input_value()
        page.locator("#stNew").click()
        page.locator("#stAccept").click()
        expect(page.locator("#stFirstTrack")).to_be_visible()
        page.locator("#stProjects").select_option(first)
        expect(page.locator(".st-track")).to_have_count(5)
        page.locator("#stPlay").click()
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause", timeout=12000)
        expect(page.locator("#stPerformance")).to_be_visible()
        page.locator("#toServer").click()
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "true")
        page.locator("#toStudio").click()
        expect(page.locator("#stPerformance")).to_be_visible(timeout=12000)
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Play")
        page.locator("#stRealtime").click()
        page.locator("#toServer").click()
        page.locator("#toStudio").click()
        expect(page.locator("#stRealtime")).to_have_attribute("aria-pressed", "false")

    def enable_realtime(self, midi=False):
        page = self.page
        page.locator("#stAudioSettings").click()
        page.locator("#stForm select[name=output]").select_option("browser")
        page.locator("#stForm select[name=frames]").select_option("128")
        if midi:
            page.locator("#stForm input[name=keyboard]").check()
            page.locator("#stForm input[name=midi]").check()
        page.locator("#stAccept").click()
        expect(page.locator("#stPerformance")).to_contain_text("128 frames", timeout=15000)
        expect(page.locator("#stLive")).to_be_disabled()

    def test_realtime_browser_stream_and_agent_edits(self):
        page = self.page
        requests = []
        page.on("request", lambda req: requests.append(req.url))
        page.locator("#stDemo").click()
        page.locator("#stShare").click()
        page.locator("#stAccept").click()
        expect(page.locator("#stShare")).to_have_text("Shared with AI")
        self.enable_realtime()
        page.locator("#stFollow").click()
        (doc,) = self.ai.get("/studio/projects").json()["projects"]
        url = "/studio/projects/" + doc["id"]
        for _ in range(32):
            if self.ai.get(url + "/transport").json()["enabled"]:
                break
            page.wait_for_timeout(100)
        self.assertEqual(
            self.ai.post(
                url + "/transport", json={"revision": 2, "action": "play", "beat": 8}
            ).status_code,
            200,
        )
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        expect(page.locator("#stClock")).to_contain_text("0:05.")
        self.assertEqual(self.ai.get(url + "/transport").json()["realtime"]["frames"], 128)
        expect(page.locator("#stPeak")).not_to_have_text("– dB")
        self.assertEqual(
            self.ai.post(
                url + "/edit",
                json={
                    "revision": 2,
                    "operations": [
                        {"op": "set_song", "values": {"bpm": 112}},
                        {
                            "op": "set_track",
                            "track": self.ai.get(url).json()["song"]["tracks"][0]["id"],
                            "values": {"mute": True},
                        },
                    ],
                },
            ).status_code,
            200,
        )
        expect(page.locator("#stBpm")).to_have_value("112")
        expect(page.locator("#stTrackList .mute").first).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#stPlay")).to_have_attribute("aria-label", "Pause")
        page.locator("#stTrackList .mute").first.click()
        expect(page.locator("#stSaved")).to_contain_text("Rev 4")
        page.locator("#stStop").click()
        expect(page.locator("#stClock")).to_have_text("0:00.000")
        self.assertFalse([r for r in requests if r.endswith(("/render", "/monitor"))])
        page.locator("#stRealtime").click()
        expect(page.locator("#stPerformance")).to_be_hidden()
        expect(page.locator("#stLive")).to_be_enabled()

    def test_realtime_audition_input_record_and_panic(self):
        page = self.page
        page.evaluate("""() => {
          const input=window.midiInput=new EventTarget();
          input.addEventListener("midimessage",e=>input.onmidimessage?.(e));
          Object.defineProperty(navigator, "requestMIDIAccess", {value: async()=>({inputs:new Map([["key",input]])})});
          window.sendNote = bytes => input.dispatchEvent(Object.assign(new Event("midimessage"),{data:bytes}));
        }""")
        page.locator("#stBlank").click()
        page.locator("#stAccept").click()
        page.locator("#stFirstTrack").click()
        page.locator("#stAccept").click()
        self.enable_realtime(True)
        peak = page.locator("#stPeak")
        page.evaluate("sendNote([144,62,110])")
        expect(peak).not_to_have_text("– dB")
        page.evaluate("sendNote([128,62,0])")
        expect(peak).to_have_text("– dB")
        page.locator("#stKeys").click(position={"x": 30, "y": 110})
        expect(peak).not_to_have_text("– dB")
        expect(peak).to_have_text("– dB")
        page.keyboard.down("a")
        expect(peak).not_to_have_text("– dB")
        page.locator("#stPanic").click()
        expect(peak).to_have_text("– dB")
        page.keyboard.up("a")
        page.locator("#stRec").click()
        page.locator("#stForm select").select_option("keyboard")
        page.locator("#stAccept").click()
        expect(page.locator("#stOperation")).to_contain_text("Recording")
        page.keyboard.press("d", delay=260)
        page.locator("#stStop").click()
        expect(page.locator("#stSaved")).to_contain_text("Rev 3")
        expect(page.locator("#stInspector")).to_contain_text("1 note")
        page.locator("#stRec").click()
        page.locator("#stForm select").select_option("midi")
        page.locator("#stAccept").click()
        expect(page.locator("#stOperation")).to_contain_text("Recording")
        page.evaluate("sendNote([176,11,100]);sendNote([144,70,99]);sendNote([224,0,68])")
        page.wait_for_timeout(160)
        page.evaluate("sendNote([128,70,0]);sendNote([208,42])")
        page.locator("#stStop").click()
        expect(page.locator("#stInspector")).to_contain_text("1 note · 3 controller events")
        page.evaluate("""() => {
          window.notes=[];
          const post=Worker.prototype.postMessage;
          Worker.prototype.postMessage=function(data,...rest){
            if(data.action==="midi") notes.push([data.kind,data.key]);
            return post.call(this,data,...rest);
          };
        }""")
        page.evaluate("sendNote([144,62,110])")
        page.locator("#toServer").click()
        page.keyboard.press("a")
        page.evaluate("sendNote([144,64,110]);sendNote([176,11,100])")
        self.assertEqual(page.evaluate("notes"), [[9, 62], [8, 62]])
        page.click("#toStudio")
        expect(page.locator("#stPerformance")).to_contain_text("128 frames")
        page.evaluate("sendNote([144,62,110]);sendNote([128,62,0])")
        page.keyboard.press("a")
        self.assertEqual(page.evaluate("notes"), [[9, 62], [8, 62]] * 2 + [[9, 60], [8, 60]])
