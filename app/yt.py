"""All YouTube access: yt-dlp for reading, Data API for writing."""
import asyncio
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

import httpx
import yt_dlp

from . import config, db

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
MEDIA = "{http://search.yahoo.com/mrss/}"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube"


# --------------------------------------------------------------------------
# yt-dlp readers (blocking; call via asyncio.to_thread)
# --------------------------------------------------------------------------

def _opts(flat: bool = False, ignore_errors: bool = True) -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": True,
        "socket_timeout": 20,
        "retries": 2,
        "extractor_retries": 1,
        "ignoreerrors": ignore_errors,
        "cachedir": str(config.DATA_DIR / "ytcache"),
        "extract_flat": "in_playlist" if flat else False,
    }


def search(query: str, limit: int = 8) -> list:
    """Flat search; returns candidates including their channel ids."""
    with yt_dlp.YoutubeDL(_opts(flat=True)) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    out = []
    for entry in (info or {}).get("entries") or []:
        if not entry or not entry.get("id"):
            continue
        out.append({
            "video_id": entry.get("id"),
            "title": entry.get("title") or "",
            "channel": entry.get("channel") or entry.get("uploader") or "",
            "channel_id": entry.get("channel_id") or entry.get("uploader_id"),
            "duration": entry.get("duration"),
            "view_count": entry.get("view_count"),
        })
    return out


def playlist(playlist_id: str) -> dict:
    url = f"https://www.youtube.com/playlist?list={playlist_id}"
    with yt_dlp.YoutubeDL(_opts(flat=True)) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    items = []
    for entry in info.get("entries") or []:
        if not entry or not entry.get("id"):
            continue
        items.append({
            "video_id": entry.get("id"),
            "title": entry.get("title") or "",
        })
    return {"title": info.get("title") or playlist_id, "items": items}


def search_channels(query: str, limit: int = 8) -> list:
    """Channel-filtered search - far better at finding the actual channel."""
    import urllib.parse
    url = ("https://www.youtube.com/results?search_query="
           + urllib.parse.quote(query) + "&sp=EgIQAg%3D%3D")
    opts = _opts(flat=True)
    opts["playlistend"] = 40
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    out, seen = [], set()
    for entry in info.get("entries") or []:
        if not entry:
            continue
        link = entry.get("url") or ""
        channel_id = entry.get("channel_id") or entry.get("id")
        if "/channel/" not in link or not channel_id:
            continue
        if channel_id in seen:
            continue
        seen.add(channel_id)
        out.append({"channel_id": channel_id, "title": entry.get("title") or ""})
        if len(out) >= limit:
            break
    return out


def channel_videos(channel_id: str, limit: int = 30, tab: str = "videos") -> dict:
    """Recent uploads from a channel's Videos tab: id -> duration seconds.

    This is the cheap way to get durations. The per-video watch page is
    rate limited very aggressively, the tab listing is not. It also leaves
    out Shorts, live streams and community posts, which is what we want.
    """
    opts = _opts(flat=True)
    opts["playlistend"] = limit
    url = f"https://www.youtube.com/channel/{channel_id}/{tab}"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    out = {}
    for entry in info.get("entries") or []:
        if entry and entry.get("id"):
            out[entry["id"]] = {"title": entry.get("title") or "",
                                "duration": entry.get("duration")}
    return out


# --------------------------------------------------------------------------
# Channel RSS (no key, no quota)
# --------------------------------------------------------------------------

def parse_feed(xml_text: str) -> dict:
    root = ET.fromstring(xml_text)
    title_node = root.find(f"{ATOM}title")
    entries = []
    for entry in root.findall(f"{ATOM}entry"):
        vid = entry.find(f"{YT}videoId")
        if vid is None or not vid.text:
            continue
        thumb = None
        group = entry.find(f"{MEDIA}group")
        if group is not None:
            thumbs = group.findall(f"{MEDIA}thumbnail")
            if thumbs:
                thumb = thumbs[-1].get("url")
        published = entry.find(f"{ATOM}published")
        title = entry.find(f"{ATOM}title")
        entries.append({
            "video_id": vid.text,
            "title": (title.text if title is not None else "") or "",
            "published_at": (published.text if published is not None else "") or "",
            "thumb": thumb,
        })
    return {"title": title_node.text if title_node is not None else "", "entries": entries}


async def fetch_feed(client: httpx.AsyncClient, channel_id: str) -> dict:
    response = await client.get(
        "https://www.youtube.com/feeds/videos.xml",
        params={"channel_id": channel_id},
    )
    response.raise_for_status()
    return await asyncio.to_thread(parse_feed, response.text)


def resolve_channel(value: str) -> str:
    """Accept a UC… id, a channel URL, or an @handle."""
    value = value.strip()
    match = re.search(r"(UC[0-9A-Za-z_-]{22})", value)
    if match:
        return match.group(1)
    if value.startswith("@"):
        url = f"https://www.youtube.com/{value}"
    elif value.startswith("http"):
        url = value
    else:
        url = f"https://www.youtube.com/@{value}"
    opts = _opts(flat=True)
    opts["playlistend"] = 1
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    channel_id = info.get("channel_id") or info.get("uploader_id") or ""
    if not str(channel_id).startswith("UC"):
        raise ValueError("Could not find a channel for that value")
    return channel_id


def extract_channel_id(value: str) -> str:
    value = value.strip()
    match = re.search(r"(UC[0-9A-Za-z_-]{22})", value)
    if match:
        return match.group(1)
    raise ValueError("Could not find a UC… channel id in that value")


# --------------------------------------------------------------------------
# OAuth + playlist writes (Data API v3)
# --------------------------------------------------------------------------

