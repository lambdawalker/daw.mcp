"""Reproducible, device-free timing for the live mix path."""

import math
from time import perf_counter

import click
import numpy as np

from daw.config.files import read_config
from daw.realtime.engine import Engine
from daw.realtime.protocol import Play
from daw.studio.template import groove


def measure(settings, song, frames, seconds):
    engine = Engine(settings, frames)
    engine.update(song)
    engine.control(Play(action="play", beat=0, loop=True))
    budget = 1000 * frames / settings.sample_rate
    # Measure the complete block DSP and stereo layout, excluding plugin loading,
    # speaker writes and WebSocket transport. No pacing sleeps in this benchmark.
    elapsed = np.empty(math.ceil(1000 * seconds / budget))
    for i in range(len(elapsed)):
        before = perf_counter()
        np.ascontiguousarray(engine.block().T)
        elapsed[i] = (perf_counter() - before) * 1000
    return {
        "frames": frames,
        "budget": budget,
        "mean": float(elapsed.mean()),
        "p95": float(np.percentile(elapsed, 95)),
        "p99": float(np.percentile(elapsed, 99)),
        "worst": float(elapsed.max()),
        "late": int(np.count_nonzero(elapsed > budget)),
        "blocks": len(elapsed),
        "peak": engine.meters()["peak"],
    }


def row(stats):
    return (
        "{frames:>6d} {budget:>8.3f} {mean:>8.3f} {p95:>8.3f} "
        "{p99:>8.3f} {worst:>8.3f} {late:>6d}/{blocks:<6d}"
    ).format(**stats)


@click.command()
@click.option("--seconds", type=click.IntRange(1, 120), default=20, show_default=True)
@click.option(
    "--rate",
    type=click.IntRange(8000, 96000),
    default=None,
    help="Override host sample rate for this benchmark.",
)
@click.option(
    "--alias", multiple=True, help="Replace each successive demo track with an enabled VST3 alias."
)
@click.option(
    "--frames",
    type=click.Choice(["64", "128", "256", "512", "1024"]),
    multiple=True,
    help="One or more block sizes. Defaults to all five.",
)
def main(seconds, rate, alias, frames):
    settings = read_config()
    if rate:
        settings.sample_rate = rate
    song = groove()
    if len(alias) > len(song.tracks) or set(alias) - settings.instruments.keys():
        raise click.UsageError("Choose up to five enabled aliases.")
    for index, name in enumerate(alias):
        song.tracks[index].instrument = "vst:" + name
    click.echo(f"Afterglow · {settings.sample_rate} Hz · {seconds} s · {len(alias)} VST3 tracks")
    click.echo("Block DSP time in ms, excluding device and network latency")
    click.echo("Frames   Budget     Mean      P95      P99    Worst   Late/Total")
    for size in frames or (64, 128, 256, 512, 1024):
        click.echo(row(measure(settings, song, int(size), seconds)))


if __name__ == "__main__":
    main()
