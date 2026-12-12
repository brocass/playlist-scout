# Privacy policy

Playlist Scout is self-hosted software. This policy describes what the copy you
run does with your data — the operator of the instance is whoever installed it.

## What is stored

All data lives in the `/data` volume of the instance you run, in a single SQLite
file. Nothing is sent anywhere except the requests described below.

- **Google account**: an OAuth refresh token and short-lived access token for
  the YouTube scope, plus the channel name shown in Settings. These are used
  only to insert videos you accept into the playlist you configured.
- **Playlist contents**: video ids and titles read from the YouTube playlists
  you configure, used to avoid offering duplicates.
- **Video metadata**: ids, titles, thumbnails, publish dates and durations of
  videos published by channels the app follows.
- **Local media index**: file paths, artist and title parsed from filenames in
  the music and video folders you mount. File contents are never read or
  uploaded.
- **Settings**: the values you enter in the Settings screen.

## What is transmitted

- **To YouTube / Google**: public page requests (channel feeds, search,
  channel listings) and YouTube Data API calls to insert accepted videos. No
  local files or personal data are sent.
- **To nobody else**. There is no analytics, telemetry, crash reporting or
  third-party service.

## Retention and deletion

Data stays until you delete it.

- **Disconnect** in Settings → YouTube deletes the stored tokens.
- Deleting the `/data` volume removes everything else.

## Cookies

The app sets no cookies. It uses HTTP basic auth only if the operator sets
`SCOUT_PASSWORD`.
