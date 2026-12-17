"""An editable eight-bar instrumental using only built-in voices."""

from daw.studio.models import COLORS, Clip, Effects, Marker, Note, Song, Track


def groove() -> Song:
    tracks = [
        Track(
            name="Velvet keys",
            instrument="keys",
            color=COLORS[0],
            gain_db=-3,
            pan=-0.12,
            fx=Effects(reverb=0.18),
        ),
        Track(name="Round bass", instrument="bass", color=COLORS[1], gain_db=-1),
        Track(name="Pocket kit", instrument="drums", color=COLORS[2], channel=9),
        Track(
            name="Glass pluck",
            instrument="pluck",
            color=COLORS[3],
            gain_db=-4,
            pan=0.23,
            fx=Effects(delay=0.22, reverb=0.12),
        ),
        Track(
            name="Air pad", instrument="pad", color=COLORS[4], gain_db=-9, fx=Effects(reverb=0.28)
        ),
    ]
    chords = [
        (50, 57, 60, 65, 69),
        (46, 53, 57, 62, 65),
        (53, 57, 60, 64, 67),
        (48, 55, 58, 62, 64),
    ]
    for bar in range(8):
        chord = chords[bar % 4]

        def hit(at, pitch, duration, velocity):
            return Note(start=at, pitch=pitch, length=duration, velocity=velocity)

        harmony = [
            hit(at + i * 0.012, pitch, duration, velocity - i * 3)
            for at, duration, velocity in [(0, 1.33, 84), (1.75, 0.56, 65), (2.75, 1.05, 74)]
            for i, pitch in enumerate(chord[1:])
        ]
        bass = [
            hit(at, chord[0] - 12 + interval, duration, 98)
            for at, interval, duration in [
                (0, 0, 1.2),
                (1.5, 7, 0.35),
                (2.25, 12, 0.65),
                (3.5, 7, 0.3),
            ]
        ]
        kit = [hit(at, 36, 0.3, 110) for at in [0, 1.5, 2.25]] + [
            hit(at, 38, 0.2, 92) for at in [1, 3]
        ]
        kit += [hit(i / 2 + (i % 2) * 0.045, 42, 0.12, 63 if i % 2 == 0 else 40) for i in range(8)]
        lead = [
            hit(at, chord[n] + 12, 0.28, 86)
            for at, n in [(0.5, 2), (1.25, 3), (2, 4), (3.25, 3), (3.75, 1)]
        ]
        pad = [hit(0, n, 3.95, 70) for n in chord[1:]]
        for i, (name, notes) in enumerate(
            zip(
                ["Voicing", "Pulse", "Backbeat", "Answer", "Swell"],
                [harmony, bass, kit, lead, pad],
                strict=True,
            )
        ):
            if (i == 3 and bar < 2) or (i == 4 and bar < 4):
                continue
            tracks[i].clips.append(Clip(name=name, start=bar * 4, length=4, notes=notes))
    return Song(
        name="Afterglow",
        bpm=96,
        loop_end=32,
        tracks=tracks,
        markers=[
            Marker(name="Intro", beat=0),
            Marker(name="Theme", beat=8),
            Marker(name="Lift", beat=16),
        ],
    )
