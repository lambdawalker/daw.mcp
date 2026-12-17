"""On-demand loading. A warm VST stays on the main thread of its owning process."""

import logging
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from daw.config.models import Settings
from daw.config.parallel import check_limits
from daw.render.midi import InvalidRender
from daw.render.requests import RenderOptions
from daw.render.worker import RenderWorker, WorkerUnavailable

log = logging.getLogger(__name__)


class RenderPool:
    def __init__(self, settings: Settings, report):
        self._lock = threading.Lock()
        self._owners: dict[str, RenderWorker] = {}
        self._report = report
        self.alive = True
        self.settings = settings
        self._entries = self._idle(settings)

    @staticmethod
    def _idle(settings: Settings) -> dict:
        return {
            a: {
                "status": "idle",
                "loaded": False,
                "parameters": {},
                **(spec._configured.public() if spec._configured else {}),
            }
            for a, spec in settings.instruments.items()
        }

    @property
    def catalog(self):
        # Replace whole entries so health checks never wait for a plugin load.
        return self._entries.copy()

    def _publish(self, alias, status, error="", metadata=None):
        self._entries[alias] = {
            **self._entries[alias],
            "status": status,
            "loaded": status == "ready",
            "parameters": metadata["parameters"] if metadata else {},
        }
        self._report(alias, status, error)

    def _scoped(self, names):
        return self.settings.model_copy(
            update={
                "instruments": {a: self.settings.instruments[a] for a in names},
                "disabled_instruments": {},
            }
        )

    def configure(self, settings: Settings):
        """Drop removed or changed slots. Never instantiate a plugin on a config read."""
        with self._lock:
            previous, self.settings = self.settings, settings
            # Limits and mix settings belong to the host. Preserve both warm
            # workers and failed-load diagnostics when only those changed.
            if settings.same_instruments_as(previous):
                return
            self._entries = self._idle(settings)
            owners = {}
            for worker in set(self._owners.values()):
                keep = [
                    a
                    for a, w in self._owners.items()
                    if w is worker
                    and worker.alive
                    and previous.sample_rate == settings.sample_rate
                    and previous.instruments[a] == settings.instruments.get(a)
                ]
                if not keep:
                    worker.close()
                    continue
                try:
                    if set(worker.settings.instruments) != set(keep):
                        worker.configure(self._scoped(keep))
                    for alias in keep:
                        owners[alias] = worker
                        self._publish(alias, "ready", metadata=worker.catalog[alias])
                except (OSError, WorkerUnavailable):
                    worker.close()
                    for alias in keep:
                        self._publish(alias, "failed", "Worker stopped during configuration.")
            self._owners = owners

    def _load_group(self, worker, names, waiting, deadline):
        # Each lane exclusively commands one process. Pull the next alias when free.
        while True:
            try:
                alias = waiting.popleft()
            except IndexError:
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                self._publish(alias, "failed", "Load deadline exceeded.")
                continue
            self._publish(alias, "loading")
            try:
                target = self._scoped([*names, alias])
                target.render_timeout_seconds = remaining
                if worker is None:
                    worker = RenderWorker(target)
                else:
                    worker.configure(target)
                if worker.catalog[alias]["loaded"]:
                    names.append(alias)
                    self._publish(alias, "ready", metadata=worker.catalog[alias])
                else:
                    self._publish(
                        alias, "failed", "Check the plugin, patch and license. See the host log."
                    )
            except (OSError, EOFError, ValueError, RuntimeError, WorkerUnavailable) as exc:
                log.exception("Worker failed while loading %s", alias)
                reason = "Timed out" if isinstance(exc, TimeoutError) else "Worker stopped"
                self._publish(alias, "failed", reason + " while loading the instrument.")
                if worker:
                    worker.close()
                    worker = None
                for name in names:
                    self._publish(name, "failed", f"Worker stopped while loading {alias}.")
                names = []
        if not names and worker:
            worker.close()
        return {name: worker for name in names}

    def _ensure(self, aliases, deadline):
        if not self.alive:
            raise WorkerUnavailable
        if aliases - self.settings.instruments.keys():
            raise InvalidRender("Unknown instrument")
        groups = {}
        for name, worker in self._owners.copy().items():
            if worker.alive:
                groups.setdefault(worker, []).append(name)
            else:
                del self._owners[name]
                self._publish(name, "failed", "Worker stopped.")
        waiting = deque(
            a for a in self.settings.instruments if a in aliases and a not in self._owners
        )
        if waiting:
            for name in waiting:
                self._publish(name, "queued")
            limit = self.settings.parallel_loads or check_limits()["auto"]
            lanes = [(None, []) for _ in range(limit - len(groups))]
            lanes.extend(sorted(groups.items(), key=lambda pair: len(pair[1])))
            count = min(limit, len(waiting))
            with ThreadPoolExecutor(max_workers=count, thread_name_prefix="load") as executor:
                jobs = []
                for worker, names in lanes[:count]:
                    for alias in names:
                        del self._owners[alias]
                    jobs.append(executor.submit(self._load_group, worker, names, waiting, deadline))
                for job in jobs:
                    self._owners.update(job.result())
        if monotonic() >= deadline:
            raise TimeoutError("Instrument loading timed out")
        if aliases - self._owners.keys():
            raise WorkerUnavailable

    def load(self, aliases):
        with self._lock:
            self._ensure(set(aliases), monotonic() + self.settings.render_timeout_seconds)
            return {alias: self._entries[alias] for alias in aliases}

    def render(self, data: bytes, options: RenderOptions):
        from daw.plugins.instruments import Parameter, validate_values
        from daw.render.engine import mix_score, prepare_score

        with self._lock:
            deadline = monotonic() + self.settings.render_timeout_seconds
            score = prepare_score(data, options, self.settings)
            # Empty MIDI routes don't require their instruments.
            needed = {p.instrument_id for p, _ in score.parts} | options.parameters.keys()
            self._ensure(needed, deadline)
            for alias, values in options.parameters.items():
                parameters = self._entries[alias]["parameters"]
                validate_values({n: Parameter(**v) for n, v in parameters.items()}, values)

            def synthesize(alias, messages):
                return self._synthesize(
                    alias, messages, options.parameters.get(alias, {}), score.frames, deadline
                )

            return mix_score(score, self.settings, synthesize)

    def render_project(self, song, options, read_audio):
        from daw.plugins.instruments import Parameter, validate_values
        from daw.studio.bounce import arrange, mix

        with self._lock:
            deadline = monotonic() + self.settings.render_timeout_seconds
            plan = arrange(song, options, self.settings)
            vst = [part for part in plan.parts if part.track.alias and part.midi]
            self._ensure({part.track.alias for part in vst}, deadline)
            for part in vst:
                parameters = self._entries[part.track.alias]["parameters"]
                validate_values(
                    {n: Parameter(**v) for n, v in parameters.items()}, part.track.parameters
                )
            used = set()

            def track_audio(alias, messages, parameters, frames, deadline):
                # The first track has the warm slot. A second track using the
                # same sampler must never inherit its voices or controller history.
                fresh = alias in used and self.settings.instruments[alias]._configured is not None
                used.add(alias)
                return self._synthesize(alias, messages, parameters, frames, deadline, fresh=fresh)

            return mix(song, plan, self.settings, track_audio, read_audio, deadline)

    def _synthesize(self, alias, messages, parameters, frames, deadline, *, fresh=False):
        worker = self._owners[alias]
        try:
            return worker.synthesize(alias, messages, parameters, frames, deadline, fresh=fresh)
        except (TimeoutError, WorkerUnavailable):
            for name, owner in self._owners.items():
                if owner is worker:
                    self._publish(name, "failed", "Render worker stopped. Reload the instrument.")
            raise

    def close(self):
        with self._lock:
            self.alive = False
            for worker in set(self._owners.values()):
                worker.close()
            self._owners.clear()
