"""Load local Studio tracks off the mixer, even when the load limit is one."""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from time import monotonic

from daw.realtime.parallel import open_remote, read_schema
from daw.studio.limits import check_live


@dataclass
class TrackLoad:
    """Private parent-to-mixer message. The audio pipes were passed at spawn."""

    track: str
    alias: str
    state: str
    port: int | None = None
    controls: dict | None = None


@dataclass
class AudioPort:
    index: int
    end: Connection
    lock: threading.Lock = field(default_factory=threading.Lock)
    process: BaseProcess | None = None


@dataclass
class Job:
    alias: str
    values: dict
    port: AudioPort
    ready: bool = False


class LiveLoads:
    """Bound concurrent opens, not the number of playable tracks.

    Each live VST keeps its own main thread and audio pipe. Sending the next
    load to an already playing owner would stall every block that needs it.
    Only the host spawns processes, so closing Studio can reap hung plugins.
    """

    def __init__(self, ctx, owner, settings, frames, limit, mixer, ends):
        self.ctx, self.owner = ctx, owner
        self.settings, self.frames = settings, frames
        self.mixer = mixer
        self.ports = [AudioPort(i, end) for i, end in enumerate(ends)]
        self.pool = ThreadPoolExecutor(limit, thread_name_prefix="live-vst")
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.jobs = {}

    def update(self, song, revision=None):
        check_live(song, self.settings)
        with self.lock:
            if self.stopped.is_set():
                raise EOFError
            # Send revisions and load results in one order. A late result
            # cannot attach to a replacement, even after undo restores its ID.
            if revision is not None:
                self.mixer.send((revision, song))
            old, self.jobs = self.jobs, {}
            needed = []
            free = {port.index: port for port in self.ports}
            for track in song.tracks:
                if not track.alias:
                    continue
                job = old.get(track.id)
                if (
                    job
                    and job.alias == track.alias
                    and (job.ready or job.values == track.parameters)
                ):
                    self.jobs[track.id] = job
                    del free[job.port.index]
                elif track.alias in self.settings.instruments:
                    needed.append(track)
                else:
                    self.mixer.send(TrackLoad(track.id, track.alias, "missing"))
            for track in needed:
                _, port = free.popitem()
                job = self.jobs[track.id] = Job(track.alias, track.parameters, port)
                self.pool.submit(self.load, track, job)

    def send(self, message):
        if isinstance(message, tuple):
            revision, song = message
            self.update(song, revision)
        else:
            with self.lock:
                self.mixer.send(message)

    def current(self, track, job):
        return not self.stopped.is_set() and self.jobs.get(track.id) is job

    def report(self, track, job, state, controls=None):
        with self.lock:
            if not self.current(track, job):
                return False
            self.mixer.send(TrackLoad(track.id, track.alias, state, job.port.index, controls))
            job.ready = state == "ready"
            return True

    def load(self, track, job):
        port = job.port
        with port.lock:
            if not self.report(track, job, "loading"):
                return
            # A replaced voice exits on the mixer's ordered drop command.
            # Never let two owners read from the same audio pipe.
            if port.process:
                port.process.join(2)
                if port.process.is_alive():
                    self.report(track, job, "failed")
                    return
                port.process.close()
                port.process = None
            try:
                deadline = monotonic() + self.settings.render_timeout_seconds
                # Keep the startup exchange separate from reusable audio pipes.
                # A crash or timeout during load can't leave stale audio commands.
                control, child = self.ctx.Pipe()
                with control:
                    with child:
                        proc = self.ctx.Process(
                            target=self.owner, args=((child, port.end),), daemon=True
                        )
                        proc.start()
                        port.process = proc
                    open_remote(control, track, self.settings, self.frames)
                    while not control.poll(0.05):
                        with self.lock:
                            if not self.current(track, job):
                                return
                        if monotonic() >= deadline:
                            raise TimeoutError
                    self.report(track, job, "ready", read_schema(control))
            except (EOFError, OSError, ValueError, RuntimeError):
                self.report(track, job, "failed")
            finally:
                if port.process and not job.ready:
                    if port.process.is_alive():
                        port.process.kill()
                    port.process.join(2)
                    port.process.close()
                    port.process = None

    @property
    def owners(self):
        return [p.process for p in self.ports if p.process]

    def close(self):
        self.stopped.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
        return self.owners
