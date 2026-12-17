"""Exercise concurrent loading and the real mix path with deterministic instruments."""

import threading
import unittest
from unittest.mock import patch

from daw.plugins.models import Instrument
from daw.render.engine import AudioEngine, Slot
from daw.render.midi import InvalidRender
from daw.render.pool import RenderPool
from daw.render.requests import RenderOptions
from daw.render.worker import WorkerUnavailable
from tests.fixtures import Synth, ensemble, melody, settings, smf


class TestWorker:
    alive = True

    def __init__(self, config):
        self.settings = config
        self.engine = AudioEngine(config)
        self.catalog = self.engine.catalog()

    def configure(self, config):
        self.settings = config
        self.engine.configure(config)
        self.catalog = self.engine.catalog()

    def close(self):
        self.alive = False

    def synthesize(self, alias, messages, values, frames, deadline, *, fresh=False):
        slot = (
            Slot.load(self.settings.instruments[alias], self.settings.sample_rate)
            if fresh
            else self.engine.slots[alias]
        )
        slot.reset()
        return slot.synthesize(messages, values, frames, self.settings.sample_rate)


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("daw.render.pool.RenderWorker", TestWorker))
        self.config = settings(parallel_loads=2)
        self.events = []
        self.options = RenderOptions(channels={"0": "piano", "1": "bass"})

    def pool(self):
        pool = RenderPool(self.config, lambda *args: self.events.append(args))
        self.addCleanup(pool.close)
        return pool

    def test_parallel_loads_kept_warm_and_mixed_exactly_once(self):
        barrier = threading.Barrier(2, timeout=3)

        def concurrent(spec):
            barrier.wait()
            return Synth()

        with patch("daw.render.engine.open_instrument", side_effect=concurrent) as loader:
            pool = self.pool()
            loader.assert_not_called()
            self.assertEqual(list(pool.catalog), ["piano", "bass"])
            rendered = pool.render(ensemble(), self.options)
            self.assertEqual(
                [e[1] for e in self.events],
                ["queued", "queued", "loading", "loading", "ready", "ready"],
            )
            self.assertEqual(pool.render(ensemble(), self.options), rendered)
            self.assertEqual(loader.call_count, 2)
            pool.configure(
                self.config.model_copy(
                    update={"instruments": {"bass": self.config.instruments["bass"]}}
                )
            )
            self.assertEqual(list(pool.catalog), ["bass"])
            self.assertEqual(loader.call_count, 2)
            with self.assertRaises(InvalidRender):
                pool.render(ensemble(), self.options)
        with patch("daw.render.engine.open_instrument", side_effect=lambda _: Synth()):
            expected = AudioEngine(self.config).render(ensemble(), self.options)
        self.assertEqual(rendered, expected)

    def test_limit_and_unavailable_slot(self):
        self.config.parallel_loads = 1
        self.config.instruments["keys"] = Instrument(vst3="keys.vst3")
        with (
            patch(
                "daw.render.engine.open_instrument", side_effect=[Synth(), ImportError(), Synth()]
            ) as loader,
            self.assertLogs("daw.render.engine", level="ERROR"),
        ):
            pool = self.pool()
            with self.assertRaises(WorkerUnavailable):
                pool.load(["piano", "bass", "keys"])
        self.assertEqual(loader.call_count, 3)
        self.assertEqual(
            [e[1] for e in self.events],
            ["queued"] * 3 + ["loading", "ready", "loading", "failed", "loading", "ready"],
        )
        self.assertTrue(pool.catalog["piano"]["loaded"])
        self.assertFalse(pool.catalog["bass"]["loaded"])
        self.assertTrue(pool.catalog["keys"]["loaded"])
        before = pool.catalog
        pool.configure(self.config.model_copy(update={"max_duration_seconds": 450}))
        self.assertEqual(pool.catalog, before)
        self.assertEqual(pool.settings.max_duration_seconds, 450)
        with patch("daw.render.engine.open_instrument", return_value=Synth()):
            pool.render(ensemble(), self.options)
        self.assertTrue(pool.catalog["bass"]["loaded"])

    def test_no_load_for_catalog_bad_input_or_empty_route(self):
        with patch("daw.render.engine.open_instrument", return_value=Synth()) as loader:
            pool = self.pool()
            self.assertTrue(all(row["status"] == "idle" for row in pool.catalog.values()))
            with self.assertRaises(InvalidRender):
                pool.load(["piano", "unknown"])
            with self.assertRaises(InvalidRender):
                pool.render(b"bad midi", self.options)
            with self.assertRaises(InvalidRender):
                pool.render(ensemble(), RenderOptions(instrument_id="unknown"))
            with self.assertRaises(InvalidRender):
                pool.render(
                    ensemble(), RenderOptions(instrument_id="piano", parameters={"bass": {}})
                )
            loader.assert_not_called()
            pool.render(smf(melody(1)), self.options)
            self.assertEqual(loader.call_count, 1)
            self.assertEqual(pool.catalog["bass"]["status"], "ready")
            self.assertEqual(pool.catalog["piano"]["status"], "idle")
            pool.load(["bass", "bass"])
            self.assertEqual(loader.call_count, 1)
            self.assertIn("dynamics", pool.catalog["bass"]["parameters"])

    def test_change_drops_only_affected_warm_slots(self):
        self.config.parallel_loads = 1
        pool = self.pool()
        with patch("daw.render.engine.open_instrument", side_effect=lambda _: Synth()) as loader:
            pool.load(["bass", "piano"])
            update = self.config.model_copy(deep=True)
            update.instruments["bass"].vst3 = "other.vst3"
            pool.configure(update)
            self.assertEqual(loader.call_count, 2)
            self.assertEqual(pool.catalog["bass"]["status"], "idle")
            self.assertEqual(pool.catalog["piano"]["status"], "ready")
            pool.render(ensemble(), self.options)
            self.assertEqual(loader.call_count, 3)
            update = update.model_copy(update={"sample_rate": 48000})
            pool.configure(update)
            self.assertFalse(any(i["loaded"] for i in pool.catalog.values()))
            self.assertEqual(loader.call_count, 3)


