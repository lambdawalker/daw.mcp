"""Host-side transactions for the local VST3 catalog."""

import io
import logging
import os
import secrets
import tempfile
import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from fastapi import HTTPException
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from models import CONFIG_FILE, MAX_INSTRUMENTS, Instrument, Settings, parse_config
from plugin_catalog import LibrarySnapshot
from plugin_editor import Editor
from vst_inventory import (
    Plugin,
    clean_metadata,
    discover,
    fixed_drives,
    inventory,
    standard_folders,
)
from worker import RenderWorker

MAX_MANUAL_CHECKS = 8


def available_cores() -> int:
    """Count logical CPUs available to the host, respecting process affinity on Python 3.12."""
    try:
        if hasattr(os, "sched_getaffinity"):
            return len(os.sched_getaffinity(0)) or 1
        if os.name == "nt":
            import ctypes

            kernel = ctypes.windll.kernel32
            handle = ctypes.c_void_p(kernel.GetCurrentProcess())
            process, system = ctypes.c_size_t(), ctypes.c_size_t()
            ok = kernel.GetProcessAffinityMask(handle, ctypes.byref(process), ctypes.byref(system))
            if ok and process.value:
                return process.value.bit_count()
    except OSError:
        pass
    return os.cpu_count() or 1


def check_limits() -> dict[str, int]:
    cores = available_cores()
    return {
        "cores": cores,
        "auto": min(MAX_INSTRUMENTS, max(1, round(cores * 0.6))),
        "max_manual": MAX_MANUAL_CHECKS,
    }


def check_instrument(settings: Settings, alias: str) -> dict:
    """Only run native code after explicit approval, in a disposable worker."""
    candidate = settings.model_copy(
        update={"instruments": {alias: settings.instruments[alias]}, "disabled_instruments": {}}
    )
    try:
        worker = RenderWorker(candidate, inspect_alias=alias)
        try:
            if not worker.catalog[alias]["loaded"]:
                raise HTTPException(
                    422,
                    "Cannot load this stereo instrument. Check its patch, license and host log.",
                )
            return clean_metadata(worker.catalog[alias].get("metadata"))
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
        if document.get("parallel_loads") != expected.parallel_loads:
            document["parallel_loads"] = expected.parallel_loads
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


@dataclass
class Check:
    key: str
    alias: str
    plugin: Plugin
    stamp: str
    status: str = "queued"
    error: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class Batch:
    checks: list[Check]
    settings: Settings
    result: Future = field(default_factory=Future)
    abort: HTTPException | None = None


