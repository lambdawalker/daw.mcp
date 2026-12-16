import unittest

from mido import Message, MetaMessage
from pydantic import ValidationError

from daw.render.midi import InvalidRender, parse_midi
from daw.render.requests import RenderOptions
from tests.fixtures import ensemble, melody, settings, smf


class MidiTest(unittest.TestCase):
    def parse(self, data, **options):
        return parse_midi(data, RenderOptions(**options), settings())

    def test_tempo_merge_and_trailing_rest(self):
        score = self.parse(ensemble(), channels={"0": "piano", "1": "bass"}, tail_seconds=0.5)
        self.assertEqual(score.frames, 66150)
        self.assertEqual([t for _, t in score.parts[0][1]], [0.0, 0.75])
        self.assertEqual([t for _, t in score.parts[1][1]], [0.125, 0.125, 1.0])
        score = self.parse(ensemble(), instrument_id="piano", channel=0, tail_seconds=0)
        self.assertEqual(score.frames, 44100)
        self.assertEqual([m[0] for m, _ in score.parts[0][1]], [0x90, 0x80])

    def test_track_identity_on_shared_channel_and_unselected_tempo(self):
        data = smf(melody(3), [MetaMessage("set_tempo", tempo=250_000, time=240), *melody(3)])
        score = self.parse(data, tracks={"0": "piano", "1": "bass"})
        self.assertEqual([t for _, t in score.parts[0][1]], [0.0, 0.375])
        self.assertEqual([t for _, t in score.parts[1][1]], [0.25, 0.5])
        selected = self.parse(data, tracks={"0": "piano"})
        self.assertEqual(selected.parts, score.parts[:1])

    def test_all_channel_messages_keep_bytes_and_order(self):
        track = [
            Message("program_change", program=8),
            Message("control_change", control=11, value=111),
            Message("note_on", note=17, velocity=1),
            Message("note_on", note=61, velocity=105, time=120),
            Message("pitchwheel", pitch=-258, time=120),
            Message("aftertouch", value=101, time=120),
            Message("polytouch", note=61, value=108, time=120),
            Message("note_on", note=17, velocity=0),
            Message("note_off", note=61),
        ]
        score = self.parse(smf(track), instrument_id="piano")
        self.assertEqual(
            score.parts[0][1],
            list(
                zip(
                    [bytes(m.bytes()) for m in track],
                    [0, 0, 0, 0.125, 0.25, 0.375, 0.5, 0.5, 0.5],
                    strict=True,
                )
            ),
        )

    def test_rejects_invalid_files_and_timeline_before_render(self):
        data = smf(melody())
        for invalid in [
            b"",
            b"not midi",
            data[:-1],
            data + b"x",
            data[:9] + b"\x02" + data[10:],  # type 2
            data[:12] + b"\xe7\x28" + data[14:],  # SMPTE
            data[:22] + b"\x80" * 5 + data[27:],
            smf([MetaMessage("set_tempo", tempo=0), *melody()]),
            smf([*melody(), MetaMessage("end_of_track", time=0x0FFFFFFF)]),
            smf([Message("sysex", data=[1, 2, 3]), *melody()]),
        ]:
            with self.subTest(invalid=invalid[:32]), self.assertRaises(InvalidRender):
                self.parse(invalid, instrument_id="piano")

    def test_simultaneous_messages_are_bounded_per_route(self):
        controls = [Message("control_change", control=i, value=60) for i in range(100)]
        data = smf(controls, melody(1))
        self.parse(data, channels={"0": "piano", "1": "bass"})
        with self.assertRaisesRegex(InvalidRender, "simultaneous"):
            self.parse(data, instrument_id="piano")

    def test_limits_and_empty_routes(self):
        for limits, options in [
            ({"max_events": 2}, {"instrument_id": "piano"}),
            ({"max_midi_bytes": 10}, {"instrument_id": "piano"}),
            ({"max_duration_seconds": 1.0}, {"instrument_id": "piano", "tail_seconds": 0.01}),
            ({"max_parts": 1}, {"tracks": {"0": "bass", "1": "piano"}}),
            ({}, {"instrument_id": "bass", "tail_seconds": 5.1}),
            ({}, {"tracks": {"3": "piano"}}),
            ({}, {"channels": {"8": "piano"}}),
        ]:
            with self.subTest(options=options), self.assertRaises(InvalidRender):
                parse_midi(ensemble(), RenderOptions(**options), settings(**limits))

    def test_strict_options(self):
        for values in [
            {},
            {"instrument_id": "../bad"},
            {"instrument_id": "piano", "output": "x.wav"},
            {"instrument_id": "piano", "channel": True},
            {"channels": {"01": "piano"}},
            {"channels": {"16": "piano"}},
            {"channels": {"1": {"instrument_id": "bass", "pan": 2}}},
            {"tracks": {}},
            {"instrument_id": "bass", "tracks": {"0": "bass"}},
            {"instrument_id": "bass", "tail_seconds": float("nan")},
            {"instrument_id": "bass", "gain_db": "1"},
            {"tracks": {"1": "bass"}, "channel": 2},
        ]:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                RenderOptions.model_validate(values)