class OnDemandApiTests(unittest.TestCase):
    def setUp(self):
        import os
        import secrets

        from fastapi.testclient import TestClient

        from daw.api import server

        token = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        self.enterContext(
            patch.object(server, "read_config", return_value=settings(parallel_loads=2))
        )
        self.enterContext(patch("daw.render.pool.RenderWorker", TestWorker))
        self.open = self.enterContext(
            patch("daw.render.engine.open_instrument", side_effect=lambda _: Synth())
        )
        self.client = self.enterContext(
            TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
        )
        self.status = server.app.state.monitor
        self.status.address = "http://127.0.0.1:8765"

    def test_idle_catalog_and_explicit_loading(self):
        self.assertEqual(
            self.client.get("/health").json(),
            {
                "status": "ok",
                "sample_rate": 44100,
                "loaded_instruments": [],
                "available_instruments": ["piano", "bass"],
            },
        )
        self.assertEqual(self.client.get("/instruments").json()["bass"]["status"], "idle")
        self.assertEqual(self.client.get("/api/server").status_code, 404)
        url = "/instruments/load"
        self.assertEqual(
            self.client.post(url, headers={"Authorization": "Bearer invalid"}).status_code, 401
        )
        for aliases in ([], ["../test"], ["bass", "unknown"], ["piano"] * 65):
            self.assertEqual(self.client.post(url, json={"aliases": aliases}).status_code, 422)
        self.open.assert_not_called()
        response = self.client.post(url, json={"aliases": ["bass"]})
        self.assertEqual(response.status_code, 200)
        self.assertIn("dynamics", response.json()["bass"]["parameters"])
        self.assertEqual(self.client.get("/health").json()["loaded_instruments"], ["bass"])
        self.assertEqual(self.open.call_count, 1)

    def test_progress_remains_live_while_loading(self):
        import base64
        from concurrent.futures import ThreadPoolExecutor

        started, release = threading.Event(), threading.Event()

        def load(spec):
            started.set()
            release.wait(5)
            return Synth()

        self.open.side_effect = load
        payload = {"instrument_id": "piano", "midi_base64": base64.b64encode(ensemble()).decode()}
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.client.post, "/render", json=payload)
            try:
                self.assertTrue(started.wait(3))
                current = self.status.snapshot()
                self.assertEqual(current["phase"], "loading")
                self.assertEqual(current["active"]["aliases"], ["piano"])
                self.assertEqual([i["status"] for i in current["items"]], ["loading", "idle"])
                self.assertEqual(
                    self.client.get("/instruments").json()["piano"]["status"], "loading"
                )
                self.assertEqual(
                    self.client.post("/instruments/load", json={"aliases": ["bass"]}).status_code,
                    429,
                )
            finally:
                release.set()
            self.assertEqual(first.result().status_code, 200)
        done = self.status.snapshot()
        self.assertEqual(done["phase"], "ready")
        self.assertEqual(done["completed"], 1)
        self.assertIsNone(done["active"])
        self.assertEqual(done["activity"][0]["operation"], "/render")
        self.assertEqual(done["activity"][0]["status"], 200)
        self.assertEqual(self.open.call_count, 1)
