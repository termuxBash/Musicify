"""Fetch lyrics and align romanized/translated text to LRCLIB timestamps."""

import logging
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import requests
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError

from google import genai  # type: ignore
from google.genai import types as genai_types  # type: ignore

from core import settings
from core.history_db import (
    delete_lyrics_cache,
    get_lyrics_cache,
    log_gemini_usage,
    save_lyrics_cache,
    upsert_local_song,
    upsert_song,
)
from services.lastfm_service import resolve_track

logger = logging.getLogger(__name__)

LYRICS_API_URL = "https://wilooper-lyrica.hf.space/lyrics/"
LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
TIMESTAMP_PATTERN = re.compile(r"\[(\d+):(\d{2}(?:\.\d+)?)\]")


def parse_synced_lyrics(synced_lyrics):
    """Return non-empty LRC lyric lines as sorted (seconds, text) pairs."""
    parsed = []
    for line in synced_lyrics.splitlines():
        timestamps = list(TIMESTAMP_PATTERN.finditer(line))
        if not timestamps:
            continue

        text = TIMESTAMP_PATTERN.sub("", line).strip()
        if not text:
            continue

        for timestamp in timestamps:
            minutes, seconds = timestamp.groups()
            parsed.append((int(minutes) * 60 + float(seconds), text))

    return sorted(parsed, key=lambda lyric: lyric[0])


def align_lyrics(transformed_lyrics, synced_lyrics, plain_lyrics=""):
    """Use LRCLIB's timestamps for transformed text, retaining unsynced lines otherwise."""
    source_lines = parse_synced_lyrics(synced_lyrics or "")
    transformed_lines = [
        re.sub(r"^(?:\[\d+:\d+(?:\.\d+)?\])+", "", line).strip()
        for line in (transformed_lyrics or "").splitlines()
    ]
    transformed_lines = [line for line in transformed_lines if line]

    if not transformed_lines:
        if source_lines:
            return source_lines
        return [(None, line.strip()) for line in (plain_lyrics or "").splitlines() if line.strip()]

    if not source_lines:
        return [(None, line) for line in transformed_lines]

    timestamped_lines = parse_synced_lyrics(transformed_lyrics or "")
    if timestamped_lines and TIMESTAMP_PATTERN.search(transformed_lyrics or ""):
        return [(timestamp, text) for timestamp, text in timestamped_lines]

    aligned = []
    for index, text in enumerate(transformed_lines):
        if len(transformed_lines) == len(source_lines):
            source_index = index
        elif len(transformed_lines) == 1:
            source_index = 0
        else:
            source_index = round(
                index * (len(source_lines) - 1) / (len(transformed_lines) - 1)
            )
            source_index = max(0, min(source_index, len(source_lines) - 1))
        aligned.append((source_lines[source_index][0], text))
    return aligned


def _ytmusic_lyrics_for_video(client, video_id):
    try:
        watch_playlist = client.get_watch_playlist(videoId=video_id, limit=1)
        browse_id = watch_playlist.get("lyrics") if isinstance(watch_playlist, dict) else None
        if not isinstance(browse_id, str) or not browse_id:
            return None

        result = client.get_lyrics(browse_id)
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("YouTube Music lyrics lookup failed for %s: %s", video_id, error)
        return None

    lyrics = result.get("lyrics") if isinstance(result, dict) else None
    if isinstance(lyrics, str):
        return lyrics.strip() or None
    if isinstance(lyrics, list):
        lines = [
            line.get("text") if isinstance(line, dict) else getattr(line, "text", None)
            for line in lyrics
        ]
        text = "\n".join(line.strip() for line in lines if isinstance(line, str) and line.strip())
        return text or None
    return None


