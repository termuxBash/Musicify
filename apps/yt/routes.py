"""#yt/rotes.py - Flask routes for Online Music integration
Music Routes - Stream audio via FFmpeg to Bose
"""
import datetime
import threading
import os
import re
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo
from flask import Blueprint, jsonify, redirect, request, render_template, url_for, current_app  # type: ignore
from services.yt_service import YTService
from core.history_db import normalize_video_id, is_blacklisted_rick_roll, record_rick_roll_timestamp, log_gemini_usage
from core import settings
from services.lastfm_service import resolve_track
from services import song_of_the_day_service
import logging
import random
import requests # type: ignore
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError
from google import genai  # type: ignore
from google.genai import types as genai_types  # type: ignore


logger = logging.getLogger(__name__)

# Allowlist pattern: only alphanumeric + underscores, must not be empty
_TABLE_NAME_RE = re.compile(r'^[A-Za-z0-9_]+$')
_YT_MUSIC_BROWSE_ID_RE = re.compile(r"^MPRE[A-Za-z0-9_-]+$")
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_BARE_PLAYLIST_ID_RE = re.compile(
    r"^(?:PL|UU|LL|FL|RD|OLAK|UL|WL|LM|PU|EC|MC|TL)[A-Za-z0-9_-]{8,}$"
)


def _youtube_ids_from_query(query):
    """Extract YouTube video and playlist IDs without relying on the URL host."""
    try:
        parsed = urlparse(query.strip())
    except ValueError:
        return "", ""
    params = parse_qs(parsed.query)
    video_id = (params.get("v") or [""])[0].strip()
    playlist_id = (params.get("list") or [""])[0].strip()

    if not video_id and _VIDEO_ID_RE.fullmatch(query.strip()):
        video_id = query.strip()
    if not playlist_id and _BARE_PLAYLIST_ID_RE.fullmatch(query.strip()):
        playlist_id = query.strip()

    return (
        video_id if _VIDEO_ID_RE.fullmatch(video_id) else "",
        playlist_id if _PLAYLIST_ID_RE.fullmatch(playlist_id) else "",
    )


