"""Background jobs: library scan, channel resolution, feed polling, matching."""
import asyncio
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import PurePath

import httpx

from . import config, db, normalize, yt

RUNNING: dict[str, asyncio.Task] = {}

JOB_LABELS = {
    "scan_library": "Scan music library",
    "scan_videos": "Index music videos",
    "sync_playlists": "Sync YouTube playlists",
    "resolve_channels": "Find artist channels",
    "poll_feeds": "Check channels for new videos",
    "match": "Match against library",
    "poll_channel": "Check a new channel",
    "promote": "Move downloaded videos",
    "sync_all": "Full sync",
}


def is_running(name: str) -> bool:
    task = RUNNING.get(name)
    return bool(task and not task.done())


def start(name: str, fn, **kwargs) -> bool:
    if is_running(name):
        return False
    RUNNING[name] = asyncio.create_task(_wrap(name, fn, kwargs))
    return True


async def _wrap(name, fn, kwargs):
    db.job_start(name)
    try:
        message = await fn(**kwargs)
        db.job_finish(name, "done", message or "Done")
    except Exception as exc:  # noqa: BLE001 - surfaced in the UI
        db.job_finish(name, "error", f"{type(exc).__name__}: {exc}"[:500])


async def _blocking(fn, *args, timeout: float = 75):
    """yt-dlp has no overall timeout, so put one around every call."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f"{getattr(fn, '__name__', 'call')} timed out") from exc


def _playlist_ids(setting: str) -> list[str]:
    return [p.strip() for p in (db.get_setting(setting) or "").split(",") if p.strip()]


# --------------------------------------------------------------------------
# Library / local video scans
# --------------------------------------------------------------------------

def _list_artist_dirs() -> list[str]:
    root = config.MUSIC_DIR
    if not root.is_dir():
        raise RuntimeError(f"Music directory not found: {root}")
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and not p.name.startswith("."))


async def scan_library(job: str = "scan_library") -> str:
    names = await asyncio.to_thread(_list_artist_dirs)
    db.job_progress(job, total=len(names))
    existing = {r["name"]: r for r in db.rows("SELECT id, name, present FROM artists")}
    added = 0
    for index, name in enumerate(names, 1):
        norm = normalize.norm_artist(name)
        if name in existing:
            if not existing[name]["present"]:
                db.run("UPDATE artists SET present = 1, norm = ? WHERE name = ?",
                       (norm, name))
        else:
            db.run("INSERT OR IGNORE INTO artists (name, norm, present, created_at) "
                   "VALUES (?, ?, 1, ?)", (name, norm, db.now()))
            added += 1
        if index % 200 == 0:
            db.job_progress(job, done=index)
    removed = 0
    for name, row in existing.items():
        if name not in names and row["present"]:
            # manually added artists have no folder, so never drop them
            db.run("UPDATE artists SET present = 0 WHERE name = ? AND manual = 0",
                   (name,))
            removed += 1
    db.job_progress(job, done=len(names))
    return f"{len(names)} artists ({added} new, {removed} missing)"


_VIDEO_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{11})\]")


def _walk_videos() -> list[tuple[str, float, int]]:
    root = config.VIDEO_DIR
    if not root.is_dir():
        raise RuntimeError(f"Video directory not found: {root}")
    found = []
    for path in root.rglob("*"):
        if path.suffix.lower() in config.VIDEO_EXTS and path.is_file():
            try:
                stat = path.stat()
            except OSError:
                continue
            found.append((str(path), stat.st_mtime, stat.st_size))
    return found


async def scan_videos(job: str = "scan_videos") -> str:
    files = await asyncio.to_thread(_walk_videos)
    db.job_progress(job, total=len(files))
    known = {r["path"] for r in db.rows("SELECT path FROM local_files")}
    added = 0
    for index, (path, mtime, size) in enumerate(files, 1):
        if path in known:
            db.run("UPDATE local_files SET mtime = ?, size = ? WHERE path = ?",
                   (mtime, size, path))
        else:
            stem = PurePath(path).stem
            match = _VIDEO_ID_RE.search(stem)
            video_id = match.group(1) if match else None
            parts = normalize.split_artist_title(stem)
            artist, title = parts if parts else ("", stem)
            db.run(
                "INSERT OR REPLACE INTO local_files "
                "(path, artist, title, artist_key, title_key, video_id, size, mtime) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (path, artist, title, normalize.norm_artist(artist),
                 normalize.norm_title(title), video_id, size, mtime),
            )
            added += 1
        if index % 300 == 0:
            db.job_progress(job, done=index)
    current = {f[0] for f in files}
    stale = known - current
    for path in stale:
        db.run("DELETE FROM local_files WHERE path = ?", (path,))
    db.job_progress(job, done=len(files))
    return f"{len(files)} videos ({added} new, {len(stale)} removed)"


# --------------------------------------------------------------------------
# Playlists
# --------------------------------------------------------------------------

async def sync_playlists(job: str = "sync_playlists") -> str:
    ids = _playlist_ids("sync_playlists")
    target = db.get_setting("target_playlist")
    if target and target not in ids:
        ids.append(target)
    if not ids:
        return "No playlists configured"
    db.job_progress(job, total=len(ids))
    summary = []
    for index, playlist_id in enumerate(ids, 1):
        db.job_progress(job, message=f"Reading playlist {playlist_id}…")
        try:
            info = await _blocking(yt.playlist, playlist_id, timeout=300)
        except Exception as exc:  # noqa: BLE001
            db.run("INSERT INTO playlist_meta (playlist, title, count, synced_at, error) "
                   "VALUES (?, ?, 0, ?, ?) ON CONFLICT(playlist) DO UPDATE SET "
                   "error = excluded.error, synced_at = excluded.synced_at",
                   (playlist_id, playlist_id, db.now(), str(exc)[:300]))
            summary.append(f"{playlist_id}: error")
            continue
        stamp = db.now()
        db.run("DELETE FROM playlist_items WHERE playlist = ?", (playlist_id,))
        db.runmany(
            "INSERT OR REPLACE INTO playlist_items "
            "(playlist, video_id, title, position, synced_at) VALUES (?, ?, ?, ?, ?)",
            [(playlist_id, item["video_id"], item["title"], pos, stamp)
             for pos, item in enumerate(info["items"])],
        )
        db.run("INSERT INTO playlist_meta (playlist, title, count, synced_at, error) "
               "VALUES (?, ?, ?, ?, NULL) ON CONFLICT(playlist) DO UPDATE SET "
               "title = excluded.title, count = excluded.count, "
               "synced_at = excluded.synced_at, error = NULL",
               (playlist_id, info["title"], len(info["items"]), stamp))
        summary.append(f"{playlist_id}: {len(info['items'])}")
        db.job_progress(job, done=index)
    await apply_owned()
    return ", ".join(summary)


async def apply_owned(job: str | None = None) -> int:
    """Mark videos owned once they show up in an 'owned' playlist or folder."""
    owned_playlists = _playlist_ids("owned_playlists")
    target = db.get_setting("target_playlist")
    touched = 0
    if owned_playlists:
        placeholders = ",".join("?" for _ in owned_playlists)
        cur = db.run(
            "UPDATE videos SET state = 'owned' WHERE state <> 'owned' AND video_id IN "
            f"(SELECT video_id FROM playlist_items WHERE playlist IN ({placeholders}))",
            tuple(owned_playlists),
        )
        touched += cur.rowcount or 0
    if target:
        cur = db.run(
            "UPDATE videos SET state = 'added' WHERE state = 'new' AND video_id IN "
            "(SELECT video_id FROM playlist_items WHERE playlist = ?)",
            (target,),
        )
        touched += cur.rowcount or 0
    cur = db.run(
        "UPDATE videos SET state = 'owned' WHERE state IN ('new', 'added') "
        "AND video_id IN (SELECT video_id FROM local_files WHERE video_id IS NOT NULL)"
    )
    touched += cur.rowcount or 0
    # backfill paths for items we know locally
    db.run(
        "UPDATE videos SET owned_path = (SELECT path FROM local_files "
        "WHERE local_files.video_id = videos.video_id LIMIT 1) "
        "WHERE owned_path IS NULL AND video_id IN "
        "(SELECT video_id FROM local_files WHERE video_id IS NOT NULL)"
    )
    return touched


# --------------------------------------------------------------------------
# Channel resolution
# --------------------------------------------------------------------------

def _channel_kind(name: str) -> tuple[str, str]:
    lowered = (name or "").lower().strip()
    if lowered.endswith(" - topic"):
        return name[: -len(" - topic")].strip(), "topic"
    if lowered.endswith("vevo"):
        return name[: -len("vevo")].strip(), "vevo"
    cleaned = re.sub(r"\s*(official|music|channel|tv|records)$", "", name or "",
                     flags=re.IGNORECASE).strip()
    return cleaned or (name or ""), "official"


def score_channels(artist_name: str, results: list, limit: int = 2,
                   threshold: float = 0.66) -> list[dict]:
    """Pick plausible channels out of a video search.

    Exact name matches are trusted when the search also shows the artist in
    the video titles; Topic/VEVO channels are trusted on name alone since
    YouTube only creates them for real artists. Everything else is left to
    the channel search fallback, which can check a channel's uploads.
    """
    artist_norm = normalize.norm_artist(artist_name)
    groups: dict[str, list] = {}
    for result in results:
        if result.get("channel_id"):
            groups.setdefault(result["channel_id"], []).append(result)

    scored = []
    for channel_id, hits in groups.items():
        raw_name = hits[0].get("channel") or ""
        base, kind = _channel_kind(raw_name)
        name_sim = normalize.similarity(normalize.norm_artist(base), artist_norm)
        evidence = sum(
            1 for hit in hits
            if normalize.similarity(
                normalize.norm_artist(
                    (normalize.split_artist_title(hit["title"]) or ("", ""))[0]
                ),
                artist_norm,
            ) >= 0.8
        ) / len(hits)
        score = 0.62 * name_sim + 0.38 * evidence
        if kind == "topic" and name_sim >= 0.90:
            score = max(score, 0.92)
        elif kind == "vevo" and name_sim >= 0.90:
            score = max(score, 0.90)

        trusted = kind in ("topic", "vevo") and name_sim >= 0.90
        strict = kind == "official" and name_sim >= 0.98 and score >= threshold
        if not (trusted or strict):
            continue
        scored.append({
            "channel_id": channel_id,
            "title": raw_name,
            "kind": kind,
            "score": round(min(score, 0.99), 3),
        })

    scored.sort(key=lambda item: item["score"], reverse=True)
    chosen, seen = [], set()
    for item in scored:
        if item["channel_id"] not in seen and len(chosen) < limit:
            chosen.append(item)
            seen.add(item["channel_id"])
    return chosen


async def _evidence(channel_id: str, artist_norm: str):
    """How many of a channel's recent titles actually look like this artist."""
    try:
        listing = await _blocking(yt.channel_videos, channel_id, 15, timeout=45)
    except Exception:  # noqa: BLE001 - unknown, so do not reject
        return None
    titles = [item.get("title") or "" for item in listing.values()
              if isinstance(item, dict)]
    titles = [title for title in titles if title]
    if not titles:
        return None
    hits = sum(1 for title in titles
               if normalize.mentions_artist(title, artist_norm))
    return hits / len(titles)


