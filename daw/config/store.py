"""Revision-checked host settings edits. Never read or write the plugin library."""

from hashlib import sha256
from pathlib import Path
from threading import Lock

from daw.config.files import CONFIG_FILE, editable, encode, load_yaml, read_bytes, staged
from daw.config.models import HostSettings


class SettingsConflict(Exception):
    pass


def _revision(raw: bytes | None) -> str:
    return sha256(raw or b"").hexdigest()


def _parse(raw: bytes | None) -> HostSettings:
    return HostSettings.model_validate(load_yaml(raw) if raw is not None else {})


def _view(raw: bytes | None) -> dict:
    return {
        "revision": _revision(raw),
        "settings": _parse(raw).model_dump(),
        "defaults": HostSettings().model_dump(),
    }


class SettingsStore:
    def __init__(self, path: Path = CONFIG_FILE):
        self.path = path
        self._lock = Lock()

    def read(self) -> HostSettings:
        return _parse(read_bytes(self.path))

    def snapshot(self) -> dict:
        return _view(read_bytes(self.path))

    def update(self, changes: HostSettings, revision: str | None = None) -> dict:
        with self._lock:
            raw = read_bytes(self.path)
            if revision is not None and _revision(raw) != revision:
                raise SettingsConflict
            current = _parse(raw)
            expected = current.model_dump()
            document = editable(raw) if raw is not None else {}
            for key, value in changes.model_dump(exclude_unset=True).items():
                if key == "master":
                    expected[key].update(value)
                    document.setdefault(key, {}).update(value)
                else:
                    expected[key] = document[key] = value
            if current.model_dump() == expected:
                return _view(raw)
            updated = encode(document)
            if _parse(updated).model_dump() != expected:
                raise ValueError("Cannot preserve this YAML safely")
            with staged(self.path, updated) as temp:
                if read_bytes(self.path) != raw:
                    raise SettingsConflict
                temp.replace(self.path)
            return _view(updated)
