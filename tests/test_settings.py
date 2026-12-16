"""Independent settings and library writes, migration and live renderer behavior."""

import base64
import os
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient

from daw import ROOT
from daw.api import server
from daw.api.admin import create_admin
from daw.config.files import migrate_config, read_config
from daw.config.models import HostSettings
from daw.config.store import SettingsStore
from daw.plugins.whitelist import Whitelist
from tests.fixtures import Synth, melody, smf
from tests.test_pool import TestWorker

LEGACY = b"""# Local defaults
sample_rate: 48000
max_duration_seconds: 240  # Timing
master:
  ceiling_db: -2.0
  limiter_release_ms: 95.0
instruments:
  brass:
    vst3: 'SWAM.vst3'  # Keep my patch
    state: 'patches/brass.vststate'
    expose: [expression]
    defaults: {expression: 0.4}
    fx: [{type: gain, gain_db: -3.5}]
disabled_instruments:
  keys: {vst3: Keys.vst3, preset: keys.vstpreset}
"""


class FileTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "config.yaml"
        self.library = self.root / "instruments.yaml"
        self.backup = self.root / "config.yaml.bak"

    def test_split_and_preserve_existing_configuration(self):
        self.config.write_bytes(LEGACY)
        self.assertTrue(migrate_config(self.config))
        self.assertEqual(self.backup.read_bytes(), LEGACY)
        self.assertIn(b"# Timing", self.config.read_bytes())
        self.assertNotIn(b"instruments:", self.config.read_bytes())
        self.assertIn(b"'patches/brass.vststate'", self.library.read_bytes())
        self.assertIn(b"# Keep my patch", self.library.read_bytes())
        self.assertNotIn(b"sample_rate:", self.library.read_bytes())
        snapshot = read_config(self.config)
        self.assertEqual(snapshot.max_duration_seconds, 240)
        self.assertEqual(snapshot.master.limiter_release_ms, 95)
        brass = snapshot.instruments["brass"]
        self.assertEqual(brass.state, str(self.root / "patches" / "brass.vststate"))
        self.assertEqual(brass.defaults, {"expression": 0.4})
        self.assertEqual(brass.expose, ["expression"])
        self.assertEqual(brass.fx[0].gain_db, -3.5)
        self.assertEqual(list(snapshot.disabled_instruments), ["keys"])
        self.assertFalse(migrate_config(self.config))
        self.assertEqual(snapshot, read_config(self.config))

    def test_recover_after_backup_and_library_publication(self):
        self.config.write_bytes(LEGACY)
        migrate_config(self.config)
        self.config.write_bytes(LEGACY)
        self.assertTrue(migrate_config(self.config))
        self.assertEqual(self.backup.read_bytes(), LEGACY)
        self.assertEqual(list(read_config(self.config).instruments), ["brass"])

    def test_do_not_overwrite_conflicting_files(self):
        self.config.write_bytes(LEGACY)
        for path in (self.backup, self.library):
            with self.subTest(path=path.name):
                path.write_bytes(b"other data")
                with self.assertRaises(ValueError):
                    migrate_config(self.config)
                self.assertEqual(self.config.read_bytes(), LEGACY)
                self.assertEqual(path.read_bytes(), b"other data")
                path.unlink()

    def test_broken_legacy_input_is_never_published(self):
        for source in (
            LEGACY + b"sample_rate: 48000\n",
            LEGACY + b"unexpected: true\n",
            b"instruments: {synth: {vst3: a.dll}}",
        ):
            self.config.write_bytes(source)
            with self.assertRaises(ValueError):
                migrate_config(self.config)
            self.assertFalse(self.library.exists())
            self.assertFalse(self.backup.exists())
            self.assertEqual(self.config.read_bytes(), source)

    def test_optional_files_and_examples(self):
        self.assertFalse(migrate_config(self.config))
        empty = read_config(self.config)
        self.assertEqual(empty.instruments, {})
        self.assertEqual(empty.max_duration_seconds, 180)
        self.library.write_bytes((ROOT / "instruments.example.yaml").read_bytes())
        self.assertEqual(len(read_config(self.config).instruments), 4)
        self.config.write_bytes((ROOT / "config.example.yaml").read_bytes())
        self.assertEqual(len(read_config(self.config).instruments), 4)
        self.library.unlink()
        self.assertFalse(read_config(self.config).instruments)
        self.assertFalse(self.backup.exists())


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "config.yaml"
        self.plugins = self.root / "instruments.yaml"
        self.store = SettingsStore(self.config)
        self.library = Whitelist(self.plugins, host_settings=self.store.read)
        self.token = secrets.token_urlsafe(32)
        self.dashboard = self.enterContext(
            TestClient(
                create_admin(self.token, 8766, self.library, settings=self.store),
                base_url="http://127.0.0.1:8766",
                client=("127.0.0.1", 1234),
                headers={"Authorization": "Bearer " + self.token},
            )
        )

    def snapshot(self):
        response = self.dashboard.get("/api/settings")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def save(self, changes, code=200, revision=None):
        response = self.dashboard.post(
            "/api/settings",
            json={"settings": changes, "revision": revision or self.snapshot()["revision"]},
        )
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def test_settings_are_private_strict_and_separate(self):
        self.assertEqual(
            self.dashboard.get(
                "/api/settings", headers={"Authorization": "Bearer wrong"}
            ).status_code,
            401,
        )
        self.assertEqual(self.snapshot()["settings"], HostSettings().model_dump())
        for invalid in (
            {"instruments": {}},
            {"disabled_instruments": {}},
            {"token": "test"},
            {"max_duration_seconds": 600.1},
            {"max_duration_seconds": 0},
            {"max_tail_seconds": 31},
            {"render_timeout_seconds": 3601},
            {"max_events": "123"},
            {"sample_rate": True},
            {"bit_depth": 32},
            {"max_saved_files": -1},
            {"master": {"limiter_release_ms": 0}},
            {"master": {"preset": "x"}},
            {"master": {"ceiling_db": 0}},
        ):
            with self.subTest(invalid=invalid):
                self.save(invalid, 422)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.plugins.exists())
        self.save({"max_duration_seconds": 600.0})
        self.assertFalse(self.plugins.exists())
        self.assertEqual(read_config(self.config).max_duration_seconds, 600.0)

    def test_preserve_comments_unedited_fields_and_external_changes(self):
        self.config.write_bytes(LEGACY)
        migrate_config(self.config)
        original = self.plugins.read_bytes()
        first = self.snapshot()
        self.assertNotIn("brass", str(first))
        settings = self.save({"master": {"ceiling_db": -0.8}, "max_duration_seconds": 310})[
            "settings"
        ]
        self.assertEqual(settings["master"], {"ceiling_db": -0.8, "limiter_release_ms": 95.0})
        self.assertEqual(settings["sample_rate"], 48000)
        self.assertIn(b"# Timing", self.config.read_bytes())
        self.save({"max_duration_seconds": 190}, 409, first["revision"])
        self.assertEqual(self.snapshot()["settings"], settings)
        before = self.snapshot()["revision"]
        self.config.write_text("max_events: 50\n")
        self.save({"max_parts": 6}, 409, before)
        self.assertEqual(self.config.read_text(), "max_events: 50\n")
        self.assertEqual(self.plugins.read_bytes(), original)
        self.config.write_text("unknown: 5\n")
        self.assertEqual(self.dashboard.get("/api/settings").status_code, 409)
        self.assertEqual(self.config.read_text(), "unknown: 5\n")

    def test_host_edit_during_check_preserves_both(self):
        started, release = Event(), Event()
        self.config.write_bytes(b"sample_rate: 48000\n")
        (self.root / "Synth.vst3").touch()
        with patch("daw.plugins.whitelist.standard_folders", return_value=[self.root]):
            (row,) = self.library.scan(False)["plugins"]

        def check(settings, alias):
            self.assertEqual(settings.sample_rate, 48000)
            started.set()
            self.assertTrue(release.wait(5))
            return {}

        with (
            patch("daw.plugins.whitelist.check_instrument", side_effect=check),
            ThreadPoolExecutor() as pool,
        ):
            task = pool.submit(self.library.change, row["id"], True, "synth")
            try:
                self.assertTrue(started.wait(3))
                self.save({"max_duration_seconds": 420})
                saved = self.config.read_bytes()
            finally:
                release.set()
            self.assertEqual(task.result()["enabled"], ["synth"])
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertEqual(list(read_config(self.config).instruments), ["synth"])
        self.assertEqual(yaml.safe_load(self.config.read_bytes())["max_duration_seconds"], 420)
        self.assertNotIn("max_duration_seconds", self.plugins.read_text())

    def test_authenticated_limits_follow_live_edits_and_render_enforcement(self):
        self.plugins.write_text("instruments: {piano: {vst3: piano.vst3}}\n")
        original = self.plugins.read_bytes()
        self.save({"max_duration_seconds": 1})
        owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=owner))
        self.enterContext(patch.object(server, "CONFIG_FILE", self.config))
        self.enterContext(patch.object(server, "read_config", lambda: read_config(self.config)))
        self.enterContext(patch("daw.render.pool.RenderWorker", TestWorker))
        load = self.enterContext(patch("daw.render.engine.open_instrument", return_value=Synth()))
        agent = self.enterContext(TestClient(server.app))
        self.assertIn("GET /limits", agent.get("/ai").text)
        self.assertEqual(agent.get("/limits").status_code, 401)
        invite = agent.post("/ai/invite", headers={"Authorization": "Bearer " + owner}).json()
        token = invite["link"].split("#token=")[1]
        session = agent.post("/session", headers={"Authorization": "Bearer " + token}).json()
        agent.headers["Authorization"] = "Bearer " + session["access_token"]
        self.assertEqual(agent.get("/api/settings").status_code, 404)
        self.assertEqual(agent.post("/api/settings", json={}).status_code, 404)
        self.assertEqual(agent.post("/limits", json={}).status_code, 405)
        self.assertEqual(agent.get("/limits").json()["max_duration_seconds"], 1)
        body = {"midi_base64": base64.b64encode(smf(melody())).decode(), "instrument_id": "piano"}
        self.assertEqual(agent.post("/render", json=body).status_code, 422)
        load.assert_not_called()
        self.save(
            {
                "max_duration_seconds": 400,
                "render_timeout_seconds": 450,
                "max_tail_seconds": 0.25,
                "max_saved_files": 0,
            }
        )
        limits = agent.get("/limits").json()
        self.assertEqual(limits["max_duration_seconds"], 400)
        self.assertEqual(limits["render_timeout_seconds"], 450)
        self.assertEqual(limits["default_tail_seconds"], 0.25)
        self.assertFalse(limits["json_saves_enabled"])
        self.assertNotIn("max_saved_bytes", limits)
        self.assertNotIn("instruments", limits)
        self.assertEqual(agent.post("/render", json=body).status_code, 200)
        self.save({"bit_depth": 16, "max_duration_seconds": 200})
        self.assertEqual(agent.post("/render", json=body).status_code, 200)
        load.assert_called_once()
        self.save({"sample_rate": 48000})
        self.assertEqual(agent.get("/health").json()["loaded_instruments"], [])
        self.assertEqual(self.plugins.read_bytes(), original)
        self.plugins.write_text("invalid: true\n")
        self.assertEqual(agent.get("/limits").status_code, 503)
        self.plugins.unlink()
        self.assertEqual(agent.get("/instruments").json(), {})
        self.assertEqual(agent.post("/render", json=body).status_code, 422)
