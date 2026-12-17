"""Local, credential-free snapshots of the renderer and its instrument loaders."""

from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic

from daw.config.models import Settings
from daw.config.parallel import check_limits


class HostStatus:
    def __init__(self):
        self._lock = Lock()
        self._items = {}
        self._error = ""
        self._activity = deque(maxlen=40)
        self._active = None
        self._preview = None
        self._limit = None
        self._audio = {}
        self._limits = check_limits()
        self._batch = set()
        self._started = self._finished = 0
        self.address = ""
        self.adapter = ""
        self.invite_error = ""

    @property
    def listening(self):
        return bool(self.address or self.invite_error)

    def begin(self, settings: Settings, *, keep_instruments: bool = False):
        with self._lock:
            self._limit = settings.parallel_loads
            self._audio = {"sample_rate": settings.sample_rate, "bit_depth": settings.bit_depth}
            if keep_instruments:
                return
            self._batch.clear()
            self._items = {
                name: {
                    "alias": name,
                    "name": spec.plugin_name or Path(spec.vst3).stem,
                    "status": "idle",
                    "error": "",
                    "seconds": 0,
                }
                for name, spec in settings.instruments.items()
            }

    def update(self, alias, status, error):
        with self._lock:
            item = self._items[alias]
            now = monotonic()
            if status == "queued":
                if self._finished is not None:
                    self._started, self._finished = now, None
                    self._batch.clear()
                self._batch.add(alias)
            elif status == "loading":
                item["started"] = now
            else:
                item["seconds"] = round(now - item.pop("started", now), 1)
            item.update(status=status, error=error)
            if not any(i["status"] in ("queued", "loading") for i in self._items.values()):
                self._finished = now
        print(f"[VST] {alias}  {status}  {error}".rstrip(), flush=True)

    def finish(self, error=""):
        with self._lock:
            self._error = error

    def render_started(self, aliases):
        with self._lock:
            self._active = (monotonic(), sorted(set(aliases)))

    def render_finished(self):
        with self._lock:
            self._active = None

    def preview(self, mode=None, revision=None, beat=None):
        with self._lock:
            self._preview = dict(mode=mode, revision=revision, beat=beat) if mode else None

    def record(self, operation: str, status: int, started: float, limits=None):
        with self._lock:
            self._activity.appendleft(
                {
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "operation": operation,
                    "status": status,
                    "duration_ms": round((monotonic() - started) * 1000),
                    **({"limits": limits} if limits else {}),
                }
            )

    def snapshot(self):
        with self._lock:
            now = monotonic()
            items = []
            for source in self._items.values():
                item = source.copy()
                if "started" in item:
                    item["seconds"] = round(now - item.pop("started"), 1)
                items.append(item)
            pending = sum(i["status"] in ("loading", "queued") for i in items)
            if self._error:
                phase = "error"
            elif not self.listening:
                phase = "starting"
            elif pending:
                phase = "loading"
            elif not items:
                phase = "empty"
            elif any(item["status"] == "failed" for item in items):
                phase = "degraded"
            else:
                phase = "ready"
            return {
                **self._audio,
                "phase": phase,
                "address": self.address,
                "adapter": self.adapter,
                "invite_error": self.invite_error,
                "error": self._error,
                "seconds": round((self._finished or now) - self._started, 1) if self._batch else 0,
                "total": len(self._batch),
                "completed": len(self._batch) - pending,
                "items": items,
                "limits": self._limits,
                "parallel_loads": self._limit,
                "activity": list(self._activity),
                "preview": self._preview,
                "active": {"seconds": round(now - self._active[0], 1), "aliases": self._active[1]}
                if self._active
                else None,
            }


class ActivityLog:
    """Record only known routes and timings, excluding credentials, URLs and bodies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        operation = scope.get("path", "")
        if operation == "/studio" or operation.startswith("/studio/"):
            # Never display client-provided identifiers, paths or project names.
            endpoint = operation.split("/")[-1]
            if endpoint in ("render", "stream", "analyze") and scope.get("method") == "POST":
                operation = "/studio/" + endpoint
            else:
                operation = "/studio/" + ("edit" if scope.get("method") == "POST" else "read")
        if scope["type"] != "http" or operation not in {
            "/studio/edit",
            "/studio/read",
            "/studio/render",
            "/studio/stream",
            "/studio/analyze",
            "/session",
            "/health",
            "/limits",
            "/catalog",
            "/instruments",
            "/instruments/load",
            "/instruments/audition",
            "/render",
        }:
            return await self.app(scope, receive, send)
        started = monotonic()
        code = 500

        async def observe(message):
            nonlocal code
            if message["type"] == "http.response.start":
                code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, observe)
        finally:
            if code != 401:
                limits = scope.get("state", {}).get("arrangement_limits")
                scope["app"].state.monitor.record(operation, code, started, limits)
