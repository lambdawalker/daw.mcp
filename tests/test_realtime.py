"""Live timing, isolated VST ownership, local-only control and streaming playback."""

import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from daw.api import server
from daw.api.admin import create_admin
from daw.config.models import Settings
from daw.realtime import benchmark
from daw.realtime.engine import Engine
from daw.realtime.loading import TrackLoad
from daw.realtime.protocol import Open, command
from daw.realtime.voices import Instrument
from daw.realtime.worker import stream
from daw.render.midi import InvalidRender
from daw.studio.media import import_audio, inspect_wav
from daw.studio.models import ProjectError, Song
from daw.studio.template import groove
from tests.fixtures import Synth, settings
from tests.test_studio import audio_file, example


def send(engine, action, **kwargs):
    engine.control(command.validate_python({"action": action, **kwargs}))


def energy(audio):
    return np.abs(audio).max()


class LiveInstrument(Synth):
    """Audible only between note on and note off, including blocks without events."""

    def __init__(self):
        super().__init__()
        self.held = False
        self.blocks = []

    def __call__(self, messages, *, duration, sample_rate, num_channels, reset, buffer_size=None):
        assert not reset
        if buffer_size is None:  # Slot warm-up
            return super().__call__(
                messages,
                duration=duration,
                sample_rate=sample_rate,
                num_channels=num_channels,
                reset=reset,
            )
        size = int(duration * sample_rate)
        self.blocks.append((messages, self.dynamics, size))
        data = np.full((2, size), self.dynamics if self.held else 0.0, np.float32)
        for message, when in messages:
            offset = round(when * sample_rate)
            if message[0] >> 4 in (8, 9):
                self.held = message[0] >> 4 == 9
            elif message[0] >> 4 == 11 and message[1] in (120, 123):
                self.held = False
            data[:, offset:] = self.dynamics if self.held else 0.0
        return data


