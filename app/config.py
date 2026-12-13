"""Runtime paths and default settings.

Everything that differs between installs lives here (env) or in the
settings table (UI). Paths are env-only so the container stays portable.
"""
import os
from pathlib import Path

MUSIC_DIR = Path(os.getenv("MUSIC_DIR", "/music"))
VIDEO_DIR = Path(os.getenv("VIDEO_DIR", "/videos"))
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "scout.db"

PORT = int(os.getenv("PORT", "8080"))
PASSWORD = os.getenv("SCOUT_PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".m4v", ".avi", ".mov", ".mpg", ".mpeg"}

DEFAULTS = {
    # YouTube
    "target_playlist": "PLHFLO3nNiZmE",
    "target_playlist_title": "",
    "sync_playlists": "PLHFLO3nNiZmE,PLXbJULX9u6og",
    "owned_playlists": "PLXbJULX9u6og",
    "completed_playlist": "",
    "auto_move": "1",
    "promote_hours": "1",
    "oauth_client_id": "",
    "oauth_client_secret": "",
    "oauth_redirect": "",
    "oauth_refresh_token": "",
    "oauth_access_token": "",
    "oauth_expires_at": "0",
    "oauth_account": "",
    "channels_per_artist": "2",
    "resolve_threshold": "0.66",
    "resolve_batch": "120",
    # Schedule (hours; 0 disables the timer)
    "poll_interval_hours": "12",
    "library_scan_hours": "12",
    "videos_scan_hours": "12",
    "playlist_sync_hours": "6",
    # Filters
    "min_duration": "45",
    "max_duration": "1800",
    "exclude_shorts": "1",
    "require_patterns": "",
    "exclude_patterns": (
        "official audio|lyric video|lyrics|full album|album stream|"
        "dj set|live at|interview|teaser|trailer|#shorts|reaction"
    ),
    "max_age_days": "90",
    "metube_url": "",
    "ui_list_limit": "300",
}