async def _verify_channels(channels: list, artist_name: str) -> list:
    artist_norm = normalize.norm_artist(artist_name)
    verified = []
    for channel in channels:
        if channel.get("kind") in ("topic", "vevo"):
            verified.append(channel)
            continue
        ratio = await _evidence(channel["channel_id"], artist_norm)
        if ratio is None or ratio >= 0.34:
            verified.append(channel)
    return verified


async def _channel_search_fallback(artist_name: str, limit: int) -> list:
    """When a video search finds nothing, ask YouTube for channels by name."""
    try:
        found = await _blocking(yt.search_channels, artist_name, 6, timeout=60)
    except Exception:  # noqa: BLE001
        return []
    artist_norm = normalize.norm_artist(artist_name)
    channels = []
    for entry in found[:3]:
        base, kind = _channel_kind(entry["title"])
        if normalize.similarity(normalize.norm_artist(base), artist_norm) >= 0.97:
            channels.append({"channel_id": entry["channel_id"],
                             "title": entry["title"], "kind": kind,
                             "score": 0.9})
        if len(channels) >= limit:
            break
    return channels


async def resolve_channels(job: str = "resolve_channels", limit: int | None = None) -> str:
    limit = limit or db.get_int("resolve_batch", 40)
    threshold = db.get_float("resolve_threshold", 0.55)
    per_artist = db.get_int("channels_per_artist", 3)
    pending = db.rows(
        "SELECT a.* FROM artists a WHERE a.present = 1 AND a.ignored = 0 "
        "AND NOT EXISTS (SELECT 1 FROM channels c WHERE c.artist_id = a.id) "
        "AND (a.resolved_at IS NULL OR a.attempts < 2) "
        "ORDER BY a.attempts ASC, a.name COLLATE NOCASE LIMIT ?", (limit,)
    )
    if not pending:
        return "No artists left to resolve"
    db.job_progress(job, total=len(pending))
    found = 0
    failures = 0
    semaphore = asyncio.Semaphore(6)

    async def work(row):
        nonlocal failures
        async with semaphore:
            try:
                results = await _blocking(yt.search, row["name"], 20, timeout=60)
            except Exception as exc:  # noqa: BLE001 - one artist must not stop the run
                failures += 1
                db.run("UPDATE artists SET notes = ? WHERE id = ?",
                       (f"search failed: {exc}"[:200], row["id"]))
                return 0
            channels = score_channels(row["name"], results, per_artist, threshold)
            if not channels:
                channels = await _channel_search_fallback(row["name"], per_artist)
                if channels:
                    channels = await _verify_channels(channels, row["name"])
            for channel in channels:
                db.run(
                    "INSERT OR IGNORE INTO channels "
                    "(artist_id, channel_id, title, kind, score, enabled, auto) "
                    "VALUES (?, ?, ?, ?, ?, 1, 1)",
                    (row["id"],
                     channel["channel_id"], channel["title"], channel["kind"],
                     channel["score"]),
                )
            db.run("UPDATE artists SET resolved_at = ?, attempts = attempts + 1, "
                   "notes = NULL WHERE id = ?", (db.now(), row["id"]))
            await asyncio.sleep(random.uniform(0.15, 0.4))
            return len(channels)

    tasks = [asyncio.create_task(work(row)) for row in pending]
    for index, task in enumerate(asyncio.as_completed(tasks), 1):
        found += await task
        db.job_progress(job, done=index)
    if failures and failures >= max(3, len(pending) // 2):
        global RESOLVE_BACKOFF_UNTIL
        RESOLVE_BACKOFF_UNTIL = time.time() + 300
        raise RuntimeError(
            f"{failures}/{len(pending)} channel searches failed - YouTube may be "
            "rate limiting; pausing lookups for 5 minutes"
        )
    if found:
        last_poll = db.job_get("poll_feeds")
        never_polled = last_poll and (last_poll["message"] or "").startswith("No channels")
        backlog = db.one(
            "SELECT COUNT(*) FROM artists a WHERE a.present = 1 AND a.ignored = 0 "
            "AND NOT EXISTS (SELECT 1 FROM channels c WHERE c.artist_id = a.id) "
            "AND (a.resolved_at IS NULL OR a.attempts < 2)")[0]
        if never_polled or not backlog:
            start("poll_feeds", poll_feeds)
    return f"{len(pending)} artists checked, {found} channels found, {failures} failed"


async def resolve_artist(artist_id: int) -> int:
    row = db.one("SELECT * FROM artists WHERE id = ?", (artist_id,))
    if not row:
        raise RuntimeError("Unknown artist")
    results = await _blocking(yt.search, row["name"], 20, timeout=60)
    if not results:
        raise RuntimeError("YouTube returned no search results - try again")
    channels = score_channels(row["name"], results,
                              db.get_int("channels_per_artist", 2),
                              db.get_float("resolve_threshold", 0.66))
    if not channels:
        channels = await _channel_search_fallback(
            row["name"], db.get_int("channels_per_artist", 2))
        if channels:
            channels = await _verify_channels(channels, row["name"])
    for channel in channels:
        db.run("INSERT OR IGNORE INTO channels "
               "(artist_id, channel_id, title, kind, score, enabled, auto) "
               "VALUES (?, ?, ?, ?, ?, 1, 1)",
               (artist_id, channel["channel_id"], channel["title"],
                channel["kind"], channel["score"]))
    db.run("UPDATE artists SET resolved_at = ?, attempts = attempts + 1, ignored = 0 "
           "WHERE id = ?", (db.now(), artist_id))
    return len(channels)


# --------------------------------------------------------------------------
# Feed polling
# --------------------------------------------------------------------------

async def _audit_channel(row, entries, force: bool = False) -> None:
    """Fill in durations from the channel's Videos tab and bin the rest.

    ``entries`` are the channel's videos we still know nothing about. Anything
    that is absent from the tab is a Short, a live stream, a community post or
    a premiere. When the tab came back short of the page limit we know the
    listing is complete, so absence is conclusive; otherwise only apply it to
    the last month.
    """
    missing = db.one("SELECT COUNT(*) FROM videos WHERE channel_id = ? "
                     "AND duration IS NULL", (row["channel_id"],))[0]
    audited = row["audited_at"] if "audited_at" in row.keys() else None
    if not missing or (not force and audited and _ts(audited) > time.time() - 6 * 3600):
        return
    limit = 50
    try:
        listing = await _blocking(yt.channel_videos, row["channel_id"], limit, timeout=60)
    except Exception:  # noqa: BLE001 - listing is optional, retry later
        db.run("UPDATE channels SET audited_at = ? WHERE id = ?", (db.now(), row["id"]))
        return
    shorts = {}
    if db.get_int("exclude_shorts", 1):
        try:
            shorts = await _blocking(yt.channel_videos, row["channel_id"], limit,
                                     "shorts", timeout=60)
        except Exception:  # noqa: BLE001 - most channels have no shorts tab
            shorts = {}
    for video_id, meta in listing.items():
        duration = meta.get("duration") if isinstance(meta, dict) else None
        if duration:
            db.run("UPDATE videos SET duration = ?, error = CASE WHEN state = 'new' "
                   "THEN NULL ELSE error END WHERE video_id = ? AND duration IS NULL",
                   (duration, video_id))
    now = time.time()
    complete = len(listing) < limit
    for entry in entries:
        video_id = entry["video_id"]
        published = _ts(entry["published_at"])
        if video_id in shorts:
            db.run("UPDATE videos SET state = 'filtered', meta_checked = 1, error = ? "
                   "WHERE video_id = ? AND state = 'new'", ("short", video_id))
            continue
        if video_id in listing or not published:
            continue
        if published > now - 30 * 60:
            continue
        if not complete and published < now - 30 * 86400:
            continue
        db.run("UPDATE videos SET state = 'filtered', meta_checked = 1, error = ? "
               "WHERE video_id = ? AND state = 'new'",
               ("not in the channel's video list (short, live or post)", video_id))
    db.run("UPDATE channels SET audited_at = ? WHERE id = ?", (db.now(), row["id"]))


async def poll_channel(channel_id: str, job: str = "poll_channel") -> str:
    """Fetch one channel and match its videos - used when adding an artist."""
    row = db.one("SELECT c.*, a.name AS artist_name FROM channels c "
                 "JOIN artists a ON a.id = c.artist_id WHERE c.channel_id = ?",
                 (channel_id,))
    if not row:
        return "Unknown channel"
    added = 0
    async with httpx.AsyncClient(timeout=25, headers={"User-Agent": yt.USER_AGENT},
                                 follow_redirects=True) as client:
        feed = await yt.fetch_feed(client, channel_id)
        for entry in feed["entries"]:
            cur = db.run(
                "INSERT OR IGNORE INTO videos "
                "(video_id, channel_id, artist_id, title, published_at, thumb, "
                "discovered_at, state) VALUES (?, ?, ?, ?, ?, ?, ?, 'new')",
                (entry["video_id"], channel_id, row["artist_id"], entry["title"],
                 entry["published_at"], entry["thumb"], db.now()))
            added += cur.rowcount or 0
    db.run("UPDATE channels SET last_polled = ?, last_error = NULL WHERE id = ?",
           (db.now(), row["id"]))
    await _audit_channel(row, feed["entries"], force=True)
    await match("match")
    return f"{added} videos from this channel"


async def poll_feeds(job: str = "poll_feeds") -> str:
    channels = db.rows(
        "SELECT c.*, a.name AS artist_name FROM channels c "
        "JOIN artists a ON a.id = c.artist_id "
        "WHERE c.enabled = 1 AND a.present = 1 AND a.ignored = 0"
    )
    if not channels:
        return "No channels yet - resolve artists first"
    db.job_progress(job, total=len(channels))
    added = 0
    errors = 0
    semaphore = asyncio.Semaphore(8)
    lock = asyncio.Lock()

    async with httpx.AsyncClient(timeout=25, headers={"User-Agent": yt.USER_AGENT},
                                 follow_redirects=True) as client:
        async def work(row):
            nonlocal added, errors
            async with semaphore:
                try:
                    feed = await yt.fetch_feed(client, row["channel_id"])
                except Exception as exc:  # noqa: BLE001
                    async with lock:
                        errors += 1
                        db.run("UPDATE channels SET last_polled = ?, last_error = ? "
                               "WHERE id = ?", (db.now(), str(exc)[:200], row["id"]))
                    return
                count = 0
                for entry in feed["entries"]:
                    cur = db.run(
                        "INSERT OR IGNORE INTO videos "
                        "(video_id, channel_id, artist_id, title, published_at, "
                        "thumb, discovered_at, state) VALUES (?, ?, ?, ?, ?, ?, ?, 'new')",
                        (entry["video_id"], row["channel_id"], row["artist_id"],
                         entry["title"], entry["published_at"], entry["thumb"],
                         db.now()),
                    )
                    count += cur.rowcount or 0
                await _audit_channel(row, feed["entries"], force=count > 0)
                async with lock:
                    added += count
                    db.run("UPDATE channels SET last_polled = ?, last_error = NULL "
                           "WHERE id = ?", (db.now(), row["id"]))
                await asyncio.sleep(random.uniform(0.05, 0.25))

        tasks = [asyncio.create_task(work(row)) for row in channels]
        for index, task in enumerate(asyncio.as_completed(tasks), 1):
            await task
            if index % 25 == 0:
                db.job_progress(job, done=index)
    db.job_progress(job, done=len(channels))
    start("match", match)
    return f"{len(channels)} channels, {added} new videos, {errors} errors"


# --------------------------------------------------------------------------
# Matching / filtering
# --------------------------------------------------------------------------

def _compiled(setting: str):
    value = db.get_setting(setting) or ""
    if not value:
        return None
    try:
        return re.compile(value, re.IGNORECASE)
    except re.error:
        return None


def _title_ok(title: str, exclude_re=None, require_re=None, exclude_shorts=True):
    title = title or ""
    if exclude_re is None and require_re is None:
        exclude_re = _compiled("exclude_patterns")
        require_re = _compiled("require_patterns")
        exclude_shorts = bool(db.get_int("exclude_shorts", 1))
    if exclude_re and exclude_re.search(title):
        return False, "excluded keyword"
    if exclude_shorts and re.search(r"#shorts\b", title, re.IGNORECASE):
        return False, "short"
    if require_re and not require_re.search(title):
        return False, "missing required keyword"
    return True, ""


async def match(job: str = "match") -> str:
    """Classify new videos: owned, filtered, or ready for review."""
    # durable rules: re-applying filters must not resurrect these
    db.run("UPDATE videos SET state = 'filtered', error = 'artist ignored' "
           "WHERE state = 'new' AND artist_id IN "
           "(SELECT id FROM artists WHERE ignored = 1)")
    db.run("UPDATE videos SET state = 'filtered', error = 'channel removed or disabled' "
           "WHERE state = 'new' AND channel_id IS NOT NULL AND channel_id NOT IN "
           "(SELECT channel_id FROM channels WHERE enabled = 1)")

    max_age_days = db.get_int("max_age_days", 90)
    if max_age_days > 0:
        cutoff_iso = (datetime.now(timezone.utc)
                      - timedelta(days=max_age_days)).isoformat(timespec="seconds")
    else:
        cutoff_iso = "0000"

    # anything without a duration might be a short; ask its channel first
    pending = db.rows(
        "SELECT DISTINCT channel_id FROM videos WHERE state = 'new' "
        "AND duration IS NULL AND channel_id IS NOT NULL AND published_at >= ? "
        "LIMIT 200", (cutoff_iso,))
    if pending:
        db.job_progress(job, message=f"Checking {len(pending)} channels for shorts…")
        semaphore = asyncio.Semaphore(4)

        async def audit(channel_id):
            async with semaphore:
                channel = db.one("SELECT * FROM channels WHERE channel_id = ?",
                                 (channel_id,))
                if not channel:
                    return
                entries = db.rows(
                    "SELECT video_id, published_at FROM videos WHERE channel_id = ? "
                    "AND state = 'new' AND duration IS NULL", (channel_id,))
                recent = any(_ts(entry["published_at"]) > time.time() - 2 * 86400
                             for entry in entries)
                await _audit_channel(channel, entries, force=recent)

        await asyncio.gather(*(audit(row["channel_id"]) for row in pending))

    owned_playlists = _playlist_ids("owned_playlists")
    if owned_playlists:
        placeholders = ",".join("?" for _ in owned_playlists)
        owned = {r["video_id"] for r in db.rows(
            f"SELECT video_id FROM playlist_items WHERE playlist IN ({placeholders})",
            tuple(owned_playlists))}
    else:
        owned = set()
    rows = db.rows(
        "SELECT v.*, a.name AS artist_name FROM videos v "
        "LEFT JOIN artists a ON a.id = v.artist_id WHERE v.state = 'new'"
    )
    db.job_progress(job, total=len(rows))

    exclude_re = _compiled("exclude_patterns")
    require_re = _compiled("require_patterns")
    exclude_shorts = bool(db.get_int("exclude_shorts", 1))

    # a lost filter reason is only cosmetic, but rebuild them when it happens
    for broken in db.rows("SELECT id, title FROM videos WHERE state = 'filtered' "
                          "AND (error IS NULL OR error = '')"):
        ok, reason = _title_ok(broken["title"] or "", exclude_re, require_re,
                               exclude_shorts)
        db.run("UPDATE videos SET error = ? WHERE id = ?",
               (reason or "filtered", broken["id"]))

    cutoff = time.time() - max_age_days * 86400 if max_age_days > 0 else 0

    todo = []
    for index, row in enumerate(rows, 1):
        if row["video_id"] in owned:
            db.run("UPDATE videos SET state = 'owned' WHERE id = ?", (row["id"],))
            continue
        ok, reason = _title_ok(row["title"] or "", exclude_re, require_re,
                               exclude_shorts)
        if not ok:
            db.run("UPDATE videos SET state = 'filtered', error = ? WHERE id = ?",
                   (reason, row["id"]))
            continue
        if cutoff and _ts(row["published_at"]) and _ts(row["published_at"]) < cutoff:
            db.run("UPDATE videos SET state = 'filtered', error = ? WHERE id = ?",
                   (f"older than {max_age_days} days", row["id"]))
            continue
        todo.append(row)
        if index % 100 == 0:
            db.job_progress(job, done=index)

    min_duration = db.get_int("min_duration", 45)
    max_duration = db.get_int("max_duration", 3600)
    local_rows = db.rows("SELECT path, artist, title, artist_key, title_key FROM local_files")
    index: dict[str, list] = {}
    for item in local_rows:
        index.setdefault(item["artist_key"], []).append((item["title_key"], item["path"]))

    survivors = db.rows(
        "SELECT v.*, a.name AS artist_name FROM videos v "
        "LEFT JOIN artists a ON a.id = v.artist_id WHERE v.state = 'new'"
    )
    matched = filtered = 0
    for row in survivors:
        duration = row["duration"]
        if duration and (duration < min_duration or duration > max_duration):
            db.run("UPDATE videos SET state = 'filtered', error = ? WHERE id = ?",
                   (f"duration {duration}s", row["id"]))
            filtered += 1
            continue
        artist_key = normalize.norm_artist(row["artist_name"] or "")
        candidates = index.get(artist_key, [])
        if candidates:
            found = normalize.best_match(artist_key, row["title"] or "", candidates)
            if found:
                path, score = found
                db.run("UPDATE videos SET state = 'owned', owned_path = ?, error = ? "
                       "WHERE id = ?", (path, f"library match {score:.2f}", row["id"]))
                db.run("UPDATE local_files SET video_id = COALESCE(video_id, ?) "
                       "WHERE path = ?", (row["video_id"], path))
                matched += 1
    db.job_progress(job, done=len(rows))
    return (f"{len(todo)} to review, {matched} matched locally, "
            f"{filtered} filtered by duration, {len(rows) - len(todo)} skipped")


def _ts(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


# --------------------------------------------------------------------------
# Composite jobs
# --------------------------------------------------------------------------

async def sync_all(job: str = "sync_all") -> str:
    parts = []
    parts.append(await scan_library(job))
    parts.append(await scan_videos(job))
    parts.append(await sync_playlists(job))
    parts.append(await resolve_channels(job))
    parts.append(await poll_feeds(job))
    await apply_owned()
    return " | ".join(parts)


async def promote(job: str = "promote") -> str:
    """Move finished downloads from the target playlist to the completed one."""
    source = db.get_setting("target_playlist") or ""
    destination = db.get_setting("completed_playlist") or ""
    if not db.get_int("auto_move", 1):
        return "automatic moves are off"
    if not source or not destination or source == destination:
        return "no completed playlist configured"
    if not db.get_setting("oauth_refresh_token"):
        return "YouTube is not connected"
    # files may have arrived since the last scheduled index pass
    try:
        await scan_videos(job)
    except Exception:  # noqa: BLE001 - a missing folder should not block moves
        pass

    waiting = db.rows("SELECT video_id, title FROM playlist_items "
                      "WHERE playlist = ? ORDER BY position", (source,))
    if not waiting:
        return "nothing waiting in the target playlist"

    moved, errors = 0, []
    for item in waiting:
        if moved >= 15:  # 100 quota units each; stay under the daily cap
            break
        video_id = item["video_id"]
        path = None
        exact = db.one("SELECT path FROM local_files WHERE video_id = ?", (video_id,))
        if exact:
            path = exact["path"]
        else:
            row = db.one(
                "SELECT v.title, a.name AS artist_name FROM videos v "
                "LEFT JOIN artists a ON a.id = v.artist_id WHERE v.video_id = ?",
                (video_id,))
            artist_name = (row["artist_name"] if row and row["artist_name"] else "")
            video_title = (row["title"] if row and row["title"] else "")
            if not artist_name:
                # videos added to the playlist by hand have no row of their own
                parts = normalize.split_artist_title(item["title"] or "")
                if parts:
                    artist_name, video_title = parts
            artist_key = normalize.norm_artist(artist_name or "")
            if artist_key:
                candidates = [
                    (local["title_key"], local["path"]) for local in db.rows(
                        "SELECT title_key, path FROM local_files WHERE artist_key = ?",
                        (artist_key,))
                ]
                found = normalize.best_match(
                    artist_key, video_title or item["title"] or "", candidates,
                    threshold=0.92)
                if found:
                    path = found[0]
        if not path:
            continue

        already = db.one("SELECT 1 FROM playlist_items WHERE playlist = ? "
                         "AND video_id = ?", (destination, video_id))
        if not already:
            error = await yt.playlist_insert(video_id, destination)
            if error:
                errors.append(error)
                db.run("UPDATE videos SET error = ? WHERE video_id = ?",
                       (error, video_id))
                if "quota" in error.lower():
                    break
                continue
        error = await yt.playlist_remove(video_id, source)
        if error:
            errors.append(error)
            continue

        db.run("INSERT OR REPLACE INTO playlist_items "
               "(playlist, video_id, title, position, synced_at) "
               "VALUES (?, ?, ?, 0, ?)", (destination, video_id, item["title"],
                                          db.now()))
        db.run("DELETE FROM playlist_items WHERE playlist = ? AND video_id = ?",
               (source, video_id))
        db.run("UPDATE videos SET state = 'owned', owned_path = ?, error = NULL "
               "WHERE video_id = ?", (path, video_id))
        moved += 1
        await asyncio.sleep(0.3)

    db.run("UPDATE playlist_meta SET count = (SELECT COUNT(*) FROM playlist_items "
           "WHERE playlist = playlist_meta.playlist) WHERE playlist IN (?, ?)",
           (source, destination))
    summary = f"{moved} moved to the completed playlist"
    if errors:
        summary += f", {len(errors)} errors - {errors[0][:80]}"
    return summary


SCHEDULE = [
    ("scan_library", "library_scan_hours"),
    ("scan_videos", "videos_scan_hours"),
    ("sync_playlists", "playlist_sync_hours"),
    ("poll_feeds", "poll_interval_hours"),
    ("promote", "promote_hours"),
]

RESOLVE_GAP_SECONDS = 20
RESOLVE_BACKOFF_UNTIL = 0.0


async def scheduler_loop() -> None:
    """Runs jobs when their configured interval has elapsed."""
    await asyncio.sleep(5)
    while True:
        try:
            # keep at most two heavy yt-dlp jobs in flight so a first boot
            # (library scan + playlist sync + resolution) does not stampede
            heavy = sum(1 for name in ("sync_playlists", "resolve_channels",
                                       "poll_feeds") if is_running(name))
            for name, setting in SCHEDULE:
                if heavy >= 2:
                    break
                hours = db.get_int(setting, 0)
                if hours <= 0 or is_running(name):
                    continue
                row = db.job_get(name)
                if row and row["state"] == "running":
                    continue
                if not row or not row.get("finished_at"):
                    start(name, globals()[name])
                    if name in ("sync_playlists", "poll_feeds"):
                        heavy += 1
                    continue
                last = _parse_time(row["finished_at"])
                if last and (time.time() - last) > hours * 3600:
                    start(name, globals()[name])
                    if name in ("sync_playlists", "poll_feeds"):
                        heavy += 1

            # channel resolution runs in small batches until the backlog is gone
            busy = any(is_running(name) for name in
                       ("poll_feeds", "sync_playlists", "scan_library"))
            if (not is_running("resolve_channels") and not busy
                    and time.time() > RESOLVE_BACKOFF_UNTIL):
                db.set_setting("scheduler_heartbeat", db.now())
                backlog = db.one(
                    "SELECT COUNT(*) FROM artists a WHERE a.present = 1 AND a.ignored = 0 "
                    "AND NOT EXISTS (SELECT 1 FROM channels c WHERE c.artist_id = a.id) "
                    "AND (a.resolved_at IS NULL OR a.attempts < 2)"
                )[0]
                row = db.job_get("resolve_channels")
                last = _parse_time(row["finished_at"]) if row and row.get("finished_at") else 0
                if backlog and (not row or time.time() - last > RESOLVE_GAP_SECONDS):
                    start("resolve_channels", resolve_channels)
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            db.set_setting("scheduler_error", f"{type(exc).__name__}: {exc}"[:300])
        else:
            if db.get_setting("scheduler_error"):
                db.set_setting("scheduler_error", "")
        await asyncio.sleep(60)


def _parse_time(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None
