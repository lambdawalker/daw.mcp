"""Set MDA_VST3 to Steinberg's built mda-vst3 bundle for the native smoke test."""

import base64
import io
import json
import os
import secrets
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from instruments import open_instrument
from models import Instrument, RenderOptions, Settings
from tests.fixtures import ensemble, melody, smf
from worker import RenderWorker, WorkerUnavailable


@unittest.skipUnless(os.environ.get("MDA_VST3"), "Set MDA_VST3 for the native integration test")
class NativeTest(unittest.TestCase):
    def test_process_render_and_state_isolation(self):
        vst = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Capture a real DSP snapshot without requiring an interactive desktop.
        piano = open_instrument(
            Instrument(vst3=vst, plugin_name="mda Piano", defaults={"envelope_decay": 40.0})
        )
        piano([], duration=0.1, sample_rate=44100, reset=False)
        state = temp / "piano.vststate"
        state.write_bytes(piano.raw_state)
        del piano
        cfg = Settings(
            instruments={
                "piano": {
                    "vst3": vst,
                    "plugin_name": "mda Piano",
                    "state": str(state),
                    "fx": [{"type": "reverb"}],
                    "expose": ["envelope_decay"],
                },
                "synth": {"vst3": vst, "plugin_name": "mda DX10", "fx": [{"type": "compressor"}]},
            },
            master={"limiter_release_ms": 100.0},
        )
        token = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        self.enterContext(patch.object(server, "read_config", return_value=cfg))
        self.enterContext(patch.object(server, "AIRLOCK", temp / "renders"))
        client = self.enterContext(
            TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
        )
        self.assertEqual(client.get("/health").json()["loaded_instruments"], ["piano", "synth"])
        catalog = client.get("/instruments").json()["piano"]["parameters"]
        self.assertEqual(list(catalog), ["envelope_decay"])
        self.assertEqual(catalog["envelope_decay"]["value"], 40.0)

        payload = {
            "midi_base64": base64.b64encode(smf(melody())).decode(),
            "instrument_id": "piano",
        }
        invalid = {**payload, "parameters": {"piano": {"envelope_decay": 1000}}}
        self.assertEqual(client.post("/render", json=invalid).status_code, 422)
        reference = client.post("/render", json=payload)
        self.assertEqual(reference.status_code, 200)
        self.assertFalse(json.loads(reference.headers["X-Audio-Metrics"])["silent"])
        modified = {**payload, "parameters": {"piano": {"envelope_decay": 20}}}
        changed = client.post("/render", json=modified)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed.content, reference.content)
        self.assertEqual(client.post("/render", json=payload).content, reference.content)

        options = {"channels": {"0": "piano", "1": "synth"}, "response_mode": "json"}
        result = client.post(
            "/render", data={"config": json.dumps(options)}, files={"midi": ("a.mid", ensemble())}
        )
        self.assertEqual(result.status_code, 200)
        saved = result.json()
        with wave.open(io.BytesIO((temp / "renders" / saved["filename"]).read_bytes())) as audio:
            self.assertEqual(audio.getnframes(), 88200)
            self.assertEqual(audio.getnframes(), saved["metrics"]["frames"])
            self.assertEqual(audio.getnchannels(), 2)
        self.assertFalse(saved["metrics"]["silent"])

    def test_timeout_retires_render_process(self):
        vst = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        cfg = Settings(instruments={"piano": {"vst3": vst, "plugin_name": "mda Piano"}})
        worker = RenderWorker(cfg)
        self.addCleanup(worker.close)
        self.assertTrue(worker.catalog["piano"]["loaded"])
        job = smf(melody()), RenderOptions(instrument_id="piano")
        # Simulate the deadline at the pipe, independent of machine speed.
        with (
            patch.object(worker._pipe, "poll", return_value=False),
            self.assertRaises(TimeoutError),
        ):
            worker.render(*job)
        self.assertFalse(worker.alive)
        self.assertFalse(worker._process.is_alive())
        with self.assertRaises(WorkerUnavailable):
            worker.render(*job)
