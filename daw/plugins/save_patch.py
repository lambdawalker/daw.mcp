"""Capture a trusted local VST3 patch on the interactive Windows desktop."""

import argparse
import os
import tempfile
from pathlib import Path

from daw.config.files import read_library
from daw.plugins.instruments import open_instrument
from daw.plugins.window import prepare_desktop, show_editor


def capture_patch(instrument_id: str, overwrite: bool = False) -> Path:
    spec = read_library().instruments.get(instrument_id)
    if spec is None or not spec.state:
        raise ValueError("Choose a configured instrument with a .vststate destination in 'state'")
    target = Path(spec.state)
    if target.exists() and not overwrite:
        raise FileExistsError("Patch exists. Use --overwrite to edit and replace it.")

    prepare_desktop()
    plugin = open_instrument(spec, capture=True)
    show_editor(plugin, instrument_id + " · daw.mcp")
    state = bytes(plugin.raw_state)
    if not state:
        raise ValueError("The plugin returned empty state")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        temp = Path(staging) / "capture.vststate"
        with temp.open("xb") as file:
            file.write(state)
            file.flush()
            os.fsync(file.fileno())
        if overwrite:
            temp.replace(target)
        else:
            os.link(temp, target)  # Exclusive publication on NTFS, even if another capture won.
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Choose a patch, then close the native editor to save it."
    )
    parser.add_argument("instrument_id")
    parser.add_argument(
        "--overwrite", action="store_true", help="Open an existing state and replace it"
    )
    args = parser.parse_args()
    try:
        print(f"Saved {capture_patch(args.instrument_id, args.overwrite)}")
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
