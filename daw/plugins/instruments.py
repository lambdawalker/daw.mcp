"""Trusted local plugin loading and the bounded, public parameter surface."""

import logging
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from pedalboard import VST3Plugin

from daw.plugins.models import Instrument
from daw.render.midi import InvalidRender
from daw.schema import Parameters, Value

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Parameter:
    name: str
    type: str
    value: Value
    units: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple[str, ...] = ()

    def accepts(self, value: Value) -> bool:
        if self.type == "boolean":
            return isinstance(value, bool)
        if self.type == "enum":
            return isinstance(value, str) and value in self.choices
        if type(value) not in (float, int) or not self.minimum <= value <= self.maximum:
            return False
        if self.step:
            steps = (value - self.minimum) / self.step
            return math.isfinite(steps) and math.isclose(
                steps, round(steps), rel_tol=0, abs_tol=1e-6
            )
        return True


def _displayable(text: str) -> bool:
    return (
        bool(text.strip())
        and len(text) <= 128
        and text.isprintable()
        and not any(char in text for char in ("/", "\\", ":", ".."))
    )


def inspect_parameters(plugin: VST3Plugin) -> dict[str, Parameter]:
    """Expose plain values only. Never forward raw metadata, objects or instance attributes."""
    result = {}
    reserved = set(dir(type(plugin))) | {
        "bypass",
        "factory_presets",
        "program",
        "preset",
        "raw_state",
        "preset_data",
    }
    for name, parameter in plugin.parameters.items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", name)
            or name in reserved
            or not getattr(parameter, "is_automatable", True)
            or getattr(parameter, "is_meta_parameter", False)
        ):
            continue
        try:
            current = getattr(plugin, name)
            if parameter.type is float:
                lo, hi = float(parameter.min_value), float(parameter.max_value)
                value = float(current)
                if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi and lo <= value <= hi):
                    continue
                units = parameter.units
                step = parameter.step_size
                result[name] = Parameter(
                    name,
                    "number",
                    value,
                    units if units and _displayable(units) else None,
                    lo,
                    hi,
                    step if step and math.isfinite(step) and step > 0 else None,
                )
            elif parameter.type is bool:
                result[name] = Parameter(name, "boolean", bool(current))
            elif parameter.type is str:
                choices = tuple(dict.fromkeys(str(v) for v in parameter.valid_values))
                if (
                    2 <= len(choices) <= 128
                    and str(current) in choices
                    and all(map(_displayable, choices))
                ):
                    result[name] = Parameter(name, "enum", str(current), choices=choices)
        except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
            log.warning("Omitting unreadable parameter %s", name)
    return result


def exposed_parameters(spec: Instrument, plugin: VST3Plugin) -> dict[str, Parameter]:
    schema = inspect_parameters(plugin) if spec.expose != [] else {}
    if spec.expose is not None:
        if set(spec.expose) - schema.keys():
            raise ValueError("Configured parameter is unavailable")
        schema = {key: schema[key] for key in spec.expose}
    return schema


def validate_values(schema: dict[str, Parameter], values: Parameters) -> None:
    for name, value in values.items():
        if name not in schema or not schema[name].accepts(value):
            raise InvalidRender(f"Unknown or invalid parameter: {name}")


def apply_values(plugin: VST3Plugin, values: Parameters) -> None:
    # The caller validates every override against the startup schema first.
    # Use the parameter object, never setattr with a client-controlled name.
    if values:
        params = plugin.parameters
        for name, value in values.items():
            parameter = params[name]
            parameter.raw_value = parameter.get_raw_value_for(value)


def module_path(path: Path) -> Path:
    # On Windows a .vst3 can be a file or a bundle. Some JUCE scanners
    # require the exact x64 module inside the configured bundle.
    if os.name == "nt" and path.is_dir():
        module = path / "Contents" / "x86_64-win" / path.name
        if module.is_file():
            if not module.resolve().is_relative_to(path.resolve()):
                raise ValueError("VST3 module outside its configured bundle")
            path = module
    return path


def open_instrument(
    spec: Instrument, *, capture: bool = False, progress: Callable[[str], None] | None = None
) -> VST3Plugin:
    if progress:
        progress("plugin")
    plugin = VST3Plugin(str(module_path(Path(spec.vst3))), plugin_name=spec.plugin_name)
    if not plugin.is_instrument:
        raise ValueError("Configured VST3 is not an instrument")
    if spec.preset:
        if progress:
            progress("preset")
        plugin.load_preset(spec.preset)
    if spec.state and (not capture or Path(spec.state).exists()):
        if progress:
            progress("reading")
        path = Path(spec.state)
        if spec._configured and path.resolve() != path.absolute():
            raise ValueError("Invalid configured state location")
        state = path.read_bytes()
        if spec._configured and sha256(state).hexdigest() != spec._configured.digest:
            raise ValueError("Saved plugin state is damaged")
        if not state:
            raise ValueError("Empty plugin state")
        if progress:
            progress("restoring")
        plugin.raw_state = state
    if spec.defaults:
        if progress:
            progress("defaults")
        validate_values(inspect_parameters(plugin), spec.defaults)
        apply_values(plugin, spec.defaults)
    return plugin
