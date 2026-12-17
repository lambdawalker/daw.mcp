"""Python 3.10+ client. HTTP uses only the standard library. No redirects or token files."""

import json
import re
from contextlib import contextmanager, suppress
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlsplit

import numpy as np

from .audio import Audio, samples

CAPTURE_LIMIT = 256 * 1024**2
TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}")
PROJECTS = "/studio/projects"


class StudioError(RuntimeError):
    def __init__(self, status, detail, limits=None):
        self.status = status
        self.limits = limits or {}
        super().__init__(f"Studio {status} — {detail}")


def connect(invitation_url, project=None, *, timeout=360):
    """Exchange a fresh link exactly once. For an existing bearer use Studio(base, token)."""
    base, marker, invite = invitation_url.strip().rpartition("/ai#token=")
    if not marker or not TOKEN.fullmatch(invite):
        raise ValueError("Expected a complete DAW invitation")
    temporary = Studio(base, invite, timeout=timeout)
    with temporary._request("/session", method="POST") as response:
        token = json.load(response)["access_token"]
    return Studio(base, token, project, timeout=timeout)


def choose(items, value, what):
    if value is not None:
        exact = [item for item in items if item["id"] == value]
        items = exact or [item for item in items if item["name"] == value]
    if len(items) != 1:
        raise ValueError(f"Choose a unique {what} by ID")
    return items[0]["id"]


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_-]{1,48}", value):
        raise ValueError("Invalid project ID")
    return value


