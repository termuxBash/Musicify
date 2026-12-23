"""#core.settings - Centralized configuration and environment variable management for Musicify
Settings file that can be imported for access to all environment variables and configuration values in one place. This helps avoid circular imports and keeps configuration organized.

"""
import json
import logging
import os
import re
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# Development-only override for yt-dlp's YouTube player client.
# Leave as None to let yt-dlp use its default player clients.
YOUTUBE_PLAYER_CLIENT = None


def env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

def env_list(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]

def env_int(name, default=0):
    value = os.getenv(name)
    if value is None:
        return default
    v = value.split("#")[0].strip()
    try:
        return int(v)
    except ValueError:
        return default


DEFAULT_LYRICS_OFFSET_MS = -13000
LYRICS_EFFORT_LEVELS = ("LRCLIB", "LYRICA", "GEMINI")
DEFAULT_SYSTEM_PROMPT = (
    "Recommend 3 songs that fit this vibe. "
    "Constraint: Include 1 or 2 songs by the same artist as the current track, "
    "but ensure at least 1 recommendation is from a different, matching artist "
    "(do not make all 3 by the same artist)."
)
RADIO_GENRES = (
    "pop",
    "rock",
    "jazz",
    "classical",
    "electronic",
    "dance",
    "hip hop",
    "metal",
    "country",
    "blues",
    "ambient",
    "folk",
    "reggae",
    "soul",
    "funk",
    "indie",
    "alternative",
    "house",
    "techno",
    "chillout",
)
DEFAULT_THEMES = (
    {
        "name": "Christmas",
        "date_range": "24/12-26/12",
        "background_color": "#18251d",
        "svg": "christmas.svg",
        "song": "Last Christmas - Wham!",
    },
    {
        "name": "New Year",
        "date_range": "31/12-01/01",
        "background_color": "#171b32",
        "svg": "new-year.svg",
        "song": "Happy New Year - ABBA",
    },
    {
        "name": "Republic Day",
        "date_range": "26/01-26/01",
        "background_color": "#202833",
        "svg": "republic-day.svg",
        "song": "Vande Mataram - A. R. Rahman",
    },
    {
        "name": "Independence Day",
        "date_range": "15/08-15/08",
        "background_color": "#24251d",
        "svg": "independence-day.svg",
        "song": "Maa Tujhe Salaam - A. R. Rahman",
    },
    {
        "name": "favicon",
        "date_range": "23/10-23/10",
        "background_color": "#04A",
        "svg": "favicon.svg",
        "song": "Dancing Queen - ABBA",
    },
)
_THEME_DATE_RANGE_RE = re.compile(r"^(\d{2})/(\d{2})-(\d{2})/(\d{2})$")
_THEME_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")
_THEME_SVGS = {
    "christmas.svg",
    "new-year.svg",
    "republic-day.svg",
    "independence-day.svg",
    "favicon.svg",
}
USER_CONFIG_PATH = Path(__file__).resolve().parent.parent / "userconfig.json"
_user_config_lock = threading.RLock()
_logger = logging.getLogger(__name__)


def _validate_themes(themes, *, strict=False):
    if not isinstance(themes, list):
        if strict:
            raise ValueError("themes must be a list")
        _logger.warning("Ignoring invalid themes in userconfig.json; expected a list.")
        return []

    validated = []
    for theme in themes:
        if not isinstance(theme, dict):
            valid = False
        else:
            date_range = theme.get("date_range")
            match = (
                _THEME_DATE_RANGE_RE.fullmatch(date_range)
                if isinstance(date_range, str)
                else None
            )
            valid = (
                isinstance(theme.get("name"), str)
                and bool(theme["name"].strip())
                and match is not None
                and isinstance(theme.get("background_color"), str)
                and _THEME_COLOR_RE.fullmatch(theme["background_color"]) is not None
                and isinstance(theme.get("svg"), str)
                and theme.get("svg") in _THEME_SVGS
                and isinstance(theme.get("song"), str)
            )
            if valid:
                try:
                    date(2000, int(match.group(2)), int(match.group(1)))
                    date(2000, int(match.group(4)), int(match.group(3)))
                except ValueError:
                    valid = False

        if valid:
            validated.append(
                {
                    "name": theme["name"].strip(),
                    "date_range": theme["date_range"],
                    "background_color": theme["background_color"],
                    "svg": theme["svg"],
                    "song": theme["song"],
                }
            )
        elif strict:
            raise ValueError(
                "each theme must have a name, valid DD/MM-DD/MM date_range, "
                "hex background_color, bundled theme SVG, and song"
            )
        else:
            _logger.warning("Ignoring invalid seasonal theme in userconfig.json.")

    return validated


