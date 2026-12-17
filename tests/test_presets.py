"""Full plugin state is private, durable and distinct from public knobs."""

import ctypes as c
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from ctypes import wintypes as w
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from daw.api import server
from daw.api.admin import create_admin
from daw.config.files import read_config
from daw.config.store import SettingsStore
from daw.plugins.instruments import open_instrument
from daw.plugins.presets import capture
from daw.plugins.whitelist import Whitelist
from daw.plugins.window import position, show_editor
from daw.realtime.engine import Engine
from daw.studio.models import Song
from tests.fixtures import Synth
from tests.test_pool import TestWorker
from tests.test_studio import example

STATE = b"\x00Cuba \xff Conga Set\x00"
ALIAS = "cuba-congas"
MAP = [{"note": 62, "name": "Open tone"}, {"note": 64, "name": "Slap"}]


class Sampler(Synth):
    def __init__(self, *args, **kwargs):
        super().__init__()
        self.samples = b""

    @property
    def raw_state(self):
        return self.samples + super().raw_state

    @raw_state.setter
    def raw_state(self, raw):
        self.samples, value = raw[:-3], raw[-3:]
        Synth.raw_state.fset(self, value)

    def show_editor(self):
        assert threading.current_thread() is threading.main_thread()
        assert "DAW_API_TOKEN" not in os.environ
        if self.samples:
            assert self.samples == STATE
            if self.dynamics == 0.3:
                self.samples = b"track override"
            else:
                assert self.dynamics == 0.8
                self.samples = b"new state"
        else:
            assert self.dynamics == 0.2
            self.samples = STATE
        self.parameters["dynamics"].raw_value = 0.8


def sample_capture(*args):
    with patch("daw.plugins.instruments.VST3Plugin", Sampler):
        capture(*args)


def slow_capture(*args, gates):
    """Hold individual host operations while exercising the production progress pipe."""

    class SlowSampler(Sampler):
        def __init__(self, *args, **kwargs):
            assert gates["plugin"].wait(15)
            super().__init__(*args, **kwargs)

        @Sampler.raw_state.setter
        def raw_state(self, raw):
            assert gates["restoring"].wait(15)
            Sampler.raw_state.fset(self, raw)

    def editor(plugin, title, *, on_open):
        on_open()
        assert gates["open"].wait(15)
        plugin.show_editor()

    with (
        patch("daw.plugins.instruments.VST3Plugin", SlowSampler),
        patch("daw.plugins.presets.show_editor", editor),
    ):
        capture(*args)


def no_state(pipe, *_):
    pipe.send_bytes(b"open")
    pipe.send_bytes(b"")


def native_capture(*args):
    # CI has no human to choose a sound. Change a real VST control in place
    # of a mouse gesture and let the production capture read the complete state.
    def change(plugin, title, *, on_open):
        on_open()
        if args[1].state:
            assert abs(plugin.envelope_decay - 40.0) <= 1
        plugin.envelope_decay = 40.0
        plugin([], duration=0.1, sample_rate=44100, reset=False)

    with patch("daw.plugins.presets.show_editor", change):
        capture(*args)


def create_fixture(folder):
    (folder / "Kontakt.vst3").touch()
    path = folder / "instruments.yaml"
    path.write_text(
        "# keep me\ninstruments:\n  kontakt: {vst3: Kontakt.vst3, defaults: {dynamics: 0.2}}\n"
        "disabled_instruments:\n  old: {vst3: old.vst3}\n"
    )
    return path


class PresetTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.folder / "config.yaml"
        self.path = create_fixture(self.folder)
        self.library = Whitelist(self.path)
        self.owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=self.owner))
        self.enterContext(patch.object(server, "CONFIG_FILE", self.config))
        self.enterContext(patch.object(server, "read_config", lambda: read_config(self.config)))
        self.enterContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[self.folder])
        )
        self.enterContext(patch("daw.plugins.catalog.standard_folders", return_value=[self.folder]))
        self.enterContext(patch("daw.plugins.presets.capture", sample_capture))
        self.runtime = self.enterContext(ExitStack())
        self.ai = self.runtime.enter_context(TestClient(server.app))
        headers = {"Authorization": "Bearer " + self.owner}
        invite = self.ai.post("/ai/invite", headers=headers).json()["link"].split("#token=")[1]
        token = self.ai.post("/session", headers={"Authorization": "Bearer " + invite}).json()[
            "access_token"
        ]
        self.ai.headers["Authorization"] = "Bearer " + token
        local = secrets.token_urlsafe(32)
        self.admin = self.enterContext(
            TestClient(
                create_admin(
                    local, 8766, self.library, server.app.state, settings=SettingsStore(self.config)
                ),
                base_url="http://127.0.0.1:8766",
                client=("127.0.0.1", 1234),
                headers={"Authorization": "Bearer " + local},
            )
        )
        self.url = "/api/presets"

    def library_view(self):
        return self.admin.get(self.url).json()

    def post(self, action, status=200, **body):
        reply = self.admin.post(self.url + "/" + action, json=body)
        self.assertEqual(reply.status_code, status, reply.content[:230])
        return (
            reply.json() if reply.headers["content-type"] == "application/json" else reply.content
        )

    def draft(self, original=None, status="ready"):
        revision = self.library_view()["revision"]
        key = self.post("open", revision=revision, source="kontakt", original=original)["id"]
        self.wait_draft(key, status)
        return dict(
            source="kontakt",
            alias=original or ALIAS,
            original=original,
            revision=revision,
            draft=key,
            description="Cuba Conga Set",
            articulations=MAP,
        )

    def wait_draft(self, key, status="ready"):
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            draft = self.library_view()["draft"]
            self.assertEqual(draft["id"], key)
            if draft["status"] in ("ready", "failed"):
                self.assertEqual(draft["status"], status)
                return draft
            time.sleep(0.04)
        self.fail("Capture stalled")

    def test_reopen_uses_last_snapshot_and_keeps_it_on_failure(self):
        before = self.path.read_bytes()
        info = self.draft()
        key = info["draft"]
        self.assertEqual(self.ai.post(self.url + "/reopen", json={"draft": key}).status_code, 404)
        self.post("reopen", 422, draft=key, state="other")
        second = self.post("reopen", draft=key)
        self.assertNotEqual(second["id"], key)
        self.assertFalse(self.wait_draft(second["id"])["recovered"])
        self.post("discard", 409, draft=key)
        self.post("save", 409, **info)
        with patch("daw.plugins.presets.capture", no_state):
            third = self.post("reopen", draft=second["id"])
            self.assertTrue(self.wait_draft(third["id"])["recovered"])
        self.assertEqual(self.path.read_bytes(), before)
        self.post("save", **(info | {"draft": third["id"]}))
        path = Path(read_config(self.config).instruments[ALIAS].state)
        self.assertEqual(path.read_bytes(), b"new state0.8")

    def test_editor_progress_is_local_and_does_not_expose_state(self):
        url = self.url + "/draft"
        self.assertEqual(self.ai.get(url).status_code, 404)
        self.assertEqual(
            self.admin.get(url, headers={"Authorization": "Bearer invalid"}).status_code, 401
        )
        self.assertIsNone(self.admin.get(url).json())
        info = self.draft()
        view = self.admin.get(url).json()
        self.assertEqual(view["id"], info["draft"])
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["stage"], "capture")
        self.assertGreaterEqual(view["elapsed_seconds"], view["stage_seconds"])
        for private in ("vststate", str(self.folder), ".vst3", "Conga Set"):
            self.assertNotIn(private, json.dumps(view))
        self.post("discard", draft=info["draft"])
        self.assertIsNone(self.admin.get(url).json())

    def test_track_editor_uses_track_overrides_and_keeps_original(self):
        self.post("save", **self.draft())
        song = example("vst:" + ALIAS)
        song["song"]["tracks"][0]["parameters"] = {"dynamics": 0.3}
        doc = self.ai.post("/studio/projects", json=song).json()
        target = dict(project=doc["id"], track="lead", revision=doc["revision"])
        self.assertEqual(self.ai.post(self.url + "/track", json=target).status_code, 404)
        self.post("track", 409, **(target | {"revision": 2}))
        self.post("track", 404, **(target | {"track": "unknown"}))
        self.post("track", 422, **(target | {"track": "bass"}))
        self.post("track", 422, **target, vst3="other.vst3")
        view = self.post("track", **target)
        self.assertEqual(view["target"], {**target, "name": "Lead", "alias": ALIAS})
        self.wait_draft(view["id"])
        fields = dict(source="kontakt", revision=view["revision"], draft=view["id"])
        self.post("save", 409, **fields, alias=ALIAS, original=ALIAS)
        self.post("save", **fields, alias="instrument-copy")
        instruments = read_config(self.config).instruments
        self.assertEqual(
            Path(instruments["instrument-copy"].state).read_bytes(), b"track override0.8"
        )
        self.assertEqual(Path(instruments[ALIAS].state).read_bytes(), STATE + b"0.8")

    def test_capture_edit_delete_and_fail_closed(self):
        before = self.path.read_bytes()
        revision = self.library_view()["revision"]
        self.assertEqual(
            self.admin.get(self.url, headers={"Authorization": "Bearer " + self.owner}).status_code,
            401,
        )
        self.assertEqual(self.ai.get(self.url).status_code, 404)
        self.post("open", 409, source="old", revision=revision)
        self.post("open", 422, source="kontakt", vst3="other.vst3", revision=revision)
        info = self.draft()
        self.assertEqual(self.path.read_bytes(), before)
        for bad in ("kontakt", "old"):
            self.post("save", 409, **(info | {"alias": bad}))
        for fields in (
            {"state": "malicious"},
            {"alias": "../bad"},
            {"articulations": MAP * 2},
            {"articulations": [{"name": "X", "note": 128}]},
        ):
            self.post("save", 422, **(info | fields))
        with (
            patch("daw.render.pool.RenderWorker", TestWorker),
            patch("daw.plugins.instruments.VST3Plugin", Sampler),
        ):
            self.assertEqual(
                self.post("audition", draft=info["draft"], alias="kontakt", note=62)[:4], b"RIFF"
            )
        saved = self.post("save", **info)
        self.assertIn("# keep me", self.path.read_text())
        self.assertIsNone(saved["draft"])
        spec = read_config(self.config).instruments[ALIAS]
        self.assertEqual(spec.defaults, {})
        old = Path(spec.state)
        self.assertEqual(old.read_bytes(), STATE + b"0.8")
        info = self.draft(ALIAS)
        result = self.post("save", **info)
        new = Path(read_config(self.config).instruments[ALIAS].state)
        self.assertFalse(old.exists())
        self.assertEqual(new.read_bytes(), b"new state0.8")
        self.post("delete", 409, revision=saved["revision"], alias=ALIAS)
        changed = self.post(
            "save",
            original=ALIAS,
            alias="on",
            revision=result["revision"],
            source="kontakt",
            description="no",
            articulations=[{"note": 0, "name": "off"}],
        )
        self.assertEqual(changed["sounds"]["on"]["description"], "no")
        self.assertTrue(new.exists())
        self.assertNotIn(ALIAS, self.ai.get("/instruments").json())
        self.post("delete", revision=changed["revision"], alias="on")
        self.assertFalse(new.exists())
        self.assertEqual(list(read_config(self.config).instruments), ["kontakt"])

    def test_cancel_invalid_and_stale_capture(self):
        with patch("daw.plugins.presets.capture", no_state):
            failed = self.draft(status="failed")
            self.post("save", 409, **failed)
            self.post("discard", draft=failed["draft"])
        draft = self.draft()
        self.path.write_bytes(self.path.read_bytes() + b"# external edit\n")
        self.post("reopen", 409, draft=draft["draft"])
        self.post("save", 409, **draft)
        self.post("discard", draft=draft["draft"])
        self.assertFalse((self.folder / "patches").exists())

    def test_independent_instances_public_catalog_audition_and_restart(self):
        self.post("save", **self.draft())
        self.enterContext(patch("daw.render.pool.RenderWorker", TestWorker))
        created = []

        def sampler(*args, **kwargs):
            created.append(Sampler())
            return created[-1]

        self.enterContext(patch("daw.plugins.instruments.VST3Plugin", side_effect=sampler))
        public = self.ai.get("/instruments").json()
        self.assertEqual(public[ALIAS]["articulations"], MAP)
        self.assertEqual(public[ALIAS]["source"], "kontakt")
        self.assertFalse(public[ALIAS]["loaded"])
        self.assertEqual(public, self.ai.get("/studio/instruments").json()["instruments"])
        page = self.ai.get("/catalog?q=conga").json()
        self.assertEqual(page["plugins"][0]["alias"], ALIAS)
        for private in ("digest", "vststate", str(self.folder), ".vst3", "defaults"):
            self.assertNotIn(private, json.dumps([public, page]))
        self.assertFalse(created)
        for extra in (
            {"note": -1},
            {"alias": "old"},
            {"velocity": 0},
            {"channel": 16},
            {"raw_state": "hack"},
        ):
            self.assertEqual(
                self.ai.post(
                    "/instruments/audition", json={"alias": ALIAS, "note": 62, **extra}
                ).status_code,
                422,
            )
        reply = self.ai.post(
            "/instruments/audition", json={"alias": ALIAS, "note": 62, "channel": 3, "velocity": 80}
        )
        self.assertEqual(reply.content[:4], b"RIFF")
        self.assertEqual(created[-1].calls[-1][0][0][0], bytes([0x93, 62, 80]))
        self.assertEqual(created[-1].calls[-1][1], 0.8)
        song = example("vst:" + ALIAS)
        second = song["song"]["tracks"][1]
        second.update(instrument="vst:" + ALIAS, parameters={"dynamics": 0.3})
        doc = self.ai.post("/studio/projects", json=song).json()
        url = "/studio/projects/" + doc["id"]
        wav = self.ai.post(url + "/render", json={"revision": 1})
        self.assertEqual(wav.content[:4], b"RIFF")
        self.assertEqual([p.calls[-1][1] for p in created], [0.8, 0.3])
        # Rebuild the runtime snapshot and project from the two persisted stores.
        self.runtime.close()
        with TestClient(server.app, headers={"Authorization": "Bearer " + self.owner}) as restarted:
            project = restarted.get(url).json()
            settings = server.app.state.settings
            self.assertEqual(project["song"]["tracks"][0]["instrument"], "vst:" + ALIAS)
            engine = Engine(settings, 256)
            engine.update(Song.model_validate(project["song"]))
            a, b = (v.source.slot.plugin for v in engine.channels.values())
            self.assertIsNot(a, b)
            self.assertEqual((a.samples, b.samples), (STATE, STATE))
            self.assertEqual((a.dynamics, b.dynamics), (0.8, 0.3))
            Path(settings.instruments[ALIAS].state).write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                open_instrument(settings.instruments[ALIAS])

    def test_revoke_and_restore_source_and_deduplicate(self):
        self.post("save", **self.draft())
        self.post("save", **(self.draft() | {"alias": "other"}))
        state = Path(read_config(self.config).instruments[ALIAS].state)
        self.post("delete", alias="other", revision=self.library_view()["revision"])
        self.assertTrue(state.is_file())
        row = next(p for p in self.library.scan(False)["plugins"] if p["alias"] == "kontakt")
        result = self.library.change(row["id"], False, "kontakt")
        self.assertNotIn(ALIAS, self.ai.get("/instruments").json())
        self.assertFalse(self.library_view()["sounds"][ALIAS]["enabled"])
        row = next(p for p in result["plugins"] if p["alias"] == "kontakt")
        with patch("daw.plugins.whitelist.check_instrument", return_value={}):
            self.library.change(row["id"], True, "kontakt")
        self.assertIn(ALIAS, self.ai.get("/health").json()["available_instruments"])

    @unittest.skipUnless(os.getenv("MDA_VST3"), "Requires Steinberg sample instrument")
    def test_native_configured_piano(self):
        vst = Path(os.environ["MDA_VST3"]).resolve()
        self.path.write_text(
            f"instruments:\n  kontakt: {{vst3: '{vst}', plugin_name: mda Piano}}\n"
        )
        with patch("daw.plugins.presets.capture", native_capture):
            info = self.draft()
            again = self.post("reopen", draft=info["draft"])
            self.assertFalse(self.wait_draft(again["id"])["recovered"])
            self.post("save", **(info | {"draft": again["id"]}))
        restored = open_instrument(read_config(self.config).instruments[ALIAS])
        restored([], duration=0.1, sample_rate=44100, reset=False)
        self.assertAlmostEqual(restored.envelope_decay, 40.0, delta=1)
        reply = self.ai.post("/instruments/audition", json={"alias": ALIAS, "note": 62})
        self.assertEqual(reply.content[:4], b"RIFF")
        self.assertFalse(json.loads(reply.headers["X-Audio-Metrics"])["silent"])
        song = example("vst:" + ALIAS)
        song["song"]["tracks"][1]["instrument"] = "vst:" + ALIAS
        doc = self.ai.post("/studio/projects", json=song).json()
        wav = self.ai.post("/studio/projects/" + doc["id"] + "/render", json={"revision": 1})
        self.assertEqual(wav.content[:4], b"RIFF")


