""" core.stats.py - Flask routes for system stats and player status
This module defines the Flask routes that provide real-time system statistics and player status information to the front.
It has endpoints for retrieving CPU usage, current volume, queue status, now playing details, autoplay and lyrics settings, as well as toggling autoplay and lyrics display.
It also includes routes for managing playlists and removing songs from the queue."""
import hashlib
import json
import logging
import os
import random
import re
import signal
import sqlite3
import socket
import subprocess
import threading
from time import sleep
from urllib.parse import urlparse

from flask import Blueprint, current_app, jsonify, request, url_for
import psutil

from core import settings
from core.bose_routes import ctrl, get_status, power_off_bose
from core.history_db import (
    delete_lyrics_cache_for_video,
    get_history_song_link,
    get_lyrics_cache,
    is_blacklisted_rick_roll,
    normalize_video_id,
    record_rick_roll_timestamp,
    sanitize_table_name,
)
from services.yt_service import YTService

logger = logging.getLogger(__name__)
stats_bp = Blueprint("stats", __name__)

def _safe_path(base_dir, relative_path):
    base_path = os.path.realpath(base_dir)
    candidate_path = os.path.realpath(os.path.join(base_path, relative_path))

    try:
        is_within_base = os.path.commonpath([base_path, candidate_path]) == base_path
    except ValueError:
        is_within_base = False

    if not is_within_base:
        raise ValueError("path escapes its base directory")

    return candidate_path

def _validated_playlist_name(playlist):
    if not isinstance(playlist, str):
        raise ValueError("invalid playlist name")
    name = playlist.strip()
    if not name:
        raise ValueError("invalid playlist name")
    if not re.fullmatch(r"[A-Za-z0-9 _-]+", name):
        raise ValueError("invalid playlist name")
    return name


def _public_song_info(song, include_radio_url=False, include_video_url=False):
    if not isinstance(song, dict):
        return None

    fields = (
        "title",
        "thumbnail",
        "videoId",
        "_precache_status",
        "artists",
        "artist",
        "artist_name",
        "track_name",
    )
    public = {
        field: song[field]
        for field in fields
        if field in song
    }

    for field in (
        "station",
        "name",
        "song",
        "artist",
        "favicon",
        "genre",
        "bitrate",
        "stream_title",
        "metadata_available",
    ):
        if field in song:
            public[field] = song[field]

    if include_radio_url and isinstance(song.get("url"), str):
        public["url"] = song["url"]
    if include_video_url and isinstance(song.get("video_url"), str):
        public["video_url"] = song["video_url"]

    return public


def _stats_payload_hash(payload):
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).digest()[:16].hex()