def _fetch_ytmusic_lyrics(query, video_id=None):
    try:
        client = YTMusic()
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("Could not initialize YouTube Music lyrics lookup: %s", error)
        return None

    tried_video_ids = set()
    if isinstance(video_id, str) and video_id:
        tried_video_ids.add(video_id)
        lyrics = _ytmusic_lyrics_for_video(client, video_id)
        if lyrics:
            return lyrics

    try:
        results = client.search(query, filter="songs", limit=5) if query else []
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("YouTube Music search failed for %s: %s", query, error)
        return None

    for result in results or []:
        if not isinstance(result, dict):
            continue
        candidate_id = result.get("videoId")
        if not isinstance(candidate_id, str) or not candidate_id or candidate_id in tried_video_ids:
            continue
        tried_video_ids.add(candidate_id)
        lyrics = _ytmusic_lyrics_for_video(client, candidate_id)
        if lyrics:
            logger.info("Found fallback lyrics on YouTube Music for %s.", query)
            return lyrics

    return None


def is_non_english_script(lyrics):
    """Return whether text contains alphabetic characters outside the Latin script."""
    if not lyrics:
        return False

    return any(
        "LATIN" not in unicodedata.name(char, "")
        for char in lyrics
        if char.isalpha()
    )


def romanize_lyrics(lyrics, record_usage=True):
    """Romanize and translate lyrics with Gemini, preserving source line structure."""
    if not lyrics or not lyrics.strip() or not settings.GEMINI_API_KEY:
        return None

    prompt = f"""You are an expert multilingual transliteration and romanization system.

Automatically detect the language and transliterate each lyric line into Latin
characters, then translate that line into natural English. Return exactly one output
line for every input line, formatted as:
romanized lyrics | English translation
Use standard conventions such as Hepburn for Japanese and readable standard
transliteration for Hindi. Leave lines already written in Latin characters unchanged
on the romanized side. Preserve line order and timestamps. Return only the formatted
lyrics, with no headings or explanations.

LYRICS:
{lyrics}
"""
    client = genai.Client(api_key=settings.GEMINI_API_KEY)

    try:
        response = client.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="text/plain",
            ),
        )
        usage = response.usage_metadata
        if usage and record_usage:
            log_gemini_usage(usage, source_code=1)
        formatted_lyrics = response.text
        if not isinstance(formatted_lyrics, str):
            logger.warning("Gemini returned no lyric text.")
            return None
        formatted_lyrics = formatted_lyrics.strip()
        if not formatted_lyrics:
            logger.warning("Gemini returned empty lyrics.")
            return None
        return formatted_lyrics
    except Exception as error:
        logger.exception("Failed to romanize lyrics: %s", error)
        return None


