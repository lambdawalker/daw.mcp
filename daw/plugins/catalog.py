"""Read-only VST suggestions for render clients. No native checks or editor actions."""

import json
import re
import threading
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from daw import ROOT
from daw.config.models import Settings
from daw.plugins.inventory import Plugin, discover, inventory, standard_folders


@dataclass(frozen=True)
class LibrarySnapshot:
    # The host replaces the path set on each scan. A headless server starts with no scan.
    paths: set[Path] | None = None
    scope: str = "standard"
    checked: dict[str, dict] = field(default_factory=dict)
    inspected: dict[str, dict] = field(default_factory=dict)
    checks: dict[str, str] = field(default_factory=dict)


def _key(name: str) -> str:
    return " ".join(name.lower().split())


@cache
def _descriptions():
    data = json.loads((ROOT / "admin_ui").joinpath("plugin_catalog.json").read_text("utf-8"))
    return {
        _key(name): {
            **product,
            "group": data["groups"].get(product["category"], product["category"]),
        }
        for product in data["products"]
        for name in product["names"]
    }


def _label(text: str) -> str:
    # Native and manifest labels can contain local paths. Never forward them verbatim.
    if not text or len(text) > 256 or not text.isprintable():
        return ""
    if "\\" in text or re.search(r"(?:^|[\s:=~.(/])/|/[^/]+/", text):
        return ""
    return text


def _describe(plugin: Plugin, stamp: str, library: LibrarySnapshot, failures: set[str]):
    native = library.inspected.get(stamp) or library.checked.get(stamp) or {}
    hints = _descriptions()
    hint = hints.get(_key(plugin.name)) or hints.get(_key(native.get("name", "")), {})
    if plugin.kind != "unknown":
        kind, source = plugin.kind, "vst3"
    elif stamp in library.checked:
        kind, source = "instrument", "check"
    elif native.get("kind") in ("instrument", "effect"):
        kind, source = native["kind"], "native"
    elif hint:
        kind, source = hint["kind"], "catalog"
    else:
        kind, source = "unknown", "unknown"
    if {kind, hint.get("kind")} == {"instrument", "effect"}:
        hint = {}

    categories = {}
    for value in (*plugin.categories, *native.get("categories", ())):
        if label := _label(value):
            categories.setdefault(label.casefold(), label)
    if not categories and hint:
        categories["catalog"] = hint["group"]
    if not stamp:
        status = "missing"
    elif plugin.allowed:
        status = "failed" if plugin.alias in failures else "enabled"
    else:
        status = library.checks.get(stamp, "disabled")

    # Explicit allowlist. Never return a dashboard row, saved patch or inactive alias.
    return {
        "name": _label(plugin.name),
        "developer": _label(plugin.vendor or native.get("vendor", "")) or hint.get("developer", ""),
        "version": _label(plugin.version or native.get("version", "")),
        "kind": kind,
        "kind_source": source,
        "categories": list(categories.values()),
        "description": hint.get("description") or _label(native.get("description", "")),
        "enabled": plugin.allowed,
        "alias": plugin.alias if plugin.allowed else None,
        "present": bool(stamp),
        "status": status,
    }


class PluginCatalog:
    """Cache discovery between requests. A dashboard scan or configuration edit supersedes it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._paths = None
        self._settings = None
        self._entries = []

    def _snapshot(self, library: LibrarySnapshot, settings: Settings):
        with self._lock:
            paths = library.paths
            if paths is None:
                if self._paths is None:
                    paths, _ = discover(standard_folders())
                else:
                    paths = self._paths
            if self._paths is not paths or self._settings is not settings:
                self._entries = [(p, p.fingerprint()) for p in inventory(paths, settings)]
                self._paths, self._settings = paths, settings
            return self._entries

    def page(self, library, settings, failures, *, q, kind, status, offset, limit):
        entries = self._snapshot(library, settings)
        words = q.casefold().split()
        plugins = []
        total = 0
        for plugin, stamp in entries:
            item = _describe(plugin, stamp, library, failures)
            spec = settings.instruments.get(plugin.alias)
            if spec and spec._configured:
                item.update(spec._configured.public())
                item["kind"], item["kind_source"] = "instrument", "configured"
            if not item["name"] or (status and item["status"] != status):
                continue
            if kind and item["kind"] != kind:
                continue
            if words:
                text = " ".join(
                    (
                        item["name"],
                        item["developer"],
                        item["description"],
                        item["alias"] or "",
                        *(a["name"] for a in item.get("articulations", [])),
                        *item["categories"],
                    )
                ).casefold()
                if not all(word in text for word in words):
                    continue
            if offset <= total < offset + limit:
                plugins.append(item)
            total += 1
        return {
            "scope": library.scope,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
            "plugins": plugins,
        }