@stats_bp.route("/stats")
def stats():
    bose = get_status().get_json() if get_status else None
    volume = bose.get("volume", 0) if bose else 0
        
    player_status = current_app.player.status()
    playback_owner = current_app.playback.owner
    radio_is_active = playback_owner == "radio"
    local_is_active = playback_owner == "local"
    is_playing = (
        getattr(current_app, "radio_is_playing", False)
        if radio_is_active
        else player_status.get("playing", False)
    )
    
    current_song = player_status.get("current_song")
    if radio_is_active:
        current_song = getattr(current_app, "radio_now_playing", None)
    current_title = current_song.get("title") if current_song else None
    lyrics_title = current_title if not radio_is_active else None
    local_lyrics = local_is_active or bool(
        current_song and current_song.get("_local_override")
    )
    lyrics_local_path = None
    if local_lyrics and current_song:
        lyrics_local_path = current_song.get("local_path") or current_song.get("url")
    lyrics_video_id = current_song.get("videoId") if current_song else None
    
    # Reference the service tied directly to current_app context
    lyrics_svc = current_app.lyrics_service

    # Check if a new track started playing
    lyrics_context = (
        playback_owner,
        lyrics_title,
        lyrics_local_path,
        lyrics_video_id,
    )
    if getattr(current_app, "last_known_lyrics_context", None) != lyrics_context:
        current_app.last_known_lyrics_context = lyrics_context
        current_app.last_known_title = lyrics_title
        lyrics_svc.reset(
            lyrics_title,
            max_effort="LRCLIB" if local_lyrics else None,
            local_path=lyrics_local_path,
            video_id=lyrics_video_id,
            incognito_mode=current_app.incogni_mode,
        )
    # If paused, shift back the clock baseline so lyrics don't keep running ahead
    if not is_playing and lyrics_svc.song_start_time is not None:
        lyrics_svc.shift_timeline(2)  # Match front-end poll loop interval

    lyrics_source = "local" if local_lyrics else "online"
    lyrics_state = lyrics_svc.get_lyrics_state(lyrics_source)
    show_lyrics = lyrics_svc.enabled and not radio_is_active
    if radio_is_active:
        lyrics_state.update({
            "lyrics": [],
            "current_lyric_index": None,
            "current_lyric": "",
            "lyrics_source": None,
        })

    stable_state = {
        "volume": volume,
        "owner": playback_owner,
        "is_radio": radio_is_active,
        "radio_playback_error": getattr(current_app, "radio_playback_error", None),
        "bose_is_on": bose.get("is_on", False) if bose else False,
        "bose_power_state": bose.get("power_state", "disconnected") if bose else "disconnected",
        "queue": [
            public_song
            for song in player_status.get("queue", [])
            if (public_song := _public_song_info(song)) is not None
        ],
        "now_playing": _public_song_info(
            current_song,
            include_radio_url=radio_is_active,
            include_video_url=True,
        ),
        "is_playing": is_playing,
        "autoplay_enabled": player_status.get("autoplay_enabled", False),
        "incogni_mode": current_app.incogni_mode,
        "show_lyrics": show_lyrics,
    }
    stable_state.update({
        key: lyrics_state[key]
        for key in (
            "lyrics_source",
            "lyrics_offset_ms",
            "lyrics_offset_online_ms",
            "lyrics_offset_local_ms",
            "lyrics_effort",
        )
        if key in lyrics_state
    })
    stats_payload_hash = _stats_payload_hash({
        "state": stable_state,
        "lyrics_context": {
            "title": lyrics_title,
            "local_path": lyrics_local_path,
            "video_id": lyrics_video_id,
        },
        "lyrics": lyrics_state.get("lyrics", []),
    })

    response_data = {
        "cpu": int(round(psutil.cpu_percent(interval=0.1))),
        "playback_elapsed": player_status.get("playback_elapsed"),
        "current_duration": player_status.get("current_duration"),
        "playback_remaining": player_status.get("playback_remaining"),
        "stats_hash": stats_payload_hash,
        **{
            key: value
            for key, value in lyrics_state.items()
            if key not in stable_state and key != "lyrics"
        },
    }
    if request.args.get("statshash") != stats_payload_hash:
        response_data.update(stable_state)
        response_data["lyrics"] = lyrics_state.get("lyrics", [])

    return jsonify(response_data)
@stats_bp.route("/toggle_lyrics", methods=["POST"])
def toggle_lyrics():
    lyrics_svc = current_app.lyrics_service
    lyrics_svc.enabled = not lyrics_svc.enabled
    if lyrics_svc.enabled:
        current_song = current_app.player.status().get("current_song")
        current_title = current_song.get("title") if current_song else None
        current_app.last_known_title = current_title
        owner = current_app.playback.owner
        local_lyrics = owner == "local" or bool(
            current_song and current_song.get("_local_override")
        )
        local_path = (
            (current_song.get("local_path") or current_song.get("url"))
            if local_lyrics and current_song
            else None
        )
        lyrics_svc.reset(
            current_title,
            max_effort="LRCLIB" if local_lyrics else None,
            local_path=local_path,
            video_id=current_song.get("videoId") if current_song else None,
            incognito_mode=current_app.incogni_mode,
        )
    return jsonify({
        "status": "success",
        "show_lyrics": lyrics_svc.enabled and current_app.playback.owner != "radio"
    })


@stats_bp.route("/lyrics/delete", methods=["POST"])
def delete_lyrics():
    try:
        deleted = current_app.lyrics_service.delete_current_lyrics()
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        logger.exception("Could not delete the current lyrics.")
        return jsonify({"status": "error", "message": "Could not delete lyrics."}), 500
    return jsonify({
        "status": "success",
        "message": "Lyrics deleted." if deleted else "Lyrics cleared.",
    })


