"""Local-only native editor drafts and explicitly committed instrument states."""

import multiprocessing
import os
import secrets
import threading
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field

from daw.config.files import staged
from daw.config.models import Settings
from daw.plugins.inventory import Plugin
from daw.plugins.models import Preset, Sound
from daw.plugins.window import prepare_desktop, show_editor
from daw.render.pool import RenderPool
from daw.schema import Alias, StrictModel
from daw.studio.models import Key, Version

MAX_STATE = 128 * 1024**2
STAGES = (
    "checking",
    "plugin",
    "preset",
    "reading",
    "restoring",
    "defaults",
    "audio",
    "controls",
    "window",
    "open",
    "capture",
)
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DraftID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{24}$")]


class OpenSound(StrictModel):
    revision: Revision
    source: Alias
    original: Alias | None = None


class SaveSound(Sound):
    revision: Revision
    alias: Alias
    original: Alias | None = None
    draft: DraftID | None = None


class DeleteSound(StrictModel):
    revision: Revision
    alias: Alias


class DraftRef(StrictModel):
    draft: DraftID


class OpenTrack(Version):
    project: Key
    track: Key


def fingerprint(spec):
    return Plugin(Path(spec.vst3), "", spec.plugin_name).fingerprint()


def capture(pipe, spec, stamp, title, rate, parameters=None):
    """The plugin and its GUI live only on this child process's main thread."""
    os.environ.pop("DAW_API_TOKEN", None)
    prepare_desktop()
    from daw.plugins.instruments import (
        apply_values,
        exposed_parameters,
        open_instrument,
        validate_values,
    )

    def progress(stage):
        pipe.send_bytes(stage.encode("ascii"))

    with pipe:
        progress("checking")
        if not stamp or fingerprint(spec) != stamp:
            raise ValueError("Instrument changed")
        plugin = open_instrument(spec, progress=progress)
        progress("audio")
        plugin([], duration=512 / rate, sample_rate=rate, num_channels=2, reset=False)
        if parameters:
            # Use the same exposed controls and validation as Studio playback.
            progress("controls")
            validate_values(exposed_parameters(spec, plugin), parameters)
            apply_values(plugin, parameters)
            plugin([], duration=512 / rate, sample_rate=rate, num_channels=2, reset=False)
        progress("window")
        show_editor(plugin, title + " · daw.mcp", on_open=lambda: progress("open"))
        progress("capture")
        data = bytes(plugin.raw_state)
        if not 0 < len(data) <= MAX_STATE:
            raise ValueError("Empty or oversized state")
        pipe.send_bytes(data)


class Draft:
    def __init__(self, request, spec, host, *, target=None, parameters=None, previous=None):
        self.request, self.spec, self.host = request, spec, host
        self.target = target
        self.id = secrets.token_urlsafe(18)
        self.stamp = fingerprint(spec)
        if not self.stamp:
            raise HTTPException(409, "Check the enabled plugin installation.")
        self.data = previous
        self.recovered = False
        self.started = monotonic()
        self.stage = "starting"
        self.stage_started = self.started
        self.finished = None
        self.status = "opening"
        self.pool = self.directory = None
        if previous:
            spec = self.snapshot()
        title = target["name"] if target else request.original or request.source
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        self.process = ctx.Process(
            target=capture,
            daemon=True,
            args=(writer, spec, self.stamp, title, host.sample_rate, parameters),
        )
        with writer:
            self.process.start()
        self.thread = threading.Thread(target=self.watch, args=(reader,), daemon=True)
        self.thread.start()

    def watch(self, reader):
        try:
            with reader:
                deadline = self.started + self.host.render_timeout_seconds
                while True:
                    # Stage changes never extend the startup timeout. Once
                    # show_editor starts, allow unlimited time to pick a sound.
                    if deadline is not None and not reader.poll(max(0, deadline - monotonic())):
                        raise ValueError("Cannot start editor")
                    stage = reader.recv_bytes(16).decode("ascii")
                    if stage not in STAGES:
                        raise ValueError("Invalid editor progress")
                    self.stage, self.stage_started = stage, monotonic()
                    if stage == "window":
                        deadline = None
                    elif stage == "open":
                        self.status = "open"
                        deadline = None
                    elif stage == "capture":
                        self.status = "capturing"
                        if not reader.poll(self.host.render_timeout_seconds):
                            raise ValueError("Cannot read editor state")
                        break
                data = reader.recv_bytes(MAX_STATE)
            self.process.join(5)
            if not data or self.process.exitcode != 0:
                raise ValueError("The plugin did not return a usable state")
            self.data, self.status = data, "ready"
        except (ValueError, OSError, EOFError):
            # A failed second pass must leave the last good capture available.
            self.recovered = bool(self.data)
            self.status = "ready" if self.recovered else "failed"
        finally:
            self.finished = monotonic()
            if self.process.is_alive():
                self.process.kill()
            self.process.join(5)

    def view(self):
        now = self.finished or monotonic()
        return {
            **self.request.model_dump(),
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "elapsed_seconds": round(now - self.started, 1),
            "stage_seconds": round(max(0, now - self.stage_started), 1),
            "target": self.target,
            "recovered": self.recovered,
        }

    def verify(self):
        if self.status != "ready" or not self.data or fingerprint(self.spec) != self.stamp:
            raise HTTPException(409, "Close the editor and wait for a valid snapshot.")

    def snapshot(self):
        if self.directory is None:
            self.directory = TemporaryDirectory()
        path = Path(self.directory.name) / "draft.vststate"
        path.write_bytes(self.data)
        # The snapshot already includes all saved parameters and track overrides.
        spec = self.spec.model_copy(update={"state": str(path), "preset": None, "defaults": {}})
        spec._configured = None
        return spec

    def audition(self, note):
        self.verify()
        if not self.pool:
            # Restore in a new native instance, just as a future track will.
            settings = Settings(**self.host.model_dump(), instruments={note.alias: self.snapshot()})
            self.pool = RenderPool(settings, lambda *_: None)
        return note.render(self.pool)

    def close(self):
        if self.thread.is_alive() and self.process.is_alive():
            self.process.kill()
        self.thread.join(6)
        if not self.thread.is_alive():
            self.process.close()
        if self.pool:
            self.pool.close()
        if self.directory:
            self.directory.cleanup()