def _read_user_config():
    config = {}
    try:
        with USER_CONFIG_PATH.open(encoding="utf-8") as config_file:
            loaded_config = json.load(config_file)
        if isinstance(loaded_config, dict):
            config = loaded_config
        else:
            _logger.warning("Ignoring userconfig.json because its root value must be an object.")
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError) as error:
        _logger.warning("Could not read userconfig.json: %s", error)

    systemprompt = config.get("systemprompt")
    if not isinstance(systemprompt, str) or not systemprompt.strip():
        config["systemprompt"] = DEFAULT_SYSTEM_PROMPT
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=USER_CONFIG_PATH.parent,
                prefix=".userconfig-",
                suffix=".tmp",
                delete=False,
            ) as config_file:
                temporary_path = Path(config_file.name)
                json.dump(config, config_file, indent=2)
                config_file.write("\n")
            os.replace(temporary_path, USER_CONFIG_PATH)
        except OSError as error:
            _logger.warning("Could not initialize systemprompt in userconfig.json: %s", error)

    legacy_offset_ms = config.pop("lyrics_offset_ms", DEFAULT_LYRICS_OFFSET_MS)
    if type(legacy_offset_ms) is not int:
        _logger.warning(
            "Invalid lyrics_offset_ms in userconfig.json; using %d.",
            DEFAULT_LYRICS_OFFSET_MS,
        )
        legacy_offset_ms = DEFAULT_LYRICS_OFFSET_MS

    offsets = {}
    for source in ("online", "local"):
        key = f"lyrics_offset_{source}_ms"
        offset_ms = config.get(key, legacy_offset_ms)
        if type(offset_ms) is not int:
            _logger.warning(
                "Invalid %s in userconfig.json; using %d.",
                key,
                legacy_offset_ms,
            )
            offset_ms = legacy_offset_ms
        offsets[key] = offset_ms

    effort = config.get("lyrics_effort", "GEMINI")
    if not isinstance(effort, str) or effort.upper() not in LYRICS_EFFORT_LEVELS:
        _logger.warning("Invalid lyrics_effort in userconfig.json; using GEMINI.")
        effort = "GEMINI"
    else:
        effort = effort.upper()

    themes = _validate_themes(config.get("themes", list(DEFAULT_THEMES)))
    return {**config, **offsets, "lyrics_effort": effort, "themes": themes}


_user_config = _read_user_config()
LYRICS_OFFSET_ONLINE_MS = _user_config["lyrics_offset_online_ms"]
LYRICS_OFFSET_LOCAL_MS = _user_config["lyrics_offset_local_ms"]
# Keep the legacy constant as an alias for callers that still expect one offset.
LYRICS_OFFSET_MS = LYRICS_OFFSET_ONLINE_MS
LYRICS_EFFORT = _user_config["lyrics_effort"]


def get_active_theme(target_date=None):
    """Return the seasonal theme matching target_date or the current India date."""
    if target_date is None:
        target_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    if not isinstance(target_date, date):
        raise TypeError("target_date must be a date or None")

    current_day = target_date.month * 100 + target_date.day
    with _user_config_lock:
        themes = _validate_themes(_user_config.get("themes", []))

    for theme in themes:
        match = _THEME_DATE_RANGE_RE.fullmatch(theme["date_range"])
        start = int(match.group(2)) * 100 + int(match.group(1))
        end = int(match.group(4)) * 100 + int(match.group(3))
        in_range = (
            start <= current_day <= end
            if start <= end
            else current_day >= start or current_day <= end
        )
        if in_range:
            return theme
    return None


def update_user_config(key, value):
    """Persist an app-managed setting and update the in-memory config."""
    global _user_config
    update_values = {key: value}
    if key in {"lyrics_offset_online_ms", "lyrics_offset_local_ms"}:
        if type(value) is not int:
            raise ValueError(f"{key} must be an integer")
    elif key == "lyrics_offset_ms":
        if type(value) is not int:
            raise ValueError("lyrics_offset_ms must be an integer")
        update_values = {
            "lyrics_offset_online_ms": value,
            "lyrics_offset_local_ms": value,
        }
    elif key == "lyrics_effort":
        if not isinstance(value, str) or value not in LYRICS_EFFORT_LEVELS:
            raise ValueError("lyrics_effort must be LRCLIB, LYRICA, or GEMINI")
    elif key == "systemprompt":
        if not isinstance(value, str):
            raise ValueError("systemprompt must be a string")
        update_values = {
            "systemprompt": value.strip() or DEFAULT_SYSTEM_PROMPT,
        }
    elif key == "radio":
        if not isinstance(value, dict):
            raise ValueError("radio must be an object")
        for number in map(str, range(1, 7)):
            station = value.get(number)
            if station is not None and (
                not isinstance(station, dict)
                or not isinstance(station.get("name"), str)
                or not isinstance(station.get("url"), str)
            ):
                raise ValueError(f"radio slot {number} must contain a name and URL")
        favorites = value.get("favorites")
        if not isinstance(favorites, list) or any(
            not isinstance(station, dict)
            or not isinstance(station.get("name"), str)
            or not isinstance(station.get("url"), str)
            for station in favorites
        ):
            raise ValueError("radio favorites must be a list of stations")
        genres = value.get("genres", RADIO_GENRES)
        if not isinstance(genres, (list, tuple)) or any(
            not isinstance(genre, str) or genre not in RADIO_GENRES
            for genre in genres
        ):
            raise ValueError("radio genres must be selected from the supported genre list")
    elif key == "themes":
        update_values = {"themes": _validate_themes(value, strict=True)}
    else:
        raise ValueError(f"Unsupported userconfig setting: {key}")

    with _user_config_lock:
        updated_config = {**_user_config, **update_values}
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=USER_CONFIG_PATH.parent,
                prefix=".userconfig-",
                suffix=".tmp",
                delete=False,
            ) as config_file:
                temporary_path = Path(config_file.name)
                json.dump(updated_config, config_file, indent=2)
                config_file.write("\n")
            os.replace(temporary_path, USER_CONFIG_PATH)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
        _user_config = updated_config


