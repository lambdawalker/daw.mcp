"""Host discovery, local access controls, YAML editing and real native reloads."""

import base64
import json
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.testclient import TestClient

import server
from admin import create_admin
from models import read_config
from tests.fixtures import melody, smf
from vst_inventory import discover, standard_folders
from whitelist import Whitelist

ORIGIN = "http://127.0.0.1:8766"


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = self.folder / "config.yaml"
        self.library = Whitelist(self.cfg)
        self.roots = self.enterContext(
            patch("whitelist.standard_folders", return_value=[self.folder])
        )
        self.probe = self.enterContext(patch("whitelist.check_instrument"))
        self.token = secrets.token_urlsafe(32)
        self.app = create_admin(self.token, 8766, self.library)
        self.client = self.enterContext(
            TestClient(
                self.app,
                base_url=ORIGIN,
                client=("127.0.0.1", 49620),
                headers={"authorization": "Bearer " + self.token, "origin": ORIGIN},
            )
        )
        self.module = self.folder / "Synth.VST3"
        self.module.write_bytes(b"module")

    def scan(self):
        response = self.client.post("/api/scan", json={})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["plugins"]

    def edit(self, row, alias, allow=True, expected=200):
        response = self.client.post(
            "/api/whitelist", json={"id": row["id"], "alias": alias, "allow": allow}
        )
        self.assertEqual(response.status_code, expected, response.text)
        if expected == 200:
            return next(p for p in response.json()["plugins"] if p["alias"] == alias)

    def test_loopback_secret_origin_and_fixed_assets(self):
        for page in ("/", "/admin.js", "/admin.css"):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(self.token, response.text)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/config.yaml").status_code, 404)
        for headers, status in [
            ({"authorization": "Bearer " + secrets.token_urlsafe(32)}, 401),
            ({"host": "other.invalid:8766"}, 403),
            ({"origin": "http://127.0.0.1:8765"}, 403),
            ({"sec-fetch-site": "cross-site"}, 403),
        ]:
            self.assertEqual(
                self.client.post("/api/scan", json={}, headers=headers).status_code, status
            )
        self.assertEqual(self.client.post("/api/scan?token=x", json={}).status_code, 403)
        with TestClient(self.app, base_url=ORIGIN, client=("10.1.1.21", 1)) as remote:
            denied = remote.post(
                "/api/scan",
                json={},
                headers={"authorization": "Bearer " + self.token, "x-forwarded-for": "127.0.0.1"},
            )
            self.assertEqual(denied.status_code, 403)
        with TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 1)) as local:
            self.assertEqual(local.post("/api/scan", json={}).status_code, 401)

    def test_only_server_selections_and_aliases(self):
        self.assertEqual(
            self.client.post("/api/scan", json={"root": str(self.folder)}).status_code, 422
        )
        self.assertEqual(self.client.post("/api/scan", json={"full": 1}).status_code, 422)
        self.assertEqual(self.client.post("/api/scan", content="{}").status_code, 415)
        self.assertEqual(self.client.post("/api/scan", json={"x": "X" * 4096}).status_code, 413)
        (row,) = self.scan()
        valid = {"allow": True, "alias": "synth", "id": row["id"]}
        for extra in (
            {"path": str(self.module)},
            {"vst3": "other.vst3"},
            {"alias": "../x"},
            {"id": str(self.module)},
            {"allow": "false"},
        ):
            self.assertEqual(
                self.client.post("/api/whitelist", json={**valid, **extra}).status_code, 422
            )
        self.edit({"id": "x" * 24}, "synth", expected=409)
        self.probe.assert_not_called()
        self.assertFalse(self.cfg.exists())

    def test_bundle_classes_and_deduplication_without_native_code(self):
        bundle = self.folder / "Vendor" / "Mix.vst3"
        resources = bundle / "Contents" / "Resources"
        resources.mkdir(parents=True)
        (resources / "Ignore.vst3").touch()
        (self.folder / "Legacy.dll").touch()
        (resources / "moduleinfo.json").write_text(
            """{
          "Classes": [
            {"Category": "Audio Module Class", "Name": "Keys", "Sub Categories": ["Instrument",], "Vendor": "Music", "Version": "1"},
            {"Category": "Audio Module Class", "Name": "Delay", "Sub Categories": ["Fx"]},
            {"Category": "Component Controller Class", "Name": "Hidden"},
          ],
        }""",
            encoding="utf-8",
        )
        self.roots.return_value = [self.folder, bundle.parent, self.folder / "missing"]
        rows = {r["name"]: r for r in self.scan()}
        self.assertEqual(set(rows), {"Synth", "Keys", "Delay"})
        self.assertEqual(rows["Keys"]["vendor"], "Music")
        self.assertEqual(rows["Synth"]["kind"], "unknown")
        self.edit(rows["Delay"], "delay", expected=422)
        self.probe.assert_not_called()
        self.edit(rows["Keys"], "keys")
        self.assertEqual(read_config(self.cfg).instruments["keys"].plugin_name, "Keys")
        self.probe.assert_called_once()

    def test_scan_scopes(self):
        with patch.dict(os.environ, DAW_VST3_DIRS=os.pathsep.join([str(self.folder), "relative"])):
            self.assertIn(self.folder, standard_folders())
            self.assertNotIn(Path("relative"), standard_folders())
        with patch("whitelist.fixed_drives", return_value=[self.folder]):
            result = self.client.post("/api/scan", json={"full": True}).json()
            self.assertEqual(result["folders"], [str(self.folder)])
            self.assertEqual(len(result["plugins"]), 1)
            self.roots.assert_not_called()
        with patch("whitelist.fixed_drives", return_value=[]):
            self.assertEqual(self.client.post("/api/scan", json={"full": True}).status_code, 400)

    def test_directory_links_are_skipped(self):
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        try:
            (elsewhere / "link").symlink_to(self.folder, target_is_directory=True)
        except OSError:
            self.skipTest("Host cannot create a symbolic link")
        self.assertEqual(discover([elsewhere]), (set(), 0))

    def test_yaml_keyword_is_a_valid_alias(self):
        (row,) = self.scan()
        active = self.edit(row, "off")
        self.assertIn("off", read_config(self.cfg).instruments)
        self.edit(active, "off", False)
        self.assertIn("off", read_config(self.cfg).disabled_instruments)

    def test_first_enable_revoke_last_and_restore(self):
        (row,) = self.scan()
        self.assertFalse(self.cfg.exists())
        active = self.edit(row, "keys")
        self.assertTrue(active["allowed"])
        self.edit(row, "keys", expected=409)
        self.edit(active, "different", False, expected=409)
        inactive = self.edit(active, "keys", False)
        self.assertFalse(inactive["allowed"])
        saved = read_config(self.cfg)
        self.assertFalse(saved.instruments)
        self.assertIn("keys", saved.disabled_instruments)
        self.assertEqual(self.module.read_bytes(), b"module")
        restored = self.edit(inactive, "keys")
        self.assertTrue(restored["allowed"])
        self.assertEqual(self.probe.call_count, 2)

    def test_retain_patch_defaults_comments_and_relative_paths(self):
        self.cfg.write_text(
            """# Keep this note
sample_rate: 48000
instruments:
  keys:
    vst3: 'Synth.VST3'
    state: 'patches/test.vststate'
    defaults: {decay: 0.5}
    expose: [decay]
    fx:
      - {type: reverb, wet_level: 0.25}
  gone:
    vst3: 'Missing.vst3'
""",
            encoding="utf-8",
        )
        before = read_config(self.cfg).model_dump()
        keys = next(p for p in self.scan() if p["alias"] == "keys")
        off = self.edit(keys, "keys", False)
        self.edit(off, "keys")
        self.assertEqual(before, read_config(self.cfg).model_dump())
        content = self.cfg.read_text(encoding="utf-8")
        self.assertIn("# Keep this note", content)
        self.assertIn("'patches/test.vststate'", content)
        gone = next(p for p in self.scan() if p["alias"] == "gone")
        self.assertFalse(gone["present"])
        removed = self.edit(gone, "gone", False)
        self.edit(removed, "gone", expected=409)
        self.assertNotIn("gone", read_config(self.cfg).instruments)

    def test_changes_during_scan_or_validation_do_not_overwrite_edits(self):
        (row,) = self.scan()
        self.module.write_bytes(b"new binary")
        self.edit(row, "keys", expected=409)
        (row,) = self.scan()
        self.cfg.write_bytes(b"instruments: {}\nsample_rate: 48000\n")
        self.edit(row, "keys", expected=409)
        self.probe.assert_not_called()
        (row,) = self.scan()
        self.probe.side_effect = lambda *_: self.cfg.write_bytes(b"instruments: {}\n# changed\n")
        self.edit(row, "keys", expected=409)
        self.assertIn(b"# changed", self.cfg.read_bytes())
        self.cfg.write_bytes(b"instruments: {abc: null}\n")
        self.assertEqual(self.client.post("/api/scan", json={}).status_code, 409)

    def test_duplicate_alias_and_failed_native_check_are_safe(self):
        self.cfg.write_text("instruments: {keys: {vst3: Other.vst3}}\n", encoding="utf-8")
        original = self.cfg.read_bytes()
        row = next(p for p in self.scan() if not p["alias"])
        self.edit(row, "keys", expected=409)
        self.probe.assert_not_called()
        self.probe.side_effect = HTTPException(422, "Cannot load")
        self.edit(row, "new", expected=422)
        self.assertEqual(self.cfg.read_bytes(), original)