@stats_bp.route("/lyrics/cache/delete", methods=["POST"])
def delete_history_lyrics():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Song name and video ID are required."}), 400
    song_name = data.get("song_name")
    video_id = normalize_video_id(data.get("video_id"))
    if not isinstance(song_name, str) or not song_name.strip() or not video_id:
        return jsonify({"status": "error", "message": "Song name and valid video ID are required."}), 400

    try:
        deleted = delete_lyrics_cache_for_video(song_name.strip(), video_id)
    except (OSError, RuntimeError, sqlite3.Error):
        logger.exception("Could not delete history lyrics for %s.", video_id)
        return jsonify({"status": "error", "message": "Could not delete cached lyrics."}), 500
    return jsonify({
        "status": "success",
        "message": "Cached lyrics deleted." if deleted else "No cached lyrics found.",
    })


@stats_bp.route("/lyrics/cache/get", methods=["POST"])
def get_history_lyrics():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Song name and video ID are required."}), 400
    song_name = data.get("song_name")
    video_id = normalize_video_id(data.get("video_id"))
    if not isinstance(song_name, str) or not song_name.strip() or not video_id:
        return jsonify({"status": "error", "message": "Song name and valid video ID are required."}), 400

    try:
        history_table = data.get("history_table")
        if history_table:
            history_table = sanitize_table_name(history_table)
        history_record_id = data.get("history_record_id")
        history_song = (
            get_history_song_link(history_table, history_record_id)
            if history_table and history_record_id is not None
            else None
        )
        cached = get_lyrics_cache(
            song_name.strip(),
            song_id=history_song["song_pk"] if history_song else None,
            video_id=video_id,
        )
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        logger.exception("Could not read history lyrics for %s.", video_id)
        return jsonify({"status": "error", "message": "Could not load cached lyrics."}), 500

    if cached is None:
        return jsonify({"status": "success", "lyrics": [], "source": None})
    lyric_lines, source = cached
    return jsonify({
        "status": "success",
        "lyrics": [{"time": timestamp, "text": text} for timestamp, text in lyric_lines],
        "source": source,
    })


@stats_bp.route("/lyrics/search", methods=["POST"])
def search_lyrics():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Track and artist are required."}), 400

    track_name = data.get("track_name")
    artist_name = data.get("artist_name")
    if not isinstance(track_name, str) or not isinstance(artist_name, str):
        return jsonify({"status": "error", "message": "Track and artist are required."}), 400
    track_name = track_name.strip()
    artist_name = artist_name.strip()
    if not track_name or not artist_name or len(track_name) > 200 or len(artist_name) > 200:
        return jsonify({
            "status": "error",
            "message": "Enter a track and artist (up to 200 characters each).",
        }), 400

    history_search = data.get("history_search") is True
    lyrics_service = current_app.lyrics_service
    if not lyrics_service.enabled and not history_search:
        return jsonify({"status": "error", "message": "Enable lyrics before searching."}), 409
    search_options = {
        "incognito_mode": current_app.incogni_mode,
        "save_cache": True,
    }
    if history_search:
        history_table = data.get("history_table")
        history_record_id = data.get("history_record_id")
        if not isinstance(history_table, str) or history_record_id is None:
            return jsonify({
                "status": "error",
                "message": "A history record is required to save lyrics.",
            }), 400
        try:
            history_song = get_history_song_link(history_table, history_record_id)
        except ValueError:
            history_song = None
        if not history_song:
            return jsonify({
                "status": "error",
                "message": "Could not find the selected history record.",
            }), 404
        search_options["force"] = True
        search_options["history_song_id"] = history_song["song_pk"]
    else:
        current_song = current_app.player.status().get("current_song")
        video_id = normalize_video_id(
            current_song.get("videoId") if isinstance(current_song, dict) else None
        )
        if video_id:
            search_options["video_id"] = video_id
    lyrics_service.search(track_name, artist_name, **search_options)
    return jsonify({"status": "success", "message": "Searching for lyrics..."})


