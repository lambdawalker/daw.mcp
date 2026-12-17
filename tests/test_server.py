import base64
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
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import UUID

from fastapi.testclient import TestClient

from daw.api import server
from daw.render.engine import AudioEngine
from daw.render.worker import WorkerUnavailable
from tests.fixtures import Synth, ensemble, settings


class ApiTest(unittest.TestCase):
    def setUp(self):
        token = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        self.airlock = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "renders"
        self.enterContext(patch.object(server, "AIRLOCK", self.airlock))
        self.settings = settings(max_midi_bytes=512, bit_depth=16, max_saved_files=1)
        with patch("daw.render.engine.open_instrument", side_effect=[Synth(), Synth()]):
            engine = AudioEngine(self.settings)
        self.worker = Mock(
            alive=True, catalog=engine.catalog(), render=Mock(side_effect=engine.render)
        )
        self.enterContext(patch.object(server, "read_config", return_value=self.settings))
        self.enterContext(patch.object(server, "RenderPool", return_value=self.worker))
        self.client = self.enterContext(
            TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
        )
        self.data = ensemble()
        self.body = {"midi_base64": base64.b64encode(self.data).decode(), "instrument_id": "piano"}

    def invite(self):
        response = self.client.post("/ai/invite")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["cache-control"], "no-store")
        link = urlsplit(response.json()["link"])
        self.assertEqual((link.netloc, link.path, link.query), ("", "/ai", ""))
        self.assertTrue(link.fragment.startswith("token="))
        return {"Authorization": "Bearer " + link.fragment.removeprefix("token=")}

    def test_ai_prompt_is_public_and_previews_do_not_spend_invitation(self):
        invite = self.invite()
        owner = self.client.headers.pop("Authorization")
        for _ in range(2):
            prompt = self.client.get("/ai", headers={"Host": "untrusted.example"})
            self.assertEqual(prompt.status_code, 200)
            self.assertTrue(prompt.headers["content-type"].startswith("text/plain"))
            self.assertEqual(prompt.headers["referrer-policy"], "no-referrer")
            audio = prompt.text.split("GET /ai/client.zip", 1)[0]
            for route, method in (
                ("POST /studio/projects/{id}/analyze", "studio.analyze()"),
                ("POST /studio/projects/{id}/stream", "studio.blocks()"),
                ("WebSocket /studio/projects/{id}/listen", "studio.stream()"),
            ):
                self.assertIn(route, audio)
                self.assertIn(method, audio)
            self.assertIn("studio.listen()", audio)
            self.assertIn("longer than the WAV export limit", audio)
            for instruction in (
                "#token=",
                "GET /ai/client.zip",
                "POST /studio/projects/{id}/render",
                "standalone MIDI file",
                "POST /session",
                "Authorization: Bearer",
                "GET /health",
                "GET /instruments",
                "GET /catalog?status=disabled&kind=instrument",
                "Plugin library",
                "Never enable plugins",
                "POST /render",
                "midi_base64",
                "access_token",
            ):
                self.assertIn(instruction, prompt.text)
            for private in (
                owner.split()[1],
                invite["Authorization"].split()[1],
                "untrusted.example",
                "bass",
                "C:/",
            ):
                self.assertFalse(private in prompt.text)
        self.assertEqual(self.client.get("/health").status_code, 401)
        self.assertEqual(self.client.post("/ai/invite").status_code, 401)
        self.assertEqual(self.client.post("/session").status_code, 401)
        self.assertEqual(self.client.post("/session", headers=invite).status_code, 201)

    def test_invite_exchanges_once_for_a_render_session(self):
        invite = self.invite()
        for path in ("/health", "/instruments", "/catalog"):
            self.assertEqual(self.client.get(path, headers=invite).status_code, 401)
        self.assertEqual(self.client.post("/render", headers=invite).status_code, 401)
        self.assertEqual(self.client.post("/session").status_code, 401)
        result = self.client.post("/session", headers=invite)
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json()["token_type"], "Bearer")
        self.assertGreater(result.json()["expires_in"], 0)
        access = result.json()["access_token"]
        self.assertFalse(
            access in self.client.headers["Authorization"] or access in invite["Authorization"]
        )
        session = {"Authorization": "Bearer " + access}
        self.assertEqual(self.client.post("/session", headers=invite).status_code, 401)
        self.assertEqual(self.client.post("/session", headers=session).status_code, 401)
        self.assertEqual(self.client.post("/ai/invite", headers=session).status_code, 401)
        self.assertEqual(self.client.get("/health", headers=session).status_code, 200)
        self.assertTrue(self.client.get("/instruments", headers=session).json()["piano"]["loaded"])
        result = self.client.post("/render", json=self.body, headers=session)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content[:4], b"RIFF")
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_bad_invites_cannot_start_a_session_or_invalidate_the_real_link(self):
        invite = self.invite()
        token = invite["Authorization"].split()[1]
        self.assertEqual(self.client.post("/session?token=" + token).status_code, 401)
        for headers in (
            {"Authorization": "Bearer invalid"},
            {"Authorization": "Basic " + token},
            [("Authorization", invite["Authorization"])] * 2,
        ):
            result = self.client.post("/session", headers=headers)
            self.assertEqual(result.status_code, 401)
            self.assertFalse(token in result.text)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(
                pool.map(lambda _: self.client.post("/session", headers=invite), range(2))
            )
        self.assertEqual(sorted(r.status_code for r in attempts), [201, 401])

    def test_invite_rotation_and_expiration(self):
        with patch("daw.api.ai_session.monotonic", return_value=0) as clock:
            first = self.invite()
            second = self.invite()
            self.assertEqual(self.client.post("/session", headers=first).status_code, 401)
            clock.return_value = 15 * 60
            self.assertEqual(self.client.post("/session", headers=second).status_code, 401)
            result = self.client.post("/session", headers=self.invite()).json()
            session = {"Authorization": "Bearer " + result["access_token"]}
            self.invite()
            self.assertEqual(self.client.get("/health", headers=session).status_code, 200)
            clock.return_value += result["expires_in"]
            self.assertEqual(self.client.get("/health", headers=session).status_code, 401)
            self.assertEqual(self.client.get("/health").status_code, 200)

    def test_authentication_and_catalog(self):
        for path in ("/health", "/instruments", "/catalog", "/render"):
            response = self.client.request(
                "POST" if path == "/render" else "GET",
                path,
                headers={"Authorization": "Bearer invalid"},
            )
            self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get("/health").json()["loaded_instruments"], ["piano", "bass"])
        response = self.client.get("/instruments")
        self.assertEqual(response.json()["piano"]["parameters"]["dynamics"]["maximum"], 1)
        self.assertNotIn("vst3", response.text)
        self.worker.alive = False
        self.assertEqual(self.client.get("/health").json()["status"], "unavailable")
        self.assertFalse(self.client.get("/instruments").json()["bass"]["loaded"])

    def test_multipart_stream_and_header(self):
        response = self.client.post(
            "/render",
            files={"midi": ("../../chosen.wav", self.data, "audio/midi")},
            data={
                "config": json.dumps({"tracks": {"1": "piano", "2": "bass"}, "tail_seconds": 0.5})
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "audio/wav")
        metrics = json.loads(response.headers["x-audio-metrics"])
        self.assertEqual(metrics["duration_seconds"], 1.5)
        self.assertFalse(self.airlock.exists())
        with wave.open(io.BytesIO(response.content)) as audio:
            self.assertEqual(audio.getsampwidth(), 2)
            self.assertEqual(audio.getnframes(), metrics["frames"])
            self.assertEqual(audio.getnchannels(), 2)

    def test_airlock_uuid_quotas_and_disabled_saves(self):
        body = {**self.body, "response_mode": "json"}
        response = self.client.post("/render", json=body)
        self.assertEqual(response.status_code, 200)
        name = response.json()["filename"]
        self.assertEqual(str(UUID(name[:-4])) + ".wav", name)
        self.assertEqual((self.airlock / name).read_bytes()[:4], b"RIFF")
        self.assertEqual(self.client.post("/render", json=body).status_code, 507)
        self.settings.max_saved_files = 10
        self.settings.max_saved_bytes = 1024
        self.assertEqual(self.client.post("/render", json=body).status_code, 507)
        self.settings.max_saved_bytes = 0
        self.assertEqual(self.client.post("/render", json=body).status_code, 403)
        self.assertEqual(len(list(self.airlock.iterdir())), 1)

    def test_host_paths_rejected(self):
        for name in ("filename", "output", "state", "preset", "vst3", "plugin_path"):
            response = self.client.post("/render", json={**self.body, name: "C:/private"})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private", response.text)
        self.assertEqual(self.client.post("/render?output=x", json=self.body).status_code, 400)
        self.worker.render.assert_not_called()

    def test_oversized_and_malformed_uploads(self):
        def upload(data):
            return self.client.post(
                "/render", files={"midi": ("a.mid", data)}, data={"config": "{}"}
            )

        self.assertEqual(upload(bytes(513)).status_code, 413)
        self.assertEqual(
            self.client.post(
                "/render", json={**self.body, "midi_base64": base64.b64encode(bytes(513)).decode()}
            ).status_code,
            413,
        )
        headers = {"content-type": "application/json"}
        huge = self.client.post(
            "/render", headers=headers, content=iter([b"a" * 40000, b"x" * 40000])
        )
        self.assertEqual(huge.status_code, 413)
        for data in (b"[]", b'{"a":1,"a":2}', b'{"midi_base64":"!!!"}', b'{"midi_base64":1}'):
            self.assertEqual(
                self.client.post("/render", headers=headers, content=data).status_code, 400
            )
        self.assertEqual(self.client.post("/render", content=b"data").status_code, 415)
        extra = self.client.post(
            "/render", files={"midi": ("a.mid", self.data)}, data={"config": "{}", "path": "x"}
        )
        self.assertEqual(extra.status_code, 400)
        self.worker.render.assert_not_called()
        self.assertEqual(
            self.client.post("/render", json={**self.body, "midi_base64": "eA=="}).status_code, 422
        )

    def test_no_concurrent_render_or_blocked_health(self):
        busy, release = threading.Event(), threading.Event()
        render = self.worker.render.side_effect

        def stalled(*args):
            busy.set()
            release.wait(timeout=5)
            return render(*args)

        self.worker.render.side_effect = stalled
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.client.post, "/render", json=self.body)
            try:
                self.assertTrue(busy.wait(timeout=3))
                self.assertEqual(self.client.get("/health").status_code, 200)
                self.assertEqual(self.client.post("/render", json=self.body).status_code, 429)
            finally:
                release.set()
            self.assertEqual(first.result().status_code, 200)
        self.worker.render.assert_called_once()

    def test_worker_errors_do_not_disclose_internal_information(self):
        for error, code in [(TimeoutError, 504), (WorkerUnavailable, 503)]:
            self.worker.render.side_effect = error("C:/private")
            response = self.client.post("/render", json=self.body)
            self.assertEqual(response.status_code, code)
            self.assertNotIn("private", response.text)
