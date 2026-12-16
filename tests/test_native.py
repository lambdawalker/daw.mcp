"""Set MDA_VST3 to Steinberg's built mda-vst3 bundle for the native smoke test."""

import base64
import io
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
import wave
from http.client import HTTPConnection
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


class LauncherTest(unittest.TestCase):
    def test_launcher_prints_generated_token_once(self):
        self.launch(None)

    def test_launcher_handles_empty_token(self):
        self.launch("")

    def test_launcher_preserves_configured_token_privately(self):
        self.launch(secrets.token_urlsafe(32))

    def test_launcher_rejects_invalid_token_without_replacing_it(self):
        with patch.dict(os.environ, DAW_API_TOKEN="too-short"), patch("builtins.print") as output:
            with (
                self.assertRaisesRegex(RuntimeError, "DAW_API_TOKEN"),
                TestClient(server.launcher_app()),
            ):
                self.fail("Invalid token was accepted")
            output.assert_not_called()

    def launch(self, configured: str | None):
        # Never start a test with the operator's config, patches or virtualenv.
        root = Path(__file__).resolve().parents[1]
        project = Path(self.enterContext(tempfile.TemporaryDirectory())) / "host with spaces"
        project.mkdir()
        script = "run-server.bat" if os.name == "nt" else "run-server.sh"
        for name in (script, ".python-version", "pyproject.toml", "uv.lock", "README.md"):
            shutil.copy(root / name, project)
        for source in root.glob("*.py"):
            shutil.copy(source, project)
        instruments = {}
        if sample := os.environ.get("MDA_VST3"):
            vst = str(Path(sample).resolve(strict=True))
            instruments["piano"] = {"vst3": vst, "plugin_name": "mda Piano"}
        config = json.dumps({"instruments": instruments})
        (project / "config.yaml").write_text(config, encoding="utf-8")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        token = configured or None
        env = os.environ.copy()
        if configured is None:
            env.pop("DAW_API_TOKEN", None)
        else:
            env["DAW_API_TOKEN"] = configured
        env.pop("UV_PROJECT_ENVIRONMENT", None)
        env.pop("VIRTUAL_ENV", None)
        command = [str(project / script), "--port", str(port), "--limit-max-requests", "1"]
        if os.name == "nt":
            command = [os.environ["COMSPEC"], "/d", "/c", "call", *command]
        # Keep the temporary credential out of the test runner's console.
        output = project.parent / "launcher.log"
        with output.open("wb") as log:
            process = subprocess.Popen(
                command, cwd=project.parent, env=env, stdout=log, start_new_session=os.name != "nt"
            )
        try:
            deadline = time.monotonic() + 45
            while process.poll() is None and time.monotonic() < deadline:
                if token is None:
                    match = re.search(
                        rb"(?m)^DAW_API_TOKEN=([A-Za-z0-9_-]{43})\r?$", output.read_bytes()
                    )
                    if not match:
                        time.sleep(0.1)
                        continue
                    token = match[1].decode("ascii")
                client = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    client.request("GET", "/health", headers={"Authorization": f"Bearer {token}"})
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.load(response)["loaded_instruments"], list(instruments))
                    break
                except ConnectionRefusedError:
                    time.sleep(0.1)
                finally:
                    client.close()
            else:
                self.fail(f"Launcher failed to start (exit code {process.poll()})")
            self.assertEqual(process.wait(timeout=15), 0)
            self.assertEqual(output.read_bytes().count(token.encode()), 0 if configured else 1)
            self.assertEqual((project / "config.yaml").read_text(encoding="utf-8"), config)
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