@stats_bp.route("/lyrics_offset", methods=["POST"])
def set_lyrics_offset():
    data = request.get_json()
    offset_ms = data.get("offset_ms") if isinstance(data, dict) else None
    source = data.get("source", "online") if isinstance(data, dict) else "online"
    if type(offset_ms) is not int:
        return jsonify({"status": "error", "message": "offset_ms must be an integer"}), 400
    if not isinstance(source, str) or source not in {"online", "local"}:
        return jsonify({"status": "error", "message": "source must be online or local"}), 400

    lyrics_svc = current_app.lyrics_service
    setting_key = f"lyrics_offset_{source}_ms"
    try:
        settings.update_user_config(setting_key, offset_ms)
    except OSError:
        logger.exception("Could not persist the lyrics offset.")
        return jsonify({"status": "error", "message": "Could not save lyrics offset."}), 500
    lyrics_svc.set_offset(offset_ms, source)
    return jsonify({
        "status": "success",
        "source": source,
        "lyrics_offset_ms": offset_ms,
        setting_key: offset_ms,
    })


@stats_bp.route("/lyrics_effort", methods=["POST"])
def set_lyrics_effort():
    data = request.get_json()
    lyrics_effort = data.get("lyrics_effort") if isinstance(data, dict) else None
    if lyrics_effort not in settings.LYRICS_EFFORT_LEVELS:
        return jsonify({
            "status": "error",
            "message": "lyrics_effort must be LRCLIB, LYRICA, or GEMINI",
        }), 400

    try:
        settings.update_user_config("lyrics_effort", lyrics_effort)
    except OSError:
        logger.exception("Could not persist the lyrics effort.")
        return jsonify({"status": "error", "message": "Could not save lyrics effort."}), 500

    current_app.lyrics_service.set_effort(lyrics_effort)
    return jsonify({"status": "success", "lyrics_effort": lyrics_effort})


@stats_bp.route("/system_prompt", methods=["GET", "POST"])
def system_prompt():
    if request.method == "GET":
        return jsonify({
            "status": "success",
            "systemprompt": settings.get_system_prompt(),
        })

    data = request.get_json(silent=True) or {}
    systemprompt = data.get("systemprompt")
    if not isinstance(systemprompt, str):
        return jsonify({
            "status": "error",
            "message": "systemprompt must be a string",
        }), 400

    try:
        settings.update_user_config("systemprompt", systemprompt)
    except OSError:
        logger.exception("Could not persist the AI system prompt.")
        return jsonify({"status": "error", "message": "Could not save AI system prompt."}), 500

    return jsonify({
        "status": "success",
        "systemprompt": settings.get_system_prompt(),
    })


@stats_bp.route("/toggle_autoplay", methods=["POST"])
def toggle_autoplay():
    current_enabled = current_app.player.status().get("autoplay_enabled", False)
    current_app.player.toggle_autoplay(not current_enabled)

    return jsonify({
        "status": "success",
        "autoplay_enabled": current_app.player.status().get("autoplay_enabled")
    })


@stats_bp.route("/toggle_incogni", methods=["POST"])
def toggle_incogni():
    current_app.incogni_mode = not current_app.incogni_mode
    current_app.player.incogni_mode = current_app.incogni_mode
    return jsonify({
        "status": "success",
        "incogni_mode": current_app.incogni_mode,
    })


def _run_adb_command(command):
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return -1, "", "adb executable not found"
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"


def _get_local_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _press_enter_after_page_load(device_ip):
    sleep(10)
    _run_adb_command([
        "adb", "-s", device_ip, "shell",
        "input", "keyevent", "KEYCODE_ENTER",
    ])