def get_system_prompt():
    """Return the configured autoplay recommendation prompt or its default."""
    with _user_config_lock:
        prompt = _user_config.get("systemprompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return DEFAULT_SYSTEM_PROMPT
        return prompt.strip()


def get_radio_config():
    """Return a copy of the saved radio presets and favorites."""
    with _user_config_lock:
        configured_radio = _user_config.get("radio", {})
        configured_radio = configured_radio if isinstance(configured_radio, dict) else {}
        presets = {}
        for number in range(1, 7):
            key = str(number)
            station = configured_radio.get(key)
            presets[key] = (
                dict(station)
                if isinstance(station, dict)
                and isinstance(station.get("name"), str)
                and isinstance(station.get("url"), str)
                else None
            )

        configured_favorites = configured_radio.get("favorites", [])
        favorites = [
            dict(station)
            for station in configured_favorites
            if isinstance(station, dict)
            and isinstance(station.get("name"), str)
            and isinstance(station.get("url"), str)
        ] if isinstance(configured_favorites, list) else []
        configured_genres = configured_radio.get("genres", RADIO_GENRES)
        genres = (
            [genre for genre in configured_genres if genre in RADIO_GENRES]
            if isinstance(configured_genres, list)
            else list(RADIO_GENRES)
        )
        return {**presets, "favorites": favorites, "genres": genres}


#Server settings
APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "5000"))
TV_ADB_IP = os.getenv("TV_ADB_IP", "192.168.29.193:5555")

# Bose SoundTouch settings
BOSE_IP = os.getenv("BOSE_IP", "192.168.29.234")

STREAM_URL = os.getenv("STREAM_URL", "http://192.168.29.157:8000/mpv.ogg")
raw_fallbacks = os.getenv("STREAM_FALLBACK_URLS", "")

STREAM_FALLBACK_URLS = (
    [u.strip() for u in raw_fallbacks.split(",") if u.strip()]
    if raw_fallbacks
    else ["http://192.168.29.229:8000/mpv.ogg", "http://127.0.0.1:8000/mpv.ogg"]
)

active_stream_url = STREAM_URL

for url in [STREAM_URL] + STREAM_FALLBACK_URLS:
    try:
        if requests.get(url, timeout=2.0, stream=True).status_code == 200:
            active_stream_url = url
            break
    except requests.RequestException:
        continue

STREAM_URL = active_stream_url

#Local file and playlist settings
ROOT_DIR = os.getenv("ROOT_DIR", os.path.expanduser("~/Music"))
PLAYLIST_DIR = os.getenv("PLAYLIST_DIR", os.path.expanduser("~/Music/playlists"))
DOWNLOAD_DIR = os.path.expanduser(os.getenv("DOWNLOAD_DIR", "~/Downloads"))
HISTORY_TABLE = os.getenv("HISTORY_TABLE", "history")
DB_FILENAME = os.getenv("DB_FILENAME", "history.sqlite3")
_history_file_lock = threading.Lock()

def get_history_table():
    with _history_file_lock:
        return HISTORY_TABLE

def set_history_table(table_name):
    global HISTORY_TABLE
    with _history_file_lock:
        HISTORY_TABLE = table_name

TIME_OFFSET = env_int("TIME_OFFSET", 0)
DEFAULT_LYRICS_ENABLED = env_bool("LYRICS_ENABLED", False)
DEFAULT_AUTOPLAY_ENABLED = env_bool("AUTOPLAY_ENABLED", False)
DEFAULT_INCOGNI_MODE = env_bool("INCOGNI_MODE", False)

SONG_NAME_CLEANUP = [
    "official music video",
    "official lyrics video",
    "official lyric video",
    "official audio",
    "official video",
    "official lyrics",
    "official lyric",
    "lyrics video",
    "lyric video",
    "music video",
    "club mix",
    "extended mix",
    "radio mix",
    "remix",
    "mix",
    "version",
    "official",
    "lyrics",
    "lyric",
    "audio",
    "video",
]
SONG_NAME_CLEANUP.extend(env_list("SONG_NAME_CLEANUP", []))


YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")
BACKUP_YOUTUBE_API_KEY = os.getenv("BACKUP_YOUTUBE_API_KEY", YOUTUBE_API_KEY)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")


MUSIC_ATLAS_KEY = os.getenv("MUSIC_ATLAS_KEY", "PlaceholderKeyForMusicAtlas")