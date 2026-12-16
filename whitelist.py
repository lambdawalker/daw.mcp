"""Host-side transactions for the local VST3 catalog."""

import io
import os
import secrets
import tempfile
from pathlib import Path

import yaml
from fastapi import HTTPException
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from models import CONFIG_FILE, MAX_INSTRUMENTS, Instrument, Settings, parse_config
from vst_inventory import Plugin, discover, fixed_drives, inventory, standard_folders
from worker import RenderWorker


def check_instrument(settings: Settings, alias: str) -> None:
    """Only run native code after explicit approval, in a disposable worker."""
    candidate = settings.model_copy(
        update={"instruments": {alias: settings.instruments[alias]}, "disabled_instruments": {}}
    )
    try:
        worker = RenderWorker(candidate)
        try:
            if not worker.catalog[alias]["loaded"]:
                raise HTTPException(
                    422,
                    "Cannot load this stereo instrument. Check its patch, license and host log.",
                )
        finally:
            worker.close()
    except (OSError, EOFError, ValueError, RuntimeError) as exc:
        raise HTTPException(422, "Instrument check failed or timed out.") from exc


def _update_yaml(
    raw: bytes, aliases: list[str], allow: bool, expected: Settings, path: Path
) -> bytes:
    # Round-trip local comments, relative paths, FX and patch settings. The renderer's
    # strict loader is authoritative both before and after the edit.
    codec = YAML(typ="rt")
    codec.preserve_quotes = True
    codec.width = 4096
    codec.indent(mapping=2, sequence=4, offset=2)
    try:
        document = codec.load(raw.decode("utf-8"))
        active = document["instruments"]
        inactive = document.setdefault("disabled_instruments", {})
        for alias in aliases:
            # Preserve aliases such as "on" and "off" across YAML 1.1 and 1.2.
            key = (
                SingleQuotedScalarString(alias)
                if alias in {"yes", "no", "on", "off", "true", "false", "null"}
                else alias
            )
            if allow:
                if alias in inactive:
                    active[key] = inactive.pop(alias)
                else:
                    active[key] = expected.instruments[alias].model_dump(exclude_defaults=True)
            else:
                inactive[key] = active.pop(alias)
        if not inactive:
            del document["disabled_instruments"]
        output = io.StringIO()
        codec.dump(document, output)
        updated = output.getvalue().encode("utf-8")
        if parse_config(updated, path) != expected:
            raise ValueError("Unexpected configuration change")
        return updated
    except (YAMLError, yaml.YAMLError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "Cannot preserve this YAML safely. No changes saved.") from exc


