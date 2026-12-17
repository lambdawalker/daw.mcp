"""Strict YAML inputs, independent files and consistent runtime snapshots."""

import io
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from daw import ROOT
from daw.config.models import HostSettings, Settings, Sources, Stamp
from daw.plugins.models import InstrumentLibrary

CONFIG_FILE = ROOT / "config.yaml"
INSTRUMENTS_FILE = ROOT / "instruments.yaml"
EMPTY_LIBRARY = b"instruments: {}\n"


class _ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"Duplicate configuration key near line {node.start_mark.line + 1}")
        return mapping


def load_yaml(raw: bytes) -> dict:
    document = yaml.load(raw.decode("utf-8"), Loader=_ConfigLoader)
    if not isinstance(document, dict):
        raise ValueError("Expected a YAML mapping")
    return document


def editable(raw: bytes) -> dict:
    codec = YAML(typ="rt")
    codec.preserve_quotes = True
    try:
        return codec.load(raw.decode("utf-8"))
    except YAMLError as exc:
        raise ValueError("Cannot edit this YAML safely") from exc


def encode(document: dict) -> bytes:
    codec = YAML(typ="rt")
    codec.width = 4096
    codec.indent(mapping=2, sequence=4, offset=2)
    output = io.StringIO()
    codec.dump(document, output)
    return output.getvalue().encode("utf-8")


def read_bytes(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ValueError(f"Use a regular {path.name} file in the checkout")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


@contextmanager
def staged(path: Path, updated: bytes) -> Iterator[Path]:
    """Make each replacement a single rename on the target filesystem."""
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temp = Path(staging) / path.name
        with temp.open("xb") as file:
            file.write(updated)
            file.flush()
            os.fsync(file.fileno())
        temp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o600)
        yield temp


def _stamp(path: Path) -> Stamp:
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def config_stamp(path: Path) -> Sources:
    return _stamp(path), _stamp(path.with_name(INSTRUMENTS_FILE.name))


def parse_instruments(raw: bytes, path: Path) -> InstrumentLibrary:
    library = InstrumentLibrary.model_validate(load_yaml(raw))
    for spec in (*library.instruments.values(), *library.disabled_instruments.values()):
        for field in ("vst3", "state", "preset"):
            value = getattr(spec, field)
            if value is not None:
                setattr(spec, field, str((path.parent / value).resolve()))
    return library


def read_library(path: Path = INSTRUMENTS_FILE) -> InstrumentLibrary:
    raw = read_bytes(path)
    return parse_instruments(raw if raw is not None else EMPTY_LIBRARY, path)


def read_config(path: Path = CONFIG_FILE) -> Settings:
    library_path = path.with_name(INSTRUMENTS_FILE.name)
    for _ in range(3):
        before = config_stamp(path)
        host = read_bytes(path)
        library = read_library(library_path)
        if before == config_stamp(path):
            break
    else:
        raise OSError("Configuration changed while reading")
    settings = HostSettings.model_validate(load_yaml(host) if host is not None else {})
    snapshot = Settings(
        **settings.model_dump(), **library.model_dump(exclude={"configured_instruments"})
    )
    # Resolve only against enabled base plugins. Disabling a base revokes every
    # derived sound without losing it or allowing chains of preset aliases.
    for alias, preset in library.configured_instruments.items():
        if base := library.instruments.get(preset.source):
            snapshot.instruments[alias] = preset.resolve(base, library_path)
    snapshot._source_stamp = before
    return snapshot


def _publish_once(path: Path, content: bytes) -> None:
    # An interrupted migration may already have completed this step.
    existing = read_bytes(path)
    if existing == content:
        return
    if existing is not None:
        raise ValueError(f"Cannot migrate without overwriting an existing {path.name}")
    with staged(path, content) as temp:
        os.link(temp, path)


def migrate_config(path: Path = CONFIG_FILE) -> bool:
    """Split the legacy host file once, before either listener starts."""
    raw = read_bytes(path)
    if raw is None:
        return False
    values = load_yaml(raw)
    if not values.keys() & InstrumentLibrary.model_fields.keys():
        return False
    original = Settings.model_validate(values)
    host, library = editable(raw), editable(raw)
    for key in values:
        if key in InstrumentLibrary.model_fields:
            del host[key]
        else:
            del library[key]
    host_bytes, plugin_bytes = encode(host), encode(library)
    # Verify with the same strict loader the renderer will use. Never publish
    # a partial conversion if the round trip changes an alias, path or value.
    host_settings = HostSettings.model_validate(load_yaml(host_bytes))
    instruments = InstrumentLibrary.model_validate(load_yaml(plugin_bytes))
    if Settings(**host_settings.model_dump(), **instruments.model_dump()) != original:
        raise ValueError("Unsafe YAML conversion")
    with staged(path, host_bytes) as temp:
        _publish_once(path.with_suffix(".yaml.bak"), raw)
        _publish_once(path.with_name(INSTRUMENTS_FILE.name), plugin_bytes)
        if read_bytes(path) != raw:
            raise ValueError("Configuration changed during migration")
        temp.replace(path)
    return True