@stats_bp.route("/playOnTV", methods=["POST"])
def play_on_tv():
    device_ip = settings.TV_ADB_IP.strip()
    if not device_ip:
        return jsonify({"status": "error", "message": "TV_ADB_IP is not configured"}), 400

    _run_adb_command(["adb", "start-server"])
    connect_code, connect_stdout, connect_stderr = _run_adb_command(
        ["adb", "connect", device_ip]
    )
    if connect_code != 0:
        return jsonify({
            "status": "error",
            "message": connect_stderr.strip() or connect_stdout.strip() or "Failed to connect to the TV",
        }), 502

    sleep(1.5)
    _, devices_stdout, devices_stderr = _run_adb_command(["adb", "devices"])
    if not any(
        line.split()[:2] == [device_ip, "device"]
        for line in devices_stdout.splitlines()
        if line.strip()
    ):
        if "unauthorized" in devices_stdout.lower():
            message = "TV is unauthorized. Accept the ADB prompt on the TV."
        elif devices_stderr.strip():
            message = devices_stderr.strip()
        else:
            message = f"TV at {device_ip} is not connected"
        return jsonify({"status": "error", "message": message}), 502

    tv_param = "tvm" if (
        "tvm" in request.args
        and request.args.get("tvm", "").lower() in {"", "1", "true", "on"}
    ) else "tv"
    target_url = f"http://{_get_local_ip()}:{settings.APP_PORT}/local/?{tv_param}"
    intent_code, intent_stdout, intent_stderr = _run_adb_command([
        "adb", "-s", device_ip, "shell", "am", "start",
        "-a", "android.intent.action.VIEW",
        "-c", "android.intent.category.BROWSABLE",
        "-d", target_url,
    ])
    if intent_code != 0:
        message = intent_stderr.strip() or intent_stdout.strip() or "Failed to open the website on the TV"
        return jsonify({"status": "error", "message": message}), 502

    threading.Thread(
        target=_press_enter_after_page_load,
        args=(device_ip,),
        daemon=True,
    ).start()

    return jsonify({
        "status": "success",
        "message": "Opening Musicify on the TV",
        "url": target_url,
    })


@stats_bp.route("/shutdown", methods=["POST"])
def shutdown():
    if current_app.playback.owner != "radio":
        power(power_off_only=True)

    player = getattr(current_app, "player", None)
    pid = os.getpid()

    def stop_server():
        sleep(0.5)
        try:
            if player:
                player.stop()
        except Exception as e:
            logger.error(f"Error stopping player during shutdown: {e}")
        os.kill(pid, signal.SIGTERM)

    threading.Thread(target=stop_server, daemon=True).start()
    return jsonify({"status": "success", "message": "Server is shutting down..."})

def _power_off_bose():
    return power_off_bose()

@stats_bp.route("/playlists")
def playlists():

    os.makedirs(
        settings.PLAYLIST_DIR,
        exist_ok=True
    )

    return jsonify(
        sorted([
            os.path.splitext(f)[0]
            for f in os.listdir(settings.PLAYLIST_DIR)
            if f.endswith(".txt")
        ])
    )

@stats_bp.route(
    "/add_to_playlist",
    methods=["POST"]
)
def add_to_playlist():

    data = request.get_json() or {}

    playlist = (
        data.get("playlist") or ""
    ).strip()

    song = data.get("song") or {}

    if not playlist:
        return jsonify(
            error="playlist required"
        ), 400

    if not isinstance(song, dict):
        return jsonify(error="song must be an object"), 400

    title = song.get("title")
    if isinstance(title, str) and title.startswith("Radio:(") and title.endswith(")"):
        stream_url = song.get("url")
        if not isinstance(stream_url, str):
            return jsonify(error="radio URL required"), 400
        stream_url = stream_url.strip()
        try:
            parsed_url = urlparse(stream_url)
        except ValueError:
            return jsonify(error="invalid radio URL"), 400
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            return jsonify(error="invalid radio URL"), 400

        try:
            _set_radio_playlist_entry(playlist, stream_url)
        except ValueError:
            return jsonify(error="invalid playlist name"), 400

        return jsonify(status="success")

    title = song.get("title", "").strip()

    source = (
        song.get("videoId")
        or song.get("url")
        or ""
    ).strip()

    if not title:
        return jsonify(
            error="song title required"
        ), 400

    try:
        _append_to_playlist(playlist, title, source)
    except ValueError:
        return jsonify(error="invalid playlist name"), 400

    return jsonify(
        status="success"
    )


def _append_to_playlist(playlist, title, source=""):
    os.makedirs(settings.PLAYLIST_DIR, exist_ok=True)
    safe_playlist = _validated_playlist_name(playlist)
    path = _safe_path(settings.PLAYLIST_DIR, f"{safe_playlist}.txt")


    with open(path, "a", encoding="utf8") as playlist_file:
        playlist_file.write(f"{title}>{source}\n" if source else f"{title}\n")