class LyricsService:
    def __init__(
        self,
        enabled=settings.DEFAULT_LYRICS_ENABLED,
        offset_ms=settings.LYRICS_OFFSET_MS,
        local_offset_ms=settings.LYRICS_OFFSET_LOCAL_MS,
        lyrics_effort=settings.LYRICS_EFFORT,
    ):
        self.current_lyrics = []
        self.song_start_time = None
        self.enabled = enabled
        self.offsets_ms = {
            "online": offset_ms,
            "local": local_offset_ms,
        }
        self.lyrics_effort = lyrics_effort
        self.last_sent_lyric = None
        self.lyrics_source = None
        self._lock = threading.Lock()
        self._generation = 0
        self._cache_track_name = None
        self._cache_artist_name = None
        self._cache_song_id = None

    def reset(
        self,
        song_title,
        max_effort=None,
        local_path=None,
        video_id=None,
        incognito_mode=False,
        search_artist=None,
        search_track=None,
        skip_cache=False,
        force=False,
        save_cache=False,
        history_song_id=None,
    ):
        """Reset the timeline and fetch lyrics asynchronously for a new track."""
        with self._lock:
            self._generation += 1
            generation = self._generation
            self.current_lyrics = []
            self.song_start_time = time.time()
            self.last_sent_lyric = None
            self.lyrics_source = None
            self._cache_track_name = None
            self._cache_artist_name = None
            self._cache_song_id = None

        if not song_title or (not self.enabled and not force):
            return

        threading.Thread(
            target=self._load_lyrics,
            args=(
                song_title,
                generation,
                max_effort,
                local_path,
                video_id,
                incognito_mode,
                search_artist,
                search_track,
                skip_cache,
                save_cache,
                history_song_id,
            ),
            daemon=True,
        ).start()

    def search(
        self,
        track_name,
        artist_name,
        incognito_mode=False,
        force=False,
        save_cache=False,
        video_id=None,
        history_song_id=None,
    ):
        """Fetch lyrics for explicitly supplied track and artist names."""
        self.reset(
            f"{artist_name} - {track_name}",
            incognito_mode=incognito_mode,
            search_artist=artist_name,
            search_track=track_name,
            skip_cache=True,
            force=force,
            save_cache=save_cache,
            video_id=video_id,
            history_song_id=history_song_id,
        )

    def delete_current_lyrics(self):
        """Remove this track's cached lyrics and clear the active display."""
        with self._lock:
            track_name = self._cache_track_name
            artist_name = self._cache_artist_name
            song_id = self._cache_song_id
            self._generation += 1
            self.current_lyrics = []
            self.last_sent_lyric = None
            self.lyrics_source = None

        return delete_lyrics_cache(track_name, artist_name, song_id)

    def shift_timeline(self, seconds):
        with self._lock:
            if self.song_start_time is not None:
                self.song_start_time += seconds

    def set_offset(self, offset_ms, source="online"):
        if source not in self.offsets_ms:
            raise ValueError("source must be online or local")
        with self._lock:
            self.offsets_ms[source] = offset_ms

    def set_effort(self, lyrics_effort):
        with self._lock:
            self.lyrics_effort = lyrics_effort

    def _publish_lyrics(self, generation, lyrics, source):
        if not lyrics:
            return
        with self._lock:
            if generation == self._generation:
                self.current_lyrics = lyrics
                self.lyrics_source = source

    def _load_lyrics(
        self,
        song_title,
        generation,
        max_effort=None,
        local_path=None,
        video_id=None,
        incognito_mode=False,
        search_artist=None,
        search_track=None,
        skip_cache=False,
        save_cache=False,
        history_song_id=None,
    ):
        with self._lock:
            lyrics_effort = self.lyrics_effort
        max_step = settings.LYRICS_EFFORT_LEVELS.index(lyrics_effort)
        if max_effort is not None:
            max_step = min(max_step, settings.LYRICS_EFFORT_LEVELS.index(max_effort))

        query_title = song_title
        if local_path and Path(song_title).name == Path(local_path).name:
            query_title = Path(local_path).stem
        clean_query = re.sub(r"\(.*?\)|\[.*?\]", "", query_title)
        clean_query = re.sub(
            r"official music video|official video|video|lyrics",
            "",
            clean_query,
            flags=re.IGNORECASE,
        )
        query = " ".join(clean_query.split()).strip()
        if search_track is not None:
            cache_artist = search_artist
            cache_track = search_track
        elif " - " in query:
            cache_artist, cache_track = query.split(" - ", 1)
            cache_artist = cache_artist.strip()
            cache_track = cache_track.strip()
        else:
            cache_artist = None
            cache_track = query
        with self._lock:
            if generation == self._generation:
                self._cache_track_name = cache_track
                self._cache_artist_name = cache_artist

        song_row_id = history_song_id
        if song_row_id is None and (not incognito_mode or save_cache):
            try:
                if video_id:
                    song_row_id = upsert_song(
                        video_id,
                        song_title,
                        track_name=cache_track,
                        artist_name=cache_artist,
                        local_path=local_path,
                    )
                elif local_path:
                    song_row_id = upsert_local_song(
                        local_path,
                        song_title,
                        track_name=cache_track,
                        artist_name=cache_artist,
                    )
            except (OSError, sqlite3.Error) as error:
                logger.warning("Could not register song for lyrics %s: %s", query, error)

        cached = None
        if not skip_cache:
            try:
                cached = get_lyrics_cache(
                    cache_track,
                    cache_artist,
                    song_id=song_row_id,
                )
            except (OSError, RuntimeError, sqlite3.Error) as error:
                logger.warning("Lyrics cache lookup failed for %s: %s", query, error)
        if cached:
            cached_lines, cached_source = cached
            with self._lock:
                if generation == self._generation:
                    self._cache_song_id = song_row_id
            self._publish_lyrics(generation, cached_lines, cached_source)
            logger.info("Loaded %d cached lyric lines for %s.", len(cached_lines), query)
            return

        if search_track is not None:
            artist, track = search_artist, search_track
        else:
            artist, track = self._resolve_artist_and_track(query)
        if not track:
            logger.warning("Could not resolve a track for lyrics: %s", query)
            return

        if (
            history_song_id is None
            and (not incognito_mode or save_cache)
            and (local_path or video_id)
        ):
            try:
                if video_id:
                    song_row_id = upsert_song(
                        video_id,
                        song_title,
                        track_name=track,
                        artist_name=artist,
                        local_path=local_path,
                    )
                else:
                    song_row_id = upsert_local_song(
                        local_path,
                        song_title,
                        track_name=track,
                        artist_name=artist,
                    )
            except (OSError, sqlite3.Error) as error:
                logger.warning(
                    "Could not update song metadata for lyrics %s: %s", query, error
                )
        with self._lock:
            if generation == self._generation:
                self._cache_track_name = cache_track
                self._cache_artist_name = cache_artist
                self._cache_song_id = song_row_id

        best_lines = []
        best_source = None
        synced_lyrics = ""
        plain_lyrics = ""
        try:
            response = requests.get(
                LRCLIB_SEARCH_URL,
                params={"q": " ".join(part for part in (artist, track) if part)},
                timeout=5,
            )
            response.raise_for_status()
            results = response.json()
            if isinstance(results, list) and results and isinstance(results[0], dict):
                synced_lyrics = results[0].get("syncedLyrics") or ""
                plain_lyrics = results[0].get("plainLyrics") or ""
        except (requests.RequestException, ValueError) as error:
            logger.warning("LRCLIB lookup failed for %s: %s", query, error)

        lrclib_lyrics = plain_lyrics or "\n".join(
            text for _, text in parse_synced_lyrics(synced_lyrics)
        )
        lrclib_lines = align_lyrics("", synced_lyrics, plain_lyrics)
        if lrclib_lines:
            self._publish_lyrics(generation, lrclib_lines, "LRCLIB")
            best_lines = lrclib_lines
            best_source = "LRCLIB"

        ytmusic_lyrics = None
        if not lrclib_lyrics:
            ytmusic_lyrics = _fetch_ytmusic_lyrics(query, video_id)
            if ytmusic_lyrics:
                ytmusic_lines = align_lyrics("", "", ytmusic_lyrics)
                self._publish_lyrics(generation, ytmusic_lines, "YTMusic")
                best_lines = ytmusic_lines
                best_source = "YTMusic"

        transformed_lyrics = ""
        if max_step >= 1 and artist:
            try:
                response = requests.get(
                    LYRICS_API_URL,
                    params={
                        "artist": artist,
                        "song": track,
                        "translate": "true",
                        "romanize": "true",
                        "language": "en",
                    },
                    timeout=30,
                )
                response.raise_for_status()
                result = response.json()
                if isinstance(result, dict) and result.get("status") in (None, "success"):
                    lyrics = result.get("lyrics")
                    if isinstance(lyrics, str):
                        transformed_lyrics = lyrics
            except (requests.RequestException, ValueError) as error:
                logger.warning("Romanized/translated lyrics lookup failed for %s: %s", query, error)

        fallback_lyrics = plain_lyrics or ytmusic_lyrics or ""
        lyrica_lines = align_lyrics(transformed_lyrics, synced_lyrics, fallback_lyrics)
        if transformed_lyrics.strip():
            self._publish_lyrics(generation, lyrica_lines, "Lyrica")
            if lyrica_lines:
                best_lines = lyrica_lines
                best_source = "Lyrica"

        gemini_lyrics = None
        if max_step >= 2:
            source_lyrics = lrclib_lyrics or ytmusic_lyrics or ""
            gemini_source = (
                source_lyrics
                if is_non_english_script(source_lyrics)
                else transformed_lyrics
                if is_non_english_script(transformed_lyrics)
                else ""
            )
            gemini_lyrics = (
                romanize_lyrics(gemini_source, record_usage=not incognito_mode)
                if gemini_source
                else None
            )

        if gemini_lyrics:
            gemini_lines = align_lyrics(gemini_lyrics, synced_lyrics, plain_lyrics)
            self._publish_lyrics(generation, gemini_lines, "Gemini")
            if gemini_lines:
                best_lines = gemini_lines
                best_source = "Gemini"

        if best_lines and best_source and (not incognito_mode or save_cache):
            try:
                cached = save_lyrics_cache(
                    cache_track,
                    cache_artist,
                    best_lines,
                    best_source,
                    song_id=song_row_id,
                )
                if cached:
                    logger.info("Cached %d lyric lines for %s.", len(best_lines), query)
                else:
                    logger.warning("Lyrics were not cached for %s.", query)
            except (OSError, RuntimeError, sqlite3.Error) as error:
                logger.warning("Could not cache lyrics for %s: %s", query, error)

        with self._lock:
            if generation == self._generation:
                logger.info("Loaded %d lyric lines for %s.", len(self.current_lyrics), query)

    @staticmethod
    def _resolve_artist_and_track(query):
        artist = None
        track = None
        if settings.LASTFM_KEY:
            try:
                artist, track = resolve_track(query, settings.LASTFM_KEY)
            except (requests.RequestException, ValueError) as error:
                logger.warning("Last.fm track lookup failed for %s: %s", query, error)

        if track:
            return artist, track

        if " - " in query:
            fallback_artist, fallback_track = query.split(" - ", 1)
            return fallback_artist.strip(), fallback_track.strip()
        return None, query

    @property
    def offset_ms(self):
        """Return the online offset for compatibility with older callers."""
        with self._lock:
            return self.offsets_ms["online"]

    def get_lyrics_state(self, source="online"):
        """Return all display lines and the line active at the current playback time."""
        if source not in self.offsets_ms:
            raise ValueError("source must be online or local")
        with self._lock:
            lyrics = list(self.current_lyrics)
            start_time = self.song_start_time
            enabled = self.enabled
            offset_ms = self.offsets_ms[source]
            elapsed = (
                time.time() - start_time + offset_ms / 1000
                if start_time is not None
                else None
            )

            current_index = None
            if enabled and elapsed is not None:
                for index, (timestamp, _) in enumerate(lyrics):
                    if timestamp is not None and elapsed >= timestamp:
                        current_index = index

            current_lyric = lyrics[current_index][1] if current_index is not None else ""
            if current_lyric and current_lyric != self.last_sent_lyric:
                self.last_sent_lyric = current_lyric

            return {
                "lyrics": [
                    {"time": timestamp, "text": text}
                    for timestamp, text in lyrics
                ] if enabled else [],
                "current_lyric_index": current_index,
                "current_lyric": current_lyric,
                "lyrics_source": self.lyrics_source if enabled and lyrics else None,
                "lyrics_offset_ms": offset_ms,
                "lyrics_offset_online_ms": self.offsets_ms["online"],
                "lyrics_offset_local_ms": self.offsets_ms["local"],
                "lyrics_effort": self.lyrics_effort,
            }

    def get_current_line(self):
        """Return the lyric active at the current playback time."""
        return self.get_lyrics_state()["current_lyric"]

    def trigger_display(self, text):
        """Runs the display subprocess."""
        import os
        import subprocess
        import sys

        try:
            current_dir = os.path.dirname(os.path.abspath(__file__))
            script_path = os.path.abspath(os.path.join(current_dir, "..", "core", "display.py"))
            if os.path.exists(script_path):
                subprocess.Popen([sys.executable, script_path, str(text)])
        except OSError as error:
            logger.error("Hardware spawn error: %s", error)
