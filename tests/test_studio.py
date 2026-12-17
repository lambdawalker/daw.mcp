"""Real API sessions, atomic project edits, sequencer, media, stems and native rendering."""

import io
import json
import os
import secrets
import tempfile
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import mido
import numpy as np
from fastapi.testclient import TestClient

from daw.api import server
from daw.api.admin import create_admin
from daw.config.models import Settings
from daw.plugins.whitelist import Whitelist
from daw.render.pool import RenderPool
from daw.studio.models import Bounce, Song
from daw.studio.sequence import export_midi, import_midi
from daw.studio.store import Studio
from tests.fixtures import Synth, ensemble
from tests.test_pool import TestWorker


def example(instrument="keys"):
    return {
        "song": {
            "name": "Tracks",
            "bpm": 120,
            "tracks": [
                {
                    "name": "Lead",
                    "id": "lead",
                    "instrument": instrument,
                    "clips": [
                        {
                            "id": "theme",
                            "length": 2,
                            "notes": [{"start": 0, "length": 1.5, "pitch": 65, "velocity": 105}],
                        }
                    ],
                },
                {
                    "name": "Bass",
                    "id": "bass",
                    "instrument": "bass",
                    "clips": [
                        {"start": 2, "length": 2, "notes": [{"start": 0, "pitch": 43, "length": 1}]}
                    ],
                },
            ],
        }
    }


def audio_file():
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(
            (np.sin(2 * np.pi * 330 * np.arange(8000) / 16000) * 12000).astype("<i2").tobytes()
        )
    return out.getvalue()


def audio_samples(response):
    with wave.open(io.BytesIO(response.content)) as f:
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, 2)


class StudioTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=self.owner))
        self.settings = Settings(
            instruments={"synth": {"vst3": "local.vst3"}}, sample_rate=16000, bit_depth=16
        )
        self.enterContext(patch.object(server, "CONFIG_FILE", root / "config.yaml"))
        self.enterContext(patch.object(server, "read_config", return_value=self.settings))
        self.enterContext(patch("daw.render.pool.RenderWorker", TestWorker))
        self.open_plugin = self.enterContext(
            patch("daw.render.engine.open_instrument", side_effect=lambda spec: Synth())
        )
        self.ai = self.enterContext(TestClient(server.app))
        self.assertEqual(self.ai.get("/studio/projects").status_code, 401)
        invite = (
            self.ai.post("/ai/invite", headers={"Authorization": "Bearer " + self.owner})
            .json()["link"]
            .split("#token=")[1]
        )
        session = self.ai.post("/session", headers={"Authorization": "Bearer " + invite}).json()[
            "access_token"
        ]
        self.ai.headers["Authorization"] = "Bearer " + session
        self.admin = secrets.token_urlsafe(32)
        self.local = self.enterContext(
            TestClient(
                create_admin(
                    self.admin, 8766, Whitelist(root / "instruments.yaml"), server.app.state
                ),
                base_url="http://127.0.0.1:8766",
                client=("127.0.0.1", 52005),
                headers={"authorization": "Bearer " + self.admin},
            )
        )
        self.base = "/studio/projects"

    def create(self, payload=None):
        response = self.ai.post(self.base, json=payload or example())
        self.assertEqual(response.status_code, 201, response.text[:200])
        self.url = self.base + "/" + response.json()["id"]
        return response.json()

    def edit(self, version, *ops, code=200):
        response = self.ai.post(
            self.url + "/edit", json={"revision": version, "operations": list(ops)}
        )
        self.assertEqual(response.status_code, code, response.text[:200])
        return response.json()

    def render(self, rev=1, code=200, **kwargs):
        response = self.ai.post(self.url + "/render", json={"revision": rev, **kwargs})
        self.assertEqual(response.status_code, code, response.content[:150])
        return response

    def test_limit_feedback_uses_the_requested_mix_and_range(self):
        self.settings.max_parts = 1
        self.settings.max_events = 2
        doc = self.create()
        result = self.render(code=422)
        expected = {
            "max_parts": {"configured": 1, "required": 2},
            "max_events": {"configured": 2, "required": 4},
        }
        self.assertEqual(result.json()["limits"], expected)
        self.assertIn("Maximum parts from 1 to at least 2", result.json()["detail"])
        self.assertIn("Maximum events from 2 to at least 4", result.json()["detail"])
        self.assertIn("Settings", result.json()["detail"])
        activity = server.app.state.monitor.snapshot()["activity"][0]
        self.assertEqual(activity["operation"], "/studio/render")
        self.assertEqual(activity["limits"], expected)
        self.assertNotIn(doc["id"], str(activity))
        self.assertNotIn(doc["name"], str(activity))
        self.render(track="lead")
        self.render(start=2, end=4)
        self.settings.max_events = 4
        self.assertEqual(
            self.render(code=422).json()["limits"], {"max_parts": expected["max_parts"]}
        )
        self.settings.max_parts = 2
        self.settings.max_events = 2
        local = self.local.post("/api" + self.url + "/render", json={"revision": 1})
        self.assertEqual(local.status_code, 422)
        self.assertEqual(local.json()["limits"], {"max_events": expected["max_events"]})
        self.edit(1, {"op": "set_track", "track": "bass", "values": {"mute": True}})
        self.render(2)

    def test_default_part_limit_counts_tracks_before_loading_a_vst(self):
        tracks = example("vst:synth")["song"]["tracks"]
        doc = self.create(
            {"song": {"tracks": [dict(tracks[0], id=f"voice{i}") for i in range(17)]}}
        )
        result = self.render(code=422)
        self.assertEqual(result.json()["limits"], {"max_parts": {"configured": 16, "required": 17}})
        self.open_plugin.assert_not_called()
        self.assertEqual(self.ai.get(self.url).json()["revision"], doc["revision"])

    def test_host_only_sharing_and_revocation(self):
        self.assertIn("GET /studio", self.ai.get("/ai").text)
        self.assertIn("append_notes", self.ai.get("/studio").text)
        self.assertIn("Song", self.ai.get("/studio/schema").json())
        self.assertEqual(
            self.local.get(
                "/api" + self.base, headers={"authorization": "Bearer " + self.owner}
            ).status_code,
            401,
        )
        doc = self.local.post("/api" + self.base, json=example()).json()
        self.assertFalse(doc["shared"])
        self.url = self.base + "/" + doc["id"]
        self.assertEqual(self.ai.get(self.base).json()["projects"], [])
        for tail in ["", "/summary", "/tracks/lead", "/midi"]:
            self.assertEqual(self.ai.get(self.url + tail).status_code, 404)
        self.render(code=404)
        self.edit(1, {"op": "remove_track", "track": "lead"}, code=404)

        def share(rev, shared):
            return self.local.post(
                "/api" + self.url + "/share", json={"revision": rev, "shared": shared}
            ).json()

        self.assertEqual(share(1, True)["revision"], 2)
        self.assertEqual(self.ai.get(self.url).json()["name"], "Tracks")
        self.assertEqual(self.ai.post(self.url + "/delete", json={"revision": 2}).status_code, 404)
        self.assertEqual(
            self.ai.post(self.url + "/share", json={"revision": 2, "shared": False}).status_code,
            404,
        )
        self.edit(2, {"op": "set_song", "values": {"bpm": 93}})
        self.assertEqual(self.local.get("/api" + self.url).json()["song"]["bpm"], 93)
        share(3, False)
        self.assertEqual(self.ai.get(self.url).status_code, 404)
        self.assertEqual(
            self.local.post("/api" + self.url + "/delete", json={"revision": 4}).status_code, 200
        )
        self.assertEqual(self.local.get("/api" + self.url).status_code, 404)

    def test_playback_requires_recent_host_opt_in_and_current_revision(self):
        self.create()
        path = self.url + "/transport"
        listen = "/api" + self.url + "/listen"
        data = {"revision": 1, "action": "play", "beat": 1}
        self.assertEqual(self.ai.get(path).json(), {"enabled": False})
        self.assertEqual(self.ai.post(path, json=data).status_code, 403)
        self.assertEqual(
            self.ai.post(self.url + "/listen", json={"enabled": True}).status_code, 404
        )
        self.assertIsNone(self.local.post(listen, json={"enabled": True}).json()["command"])
        self.assertEqual(self.ai.post(path, json={**data, "revision": 9}).status_code, 409)
        self.assertEqual(self.ai.post(path, json={**data, "action": "record"}).status_code, 422)
        self.assertEqual(self.ai.post(path, json=data).json(), {"queued": True})
        self.assertEqual(self.local.post(listen, json={"enabled": True}).json()["command"], data)
        self.assertIsNone(
            self.local.post(listen, json={"enabled": True, "beat": 2, "playing": True}).json()[
                "command"
            ]
        )
        self.assertEqual(self.ai.get(path).json(), {"enabled": True, "beat": 2, "playing": True})
        with patch("daw.studio.transport.monotonic", return_value=1e20):
            self.assertEqual(self.ai.post(path, json=data).status_code, 403)

    def test_incremental_edits_undo_redo_branch_restart_and_conflict(self):
        self.create({"song": {"name": "Session"}})
        doc = self.edit(
            1,
            {"op": "add_track", "values": {"id": "a", "instrument": "pad"}},
            {"op": "add_clip", "track": "a", "values": {"id": "b", "name": "Chorus", "start": 3}},
            {
                "op": "append_notes",
                "track": "a",
                "clip": "b",
                "values": {"notes": [{"pitch": 72, "length": 1, "start": 0}]},
            },
            {"op": "set_track", "track": "a", "values": {"pan": 0.4, "fx": {"delay": 0.2}}},
        )
        self.assertTrue(doc["shared"])
        self.assertEqual(doc["revision"], 2)
        self.assertEqual(doc["actor"], "AI")
        self.assertEqual(doc["end"], 7)
        self.assertEqual(
            self.ai.get(self.url + "/summary").json()["song"]["tracks"][0]["clips"][0][
                "note_count"
            ],
            1,
        )
        self.assertEqual(self.ai.get(self.url + "/tracks/a").json()["track"]["pan"], 0.4)
        self.edit(1, {"op": "remove_track", "track": "a"}, code=409)
        self.edit(
            2,
            {"op": "set_song", "values": {"bpm": 50}},
            {"op": "set_clip", "track": "a", "clip": "b", "values": {"start": -1}},
            code=422,
        )
        self.assertEqual(self.ai.get(self.url).json(), doc)
        back = self.local.post("/api" + self.url + "/undo", json={"revision": 2}).json()
        self.assertTrue(back["can_redo"])
        self.assertFalse(back["song"]["tracks"])
        restored = self.ai.post(self.url + "/redo", json={"revision": 3}).json()
        self.assertEqual(doc["song"], restored["song"])
        self.ai.post(self.url + "/undo", json={"revision": 4})
        changed = self.edit(5, {"op": "set_song", "values": {"name": "Another idea"}})
        self.assertFalse(changed["can_redo"])
        self.assertEqual(self.ai.post(self.url + "/redo", json={"revision": 6}).status_code, 409)
        reopened = Studio(server.app.state.studio.folder)
        self.assertEqual(reopened.get(False, doc["id"]), changed)

    def test_race_and_bounds(self):
        self.create()

        def commit(name):
            return self.ai.post(
                self.url + "/edit",
                json={"revision": 1, "operations": [{"op": "set_song", "values": {"name": name}}]},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(commit, ("One", "Two"))), [200, 409])
        for values in (
            {"instrument": "vst:missing"},
            {"instrument": "../sound.vst3"},
            {"state": "p.vststate"},
            {"id": "replacement"},
            {"gain_db": 90},
            {"automation": [{"beat": 2, "gain_db": 0}, {"beat": 1, "gain_db": 2}]},
        ):
            self.edit(2, {"op": "set_track", "track": "lead", "values": values}, code=422)
        self.edit(2, {"op": "add_track", "values": {"id": "lead"}}, code=422)
        self.edit(2, {"op": "set_song", "values": {"tracks": []}}, code=422)
        self.assertEqual(
            self.ai.post(
                self.url + "/edit",
                content=b'{"revision":2,"revision":2}',
                headers={"content-type": "application/json"},
            ).status_code,
            422,
        )
        self.assertEqual(
            self.ai.post(
                self.url + "/audio",
                content=b"bad",
                headers={"X-Revision": "2", "content-type": "audio/wav"},
            ).status_code,
            422,
        )
        self.assertEqual(self.ai.get(self.url).json()["revision"], 2)
        self.open_plugin.assert_not_called()

    def test_mix_ranges_stems_mute_solo_fx_and_automation(self):
        self.create()
        complete = self.render(tail_seconds=0)
        self.assertEqual(complete.headers["cache-control"], "no-store")
        self.assertEqual(len(audio_samples(complete)), 32000)
        self.assertEqual(
            set(json.loads(complete.headers["x-audio-metrics"])["track_peak_dbfs"]),
            {"lead", "bass"},
        )
        self.edit(
            1,
            {
                "op": "set_track",
                "track": "lead",
                "values": {
                    "solo": True,
                    "pan": -1,
                    "fx": {"high_db": 1.5, "compression": 0.2, "reverb": 0.2, "delay": 0.1},
                },
            },
        )
        lead = audio_samples(self.render(2, start=0.25, end=1.25, tail_seconds=0))
        self.assertEqual(len(lead), 8000)
        self.assertEqual(np.abs(lead[:, 1]).max(), 0)
        self.assertGreater(np.abs(lead[:, 0]).max(), 5)
        bass = self.render(2, track="bass", start=2, end=4, tail_seconds=0)
        self.assertFalse(json.loads(bass.headers["x-audio-metrics"])["silent"])
        self.edit(
            2,
            {
                "op": "set_track",
                "track": "lead",
                "values": {"automation": [{"beat": 0, "gain_db": -40}]},
            },
        )
        quiet = audio_samples(self.render(3, start=0.25, end=1.25, tail_seconds=0))
        self.assertLess(np.abs(quiet).max(), np.abs(lead).max() / 50)
        self.edit(3, {"op": "set_track", "track": "lead", "values": {"mute": True}})
        self.render(4, code=422)
        self.render(4, track="lead")
        self.render(4, track="lead", end=999, code=422)
        self.render(4, track="lead", tail_seconds=6, code=422)
        self.render(1, code=409)
        self.open_plugin.assert_not_called()

    def test_vst_on_demand_and_cross_api_admission(self):
        self.create(example("vst:synth"))
        self.open_plugin.assert_not_called()
        self.render(start=2, end=3)
        self.open_plugin.assert_not_called()
        self.assertFalse(json.loads(self.render(track="lead").headers["x-audio-metrics"])["silent"])
        self.open_plugin.assert_called_once()
        pool = server.app.state.worker
        started, release = threading.Event(), threading.Event()
        original = pool.render_project

        def slow(*args):
            started.set()
            release.wait(5)
            return original(*args)

        with (
            patch.object(pool, "render_project", side_effect=slow),
            ThreadPoolExecutor() as executor,
        ):
            future = executor.submit(self.render)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.ai.post("/render", json={}).status_code, 429)
                self.assertEqual(
                    self.local.post(
                        "/api" + self.url + "/render", json={"revision": 1}
                    ).status_code,
                    429,
                )
                self.edit(
                    1,
                    {
                        "op": "set_track",
                        "track": "lead",
                        "values": {"parameters": {"not_exposed": 0.7}},
                    },
                )
            finally:
                release.set()
            self.assertEqual(future.result().headers["x-project-revision"], "1")
        self.render(2, code=422)

    def test_audio_upload_alignment_waveform_and_isolation(self):
        self.create({"song": {"bpm": 120}})
        headers = {
            "Content-Type": "audio/wav",
            "X-Revision": "1",
            "X-Start-Beat": "1",
            "X-Clip-Name": "My%20take",
        }
        doc = self.local.post(
            "/api" + self.url + "/audio", content=audio_file(), headers=headers
        ).json()
        self.assertEqual(doc["song"]["tracks"][0]["name"], "My take")
        self.assertEqual(len(doc["assets"][0]["peaks"]), 512)
        self.assertEqual(doc["end"], 2)
        wav = audio_samples(self.render(2, tail_seconds=0))
        self.assertTrue((wav[:8000] == 0).all())
        self.assertGreater(np.abs(wav[8000:]).max(), 11000)
        self.assertEqual(
            self.ai.post(self.url + "/audio", content=audio_file(), headers=headers).status_code,
            409,
        )
        self.create({"song": {"name": "Separate"}})
        self.edit(
            1,
            {
                "op": "add_track",
                "values": {
                    "name": "Bad",
                    "instrument": "audio",
                    "clips": [{"audio_id": doc["assets"][0]["id"]}],
                },
            },
            code=422,
        )

    def test_midi_roundtrip_and_tempo_conversion(self):
        self.create({"song": {}})
        data = ensemble()
        response = self.ai.post(
            self.url + "/midi",
            content=data,
            headers={"Content-Type": "audio/midi", "X-Revision": "1"},
        )
        self.assertEqual(response.status_code, 200)
        doc = response.json()
        self.assertEqual(len(doc["song"]["tracks"]), 2)
        self.assertAlmostEqual(
            doc["end"] * 60 / doc["song"]["bpm"], mido.MidiFile(file=io.BytesIO(data)).length
        )
        out = self.ai.get(self.url + "/midi")
        self.assertTrue(out.content.startswith(b"MThd"))
        again = import_midi(Song(), out.content, 0, self.settings)
        self.assertEqual(again.tracks[0].clips[0].notes[0].pitch, 60)
        self.assertEqual(again.tracks[1].clips[0].events[0].type, "program")
        self.assertEqual(mido.MidiFile(file=io.BytesIO(export_midi(again))).type, 1)
        self.assertEqual(
            self.ai.post(
                self.url + "/midi",
                content=b"bad",
                headers={"Content-Type": "audio/midi", "X-Revision": "2"},
            ).status_code,
            422,
        )

    def test_example_song_and_midi_editing(self):
        doc = self.create({"template": "groove"})
        self.assertEqual(len(doc["song"]["tracks"]), 5)
        mix = self.render(end=4)
        self.assertFalse(json.loads(mix.headers["x-audio-metrics"])["silent"])
        self.open_plugin.assert_not_called()


@unittest.skipUnless(os.environ.get("MDA_VST3"), "Requires Steinberg sample instruments")
class NativeStudioTest(unittest.TestCase):
    def test_mixed_native_and_builtin_tracks(self):
        path = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        settings = Settings(instruments={"keys": {"vst3": path, "plugin_name": "mda Piano"}})
        pool = RenderPool(settings, lambda *_: None)
        self.addCleanup(pool.close)
        song = Song.model_validate(example("vst:keys")["song"])
        wav, report = pool.render_project(song, Bounce(revision=1), None)
        self.assertEqual(wav[:4], b"RIFF")
        self.assertGreater(report["track_peak_dbfs"]["lead"], -80)
        self.assertGreater(report["track_peak_dbfs"]["bass"], -80)
