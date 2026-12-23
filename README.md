# Musicify
Music streaming service to stream music directly to an AirPlay-compatible speaker via Icecast2.

## Setup
1. Clone the repository and navigate to the project directory.
```bash
git clone https://github.com/termuxBash/Musicify
cd Musicify
```
2. Run the setup helper on Debian or Ubuntu:
```bash
sudo python3 setup.py
```
It installs Icecast2 and FFmpeg, asks before installing the Python requirements (including yt-dlp) and Deno, detects the computer's local network IP, prompts for the Bose IP and required YouTube/Gemini API keys, creates `.env`, configures the `/mpv.ogg` Icecast mount, and creates a one-second silent fallback. It also creates `~/Music` and `~/Music/playlists` by default.

The helper backs up the Icecast configuration to `/etc/icecast2/icecast.xml.musicify-backup`. If setup is performed manually, configure `/etc/icecast2/icecast.xml` with:
### Linux configuration example
`/etc/icecast2/icecast.xml`:
```xml
<mount>
  <mount-name>/mpv.ogg</mount-name>
  <fallback-mount>/silent.mp3</fallback-mount>
  <fallback-override>1</fallback-override>
</mount>
```
The setup helper creates `/usr/share/icecast2/web/silent.mp3` automatically. For manual setup, copy a silent MP3 there and set the correct permissions. The Debian package commonly uses the `source` user with source password `hackme`; keep this consistent with the Icecast URL used by the FFmpeg service.

3. Get a YouTube Data API key and Gemini API key and set them in `.env`. Both are required for YouTube search and AI recommendations. MusicBrainz metadata lookups do not require an API key.

4. If you are not using the setup helper, install the required Python dependencies using pip. `yt-dlp` is included in `requirements.txt`; Deno must also be installed because yt-dlp uses it for YouTube JavaScript challenges:
```bash
python3 -m pip install -r requirements.txt
# Install Deno separately if it is not already available:
curl -fsSL https://deno.land/install.sh | sh
```

5. Set `BOSE_IP` to the speaker's address. The setup helper detects the host address and uses it for `STREAM_URL` and the first `STREAM_FALLBACK_URLS` entry.
Configure the bose is_on() to return true always incase of incompatibility with the speaker api

For TV playback, install Android Platform Tools and make `adb` available on `PATH`:
```bash
sudo apt install android-tools-adb
```
Enable wireless debugging or network ADB on the Android TV, set `TV_ADB_IP` in `.env` to its `host:port` address (default `192.168.29.193:5555`), and authorize the initial ADB prompt on the TV. The Settings buttons open the TV interface with audio (**Play on TV with audio**, `?tv`) or without starting audio playback (**Play on TV**, `?tvm`).

6. Start Musicify:
```bash
python3 app.py
```

## Interface requirements

- On mobile screens (up to 768px wide), swiping right from within the leftmost quarter of the main content opens the side panel. Vertical scrolling remains available, and gestures starting on buttons, links, selects, textareas, or labels are left to those controls.
- The side panel can be dismissed on mobile with a leftward swipe in a non-interactive area.
- The autoplay switch is vertically centered in the top navigation.
- The **Play on TV** and **Play on TV with audio** actions appear side by side in Settings.

## Environment

Set these in your `.env` file to override runtime defaults:

- `BOSE_IP` for the Bose SoundTouch device IP address.
- `STREAM_URL` for the primary Icecast stream URL, normally `http://<host-ip>:8000/mpv.ogg`.
- `STREAM_FALLBACK_URLS` for comma-separated fallback stream URLs.
- `ROOT_DIR` for the root music directory. Defaults to `~/Music`.
- `PLAYLIST_DIR` for the playlist text-files directory. Defaults to `~/Music/playlists`.
- `DOWNLOAD_DIR` for the base directory used for downloaded YouTube audio. Defaults to `~/Downloads`; Musicify creates a `ytdlp` subdirectory there automatically. If the configured directory already ends in `ytdlp`, it is used directly without adding another `ytdlp` level.
- `HISTORY_TABLE` for the active history table. Defaults to `history`; online player can switch it at `/youtube/<filename>`.
- `DB_FILENAME` for the SQLite database filename. Defaults to `history.sqlite3`.
- `TIME_OFFSET` for the hexadecimal Unix timestamp baseline used in playback history.
- `LYRICS_ENABLED` to control lyrics on startup (`true` / `false`).
- `AUTOPLAY_ENABLED` to control autoplay on startup (`true` / `false`).
- `INCOGNI_MODE` to disable history recording by default (`true` / `false`).
- `SONG_NAME_CLEANUP` for comma-separated title suffixes to remove.
- `APP_HOST` and `APP_PORT` for the Flask server bind address.
- `TV_ADB_IP` for the Android TV's ADB address, including port. Defaults to `192.168.29.193:5555`.
- `YOUTUBE_API_KEY` for YouTube Data API access (required).
- `BACKUP_YOUTUBE_API_KEY` for an optional second YouTube key.
- `GEMINI_API_KEY` for AI recommendations (required for that feature).
- `GEMINI_MODEL` for the Gemini model name.
- `MUSIC_ATLAS_KEY` for optional integrations.

