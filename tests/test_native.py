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
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from daw.api import server
from daw.config.models import Settings
from daw.host.network import listener_url, private_adapters, private_address, public_url
from daw.host.windows_network import Adapter, active_adapters
from daw.plugins.instruments import open_instrument
from daw.plugins.models import Instrument
from daw.render.pool import RenderPool
from daw.render.requests import RenderOptions
from daw.render.worker import RenderWorker, WorkerUnavailable
from tests.fixtures import ensemble, melody, smf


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
        self.assertEqual(client.get("/health").json()["loaded_instruments"], [])
        self.assertEqual(client.get("/health").json()["available_instruments"], ["piano", "synth"])
        self.assertEqual(client.get("/instruments").json()["piano"]["status"], "idle")
        self.assertEqual(
            client.post("/instruments/load", json={"aliases": ["piano"]}).status_code, 200
        )
        self.assertEqual(client.get("/health").json()["loaded_instruments"], ["piano"])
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
        self.assertEqual(client.get("/health").json()["loaded_instruments"], ["piano", "synth"])
        saved = result.json()
        with wave.open(io.BytesIO((temp / "renders" / saved["filename"]).read_bytes())) as audio:
            self.assertEqual(audio.getnframes(), 88200)
            self.assertEqual(audio.getnframes(), saved["metrics"]["frames"])
            self.assertEqual(audio.getnchannels(), 2)
        self.assertFalse(saved["metrics"]["silent"])

    def test_parallel_first_render_uses_distinct_warm_processes(self):
        vst = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        cfg = Settings(
            parallel_loads=2,
            instruments={
                "piano": {"vst3": vst, "plugin_name": "mda Piano"},
                "synth": {"vst3": vst, "plugin_name": "mda DX10"},
                "unused": {"vst3": vst, "plugin_name": "mda Piano"},
            },
        )
        pool = RenderPool(cfg, lambda *_: None)
        self.addCleanup(pool.close)
        self.assertFalse(pool._owners)
        opts = RenderOptions(channels={"0": "piano", "1": "synth"})
        audio, metrics = pool.render(ensemble(), opts)
        self.assertEqual(audio[:4], b"RIFF")
        self.assertFalse(metrics["silent"])
        self.assertEqual(pool.catalog["unused"]["status"], "idle")
        owners = pool._owners.copy()
        self.assertEqual(len(set(owners.values())), 2)
        pool.render(ensemble(), opts)
        self.assertEqual(pool._owners, owners)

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
    def test_listener_url(self):
        self.assertEqual(
            listener_url("midi-host.internal", 8770, True), "https://midi-host.internal:8770"
        )
        with patch(
            "daw.host.network.private_address", side_effect=["192.168.2.5", "fd00::5", None]
        ):
            self.assertEqual(listener_url("0.0.0.0", 8765, False), "http://192.168.2.5:8765")
            self.assertEqual(listener_url("::", 8765, False), "http://[fd00::5]:8765")
            self.assertEqual(listener_url("0.0.0.0", 8765, False), "")
        for host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"):
            self.assertEqual(listener_url(host, 8765, False), "")
        self.assertEqual(listener_url("2001:db8::1", 8765, True), "https://[2001:db8::1]:8765")

    def test_private_address_ignores_non_lan_and_unbound_addresses(self):
        choices = ["127.0.0.1", "0.0.0.0", "203.0.113.1", "169.254.1.2", "10.0.0.3", "192.168.1.8"]
        with (
            patch("daw.host.network._windows_lan", return_value=[]),
            patch("daw.host.network._candidates", return_value=choices),
            patch("socket.socket") as sock,
        ):
            probe = sock.return_value.__enter__.return_value
            probe.bind.side_effect = [OSError(), None]
            self.assertEqual(private_address(), "192.168.1.8")
            self.assertEqual(probe.bind.call_count, 2)

    def test_physical_lan_beats_vpn_and_virtual_switch(self):
        vpn = Adapter("10.2.0.2", "VPN", physical=False, lan=False, gateway=True, metric=1)
        switch = Adapter("172.22.0.1", "Virtual", physical=False, lan=True, gateway=False, metric=2)
        wifi = Adapter("192.168.1.23", "Wi-Fi", physical=True, lan=True, gateway=True, metric=50)
        wired = Adapter("10.1.0.5", "Ethernet", physical=True, lan=True, gateway=True, metric=25)
        with (
            patch("daw.host.network._windows_lan", return_value=[vpn, switch, wifi]) as windows,
            patch("daw.host.network._available", return_value=True) as available,
            patch("daw.host.network._candidates") as fallback,
        ):
            self.assertEqual(private_adapters()[0], wifi)
            windows.return_value.append(wired)
            self.assertEqual(private_address(), wired.ip)
            available.side_effect = lambda ip, family: ip != wired.ip
            self.assertEqual(private_address(), wifi.ip)
            windows.return_value = [vpn]
            self.assertEqual(private_address(), vpn.ip)
            fallback.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows IP Helper integration")
    def test_windows_discovers_bound_adapter_and_name(self):
        adapters = active_adapters()
        selected = private_address()
        if not selected:
            self.skipTest("No private IPv4 adapter on this runner")
        self.assertTrue(any(a.ip == selected and a.name for a in adapters))

    def test_public_url_validation(self):
        import click

        self.assertEqual(public_url("https://host.test:9443/vst/"), "https://host.test:9443/vst")
        for value in (
            "http://127.1",
            "http://localhost.",
            "http://[::1]",
            "http://0.0.0.0",
            "http://[::]",
            "http://[::ffff:127.0.0.1]",
            "http://foo.localhost",
            "file:///data",
            "https://host.test/ai",
            "https://u:p@host.test",
            "http://host.test/?key=value",
            "https://host.test/#token=value",
        ):
            with self.subTest(value=value), self.assertRaises(click.BadParameter):
                public_url(value)

    def test_launcher_prints_generated_token_once(self):
        self.launch(None)

    def test_default_launcher_connects_via_private_adapter(self):
        lan = private_address()
        if not lan:
            self.skipTest("No private IPv4 adapter on this runner")
        self.launch(None, lan)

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

    def launch(self, configured: str | None, lan: str | None = None):
        # Never start a test with the operator's config, patches or virtualenv.
        root = Path(__file__).resolve().parents[1]
        project = Path(self.enterContext(tempfile.TemporaryDirectory())) / "host with spaces"
        project.mkdir()
        script = "run-server.bat" if os.name == "nt" else "run-server.sh"
        for name in (script, ".python-version", "pyproject.toml", "uv.lock", "README.md"):
            shutil.copy(root / name, project)
        shutil.copytree(root / "admin_ui", project / "admin_ui")
        shutil.copytree(root / "daw", project / "daw", ignore=shutil.ignore_patterns("__pycache__"))
        instruments = {}
        if sample := os.environ.get("MDA_VST3"):
            vst = str(Path(sample).resolve(strict=True))
            instruments["piano"] = {"vst3": vst, "plugin_name": "mda Piano"}
        config = json.dumps({"instruments": instruments})
        legacy = configured == ""
        initial = "config.yaml" if legacy else "instruments.yaml"
        (project / initial).write_text(config, encoding="utf-8")

        # The gateway cases forward to a fixed local port. Test LAN discovery with --port 0.
        port = 0
        if not lan:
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
        env.pop("DAW_PUBLIC_URL", None)
        env.pop("DAW_HOST", None)
        requests = 7 if instruments else 6
        command = [
            str(project / script),
            "--port",
            str(port),
            "--admin-port",
            "0",
            "--no-browser",
            "--limit-max-requests",
            str(requests),
        ]
        gateway = "https://audio.example.test:9443/midi"
        if not lan:
            env["DAW_HOST"] = "127.0.0.1"
            env["DAW_PUBLIC_URL"] = gateway
            if configured:
                env["DAW_HOST"] = "192.0.2.10"
                env["DAW_PUBLIC_URL"] = "https://superseded.example.test"
                command.extend(["--host", "127.0.0.1", "--public-url", gateway + "/"])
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
                stdout = output.read_bytes()
                url = re.search(rb"(?m)^https?://\S+/ai#token=[A-Za-z0-9_-]{43}\r?$", stdout)
                if url:
                    break
                time.sleep(0.1)
            else:
                self.fail(f"No AI invitation from launcher (exit code {process.poll()})")

            self.assertTrue(b"trusted AI" in stdout)
            link = urlsplit(url[0].decode().strip())
            self.assertGreater(link.port, 0)
            base = f"http://{lan}:{link.port}" if lan else gateway
            self.assertTrue(link.geturl().startswith(base + "/ai#token="))
            self.assertIn(f"(no token needed)  {base}/ai".encode(), stdout)
            port = port or link.port
            if token is None:
                match = re.search(rb"(?m)^DAW_API_TOKEN=([A-Za-z0-9_-]{43})\r?$", stdout)
                self.assertIsNotNone(match)
                token = match[1].decode("ascii")
            invite = link.fragment.removeprefix("token=")
            private = urlsplit(
                next(line for line in stdout.decode().splitlines() if "/#" in line).split()[-1]
            )
            self.assertEqual(private.hostname, "127.0.0.1")
            if not lan:
                self.assertNotEqual(private.port, port)
            admin = HTTPConnection(private.hostname, private.port, timeout=10)
            try:
                for key, code in [(token, 401), (invite, 401), (private.fragment, 200)]:
                    admin.request("GET", "/api/server", headers={"Authorization": f"Bearer {key}"})
                    response = admin.getresponse()
                    self.assertEqual(response.status, code)
                    data = json.load(response)
                self.assertEqual(data["phase"], "ready" if instruments else "empty")
                self.assertEqual(data["address"], base)
                if lan and os.name == "nt":
                    self.assertTrue(data["adapter"])
                self.assertEqual([item["alias"] for item in data["items"]], list(instruments))
            finally:
                admin.close()
            client = HTTPConnection(lan or "127.0.0.1", port, timeout=10)
            try:
                client.request("GET", "/ai")
                prompt = client.getresponse()
                self.assertEqual(prompt.status, 200)
                instructions = prompt.read()
                self.assertIn(b"POST /session", instructions)
                self.assertIn(b"POST /studio/projects/{id}/stream", instructions)
                self.assertIn(b"WebSocket /studio/projects/{id}/listen", instructions)
                self.assertIn(b"POST /studio/projects/{id}/analyze", instructions)
                client.request("POST", "/session", headers={"Authorization": f"Bearer {invite}"})
                response = client.getresponse()
                self.assertEqual(response.status, 201)
                session = json.load(response)["access_token"]
                with closing(
                    HTTPConnection(private.hostname, private.port, timeout=10)
                ) as dashboard:
                    dashboard.request(
                        "POST",
                        "/api/server/invite",
                        headers={"Authorization": f"Bearer {private.fragment}"},
                    )
                    response = dashboard.getresponse()
                    self.assertEqual(response.status, 200)
                    replacement = json.load(response)["url"]
                self.assertTrue(replacement.startswith(base + "/ai#token="))
                client.request("GET", "/ai")
                self.assertEqual(client.getresponse().read(), instructions)
                key = replacement.split("#token=")[1]
                self.assertNotEqual(invite, key)
                client.request("POST", "/session", headers={"Authorization": f"Bearer {key}"})
                response = client.getresponse()
                self.assertEqual(response.status, 201)
                response.read()
                for key in (token, session):
                    client.request("GET", "/health", headers={"Authorization": f"Bearer {key}"})
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    health = json.load(response)
                    self.assertEqual(health["loaded_instruments"], [])
                    self.assertEqual(health["available_instruments"], list(instruments))
                headers = {"Authorization": f"Bearer {session}"}
                client.request("GET", "/instruments", headers=headers)
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(list(json.load(response)), list(instruments))
                if instruments:
                    headers["Content-Type"] = "application/json"
                    body = {
                        "midi_base64": base64.b64encode(smf(melody())).decode(),
                        "instrument_id": "piano",
                    }
                    client.request("POST", "/render", body=json.dumps(body), headers=headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read()[:4], b"RIFF")
            finally:
                client.close()
            self.assertEqual(process.wait(timeout=15), 0)
            stdout = output.read_bytes()
            self.assertEqual(stdout.count(token.encode()), 0 if configured else 1)
            self.assertEqual(stdout.count(invite.encode()), 1)
            self.assertFalse(session.encode() in stdout)
            preserved = "config.yaml.bak" if legacy else "instruments.yaml"
            self.assertEqual((project / preserved).read_text(encoding="utf-8"), config)
            if legacy:
                self.assertTrue((project / "instruments.yaml").exists())
                self.assertNotIn(
                    "instruments", (project / "config.yaml").read_text(encoding="utf-8")
                )
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