class Whitelist:
    def __init__(self, path: Path = CONFIG_FILE):
        self.path = path
        self.entries: dict[str, tuple[Plugin, str]] = {}
        self.paths: set[Path] = set()
        self.roots: list[Path] = []
        self.skipped = 0
        self.raw = b""
        self.checking: dict | None = None

    def _read(self) -> bytes:
        if self.path.is_symlink():
            raise HTTPException(409, "Use a regular config.yaml file in the checkout.")
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return b"instruments: {}\n"

    def scan(self, full: bool) -> dict:
        self.entries.clear()
        self.roots = fixed_drives() if full else standard_folders()
        if full and not self.roots:
            raise HTTPException(400, "Full drive scanning is available on Windows.")
        self.paths, self.skipped = discover(self.roots)
        return self._snapshot()

    def _snapshot(self) -> dict:
        self.raw = self._read()
        try:
            settings = parse_config(self.raw, self.path)
        except (yaml.YAMLError, ValueError) as exc:
            raise HTTPException(
                409, "Fix the invalid config.yaml and rescan. No changes saved."
            ) from exc
        entries = {}
        rows = []
        for plugin in inventory(self.paths, settings):
            key = secrets.token_urlsafe(18)
            stamp = plugin.fingerprint()
            entries[key] = (plugin, stamp)
            rows.append(
                {
                    "id": key,
                    "name": plugin.name,
                    "path": str(plugin.path),
                    "kind": plugin.kind,
                    "version": plugin.version,
                    "vendor": plugin.vendor,
                    "alias": plugin.alias,
                    "allowed": plugin.allowed,
                    "present": bool(stamp),
                }
            )
        self.entries = entries
        return {
            "plugins": rows,
            "slots_remaining": MAX_INSTRUMENTS - len(settings.instruments),
            "folders": [str(root) for root in self.roots],
            "skipped": self.skipped,
            "can_scan_drives": os.name == "nt",
            "sample_rate": settings.sample_rate,
            "bit_depth": settings.bit_depth,
        }

    def change(self, key: str, allow: bool, alias: str) -> dict:
        return self._apply([(key, alias)], allow, bulk=False)

    def enable_many(self, items: list[tuple[str, str]]) -> dict:
        try:
            return self._apply(items, True, bulk=True)
        finally:
            self.checking = None

    def _apply(self, items: list[tuple[str, str]], allow: bool, *, bulk: bool) -> dict:
        if not items or len({key for key, _ in items}) != len(items):
            raise HTTPException(422, "Select each plugin only once.")
        if self.raw != self._read() or any(key not in self.entries for key, _ in items):
            raise HTTPException(409, "The library changed. Rescan before editing.")
        settings = parse_config(self.raw, self.path)
        active, inactive = settings.instruments, settings.disabled_instruments
        if allow and len(active) + len(items) > MAX_INSTRUMENTS:
            raise HTTPException(
                409, f"Only {MAX_INSTRUMENTS - len(active)} whitelist slots remain."
            )

        # Validate the entire selection before executing any native code.
        for key, alias in items:
            plugin, stamp = self.entries[key]
            if plugin.allowed == allow or (plugin.alias and alias != plugin.alias):
                raise HTTPException(409, "The alias or its access has changed. Rescan first.")
            if not allow:
                inactive[alias] = active.pop(alias)
                continue
            if not stamp or plugin.fingerprint() != stamp:
                raise HTTPException(409, "The plugin changed or is missing. Rescan first.")
            if plugin.kind == "effect":
                raise HTTPException(422, "Effects cannot receive MIDI routes.")
            if alias in active or (not plugin.alias and alias in inactive):
                raise HTTPException(409, f"Alias '{alias}' is already in use. Choose another.")
            active[alias] = (
                inactive.pop(alias)
                if plugin.alias
                else Instrument(vst3=str(plugin.path), plugin_name=plugin.plugin_name)
            )

        aliases = [alias for _, alias in items]
        updated = _update_yaml(self.raw, aliases, allow, settings, self.path)
        failures = {}
        if allow:
            for index, (key, alias) in enumerate(items, 1):
                plugin, stamp = self.entries[key]
                if bulk:
                    self.checking = {"index": index, "total": len(items), "alias": alias}
                    # Earlier checks may have taken minutes.
                    if plugin.fingerprint() != stamp or self.raw != self._read():
                        raise HTTPException(409, "Configuration or plugin changed. Rescan first.")
                try:
                    check_instrument(settings, alias)
                except HTTPException as exc:
                    if not bulk or exc.status_code != 422:
                        raise
                    failures[alias] = exc.detail
                    spec = active.pop(alias)
                    if plugin.alias:
                        inactive[alias] = spec
            if failures:
                aliases = [alias for alias in aliases if alias not in failures]
                if aliases:
                    updated = _update_yaml(self.raw, aliases, allow, settings, self.path)
        if aliases:
            self._save(updated, [self.entries[key] for key, _ in items] if allow else [])
        snapshot = self._snapshot()
        if bulk:
            snapshot.update(enabled=aliases, failed=failures)
        return snapshot

    def _save(self, updated: bytes, checked: list[tuple[Plugin, str]]) -> None:
        with tempfile.TemporaryDirectory(dir=self.path.parent) as staging:
            temp = Path(staging) / "config.yaml"
            with temp.open("xb") as file:
                file.write(updated)
                file.flush()
                os.fsync(file.fileno())
            if self.path.exists():
                temp.chmod(self.path.stat().st_mode & 0o777)
            else:
                temp.chmod(0o600)
            if self.raw != self._read() or any(p.fingerprint() != stamp for p, stamp in checked):
                raise HTTPException(
                    409, "Configuration or plugin changed during validation. Rescan first."
                )
            temp.replace(self.path)