def _format_duration(duration_ms):
    try:
        seconds = max(0, int(duration_ms) // 1000)
    except (TypeError, ValueError):
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


def _get_history_songs(*, artist_name=None, album_name=None):
    from core.history_db import _safe_table, create_table, get_active_table, get_connection, init_db

    init_db()
    table = _safe_table(get_active_table(), allow_create=True)
    create_table(table)
    conditions = []
    params = []
    if artist_name is not None:
        conditions.append("LOWER(TRIM(s.artist_name)) = LOWER(TRIM(?))")
        params.append(artist_name)
    if album_name is not None:
        conditions.append("LOWER(TRIM(s.album_name)) = LOWER(TRIM(?))")
        params.append(album_name)
    where_clause = " AND ".join(conditions) if conditions else "1 = 1"

    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT h.song_name, h.song_id, h.number_of_listens,
                   s.track_name, s.duration_ms
            FROM "{table}" AS h
            LEFT JOIN songs AS s ON s.id = h.song_pk
            WHERE {where_clause}
            ORDER BY h.number_of_listens DESC, h.id DESC
            """,
            params,
        ).fetchall()
    return [
        {
            "title": row["track_name"] or row["song_name"],
            "videoId": row["song_id"],
            "listens": row["number_of_listens"],
            "duration": _format_duration(row["duration_ms"]),
        }
        for row in rows
    ]


def _ytmusic_thumbnail(item):
    thumbnails = item.get("thumbnails") or []
    return thumbnails[-1].get("url", "") if thumbnails else ""


def _ytmusic_track(item):
    video_id = item.get("videoId")
    title = item.get("title")
    if not video_id or not title:
        return None
    duration = item.get("duration") or ""
    if not duration and item.get("duration_seconds") is not None:
        duration = _format_duration(item["duration_seconds"] * 1000)
    return {
        "title": title,
        "videoId": video_id,
        "thumbnail": f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
        "duration": duration,
        "artists": item.get("artists") or [],
        "album": item.get("album"),
    }


def _ytmusic_artist_sections(artist):
    sections = (
        ("Top Songs", "tracks", "songs"),
        ("Albums", "albums", "albums"),
        ("Singles & EPs", "albums", "singles"),
        ("Videos", "tracks", "videos"),
        ("Featured On", "playlists", "featured_on"),
        ("Related Artists", "artists", "related"),
    )
    result = []
    for title, section_type, key in sections:
        source = artist.get(key) or {}
        raw_items = source.get("results") or []
        items = []
        for item in raw_items:
            if section_type == "tracks":
                track = _ytmusic_track(item)
                if track:
                    items.append(track)
            elif section_type == "albums":
                album_title = item.get("title")
                if album_title:
                    items.append({
                        "title": album_title,
                        "browseId": item.get("browseId", ""),
                        "year": item.get("year", ""),
                        "thumbnail": _ytmusic_thumbnail(item),
                    })
            elif section_type == "playlists":
                playlist_title = item.get("title")
                if playlist_title:
                    items.append({
                        "title": playlist_title,
                        "browseId": item.get("browseId", ""),
                        "thumbnail": _ytmusic_thumbnail(item),
                    })
            else:
                artist_name = item.get("artist") or item.get("title")
                if artist_name:
                    items.append({
                        "title": artist_name,
                        "browseId": item.get("browseId", ""),
                        "thumbnail": _ytmusic_thumbnail(item),
                    })
        if items:
            result.append({"title": title, "type": section_type, "items": items})
    return result


def _find_ytmusic_result(client, query, filter_type, name_field, browse_id=None):
    if browse_id and _YT_MUSIC_BROWSE_ID_RE.fullmatch(browse_id):
        return {"browseId": browse_id}
    results = client.search(query, filter=filter_type, limit=20)
    if not results:
        return None
    return next(
        (
            item for item in results
            if (item.get(name_field) or "").casefold() == query.casefold()
        ),
        results[0],
    )


def _validate_table_name(name):
    """Return sanitised table name or raise ValueError if invalid.

    Called at route boundaries so malformed names are rejected with a
    400 response before they can reach any SQL-executing code.
    """
    from core.history_db import sanitize_table_name
    clean = sanitize_table_name(str(name).strip()) if name else ""
    if not clean or not _TABLE_NAME_RE.fullmatch(clean):
        raise ValueError(f"Invalid table name: {name!r}")
    return clean

# Blueprint setup
youtube_bp = Blueprint('youtube', __name__, template_folder='templates')


# ---------- PLAYBACK CONTROL ----------

def clean_track_name(track):
    junk_patterns = [
        "(official music video)", "(official video)", "(official audio)",
        "[official video]", "[lyrics]", "(lyrics)", "(official)",
        "music video", "official video", "video"
    ]

    t = track.lower()
    for p in junk_patterns:
        t = t.replace(p, "")

    return " ".join(t.split()).strip()


def get_lastfm_recommendations(query):
    """
    Fully unified recommender:
    - parses artist/track if possible
    - otherwise resolves via search
    - then fetches similar tracks
    """

    if not settings.LASTFM_KEY:
        logger.error("Missing LASTFM_KEY")
        return []

    # -------------------------
    # 1. Try direct parsing
    # -------------------------
    seed_artist, seed_track = resolve_track(query, settings.LASTFM_KEY)

    if seed_track:
        seed_track = clean_track_name(seed_track)

    # -------------------------
    # 2. If incomplete → resolve via API
    # -------------------------
    if not seed_artist or not seed_track:
        logger.info(f"Resolving track via search: {query}")
        seed_artist, seed_track = resolve_track(query, settings.LASTFM_KEY)

    if not seed_artist or not seed_track:
        logger.warning("Could not resolve track/artist.")
        return []

    logger.info(f"Seed resolved → Artist: {seed_artist} | Track: {seed_track}")

    # -------------------------
    # 3. Get similar tracks
    # -------------------------
    url = "https://ws.audioscrobbler.com/2.0/"

    params = {
        "method": "track.getsimilar",
        "artist": seed_artist,
        "track": seed_track,
        "api_key": settings.LASTFM_KEY,
        "format": "json",
        "limit": 100,
        "autocorrect": 1
    }

    try:
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()

        sim_tracks = data.get("similartracks", {}).get("track", [])

        if not sim_tracks:
            logger.warning("No similar tracks found.")
            return []

        same_artist = []
        diff_artist = []

        for t in sim_tracks:
            track_name = t.get("name", "").strip()
            artist_name = t.get("artist", {}).get("name", "").strip()

            if not track_name or not artist_name:
                continue

            if track_name.lower() == seed_track.lower():
                continue

            item = {
                "title": f"{artist_name} - {track_name}",
                "videoId": None
            }

            if artist_name.lower() == seed_artist.lower():
                same_artist.append(item)
            else:
                diff_artist.append(item)

        recommendations = []

        # 2 from same artist
        if same_artist:
            recommendations.extend(random.sample(same_artist, min(2, len(same_artist))))

        # 1 from different artist
        if diff_artist:
            recommendations.append(random.choice(diff_artist))

        # fallback fill
        pool = same_artist + diff_artist
        while len(recommendations) < 3 and pool:
            pick = random.choice(pool)
            if pick not in recommendations:
                recommendations.append(pick)

        return recommendations[:3]

    except Exception as e:
        logger.error(f"Recommendation failed: {e}")
        return []


def get_gemini_recommendations(user_prompt=""):
    """Return three YouTube song recommendations based on playback history."""
    if not settings.GEMINI_API_KEY:
        logger.error("Missing GEMINI_API_KEY")
        return []

    try:
        from core.history_db import get_history_text
        history = get_history_text().strip()
    except Exception as error:
        logger.error(f"Failed to read playback history: {error}")
        return []

    cleanup_pattern = re.compile(
        r"(?:^|[\s\[\(\-])(?:"
        + "|".join(re.escape(term) for term in sorted(settings.SONG_NAME_CLEANUP, key=len, reverse=True))
        + r")(?:$|[\s\]\)\-])",
        re.IGNORECASE,
    )

    history_entries = []
    for line_number, line in enumerate(history.splitlines()):
        parts = line.split(">")
        if len(parts) < 3:
            continue
        song_name, play_count = parts[0].strip(), parts[2].strip()
        timestamp = 0
        if len(parts) >= 4:
            ts_str = parts[3].strip()
            try:
                timestamp = int(ts_str)
            except ValueError:
                pass

        cleaned_name = cleanup_pattern.sub(" ", song_name)
        cleaned_name = re.sub(r"\s+", " ", cleaned_name).strip(" -")
        if cleaned_name and play_count.strip():
            history_entries.append((timestamp, line_number, f"{cleaned_name}>{play_count}"))

    history_entries.sort(key=lambda entry: (entry[0], entry[1]))
    cleaned_history_lines = [entry[2] for entry in history_entries]

    cleaned_history = "\n".join(cleaned_history_lines)
    prompt = f"""Recommend songs based on this playback history.
The history uses one entry per line in this exact compact format:
Song Name>PlayCount
Use the song names and play counts
as context, then find the best matching YouTube video IDs yourself.

Playback history:
{cleaned_history or "(no playback history yet)"}

{user_prompt.strip()}

Respond with up to 3 lines and no markdown, numbering, or explanation.
Each line must use this format and contain no other > characters:
SongName>YouTubeVideoId
YouTubeVideoId must be a valid YouTube video ID."""

    client = genai.Client(api_key=settings.GEMINI_API_KEY)

    def _call_gemini(use_search):
        config = genai_types.GenerateContentConfig(
            response_mime_type="text/plain",
        )
        tools = [genai_types.Tool(google_search=genai_types.GoogleSearch())] if use_search else None
        if tools:
            config.tools = tools
        return client.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=prompt,
            config=config,
        )

    try:
        try:
            response = _call_gemini(use_search=True)
        except genai.errors.ClientError as search_error:
            if "429" in str(search_error) or "RESOURCE_EXHAUSTED" in str(search_error):
                logger.warning("Gemini request with Google Search was rate limited; retrying without tools")
                response = _call_gemini(use_search=False)
            else:
                raise

        usage = response.usage_metadata
        if usage:
            log_gemini_usage(usage, source_code=0)
        response_text = response.text
        recommendations = []
        for line in response_text.splitlines():
            song_name, song_id = _parse_gemini_recommendation(line)
            if song_name and song_id:
                recommendations.append({
                    "song_name": song_name,
                    "song_id": song_id,
                })

    except Exception as error:
        logger.error(
            "Gemini recommendation request failed: %s",
            error,
        )
        return []


    if not isinstance(recommendations, list) or len(recommendations) != 3:
        logger.error("Gemini returned an invalid recommendation count")
        return []

    validated = []
    for recommendation in recommendations:
        if not isinstance(recommendation, dict):
            return []
        if set(recommendation) != {"song_name", "song_id"}:
            return []
        if not all(isinstance(recommendation[field], str) and recommendation[field].strip()
                   for field in ("song_name", "song_id")):
            return []
        validated.append({
            "song_name": recommendation["song_name"].strip(),
            "song_id": recommendation["song_id"].strip(),
        })

    return validated


def _parse_gemini_recommendation(line):
    """Parse a Gemini recommendation with either delimiter-separated or spaced IDs."""
    text = line.strip()
    if not text:
        return "", ""

    if ">" in text:
        song_name, separator, song_id = text.partition(">")
        if not separator or ">" in song_id:
            return "", ""
        song_name = song_name.strip()
        song_id = song_id.strip()
    else:
        match = re.search(r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", text)
        if not match:
            return "", ""
        song_name = text[:match.start()].rstrip(" -:")
        song_id = match.group(1)

    song_id = normalize_video_id(song_id)
    if not song_name or not song_id:
        return "", ""
    return song_name, song_id


def _queue_ai_recommendations(app, recommendations):
    try:
        with app.app_context():
            record_history = not app.incogni_mode

            for recommendation in recommendations:
                song_name = recommendation["song_name"]
                song_id = recommendation["song_id"]

                if is_blacklisted_rick_roll(song_id, song_name):
                    logger.warning(f"AI recommendation has blacklisted ID {song_id} for '{song_name}'")
                    record_rick_roll_timestamp()
                    picked = YTService.auto_pick_song(song_name)
                    if (
                        picked
                        and picked.get("videoId")
                        and not is_blacklisted_rick_roll(picked.get("videoId"), picked.get("title"))
                    ):
                        result = picked
                    else:
                        continue
                else:
                    result = {
                        "title": song_name,
                        "videoId": song_id,
                        "thumbnail": f"https://img.youtube.com/vi/{song_id}/hqdefault.jpg",
                    }

                try:
                    success = YTService.enqueue_youtube_result(
                        result,
                        record_history=record_history,
                    )
                except Exception as direct_error:
                    logger.warning(
                        f"AI recommendation ID failed for '{result['title']}', searching by title: {direct_error}"
                    )
                    result = YTService.auto_pick_song(result["title"])
                    if not result:
                        continue
                    try:
                        success = YTService.enqueue_youtube_result(
                            result,
                            record_history=record_history,
                        )
                    except Exception as fallback_error:
                        logger.error(
                            f"Failed to queue AI title fallback '{result['title']}': {fallback_error}"
                        )
                        continue

                if not success:
                    logger.warning(f"AI recommendation was not queued: {result['title']}")
    finally:
        app.player.resume_autoplay()


@youtube_bp.route("/ai_recommendations", methods=["POST"])
def ai_recommendations():
    data = request.get_json(silent=True) or {}
    user_prompt = (data.get("user_prompt") or "").strip()

    if not user_prompt:
        return jsonify({"error": "prompt required"}), 400

    current_app.player.suppress_autoplay()
    recommendations = get_gemini_recommendations(user_prompt)
    if not recommendations:
        current_app.player.resume_autoplay()
        return jsonify({"error": "AI recommendations unavailable"}), 502

    if current_app.playback.owner is None:
        current_app.playback.acquire("youtube")
    if current_app.playback.owner != "youtube":
        current_app.player.resume_autoplay()
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner,
        }), 403

    app = current_app._get_current_object()
    try:
        threading.Thread(
            target=_queue_ai_recommendations,
            args=(app, recommendations),
            daemon=True,
        ).start()
    except Exception:
        current_app.player.resume_autoplay()
        logger.exception("Failed to start AI recommendation queue worker")
        return jsonify({"error": "AI recommendations unavailable"}), 502

    return jsonify({
        "status": "queueing",
        "count": len(recommendations),
    })
# ---------------- ROUTES ----------------


@youtube_bp.route('/')
def index():
    return render_template(
        'yt.html',
        api_prefix=url_for("youtube.index").rstrip("/"),
        initial_query=request.args.get("query", ""),
        song_of_day_date=datetime.datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),
    )


@youtube_bp.route("/song_of_the_day")
def song_of_the_day():
    requested_month_day = request.args.get("month_day")
    target_date = None
    if requested_month_day is not None:
        if not re.fullmatch(r"\d{2}-\d{2}", requested_month_day):
            return jsonify({"error": "Choose a valid month and day."}), 400
        try:
            target_date = datetime.date.fromisoformat(f"2000-{requested_month_day}")
        except ValueError:
            return jsonify({"error": "Choose a valid month and day."}), 400

    try:
        return jsonify(song_of_the_day_service.get_song_of_the_day(target_date))
    except requests.RequestException:
        logger.exception("Could not fetch Song of the Day from Wikidata")
        return jsonify({"error": "Song of the Day is temporarily unavailable."}), 502
    except YTMusicError:
        logger.exception("Could not resolve Song of the Day recommendations on YouTube Music")
        return jsonify({"error": "Song of the Day is temporarily unavailable."}), 502


@youtube_bp.route("/library")
def library():
    from core.history_db import get_active_table, get_connection, init_db, create_table, _safe_table

    init_db()
    table = _safe_table(get_active_table())
    create_table(table)

    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT h.song_name, h.song_id, h.number_of_listens,
                   s.track_name, s.artist_name, s.album_name, s.duration_ms
            FROM "{table}" AS h
            LEFT JOIN songs AS s ON s.id = h.song_pk
            ORDER BY h.number_of_listens DESC, h.id DESC
            """
        ).fetchall()
        album_rows = conn.execute(
            """
            SELECT album_name
            FROM songs
            WHERE album_name IS NOT NULL AND TRIM(album_name) <> ''
            """
        ).fetchall()

    artist_groups = {}
    album_groups = {}
    for row in rows:
        song = {
            "title": row["track_name"] or row["song_name"],
            "videoId": row["song_id"],
            "listens": row["number_of_listens"],
            "duration": _format_duration(row["duration_ms"]),
        }
        artist = (row["artist_name"] or "").strip()
        album = (row["album_name"] or "").strip()
        if artist:
            artist_groups.setdefault(artist, []).append(song)
        if album:
            album_groups.setdefault(album, []).append(song)

    album_song_counts = {}
    for row in album_rows:
        key = row["album_name"].strip().casefold()
        album_song_counts[key] = album_song_counts.get(key, 0) + 1

    return jsonify({
        "artists": [
            {"name": name, "song_count": len(songs), "songs": songs}
            for name, songs in artist_groups.items()
        ],
        "albums": [
            {
                "name": name,
                "song_count": album_song_counts.get(name.casefold(), len(songs)),
                "songs": songs,
            }
            for name, songs in album_groups.items()
        ],
    })