def auth_url(state: str, client_id: str, redirect: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


async def exchange_code(code: str) -> dict:
    client_id = db.get_setting("oauth_client_id")
    client_secret = db.get_setting("oauth_client_secret")
    redirect = db.get_setting("oauth_redirect")
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(TOKEN_URL, data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect,
            "grant_type": "authorization_code",
        })
    if response.status_code != 200:
        raise RuntimeError(f"Token exchange failed: {response.text[:300]}")
    return response.json()


async def _refresh() -> str:
    client_id = db.get_setting("oauth_client_id")
    client_secret = db.get_setting("oauth_client_secret")
    refresh_token = db.get_setting("oauth_refresh_token")
    if not refresh_token:
        raise RuntimeError("YouTube is not connected yet")
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(TOKEN_URL, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
    if response.status_code != 200:
        raise RuntimeError(
            "Could not refresh YouTube token (reconnect the account): "
            + response.text[:300]
        )
    payload = response.json()
    db.set_setting("oauth_access_token", payload.get("access_token", ""))
    expires_at = int(time.time()) + int(payload.get("expires_in", 3600))
    db.set_setting("oauth_expires_at", str(expires_at))
    if payload.get("refresh_token"):
        db.set_setting("oauth_refresh_token", payload["refresh_token"])
    return db.get_setting("oauth_access_token")


async def access_token() -> str:
    token = db.get_setting("oauth_access_token")
    expires_at = db.get_int("oauth_expires_at")
    if token and expires_at - 120 > int(time.time()):
        return token
    return await _refresh()


async def account_info() -> dict:
    token = await access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{API_BASE}/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code != 200:
        raise RuntimeError(response.text[:300])
    items = response.json().get("items") or []
    if not items:
        return {}
    snippet = items[0]["snippet"]
    return {"id": items[0]["id"], "title": snippet["title"],
            "handle": snippet.get("customUrl") or ""}


async def playlist_info(playlist_id: str) -> dict | None:
    """Who owns a playlist, readable with any valid token."""
    token = await access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{API_BASE}/playlists",
            params={"part": "snippet", "id": playlist_id},
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code != 200:
        return None
    items = response.json().get("items") or []
    if not items:
        return None
    snippet = items[0]["snippet"]
    channel_id = snippet.get("channelId", "")
    handle = ""
    if channel_id:
        async with httpx.AsyncClient(timeout=30) as client:
            channel = await client.get(
                f"{API_BASE}/channels",
                params={"part": "snippet", "id": channel_id},
                headers={"Authorization": f"Bearer {token}"},
            )
        if channel.status_code == 200:
            found = channel.json().get("items") or []
            if found:
                handle = found[0]["snippet"].get("customUrl") or ""
    return {"title": snippet.get("title", ""),
            "channel_id": channel_id,
            "channel_title": snippet.get("channelTitle", ""),
            "channel_handle": handle}


async def my_playlists() -> dict:
    """The playlists the connected account can actually edit."""
    token = await access_token()
    items, page = [], None
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params = {"part": "snippet", "mine": "true", "maxResults": "50"}
            if page:
                params["pageToken"] = page
            response = await client.get(f"{API_BASE}/playlists", params=params,
                                        headers={"Authorization": f"Bearer {token}"})
            if response.status_code != 200:
                raise RuntimeError(response.text[:300])
            data = response.json()
            for entry in data.get("items", []):
                items.append({"id": entry["id"],
                              "title": entry["snippet"].get("title", "")})
            page = data.get("nextPageToken")
            if not page:
                break
    return {"playlists": items}


async def playlist_remove(video_id: str, playlist_id: str) -> str | None:
    """Remove a video from a playlist. Returns an error string on failure."""
    token = await access_token()
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=30) as client:
        found = await client.get(
            f"{API_BASE}/playlistItems",
            params={"part": "id", "playlistId": playlist_id, "videoId": video_id},
            headers=headers,
        )
        if found.status_code != 200:
            return f"{found.status_code}: {found.text[:160]}"
        items = found.json().get("items") or []
        if not items:
            return None  # already gone
        removed = await client.delete(
            f"{API_BASE}/playlistItems",
            params={"id": items[0]["id"]},
            headers=headers,
        )
    if removed.status_code in (200, 204):
        return None
    try:
        reasons = [e.get("reason") for e in removed.json()["error"]["errors"]]
    except Exception:  # noqa: BLE001
        reasons = []
    if "quotaExceeded" in reasons:
        return "YouTube API daily quota exhausted - try again tomorrow"
    return f"{removed.status_code}: {removed.text[:160]}"


async def playlist_insert(video_id: str, playlist_id: str) -> str | None:
    """Add a video to a playlist. Returns an error string on failure."""
    token = await access_token()
    body = {
        "snippet": {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }
    }
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{API_BASE}/playlistItems",
            params={"part": "snippet"},
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code in (200, 201):
        return None
    try:
        error = response.json().get("error", {})
        reasons = [e.get("reason") for e in error.get("errors", [])]
        message = error.get("message") or ""
    except ValueError:
        reasons, message = [], response.text[:200]
    if "videoAlreadyInPlaylist" in reasons or "duplicate" in message.lower():
        return None
    if "quotaExceeded" in reasons:
        return "YouTube API daily quota exhausted - try again tomorrow"
    if "accessNotConfigured" in reasons:
        return ("YouTube Data API v3 is not enabled in the Google Cloud project "
                "that owns this client id")
    if {"forbidden", "insufficientPermissions", "playlistItemsNotAccessible"} & set(reasons):
        return ("The connected Google account cannot edit playlist "
                f"{playlist_id}. It belongs to another account or brand channel - "
                "reconnect with the account that owns it.")
    return f"{response.status_code}: {message or ' '.join(reasons)}"
