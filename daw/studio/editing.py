"""Apply small agent or editor transactions to a private copy, then validate as a whole."""

from daw.studio.models import COLORS, MAX_CLIPS, MAX_TRACKS, Edits, ProjectError, Song, key


def find(items, identifier):
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get("id") == identifier:
            return index
    raise ProjectError("Unknown track or clip ID")


def apply(song: Song, edits: Edits) -> Song:
    data = song.model_dump()
    tracks = data["tracks"]
    for action in edits.operations:
        op, values = action.op, action.values.copy()
        target_track = op not in ("set_song", "add_track")
        target_clip = op in ("set_clip", "remove_clip", "append_notes")
        if target_track != bool(action.track) or target_clip != bool(action.clip):
            raise ProjectError("Incorrect track or clip target for this operation")
        if op.startswith("remove_") == bool(values):
            raise ProjectError("Supply values for edits and omit them for removals")
        if op.startswith("set_") and "id" in values:
            raise ProjectError("Object IDs are immutable")
        if op == "set_song":
            if "tracks" in values:
                raise ProjectError("Use track operations to edit the arrangement")
            data.update(values)
            continue
        if op == "add_track":
            if len(tracks) >= MAX_TRACKS:
                raise ProjectError("Track limit reached")
            values.setdefault("color", COLORS[len(tracks) % len(COLORS)])
            values.setdefault("id", key())
            values.setdefault("clips", [])
            tracks.append(values)
            continue
        i = find(tracks, action.track)
        track = tracks[i]
        if op == "remove_track":
            tracks.pop(i)
        elif op == "move_track":
            index = values.get("index")
            if set(values) != {"index"} or type(index) is not int or not 0 <= index < len(tracks):
                raise ProjectError("Provide a valid zero-based destination index")
            tracks.insert(index, tracks.pop(i))
        elif op == "set_track":
            if "clips" in values:
                raise ProjectError("Use clip operations to edit this track")
            if isinstance(values.get("fx"), dict) and isinstance(track.get("fx", {}), dict):
                values["fx"] = {**track.get("fx", {}), **values["fx"]}
            track.update(values)
        else:
            clips = track["clips"]
            if not isinstance(clips, list):
                raise ProjectError("Expected a list of clips")
            if op == "add_clip":
                if len(clips) >= MAX_CLIPS:
                    raise ProjectError("Clip limit reached")
                values.setdefault("id", key())
                clips.append(values)
                continue
            j = find(clips, action.clip)
            if op == "remove_clip":
                clips.pop(j)
            elif op == "append_notes":
                if set(values) != {"notes"} or not isinstance(values["notes"], list):
                    raise ProjectError("Supply a notes array")
                notes = clips[j].setdefault("notes", [])
                if not isinstance(notes, list):
                    raise ProjectError("Invalid notes")
                notes.extend(values["notes"])
            else:
                clips[j].update(values)
    return Song.model_validate(data)