class WindowTests(unittest.TestCase):
    def test_position_negative_and_oversized_monitor(self):
        work = w.RECT(-1920, 0, 0, 1040)
        self.assertEqual(position(work, -300, -4, 700, 400), (-700, 0))
        self.assertEqual(position(work, -1700, 222, 2200, 1340), (-1920, 0))

    @unittest.skipUnless(os.name == "nt", "Windows title bar")
    def test_frame_preserves_client_area(self):
        user = c.windll.user32
        user.CreateWindowExW.restype = w.HWND
        h = user.CreateWindowExW(
            0, "STATIC", "test", 0x80000000, 5, 5, 620, 420, None, None, None, None
        )
        self.assertTrue(h)
        hwnd = w.HWND(h)
        try:

            class NativeEditor:
                def show_editor(self):
                    user.ShowWindow(hwnd, 4)
                    until = time.monotonic() + 3
                    msg = w.MSG()
                    while time.monotonic() < until:
                        if user.GetWindowLongW(hwnd, -16) & 0x00C00000:
                            return
                        if user.PeekMessageW(c.byref(msg), None, 0, 0, 1):
                            user.TranslateMessage(c.byref(msg))
                            user.DispatchMessageW(c.byref(msg))
                        else:
                            time.sleep(0.01)

            opened = []
            show_editor(NativeEditor(), "Sound", on_open=lambda: opened.append(True))
            self.assertEqual(opened, [True])
            self.assertEqual(user.GetWindowLongW(hwnd, -16) & 0x00C00000, 0x00C00000)
            rect = w.RECT()
            self.assertTrue(user.GetClientRect(hwnd, c.byref(rect)))
            self.assertEqual((rect.right, rect.bottom), (620, 420))
        finally:
            user.DestroyWindow(hwnd)