def _set_radio_playlist_entry(playlist, stream_url):
    os.makedirs(settings.PLAYLIST_DIR, exist_ok=True)
    safe_playlist = _validated_playlist_name(playlist)
    path = _safe_path(settings.PLAYLIST_DIR, f"{safe_playlist}.txt")

    existing_lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf8") as playlist_file:
            existing_lines = playlist_file.readlines()

    with open(path, "w", encoding="utf8") as playlist_file:
        for line in existing_lines:
            title = line.partition(">")[0].strip()
            if title != "Radio":
                playlist_file.write(line if line.endswith("\n") else f"{line}\n")
        playlist_file.write(f"Radio>{stream_url}\n")


def record_played_song(song):
    from core.history_db import record_played_song as db_record_played_song
    db_record_played_song(song)


def _queue_indexes(*keys):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None

    indexes = [data.get(key) for key in keys]
    if any(type(index) is not int or index < 0 for index in indexes):
        return None
    return indexes


@stats_bp.route("/remove_from_queue", methods=["POST"])
def remove_from_queue():
    indexes = _queue_indexes("index")
    if indexes is None:
        return jsonify({"error": "index must be a non-negative integer"}), 400

    index = indexes[0]
    removed = current_app.playback.remove_from_queue(index)

    if removed is None:
        return jsonify({
            "error": "not owner"
        }), 403

    return jsonify({
        "status": "removed",
        "title": removed["title"]
    })

@stats_bp.route("/play_next", methods=["POST"])
def play_next():
    indexes = _queue_indexes("index")
    if indexes is None:
        return jsonify({"error": "index must be a non-negative integer"}), 400

    index = indexes[0]
    if not current_app.playback.move_to_front(index):
        return jsonify({"error": "song not found in queue"}), 404

    return jsonify({"status": "moved"})

@stats_bp.route("/reorder_queue", methods=["POST"])
def reorder_queue():
    indexes = _queue_indexes("source_index", "target_index")
    if indexes is None:
        return jsonify({
            "error": "source_index and target_index must be non-negative integers"
        }), 400

    source_index, target_index = indexes
    if not current_app.playback.move_in_queue(source_index, target_index):
        return jsonify({"error": "invalid queue position"}), 400

    return jsonify({"status": "reordered"})

@stats_bp.route("/power", methods=["POST"])
def power(power_off_only=False):
    """Handles the power off request and clears the queue."""
    if power_off_only:
        _power_off_bose()
        return jsonify({"status": "success"})

    return ctrl("bose_power")

@stats_bp.route("/poweroff", methods=["GET"])
def poweroff():
    current_app.player.toggle_autoplay(False)
    owner = current_app.playback.owner
    if owner is None:
        current_app.playback.stop()
    else:
        current_app.playback.release(owner)

    current_app.radio_is_playing = False
    current_app.radio_now_playing = None
    current_app.radio_playback_error = None

    status = _power_off_bose()
    return jsonify({"status": "success" if status else "failed"})

@stats_bp.route("/stop", methods=["POST"])
def stop():
    current_app.player.toggle_autoplay(False)  # Disable autoplay when stopping
    current_app.playback._reset_player()  # Clear the queue and stop playback
    current_app.playback.stop()
    return jsonify({"status": "stopped"})

@stats_bp.route("/skip", methods=["POST"])
def skip():
    current_app.playback.skip()
    return jsonify({"status": "skipped"})