@unittest.skipUnless(os.environ.get("MDA_VST3"), "Set MDA_VST3 for native dashboard changes")
class NativeAccessTest(unittest.TestCase):
    def test_change_whitelist_while_running(self):
        vst = Path(os.environ["MDA_VST3"]).resolve(strict=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        config = folder / "config.yaml"
        config.write_bytes(b"instruments: {}\n")
        library = Whitelist(config)
        self.enterContext(patch("whitelist.standard_folders", return_value=[vst.parent]))
        token = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        self.enterContext(patch.object(server, "CONFIG_FILE", config))
        self.enterContext(
            patch.object(server, "read_config", side_effect=lambda: read_config(config))
        )
        agent = self.enterContext(
            TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
        )
        self.assertEqual(agent.post("/api/scan", json={}).status_code, 404)
        self.assertEqual(agent.get("/instruments").json(), {})
        worker = server.app.state.worker
        piano = next(p for p in library.scan(False)["plugins"] if p["name"] == "mda Piano")
        active = library.change(piano["id"], True, "piano")
        self.assertEqual(agent.get("/health").json()["loaded_instruments"], ["piano"])
        payload = {
            "instrument_id": "piano",
            "midi_base64": base64.b64encode(smf(melody())).decode(),
        }
        self.assertEqual(agent.post("/render", json=payload).status_code, 200)
        key = next(p["id"] for p in active["plugins"] if p["alias"] == "piano")
        library.change(key, False, "piano")
        self.assertEqual(agent.post("/render", json=payload).status_code, 422)
        self.assertEqual(agent.get("/instruments").json(), {})
        self.assertIs(worker, server.app.state.worker)
        config.write_bytes(b"invalid: {}")
        self.assertEqual(agent.get("/health").status_code, 503)


class LauncherTest(unittest.TestCase):
    def test_admin_launcher_outside_checkout_without_config(self):
        root = Path(__file__).resolve().parents[1]
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory())) / "host with spaces"
        checkout.mkdir()
        script = "run-admin.bat" if os.name == "nt" else "run-admin.sh"
        for name in (script, ".python-version", "pyproject.toml", "uv.lock", "README.md"):
            shutil.copy(root / name, checkout)
        for source in root.glob("*.py"):
            shutil.copy(source, checkout)
        shutil.copytree(root / "admin_ui", checkout / "admin_ui")
        (checkout / "Test.vst3").touch()
        env = dict(os.environ, DAW_VST3_DIRS=str(checkout))
        for key in ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV", "DAW_API_TOKEN", "VST3_PATH"):
            env.pop(key, None)
        command = [str(checkout / script), "--no-browser", "--port", "0"]
        if os.name == "nt":
            command = [os.environ["COMSPEC"], "/d", "/c", "call", *command]
        # Keep the temporary private URL out of CI logs.
        output = checkout / "launch.log"
        with output.open("wb") as log:
            process = subprocess.Popen(
                command, cwd=checkout.parent, env=env, stdout=log, start_new_session=os.name != "nt"
            )
        try:
            deadline = time.monotonic() + 45
            while process.poll() is None and time.monotonic() < deadline:
                line = output.read_bytes().splitlines()
                if line and b"127.0.0.1:" in line[-1] and b"/#" in line[-1]:
                    url = urlsplit(line[-1].decode().split()[-1])
                    break
                time.sleep(0.1)
            else:
                self.fail("Admin launcher failed to provide a private URL")
            self.assertEqual(url.hostname, "127.0.0.1")
            client = HTTPConnection(url.hostname, url.port, timeout=10)
            try:
                client.request("GET", "/")
                self.assertIn(b"Plugin library", client.getresponse().read())
                client.request(
                    "POST",
                    "/api/scan",
                    body=b"{}",
                    headers={
                        "Authorization": "Bearer " + url.fragment,
                        "Content-Type": "application/json",
                    },
                )
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("Test", [p["name"] for p in json.load(response)["plugins"]])
                self.assertFalse((checkout / "config.yaml").exists())
            finally:
                client.close()
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
