"""Remote preview access, headless DSP and the actual downloadable Codex client."""

import hashlib
import importlib
import io
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
import wave
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import numpy as np
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from daw.api import server
from daw.client import Analyzer, Audio, Studio, StudioError, connect
from daw.config.models import Settings
from daw.realtime.preview import PACKET, Preview, Timeline
from daw.studio.models import Song
from tests.test_studio import audio_file, example


class PreviewFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=self.owner))
        self.cfg = Settings(sample_rate=16000, instruments={}, max_duration_seconds=1)
        self.enterContext(patch.object(server, "CONFIG_FILE", self.tmp / "config.yaml"))
        self.enterContext(patch.object(server, "read_config", return_value=self.cfg))

    def endpoint(self, doc):
        return "/studio/projects/" + doc["id"]


class PreviewApiTest(PreviewFixture):
    def setUp(self):
        super().setUp()
        self.api = self.enterContext(TestClient(server.app))
        self.state = server.app.state
        self.store = self.state.studio
        self.song = Song.model_validate(example()["song"])
        self.pid = self.store.create(False, self.song)["id"]
        self.base = "/studio/projects/" + self.pid
        self.invite = self.state.access.invite().split("=")[1]
        self.token = self.api.post("/session", headers=self.auth(self.invite)).json()[
            "access_token"
        ]
        self.api.headers.update(self.auth(self.token))

    @staticmethod
    def auth(key):
        return {"Authorization": "Bearer " + key}

    def post(self, op="stream", **data):
        return self.api.post(self.base + "/" + op, json={"revision": 1, **data})

    def socket(self):
        return self.api.websocket_connect(self.base + "/listen", headers=self.auth(self.token))

    def test_authentication_sharing_and_origin(self):
        other = self.endpoint(self.store.create(True, self.song))
        for path in ["stream", "analyze"]:
            self.assertEqual(
                self.api.post(other + "/" + path, json={"revision": 1}).status_code, 404
            )
            response = self.api.post(
                self.base + "/" + path, json={"revision": 1}, headers=self.auth(self.invite)
            )
            self.assertEqual(response.status_code, 401)
        for opts, suffix in [
            (self.auth("bad"), ""),
            (self.auth(self.invite), ""),
            (self.auth(self.token) | {"Origin": "http://localhost"}, ""),
            (self.auth(self.token), "?token=invalid"),
        ]:
            with (
                self.assertRaises(WebSocketDisconnect),
                self.api.websocket_connect(self.base + "/listen" + suffix, headers=opts),
            ):
                self.fail("Unauthorized WebSocket")
        with self.api.websocket_connect(other + "/listen", headers=self.auth(self.token)) as ws:
            ws.send_json({"revision": 1})
            self.assertEqual(ws.receive_json()["status"], 404)
        self.assertFalse(self.state.preview.locked())

    def test_invalid_requests_cannot_arm_a_device_or_cross_revisions(self):
        for bad in [
            dict(start=1, end=1),
            dict(end=4.01),
            dict(track="missing"),
            dict(tracks=["lead", "lead"]),
            dict(track="lead", tracks=["bass"]),
            dict(sample_rate=44100),
            dict(format="mp3"),
            dict(output="host", device=1),
            dict(speed="fast"),
            dict(loop=True),
            dict(revision=True),
            dict(start=-1),
        ]:
            with self.subTest(options=bad):
                self.assertEqual(self.post(**bad).status_code, 422)
        self.assertEqual(self.post(revision=2).status_code, 409)
        self.assertEqual(self.post("analyze", speed="realtime").status_code, 422)
        with self.socket() as ws:
            ws.send_json({"revision": 1, "device": 1})
            self.assertEqual(ws.receive_json()["status"], 422)
        self.assertFalse(self.state.preview.locked())

    def test_master_group_and_stem_frames_including_final_partial(self):
        self.store.change(False, self.pid, 1, "mute", lambda song: self.mute(song))
        response = self.post(revision=2, start=0.25, end=1.128)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["x-audio-frames"], "7024")
        self.assertEqual(response.headers["x-audio-start-frame"], "2000")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.content, bytes(7024 * 8))
        stem = self.post(revision=2, start=0.25, end=1.128, track="lead")
        self.assertEqual(len(stem.content), 7024 * 8)
        self.assertGreater(float(np.abs(np.frombuffer(stem.content, "<f4")).max()), 0.01)
        mix = self.post(revision=2, tracks=["lead", "bass"])
        self.assertEqual(len(mix.content), 32000 * 8)
        self.assertTrue(np.frombuffer(mix.content, "<f4")[16000 * 2 :].any())
        # A progressive preview may run longer than the host's one-second export cap.
        self.assertEqual(self.post("render", revision=2).status_code, 422)

    @staticmethod
    def mute(song):
        song.tracks[0].mute = True
        return song

    def test_preview_reports_counts_for_selected_tracks_before_loading(self):
        self.cfg.max_parts = 1
        self.cfg.max_events = 2
        expected = {
            "max_parts": {"configured": 1, "required": 2},
            "max_events": {"configured": 2, "required": 4},
        }
        with patch("daw.api.preview.Worker") as worker:
            for operation in ("stream", "analyze"):
                response = self.post(operation, end=0.5)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["limits"], expected)
            with self.socket() as ws:
                ws.send_json({"revision": 1})
                self.assertEqual(ws.receive_json()["limits"], expected)
                entry = self.state.monitor.snapshot()["activity"][0]
                self.assertEqual(entry["operation"], "/studio/listen")
                self.assertEqual(entry["limits"], expected)
            worker.assert_not_called()
        self.assertEqual(self.post("analyze", track="lead").status_code, 200)

    def test_imported_pcm_and_analysis_are_scoped_to_the_project(self):
        doc = self.api.post(
            self.base + "/audio",
            headers={"Content-Type": "audio/wav", "X-Revision": "1"},
            content=audio_file(),
        ).json()
        tid = doc["song"]["tracks"][-1]["id"]
        stats = self.post("analyze", revision=2, track=tid, end=1).json()
        self.assertAlmostEqual(stats["pitch_hz"], 330, delta=2)
        self.assertAlmostEqual(stats["stereo_correlation"], 1, places=4)
        self.assertEqual(stats["frames"], 8000)
        self.assertEqual(stats["revision"], 2)

    def test_live_revision_busy_and_revocation(self):
        with self.socket() as ws:
            ws.send_json({"revision": 1, "speed": "maximum", "loop": True, "end": 0.5})
            self.assertEqual(ws.receive_json()["type"], "ready")
            self.assertEqual(self.post().status_code, 429)
            self.assertEqual(self.api.get(self.base).status_code, 200)
            ws.send_json({"action": "next"})
            self.assertEqual(ws.receive_json()["frames"], 4000)
            first = ws.receive_bytes()
            self.assertTrue(np.frombuffer(first, "<f4").any())
            self.assertEqual(self.state.monitor.snapshot()["preview"]["mode"], "listen")
            self.store.change(False, self.pid, 1, "mute", self.mute)
            ws.send_json({"action": "next"})
            block = ws.receive_json()
            self.assertEqual((block["revision"], block["cycle"]), (2, 1))
            muted = np.frombuffer(ws.receive_bytes(), "<f4")
            self.assertFalse(muted[512:].any())
            self.store.change(True, self.pid, 2, "Private", shared=False)
            ws.send_json({"action": "next"})
            self.assertEqual(ws.receive_json()["status"], 404)
        self.assertFalse(self.state.preview.locked())
        self.assertIsNone(self.state.monitor.snapshot()["preview"])

    def test_expired_session_and_reload_cancel_websocket(self):
        for cause in ("reload", "expired"):
            with self.socket() as ws:
                ws.send_json({"revision": 1})
                self.assertEqual(ws.receive_json()["type"], "ready")
                if cause == "reload":
                    self.state.config_revision += 1
                else:
                    self.state.access.sessions.clear()
                ws.send_json({"action": "next"})
                self.assertEqual(ws.receive_json()["status"], 503 if cause == "reload" else 401)
        self.assertFalse(self.state.preview.locked())

    def test_edit_during_http_does_not_switch_snapshot(self):
        from daw.api.preview import Session

        original = Session.render

        def intercept(session, info, update):
            if info["start_frame"] == 0:
                self.store.change(False, self.pid, 1, "mute", self.mute)
            return original(session, info, update)

        with patch.object(Session, "render", intercept):
            response = self.post(end=1.4)
        self.assertEqual(response.headers["X-Project-Revision"], "1")
        self.assertTrue(np.frombuffer(response.content, "<f4")[PACKET * 2 :].any())
        self.assertEqual(self.post().status_code, 409)

    def test_disabled_alias_and_timeout_release_slot(self):
        doc = self.store.create(False, Song.model_validate(example("vst:missing")["song"]))
        response = self.api.post(self.endpoint(doc) + "/stream", json={"revision": 1})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("missing.vst3", response.text)
        self.cfg.render_timeout_seconds = 0.00001
        self.assertEqual(self.post().status_code, 504)
        self.assertFalse(self.state.preview.locked())

    @unittest.skipUnless(os.environ.get("MDA_VST3"), "Requires Steinberg sample instruments")
    def test_native_mda_stream(self):
        path = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        self.state.settings = Settings(
            sample_rate=48000, instruments={"piano": {"vst3": path, "plugin_name": "mda Piano"}}
        )
        doc = self.store.create(False, Song.model_validate(example("vst:piano")["song"]))
        self.base = self.endpoint(doc)
        res = self.post(track="lead", end=1)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.content), 24000 * 8)
        self.assertGreater(np.abs(np.frombuffer(res.content, "<f4")).max(), 0.001)
        with self.socket() as ws:
            ws.send_json(dict(revision=1, track="lead", speed="maximum"))
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_json({"action": "next"})
            self.assertEqual(ws.receive_json()["type"], "block")
            self.assertTrue(np.frombuffer(ws.receive_bytes(), "<f4").any())
            ws.send_json({"action": "stop"})
            self.assertEqual(ws.receive_json()["type"], "end")


