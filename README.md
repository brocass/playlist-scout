# Playlist Scout

A locally hosted page that watches the artists in your music library for new
music videos on YouTube, presents them as a YouTube-style playlist, and pushes
the ones you accept into a YouTube playlist that MeTube downloads.

Nothing is scraped per-request and nothing is downloaded by this app — it is
just discovery, review and queueing.

```
music library ──► artist/channel index ──► YouTube channel RSS (free)
                                              │
                                     new videos, filtered
                                              │
                       ┌──────────────────────┴──────────────────────┐
                       │  already in library?  already in playlist?  │
                       └──────────────────────┬──────────────────────┘
                                              │
                                    review page (this app)
                                              │  accept
                                              ▼
                          your YouTube playlist ──► MeTube ──► videos folder
                                              │                        │
                                              └──────── excluded ◄─────┘
```

## What you get

- **Playlist page**: player on the left, video list on the right, thumbnails,
  durations, relative "added" times, keyboard control (`j`/`k`, `a`, `x`, `/`).
- **Sorting** by date added, date published, artist or title; filter by new,
  added, already in library, hidden, or everything.
- **Discovery** from YouTube's public channel RSS feeds — no API key, no quota,
  a few thousand channels per poll.
- **Duplicate suppression** from two independent sources: your "already
  downloaded" YouTube playlists (exact video IDs) and a fuzzy match against the
  filenames in your video folder.
- **Accepting** inserts the video into your target YouTube playlist through the
  YouTube Data API, which MeTube then picks up as usual.
- **Self-cleaning**: once MeTube downloads something it appears in the owned
  folder/playlist and drops off the list automatically.
- **Artist review**: every artist→channel mapping is visible and editable, since
  ambiguous names (`Air`, `757`, `300 Degrees`) will sometimes guess wrong.

## Requirements

- Docker (or Python 3.12+ to run it directly)
- Read-only access to your music library and your downloaded videos
- A Google account with the target playlist
- MeTube already watching that playlist (unchanged)

## Quick start

1. Edit `docker-compose.yml` so the two volume paths point at your folders:

   ```yaml
   volumes:
     - "/mnt/pool/Music/Music:/music:ro"
     - "/mnt/pool/Videos/Music Videos:/videos:ro"
     - ./data:/data
   ```

2. Start it:

   ```bash
   docker compose up -d --build
   ```

3. Open <http://localhost:8181> (the host port is `SCOUT_PORT` in
   `docker-compose.yml`). The first run kicks off automatically:

   | Job | What it does | First run |
   |---|---|---|
   | Scan music library | indexes artist folders | seconds |
   | Index video folder | parses `Artist - Title.ext` | seconds |
   | Sync playlists | reads your playlists for known IDs | ~1 min per 2000 |
   | Find artist channels | searched, then checked against their uploads | ~2 s each, batched |
   | Check channels | polls every channel's RSS feed | minutes |

   A 1000-artist library takes roughly 10–25 minutes to resolve end to end: every
   artist costs a search, and likely channels are checked against their uploads
   before being trusted. Progress is shown in the bar at the top of the page, and
   the list fills in as channels are added — you do not need to wait for it.

4. Connect YouTube (only needed to *add* videos). See below.

## Google OAuth setup (once)

Playlist reads and channel feeds need no credentials. Writing to a playlist
does, because a public API cannot add to your account anonymously.

1. <https://console.cloud.google.com> → create a project.
2. **APIs & Services → Library → YouTube Data API v3 → Enable**.
3. **OAuth consent screen**: External, add your own Google account as a test
   user. (If you leave the app in *Testing* mode Google expires refresh tokens
   after 7 days; publishing the app — even unverified — avoids that. For a
   personal project the "unverified app" warning is expected.)
4. **Credentials → Create credentials → OAuth client ID → Web application**.
   For the redirect URI, use the address you will actually browse from plus
   `/oauth/callback`, e.g. `http://localhost:8181/oauth/callback` or
   `http://192.168.0.2:8181/oauth/callback`. The Settings page shows the exact
   value to paste.
5. Paste the client ID and secret into **Settings → YouTube**, click
   **Connect YouTube**, approve. Leave *Redirect URI* empty to use the address
   you are browsing from.

**"Access blocked: … has not completed the Google verification process"** means
the app is still in *Testing* and the account you signed in with is not an
approved tester. OAuth consent screen → **Test users → Add users**, add that
exact address, and retry. Being the project owner does not count as a test user.

Then **Publish app** on the same screen. While the app is in *Testing*, Google
expires refresh tokens after 7 days, so the connection silently dies every week.
Publishing without verification is fine for personal use: you will see an
"unverified app" warning once, click *Advanced → Go to …*, and the token then
persists.