class RealtimeTest(unittest.TestCase):
    def engine(self, song=None, frames=256):
        engine = Engine(settings(sample_rate=16000), frames)
        engine.update(song or Song.model_validate(example()["song"]))
        return engine

    def test_load_progress_is_per_instance_and_only_for_new_sounds(self):
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:piano"
        edited = song.model_copy(deep=True)
        edited.tracks[1].mute = True
        changed = edited.model_copy(deep=True)
        changed.tracks[0].instrument = "vst:bass"
        packets = []
        pipe = Mock()
        pipe.send_bytes.side_effect = lambda data: packets.append(json.loads(data))
        pipe.poll.return_value = True
        ports = [Mock(), Mock()]
        pipe.recv.side_effect = [
            TrackLoad("lead", "piano", "loading"),
            TrackLoad("lead", "piano", "ready", 0, {}),
            TrackLoad("bass", "piano", "loading"),
            TrackLoad("bass", "piano", "ready", 1, {}),
            (2, edited),
            (3, changed),
            TrackLoad("lead", "bass", "loading"),
            TrackLoad("lead", "bass", "ready", 0, {}),
            None,
        ]
        stream(pipe, settings(), Open(project="a", revision=1), Path("."), song, ports)
        ports[0].send.assert_called_once_with(("drop", "lead"))
        ports[1].send.assert_not_called()
        self.assertEqual(
            [
                (p["revision"], p["track"], p["alias"], p["state"])
                for p in packets
                if p["type"] == "instrument"
            ],
            [
                (1, "lead", "piano", "loading"),
                (1, "lead", "piano", "ready"),
                (1, "bass", "piano", "loading"),
                (1, "bass", "piano", "ready"),
                (3, "lead", "bass", "loading"),
                (3, "lead", "bass", "ready"),
            ],
        )
        self.assertEqual(
            [p["type"] for p in packets[:6]],
            ["ready", "instrument", "instrument", "controls", "instrument", "instrument"],
        )
        self.assertEqual(
            [p["alias"] for p in packets if p["type"] == "controls"], ["piano", "bass"]
        )

    def test_late_track_chases_current_notes_and_preserves_playhead(self):
        doc = example("vst:piano")["song"]
        notes = doc["tracks"][0]["clips"][0]["notes"]
        notes.append(dict(pitch=70, velocity=100, start=0, length=0.2))
        song = Song.model_validate(doc)
        engine = Engine(settings(sample_rate=16000), 256)
        engine.update(song, background=True)
        send(engine, "play", beat=0.5)
        self.assertFalse(engine.block().any())
        edited = song.model_copy(deep=True)
        edited.tracks[0].clips[0].notes[0].pitch = 64
        engine.update(edited, background=True)
        beat = engine.beat
        plugin = LiveInstrument()
        with patch("daw.render.engine.open_instrument", return_value=plugin):
            voice = Instrument(engine.settings.instruments["piano"], engine.rate, engine.frames)
        engine.attach(engine.channels["lead"], voice)
        self.assertEqual(engine.beat, beat)
        self.assertTrue(engine.block().any())
        self.assertEqual([list(m) for m, _ in plugin.blocks[-1][0]], [[144, 64, 105]])
        self.assertGreater(engine.beat, beat)

    def test_delivered_at_sample_offsets_and_persistent_across_parameter_edits(self):
        vst = LiveInstrument()
        doc = example("vst:piano")["song"]
        doc["tracks"][0]["clips"][0]["notes"][0].update(start=0.0125, length=0.0625)
        song = Song.model_validate(doc)
        with patch("daw.render.engine.open_instrument", return_value=vst) as load:
            engine = self.engine(song)
            send(engine, "play", beat=0)
            first = engine.block()
            self.assertFalse(first[:, :100].any())
            np.testing.assert_allclose(first[:, 100:], 0.5)
            changed = song.model_copy(deep=True)
            changed.tracks[0].parameters = {"dynamics": 0.3}
            engine.update(changed)
            np.testing.assert_allclose(engine.block(), 0.3)
            self.assertFalse(vst.blocks[-1][0])
            engine.update(song)
            third = engine.block()
            np.testing.assert_allclose(third[:, :88], 0.5)
            self.assertFalse(third[:, 88:].any())
            self.assertEqual(vst.reset_count, 0)
            self.assertEqual(load.call_count, 1)
            changed.tracks[0].parameters = {"_hidden": 0.4}
            with self.assertRaises(InvalidRender):
                engine.update(changed)

    def test_each_track_has_its_own_instance_even_for_the_same_alias(self):
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:piano"
        with patch(
            "daw.render.engine.open_instrument", side_effect=lambda spec: LiveInstrument()
        ) as load:
            engine = self.engine(song)
            engine.update(song.model_copy(deep=True))
            self.assertEqual(load.call_count, 2)
            send(engine, "midi", track="lead", kind=9, key=72, value=127)
            engine.block()
            levels = engine.meters()["peaks"]
            self.assertIsNotNone(levels["lead"])
            self.assertIsNone(levels["bass"])
            send(engine, "midi", track="lead", kind=8, key=72)
            self.assertFalse(engine.block().any())

    def test_seek_loop_timing_pause_and_chase(self):
        song = Song.model_validate(example()["song"])
        song.loop_start = 0.5
        song.loop_end = 0.75
        engine = self.engine(song)
        send(engine, "play", beat=0.74, loop=True)
        self.assertGreater(energy(engine.block()), 0.01)
        self.assertEqual(engine.position, 4000 + 256 - 80)
        for _ in range(50):
            engine.block()
        self.assertEqual(engine.position, 4000 + (1920 + 51 * 256) % 2000)
        send(engine, "pause")
        paused = engine.position
        self.assertFalse(engine.block().any())
        self.assertEqual(engine.position, paused)
        send(engine, "stop")
        self.assertEqual(engine.beat, 0.5)
        send(engine, "play", beat=2.25)
        self.assertGreater(energy(engine.block()), 0.01)
        send(engine, "seek", beat=3.99)
        engine.block()
        engine.block()
        self.assertFalse(engine.playing)
        self.assertEqual(engine.beat, 4)

    def test_live_mix_solo_and_timeline_edit(self):
        song = Song.model_validate(example()["song"])
        engine = self.engine(song)
        send(engine, "play", beat=0)
        engine.block()
        send(engine, "mix", track="lead", pan=-1.0)
        engine.block()
        left, right = engine.block()
        self.assertGreater(energy(left), 0.001)
        self.assertFalse(right.any())
        changed = song.model_copy(deep=True)
        changed.tracks[1].solo = True
        engine.update(changed)
        engine.block()
        self.assertFalse(engine.block().any())
        changed = changed.model_copy(deep=True)
        changed.tracks[1].clips[0].start = 0
        changed.tracks[1].fx.delay = 0.1
        changed.bpm = 90
        before = engine.beat
        engine.update(changed)
        self.assertAlmostEqual(engine.beat, before, places=4)
        engine.block()
        self.assertGreater(energy(engine.block()), 0.001)
        self.assertTrue(engine.playing)

    def test_pcm_sources_are_reused_and_independent_of_bounce_duration(self):
        wave = audio_file()
        song = import_audio(Song(), inspect_wav(wave), 0, "Take", None)
        read = Mock(return_value=wave)
        engine = Engine(settings(sample_rate=44100, max_duration_seconds=0.01), 128, read)
        engine.update(song)
        send(engine, "play", beat=0)
        a = np.hstack([engine.block() for _ in range(10)])
        self.assertGreater(energy(a), 0.3)
        np.testing.assert_equal(a[0], a[1])
        self.assertLess(energy(np.diff(a)), 0.025)
        engine.update(song)
        read.assert_called_once()
        self.assertTrue(engine.playing)

    def test_preview_release_pedal_panic_and_peak_protection(self):
        engine = self.engine()
        send(engine, "preview", track="lead", key=63)
        self.assertGreater(energy(engine.block()), 0.001)
        for _ in range(35):
            engine.block()
        self.assertFalse(engine.block().any())
        self.assertEqual(engine.beat, 0)
        send(engine, "mix", gain_db=24.0)
        send(engine, "midi", track="lead", kind=11, key=64, value=127)
        send(engine, "midi", track="lead", kind=9, key=60, value=127)
        self.assertLessEqual(energy(engine.block()), 10 ** (-1 / 20) + 1e-6)
        send(engine, "midi", track="lead", kind=8, key=60)
        for _ in range(32):
            engine.block()
        self.assertGreater(energy(engine.block()), 0.01)
        send(engine, "panic")
        self.assertFalse(engine.block().any())

    def test_validation_and_limits(self):
        for bad in (
            {"action": "midi", "track": "t", "kind": 15, "key": 0},
            {"action": "preview", "key": 128, "track": "lead"},
            {"action": "play", "beat": -1},
            {"action": "record"},
            {"action": "mix", "pan": 1.1},
            {"action": "seek", "beat": float("inf")},
        ):
            with self.assertRaises(ValidationError):
                command.validate_python(bad)
        with self.assertRaises(ValidationError):
            Open(revision=1, project="x", frames=111)
        with self.assertRaises(ProjectError):
            self.engine(Song.model_validate(example("vst:forbidden")["song"]))
        with self.assertRaises(ProjectError):
            Engine(settings(max_parts=1), 256).update(groove())

    def test_direct_device_write_interleaves_stereo_and_receives_exit(self):
        packets = []
        pipe = Mock()
        output = Mock(latency=0.012)
        output.write.return_value = False
        output.__enter__ = Mock(return_value=output)
        output.__exit__ = Mock(return_value=False)
        pipe.send_bytes.side_effect = packets.append
        pipe.poll.side_effect = [True, False, True]
        pipe.recv.side_effect = [command.validate_python({"action": "play", "beat": 0}), None]
        cfg = Open(project="a", revision=1, output="host", device=8, frames=128)
        fake = SimpleNamespace(OutputStream=Mock(return_value=output), PortAudioError=RuntimeError)
        with patch.dict(sys.modules, sounddevice=fake):
            stream(pipe, settings(sample_rate=48000), cfg, Path("."), groove())
        kwargs = fake.OutputStream.call_args.kwargs
        self.assertEqual((kwargs["device"], kwargs["blocksize"], kwargs["channels"]), (8, 128, 2))
        block = output.write.call_args.args[0]
        self.assertEqual(block.shape, (128, 2))
        self.assertTrue(block.flags.c_contiguous and block.any())
        self.assertEqual(json.loads(packets[0])["latency"], 12)

    @unittest.skipUnless(os.environ.get("MDA_VST3"), "Requires Steinberg sample instruments")
    def test_native_vst3_produces_audio_across_empty_blocks_and_benchmark(self):
        path = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        cfg = Settings(
            sample_rate=48000,
            instruments={
                "piano": {"vst3": path, "plugin_name": "mda Piano"},
                "bass": {"vst3": path, "plugin_name": "mda DX10"},
            },
        )
        engine = Engine(cfg, 256)
        song = Song.model_validate(example("vst:piano")["song"])
        engine.update(song)
        send(engine, "midi", track="lead", kind=9, key=62, value=110)
        levels = [float(energy(engine.block())) for _ in range(28)]
        self.assertGreater(sum(level > 0.001 for level in levels), 10)
        send(engine, "midi", track="lead", kind=8, key=62)
        engine.block()
        del engine
        demo = groove()
        demo.tracks[0].instrument = "vst:piano"
        demo.tracks[1].instrument = "vst:bass"
        print(
            "Windows live DSP timing with mda Piano + mda DX10",
            benchmark.row(benchmark.measure(cfg, demo, 256, 20)),
        )


class LiveSocketTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.token = secrets.token_urlsafe(32)
        self.owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=self.owner))
        self.enterContext(patch.object(server, "CONFIG_FILE", folder / "config.yaml"))
        self.enterContext(
            patch.object(server, "read_config", return_value=settings(sample_rate=16000))
        )
        self.api = self.enterContext(
            TestClient(server.app, headers={"Authorization": "Bearer " + self.owner})
        )
        self.admin = self.enterContext(
            TestClient(
                create_admin(self.token, 8766, Mock(), server.app.state),
                base_url="http://127.0.0.1:8766",
                client=("127.0.0.1", 56040),
            )
        )
        self.project = self.api.post("/studio/projects", json={"template": "groove"}).json()["id"]
        self.url = "ws://127.0.0.1:8766/api/studio/realtime"
        self.headers = {"Origin": "http://127.0.0.1:8766"}

    def start(self):
        ws = self.enterContext(self.admin.websocket_connect(self.url, headers=self.headers))
        ws.send_text(self.token)
        ws.send_json({"project": self.project, "revision": 1, "frames": 256})
        return ws

    def test_origin_token_visibility_and_version_guards(self):
        self.assertEqual(self.api.get("/studio/outputs").status_code, 404)
        self.assertEqual(self.admin.get("/api/studio/outputs").status_code, 401)
        for bad in ("https://untrusted.example", "http://localhost:8766"):
            with (
                self.assertRaises(WebSocketDisconnect),
                self.admin.websocket_connect(self.url, headers={"Origin": bad}),
            ):
                pass
        with self.admin.websocket_connect(self.url, headers=self.headers) as ws:
            ws.send_text(self.owner)
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_text()
        with self.admin.websocket_connect(self.url, headers=self.headers) as ws:
            ws.send_text(self.token)
            ws.send_json({"project": self.project, "revision": 2})
            conflict = ws.receive_json()
            self.assertEqual(conflict["status"], 409)
            self.assertIn("revision", conflict["detail"])

    @unittest.skipUnless(os.environ.get("MDA_VST3"), "Requires Steinberg sample instruments")
    def test_native_preload_before_play(self):
        path = str(Path(os.environ["MDA_VST3"]).resolve(strict=True))
        state = server.app.state
        cfg = Settings(
            parallel_loads=2,
            instruments={"piano": {"vst3": path, "plugin_name": "mda Piano"}},
        )
        self.enterContext(patch.object(state, "settings", cfg))
        song = Song.model_validate(example("vst:piano")["song"])
        song.tracks[1].instrument = "vst:piano"
        self.project = state.studio.create(True, song)["id"]
        ws = self.start()
        event = ws.receive_json()
        self.assertEqual(event["type"], "ready")
        updates = []
        silent = 0
        while len(updates) < 4 or silent < event["window"]:
            packet = ws.receive()
            if "bytes" in packet:
                self.assertFalse(np.frombuffer(packet["bytes"], dtype=np.float32).any())
                silent += 1
            else:
                update = json.loads(packet["text"])
                self.assertIn(update["type"], ("instrument", "controls", "status"), update)
                if update["type"] == "instrument":
                    self.assertNotEqual(update["state"], "failed")
                    updates.append((update["track"], update["state"]))
        self.assertCountEqual(updates[:2], [("lead", "loading"), ("bass", "loading")])
        self.assertCountEqual(updates[2:], [("lead", "ready"), ("bass", "ready")])
        ws.send_json({"action": "play", "beat": 0})
        ws.send_json({"action": "consumed", "blocks": event["window"]})
        for _ in range(3 * event["window"]):
            message = ws.receive()
            if "bytes" in message:
                if np.frombuffer(message["bytes"], dtype=np.float32).any():
                    break
                ws.send_json({"action": "consumed", "blocks": 1})
        else:
            self.fail("Parallel VST tracks produced no live audio")

    def test_real_worker_stream_and_concurrent_agent_update(self):
        ws = self.start()
        ready = ws.receive_json()
        self.assertEqual(ready["type"], "ready", ready)
        ws.send_json({"action": "play", "beat": 0})
        packets = []
        while len(packets) < ready["window"]:
            msg = ws.receive()
            if "bytes" in msg:
                packets.append(msg["bytes"])
        response = self.api.post(
            "/studio/projects/" + self.project + "/edit",
            json={"revision": 1, "operations": [{"op": "set_song", "values": {"bpm": 110}}]},
        )
        self.assertEqual(response.status_code, 200)
        # No consumption credit means no extra audio, even when an edit arrives.
        for _ in range(25):
            status = ws.receive_json()
            if status["revision"] == 2:
                break
        self.assertEqual(status["revision"], 2)
        self.assertTrue(status["playing"])
        ws.send_json({"action": "consumed", "blocks": 1})
        while True:
            data = ws.receive()
            if "bytes" in data:
                break
        pcm = np.frombuffer(data["bytes"], dtype=np.float32)
        self.assertEqual(pcm.shape, (512,))
        self.assertTrue(pcm.any())
        server.app.state.config_revision += 1
        for _ in range(30):
            status = ws.receive_json()
            if status["type"] == "error":
                break
        self.assertIn("configuration", status["detail"])
