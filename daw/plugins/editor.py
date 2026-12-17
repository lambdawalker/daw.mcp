"""Temporary VST3 editor on the host desktop. Never touches a saved patch or config."""

import json
import logging
import multiprocessing
import os
import threading
from multiprocessing.connection import Connection

from daw.plugins.inventory import Plugin, clean_metadata, native_metadata
from daw.plugins.window import prepare_desktop, show_editor


def _show(pipe: Connection, plugin: Plugin, stamp: str, member: str | None) -> None:
    """Called on the main thread of a dedicated child, including on Windows."""
    os.environ.pop("DAW_API_TOKEN", None)
    prepare_desktop()
    from pedalboard import VST3Plugin

    from daw.plugins.instruments import inspect_parameters, module_path

    with pipe:
        if not stamp or plugin.fingerprint() != stamp:
            raise ValueError("The plugin changed before opening.")
        path = str(module_path(plugin.path))
        try:
            instance = VST3Plugin(path, plugin_name=member or plugin.plugin_name)
        except (ImportError, ValueError, RuntimeError):
            # A shell may lack a manifest. Never silently pick its first plugin.
            if member or plugin.plugin_name:
                raise
            names = VST3Plugin.get_plugin_names_for_file(path)
            if len(names) < 2:
                raise
            pipe.send_bytes(json.dumps({"choices": names}).encode())
            return
        pipe.send_bytes(json.dumps({"metadata": native_metadata(instance)}).encode())

        # Pedalboard runs the native message loop here until the window closes.
        try:
            show_editor(instance, (member or plugin.name) + " · daw.mcp")
        except RuntimeError as exc:
            if "no available editor" not in str(exc).lower():
                raise
            # Some VSTs expose controls exclusively through the host.
            parameters = []
            for name, param in inspect_parameters(instance).items():
                value = f"{param.value:.6g}" if isinstance(param.value, float) else str(param.value)
                if param.units:
                    value += " " + param.units
                parameters.append([name.replace("_", " "), value])
                if len(parameters) >= 128:
                    break
            pipe.send_bytes(json.dumps({"parameters": parameters}).encode())
        else:
            pipe.send_bytes(b"{}")


def _controls(data: object) -> list[list[str]]:
    if not isinstance(data, list):
        return []
    return [
        item
        for item in data[:128]
        if isinstance(item, list)
        and len(item) == 2
        and all(isinstance(s, str) and s.isprintable() and len(s) <= 256 for s in item)
    ]


class Editor:
    """Publish complete snapshots while a watcher waits for this one native window."""

    def __init__(self, plugin: Plugin, stamp: str, choices: list[str], member: str | None):
        self.state = {"status": "opening", "choices": choices, "member": member}
        threading.Thread(target=self._watch, args=(plugin, stamp, member), daemon=True).start()

    @property
    def busy(self) -> bool:
        return self.state["status"] in ("opening", "open")

    def _watch(self, plugin: Plugin, stamp: str, member: str | None):
        context = multiprocessing.get_context("spawn")
        receive, send = context.Pipe(duplex=False)
        process = context.Process(target=_show, args=(send, plugin, stamp, member), daemon=True)
        error = "Could not load this VST3. Check its installation, license and the host log."
        try:
            with receive:
                with send:
                    process.start()
                if not receive.poll(120):
                    error = "The plugin took too long to open. Check the host log."
                    raise TimeoutError(error)
                # Treat replies from native code as data. Never unpickle them.
                result = json.loads(receive.recv_bytes(maxlength=512 * 1024))
                if "choices" in result:
                    names = result["choices"]
                    if (
                        not isinstance(names, list)
                        or not names
                        or not all(
                            isinstance(n, str) and n.isprintable() and 0 < len(n) <= 256
                            for n in names
                        )
                    ):
                        raise ValueError("Invalid plugin names")
                    self.state = {"status": "choose", "choices": names}
                    return
                metadata = clean_metadata(result["metadata"])
                error = "The editor could not be displayed or closed unexpectedly. Check the host desktop and log."
                self.state = {**self.state, "status": "open", "metadata": metadata}
                # Read the reply before joining so even a large parameter list
                # cannot block the child while it writes to the pipe.
                result = json.loads(receive.recv_bytes(maxlength=512 * 1024))
            process.join(timeout=5)
            if process.exitcode != 0:
                raise RuntimeError(error)
            if "parameters" in result:
                self.state = {
                    **self.state,
                    "status": "parameters",
                    "parameters": _controls(result["parameters"]),
                }
            else:
                self.state = {**self.state, "status": "closed"}
        except Exception:
            logging.exception("VST3 editor for %s failed", plugin.name)
            self.state = {**self.state, "status": "failed", "error": error}
        finally:
            if process.pid is not None:
                process.join(timeout=1)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
                process.close()
