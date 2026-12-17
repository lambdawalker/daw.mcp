"""Host-side transactions for the local VST3 catalog."""

import logging
import os
import secrets
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

import yaml
from fastapi import HTTPException
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from daw.config.files import (
    EMPTY_LIBRARY,
    INSTRUMENTS_FILE,
    editable,
    encode,
    parse_instruments,
    read_bytes,
    staged,
)
from daw.config.models import HostSettings, Settings
from daw.config.parallel import check_limits
from daw.plugins.catalog import LibrarySnapshot
from daw.plugins.editor import Editor
from daw.plugins.inventory import (
    Plugin,
    clean_metadata,
    discover,
    fixed_drives,
    inventory,
    standard_folders,
)
from daw.plugins.models import Instrument, InstrumentLibrary
from daw.render.worker import RenderWorker
from daw.schema import MAX_INSTRUMENTS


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
    raw: bytes, aliases: list[str], allow: bool, expected: InstrumentLibrary, path: Path
) -> bytes:
    # Round-trip local comments, relative paths, FX and patch settings. The renderer's
    # strict loader is authoritative both before and after the edit.
    try:
        document = editable(raw)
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
        updated = encode(document)
        if parse_instruments(updated, path) != expected:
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
    def __init__(
        self,
        path: Path = INSTRUMENTS_FILE,
        *,
        host_settings: Callable[[], HostSettings] = HostSettings,
    ):
        self._host_settings = host_settings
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
        try:
            raw = read_bytes(self.path)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return raw if raw is not None else EMPTY_LIBRARY

    def presets(self, revision=None, edit=None):
        """Serialize sound edits with plugin approvals, without holding the lock for a GUI."""
        with self._lock:
            raw = self._read()
            version = sha256(raw).hexdigest()
            if revision is not None and revision != version:
                raise HTTPException(409, "Library changed. Reload the saved sounds first.")
            settings = parse_instruments(raw, self.path)
            if edit is None:
                return settings, version
            if self._reserved and raw != self.raw:
                raise HTTPException(409, "Library changed during checks. Rescan first.")
            if raw != self.raw:
                self._refresh(raw)
            previous = settings.configured_instruments.copy()
            edit(settings)
            records = settings.configured_instruments
            if records.keys() & self._reserved.keys():
                raise HTTPException(409, "This alias is currently being checked.")
            document = editable(raw)
            if records:
                # Quote user labels and aliases even if they look like YAML booleans.
                quote = SingleQuotedScalarString
                document["configured_instruments"] = {
                    quote(alias): {
                        "source": quote(item.source),
                        "digest": quote(item.digest),
                        "description": quote(item.description),
                        "articulations": [
                            {"note": a.note, "name": quote(a.name)} for a in item.articulations
                        ],
                    }
                    for alias, item in records.items()
                }
            else:
                document.pop("configured_instruments", None)
            updated = encode(document)
            if parse_instruments(updated, self.path) != settings:
                raise HTTPException(409, "Cannot safely preserve this library.")
            self._save(updated, [])
            retained = {p.path(self.path) for p in records.values()}
            retained.update(
                Path(s.state)
                for s in (*settings.instruments.values(), *settings.disabled_instruments.values())
                if s.state
            )
            for preset in previous.values():
                target = preset.path(self.path)
                try:
                    if target not in retained and target.resolve() == target.absolute():
                        target.unlink(missing_ok=True)
                except OSError:
                    logging.warning("Unable to clean up an unused configured instrument state")
            return settings, sha256(updated).hexdigest()

    def scan(self, full: bool) -> dict:
        roots = fixed_drives() if full else standard_folders()
        if full and not roots:
            raise HTTPException(400, "Full drive scanning is available on Windows.")
        # A drive scan should never hold up a native check or a completed batch.
        paths, skipped = discover(roots)
        with self._lock:
            raw = self._read()
            if self._reserved and self.raw != raw:
                raise HTTPException(409, "Instrument library changed. Rescan after checks finish.")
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
            settings = parse_instruments(raw, self.path)
        except (yaml.YAMLError, ValueError) as exc:
            raise HTTPException(
                409, "Fix the invalid instruments.yaml and rescan. No changes saved."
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
            settings = parse_instruments(self.raw, self.path)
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
    def _add(settings: InstrumentLibrary, check: Check) -> None:
        alias, plugin = check.alias, check.plugin
        active, inactive = settings.instruments, settings.disabled_instruments
        if (
            alias in settings.configured_instruments
            or alias in active
            or (not plugin.alias and alias in inactive)
        ):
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
            settings = parse_instruments(self.raw, self.path)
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
            try:
                host = self._host_settings()
            except (ValueError, yaml.YAMLError) as exc:
                raise HTTPException(409, "Fix host settings before checking instruments.") from exc
            batch = Batch(checks, Settings(**host.model_dump(), **settings.model_dump()))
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
                    raise HTTPException(409, "Library or plugin changed. Rescan first.")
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
                settings = parse_instruments(self.raw, self.path)
                for check in batch.checks:
                    if check.status == "passed":
                        self._add(settings, check)
                updated = _update_yaml(self.raw, enabled, True, settings, self.path)
                self._save(updated, batch.checks)
        except HTTPException as exc:
            batch.abort = exc
        except Exception:
            logging.exception("Cannot save instrument checks")
            batch.abort = HTTPException(500, "Cannot update instruments.yaml. Check the host log.")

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
        with staged(self.path, updated) as temp:
            if self.raw != self._read() or any(c.plugin.fingerprint() != c.stamp for c in checks):
                raise HTTPException(
                    409, "Library or plugin changed during validation. Rescan first."
                )
            temp.replace(self.path)
            self.raw = updated
            self._refresh(updated, {c.alias: c.metadata for c in checks if c.status == "passed"})
