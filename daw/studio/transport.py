"""Short-lived playback requests. The local editor must opt in and stay connected."""

from threading import Lock
from time import monotonic
from typing import Literal

from daw.schema import StrictModel
from daw.studio.models import Beat, ProjectError, Version


class Command(Version):
    action: Literal["play", "pause", "seek", "stop"]
    beat: Beat | None = None


class Monitor(StrictModel):
    enabled: bool
    playing: bool = False
    beat: Beat = 0


class Transport:
    def __init__(self):
        self._lock = Lock()
        self._project = None
        self._expires = 0
        self._command = None
        self._position = {}

    def listen(self, pid: str, status: Monitor):
        with self._lock:
            if not status.enabled:
                if self._project == pid:
                    self._project = self._command = None
                return {"command": None}
            if self._project != pid or monotonic() >= self._expires:
                self._command = None
            self._project = pid
            self._expires = monotonic() + 3
            self._position = status.model_dump()
            command, self._command = self._command, None
            return {"command": command}

    def remote(self, pid: str, command: Command | None = None):
        with self._lock:
            enabled = self._project == pid and monotonic() < self._expires
            if command:
                if not enabled:
                    raise ProjectError("Enable AI playback in the host Studio first", 403)
                self._command = command.model_dump()
                return {"queued": True}
            return self._position if enabled else {"enabled": False}
