"""A mixer and its process-owned VSTs. No server or disk polling on the audio path."""

import json
import math
import multiprocessing
import os
import threading
from contextlib import nullcontext, suppress
from time import monotonic

import numpy as np

from daw.config.parallel import check_limits
from daw.realtime.device import speakers
from daw.realtime.engine import Engine
from daw.realtime.parallel import LoadFailure, serve_instruments
from daw.render.midi import InvalidRender
from daw.studio.limits import ArrangementLimit, check_live
from daw.studio.models import ProjectError
from daw.studio.store import Studio


def send(pipe, **data):
    pipe.send_bytes(json.dumps(data, allow_nan=False, separators=(",", ":")).encode())


def publish_controls(pipe, channel):
    """Reuse the live instance's exposed controls instead of loading another copy for inspection."""
    parameters = channel.source.parameters
    data = json.dumps(
        {"type": "controls", "alias": channel.track.alias, "parameters": parameters},
        allow_nan=False,
    ).encode()
    if len(data) <= 4 * 1024**2:
        pipe.send_bytes(data)


def stream(pipe, settings, setup, folder, song, ports=()):
    store = Studio(folder)
    engine = Engine(
        settings, setup.frames, lambda key: store.audio(True, setup.project, key), ports=ports
    )
    revision = setup.revision
    published = set()

    def progress(track, channel):
        # Each track owns an instance. Only the parameter schema is shared by alias.
        send(
            pipe,
            type="instrument",
            revision=revision,
            track=track.id,
            alias=track.alias,
            state="ready" if channel is not None else "loading",
        )
        if channel is not None and track.alias not in published:
            publish_controls(pipe, channel)
            published.add(track.alias)

    engine.update(song, on_load=progress)
    rate = settings.sample_rate
    budget = setup.frames / rate
    browser = setup.output == "browser"
    # Reserve two whole blocks for the worker round trip in addition to the
    # jitter buffer. Only worklet consumption grants more credit.
    window = math.ceil(0.036 / budget) + 2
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
                    engine.update(song, on_load=progress)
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
        except ArrangementLimit as exc:
            send(pipe, type="error", detail=str(exc), limits=exc.limits)
        except LoadFailure as exc:
            send(pipe, type="error", detail=str(exc), track=exc.track, alias=exc.alias)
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
    """The host owns all children so a hung loader can be stopped with the mixer."""

    def __init__(self, settings, setup, folder, song, *, target=serve, owner=serve_instruments):
        self.ctx = multiprocessing.get_context("spawn")
        self.pipe, child = self.ctx.Pipe()
        self._lock = threading.Lock()
        self._owner = owner
        self._settings = settings
        self._owners = []
        self._previous = {}
        self._ends = []
        self._closed = False
        self.process = None
        limit = min(settings.max_parts, settings.parallel_loads or check_limits()["auto"])
        ports = []
        try:
            # Pass private pipes at spawn time. Start owners lazily when a batch
            # actually needs them, including batches added after project open.
            if settings.instruments and limit > 1:
                for _ in range(limit):
                    port, end = self.ctx.Pipe()
                    ports.append(port)
                    self._ends.append(end)
            self._provision(song)
            process = self.ctx.Process(
                target=target, args=(child, settings, setup, folder, song, ports), daemon=True
            )
            process.start()
            self.process = process
        except BaseException:
            self.close()
            raise
        finally:
            child.close()
            for port in ports:
                port.close()

    def _provision(self, song):
        if not self._ends:
            return
        routes = {t.id: t.alias for t in song.tracks if t.alias}
        new = sum(self._previous.get(key) != alias for key, alias in routes.items())
        self._previous = routes
        if new < 2:
            return
        # Reject oversized revisions before allocating processes for their VSTs.
        check_live(song, self._settings)
        if not set(routes.values()) <= self._settings.instruments.keys():
            raise ProjectError("A live instrument is unavailable. Choose an enabled sound.")
        for end in self._ends[len(self._owners) : new]:
            process = self.ctx.Process(target=self._owner, args=(end,), daemon=True)
            process.start()
            self._owners.append(process)
            end.close()

    def send(self, message):
        # Both the local revision command and the agent's packet request end
        # with a song snapshot when an edit changes the graph.
        if isinstance(message, tuple) and message[-1] is not None:
            with self._lock:
                if self._closed:
                    raise EOFError
                self._provision(message[-1])
        self.pipe.send(message)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.pipe.close()
            for end in self._ends:
                end.close()
        processes = ([self.process] if self.process else []) + self._owners
        # All children share one grace period, even when several plugins hang.
        deadline = monotonic() + 0.35
        for process in processes:
            process.join(max(0, deadline - monotonic()))
            if process.is_alive():
                process.kill()
        for process in processes:
            process.join(2)
            process.close()
