"""CPU-based defaults shared by loading and instrument checks."""

import os

from daw.schema import MAX_INSTRUMENTS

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
