import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from pedalboard.io import AudioFile

from daw.config.files import read_config
from daw.plugins.instruments import Parameter, open_instrument
from daw.plugins.save_patch import capture_patch
from daw.render.engine import AudioEngine, InstrumentUnavailable, analyze
from daw.render.midi import InvalidRender
from daw.render.requests import RenderOptions
from tests.fixtures import Synth, ensemble, melody, settings, smf


class AudioTest(unittest.TestCase):
    def setUp(self):
        self.piano, self.bass = Synth(), Synth()
        self.loader = self.enterContext(
            patch("daw.render.engine.open_instrument", side_effect=[self.piano, self.bass])
        )
        self.engine = AudioEngine(settings())
        self.data = smf(melody())

    def test_only_load_once_and_restore_overrides(self):
        before = self.engine.catalog()
        self.assertEqual(list(before["piano"]["parameters"]), ["dynamics"])
        opts = RenderOptions(instrument_id="piano", parameters={"piano": {"dynamics": 0.25}})
        self.engine.render(self.data, opts)
        self.engine.render(self.data, RenderOptions(instrument_id="piano"))
        self.assertEqual([value for _, value in self.piano.calls], [0.25, 0.5])
        self.assertEqual(self.loader.call_count, 2)
        self.assertEqual(self.piano.reset_count, 2)
        self.assertEqual(self.bass.reset_count, 2)
        self.assertEqual(before, self.engine.catalog())

    def test_reconfigure_keeps_unrelated_warm_instruments(self):
        previous = self.engine.slots["piano"]
        updated = settings()
        del updated.instruments["bass"]
        self.engine.configure(updated)
        self.assertIs(self.engine.slots["piano"], previous)
        self.assertEqual(list(self.engine.catalog()), ["piano"])
        self.assertEqual(self.loader.call_count, 2)

    def test_bad_data_never_reaches_plugin(self):
        for opts in [
            {"instrument_id": "violin"},
            {"instrument_id": "piano", "parameters": {"bass": {}}},
            *[
                {"instrument_id": "piano", "parameters": {"piano": mapping}}
                for mapping in [
                    {"raw_state": "x"},
                    {"dynamics": 1.01},
                    {"dynamics": 0.123},
                    {"dynamics": True},
                    {"dynamics": "0.4"},
                    {"gain": 0},
                ]
            ],
        ]:
            with self.assertRaises(InvalidRender):
                self.engine.render(self.data, RenderOptions(**opts))
        with self.assertRaises(InvalidRender):
            self.engine.render(b"garbage", RenderOptions(instrument_id="piano"))
        self.assertEqual(self.piano.reset_count + self.bass.reset_count, 0)

    def test_parameter_types_and_restore_on_exception(self):
        self.assertFalse(Parameter("on", "boolean", True).accepts(1))
        self.assertFalse(Parameter("mode", "enum", "dry", choices=("dry", "wet")).accepts("other"))
        self.piano.fail = True
        opts = RenderOptions(instrument_id="piano", parameters={"piano": {"dynamics": 0.25}})
        with self.assertRaises(RuntimeError):
            self.engine.render(self.data, opts)
        self.assertEqual(self.piano.dynamics, 0.5)

    def test_same_alias_independent_parts_and_stereo_balance(self):
        parts = {
            "0": {"instrument_id": "piano", "pan": -1.0, "gain_db": -6.0},
            "1": {"instrument_id": "piano", "pan": 1.0},
        }
        wav, metrics = self.engine.render(ensemble(), RenderOptions(channels=parts, tail_seconds=0))
        self.assertEqual(self.piano.reset_count, 2)
        self.assertEqual(metrics["frames"], 44100)
        with wave.open(io.BytesIO(wav)) as header:
            self.assertEqual(
                (header.getnchannels(), header.getsampwidth(), header.getnframes()), (2, 3, 44100)
            )
        with AudioFile(io.BytesIO(wav)) as audio:
            left, right = audio.read(audio.frames)
            np.testing.assert_allclose(left, 0.5 * 10 ** (-6 / 20), atol=2e-6)
            np.testing.assert_allclose(right, 0.5, atol=2e-6)

    def test_pre_limiter_clipping_and_silence(self):
        options = RenderOptions(instrument_id="piano", gain_db=12)
        wav, metrics = self.engine.render(self.data, options)
        self.assertTrue(metrics["clipped_before_limiting"])
        self.assertAlmostEqual(metrics["pre_limiter_peak_dbfs"], 5.9794, places=3)
        self.assertAlmostEqual(metrics["peak_dbfs"], -1)
        self.assertAlmostEqual(metrics["rms_dbfs"], -1)
        self.assertEqual(metrics["crest_factor_db"], 0)
        with AudioFile(io.BytesIO(wav)) as f:
            self.assertLess(float(f.read(f.frames).max()), 0.892)
        silence = analyze(np.zeros((2, 16), np.float32), 48000, 0)
        self.assertTrue(silence["silent"])
        self.assertTrue(silence["warnings"])
        self.assertIsNone(silence["rms_dbfs"])
        json.dumps(silence, allow_nan=False)

    def test_silent_instrument_warns_even_when_the_mix_is_audible(self):
        options = RenderOptions(
            channels={"0": "piano", "1": "bass"},
            parameters={"bass": {"dynamics": 0}},
        )
        _, metrics = self.engine.render(ensemble(), options)
        self.assertFalse(metrics["silent"])
        self.assertIn("bass", metrics["warnings"][0])

    def test_degraded_catalog(self):
        with (
            patch(
                "daw.render.engine.open_instrument",
                side_effect=[self.piano, ImportError("C:/private")],
            ),
            self.assertLogs("daw.render.engine", level="ERROR"),
        ):
            engine = AudioEngine(settings())
        self.assertEqual(engine.catalog()["bass"], {"loaded": False, "parameters": {}})
        with self.assertRaises(InstrumentUnavailable):
            engine.render(self.data, RenderOptions(instrument_id="bass"))