## User settings

`userconfig.json` stores app-managed settings and is created or migrated by setup. It contains:

- `lyrics_offset_online_ms` and `lyrics_offset_local_ms`: independent synced lyric timing adjustments in milliseconds. Both default to `-13000`; negative values delay lyrics and positive values advance them. Existing `lyrics_offset_ms` values are used to initialize both offsets when migrating older settings.
- `lyrics_effort`: maximum lyrics lookup stage, one of `LRCLIB`, `LYRICA`, or `GEMINI`. These stages allow the app to use LRCLIB lyrics, then Lyrica transformations, then Gemini romanization, respectively. The default is `GEMINI`.
- `radio`: numbered station presets (`1` through `6`), a `favorites` list populated when a station is starred, and the supported genre filters.

The settings panel saves changes to `userconfig.json` immediately, so they persist across server restarts. If a setting is absent or invalid, `settings.py` uses its default. Neither lyrics setting is configured in `.env`.

## URL Parameters

You can pass query parameters to page URLs to trigger interface actions and toggle features automatically on load:

| Parameter | Aliases | Description |
| :--- | :--- | :--- |
| `lyrics` | — | Automatically enables the lyrics display if currently disabled. |
| `openModal` | `nowPlaying` | Opens the Now Playing modal immediately on page load. |
| `autoplayOn` | `autoplay` | Automatically enables auto-play after a 5-second delay if currently disabled. |
| `playOnDevice` | `playStream` | Starts playing the Icecast audio stream directly on the current browser/device (triggers the device play/pause button). Due to browser autoplay policies, playback begins immediately or activates on the user's first interaction if blocked. |
| `tv` | — | TV mode shortcut: enables lyrics, opens the Now Playing modal, enables autoplay, starts device playback, and applies the TV layout. |

### Example

```text
http://<host-ip>:5000/?lyrics&openModal&autoplayOn&playOnDevice
http://<host-ip>:5000/?tv
```
*(Accepts bare flags like `?lyrics` or explicit values like `?lyrics=1` / `?lyrics=true`)*

The Radio page is available at `/radio`. It loads top-voted stations from Radio Browser after the page is displayed, supports station search and genre filters, and plays streams directly through the SoundTouch speaker. Use a station's star button to save it to one of the six numbered presets; the separate heart button adds it to Radio favorites in the side panel. Presets can be played from the page or directly at `/radio/1` through `/radio/6`. Favorites can be played from the side panel or directly at `/radio/fav/<station-name>`; the route matches exact names, partial name fragments, or fuzzy typos against saved favorites. Page controls ask for confirmation before starting Radio playback, while direct preset and favorite URLs intentionally take control immediately. Presets and favorites are stored independently in the `radio` object in `userconfig.json`.

The Radio page is available at `/radio`. It loads top-voted stations from Radio Browser after the page is displayed, supports station search and genre filters, and plays streams directly through the SoundTouch speaker. Use a station's star button to save it to one of the six numbered presets; the separate heart button adds it to Radio favorites in the side panel. Presets can be played from the page or directly at `/radio/1` through `/radio/6`. Favorites can be played from the side panel or directly at `/radio/fav/<station-name>`; the route matches exact names, partial name fragments, or fuzzy typos against saved favorites. Page controls ask for confirmation before starting Radio playback, while direct preset and favorite URLs intentionally take control immediately. Presets and favorites are stored independently in the `radio` object in `userconfig.json`.

Musicify can start without an internet connection, and local playback remains available. Radio station discovery and search require a connection to Radio Browser and are unavailable while offline.

After setup, install Python dependencies and start Musicify:
```bash
python3 -m pip install -r requirements.txt
python3 app.py
```
