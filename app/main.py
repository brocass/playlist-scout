"""HTTP layer: JSON API plus the single-page UI."""
import asyncio
import base64
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, db, jobs, normalize, yt

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    db.run("UPDATE jobs SET state = 'interrupted', finished_at = NULL, "
           "message = CASE WHEN message = '' THEN 'stopped when the app restarted' "
           "ELSE message END WHERE state = 'running'")
    task = asyncio.create_task(jobs.scheduler_loop())
    yield
    task.cancel()


app = FastAPI(title="Playlist Scout", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if not config.PASSWORD or request.url.path == "/healthz":
        return await call_next(request)
    header = request.headers.get("authorization", "")
    if header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode()
            password = decoded.split(":", 1)[1]
        except Exception:  # noqa: BLE001
            password = ""
        if secrets.compare_digest(password, config.PASSWORD):
            return await call_next(request)
    return Response(status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Playlist Scout"'})


@app.middleware("http")
async def revalidate_assets(request: Request, call_next):
    """Browsers were serving a stale stylesheet after upgrades."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# --------------------------------------------------------------------------
# Bootstrap / stats
# --------------------------------------------------------------------------

@app.get("/api/bootstrap")
def bootstrap():
    settings = db.settings_public()
    return {
        "stats": db.stats(),
        "settings": settings,
        "jobs": db.jobs_all(),
        "labels": jobs.JOB_LABELS,
        "paths": {"music": str(config.MUSIC_DIR), "videos": str(config.VIDEO_DIR)},
        "oauth": {
            "connected": bool(db.get_setting("oauth_refresh_token")),
            "account": db.get_setting("oauth_account", ""),
            "has_client": bool(db.get_setting("oauth_client_id")
                               and db.get_setting("oauth_client_secret")),
            "error": db.get_setting("oauth_error", ""),
            "redirect": db.get_setting("oauth_redirect", ""),
        },
        "running": [name for name in jobs.RUNNING if jobs.is_running(name)],
    }


@app.get("/api/jobs")
def api_jobs():
    return {"jobs": db.jobs_all(),
            "running": [name for name in jobs.RUNNING if jobs.is_running(name)]}


@app.post("/api/jobs/{name}")
async def api_run_job(name: str):
    fn = getattr(jobs, name, None)
    if name not in jobs.JOB_LABELS or not callable(fn):
        raise HTTPException(404, "Unknown job")
    started = jobs.start(name, fn)
    return {"started": started, "running": jobs.is_running(name)}


@app.get("/api/youtube/check")
async def api_youtube_check():
    if not db.get_setting("oauth_refresh_token"):
        return {"connected": False}
    target = db.get_setting("target_playlist")
    try:
        data = await yt.my_playlists()
        me = await yt.account_info()
        owner = await yt.playlist_info(target)
    except Exception as exc:  # noqa: BLE001
        return {"connected": True, "error": str(exc)[:300]}
    playlists = data["playlists"]
    return {
        "connected": True,
        "account": me.get("title", ""),
        "account_id": me.get("id", ""),
        "account_handle": me.get("handle", ""),
        "target": target,
        "count": len(playlists),
        "owned": any(item["id"] == target for item in playlists),
        "target_owner": owner,
        "playlists": playlists,
    }


@app.get("/api/settings")
def api_settings():
    return db.settings_public()


FILTER_KEYS = {"min_duration", "max_duration", "exclude_patterns",
               "require_patterns", "exclude_shorts", "max_age_days"}
REGEX_KEYS = {"exclude_patterns", "require_patterns"}


@app.post("/api/settings")
async def api_save_settings(request: Request):
    payload = await request.json()
    allowed = set(config.DEFAULTS)
    filters_changed = False
    for key, value in payload.items():
        if key not in allowed or value == "***":
            continue
        if key in REGEX_KEYS and value:
            try:
                pattern = re.compile(str(value))
            except re.error as exc:
                raise HTTPException(400, f"Invalid regex for {key}: {exc}") from exc
            if pattern.search(""):
                raise HTTPException(
                    400,
                    "That pattern can match an empty string, so it matches every "
                    "title. This usually comes from a trailing '|' — finish the "
                    "alternative or remove the separator.")
        if key in FILTER_KEYS and str(value) != str(db.get_setting(key, "")):
            filters_changed = True
        db.set_setting(key, value)
    if filters_changed:
        # filtered is not final: re-run the filters with the new values
        db.run("UPDATE videos SET state = 'new', error = NULL WHERE state = 'filtered'")
        jobs.start("match", jobs.match)
    return db.settings_public()


# --------------------------------------------------------------------------
# Items
# --------------------------------------------------------------------------

SORTS = {
    "added": "v.discovered_at DESC, COALESCE(v.published_at, '') DESC, v.id DESC",
    "published": "COALESCE(v.published_at, '') DESC, v.id DESC",
    "artist": "COALESCE(a.name, '') COLLATE NOCASE ASC, COALESCE(v.published_at, '') DESC",
    "title": "COALESCE(v.title, '') COLLATE NOCASE ASC",
}

STATES = {
    "new": "v.state = 'new'",
    "added": "v.state = 'added'",
    "owned": "v.state = 'owned'",
    "hidden": "v.state IN ('dismissed', 'filtered')",
    "all": "1 = 1",
}


@app.get("/api/items")
def api_items(state: str = "new", sort: str = "added", q: str = "",
              limit: int = 300, offset: int = 0):
    where = STATES.get(state, STATES["new"])
    order = SORTS.get(sort, SORTS["added"])
    args: list = []
    if q:
        where += " AND (v.title LIKE ? OR a.name LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    total = db.one(
        f"SELECT COUNT(*) FROM videos v LEFT JOIN artists a ON a.id = v.artist_id "
        f"WHERE {where}", tuple(args)
    )[0]
    rows = db.rows(
        f"SELECT v.*, a.name AS artist_name, c.title AS channel_title "
        f"FROM videos v LEFT JOIN artists a ON a.id = v.artist_id "
        f"LEFT JOIN channels c ON c.channel_id = v.channel_id AND c.artist_id = v.artist_id "
        f"WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
        tuple(args) + (min(limit, 500), offset),
    )
    items = []
    for row in rows:
        thumb = row["thumb"] or f"https://i.ytimg.com/vi/{row['video_id']}/mqdefault.jpg"
        items.append({
            "video_id": row["video_id"],
            "title": row["title"],
            "artist": row["artist_name"] or "",
            "channel": row["channel_title"] or "",
            "published_at": row["published_at"] or "",
            "discovered_at": row["discovered_at"] or "",
            "duration": row["duration"],
            "thumb": thumb,
            "state": row["state"],
            "owned_path": row["owned_path"] or "",
            "note": row["error"] or "",
            "added_at": row["added_at"] or "",
        })
    return {"items": items, "total": total}


@app.post("/api/items/{video_id}/add")
async def api_add_item(video_id: str):
    row = db.one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise HTTPException(404, "Unknown video")
    if not db.get_setting("oauth_refresh_token"):
        raise HTTPException(400, "YouTube is not connected - open Settings → YouTube")
    playlist = db.get_setting("target_playlist")
    error = await yt.playlist_insert(video_id, playlist)
    if error:
        db.run("UPDATE videos SET error = ? WHERE video_id = ?", (error, video_id))
        raise HTTPException(400, error)
    db.run("UPDATE videos SET state = 'added', added_at = ?, error = NULL "
           "WHERE video_id = ?", (db.now(), video_id))
    return {"ok": True, "playlist": playlist}


@app.post("/api/items/bulk_add")
async def api_bulk_add(request: Request):
    payload = await request.json()
    ids = [v for v in payload.get("video_ids", []) if isinstance(v, str)][:50]
    if not db.get_setting("oauth_refresh_token"):
        raise HTTPException(400, "YouTube is not connected - open Settings → YouTube")
    playlist = db.get_setting("target_playlist")
    results = {"added": 0, "failed": 0, "errors": []}
    for video_id in ids:
        error = await yt.playlist_insert(video_id, playlist)
        if error:
            results["failed"] += 1
            results["errors"].append(f"{video_id}: {error}")
            if "quota" in error.lower():
                break
        else:
            results["added"] += 1
            db.run("UPDATE videos SET state = 'added', added_at = ?, error = NULL "
                   "WHERE video_id = ?", (db.now(), video_id))
        await asyncio.sleep(0.4)
    return results


@app.post("/api/items/{video_id}/dismiss")
def api_dismiss(video_id: str):
    db.run("UPDATE videos SET state = 'dismissed' WHERE video_id = ?", (video_id,))
    return {"ok": True}


@app.post("/api/items/{video_id}/restore")
def api_restore(video_id: str):
    db.run("UPDATE videos SET state = 'new', error = NULL WHERE video_id = ?",
           (video_id,))
    return {"ok": True}


@app.post("/api/items/restore_all")
async def api_restore_hidden():
    db.run("UPDATE videos SET state = 'new', error = NULL WHERE state = 'filtered'")
    started = jobs.start("match", jobs.match)
    return {"ok": True, "started": started}


# --------------------------------------------------------------------------
# Artists & channels
# --------------------------------------------------------------------------

@app.get("/api/artists")
def api_artists(q: str = "", limit: int = 60, offset: int = 0,
                only: str = "all"):
    where = "a.present = 1"
    args: list = []
    if only == "unresolved":
        where += (" AND a.ignored = 0 AND NOT EXISTS "
                  "(SELECT 1 FROM channels c WHERE c.artist_id = a.id)")
    elif only == "resolved":
        where += " AND EXISTS (SELECT 1 FROM channels c WHERE c.artist_id = a.id)"
    elif only == "ignored":
        where += " AND a.ignored = 1"
    elif only == "noisy":
        where += (" AND EXISTS (SELECT 1 FROM videos v2 JOIN channels c2 "
                  "ON c2.channel_id = v2.channel_id "
                  "WHERE c2.artist_id = a.id AND v2.state = 'new')")
    if q:
        where += " AND a.name LIKE ?"
        args.append(f"%{q}%")
    total = db.one(f"SELECT COUNT(*) FROM artists a WHERE {where}", tuple(args))[0]
    order = "a.name COLLATE NOCASE"
    if only == "noisy":
        order = ("(SELECT COUNT(*) FROM videos v2 JOIN channels c2 "
                 "ON c2.channel_id = v2.channel_id WHERE c2.artist_id = a.id "
                 "AND v2.state = 'new') DESC, " + order)
    rows = db.rows(
        f"SELECT a.* FROM artists a WHERE {where} "
        f"ORDER BY {order} LIMIT ? OFFSET ?",
        tuple(args) + (min(limit, 200), offset),
    )
    artists = []
    for row in rows:
        channels = db.rows(
            "SELECT c.*, "
            "(SELECT COUNT(*) FROM videos v WHERE v.channel_id = c.channel_id) AS videos, "
            "(SELECT COUNT(*) FROM videos v WHERE v.channel_id = c.channel_id "
            " AND v.state = 'new') AS new_videos "
            "FROM channels c WHERE c.artist_id = ? ORDER BY c.score DESC",
            (row["id"],),
        )
        artists.append({
            "id": row["id"],
            "name": row["name"],
            "ignored": bool(row["ignored"]),
            "manual": bool(row["manual"]),
            "attempts": row["attempts"],
            "resolved_at": row["resolved_at"] or "",
            "notes": row["notes"] or "",
            "channels": [{
                "id": c["id"],
                "channel_id": c["channel_id"],
                "title": c["title"] or "",
                "kind": c["kind"] or "",
                "score": c["score"],
                "enabled": bool(c["enabled"]),
                "auto": bool(c["auto"]),
                "videos": c["videos"],
                "new_videos": c["new_videos"],
                "last_polled": c["last_polled"] or "",
                "last_error": c["last_error"] or "",
            } for c in channels],
        })
    return {"artists": artists, "total": total}


@app.post("/api/artists")
async def api_add_artist(request: Request):
    payload = await request.json()
    name = (payload.get("name") or "").strip()
    value = (payload.get("channel") or "").strip()
    if not name:
        raise HTTPException(400, "An artist name is required")
    if db.one("SELECT id FROM artists WHERE name = ?", (name,)):
        raise HTTPException(400, f"{name} is already in the list - use + channel "
                                 "on that row instead")
    channel_id = ""
    if value:
        try:
            channel_id = await asyncio.wait_for(
                asyncio.to_thread(yt.resolve_channel, value), 60)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"Could not read that channel: {exc}") from exc
    db.run("INSERT INTO artists (name, norm, present, ignored, attempts, manual, "
           "created_at, resolved_at) VALUES (?, ?, 1, 0, 1, 1, ?, ?)",
           (name, normalize.norm_artist(name), db.now(),
            db.now() if channel_id else None))
    artist_id = db.one("SELECT id FROM artists WHERE name = ?", (name,))["id"]
    if channel_id:
        title = ""
        try:
            async with httpx.AsyncClient(timeout=20,
                                         headers={"User-Agent": yt.USER_AGENT}) as client:
                feed = await yt.fetch_feed(client, channel_id)
            title = feed.get("title") or ""
        except Exception:  # noqa: BLE001
            pass
        db.run("INSERT OR IGNORE INTO channels "
               "(artist_id, channel_id, title, kind, score, enabled, auto) "
               "VALUES (?, ?, ?, 'manual', 1.0, 1, 0)",
               (artist_id, channel_id, title or channel_id))
        jobs.start("poll_channel", jobs.poll_channel, channel_id=channel_id)
    return {"ok": True, "artist_id": artist_id, "channel_id": channel_id}


@app.delete("/api/artists/{artist_id}")
def api_delete_artist(artist_id: int):
    row = db.one("SELECT manual FROM artists WHERE id = ?", (artist_id,))
    if not row:
        raise HTTPException(404, "Unknown artist")
    if not row["manual"]:
        raise HTTPException(400, "Library artists come from the folder scan; "
                                 "ignore them instead")
    db.run("DELETE FROM videos WHERE artist_id = ?", (artist_id,))
    db.run("DELETE FROM artists WHERE id = ?", (artist_id,))
    return {"ok": True}


@app.post("/api/artists/{artist_id}/ignore")
async def api_ignore_artist(artist_id: int, request: Request):
    payload = await request.json()
    ignored = 1 if payload.get("ignored") else 0
    db.run("UPDATE artists SET ignored = ? WHERE id = ?", (ignored, artist_id))
    if ignored:
        db.run("UPDATE videos SET state = 'filtered', error = 'artist ignored' "
               "WHERE artist_id = ? AND state = 'new'", (artist_id,))
    else:
        db.run("UPDATE videos SET state = 'new', error = NULL WHERE artist_id = ? "
               "AND state = 'filtered' AND error = 'artist ignored'", (artist_id,))
        jobs.start("match", jobs.match)
    return {"ok": True}


@app.post("/api/artists/{artist_id}/resolve")
async def api_resolve_artist(artist_id: int):
    try:
        found = await jobs.resolve_artist(artist_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc
    return {"channels": found}


@app.post("/api/artists/{artist_id}/channels")
async def api_add_channel(artist_id: int, request: Request):
    payload = await request.json()
    value = (payload.get("value") or "").strip()
    try:
        channel_id = await asyncio.wait_for(asyncio.to_thread(yt.resolve_channel, value), 60)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Could not read that channel: {exc}") from exc
    title = ""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=20,
                                     headers={"User-Agent": yt.USER_AGENT}) as client:
            feed = await yt.fetch_feed(client, channel_id)
        title = feed.get("title") or ""
    except Exception:  # noqa: BLE001
        pass
    db.run("INSERT OR IGNORE INTO channels "
           "(artist_id, channel_id, title, kind, score, enabled, auto) "
           "VALUES (?, ?, ?, 'manual', 1.0, 1, 0)",
           (artist_id, channel_id, title or channel_id))
    db.run("UPDATE artists SET ignored = 0, resolved_at = COALESCE(resolved_at, ?) "
           "WHERE id = ?", (db.now(), artist_id))
    return {"ok": True, "channel_id": channel_id, "title": title}


@app.post("/api/channels/{channel_row_id}/toggle")
def api_toggle_channel(channel_row_id: int):
    row = db.one("SELECT enabled, channel_id FROM channels WHERE id = ?",
                 (channel_row_id,))
    if not row:
        raise HTTPException(404, "Unknown channel")
    enabled = 0 if row["enabled"] else 1
    db.run("UPDATE channels SET enabled = ? WHERE id = ?", (enabled, channel_row_id))
    if not enabled:
        db.run("UPDATE videos SET state = 'filtered', error = 'channel disabled' "
               "WHERE channel_id = ? AND state = 'new'", (row["channel_id"],))
    else:
        db.run("UPDATE videos SET state = 'new', error = NULL WHERE channel_id = ? "
               "AND state = 'filtered' AND error = 'channel disabled'",
               (row["channel_id"],))
        jobs.start("match", jobs.match)
    return {"ok": True}


@app.delete("/api/channels/{channel_row_id}")
def api_delete_channel(channel_row_id: int):
    row = db.one("SELECT channel_id FROM channels WHERE id = ?", (channel_row_id,))
    if row:
        db.run("UPDATE videos SET state = 'filtered', error = 'channel removed' "
               "WHERE channel_id = ? AND state = 'new'", (row["channel_id"],))
    db.run("DELETE FROM channels WHERE id = ?", (channel_row_id,))
    return {"ok": True}


# --------------------------------------------------------------------------
# OAuth
# --------------------------------------------------------------------------

@app.get("/oauth/start")
async def oauth_start(request: Request):
    client_id = db.get_setting("oauth_client_id")
    if not client_id or not db.get_setting("oauth_client_secret"):
        return RedirectResponse("/?oauth=missing_client")
    base = config.PUBLIC_URL or str(request.base_url).rstrip("/")
    current = f"{base}/oauth/callback"
    redirect = db.get_setting("oauth_redirect")
    # a saved URI from another host would fail at Google, so follow the host
    # the browser is actually using unless PUBLIC_URL pins it
    if not redirect or (not config.PUBLIC_URL
                        and urlsplit(redirect).netloc != urlsplit(current).netloc):
        redirect = current
    db.set_setting("oauth_redirect", redirect)
    state = secrets.token_urlsafe(24)
    db.set_setting("oauth_state", state)
    return RedirectResponse(yt.auth_url(state, client_id, redirect))


@app.get("/oauth/callback")
async def oauth_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse(f"/?oauth={error}")
    if not code or state != db.get_setting("oauth_state"):
        return RedirectResponse("/?oauth=state_mismatch")
    db.set_setting("oauth_error", "")
    try:
        payload = await yt.exchange_code(code)
        db.set_setting("oauth_refresh_token", payload.get("refresh_token", ""))
        db.set_setting("oauth_access_token", payload.get("access_token", ""))
        db.set_setting("oauth_expires_at",
                       str(int(time.time()) + int(payload.get("expires_in", 3600))))
        info = await yt.account_info()
        db.set_setting("oauth_account", info.get("title", ""))
    except Exception as exc:  # noqa: BLE001
        db.set_setting("oauth_error", str(exc)[:300])
        return RedirectResponse("/?oauth=exchange_failed")
    return RedirectResponse("/?oauth=connected")


@app.post("/oauth/disconnect")
def oauth_disconnect():
    for key in ("oauth_refresh_token", "oauth_access_token", "oauth_expires_at",
                "oauth_account"):
        db.set_setting(key, "")
    return {"ok": True}
