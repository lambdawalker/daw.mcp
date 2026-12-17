"""Render selected regions or isolated stems on the same admission slot as /render."""

from dataclasses import dataclass
from time import monotonic

import numpy as np
import pedalboard as pb

from daw.config.models import Settings
from daw.render.engine import SILENCE_PEAK, dbfs, finish_mix, peak
from daw.render.midi import Event
from daw.studio.media import place
from daw.studio.models import Bounce, ProjectError, Song, Track
from daw.studio.sequence import messages
from daw.studio.synth import synthesize


@dataclass
class Part:
    track: Track
    midi: list[Event]


@dataclass
class Plan:
    start: float
    end: float
    frames: int
    parts: list[Part]


def arrange(song: Song, options: Bounce, settings: Settings) -> Plan:
    seconds = 60 / song.bpm
    start = options.start
    end = options.end if options.end is not None else song.end
    tail = settings.default_tail_seconds if options.tail_seconds is None else options.tail_seconds
    duration = (end - start) * seconds + tail
    frames = round(duration * settings.sample_rate)
    if (
        tail > settings.max_tail_seconds
        or duration > settings.max_duration_seconds
        or frames > settings.max_duration_seconds * settings.sample_rate
    ):
        raise ProjectError(
            "Range including tail exceeds host limits. Choose a shorter range or adjust Settings."
        )
    if end <= start or frames < 3:
        raise ProjectError("Choose a nonempty range")
    solo = any(t.solo for t in song.tracks)
    if options.track and not any(t.id == options.track for t in song.tracks):
        raise ProjectError("Unknown stem track")
    parts = []
    count = 0
    for track in song.tracks:
        if options.track:
            if track.id != options.track:
                continue
        elif track.mute or (solo and not track.solo):
            continue
        if not any(c.start < end and c.start + c.length > start for c in track.clips):
            continue
        if track.alias and track.alias not in settings.instruments:
            raise ProjectError(
                f"Instrument {track.alias} is unavailable. Select an enabled instrument."
            )
        midi = []
        for beat, _, message in messages(track, start, end):
            at = beat * seconds
            if len(midi) >= 100 and midi[-100][1] == at:
                raise ProjectError("Too many simultaneous events on a track")
            midi.append((message, at))
        count += len(midi)
        if midi or track.instrument == "audio":
            parts.append(Part(track, midi))
    if count > settings.max_events or len(parts) > settings.max_parts:
        raise ProjectError("Arrangement exceeds the host event or part limit")
    if not parts:
        raise ProjectError("No audible clips in the selected range")
    return Plan(start, end, frames, parts)


def effects(track, rate, seconds):
    fx = track.fx
    chain = []
    for kind, freq, gain in (
        (pb.LowShelfFilter, 160, fx.low_db),
        (pb.PeakFilter, 1100, fx.mid_db),
        (pb.HighShelfFilter, min(6400, rate * 0.4), fx.high_db),
    ):
        if gain:
            chain.append(kind(cutoff_frequency_hz=freq, gain_db=gain))
    if fx.compression:
        chain.append(
            pb.Compressor(
                threshold_db=-12 - 18 * fx.compression,
                ratio=1 + 7 * fx.compression,
                attack_ms=8,
                release_ms=120,
            )
        )
    if fx.delay:
        chain.append(pb.Delay(delay_seconds=seconds * 0.75, feedback=0.32, mix=fx.delay * 0.6))
    if fx.reverb:
        chain.append(
            pb.Reverb(room_size=0.65, wet_level=fx.reverb * 0.45, dry_level=1 - fx.reverb * 0.42)
        )
    return pb.Pedalboard(chain)


def process(audio, track, rate, seconds, start):
    chain = effects(track, rate, seconds)
    if len(chain):
        audio = chain(audio, rate)
    if track.automation:
        beats = [p.beat for p in track.automation]
        db = [p.gain_db for p in track.automation]
        for first in range(0, audio.shape[1], 65536):
            section = audio[:, first : first + 65536]
            position = start + (first + np.arange(section.shape[1])) / (rate * seconds)
            section *= 10 ** (np.interp(position, beats, db) / 20)
    gain = 10 ** (track.gain_db / 20)
    audio[0] *= gain * (1 - max(0, track.pan))
    audio[1] *= gain * (1 + min(0, track.pan))
    return audio


def mix(song, plan, settings, vst, read_audio, deadline):
    seconds = 60 / song.bpm
    rate = settings.sample_rate
    output = np.zeros((2, plan.frames), dtype=np.float32)
    meters = {}
    silent = []
    for part in plan.parts:
        if monotonic() >= deadline:
            raise TimeoutError
        track = part.track
        if track.instrument == "audio":
            audio = np.zeros_like(output)
            for clip in track.clips:
                if clip.start < plan.end and clip.start + clip.length > plan.start:
                    if monotonic() >= deadline:
                        raise TimeoutError
                    place(
                        audio, read_audio(clip.audio_id), clip, plan.start, plan.end, seconds, rate
                    )
        elif track.alias:
            audio = vst(track.alias, part.midi, track.parameters, plan.frames, deadline)
        else:
            audio = synthesize(track, plan.frames, rate, plan.start, plan.end, seconds, deadline)
        audio = process(audio, track, rate, seconds, plan.start)
        level = peak(audio)
        meters[track.id] = dbfs(level)
        if level < SILENCE_PEAK:
            silent.append(track.id)
        output += audio
        del audio
    output *= 10 ** (song.master_db / 20)
    wav, metrics = finish_mix(output, settings, silent)
    metrics["track_peak_dbfs"] = meters
    if monotonic() >= deadline:
        raise TimeoutError
    return wav, metrics
