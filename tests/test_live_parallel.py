"""Exercise the real spawn, load, edit and audio paths with controlled plugin opens."""

import json
import multiprocessing
import tempfile
import threading
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np

from daw.realtime.engine import Engine
from daw.realtime.parallel import serve_instruments
from daw.realtime.preview import BLOCK, packet, serve_preview
from daw.realtime.protocol import Consumed, Open, Play
from daw.realtime.worker import Worker
from daw.studio.models import Song
from tests.fixtures import settings
from tests.test_realtime import LiveInstrument
from tests.test_studio import example


def controlled_owner(pipe, gates=None, started=None):
    def load(spec):
        assert threading.current_thread() is threading.main_thread()
        key = Path(spec.vst3).stem
        if started:
            started[key].set()
        if gates and not gates[key].wait(12):
            raise RuntimeError("Test instrument timed out")
        if key == "broken":
            raise RuntimeError("private native diagnostic")
        return LiveInstrument()

    with patch("daw.render.engine.open_instrument", side_effect=load):
        serve_instruments(pipe)


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = settings(parallel_loads=2)
        self.song = Song.model_validate(example("vst:piano")["song"])
        self.song.tracks[1].instrument = "vst:bass"
        self.setup = Open(project="demo", revision=1)

    def worker(self, **kwargs):
        worker = Worker(self.cfg, self.setup, self.folder, self.song, **kwargs)
        self.addCleanup(worker.close)
        return worker

    def read(self, worker):
        self.assertTrue(worker.pipe.poll(12), "Live worker stalled")
        return worker.pipe.recv_bytes()

    def event(self, worker, kind="instrument"):
        while True:
            packet = self.read(worker)
            if packet.startswith(b"\0"):
                continue
            event = json.loads(packet)
            self.assertNotEqual(event["type"], "error", event)
            if event["type"] == kind:
                return event

    def next_audio(self, worker):
        worker.send(Consumed(action="consumed", blocks=1))
        while True:
            packet = self.read(worker)
            if packet.startswith(b"\0"):
                return np.frombuffer(packet[1:], dtype=np.float32).reshape(-1, 2)
            self.assertEqual(json.loads(packet)["type"], "status")

    def test_bounded_parallelism_refills_and_joins_while_playing(self):
        ctx = multiprocessing.get_context("spawn")
        started = {key: ctx.Event() for key in ("piano", "bass")}
        gates = {key: ctx.Event() for key in started}
        self.song.tracks[0].pan = -1
        self.song.tracks[1].pan = 1
        self.song.tracks[1].clips[0].start = 0
        third = self.song.tracks[0].model_copy(deep=True)
        third.id = "third"
        third.mute = True
        self.song.tracks.append(third)
        owner = partial(controlled_owner, gates=gates, started=started)
        worker = self.worker(owner=owner)

        def progress():
            info = self.event(worker)
            return info["track"], info["state"]

        self.assertEqual(self.event(worker, "ready")["revision"], 1)
        self.assertCountEqual([progress(), progress()], [("lead", "loading"), ("bass", "loading")])
        self.assertTrue(all(event.wait(8) for event in started.values()))
        # With no consumption credit the playhead stays put, even as owners finish.
        self.event(worker, "status")
        worker.send(Play(action="play", beat=0.5))
        self.assertFalse(self.next_audio(worker).any())
        gates["bass"].set()
        self.assertEqual(progress(), ("bass", "ready"))
        self.assertEqual(progress(), ("third", "loading"))
        for _ in range(3):
            pcm = self.next_audio(worker)
            self.assertFalse(pcm[:, 0].any())
            self.assertAlmostEqual(float(pcm[-1, 1]), 0.5)
        gates["piano"].set()
        self.assertCountEqual([progress(), progress()], [("lead", "ready"), ("third", "ready")])
        self.assertEqual(len(worker.live.owners), 3)
        pcm = self.next_audio(worker)
        self.assertEqual(pcm.shape, (256, 2))
        self.assertEqual(pcm[0, 0], 0)
        np.testing.assert_allclose(pcm[-1], [0.5, 0.5])
        self.assertTrue((pcm[:, 1] == 0.5).all())

    def test_serial_load_never_blocks_ready_tracks_and_ignores_superseded_results(self):
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("piano", "bass")}
        self.cfg.parallel_loads = 1
        worker = self.worker(owner=partial(controlled_owner, gates=gates))
        self.assertEqual(self.event(worker)["track"], "lead")
        gates["piano"].set()
        self.assertEqual(self.event(worker)["state"], "ready")
        self.assertEqual(self.event(worker)["track"], "bass")
        self.event(worker, "status")
        worker.send(Play(action="play", beat=0))
        self.assertTrue(self.next_audio(worker).any())
        # Replace the blocked instrument while preserving the active instance.
        changed = self.song.model_copy(deep=True)
        changed.tracks[1].instrument = "vst:piano"
        worker.send((2, changed))
        for state in ("loading", "ready"):
            event = self.event(worker)
            self.assertEqual(
                (event["revision"], event["alias"], event["track"], event["state"]),
                (2, "piano", "bass", state),
            )
        self.assertTrue(self.next_audio(worker).any())
        self.assertEqual(len(worker.live.owners), 2)

    def test_agent_edits_start_owners_on_demand_and_match_single_process(self):
        song = self.song
        self.song = Song.model_validate(example()["song"])
        self.setup = "demo"
        with patch("daw.config.parallel.available_cores", return_value=4):
            self.cfg.parallel_loads = None
            worker = self.worker(target=serve_preview, owner=controlled_owner)
        self.assertFalse(worker._owners)
        reference = Engine(self.cfg, BLOCK)
        reference.update(self.song)
        changed = song.model_copy(deep=True)
        changed.tracks.reverse()
        changed.tracks[1].parameters = {"dynamics": 0.2}
        changed.tracks[1].pan = 0.3
        reduced = changed.model_copy(deep=True)
        reduced.tracks.pop(0)
        with patch("daw.render.engine.open_instrument", side_effect=lambda spec: LiveInstrument()):
            for start, edit in [(0, song), (2048, changed), (1234, reduced), (2258, None)]:
                worker.send((start, 1024, edit))
                self.assertEqual(len(worker._owners), 2)
                data = self.read(worker)
                self.assertEqual(data[:1], b"\0")
                self.assertEqual(data[1:], packet(reference, start, 1024, edit))

    def test_failed_load_identifies_its_track_and_stalled_sibling_is_reaped(self):
        ctx = multiprocessing.get_context("spawn")
        gates = {"piano": ctx.Event(), "broken": ctx.Event()}
        gates["broken"].set()
        self.cfg.instruments["bass"].vst3 = "broken.vst3"
        worker = self.worker(owner=partial(controlled_owner, gates=gates))
        for _ in range(2):
            self.assertEqual(self.event(worker)["state"], "loading")
        error = self.event(worker)
        self.assertEqual(
            (error["state"], error["track"], error["alias"]), ("failed", "bass", "bass")
        )
        self.assertNotIn("private", str(error))
        worker.send(Play(action="play", beat=0))
        status = self.event(worker, "status")
        while not status["playing"]:
            status = self.event(worker, "status")
        pids = {worker.live.jobs["lead"].port.process.pid, worker.process.pid}
        worker.close()
        self.assertFalse(pids & {p.pid for p in multiprocessing.active_children()})

    def test_missing_and_failed_vsts_do_not_stop_builtin_audio(self):
        self.cfg.instruments["piano"].vst3 = "broken.vst3"
        self.song.tracks[1].instrument = "bass"
        self.song.tracks[1].clips[0].start = 0
        self.song.tracks.append(
            self.song.tracks[0].model_copy(update={"id": "other", "instrument": "vst:absent"})
        )
        worker = self.worker(owner=controlled_owner)
        updates = [self.event(worker) for _ in range(3)]
        self.assertCountEqual(
            [(x["track"], x["state"]) for x in updates],
            [("other", "missing"), ("lead", "loading"), ("lead", "failed")],
        )
        self.event(worker, "status")
        worker.send(Play(action="play", beat=0))
        self.assertTrue(self.next_audio(worker).any())

    def test_timed_out_owner_frees_the_next_slot(self):
        self.cfg.parallel_loads = 1
        self.cfg.render_timeout_seconds = 3
        ctx = multiprocessing.get_context("spawn")
        gates = {key: ctx.Event() for key in ("piano", "bass")}
        gates["bass"].set()
        worker = self.worker(owner=partial(controlled_owner, gates=gates))
        updates = [self.event(worker) for _ in range(4)]
        self.assertEqual(
            [(x["track"], x["state"]) for x in updates],
            [("lead", "loading"), ("lead", "failed"), ("bass", "loading"), ("bass", "ready")],
        )
