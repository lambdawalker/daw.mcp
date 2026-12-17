"""One spawned process per armed Studio. No server, disk polling or HTTP on the audio path."""

import json
import math
import multiprocessing
import os
from contextlib import nullcontext, suppress
from dataclasses import asdict
from time import monotonic

import numpy as np

from daw.realtime.device import speakers
from daw.realtime.engine import Engine
from daw.render.midi import InvalidRender
from daw.studio.models import ProjectError
from daw.studio.store import Studio


def send(pipe, **data):
    pipe.send_bytes(json.dumps(data, allow_nan=False, separators=(",", ":")).encode())


def publish_controls(pipe, engine, published):
    """Reuse the live instance's exposed controls instead of loading another copy for inspection."""
    for channel in engine.channels.values():
        alias = channel.track.alias
        if alias and alias not in published:
            parameters = {k: asdict(v) for k, v in channel.source.slot.schema.items()}
            data = json.dumps(
                {"type": "controls", "alias": alias, "parameters": parameters}, allow_nan=False
            ).encode()
            if len(data) <= 4 * 1024**2:
                pipe.send_bytes(data)
            published.add(alias)


def stream(pipe, settings, setup, folder, song):
    store = Studio(folder)
    engine = Engine(settings, setup.frames, lambda key: store.audio(True, setup.project, key))
    engine.update(song)
    revision = setup.revision
    rate = settings.sample_rate
    budget = setup.frames / rate
    browser = setup.output == "browser"
    # Limit the web client to about 32 ms of lookahead. Only consumption by
    # the audio worklet grants more credit. A suspended tab cannot build a backlog.
    window = max(3, math.ceil(0.032 / budget))
    credits = window
    late = underruns = blocks = 0
    elapsed = 0.0
    with nullcontext() if browser else speakers(setup.device, rate, setup.frames) as output:
        send(
            pipe,
            type="ready",
            rate=rate,
            frames=setup.frames,
            revision=revision,
            window=window if browser else 0,
            latency=None if browser else round(1000 * output.latency, 2),
        )
        published = set()
        publish_controls(pipe, engine, published)
        last = monotonic()
        while True:
            if browser and credits == 0:
                pipe.poll(0.05)
            for _ in range(128):
                if not pipe.poll():
                    break
                # Only the parent process sends commands, validated before forwarding.
                cmd = pipe.recv()
                if cmd is None:
                    return
                if isinstance(cmd, tuple):
                    revision, song = cmd
                    engine.update(song)
                    publish_controls(pipe, engine, published)
                elif cmd.action == "consumed":
                    credits = min(window, credits + cmd.blocks)
                else:
                    engine.control(cmd)
            if not browser or credits:
                started = monotonic()
                audio = np.ascontiguousarray(engine.block().T)
                duration = monotonic() - started
                elapsed += duration
                late += int(duration > budget)
                blocks += 1
                if browser:
                    pipe.send_bytes(b"\0" + audio.tobytes())
                    credits -= 1
                else:
                    underruns += int(output.write(audio))
            now = monotonic()
            if now - last >= 0.075:
                send(
                    pipe,
                    type="status",
                    revision=revision,
                    playing=engine.playing,
                    beat=engine.beat,
                    load=round(100 * elapsed / (max(1, blocks) * budget), 1),
                    late=late,
                    underruns=underruns,
                    **engine.meters(),
                )
                last = now
                elapsed = blocks = 0


def serve(pipe, *args):
    os.environ.pop("DAW_API_TOKEN", None)
    with pipe, suppress(EOFError, BrokenPipeError, ConnectionError):
        try:
            stream(pipe, *args)
        except (ProjectError, InvalidRender) as exc:
            send(pipe, type="error", detail=str(exc))
        except (EOFError, BrokenPipeError, ConnectionError):
            return
        except Exception:
            send(
                pipe,
                type="error",
                detail="Real-time processing failed. Check the instrument and audio device.",
            )


class Worker:
    def __init__(self, settings, setup, folder, song):
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.process = ctx.Process(
            target=serve, args=(child, settings, setup, folder, song), daemon=True
        )
        try:
            self.process.start()
        except BaseException:
            self.pipe.close()
            raise
        finally:
            child.close()

    def close(self):
        # A stalled or failed third-party plugin must never hold the server open.
        self.pipe.close()
        self.process.join(0.35)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(2)
        self.process.close()