If you reused an OAuth client from another project (the consent screen shows
that project's app name), make sure **YouTube Data API v3** is enabled in *that*
project — otherwise inserts fail with `accessNotConfigured`.

Quota: each playlist insert costs 50 units of the 10,000/day default, so
~200 accepted videos per day. Everything else in the app is free.

## Reviewing the list

The page opens on **New**, newest discovery first. `j`/`k` (or the arrow keys)
move through the list, `a` accepts, `x` dismisses, `/` searches. Accepting
inserts the video into your YouTube playlist and removes it from the list;
dismissing hides it for good. `Add first 20` batch-accepts when you trust a
run.

The first poll after a fresh install is a backlog: every channel contributes its
recent uploads, filtered to the last `max_age_days` (90 by default). After that
each poll only adds genuinely new uploads.

**Artists that are not in your library** (a new discovery, a guest artist, someone
you haven't bought yet) can be added in Settings → Artists: type a name, paste a
channel URL / `@handle` / `UC…` id, and it is polled like the rest. Leave the
channel empty and the automatic lookup will try to find it. Each channel name is
a link to its YouTube page, so you can confirm a mapping before trusting it.
Manually added artists survive library rescans and can be removed outright.

**When a channel is wrong** (ambiguous artist names are the usual reason):
Settings → Artists → *Most new videos* sorts by how much a channel is
contributing. Disabling a channel immediately hides its pending videos; removing
it forgets it, and `+ channel` accepts a channel URL, `@handle` or `UC…` id.
Artists with no channel at all are listed under *No channel yet*.

## Moving finished downloads

Once MeTube has downloaded something, the pending entry is dead weight. Set a
**Move to when downloaded** playlist and the app will insert the video there and
remove it from the target playlist, but only after a matching file actually
exists in your video folder.

- Matching is exact when the filename contains the video id
  (`Artist - Title [dQw4w9WgXcQ].mp4`), otherwise artist + title with a 0.92
  similarity floor.
- Each move costs 100 quota units (insert + lookup + delete), so at most 15 are
  done per run. The hourly job works through a backlog over a few hours;
  **Move downloaded now** starts a run on demand.
- Nothing is moved that has no local file, so an item stays in the pending
  playlist until MeTube finishes it.

## The MeTube half of the loop

MeTube already turns playlist entries into files, so nothing changes there.
One optional improvement: make new downloads carry the video ID so duplicate
detection is exact forever.

```yaml
# metube environment
OUTPUT_TEMPLATE: "%(title)s [%(id)s].%(ext)s"
OUTPUT_TEMPLATE_PLAYLIST: "%(playlist_title)s/%(title)s [%(id)s].%(ext)s"
```

Subscription downloads use the playlist template, manual ones the plain one.
Most titles already read `Artist - Track (Official Video)`, so prefixing the
uploader usually just duplicates the artist.

The scanner understands both `Artist - Title.mp4` and
`Artist - Title [dQw4w9WgXcQ].mp4`.

## Settings worth knowing

| Setting | Meaning |
|---|---|
| `target_playlist` | playlist accepted videos are inserted into |
| `owned_playlists` | playlists that mean "already downloaded" (comma separated) |
| `sync_playlists` | playlists read for duplicate detection |
| `poll_interval_hours` | how often channel feeds are checked |
| `resolve_threshold` | how strict the artist→channel match is (0.66 default) |
| `channels_per_artist` | how many channels per artist (official, VEVO, Topic) |
| `exclude_patterns` | case-insensitive regex of titles to hide |
| `require_patterns` | only titles matching this regex are offered (e.g. `video`) |
| `min_duration` / `max_duration` | shorts and mixes/livestreams are filtered out |
| `max_age_days` | how far back the first run looks (90 by default; 0 = everything) |

## Why RSS instead of the API for discovery

Durations and the short/live/post filter come from each channel's *Videos* tab
rather than from per-video lookups: one request per channel returns titles,
ids and durations, and videos that never appear there are Shorts, live streams
or community posts. Per-video watch-page requests get rate limited hard, so
this app does not make them.

`search.list` costs 100 quota units per call — a thousand artists would blow
through a day of quota in one pass and give you no history. Channel feeds are
free, stable, timestamped and cover the last 15 uploads per channel, which is
exactly the "what did my artists put out" question. The Data API is then only
used for the one thing it is good at: inserting into a playlist.

## Sharing it

Each person should run their own instance with their own OAuth client — a
refresh token is tied to one Google account, so instances are not shareable in
a meaningful way, but the image is. `./data` holds everything (SQLite database,
settings, tokens); copy it to move an install.

If you expose it beyond your LAN, put it behind a reverse proxy with TLS and set
`SCOUT_PASSWORD` (HTTP basic auth).

```yaml
environment:
  SCOUT_PASSWORD: "something-long"
```

## Running without Docker

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MUSIC_DIR=/path/to/music VIDEO_DIR=/path/to/videos DATA_DIR=./data \
  .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

## Troubleshooting

**Wrong channel attached to an artist** — Settings → Artists → search → remove
the bad channel, `Look up` again, or `+ channel` and paste the correct channel
URL / `@handle` / `UC…` id.

**Nothing appears** — check Settings → Artists for unresolved artists; lower
`resolve_threshold` to 0.55. If everything resolves but the list stays empty,
your artists simply have not uploaded since the feed window; the feeds hold the
last 15 uploads.

**Videos keep coming back after being added** — the target playlist read may be
failing (Settings → YouTube shows the playlist error). The app also hides
accepted items locally, so this should only matter for the "All" filter.

**Quota errors when accepting** — 200 inserts/day is the ceiling on the default
quota; the error is shown in the list and in Settings → YouTube.

## Layout

```
app/
  config.py      paths and default settings
  normalize.py   artist/title normalisation and fuzzy matching
  db.py          SQLite schema and helpers
  yt.py          yt-dlp readers, RSS parsing, OAuth, playlist inserts
  jobs.py        scans, channel resolution, polling, matching, scheduler
  main.py        JSON API and static files
  static/        the single-page UI (no build step)
```
