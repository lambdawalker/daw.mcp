"""Report work the host would have to do, without changing its configured limits."""

from daw.config.models import HostSettings
from daw.studio.models import ProjectError, Song


class ArrangementLimit(ProjectError):
    def __init__(self, limits, *, live):
        self.limits = limits
        labels = {"max_parts": "Maximum parts", "max_events": "Maximum events"}
        changes = [
            f"{labels[key]} from {counts['configured']:,} to at least {counts['required']:,}"
            for key, counts in limits.items()
        ]
        action = "Live playback" if live else "This render"
        super().__init__(
            f"{action} exceeds the host limits. In Settings → MIDI input, raise "
            + " and ".join(changes)
            + ". Save changes and retry."
        )


def check_counts(settings: HostSettings, *, parts: int, events: int, live=False):
    limits = {}
    for name, required, configured in (
        ("max_parts", parts, settings.max_parts),
        ("max_events", events, settings.max_events),
    ):
        if required > configured:
            limits[name] = {"required": required, "configured": configured}
    if limits:
        raise ArrangementLimit(limits, live=live)


def check_live(song: Song, settings: HostSettings):
    # Every loaded track can become audible during a live edit, including muted ones.
    events = sum(2 * len(c.notes) + len(c.events) for t in song.tracks for c in t.clips)
    check_counts(settings, parts=len(song.tracks), events=events, live=True)
