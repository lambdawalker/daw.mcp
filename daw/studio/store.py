"""Local SQLite documents, atomic undo/redo and project-scoped audio blobs."""

import json
import sqlite3
import threading
import zlib
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from daw.studio.models import MAX_AUDIO, MAX_DOCUMENT, ProjectError, Song, key
from daw.studio.transport import Monitor, Transport

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, revision INTEGER NOT NULL,
 pos INTEGER NOT NULL, shared INTEGER NOT NULL, modified TEXT, actor TEXT, action TEXT
);
CREATE TABLE IF NOT EXISTS versions(
 project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 seq INTEGER NOT NULL, data BLOB NOT NULL, modified TEXT, actor TEXT, action TEXT,
 PRIMARY KEY(project, seq)
);
CREATE TABLE IF NOT EXISTS audio(
 project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 id TEXT, metadata TEXT, wav BLOB NOT NULL, PRIMARY KEY(project, id)
);
"""
HISTORY = 32
MAX_PROJECTS = 100


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def summary(row) -> dict:
    return {k: row[k] for k in ("id", "name", "revision", "modified", "actor", "action")} | {
        "shared": bool(row["shared"])
    }


def load(db, pid, local, revision=None):
    row = db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not row or (not local and not row["shared"]):
        raise ProjectError("Project not found or no longer shared", 404)
    if revision is not None and row["revision"] != revision:
        raise ProjectError("Project changed. Read the latest revision before editing.", 409)
    return row


def song_at(db, pid, pos):
    result = db.execute(
        "SELECT data FROM versions WHERE project=? AND seq=?", (pid, pos)
    ).fetchone()
    if not result:
        raise ProjectError("No more history in this direction", 409)
    return Song.model_validate_json(zlib.decompress(result[0]))


def document(db, row, song):
    pid = row["id"]
    history = [
        dict(r)
        for r in db.execute(
            "SELECT seq,modified,actor,action FROM versions WHERE project=? ORDER BY seq DESC",
            (pid,),
        )
    ]
    assets = [
        json.loads(r[0]) for r in db.execute("SELECT metadata FROM audio WHERE project=?", (pid,))
    ]
    return {
        **summary(row),
        "song": song.model_dump(),
        "end": song.end,
        "assets": assets,
        "history": history,
        "position": row["pos"],
        "can_undo": history[-1]["seq"] < row["pos"],
        "can_redo": history[0]["seq"] > row["pos"],
    }


def save_version(db, pid, pos, song, actor, action, modified):
    media = {r[0] for r in db.execute("SELECT id FROM audio WHERE project=?", (pid,))}
    if any(c.audio_id and c.audio_id not in media for t in song.tracks for c in t.clips):
        raise ProjectError("Audio must belong to this project")
    raw = song.model_dump_json().encode()
    if len(raw) > MAX_DOCUMENT:
        raise ProjectError("Project exceeds the document limit", 413)
    db.execute(
        "DELETE FROM versions WHERE project=? AND (seq>=? OR seq<=?)", (pid, pos, pos - HISTORY)
    )
    db.execute(
        "INSERT INTO versions VALUES (?,?,?,?,?,?)",
        (pid, pos, zlib.compress(raw, 3), modified, actor, action),
    )
    if db.execute("SELECT SUM(length(data)) FROM versions").fetchone()[0] > 512 * 1024**2:
        raise ProjectError("Project history storage is full", 507)


class Studio:
    """One host process owns the store. No client-controlled filenames or database queries."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.lock = threading.Lock()
        self.initialized = False
        self.transport = Transport()

    @contextmanager
    def connection(self):
        with self.lock:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = self.folder / "studio.sqlite3"
            if self.folder.is_symlink() or path.is_symlink():
                raise ProjectError("Use a local Studio directory", 503)
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                if not self.initialized:
                    db.executescript(SCHEMA)
                    self.initialized = True
                yield db

    def listing(self, local):
        with self.connection() as db:
            return [
                summary(row)
                for row in db.execute(
                    "SELECT * FROM projects WHERE shared OR ? ORDER BY modified DESC, rowid DESC",
                    (local,),
                )
            ]

    def create(self, local, song):
        pid, modified = key(), now()
        actor = "Host" if local else "AI"
        with self.connection() as db:
            if db.execute("SELECT COUNT(*) FROM projects").fetchone()[0] >= MAX_PROJECTS:
                raise ProjectError("Studio is full. Remove an unused project on the host.", 507)
            db.execute(
                "INSERT INTO projects VALUES (?,?,?,?,?,?,?,?)",
                (pid, song.name, 1, 1, not local, modified, actor, "Created project"),
            )
            save_version(db, pid, 1, song, actor, "Created project", modified)
            return document(db, load(db, pid, local), song)

    def get(self, local, pid, revision=None):
        with self.connection() as db:
            row = load(db, pid, local, revision)
            return document(db, row, song_at(db, pid, row["pos"]))

    def control(self, pid, command=None, monitor=None):
        with self.connection() as db:
            if monitor is not None:
                if monitor.enabled:
                    load(db, pid, False)
                return self.transport.listen(pid, monitor)
            load(db, pid, False, command.revision if command else None)
            return self.transport.remote(pid, command)

    def live_update(self, pid, revision, *, local=True):
        # Check only the revision on the common path. Snapshot the song and version atomically.
        with self.connection() as db:
            row = load(db, pid, local)
            if row["revision"] != revision:
                return row["revision"], song_at(db, pid, row["pos"])
            return None

    def check_shared(self, pid):
        with self.connection() as db:
            load(db, pid, False)

    def snapshot(self, local, pid, revision=None) -> Song:
        with self.connection() as db:
            row = load(db, pid, local, revision)
            return song_at(db, pid, row["pos"])

    def audio(self, local, pid, audio_id):
        with self.connection() as db:
            load(db, pid, local)
            result = db.execute(
                "SELECT wav FROM audio WHERE project=? AND id=?", (pid, audio_id)
            ).fetchone()
            if result is None:
                raise ProjectError("Missing audio asset")
            return result[0]

    def change(
        self, local, pid, revision, action, transform=None, *, step=0, asset=None, shared=None
    ):
        actor = "Host" if local else "AI"
        with self.connection() as db:
            row = load(db, pid, local, revision)
            pos = row["pos"] + step
            song = song_at(db, pid, pos)
            modified = now()
            if shared is not None and not local:
                raise ProjectError("Only the host can change sharing", 403)
            if shared is False:
                self.transport.listen(pid, Monitor(enabled=False))
            if asset is not None:
                info, wav = asset
                size = db.execute("SELECT COALESCE(SUM(length(wav)),0) FROM audio").fetchone()[0]
                count = db.execute("SELECT COUNT(*) FROM audio WHERE project=?", (pid,)).fetchone()[
                    0
                ]
                if size + len(wav) > MAX_AUDIO or count >= 256:
                    raise ProjectError("Audio storage is full", 507)
                db.execute(
                    "INSERT INTO audio VALUES (?,?,?,?)", (pid, info["id"], json.dumps(info), wav)
                )
            if transform:
                song = transform(song)
                pos += 1
                save_version(db, pid, pos, song, actor, action, modified)
            db.execute(
                "UPDATE projects SET name=?,revision=revision+1,pos=?,shared=COALESCE(?,shared), "
                "modified=?,actor=?,action=? WHERE id=?",
                (song.name, pos, shared, modified, actor, action, pid),
            )
            return document(db, load(db, pid, local), song)

    def delete(self, local, pid, revision):
        if not local:
            raise ProjectError("Only the host can delete projects", 403)
        with self.connection() as db:
            load(db, pid, local, revision)
            db.execute("DELETE FROM projects WHERE id=?", (pid,))
            return {"deleted": pid}
