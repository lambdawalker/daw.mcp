"""Discover local VST3 files and bundle classes without running plugin code."""

import hashlib
import json
import os
import stat
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import json5

from models import Settings


def standard_folders() -> list[Path]:
    home = Path.home()
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
        folders = [local / "Programs/Common/VST3"]
        for key in ("COMMONPROGRAMFILES", "COMMONPROGRAMW6432", "COMMONPROGRAMFILES(X86)"):
            if base := os.environ.get(key):
                folders.append(Path(base) / "VST3")
        folders.append(
            Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Common Files/VST3"
        )
    elif sys.platform == "darwin":
        folders = [home / "Library/Audio/Plug-Ins/VST3", Path("/Library/Audio/Plug-Ins/VST3")]
    else:
        folders = [home / ".vst3", Path("/usr/lib/vst3"), Path("/usr/local/lib/vst3")]
    for key in ("DAW_VST3_DIRS", "VST3_PATH"):
        folders.extend(Path(p).expanduser() for p in os.environ.get(key, "").split(os.pathsep) if p)
    return list(
        dict.fromkeys(p for p in folders if p.is_absolute() and not p.drive.startswith("\\\\"))
    )


def fixed_drives() -> list[Path]:
    """An optional full scan covers Windows fixed disks, excluding network drives."""
    if os.name != "nt":
        return []
    import ctypes

    return [
        Path(root)
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        if ctypes.windll.kernel32.GetDriveTypeW(root := letter + ":\\") == 3
    ]


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def discover(roots: list[Path]) -> tuple[set[Path], int]:
    # Avoid retaining a Path for every directory of a full disk scan.
    pending = list(dict.fromkeys(roots))
    found = set()
    skipped = 0
    while pending:
        folder = pending.pop()
        try:
            if _link(folder.lstat()):
                continue
            if folder.suffix.lower() == ".vst3":
                found.add(folder.resolve(strict=True))
                continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        directory = entry.is_dir(follow_symlinks=False)
                        vst = entry.name.lower().endswith(".vst3")
                        if not directory and not vst:
                            continue
                        if _link(entry.stat(follow_symlinks=False)):
                            continue
                        path = Path(entry.path)
                        if vst and (directory or entry.is_file(follow_symlinks=False)):
                            found.add(path.resolve(strict=True))
                        elif directory:
                            pending.append(path)
                    except OSError:
                        skipped += 1
        except FileNotFoundError:
            continue
        except OSError:
            skipped += 1
    return found, skipped


def _label(value: object) -> str:
    return (
        value.strip()
        if isinstance(value, str) and value.isprintable() and len(value) <= 256
        else ""
    )


def _kind(tags: object) -> str:
    # Module info usually lists tags. Some vendors keep the factory's pipe-separated form.
    if isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, list):
        return "unknown"
    categories = {
        tag.strip().casefold()
        for group in tags
        if isinstance(group, str)
        for tag in group.split("|")
    }
    if "instrument" in categories:
        return "instrument"
    return "effect" if "fx" in categories else "unknown"


def _parse_classes(data: bytes) -> dict[str, tuple[str, str, str]]:
    # Most manifests are plain JSON. VST3 also permits JSON5 comments,
    # trailing commas and single-quoted strings.
    text = data.decode("utf-8-sig")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = json5.loads(text)
    factory = doc.get("Factory Info")
    vendor = _label(factory.get("Vendor")) if isinstance(factory, dict) else ""
    version = _label(doc.get("Version"))
    classes = {}
    for item in doc.get("Classes", []):
        if not isinstance(item, dict):
            continue
        name = _label(item.get("Name"))
        if not name or item.get("Category") != "Audio Module Class":
            continue
        classes[name] = (
            _kind(item.get("Sub Categories")),
            _label(item.get("Vendor")) or vendor,
            _label(item.get("Version")) or version,
        )
    return classes


_cached_classes = lru_cache(maxsize=512)(_parse_classes)


def _classes(path: Path) -> dict[str, tuple[str, str, str]]:
    """Read the optional Steinberg manifest. Older binaries may have no metadata."""
    if not path.is_dir():
        return {}
    for relative in ("Contents/Resources/moduleinfo.json", "Contents/moduleinfo.json"):
        manifest = path / relative
        try:
            if not manifest.is_file() or manifest.resolve() != manifest:
                continue
            with manifest.open("rb") as source:
                data = source.read(2_000_001)
            if len(data) > 2_000_000:
                continue
            # A refresh after each batch can revisit hundreds of unchanged files.
            # Cache only small manifests, keyed by content so edits take effect immediately.
            if len(data) <= 16_384:
                return _cached_classes(data)
            return _parse_classes(data)
        except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
            continue
    return {}


@dataclass(frozen=True)
class Plugin:
    path: Path
    name: str
    plugin_name: str | None
    kind: str = "unknown"
    vendor: str = ""
    version: str = ""
    alias: str | None = None
    allowed: bool = False

    def fingerprint(self) -> str:
        # Bind an action to a server-discovered file and class, never a submitted path.
        from instruments import module_path

        identity = (str(self.path), self.plugin_name, self.alias, self.allowed)
        try:
            module = module_path(self.path)
            info = module.stat()
            if module.resolve(strict=True) != module:
                return ""
            return hashlib.sha256(
                repr((*identity, info.st_ino, info.st_size, info.st_mtime_ns)).encode()
            ).hexdigest()
        except (OSError, ValueError, RuntimeError):
            return ""


def inventory(paths: set[Path], settings: Settings) -> list[Plugin]:
    configured = {}
    for enabled, aliases in ((True, settings.instruments), (False, settings.disabled_instruments)):
        for alias, spec in aliases.items():
            path = Path(spec.vst3)
            # An existing Windows config may point at the binary inside a bundle.
            for parent in path.parents:
                if parent.suffix.lower() == ".vst3" and parent in paths:
                    path = parent
                    break
            configured.setdefault(path, []).append((alias, spec.plugin_name, enabled))
    rows = []
    for path in sorted(paths.union(configured), key=lambda p: str(p).casefold()):
        classes = _classes(path)
        aliases = configured.get(path, [])
        for alias, selected, allowed in aliases:
            name = selected or (next(iter(classes)) if len(classes) == 1 else path.stem)
            attrs = classes.get(name, ("unknown", "", ""))
            rows.append(Plugin(path, name, selected, *attrs, alias, allowed))
        if path not in paths:
            continue
        if not classes and not aliases:
            rows.append(Plugin(path, path.stem, None))
        for name, attrs in classes.items():
            if any(
                selected == name or (not selected and len(classes) == 1)
                for _, selected, _ in aliases
            ):
                continue
            rows.append(Plugin(path, name, name if len(classes) > 1 else None, *attrs))
    return sorted(rows, key=lambda p: (p.name.casefold(), p.alias or ""))