class Studio:
    def __init__(self, base_url, access_token, project=None, *, timeout=360):
        base = urlsplit(base_url.rstrip("/"))
        if (
            base.scheme not in ("http", "https")
            or not base.hostname
            or base.username is not None
            or base.query
            or base.fragment
            or "\\" in base_url
            or not TOKEN.fullmatch(access_token)
        ):
            raise ValueError("Expected a DAW base URL and session bearer")
        self._base = base
        self._headers = {"Authorization": "Bearer " + access_token}
        self.timeout = timeout
        self.project = project

    @contextmanager
    def _request(self, path, payload=None, *, method=None):
        if not path.startswith("/") or path.startswith("//") or "#" in path:
            raise ValueError("Use a relative API path starting with /")
        factory = HTTPSConnection if self._base.scheme == "https" else HTTPConnection
        conn = factory(self._base.hostname, self._base.port, timeout=self.timeout)
        try:
            headers = self._headers.copy()
            data = None
            if payload is not None:
                data = json.dumps(payload, allow_nan=False).encode()
                headers["Content-Type"] = "application/json"
            conn.request(
                method or ("GET" if data is None else "POST"), self._base.path + path, data, headers
            )
            with conn.getresponse() as response:
                if response.status not in (200, 201):
                    detail = response.reason
                    limits = None
                    if response.status >= 400:
                        with suppress(ValueError, KeyError, TypeError):
                            problem = json.loads(response.read(4096))
                            detail = problem["detail"]
                            limits = problem.get("limits")
                    raise StudioError(response.status, detail, limits)
                yield response
        finally:
            conn.close()

    def request(self, path, payload=None):
        """GET JSON or POST a JSON body to this same host."""
        with self._request(path, payload) as response:
            return json.load(response)

    def guide(self):
        """Read the Studio editing and audio guide using this session."""
        with self._request("/studio") as response:
            return response.read().decode("utf-8")

    def projects(self):
        return self.request(PROJECTS)["projects"]

    def audition(self, alias, note, *, velocity=96, channel=0, duration_ms=400):
        """Return WAV bytes for one enabled sound without changing the project."""
        payload = dict(
            alias=alias, note=note, velocity=velocity, channel=channel, duration_ms=duration_ms
        )
        with self._request("/instruments/audition", payload) as response:
            data = response.read(4 * 1024**2)
            if data[:4] != b"RIFF" or data[8:12] != b"WAVE" or response.read(1):
                raise ValueError("Invalid audition audio")
            return data

    def select(self, project=None):
        self.project = identifier(choose(self.projects(), project, "project"))
        return self

    def create(self, **payload):
        doc = self.request(PROJECTS, payload)
        self.project = identifier(doc["id"])
        return doc

    @property
    def path(self):
        if self.project is None:
            self.select()
        return PROJECTS + "/" + identifier(self.project)

    def summary(self):
        return self.request(self.path + "/summary")

    def edit(self, revision, operations):
        return self.request(self.path + "/edit", dict(revision=revision, operations=operations))

    def _options(self, track="master", *, tracks=None, start_bar=None, end_bar=None, **opts):
        doc = self.summary()
        song = doc["song"]
        opts.setdefault("revision", doc["revision"])
        if opts["revision"] != doc["revision"]:
            raise StudioError(409, "Project changed. Refresh before listening.")
        if tracks is not None and track != "master":
            raise ValueError("Choose track or tracks")
        if tracks is not None:
            if not isinstance(tracks, (list, tuple)) or not tracks:
                raise ValueError("Pass a list of track names or IDs")
            opts["tracks"] = [choose(song["tracks"], t, "track") for t in tracks]
        elif track != "master":
            opts["track"] = choose(song["tracks"], track, "track")
        for key, number in (("start", start_bar), ("end", end_bar)):
            if number is None:
                continue
            if key in opts or type(number) is not int or number < 1:
                raise ValueError("Use positive one-based bars or zero-based beats")
            boundary = (number - int(key == "start")) * song["beats_per_bar"]
            opts[key] = min(doc["end"], boundary) if key == "end" else boundary
        return opts

    def analyze(self, track="master", **kwargs):
        """Download only measurements. No audio leaves the host."""
        opts = self._options(track, **kwargs)
        return self.request(self.path + "/analyze", opts)

    def _blocks(self, opts, *, capture=False):
        with self._request(self.path + "/stream", opts) as response:
            h = response.headers
            if (
                h["X-Audio-Format"] != "pcm_f32le"
                or h["X-Audio-Channels"] != "2"
                or int(h["X-Project-Revision"]) != opts["revision"]
            ):
                raise ValueError("Unexpected audio format or revision")
            rate = int(h["X-Audio-Sample-Rate"])
            frames, first = int(h["X-Audio-Frames"]), int(h["X-Audio-Start-Frame"])
            bpm = float(h["X-Audio-BPM"])
            if frames <= 0 or not 8000 <= rate <= 96000:
                raise ValueError("Invalid audio metadata")
            if capture and frames * 8 > CAPTURE_LIMIT:
                raise ValueError("Use blocks() for long songs or choose a shorter excerpt")
            for offset in range(0, frames, 4096):
                count = min(4096, frames - offset)
                data = response.read(count * 8)
                if len(data) != count * 8:
                    raise EOFError("Preview stopped before all frames arrived")
                yield Audio(samples(data), rate, opts["revision"], first + offset, bpm)
            if response.read(1):
                raise ValueError("Unexpected trailing PCM bytes")

    def blocks(self, track="master", **kwargs):
        """Progressive HTTP. Iterate a fixed revision at maximum speed by default."""
        return self._blocks(self._options(track, **kwargs))

    def listen(self, track="master", **kwargs):
        opts = self._options(track, **kwargs)
        chunks = list(self._blocks(opts, capture=True))
        first = chunks[0]
        return Audio(
            np.concatenate([c.samples for c in chunks]),
            first.sample_rate,
            first.revision,
            first.start_frame,
            first.bpm,
        )

    def stream(self, track="master", **kwargs):
        """WebSocket. Pull current audio, following Studio edits between packets."""
        from websockets.exceptions import ConnectionClosed
        from websockets.sync.client import connect as open_socket

        opts = self._options(track, **kwargs)
        scheme = "wss" if self._base.scheme == "https" else "ws"
        url = self._base._replace(
            scheme=scheme, path=self._base.path + self.path + "/listen"
        ).geturl()
        with open_socket(
            url,
            additional_headers=self._headers,
            proxy=None,
            compression=None,
            max_size=65536,
            open_timeout=self.timeout,
            close_timeout=3,
        ) as ws:

            def message():
                data = json.loads(ws.recv(timeout=self.timeout))
                if data["type"] == "error":
                    raise StudioError(data["status"], data["detail"], data.get("limits"))
                return data

            ws.send(json.dumps(opts, allow_nan=False))
            header = message()
            if (
                header["type"] != "ready"
                or header["revision"] != opts["revision"]
                or header["format"] != "pcm_f32le"
                or header["channels"] != 2
            ):
                raise ValueError("Unexpected WebSocket preview")
            rate = header["sample_rate"]
            while True:
                ws.send('{"action":"next"}')
                meta = message()
                if meta["type"] == "end":
                    return
                if meta["type"] != "block":
                    raise ValueError("Expected block metadata")
                data = ws.recv(timeout=self.timeout)
                if not isinstance(data, bytes) or len(data) != 8 * meta["frames"]:
                    raise ValueError("Incomplete WebSocket audio block")
                try:
                    yield Audio(
                        samples(data),
                        rate,
                        meta["revision"],
                        meta["start_frame"],
                        meta["bpm"],
                        meta["cycle"],
                    )
                except GeneratorExit:
                    # Acknowledge shutdown so a comparison can start immediately.
                    with suppress(ConnectionClosed, OSError, TimeoutError):
                        ws.send('{"action":"stop"}')
                        ws.recv(timeout=3)
                    raise
