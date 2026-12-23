"""Recording metadata and artist-catalog lookups through MusicBrainz."""

import logging
import random
import re
import threading
import time

import requests

logger = logging.getLogger(__name__)

MUSICBRAINZ_RECORDING_URL = "https://musicbrainz.org/ws/2/recording"
MUSICBRAINZ_USER_AGENT = (
    "Musicify/1.0 (https://github.com/termuxBash/Musicify)"
)
_REQUEST_INTERVAL_SECONDS = 1.0
_MAX_REQUEST_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 0.5
_request_lock = threading.Lock()
_last_request_at = 0.0


def _escape_query_value(value):
    return re.sub(r'([+\-!(){}\[\]^"~*?:\\/])', r"\\\1", value)


def _query_for_recording(track, artist=None):
    track = track.strip()
    if artist:
        return (
            f'recording:"{_escape_query_value(track)}" AND '
            f'artist:"{_escape_query_value(artist.strip())}"'
        )
    if " - " in track:
        artist_name, track_name = track.split(" - ", 1)
        if artist_name.strip() and track_name.strip():
            return _query_for_recording(track_name, artist_name)
    return f'recording:"{_escape_query_value(track)}"'


def _request_recordings(query, limit, includes):
    global _last_request_at
    for attempt in range(_MAX_REQUEST_ATTEMPTS):
        try:
            with _request_lock:
                delay = _REQUEST_INTERVAL_SECONDS - (
                    time.monotonic() - _last_request_at
                )
                if delay > 0:
                    time.sleep(delay)
                _last_request_at = time.monotonic()
                response = requests.get(
                    MUSICBRAINZ_RECORDING_URL,
                    params={
                        "query": query,
                        "inc": includes,
                        "fmt": "json",
                        "limit": min(max(int(limit), 1), 100),
                    },
                    headers={"User-Agent": MUSICBRAINZ_USER_AGENT},
                    timeout=10,
                )
            response.raise_for_status()
            data = response.json()
            recordings = data.get("recordings", []) if isinstance(data, dict) else []
            if not isinstance(recordings, list):
                return []
            return [
                recording
                for recording in recordings
                if isinstance(recording, dict) and recording.get("title")
            ]
        except requests.RequestException as error:
            response = getattr(error, "response", None)
            status_code = getattr(response, "status_code", None)
            retryable = (
                not isinstance(error, requests.HTTPError)
                or status_code == 429
                or (status_code is not None and status_code >= 500)
            )
            if not retryable or attempt == _MAX_REQUEST_ATTEMPTS - 1:
                raise
            time.sleep(_RETRY_BACKOFF_SECONDS * (2 ** attempt))


def _normalize_recording(recording):
    artist_credit = recording.get("artist-credit") or []
    artist_parts = []
    artist_id = None
    for credit in artist_credit:
        if not isinstance(credit, dict):
            continue
        artist = credit.get("artist")
        if not isinstance(artist, dict):
            artist = {}
        artist_name = credit.get("name") or artist.get("name")
        if artist_name:
            artist_parts.append(str(artist_name))
            artist_id = artist_id or artist.get("id")
        artist_parts.append(credit.get("joinphrase") or "")

    releases = recording.get("releases") or []
    first_release = next(
        (
            release
            for release in releases
            if isinstance(release, dict) and release.get("title")
        ),
        {},
    )
    tags = recording.get("tags") or []
    try:
        duration_ms = int(recording["length"]) if recording.get("length") else None
    except (TypeError, ValueError):
        duration_ms = None

    return {
        "id": recording.get("id"),
        "track_name": recording["title"],
        "artist_name": "".join(artist_parts).strip() or None,
        "artist_id": artist_id,
        "album_name": first_release.get("title"),
        "duration_ms": duration_ms,
        "tags": [
            tag["name"]
            for tag in tags
            if isinstance(tag, dict) and tag.get("name")
        ],
    }


def search_recordings(track, artist=None, limit=10):
    if not isinstance(track, str) or not track.strip():
        return []
    recordings = _request_recordings(
        _query_for_recording(track, artist),
        limit,
        "releases+artist-credits+tags",
    )
    return [_normalize_recording(recording) for recording in recordings]


def get_recording_metadata(track, artist=None):
    recordings = search_recordings(track, artist=artist, limit=5)
    return recordings[0] if recordings else None


def resolve_track(query):
    recording = get_recording_metadata(query)
    if not recording:
        return None, None
    return recording["artist_name"], recording["track_name"]


def get_recommendations(query, limit=3):
    seed = get_recording_metadata(query)
    artist_id = seed.get("artist_id") if seed else None
    if not artist_id or not re.fullmatch(r"[0-9a-fA-F-]{36}", artist_id):
        return []

    recordings = _request_recordings(
        f"arid:{artist_id}",
        100,
        "artist-credits",
    )
    seed_id = seed.get("id")
    seed_title = (seed.get("track_name") or "").casefold()
    candidates = []
    seen = {seed_title}
    for recording in recordings:
        normalized = _normalize_recording(recording)
        title = normalized["track_name"]
        if recording.get("id") == seed_id or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        artist_name = normalized["artist_name"]
        candidates.append({
            "title": f"{artist_name} - {title}" if artist_name else title,
            "videoId": None,
        })

    return random.sample(candidates, min(limit, len(candidates)))