class AnalysisTest(unittest.TestCase):
    def test_pitch_levels_stereo_onsets_and_chunk_independence(self):
        tone = np.sin(np.arange(48000) * 440 * 2 * np.pi / 48000) * 0.5
        tone[:9600] = 0
        x = np.stack([tone, -tone], axis=1).astype("<f4")
        expected = Audio(x, 48000, 1, 0, 120).analyze()
        self.assertAlmostEqual(expected["peak_dbfs"], -6.02, places=2)
        self.assertAlmostEqual(expected["pitch_hz"], 440, delta=1)
        self.assertEqual(expected["stereo_correlation"], -1)
        self.assertEqual(expected["onset_seconds"], [0.2])
        self.assertEqual(expected["band_power_percent"]["mid"], 100)
        measure = Analyzer()
        for block in np.array_split(x, 53):
            measure.add_pcm(block.tobytes(), 48000)
        self.assertAlmostEqual(measure.result()["rms_dbfs"], expected["rms_dbfs"])
        self.assertEqual(measure.result()["onset_seconds"], expected["onset_seconds"])
        self.assertEqual(measure.result(), measure.result())
        silence = Audio(x[:8000], 48000, 1, 0, 120).analyze()
        self.assertTrue(silence["silent"])
        self.assertIsNone(silence["pitch_hz"])
        json.dumps(silence, allow_nan=False)

    def test_tempo_change_preserves_next_beat(self):
        song = Song.model_validate(example()["song"])
        clock = Timeline(Preview(revision=1), song, 48000)
        clock.next_packet()
        song.bpm = 60
        clock.advance_version(2, song, clock.position / clock.per_beat)
        self.assertEqual(clock.next_packet()["start_frame"], PACKET * 2)