class PatchTest(unittest.TestCase):
    def test_configuration_must_be_unambiguous(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.yaml"
            for spec in (
                "  piano: {vst3: a.vst3}\n  piano: {vst3: b.vst3}",
                "  piano: {vst3: a.dll}",
                "  piano: {vst3: a.vst3, preset: a.vstpreset, state: a.vststate}",
                "  piano: {vst3: a.vst3, fx: [{type: other}]}",
            ):
                config.with_name("instruments.yaml").write_text(
                    "instruments:\n" + spec, encoding="utf-8"
                )
                with self.subTest(spec=spec), self.assertRaises(ValueError):
                    read_config(config)

    def test_config_and_patch_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.yaml"
            config.with_name("instruments.yaml").write_text(
                "instruments:\n  piano: {vst3: piano.vst3, state: patch.vststate}\n"
            )
            cfg = read_config(config)
            plugin = Mock(is_instrument=True, raw_state=b"before")
            plugin.show_editor.side_effect = lambda: setattr(plugin, "raw_state", b"after")
            with (
                patch("daw.plugins.save_patch.read_library", return_value=cfg),
                patch("daw.plugins.instruments.VST3Plugin", return_value=plugin),
            ):
                target = capture_patch("piano")
                plugin.show_editor.assert_called_once()
                self.assertEqual(target.read_bytes(), b"after")
                with self.assertRaises(FileExistsError):
                    capture_patch("piano")
                plugin.raw_state = b"other"
                open_instrument(cfg.instruments["piano"])
                self.assertEqual(plugin.raw_state, b"after")
                spec = cfg.instruments["piano"].model_copy(
                    update={"state": None, "preset": "a.vstpreset"}
                )
                open_instrument(spec)
                plugin.load_preset.assert_called_once_with("a.vstpreset")
