import json
import zlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask

import services.lyrics_service as lyrics_service
import core.history_db as history_db
from core.stats import stats_bp


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_lyrics_are_saved_and_reused_from_compact_json(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    monkeypatch.setattr(
        lyrics_service.LyricsService,
        "_resolve_artist_and_track",
        staticmethod(lambda _query: ("Artist", "Track")),
    )
    responses = iter([
        FakeResponse([{
            "syncedLyrics": "[00:01.00] Original lyric",
            "plainLyrics": "Original lyric",
        }]),
        FakeResponse({"lyrics": "Romanized lyric"}),
    ])
    requests_get = lambda *_args, **_kwargs: next(responses)
    monkeypatch.setattr(lyrics_service.requests, "get", requests_get)

    first_service = lyrics_service.LyricsService(lyrics_effort="LYRICA")
    title = "Artist - Track"
    first_service._load_lyrics(title, 0)

    assert first_service.current_lyrics == [(1.0, "Romanized lyric")]
    assert first_service.lyrics_source == "Lyrica"
    with history_db.get_lyrics_connection() as conn:
        row = conn.execute(
            """
            SELECT lyrics, source, typeof(lyrics) AS storage_type
            FROM lyrics_db.lyrics WHERE work_key = ?
            """,
            ("artist track",),
        ).fetchone()
    json_lyrics = zlib.decompress(row["lyrics"]).decode("utf-8")
    assert row["source"] == "Lyrica"
    assert row["storage_type"] == "blob"
    assert json.loads(json_lyrics) == [
        {"time": 1.0, "text": "Romanized lyric"}
    ]
    assert ", " not in json_lyrics
    assert ": " not in json_lyrics

    def unexpected_request(*_args, **_kwargs):
        raise AssertionError("Cached lyrics must avoid provider requests")

    monkeypatch.setattr(lyrics_service.requests, "get", unexpected_request)
    cached_service = lyrics_service.LyricsService(lyrics_effort="GEMINI")
    cached_service._load_lyrics(title, 0)

    assert cached_service.current_lyrics == [(1.0, "Romanized lyric")]
    assert cached_service.lyrics_source == "Lyrica"


def test_manual_lyrics_search_bypasses_cache_and_saves_entered_work(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Incorrect cached lyric")],
        "LRCLIB",
    )
    def unexpected_resolution(_query):
        raise AssertionError("Manual searches must use the entered artist and track")

    monkeypatch.setattr(
        lyrics_service.LyricsService,
        "_resolve_artist_and_track",
        staticmethod(unexpected_resolution),
    )
    monkeypatch.setattr(
        lyrics_service.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse([{
            "syncedLyrics": "[00:02.00] Correct lyric",
            "plainLyrics": "Correct lyric",
        }]),
    )

    history_song_id = history_db.upsert_song(
        "abcdefghijk",
        "Artist - Track",
        track_name="Track",
        artist_name="Artist",
    )
    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics(
        "Artist - Track",
        0,
        incognito_mode=True,
        search_artist="Artist",
        search_track="Track",
        skip_cache=True,
        save_cache=True,
        history_song_id=history_song_id,
    )

    assert service.current_lyrics == [(2.0, "Correct lyric")]
    assert history_db.get_lyrics_cache("Track", "Artist") == (
        [(2.0, "Correct lyric")],
        "LRCLIB",
    )
    assert history_db.get_lyrics_cache(
        "Different row title", song_id=history_song_id
    ) == ([(2.0, "Correct lyric")], "LRCLIB")
    with history_db.get_lyrics_connection() as conn:
        cached_song = conn.execute(
            "SELECT song_id FROM lyrics_db.lyrics WHERE work_key = ?",
            ("artist track",),
        ).fetchone()
    assert cached_song["song_id"] == history_song_id


def test_manual_search_cache_overrides_old_lyrics_for_the_same_video(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    video_id = "abcdefghijk"
    song_id = history_db.upsert_song(
        video_id,
        "Artist - Track",
        track_name="Track",
        artist_name="Artist",
    )
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Incorrect cached lyric")],
        "LRCLIB",
        song_id=song_id,
    )
    monkeypatch.setattr(
        lyrics_service.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse([{
            "syncedLyrics": "[00:02.00] Correct lyric",
            "plainLyrics": "Correct lyric",
        }]),
    )

    search_service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    search_service._load_lyrics(
        "Artist - Track",
        0,
        incognito_mode=True,
        search_artist="Correct Artist",
        search_track="Correct Track",
        skip_cache=True,
        save_cache=True,
        video_id=video_id,
    )
    assert search_service.current_lyrics == [(2.0, "Correct lyric")]

    def unexpected_request(*_args, **_kwargs):
        raise AssertionError("The corrected lyrics must be reused from cache")

    monkeypatch.setattr(lyrics_service.requests, "get", unexpected_request)
    playback_service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    playback_service._load_lyrics(
        "Artist - Track",
        0,
        video_id=video_id,
    )

    assert playback_service.current_lyrics == [(2.0, "Correct lyric")]


def test_forced_manual_search_runs_when_lyrics_are_disabled():
    service = lyrics_service.LyricsService(enabled=False)
    with patch("services.lyrics_service.threading.Thread") as thread_mock:
        service.search("Track", "Artist", force=True)

    thread_mock.assert_called_once()
    thread_mock.return_value.start.assert_called_once_with()


def test_deleting_active_lyrics_removes_only_current_cache_entry(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Current lyric")],
        "LRCLIB",
    )
    history_db.save_lyrics_cache(
        "Other Track",
        "Other Artist",
        [(1.0, "Keep this lyric")],
        "LRCLIB",
    )
    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics("Artist - Track", 0)

    assert service.delete_current_lyrics()
    assert service.current_lyrics == []
    assert history_db.get_lyrics_cache("Track", "Artist") is None
    assert history_db.get_lyrics_cache("Other Track", "Other Artist") == (
        [(1.0, "Keep this lyric")],
        "LRCLIB",
    )


def test_lyrics_management_routes_validate_and_dispatch_requests():
    app = Flask(__name__)
    app.register_blueprint(stats_bp)
    lyrics_service_mock = SimpleNamespace(
        enabled=True,
        search=Mock(),
        delete_current_lyrics=Mock(return_value=True),
    )
    app.lyrics_service = lyrics_service_mock
    app.incogni_mode = True
    app.player = SimpleNamespace(
        status=Mock(return_value={"current_song": {"videoId": "abcdefghijk"}})
    )
    client = app.test_client()

    invalid_response = client.post(
        "/lyrics/search",
        json={"track_name": "Track", "artist_name": ""},
    )
    search_response = client.post(
        "/lyrics/search",
        json={"track_name": " Track ", "artist_name": " Artist "},
    )
    delete_response = client.post("/lyrics/delete")

    assert invalid_response.status_code == 400
    assert search_response.status_code == 200
    lyrics_service_mock.search.assert_called_once_with(
        "Track",
        "Artist",
        incognito_mode=True,
        save_cache=True,
        video_id="abcdefghijk",
    )
    assert delete_response.status_code == 200
    lyrics_service_mock.delete_current_lyrics.assert_called_once_with()


def test_history_lyrics_search_targets_history_song_when_live_lyrics_are_disabled(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_record_id = history_db.add_entry(
        "history",
        "Artist - Track",
        "abcdefghijk",
    )
    expected_song_id = history_db.get_history_song_link(
        "history", history_record_id
    )["song_pk"]

    app = Flask(__name__)
    app.register_blueprint(stats_bp)
    lyrics_service_mock = SimpleNamespace(enabled=False, search=Mock())
    app.lyrics_service = lyrics_service_mock
    app.incogni_mode = True

    client = app.test_client()
    regular_response = client.post(
        "/lyrics/search",
        json={"track_name": "Track", "artist_name": "Artist"},
    )
    response = client.post(
        "/lyrics/search",
        json={
            "track_name": "Track",
            "artist_name": "Artist",
            "history_search": True,
            "history_table": "history",
            "history_record_id": history_record_id,
        },
    )

    assert regular_response.status_code == 409
    assert response.status_code == 200
    lyrics_service_mock.search.assert_called_once_with(
        "Track",
        "Artist",
        incognito_mode=True,
        force=True,
        save_cache=True,
        history_song_id=expected_song_id,
    )


def test_history_lyrics_route_deletes_cache_by_work_and_video(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    video_id = "abcdefghijk"
    song_id = history_db.upsert_song(
        video_id,
        "Artist - Track",
        track_name="Track",
        artist_name="Artist",
    )
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Cached lyric")],
        "LRCLIB",
        song_id=song_id,
    )
    app = Flask(__name__)
    app.register_blueprint(stats_bp)

    response = app.test_client().post(
        "/lyrics/cache/delete",
        json={"song_name": "Artist - Track", "video_id": video_id},
    )

    assert response.status_code == 200
    assert response.json["message"] == "Cached lyrics deleted."
    assert history_db.get_lyrics_cache("Track", "Artist") is None


def test_history_lyrics_route_returns_cached_lines_by_song_name_and_video(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    video_id = "abcdefghijk"
    song_id = history_db.upsert_song(
        video_id,
        "Artist - Track",
        track_name="Track",
        artist_name="Artist",
    )
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Cached lyric"), (None, "Second line")],
        "LRCLIB",
        song_id=song_id,
    )
    app = Flask(__name__)
    app.register_blueprint(stats_bp)

    response = app.test_client().post(
        "/lyrics/cache/get",
        json={"song_name": "Artist - Track", "video_id": video_id},
    )

    assert response.status_code == 200
    assert response.json["lyrics"] == [
        {"time": 1.0, "text": "Cached lyric"},
        {"time": None, "text": "Second line"},
    ]
    assert response.json["source"] == "LRCLIB"


def test_lrclib_result_is_cached_when_no_higher_effort_is_requested(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    monkeypatch.setattr(
        lyrics_service.LyricsService,
        "_resolve_artist_and_track",
        staticmethod(lambda _query: ("Artist", "Track")),
    )
    monkeypatch.setattr(
        lyrics_service.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse([{
            "syncedLyrics": "[00:02.00] Cached lyric",
            "plainLyrics": "Cached lyric",
        }]),
    )

    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics("Artist - Track", 0)

    assert history_db.get_lyrics_cache("Track", "Artist") == (
        [(2.0, "Cached lyric")],
        "LRCLIB",
    )


def test_fetched_local_lyrics_register_the_local_file_and_link_cache(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path / "db"))
    history_db.init_db()
    local_path = tmp_path / "Track.mp3"
    local_path.write_bytes(b"local audio placeholder")
    monkeypatch.setattr(
        lyrics_service.LyricsService,
        "_resolve_artist_and_track",
        staticmethod(lambda _query: ("Artist", "Track")),
    )
    monkeypatch.setattr(
        lyrics_service.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse([{
            "syncedLyrics": "[00:02.00] Local song lyric",
            "plainLyrics": "Local song lyric",
        }]),
    )

    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics(
        "Track.mp3",
        0,
        local_path=str(local_path),
    )

    with history_db.get_connection() as conn:
        song = conn.execute(
            "SELECT id, local_path, work_key FROM songs WHERE local_path = ?",
            (str(local_path),),
        ).fetchone()
    with history_db.get_lyrics_connection() as conn:
        lyric = conn.execute(
            "SELECT song_id FROM lyrics_db.lyrics WHERE work_key = ?",
            ("track",),
        ).fetchone()

    assert song["local_path"] == str(local_path)
    assert song["work_key"] == "artist track"
    assert lyric["song_id"] == song["id"]


def test_incognito_fetch_reads_lyrics_without_writing_song_or_lyrics(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path / "db"))
    history_db.init_db()
    local_path = tmp_path / "Track.mp3"
    local_path.write_bytes(b"local audio placeholder")
    monkeypatch.setattr(
        lyrics_service.LyricsService,
        "_resolve_artist_and_track",
        staticmethod(lambda _query: ("Artist", "Track")),
    )
    monkeypatch.setattr(
        lyrics_service.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse([{
            "syncedLyrics": "[00:02.00] Private lyric",
            "plainLyrics": "Private lyric",
        }]),
    )

    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics(
        "Track.mp3",
        0,
        local_path=str(local_path),
        incognito_mode=True,
    )

    assert service.current_lyrics == [(2.0, "Private lyric")]
    with history_db.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 0
    with history_db.get_lyrics_connection() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM lyrics_db.lyrics"
        ).fetchone()[0] == 0


def test_incognito_fetch_can_read_cached_lyrics_without_song_registration(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path / "db"))
    history_db.init_db()
    history_db.save_lyrics_cache(
        "Track",
        "Artist",
        [(1.0, "Cached lyric")],
        "LRCLIB",
    )

    def unexpected_registration(*_args, **_kwargs):
        raise AssertionError("Incognito lookups must not register songs")

    monkeypatch.setattr(
        lyrics_service,
        "upsert_song",
        unexpected_registration,
    )
    monkeypatch.setattr(
        lyrics_service,
        "upsert_local_song",
        unexpected_registration,
    )

    def unexpected_request(*_args, **_kwargs):
        raise AssertionError("Cached lyrics must avoid provider requests")

    monkeypatch.setattr(lyrics_service.requests, "get", unexpected_request)
    service = lyrics_service.LyricsService(lyrics_effort="LRCLIB")
    service._load_lyrics(
        "Artist - Track",
        0,
        video_id="abcdefghijk",
        incognito_mode=True,
    )

    assert service.current_lyrics == [(1.0, "Cached lyric")]
    with history_db.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 0