class ClientTest(PreviewFixture):
    """A real loopback listener exercises chunk boundaries, WebSocket and zip import."""

    def setUp(self):
        super().setUp()
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        self.base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        listener = uvicorn.Server(
            uvicorn.Config(
                server.app,
                log_config=None,
                access_log=False,
                ws="websockets-sansio",
                ws_max_size=8192,
            )
        )
        thread = threading.Thread(target=listener.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def stop():
            listener.should_exit = True
            thread.join(10)
            self.assertFalse(thread.is_alive())

        self.addCleanup(stop)
        for _ in range(300):
            if listener.started:
                break
            time.sleep(0.02)
        self.assertTrue(listener.started)
        self.link = self.base + server.app.state.access.invite()

    def test_invitation_and_downloadable_client(self):
        with urlopen(self.base + "/ai") as guide, urlopen(self.base + "/ai/client.zip") as res:
            archive = res.read()
            self.assertIn(hashlib.sha256(archive).hexdigest(), guide.read().decode())
        self.assertNotIn(self.owner.encode(), archive)
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            self.assertEqual(
                set(files.namelist()),
                {"daw_client/" + f for f in ("__init__.py", "session.py", "audio.py")},
            )
        path = self.tmp / "daw_client.zip"
        path.write_bytes(archive)
        with patch.object(sys, "path", [str(path), *sys.path]), patch.dict(sys.modules):
            client = importlib.import_module("daw_client")
            api = client.connect(self.link)
            guide = api.guide()
            self.assertIn("studio.analyze()", guide)
            self.assertIn("studio.blocks()", guide)
            self.assertIn("studio.stream()", guide)
            self.assertIn("vst:cuba-congas", guide)
            with patch.object(
                server.app.state.worker, "render", return_value=(b"RIFF1234WAVEdata", {})
            ) as render:
                self.assertEqual(api.audition("cuba-congas", 62), b"RIFF1234WAVEdata")
                self.assertEqual(render.call_args.args[1].instrument_id, "cuba-congas")
            self.assertEqual(api.projects(), [])
            with self.assertRaises(StudioError) as used:
                connect(self.link)
            self.assertEqual(used.exception.status, 401)
            doc = api.create(**example())
            clip = api.listen(track="Lead", start_bar=1, end_bar=1)
            self.assertEqual(clip.samples.shape, (32000, 2))
            with wave.open(str(clip.save(self.tmp / "example.wav"))) as wav:
                self.assertEqual(
                    (wav.getnchannels(), wav.getframerate(), wav.getnframes()), (2, 16000, 32000)
                )
            stats = api.analyze(track="lead")
            self.assertAlmostEqual(clip.analyze()["rms_dbfs"], stats["rms_dbfs"])
            self.assertEqual(stats["revision"], doc["revision"])
            with closing(api.stream(track="lead", speed="maximum", loop=True, end=0.5)) as live:
                before = next(live)
                api.edit(
                    before.revision, [dict(op="set_track", track="lead", values=dict(gain_db=-12))]
                )
                changed = next(live)
                self.assertEqual((changed.cycle, changed.revision), (1, 2))
                self.assertLess(changed.analyze()["rms_dbfs"], before.analyze()["rms_dbfs"] - 9)
            mixed = list(api.blocks(tracks=["Lead", "bass"]))
            self.assertEqual(sum(len(block.samples) for block in mixed), 32000)
            self.assertEqual(mixed[-1].revision, 2)
            api.create(**example())
            with self.assertRaises(ValueError):
                api.select("Tracks")
            api.select(doc["id"])
            with self.assertRaises(ValueError):
                api.listen(track="ambiguous")
            self.assertEqual(len(list(api.stream(end=0.25))), 1)

    def test_python_client_keeps_limit_details(self):
        self.cfg.max_parts = 1
        studio = connect(self.link)
        studio.create(**example())
        for action in (studio.analyze, studio.listen, lambda: next(studio.stream())):
            with self.assertRaises(StudioError) as error:
                action()
            self.assertEqual(error.exception.status, 422)
            self.assertEqual(
                error.exception.limits, {"max_parts": {"configured": 1, "required": 2}}
            )

    def test_progressive_delivery_then_unshare_rejects_partial_audio(self):
        api = connect(self.link)
        doc = api.create(**example())
        with closing(api.blocks(speed="realtime")) as blocks:
            head = next(blocks)
            self.assertEqual((head.start_frame, len(head.samples)), (0, PACKET))
            self.assertIsNotNone(server.app.state.monitor.snapshot()["preview"])
            server.app.state.studio.change(True, doc["id"], 1, "Private", shared=False)
            with self.assertRaises(EOFError):
                list(blocks)
        self.assertIsNone(server.app.state.monitor.snapshot()["preview"])

    def test_client_avoids_redirects_and_invalid_credentials(self):
        with self.assertRaises(ValueError):
            connect(self.base + "/ai?token=abc")
        with self.assertRaises(ValueError):
            Studio("http://me@host", self.owner)
        with self.assertRaises(ValueError):
            Studio(self.base, self.owner).request("//elsewhere")
        with (
            self.assertRaises(StudioError) as redirect,
            patch("http.client.HTTPConnection.getresponse") as get,
        ):
            get.return_value.__enter__.return_value.status = 307
            connect(self.link)
        self.assertEqual(redirect.exception.status, 307)
        self.assertEqual(get.call_count, 1)
