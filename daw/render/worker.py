"""Private, single-owner process for native code. No network listener or shared queue."""

import json
import logging
import multiprocessing
import os
from multiprocessing.connection import Connection
from threading import Lock
from time import monotonic

from daw.config.models import Settings
from daw.render.midi import InvalidRender
from daw.render.requests import RenderOptions

log = logging.getLogger(__name__)


class WorkerUnavailable(Exception):
    pass


def _serve(pipe: Connection, settings: Settings, inspect_alias: str | None) -> None:
    os.environ.pop("DAW_API_TOKEN", None)
    from daw.render.engine import AudioEngine, InstrumentUnavailable, Slot

    def reply(status: int, data: object) -> None:
        pipe.send_bytes(json.dumps([status, data], allow_nan=False).encode())

    engine = AudioEngine(settings)
    catalog = engine.catalog()
    if inspect_alias and inspect_alias in engine.slots:
        from daw.plugins.inventory import native_metadata

        catalog[inspect_alias]["metadata"] = native_metadata(engine.slots[inspect_alias].plugin)
    reply(200, catalog)
    while True:
        try:
            # Only the host sends Python objects on this private pipe.
            request = pipe.recv()
        except (EOFError, OSError):
            return
        if isinstance(request, Settings):
            engine.configure(request)
            reply(200, engine.catalog())
            continue
        try:
            if len(request) == 5:
                # The pool already validated the entire score. Keep native state,
                # reset and synthesis on this same process's main thread.
                import numpy as np

                alias, messages, values, frames, fresh = request
                slot = (
                    Slot.load(engine.settings.instruments[alias], engine.settings.sample_rate)
                    if fresh
                    else engine.slots[alias]
                )
                slot.reset()
                audio = slot.synthesize(messages, values, frames, engine.settings.sample_rate)
                reply(200, None)
                pipe.send_bytes(memoryview(np.ascontiguousarray(audio, dtype=np.float32)).cast("B"))
                del audio, slot
                continue
            wav, metrics = engine.render(*request)
        except InvalidRender as exc:
            reply(422, str(exc))
        except InstrumentUnavailable:
            reply(503, None)
        except Exception:
            log.exception("Render failed. Retiring native worker with uncertain state.")
            return
        else:
            reply(200, metrics)
            pipe.send_bytes(wav)
            del wav


class RenderWorker:
    """Only one job can own the pipe, even if its HTTP client disconnects."""

    def __init__(self, settings: Settings, *, inspect_alias: str | None = None):
        self.settings = settings
        self._lock = Lock()
        context = multiprocessing.get_context("spawn")
        self._pipe, child = context.Pipe()
        self._process = context.Process(
            target=_serve, args=(child, settings, inspect_alias), daemon=True
        )
        self._process.start()
        child.close()
        try:
            _, self.catalog = self._receive()
        except BaseException:
            self.close()
            raise

    @property
    def alive(self) -> bool:
        return not self._pipe.closed and self._process.is_alive()

    def _receive(self, timeout: float | None = None) -> tuple[int, object]:
        if not self._pipe.poll(
            self.settings.render_timeout_seconds if timeout is None else timeout
        ):
            # A timed-out plugin cannot be safely reused. Stop it before
            # closing the receiving end, even if it is about to reply.
            self._process.kill()
            self._process.join(timeout=5)
            raise TimeoutError("Native worker timed out")
        # Never unpickle a response from the native process.
        return json.loads(self._pipe.recv_bytes(maxlength=16 * 1024 * 1024))

    def configure(self, settings: Settings) -> None:
        """Apply a host-approved configuration on the native process's main thread."""
        with self._lock:
            try:
                self._pipe.send(settings)
                _, self.catalog = self._receive(settings.render_timeout_seconds)
                self.settings = settings
            except TimeoutError:
                self.close()
                raise
            except (EOFError, OSError, ValueError) as exc:
                self.close()
                raise WorkerUnavailable from exc

    def synthesize(self, alias, messages, values, frames, deadline, *, fresh=False):
        """Return one stereo float32 route, with no per-worker limiting or quantization."""
        import numpy as np

        with self._lock:
            if not self.alive:
                raise WorkerUnavailable
            try:
                if monotonic() >= deadline:
                    raise TimeoutError("Render timed out")
                self._pipe.send((alias, messages, values, frames, fresh))
                status, _ = self._receive(max(0, deadline - monotonic()))
                if status != 200:
                    raise WorkerUnavailable
                size = frames * 2 * 4
                raw = self._pipe.recv_bytes(maxlength=size)
                return np.frombuffer(raw, dtype=np.float32).reshape(2, frames).copy()
            except TimeoutError:
                self.close()
                raise
            except (
                EOFError,
                OSError,
                ValueError,
                WorkerUnavailable,
            ) as exc:
                self.close()
                raise WorkerUnavailable from exc

    def render(self, data: bytes, options: RenderOptions) -> tuple[bytes, dict]:
        with self._lock:
            if not self.alive:
                raise WorkerUnavailable
            try:
                self._pipe.send((data, options))
                status, result = self._receive()
                if status == 422:
                    raise InvalidRender(result)
                if status != 200:
                    raise WorkerUnavailable
                frames = int(self.settings.max_duration_seconds * self.settings.sample_rate)
                wav = self._pipe.recv_bytes(maxlength=frames * 6 + 4096)
                return wav, result
            except TimeoutError:
                self.close()
                raise
            except InvalidRender:
                raise
            except (EOFError, OSError, ValueError) as exc:
                self.close()
                raise WorkerUnavailable from exc

    def close(self) -> None:
        if not self._pipe.closed:
            self._pipe.close()
        self._process.join(timeout=1)
        if self._process.is_alive():
            self._process.kill()
            self._process.join(timeout=5)