class Whitelist:
    def __init__(self, path: Path = CONFIG_FILE):
        self.path = path
        self.entries: dict[str, tuple[Plugin, str]] = {}
        self._checked: dict[str, dict] = {}
        self._editors: dict[str, Editor] = {}
        self.paths: set[Path] = set()
        self._scan_scope = None
        self.roots: list[Path] = []
        self.skipped = 0
        self.raw = b""
        self._lock = threading.Lock()
        self._catalog: dict = {}
        self._revision = 0
        self._serial = 0
        # Only active checks take a thread. Each thread supervises a separate native process.
        self._pool = ThreadPoolExecutor(max_workers=MAX_INSTRUMENTS, thread_name_prefix="vst")
        self._waiting: deque[tuple[Batch, Check]] = deque()
        self._running = 0
        self._limit = check_limits()["auto"]
        self._reserved: dict[str, Check] = {}
        self._recent: deque[Check] = deque(maxlen=MAX_INSTRUMENTS)
        self._finished = self._failed = 0

    def _read(self) -> bytes:
        if self.path.is_symlink():
            raise HTTPException(409, "Use a regular config.yaml file in the checkout.")
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return b"instruments: {}\n"

    def scan(self, full: bool) -> dict:
        roots = fixed_drives() if full else standard_folders()
        if full and not roots:
            raise HTTPException(400, "Full drive scanning is available on Windows.")
        # A drive scan should never hold up a native check or a completed batch.
        paths, skipped = discover(roots)
        with self._lock:
            raw = self._read()
            if self._reserved and self.raw != raw:
                raise HTTPException(409, "Configuration changed. Rescan after checks finish.")
            self.roots, self.paths, self.skipped = roots, paths, skipped
            self._refresh(raw)
            self._scan_scope = "all_drives" if full else "standard"
            return self._view()

    def catalog_snapshot(self) -> LibrarySnapshot:
        """Share the scan scope and observed metadata without sharing action IDs or controls."""
        with self._lock:
            inspected = {}
            for stamp, editor in self._editors.items():
                state = editor.state
                if not state.get("member") and state.get("metadata"):
                    inspected[stamp] = state["metadata"]
            checks = {c.stamp: "failed" for c in self._recent if c.status == "failed"}
            checks.update({c.stamp: "checking" for c in self._reserved.values()})
            return LibrarySnapshot(
                paths=self.paths if self._scan_scope else None,
                scope=self._scan_scope or "standard",
                checked=self._checked,
                inspected=inspected,
                checks=checks,
            )

    def _refresh(self, raw: bytes, approved: dict[str, dict] | None = None) -> None:
        try:
            settings = parse_config(raw, self.path)
        except (yaml.YAMLError, ValueError) as exc:
            raise HTTPException(
                409, "Fix the invalid config.yaml and rescan. No changes saved."
            ) from exc
        # Reuse IDs only for unchanged installations. A pending approval stays bound
        # to its original plugin and fingerprint even if the scan scope changes.
        previous = {entry: key for key, entry in self.entries.items()} if raw == self.raw else {}
        previous.update({(c.plugin, c.stamp): c.key for c in self._reserved.values()})
        entries = {}
        rows = []
        checked = {}
        approved = approved or {}
        for plugin in inventory(self.paths, settings):
            stamp = plugin.fingerprint()
            # A saved alias alone is not proof of a successful native check.
            # Bind that evidence to the current installation for this admin session.
            if plugin.allowed and stamp and (plugin.alias in approved or stamp in self._checked):
                checked[stamp] = approved.get(plugin.alias, self._checked.get(stamp, {}))
            key = previous.get((plugin, stamp)) or secrets.token_urlsafe(18)
            entries[key] = (plugin, stamp)
            rows.append(
                {
                    "id": key,
                    "name": plugin.name,
                    "path": str(plugin.path),
                    "kind": plugin.kind,
                    "checked_instrument": stamp in checked,
                    "native": checked.get(stamp),
                    "categories": plugin.categories,
                    "version": plugin.version,
                    "vendor": plugin.vendor,
                    "alias": plugin.alias,
                    "allowed": plugin.allowed,
                    "present": bool(stamp),
                }
            )
        self.raw = raw
        self.entries = entries
        self._checked = checked
        stamps = {stamp for _, stamp in entries.values()}
        self._editors = {s: e for s, e in self._editors.items() if s in stamps or e.busy}
        self._revision += 1
        self._catalog = {
            "plugins": rows,
            "slots_remaining": MAX_INSTRUMENTS - len(settings.instruments),
            "check_limits": check_limits(),
            "folders": [str(root) for root in self.roots],
            "skipped": self.skipped,
            "can_scan_drives": os.name == "nt",
            "sample_rate": settings.sample_rate,
            "bit_depth": settings.bit_depth,
        }

    def progress(self, revision: str | None = None) -> dict:
        with self._lock:
            return self._view(revision)

    def _view(self, revision: str | None = None) -> dict:
        # Polls carry only the work report until a scan or a commit changes the library.
        self._serial += 1
        pending = list(self._reserved.values())
        active = [c.alias for c in pending if c.status == "checking"]
        work = {
            "limit": self._limit,
            "active": active,
            "total": self._finished + len(pending),
            "completed": self._finished + sum(c.status in ("passed", "failed") for c in pending),
            "failed": self._failed + sum(c.status == "failed" for c in pending),
            "items": [
                {
                    "id": c.key,
                    "name": c.plugin.name,
                    "alias": c.alias,
                    "status": c.status,
                    "error": c.error,
                    "pending": is_pending,
                }
                for group, is_pending in ((pending, True), (self._recent, False))
                for c in group
            ],
        }
        return {
            **(self._catalog if revision != str(self._revision) else {}),
            "revision": self._revision,
            "serial": self._serial,
            "slots_remaining": self._catalog.get("slots_remaining", 0) - len(pending),
            "work": work,
            "editors": {
                key: self._editors[stamp].state
                for key, (_, stamp) in self.entries.items()
                if stamp in self._editors
            },
        }

    def set_parallel_checks(self, parallel_checks: int | None) -> dict:
        with self._lock:
            self._limit = check_limits()["auto"] if parallel_checks is None else parallel_checks
            self._dispatch()
            return self._view()

    def set_parallel_loads(self, limit: int | None):
        """Persist the choice so the next startup can use it before a browser connects."""
        with self._lock:
            raw = self._read()
            if self.raw and self.raw != raw:
                raise HTTPException(409, "Configuration changed. Rescan before editing.")
            try:
                settings = parse_config(raw, self.path)
            except (ValueError, yaml.YAMLError) as exc:
                raise HTTPException(
                    409, "Fix config.yaml before changing startup settings."
                ) from exc
            if settings.parallel_loads != limit:
                self.raw = raw
                settings.parallel_loads = limit
                self._save(_update_yaml(raw, [], False, settings, self.path), [])
            return self._view()

    def open_editor(self, key: str, member: int | None = None) -> dict:
        with self._lock:
            self._validate_ids([(key, "")])
            plugin, stamp = self.entries[key]
            if not stamp or plugin.fingerprint() != stamp:
                raise HTTPException(409, "The plugin changed or is missing. Rescan first.")
            previous = self._editors.get(stamp)
            choices = previous.state.get("choices", []) if previous else []
            if member is not None and not 0 <= member < len(choices):
                raise HTTPException(422, "Select a member of this plugin bundle.")
            name = choices[member] if member is not None else None
            self._editors[stamp] = Editor(plugin, stamp, choices, name)
            return self._view()

    def change(self, key: str, allow: bool, alias: str) -> dict:
        if allow:
            result = self.enable_many([(key, alias)])
            if alias in result["failed"]:
                raise HTTPException(422, result["failed"][alias])
            return result
        with self._lock:
            self._validate_ids([(key, alias)])
            plugin, _ = self.entries[key]
            if not plugin.allowed or plugin.alias != alias:
                raise HTTPException(409, "The alias or its access has changed. Rescan first.")
            settings = parse_config(self.raw, self.path)
            settings.disabled_instruments[alias] = settings.instruments.pop(alias)
            self._save(_update_yaml(self.raw, [alias], False, settings, self.path), [])
            return self._view()

    def _validate_ids(self, items: list[tuple[str, str]]) -> None:
        if not items or len({key for key, _ in items}) != len(items):
            raise HTTPException(422, "Select each plugin only once.")
        if self.raw != self._read() or any(key not in self.entries for key, _ in items):
            raise HTTPException(409, "The library changed. Rescan before editing.")
        reserved = {
            (c.plugin.path, c.plugin.plugin_name, c.plugin.alias) for c in self._reserved.values()
        }
        for key, alias in items:
            plugin, stamp = self.entries[key]
            if stamp in self._editors and self._editors[stamp].busy:
                raise HTTPException(409, "Close this plugin’s editor before making another change.")
            if (
                alias in self._reserved
                or (plugin.path, plugin.plugin_name, plugin.alias) in reserved
            ):
                raise HTTPException(409, "This instrument or alias is already being checked.")

    @staticmethod
    def _add(settings: Settings, check: Check) -> None:
        alias, plugin = check.alias, check.plugin
        active, inactive = settings.instruments, settings.disabled_instruments
        if alias in active or (not plugin.alias and alias in inactive):
            raise HTTPException(409, f"Alias '{alias}' is already in use. Choose another.")
        active[alias] = (
            inactive.pop(alias)
            if plugin.alias
            else Instrument(vst3=str(plugin.path), plugin_name=plugin.plugin_name)
        )

    def enable_many(
        self,
        items: list[tuple[str, str]],
        parallel_checks: int | None = None,
        background: bool = False,
    ) -> dict:
        with self._lock:
            self._validate_ids(items)
            settings = parse_config(self.raw, self.path)
            free = MAX_INSTRUMENTS - len(settings.instruments) - len(self._reserved)
            if len(items) > free:
                raise HTTPException(409, f"Only {free} whitelist slots remain.")
            checks = []
            for key, alias in items:
                plugin, stamp = self.entries[key]
                if plugin.allowed or (plugin.alias and alias != plugin.alias):
                    raise HTTPException(409, "The alias or its access has changed. Rescan first.")
                if not stamp or plugin.fingerprint() != stamp:
                    raise HTTPException(409, "The plugin changed or is missing. Rescan first.")
                editor = self._editors.get(stamp)
                if plugin.kind == "effect" or (
                    plugin.kind == "unknown"
                    and editor
                    and not editor.state.get("member")
                    and editor.state.get("metadata", {}).get("kind") == "effect"
                ):
                    raise HTTPException(422, "Effects cannot receive MIDI routes.")
                check = Check(key, alias, plugin, stamp)
                self._add(settings, check)
                checks.append(check)

            # Validate the entire reviewed edit before any plugin code runs.
            _update_yaml(self.raw, [c.alias for c in checks], True, settings, self.path)
            if not self._reserved:
                self._recent.clear()
                self._finished = self._failed = 0
                self._limit = check_limits()["auto"] if parallel_checks is None else parallel_checks
            batch = Batch(checks, settings)
            for check in checks:
                self._reserved[check.alias] = check
                self._waiting.append((batch, check))
            self._dispatch()
            if background:
                return self._view()
        return batch.result.result()

    def _dispatch(self) -> None:
        while self._waiting and self._running < self._limit:
            batch, check = self._waiting.popleft()
            self._running += 1
            check.status = "checking"
            self._pool.submit(self._probe, batch, check)

    def _probe(self, batch: Batch, check: Check) -> None:
        try:
            with self._lock:
                if batch.abort:
                    raise batch.abort
                if self.raw != self._read() or check.plugin.fingerprint() != check.stamp:
                    raise HTTPException(409, "Configuration or plugin changed. Rescan first.")
            result = check_instrument(batch.settings, check.alias)
            if isinstance(result, dict):
                check.metadata = result
            failure = None
        except HTTPException as exc:
            failure = exc
        except Exception:
            logging.exception("Unexpected instrument check error")
            failure = HTTPException(500, "Instrument check stopped. Check the host log.")

        with self._lock:
            self._running -= 1
            check.status = "failed" if failure else "passed"
            if failure:
                check.error = failure.detail
                if failure.status_code != 422:
                    batch.abort = failure
            if all(c.status in ("passed", "failed") for c in batch.checks):
                self._finish(batch)
            self._dispatch()

    def _finish(self, batch: Batch) -> None:
        # Other approvals and removals may have committed during native checks.
        # Reapply this batch to the latest host-approved bytes, never an external edit.
        enabled = [c.alias for c in batch.checks if c.status == "passed"]
        failed = {c.alias: c.error for c in batch.checks if c.error}
        try:
            if batch.abort:
                raise batch.abort
            if enabled:
                settings = parse_config(self.raw, self.path)
                for check in batch.checks:
                    if check.status == "passed":
                        self._add(settings, check)
                updated = _update_yaml(self.raw, enabled, True, settings, self.path)
                self._save(updated, batch.checks)
        except HTTPException as exc:
            batch.abort = exc
        except Exception:
            logging.exception("Cannot save instrument checks")
            batch.abort = HTTPException(500, "Cannot update config.yaml. Check the host log.")

        for check in batch.checks:
            del self._reserved[check.alias]
            if batch.abort:
                check.status, check.error = "failed", batch.abort.detail
            elif check.status == "passed":
                check.status = "enabled"
            self._recent.append(check)
            self._finished += 1
            self._failed += int(check.status == "failed")
        if batch.abort:
            batch.result.set_exception(batch.abort)
        else:
            batch.result.set_result({**self._view(), "enabled": enabled, "failed": failed})

    def _save(self, updated: bytes, checks: list[Check]) -> None:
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
            if self.raw != self._read() or any(c.plugin.fingerprint() != c.stamp for c in checks):
                raise HTTPException(
                    409, "Configuration or plugin changed during validation. Rescan first."
                )
            temp.replace(self.path)
            self.raw = updated
            self._refresh(updated, {c.alias: c.metadata for c in checks if c.status == "passed"})
