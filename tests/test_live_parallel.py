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

    def event(self, worker):
        while True:
            event = json.loads(self.read(worker))
            if event["type"] != "controls":
                return event

    def test_bounded_parallelism_refills_before_slow_track_and_preserves_pcm(self):
        ctx = multiprocessing.get_context("spawn")
        started = {key: ctx.Event() for key in ("piano", "bass")}
        gates = {key: ctx.Event() for key in started}
        third = self.song.tracks[1].model_copy(deep=True)
        third.id = "third"
        self.song.tracks.append(third)
        owner = partial(controlled_owner, gates=gates, started=started)
        worker = self.worker(owner=owner)

        def progress(track, state):
            info = self.event(worker)
            self.assertEqual((info.get("track"), info.get("state")), (track, state), info)

        progress("lead", "loading")
        progress("bass", "loading")
        # Both native opens must enter before either plugin is allowed to finish.
        self.assertTrue(all(event.wait(8) for event in started.values()))
        gates["bass"].set()
        progress("bass", "ready")
        progress("third", "loading")
        progress("third", "ready")
        gates["piano"].set()
        progress("lead", "ready")
        self.assertEqual(self.event(worker)["type"], "ready")
        self.assertEqual(len(worker._owners), 2)
        worker.send(Play(action="play", beat=0))
        for _ in range(60):
            block = self.read(worker)
            if block.startswith(b"\0"):
                pcm = np.frombuffer(block[1:], dtype=np.float32)
                if pcm.any():
                    self.assertEqual(pcm.size, 512)
                    return
                worker.send(Consumed(action="consumed", blocks=1))
        self.fail("No audio from parallel tracks")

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
        pids = {p.pid for p in worker._owners}
        self.assertEqual(self.event(worker)["state"], "loading")
        self.assertEqual(self.event(worker)["state"], "loading")
        error = self.event(worker)
        self.assertEqual((error["type"], error["track"], error["alias"]), ("error", "bass", "bass"))
        self.assertNotIn("private", str(error))
        worker.close()
        self.assertFalse(pids & {p.pid for p in multiprocessing.active_children()})