class Presets:
    """One private draft per desktop. No client-supplied file paths or state blobs."""

    def __init__(self, library, host):
        self.library = library
        self.host = host
        self.lock = threading.Lock()
        self.draft = None

    def close(self):
        with self.lock:
            self._discard()

    def _discard(self):
        if self.draft:
            self.draft.close()
            self.draft = None

    def current(self, key):
        if not self.draft or self.draft.id != key:
            raise HTTPException(409, "This editor session is no longer available.")
        return self.draft

    def discard(self, request):
        with self.lock:
            self.current(request.draft)
            self._discard()

    def progress(self):
        with self.lock:
            return self.draft.view() if self.draft else None

    def list(self):
        with self.lock:
            settings, version = self.library.presets()
            return {
                "revision": version,
                "sources": {
                    key: spec.plugin_name or Path(spec.vst3).stem
                    for key, spec in settings.instruments.items()
                },
                "sounds": {
                    key: {**p.public(), "enabled": p.source in settings.instruments}
                    for key, p in settings.configured_instruments.items()
                },
                "draft": self.draft.view() if self.draft else None,
            }

    def open(self, request, track=None):
        with self.lock:
            if self.draft:
                raise HTTPException(409, "Save or discard the current editor draft first.")
            target = parameters = None
            if track is not None:
                settings, revision = self.library.presets()
                preset = settings.configured_instruments.get(track.alias)
                source = preset.source if preset else track.alias
                if not source:
                    raise HTTPException(422, "Choose a VST track.")
                target = {**request.model_dump(), "alias": track.alias, "name": track.name}
                parameters = track.parameters
                # Studio captures a new alias. The library editor can edit a shared alias.
                request = OpenSound(revision=revision, source=source)
            else:
                settings, _ = self.library.presets(request.revision)
                preset = settings.configured_instruments.get(request.original)
            spec = settings.instruments.get(request.source)
            if not spec:
                raise HTTPException(409, "Choose an enabled VST.")
            if request.original and (not preset or preset.source != request.source):
                raise HTTPException(409, "Choose the saved sound's original plugin.")
            if preset:
                spec = preset.resolve(spec, self.library.path)
            self.draft = Draft(request, spec, self.host(), target=target, parameters=parameters)
            return self.draft.view()

    def reopen(self, request):
        with self.lock:
            current = self.current(request.draft)
            self.library.presets(current.request.revision)
            current.verify()
            # Issue a fresh ID so a late save/discard cannot affect this editor pass.
            self.draft = Draft(
                current.request,
                current.spec,
                current.host,
                target=current.target,
                previous=current.data,
            )
            current.close()
            return self.draft.view()

    def audition(self, note, key):
        with self.lock:
            draft = self.current(key)
            self.library.presets(draft.request.revision)
            if note.alias != draft.request.source:
                raise HTTPException(409, "Choose the draft's instrument.")
            return draft.audition(note)

    def save(self, request):
        with self.lock:
            draft = self.current(request.draft) if request.draft else None
            if draft:
                target = OpenSound(
                    revision=request.revision, source=request.source, original=request.original
                )
                if draft.request != target:
                    raise HTTPException(409, "This draft belongs to another sound.")
                draft.verify()
            elif self.draft:
                raise HTTPException(409, "Save or discard the current editor draft first.")

            def edit(settings):
                records = settings.configured_instruments
                alias = request.alias
                if (
                    alias in settings.instruments
                    or alias in settings.disabled_instruments
                    or (alias in records and request.original != alias)
                ):
                    raise HTTPException(409, "Alias already in use. Choose a unique alias.")
                old = records.pop(request.original, None)
                if request.original and (not old or old.source != request.source):
                    raise HTTPException(409, "The original sound has changed.")
                if not draft and not old:
                    raise HTTPException(409, "Capture a sound in the editor first.")
                digest = sha256(draft.data).hexdigest() if draft else old.digest
                preset = Preset(
                    source=request.source,
                    description=request.description,
                    articulations=request.articulations,
                    digest=digest,
                )
                if draft:
                    path = preset.path(self.library.path)
                    if path.resolve() != path.absolute():
                        raise HTTPException(409, "Use a local, physical patches directory.")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if not path.exists() or sha256(path.read_bytes()).hexdigest() != digest:
                        with staged(path, draft.data) as temp:
                            temp.replace(path)
                records[alias] = preset

            self.library.presets(request.revision, edit)
            self._discard()

    def delete(self, request):
        def edit(settings):
            if not settings.configured_instruments.pop(request.alias, None):
                raise HTTPException(404, "Saved instrument not found.")

        with self.lock:
            if self.draft:
                raise HTTPException(409, "Save or discard the current editor draft first.")
            self.library.presets(request.revision, edit)
