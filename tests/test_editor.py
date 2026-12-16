"""Host-only VST3 editor entry point, native metadata and process lifecycle."""

import json
import multiprocessing
import os
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from daw.api.admin import create_admin
from daw.plugins.editor import Editor, _show
from daw.plugins.inventory import Plugin, clean_metadata
from daw.plugins.whitelist import Whitelist


def simulated_window(pipe, plugin, stamp, member):
    # Spawn a real process and replace only the desktop plugin at the loader boundary.
    def show_editor():
        if (
            threading.current_thread() is not threading.main_thread()
            or "DAW_API_TOKEN" in os.environ
        ):
            raise RuntimeError("Editor is not running in its own clean main thread")
        deadline = time.monotonic() + 15
        while not plugin.path.with_suffix(".close").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("Test did not close window")
            time.sleep(0.025)

    effect = SimpleNamespace(
        is_effect=True,
        manufacturer_name="Test developer",
        version="1.2",
        name="Test",
        descriptive_name="Stereo plate",
        category="Fx|Reverb|Stereo|reverb",
        show_editor=show_editor,
    )
    os.environ["DAW_API_TOKEN"] = "must be removed"
    with patch("pedalboard.VST3Plugin", return_value=effect):
        _show(pipe, plugin, stamp, member)


def native_window(pipe, plugin, stamp, member):
    # Exercise the real window on the Windows sample host, with no manual close.
    from pedalboard import VST3Plugin

    class AutoClose:
        def __init__(self, *args, **kwargs):
            self.instance = VST3Plugin(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.instance, name)

        def show_editor(self):
            close = threading.Event()
            timer = threading.Timer(0.75, close.set)
            timer.start()
            try:
                self.instance.show_editor(close)
            finally:
                timer.cancel()

    with patch("pedalboard.VST3Plugin", AutoClose):
        _show(pipe, plugin, stamp, member)


def exit_before_ready(*args):
    # Simulate a native library exiting without replying.
    return


class EditorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.file = self.folder / "Test.vst3"
        self.file.touch()
        self.other = self.folder / "Other.vst3"
        self.other.touch()
        self.cfg = self.folder / "instruments.yaml"
        self.library = Whitelist(self.cfg)
        self.enterContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[self.folder])
        )
        self.token = secrets.token_urlsafe(24)
        origin = "http://127.0.0.1:8766"
        self.client = self.enterContext(
            TestClient(
                create_admin(self.token, 8766, self.library),
                base_url=origin,
                client=("127.0.0.1", 12123),
                headers={"authorization": "Bearer " + self.token, "origin": origin},
            )
        )
        self.other_id, self.key = [
            row["id"] for row in self.client.post("/api/scan", json={}).json()["plugins"]
        ]

    def wait_for(self, status):
        deadline = time.monotonic() + 20
        while True:
            state = self.library.progress()["editors"][self.key]
            if state["status"] == status:
                return state
            if state["status"] == "failed" or time.monotonic() > deadline:
                self.fail(state)
            time.sleep(0.025)

    def test_only_scanned_current_files_on_local_authenticated_route(self):
        with patch("daw.plugins.whitelist.Editor") as start:
            for payload, status in [
                ({"id": "x" * 24}, 409),
                ({"id": self.key, "path": str(self.file)}, 422),
                ({"id": self.key, "member": "Test"}, 422),
                ({"id": self.key, "member": 0}, 422),
                ({"id": self.key, "member": -1}, 422),
            ]:
                response = self.client.post("/api/editor", json=payload)
                self.assertEqual(response.status_code, status)
            for headers, status in [
                ({"Authorization": "Bearer other"}, 401),
                ({"Origin": "http://example.com"}, 403),
            ]:
                response = self.client.post("/api/editor", json={"id": self.key}, headers=headers)
                self.assertEqual(response.status_code, status)
            self.file.write_bytes(b"replacement")
            self.other.unlink()
            for key in [self.key, self.other_id]:
                response = self.client.post("/api/editor", json={"id": key})
                self.assertEqual(response.status_code, 409)
            start.assert_not_called()
        self.assertFalse(self.cfg.exists())

    def test_isolated_effect_editor_and_metadata_do_not_grant_access(self):
        self.enterContext(patch("daw.plugins.editor._show", simulated_window))
        close = self.file.with_suffix(".close")
        self.addCleanup(close.touch)
        payload = {"id": self.key}
        with patch("daw.plugins.whitelist.check_instrument") as check:
            response = self.client.post("/api/editor", json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["work"]["total"], 0)
            editor = self.wait_for("open")
            self.assertEqual(editor["metadata"]["vendor"], "Test developer")
            self.assertEqual(editor["metadata"]["categories"], ("Reverb", "Stereo"))
            self.assertEqual(editor["metadata"]["description"], "Stereo plate")
            self.assertEqual(self.client.post("/api/editor", json=payload).status_code, 409)
            add = {"id": self.key, "allow": True, "alias": "test"}
            self.assertEqual(self.client.post("/api/whitelist", json=add).status_code, 409)
            self.assertEqual(self.client.post("/api/scan", json={}).status_code, 200)
            self.assertFalse(self.cfg.exists())
            close.touch()
            self.wait_for("closed")
            self.assertEqual(self.client.post("/api/whitelist", json=add).status_code, 422)
            check.assert_not_called()
        self.assertFalse(self.cfg.exists())
        self.file.write_bytes(b"new")
        self.assertFalse(self.library.scan(False)["editors"])

    def test_native_exit_releases_only_its_own_editor(self):
        with self.assertLogs(level="ERROR"), patch("daw.plugins.editor._show", exit_before_ready):
            self.library.open_editor(self.key)
            self.assertIn("Could not load", self.wait_for("failed")["error"])
        self.assertFalse(self.cfg.exists())
        with patch("daw.plugins.whitelist.check_instrument"):
            self.library.change(self.key, True, "test")

    def test_bundled_plugin_names_and_effect_selection(self):
        plugin, stamp = self.library.entries[self.key]
        receive, send = multiprocessing.Pipe(duplex=False)
        with receive, patch("pedalboard.VST3Plugin", side_effect=ValueError()) as vst:
            vst.get_plugin_names_for_file.return_value = ["Plate", "Hall"]
            _show(send, plugin, stamp, None)
            choices = json.loads(receive.recv_bytes())["choices"]
        self.assertEqual(choices, ["Plate", "Hall"])
        self.library._editors[stamp] = SimpleNamespace(state={"choices": choices}, busy=False)
        with patch("daw.plugins.whitelist.Editor") as start:
            start.return_value.state = {"status": "opening"}
            self.library.open_editor(self.key, 1)
            start.assert_called_once_with(plugin, stamp, choices, "Hall")
        receive, send = multiprocessing.Pipe(duplex=False)
        with receive, patch("pedalboard.VST3Plugin") as vst:
            _show(send, plugin, stamp, "Hall")
            vst.assert_called_once_with(str(self.file), plugin_name="Hall")
            vst.return_value.show_editor.assert_called_once_with()
            vst.return_value.load_preset.assert_not_called()

    def test_editor_rechecks_the_file_inside_the_child(self):
        plugin = Plugin(self.file, "Test", None)
        stamp = plugin.fingerprint()
        self.file.write_bytes(b"replacement")
        receive, send = multiprocessing.Pipe(duplex=False)
        with receive, patch("pedalboard.VST3Plugin") as vst, self.assertRaises(ValueError):
            _show(send, plugin, stamp, None)
        vst.assert_not_called()

    def test_clean_fields_do_not_bring_in_host_settings(self):
        data = clean_metadata(
            {
                "name": "Test",
                "description": "Test",
                "categories": ["Instrument", "Synth|Sampler"],
                "vendor": "x" * 257,
                "path": "other",
                "allowed": True,
                "version": "A\nB",
            }
        )
        self.assertNotIn("allowed", data)
        self.assertNotIn("path", data)
        self.assertEqual(data["categories"], ("Synth", "Sampler"))
        self.assertFalse(data["description"] or data["vendor"] or data["version"])


class NativeEditorTest(unittest.TestCase):
    def open_sample(self, plugin):
        with patch("daw.plugins.editor._show", native_window):
            editor = Editor(plugin, plugin.fingerprint(), [], None)
            deadline = time.monotonic() + 25
            while editor.busy and time.monotonic() < deadline:
                time.sleep(0.025)
            self.assertFalse(editor.busy)
            return editor.state

    @unittest.skipUnless(
        os.name == "nt" and os.environ.get("MDA_VST3"), "Requires the Windows VST3 instrument"
    )
    def test_sample_without_an_editor_lists_controls(self):
        path = Path(os.environ["MDA_VST3"]).resolve(strict=True)
        state = self.open_sample(Plugin(path, "mda Piano", "mda Piano"))
        self.assertEqual(state["status"], "parameters", state)
        self.assertIn("envelope decay", dict(state["parameters"]))
        self.assertEqual(state["metadata"]["kind"], "instrument")
        self.assertTrue(state["metadata"]["vendor"])

    @unittest.skipUnless(
        os.name == "nt" and os.environ.get("AGAIN_VST3"), "Requires the Windows VST3 effect"
    )
    def test_sample_editor_loads_and_closes(self):
        path = Path(os.environ["AGAIN_VST3"]).resolve(strict=True)
        state = self.open_sample(Plugin(path, "AGain Simple", None))
        self.assertEqual(state["status"], "closed", state)
        self.assertEqual(state["metadata"]["kind"], "effect")
        self.assertTrue(state["metadata"]["vendor"])
