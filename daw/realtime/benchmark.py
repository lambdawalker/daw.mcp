"""Reproducible, device-free timing for the live mix path."""

import json
import math
import os
from time import perf_counter

import click
import numpy as np

from daw.config.files import read_config
from daw.realtime.engine import Engine
from daw.realtime.protocol import Play
from daw.realtime.worker import Worker
from daw.studio.template import groove


def _run(pipe, settings, setup, folder, song, ports):
    """Use the same mixer and dedicated VST processes as the live host."""
    os.environ.pop("DAW_API_TOKEN", None)
    frames, seconds = setup
    engine = Engine(settings, frames, ports=ports)
    engine.update(song)
    pipe.send_bytes(b"ready")
    engine.control(Play(action="play", beat=0, loop=True))
    budget = 1000 * frames / settings.sample_rate
    # Measure the complete block DSP and stereo layout, excluding plugin loading,
    # speaker writes and WebSocket transport. No pacing sleeps in this benchmark.
    elapsed = np.empty(math.ceil(1000 * seconds / budget))
    for i in range(len(elapsed)):
        before = perf_counter()
        np.ascontiguousarray(engine.block().T)
        elapsed[i] = (perf_counter() - before) * 1000
    stats = {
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
    pipe.send_bytes(json.dumps(stats, allow_nan=False).encode())


def measure(settings, song, frames, seconds):
    started = perf_counter()
    worker = Worker(settings, (frames, seconds), None, song, target=_run)
    try:
        if (
            not worker.pipe.poll(settings.render_timeout_seconds)
            or worker.pipe.recv_bytes(16) != b"ready"
        ):
            raise click.ClickException("Live instrument startup timed out.")
        startup = perf_counter() - started
        if not worker.pipe.poll(settings.render_timeout_seconds + seconds):
            raise click.ClickException("Live benchmark timed out.")
        return {**json.loads(worker.pipe.recv_bytes(4096)), "startup": startup}
    except (EOFError, OSError, ValueError):
        raise click.ClickException("Live benchmark failed. Check the selected VSTs.") from None
    finally:
        worker.close()


def row(stats):
    return (
        "{frames:>6d} {startup:>9.3f} {budget:>8.3f} {mean:>8.3f} {p95:>8.3f} "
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
    click.echo("Frames  Start(s)   Budget     Mean      P95      P99    Worst   Late/Total")
    for size in frames or (64, 128, 256, 512, 1024):
        click.echo(row(measure(settings, song, int(size), seconds)))


if __name__ == "__main__":
    main()