@stats_bp.route("/playlist/<name>", methods=["GET"])
def playlist(name):
    base_dir = os.path.realpath(settings.PLAYLIST_DIR)
    try:
        path = _safe_path(base_dir, f"{name}.txt")
    except ValueError:
        return jsonify({"error": "invalid playlist name"}), 400

    if not os.path.exists(path):
        return jsonify({"error": "playlist not found"}), 404

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw_lines = [x.strip() for x in f.readlines() if x.strip()]
    except Exception as e:
        return jsonify({"error": f"Failed to read file: {str(e)}"}), 500

    if not raw_lines:
        return jsonify({"error": "playlist empty"}), 400

    radio_lines = []
    song_lines = []
    for raw in raw_lines:
        title, separator, source = raw.partition(">")
        if separator and title.strip() == "Radio":
            radio_lines.append(source.strip())
        else:
            song_lines.append(raw)

    # 1. Take full control under the "playlist" owner identity right away.
    # This automatically clears old queues and prevents inter-blueprint locks.
    current_app.playback.acquire("playlist", force=True)
    if radio_lines:
        current_app.player.suppress_autoplay()

    random.shuffle(song_lines)
    count = 0

    for raw in song_lines:
        try:
            if ">" in raw:
                title, source = raw.split(">", 1)
                title = title.strip()
                source = source.strip()
            else:
                title = raw
                source = None

            # -------------------------------------------------------------
            # FORMAT 3: Local Song (e.g., di.mp3>tunes/di.mp3)
            # -------------------------------------------------------------
            if source and source.lower().endswith(
                (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".webm")
            ):
                try:
                    full_local_url = _safe_path(settings.ROOT_DIR, source)
                except ValueError:
                    logger.warning("Skipping local playlist path outside ROOT_DIR: %s", source)
                    continue

                # Safely enqueue using the "playlist" lock identifier
                success = current_app.playback.enqueue(
                    "playlist",
                    {
                        "title": title,
                        "thumbnail": "/icons/music-note.svg",
                        "url": full_local_url
                    }
                )

                if success:
                    count += 1
                continue

            # -------------------------------------------------------------
            # FORMAT 1: Explicit YouTube ID (e.g., Title>XEjLoHdbVeE)
            # -------------------------------------------------------------
            if source:
                if is_blacklisted_rick_roll(source, title):
                    logger.warning(f"Playlist track has blacklisted ID {source} for '{title}'")
                    record_rick_roll_timestamp()
                    result = YTService.auto_pick_song(title)
                    if (
                        result
                        and result.get("videoId")
                        and not is_blacklisted_rick_roll(result.get("videoId"), result.get("title"))
                    ):
                        source = result["videoId"]
                        title = result["title"]
                        video_url = f"https://www.youtube.com/watch?v={source}"
                    else:
                        continue
                else:
                    video_url = f"https://www.youtube.com/watch?v={source}"
                
                # Resolve the direct audio streaming URL using yt_service pipeline
                try:
                    stream_url = YTService.resolve_stream(video_url)
                except Exception as stream_err:
                    logger.error(f"Failed to extract stream for ID {source}: {stream_err}")
                    stream_url = None

                if stream_url:
                    success = current_app.playback.enqueue(
                        "playlist",
                        {
                            "title": title,
                            "thumbnail": f"https://img.youtube.com/vi/{source}/hqdefault.jpg",
                            "url": stream_url
                        }
                    )
                    if success:
                        count += 1
                continue

            # -------------------------------------------------------------
            # FORMAT 2: Heuristic Text Query (e.g., Eye of the tiger)
            # -------------------------------------------------------------
            result = YTService.auto_pick_song(title)
            if result and result.get("videoId"):
                video_url = f"https://www.youtube.com/watch?v={result['videoId']}"
                
                try:
                    stream_url = YTService.resolve_stream(video_url)
                except Exception as stream_err:
                    logger.error(f"Failed to extract stream for text match {title}: {stream_err}")
                    stream_url = None

                if stream_url:
                    success = current_app.playback.enqueue(
                        "playlist",
                        {
                            "title": result["title"],
                            "thumbnail": result["thumbnail"],
                            "url": stream_url
                        }
                    )
                    if success:
                        count += 1

        except Exception as e:
            logger.error(f"Playlist line process failed for '{raw}': {e}")

    radio_queued = False
    if radio_lines:
        from apps.radio.routes import _station_for_stream_url

        stream_url = radio_lines[-1]
        if stream_url:
            station = _station_for_stream_url(stream_url)
            radio_song = {
                "title": f"Radio:({station['name']})",
                "thumbnail": station["favicon"],
                "url": stream_url,
                "station": station,
            }
            if current_app.playback.enqueue("playlist", radio_song):
                count += 1
                radio_queued = True

    if radio_lines and not radio_queued:
        current_app.player.resume_autoplay()

    return jsonify({
        "status": "queued",
        "count": count
    })