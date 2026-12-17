"""Optional local speaker output. Opening Studio must not probe audio hardware."""

from contextlib import contextmanager

from daw.studio.models import ProjectError


def outputs():
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        return {"devices": [], "default": None}
    try:
        apis = sd.query_hostapis()
        devices = [
            {"id": i, "name": d["name"], "api": apis[d["hostapi"]]["name"]}
            for i, d in enumerate(sd.query_devices())
            if d["max_output_channels"] >= 2
        ]
        return {"devices": devices, "default": int(sd.default.device[1])}
    except (sd.PortAudioError, OSError, RuntimeError):
        return {"devices": [], "default": None}


@contextmanager
def speakers(device, rate, frames):
    """PortAudio paces the producer. No native plugin calls in an audio callback."""
    try:
        import sounddevice as sd
    except (ImportError, OSError) as exc:
        raise ProjectError("PortAudio is unavailable. Select Browser output.") from exc
    try:
        output = sd.OutputStream(
            device=device,
            samplerate=rate,
            channels=2,
            blocksize=frames,
            dtype="float32",
            latency="low",
        )
    except (sd.PortAudioError, ValueError) as exc:
        raise ProjectError(
            "Audio device unavailable. Check the device and sample rate, or select Browser output."
        ) from exc
    with output as stream:
        yield stream
