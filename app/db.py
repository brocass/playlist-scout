"""SQLite storage: schema, settings and small query helpers."""
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

_lock = threading.RLock()
_con = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS artists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    norm TEXT NOT NULL,
    present INTEGER NOT NULL DEFAULT 1,
    ignored INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    manual INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    created_at TEXT,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_artists_norm ON artists(norm);

CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY,
    artist_id INTEGER NOT NULL REFERENCES artists(id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    title TEXT,
    kind TEXT,
    score REAL NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    auto INTEGER NOT NULL DEFAULT 1,
    last_polled TEXT,
    last_error TEXT,
    audited_at TEXT,
    UNIQUE (artist_id, channel_id)
);
CREATE INDEX IF NOT EXISTS idx_channels_cid ON channels(channel_id);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY,
    video_id TEXT NOT NULL UNIQUE,
    channel_id TEXT,
    artist_id INTEGER,
    title TEXT,
    published_at TEXT,
    duration INTEGER,
    thumb TEXT,
    discovered_at TEXT,
    state TEXT NOT NULL DEFAULT 'new',
    owned_path TEXT,
    meta_checked INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    added_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_videos_state ON videos(state, discovered_at);
CREATE INDEX IF NOT EXISTS idx_videos_artist ON videos(artist_id);

CREATE TABLE IF NOT EXISTS local_files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    artist TEXT,
    title TEXT,
    artist_key TEXT,
    title_key TEXT,
    video_id TEXT,
    size INTEGER,
    mtime REAL
);
CREATE INDEX IF NOT EXISTS idx_local_artist ON local_files(artist_key);
CREATE INDEX IF NOT EXISTS idx_local_vid ON local_files(video_id);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist TEXT NOT NULL,
    video_id TEXT NOT NULL,
    title TEXT,
    position INTEGER,
    synced_at TEXT,
    PRIMARY KEY (playlist, video_id)
);

CREATE TABLE IF NOT EXISTS playlist_meta (
    playlist TEXT PRIMARY KEY,
    title TEXT,
    count INTEGER,
    synced_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    name TEXT PRIMARY KEY,
    state TEXT,
    message TEXT,
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    started_at TEXT,
    finished_at TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    global _con
    if _con is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _con = sqlite3.connect(str(config.DB_PATH), timeout=30,
                               check_same_thread=False)
        _con.row_factory = sqlite3.Row
        _con.execute("PRAGMA journal_mode=WAL")
        _con.execute("PRAGMA foreign_keys=ON")
        _con.execute("PRAGMA synchronous=NORMAL")
    return _con


def init() -> None:
    with _lock:
        con = connect()
        con.executescript(SCHEMA)
        for statement in ("ALTER TABLE channels ADD COLUMN audited_at TEXT",
                          "ALTER TABLE artists ADD COLUMN manual INTEGER NOT NULL DEFAULT 0"):
            try:
                con.execute(statement)
            except sqlite3.OperationalError:
                pass
        con.commit()
    for key, value in config.DEFAULTS.items():
        if get_setting(key) is None:
            set_setting(key, value)


def rows(sql: str, args=()):
    with _lock:
        return connect().execute(sql, args).fetchall()


def one(sql: str, args=()):
    with _lock:
        return connect().execute(sql, args).fetchone()


def run(sql: str, args=()):
    with _lock:
        con = connect()
        cur = con.execute(sql, args)
        con.commit()
        return cur


def runmany(sql: str, seq):
    with _lock:
        con = connect()
        con.executemany(sql, seq)
        con.commit()


def get_setting(key: str, default=None):
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    if row is None:
        return default
    return row["value"]


def set_setting(key: str, value) -> None:
    run("INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, "" if value is None else str(value)))


def get_int(key: str, default: int = 0) -> int:
    try:
        return int(float(get_setting(key, default)))
    except (TypeError, ValueError):
        return default


def get_float(key: str, default: float = 0.0) -> float:
    try:
        return float(get_setting(key, default))
    except (TypeError, ValueError):
        return default


def settings_all() -> dict:
    values = dict(config.DEFAULTS)
    for row in rows("SELECT key, value FROM settings"):
        values[row["key"]] = row["value"]
    return values


def settings_public() -> dict:
    data = settings_all()
    for secret in ("oauth_client_secret", "oauth_refresh_token",
                   "oauth_access_token"):
        if data.get(secret):
            data[secret] = "***"
    return data


def job_get(name: str):
    row = one("SELECT * FROM jobs WHERE name = ?", (name,))
    return dict(row) if row else None


def job_start(name: str) -> None:
    run("INSERT INTO jobs (name, state, message, total, done, started_at) "
        "VALUES (?, 'running', '', 0, 0, ?) "
        "ON CONFLICT(name) DO UPDATE SET state='running', message='', "
        "total=0, done=0, started_at=excluded.started_at, finished_at=NULL",
        (name, now()))


def job_progress(name: str, total=None, done=None, message=None) -> None:
    if total is not None:
        run("UPDATE jobs SET total = ? WHERE name = ?", (total, name))
    if done is not None:
        run("UPDATE jobs SET done = ? WHERE name = ?", (done, name))
    if message is not None:
        run("UPDATE jobs SET message = ? WHERE name = ?", (message, name))


def job_finish(name: str, state: str = "done", message: str = "") -> None:
    run("UPDATE jobs SET state = ?, message = ?, finished_at = ? "
        "WHERE name = ?", (state, message, now(), name))


def jobs_all() -> list:
    return [dict(r) for r in rows("SELECT * FROM jobs ORDER BY name")]


def stats() -> dict:
    def count(sql, args=()):
        row = one(sql, args)
        return int(row[0]) if row else 0

    return {
        "artists": count("SELECT COUNT(*) FROM artists WHERE present = 1 AND ignored = 0"),
        "artists_total": count("SELECT COUNT(*) FROM artists"),
        "artists_unresolved": count(
            "SELECT COUNT(*) FROM artists a WHERE a.present = 1 AND a.ignored = 0 "
            "AND NOT EXISTS (SELECT 1 FROM channels c WHERE c.artist_id = a.id)"
        ),
        "channels": count("SELECT COUNT(*) FROM channels WHERE enabled = 1"),
        "new": count("SELECT COUNT(*) FROM videos WHERE state = 'new'"),
        "added": count("SELECT COUNT(*) FROM videos WHERE state = 'added'"),
        "owned": count("SELECT COUNT(*) FROM videos WHERE state = 'owned'"),
        "hidden": count("SELECT COUNT(*) FROM videos WHERE state IN ('dismissed', 'filtered')"),
        "local_files": count("SELECT COUNT(*) FROM local_files"),
        "playlists": [
            dict(r) for r in rows("SELECT * FROM playlist_meta ORDER BY playlist")
        ],
    }