@youtube_bp.route("/artist_metadata")
def artist_metadata():
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "Artist name is required"}), 400

    try:
        response = requests.get(
            "https://api.deezer.com/search/artist",
            params={"q": name, "limit": 1},
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        logger.warning("Could not fetch Deezer artist metadata for %s: %s", name, error)
        return jsonify({"error": "Deezer artist details unavailable"}), 502

    artists = payload.get("data") if isinstance(payload, dict) else None
    artist = artists[0] if isinstance(artists, list) and artists else None
    if not artist:
        return jsonify({"error": "No matching Deezer artist found"}), 404

    return jsonify({
        "picture_medium": artist.get("picture_medium"),
        "nb_fans": artist.get("nb_fans", artist.get("nb_fan")),
        "total": payload.get("total"),
    })


@youtube_bp.route("/artist/<path:name>")
def artist_detail(name):
    query = name.strip()
    if not query:
        return "Artist name is required.", 400

    try:
        client = YTMusic()
        match = _find_ytmusic_result(client, query, "artists", "artist")
        if not match or not match.get("browseId"):
            return render_template(
                "yt_detail.html",
                page_title=query,
                api_prefix=url_for("youtube.index").rstrip("/"),
                detail_error=f"No YT Music artist found for {query}.",
            ), 404
        artist = client.get_artist(match["browseId"])
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("Could not load YT Music artist %s: %s", query, error)
        return render_template(
            "yt_detail.html",
            page_title=query,
            api_prefix=url_for("youtube.index").rstrip("/"),
            detail_error="Could not load this artist from YT Music.",
        ), 502

    artist_name = artist.get("name") or query
    history_songs = _get_history_songs(artist_name=artist_name)
    return render_template(
        "yt_detail.html",
        page_title=artist_name,
        api_prefix=url_for("youtube.index").rstrip("/"),
        detail_type="artist",
        detail={
            "name": artist_name,
            "thumbnail": _ytmusic_thumbnail(artist),
            "subtitle": artist.get("subscribers") or "Subscribers unavailable",
            "count": f"{len(history_songs)} songs in history",
        },
        history_songs=history_songs,
        catalog_sections=_ytmusic_artist_sections(artist),
    )


@youtube_bp.route("/album/<path:name>")
def album_detail(name):
    query = name.strip()
    if not query:
        return "Album name is required.", 400

    browse_id = request.args.get("browseId", "").strip()
    playlist_id = request.args.get("playlistId", "").strip()
    collection_browse_id = ""
    if playlist_id and not _PLAYLIST_ID_RE.fullmatch(playlist_id):
        return "Invalid YouTube playlist ID.", 400

    try:
        client = YTMusic()
        if playlist_id:
            album = client.get_playlist(playlist_id, limit=None)
        else:
            match = _find_ytmusic_result(
                client,
                query,
                "albums",
                "title",
                browse_id=browse_id,
            )
            if not match or not match.get("browseId"):
                return render_template(
                    "yt_detail.html",
                    page_title=query,
                    api_prefix=url_for("youtube.index").rstrip("/"),
                    detail_error=f"No YT Music album found for {query}.",
                ), 404
            collection_browse_id = match["browseId"]
            album = client.get_album(match["browseId"])
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("Could not load YT Music collection %s: %s", query, error)
        return render_template(
            "yt_detail.html",
            page_title=query,
            api_prefix=url_for("youtube.index").rstrip("/"),
            detail_error="Could not load this playlist or album from YT Music.",
        ), 502

    album_title = album.get("title") or query
    tracks = []
    for item in album.get("tracks") or []:
        track = _ytmusic_track(item)
        if track:
            tracks.append(track)
    artists = album.get("artists") or []
    author = album.get("author") or {}
    subtitle = (
        " · ".join(value for value in ("Playlist", author.get("name", "")) if value)
        if playlist_id else
        " • ".join(
            value for value in (album.get("year", ""), album.get("type", "")) if value
        )
    )
    return render_template(
        "yt_detail.html",
        page_title=album_title,
        api_prefix=url_for("youtube.index").rstrip("/"),
        detail_type="album",
        detail={
            "name": album_title,
            "thumbnail": _ytmusic_thumbnail(album),
            "subtitle": subtitle,
            "count": f"{album.get('trackCount', len(tracks))} tracks",
        },
        album_tracks=tracks,
        album_artists=artists if not playlist_id else [],
        collection_browse_id=collection_browse_id,
        collection_playlist_id=playlist_id,
    )


# ---------------- HISTORY ROUTES ----------------

@youtube_bp.route('/hist')
def history_manager():
    from core.history_db import get_all_tables, get_active_table, get_history_rows, create_table
    tables = get_all_tables()
    active_table = get_active_table()
    requested_table = request.args.get("table", "").strip()
    if requested_table:
        try:
            current_table = _validate_table_name(requested_table)
        except ValueError:
            return jsonify({"error": "Invalid table name"}), 400
    else:
        current_table = active_table

    if current_table not in tables:
        create_table(current_table)
        tables = get_all_tables()

    rows = get_history_rows(current_table)
    return render_template(
        'hist.html',
        database_filename=settings.DB_FILENAME,
        tables=tables,
        current_table=current_table,
        active_table=active_table,
        rows=rows,
        api_prefix=url_for("youtube.index").rstrip("/")
    )


@youtube_bp.route('/hist/api/update', methods=['POST'])
def hist_update_record():
    from core.history_db import update_entry
    data = request.get_json(silent=True) or {}
    row_id = data.get("id")
    song_name = data.get("song_name", "").strip()
    song_id = data.get("song_id", "").strip()
    number_of_listens = data.get("number_of_listens", 1)
    datetime_str = data.get("datetime_str")

    if not data.get("table") or not row_id or not song_name or not song_id:
        return jsonify({"error": "Missing required fields"}), 400
    song_id = normalize_video_id(song_id)
    if not song_id:
        return jsonify({"error": "Song ID must be an 11-character YouTube video ID"}), 400

    try:
        table = _validate_table_name(data.get("table"))
    except ValueError:
        return jsonify({"error": "Invalid table name"}), 400

    success = update_entry(
        table_name=table,
        row_id=row_id,
        song_name=song_name,
        song_id=song_id,
        number_of_listens=number_of_listens,
        datetime_str=datetime_str
    )
    if success:
        return jsonify({"status": "success"})
    return jsonify({"error": "Record not found or update failed"}), 404


@youtube_bp.route('/hist/api/delete', methods=['POST'])
def hist_delete_record():
    from core.history_db import delete_entry
    data = request.get_json(silent=True) or {}
    row_id = data.get("id")

    if not data.get("table") or not row_id:
        return jsonify({"error": "Table and row ID required"}), 400

    try:
        table = _validate_table_name(data.get("table"))
    except ValueError:
        return jsonify({"error": "Invalid table name"}), 400

    success = delete_entry(table, row_id)
    if success:
        return jsonify({"status": "success"})
    return jsonify({"error": "Delete failed"}), 404


@youtube_bp.route('/hist/api/add', methods=['POST'])
def hist_add_record():
    from core.history_db import add_entry
    data = request.get_json(silent=True) or {}
    song_name = data.get("song_name", "").strip()
    song_id = data.get("song_id", "").strip()
    number_of_listens = data.get("number_of_listens", 1)
    datetime_str = data.get("datetime_str")

    if not data.get("table") or not song_name or not song_id:
        return jsonify({"error": "Table, song name, and song ID required"}), 400
    song_id = normalize_video_id(song_id)
    if not song_id:
        return jsonify({"error": "Song ID must be an 11-character YouTube video ID"}), 400

    try:
        table = _validate_table_name(data.get("table"))
    except ValueError:
        return jsonify({"error": "Invalid table name"}), 400

    new_id = add_entry(
        table_name=table,
        song_name=song_name,
        song_id=song_id,
        number_of_listens=number_of_listens,
        datetime_str=datetime_str
    )
    return jsonify({"status": "success", "id": new_id})


@youtube_bp.route('/hist/api/set_active', methods=['POST'])
def hist_set_active():
    from core.history_db import set_active_table
    data = request.get_json(silent=True) or {}
    if not data.get("table_name", "").strip():
        return jsonify({"error": "Table name required"}), 400

    try:
        table_name = _validate_table_name(data.get("table_name"))
    except ValueError:
        return jsonify({"error": "Invalid table name"}), 400

    active = set_active_table(table_name)
    return jsonify({"status": "success", "active_table": active})


@youtube_bp.route('/hist/api/create_table', methods=['POST'])
def hist_create_table():
    from core.history_db import create_table
    data = request.get_json(silent=True) or {}
    if not data.get("table_name", "").strip():
        return jsonify({"error": "Table name required"}), 400

    try:
        table_name = _validate_table_name(data.get("table_name"))
    except ValueError:
        return jsonify({"error": "Invalid table name — use only letters, digits and underscores"}), 400

    clean = create_table(table_name)
    return jsonify({"status": "success", "table": clean})


@youtube_bp.route('/hist/api/delete_table', methods=['POST'])
def hist_delete_table():
    from core.history_db import delete_table
    data = request.get_json(silent=True) or {}
    raw = data.get("table_name", "").strip()
    if not raw or raw == "history":
        return jsonify({"error": "Cannot delete default history table"}), 400

    try:
        table_name = _validate_table_name(raw)
    except ValueError:
        return jsonify({"error": "Invalid table name"}), 400

    success = delete_table(table_name)
    if success:
        return jsonify({"status": "success"})
    return jsonify({"error": "Delete table failed"}), 400


@youtube_bp.route("/<filename>")
def switch_history_table(filename):
    filename = filename.strip()
    if not filename or os.path.basename(filename) != filename:
        return jsonify({"error": "file must be a filename"}), 400

    try:
        validated = _validate_table_name(filename)
    except ValueError:
        return jsonify({"error": "Invalid filename — use only letters, digits and underscores"}), 400

    from core.history_db import set_active_table, create_table
    table = set_active_table(validated)
    create_table(table)
    return redirect(url_for("youtube.index").rstrip("/"))


@youtube_bp.route("/search", methods=["POST"])
def search():
    query = request.form.get("query")
    if not query:
        return jsonify([])

    # Fetch data using our new robust key rotation function
    res, status_code = YTService.get_youtube_search_results(query, max_results=12)

    if status_code != 200:
        return jsonify(res if res else {"error": "Lookup failed"}), status_code

    items = res.get("items", [])
    if not items:
        video_id, playlist_id = _youtube_ids_from_query(query)
        if video_id or playlist_id:
            try:
                return jsonify(
                    YTService.get_youtube_id_metadata(video_id, playlist_id)
                )
            except Exception as error:
                logger.warning("Could not fetch direct YouTube result metadata: %s", error)
                return jsonify({
                    "error": "Could not load YouTube video or playlist details."
                }), 502
        return jsonify([])

    results = []
    for item in items:
        if item.get("kind"):
            result = {
                "kind": item["kind"],
                "title": item.get("title") or item["snippet"]["title"],
                "thumbnail": item.get("thumbnail") or item["snippet"]["thumbnails"]["high"]["url"],
                "resultType": item.get("resultType"),
                "category": item.get("category"),
            }
            for field in (
                "videoId", "channel", "artists", "album", "duration",
                "views", "browseId", "playlistId", "year",
            ):
                if item.get(field) is not None:
                    result[field] = item[field]
            if result["kind"] == "video":
                result["channel"] = item["snippet"].get("channelTitle", "")
            results.append(result)
            continue

        results.append({
            "kind": "video",
            "title": item["snippet"]["title"],
            "thumbnail": item["snippet"]["thumbnails"]["high"]["url"],
            "videoId": item["id"]["videoId"],
            "channel": item["snippet"]["channelTitle"],
            "artists": item.get("artists") or [],
            "album": item.get("album"),
            "year": item.get("year"),
            "duration": item.get("duration"),
            "resultType": item.get("resultType"),
            "views": item.get("views"),
            "category": item.get("category", "Videos"),
        })

    return jsonify(results)


@youtube_bp.route("/search/more", methods=["POST"])
def search_more():
    data = request.get_json(silent=True) or request.form
    query = data.get("query")
    page_token = data.get("pageToken") or ""
    if not isinstance(query, str) or not isinstance(page_token, str):
        return jsonify({"error": "query and pageToken must be strings"}), 400
    query = query.strip()
    page_token = page_token.strip()
    if not query:
        return jsonify({"error": "query required"}), 400

    response_data, status_code = YTService.get_youtube_data_api_search_results(
        query,
        max_results=12,
        page_token=page_token or None,
    )
    if status_code != 200:
        return jsonify(response_data or {"error": "Lookup failed"}), status_code

    results = []
    for item in response_data.get("items", []):
        video_id = (item.get("id") or {}).get("videoId")
        snippet = item.get("snippet") or {}
        title = snippet.get("title")
        if not video_id or not title:
            continue

        thumbnails = snippet.get("thumbnails") or {}
        thumbnail = next(
            (
                thumbnails.get(size, {}).get("url")
                for size in ("high", "medium", "default")
                if thumbnails.get(size, {}).get("url")
            ),
            f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
        )
        results.append({
            "kind": "video",
            "title": title,
            "thumbnail": thumbnail,
            "videoId": video_id,
            "channel": snippet.get("channelTitle", ""),
            "resultType": "video",
            "category": "Videos",
        })

    return jsonify({
        "results": results,
        "nextPageToken": response_data.get("nextPageToken"),
    })


@youtube_bp.route("/auto_pick", methods=["POST"])
def auto_pick():
    query = request.form.get("query")
    if not query:
        return jsonify({"error": "query required"}), 400

    if current_app.playback.owner is None:
        current_app.playback.acquire("youtube")

    result = YTService.auto_pick_song(query)
    if not result:
        return jsonify({"error": "No suitable song found"}), 404

    success = YTService.enqueue_youtube_result(
        result,
        record_history=not current_app.incogni_mode,
    )
    if not success:
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    return jsonify({
        "status": "queued",
        "song": result
    })

@youtube_bp.route("/acquire", methods=["POST"])
def acquire():

    data = request.get_json(silent=True) or {}

    force = data.get("force", False)

    granted = current_app.playback.acquire(
        "youtube",
        force=force
    )

    return jsonify({
        "granted": granted,
        "owner": current_app.playback.owner
    })

# ---------- QUEUE ----------

def _enqueue_song(add_to_history, play_next=False):

    if current_app.playback.owner is None:
        current_app.playback.acquire("youtube")
    if current_app.playback.owner != "youtube":
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    song = request.get_json()

    try:
        success = YTService.enqueue_youtube_result(
            song,
            record_history=add_to_history,
            play_next=play_next,
        )
    except Exception as error:
        logger.warning("YouTube video could not be resolved during queueing: %s", error)
        return jsonify({
            "error": "YouTube video is unavailable or could not be resolved"
        }), 422

    if not success:
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    return jsonify({
        "status": "queued"
    })


def _enqueue_playlist(add_to_history):
    if current_app.playback.owner is None:
        current_app.playback.acquire("youtube")
    if current_app.playback.owner != "youtube":
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid YouTube playlist request"}), 400
    playlist_id = data.get("playlistId", "")
    if not isinstance(playlist_id, str) or not _PLAYLIST_ID_RE.fullmatch(playlist_id):
        return jsonify({"error": "Invalid YouTube playlist ID"}), 400

    try:
        success = YTService.enqueue_youtube_playlist(
            playlist_id,
            record_history=add_to_history,
        )
    except Exception as error:
        logger.warning("YouTube playlist could not be resolved during queueing: %s", error)
        return jsonify({
            "error": f"Could not load YouTube playlist: {str(error)[:250]}"
        }), 422

    if not success:
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    return jsonify({"status": "queued"})


def _enqueue_collection(add_to_history):
    if current_app.playback.owner is None:
        current_app.playback.acquire("youtube")
    if current_app.playback.owner != "youtube":
        return jsonify({
            "error": "youtube blueprint does not own player",
            "owner": current_app.playback.owner
        }), 403

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid YouTube collection request"}), 400

    playlist_id = data.get("playlistId", "")
    browse_id = data.get("browseId", "")
    if playlist_id:
        if not isinstance(playlist_id, str) or not _PLAYLIST_ID_RE.fullmatch(playlist_id):
            return jsonify({"error": "Invalid YouTube playlist ID"}), 400
    elif not isinstance(browse_id, str) or not _YT_MUSIC_BROWSE_ID_RE.fullmatch(browse_id):
        return jsonify({"error": "Invalid YT Music album ID"}), 400

    try:
        client = YTMusic()
        collection = (
            client.get_playlist(playlist_id, limit=None)
            if playlist_id
            else client.get_album(browse_id)
        )
        songs = []
        for item in collection.get("tracks") or []:
            track = _ytmusic_track(item)
            if not track:
                continue
            video_id = track["videoId"]
            songs.append({
                "title": track["title"],
                "thumbnail": track["thumbnail"],
                "url": None,
                "source_url": f"https://www.youtube.com/watch?v={video_id}",
                "videoId": video_id,
                "record_history": add_to_history,
            })
        if not songs:
            return jsonify({"error": "This collection contains no playable tracks"}), 422
        if not current_app.playback.enqueue_many("youtube", songs):
            return jsonify({
                "error": "youtube blueprint does not own player",
                "owner": current_app.playback.owner
            }), 403
    except (YTMusicError, requests.RequestException) as error:
        logger.warning("Could not load YT Music collection for queueing: %s", error)
        return jsonify({"error": "Could not load this playlist or album from YT Music"}), 422

    return jsonify({"status": "queued", "count": len(songs)})


@youtube_bp.route("/enqueue", methods=["POST"])
def enqueue():
    return _enqueue_song(add_to_history=True)


@youtube_bp.route("/enqueue_incognito", methods=["POST"])
def enqueue_without_history():
    return _enqueue_song(add_to_history=False)

@youtube_bp.route("/enqueue_next", methods=["POST"])
def enqueue_next():
    return _enqueue_song(add_to_history=True, play_next=True)

@youtube_bp.route("/enqueue_next_incognito", methods=["POST"])
def enqueue_next_without_history():
    return _enqueue_song(add_to_history=False, play_next=True)

@youtube_bp.route("/enqueue_playlist", methods=["POST"])
def enqueue_playlist():
    return _enqueue_playlist(add_to_history=True)


@youtube_bp.route("/enqueue_playlist_incognito", methods=["POST"])
def enqueue_playlist_without_history():
    return _enqueue_playlist(add_to_history=False)


@youtube_bp.route("/enqueue_collection", methods=["POST"])
def enqueue_collection():
    return _enqueue_collection(add_to_history=True)


@youtube_bp.route("/enqueue_collection_incognito", methods=["POST"])
def enqueue_collection_without_history():
    return _enqueue_collection(add_to_history=False)
