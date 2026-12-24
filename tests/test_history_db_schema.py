import pytest

import core.history_db as history_db
from services import musicbrainz_service


def test_safe_table_rejects_sql_identifier_injection():
    with pytest.raises(ValueError):
        history_db._safe_table("history\"; DROP TABLE songs; --", allow_create=True)


def test_init_db_creates_canonical_schema(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))

    history_db.init_db()

    assert (tmp_path / history_db.LYRICS_DB_FILENAME).is_file()
    with history_db.get_connection() as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"songs", "history_tables", "history"} <= tables
        assert "lyrics" not in tables

        song_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(songs)").fetchall()
        }
        assert {
            "id", "work_key", "youtube_id", "local_path",
            "track_name", "artist_name", "album_name", "duration_ms", "tags",
        } <= song_columns
        assert "preferred_source" not in song_columns

    with history_db.get_lyrics_connection() as conn:
        lyric_tables = {
            row["name"] for row in conn.execute(
                "SELECT name FROM lyrics_db.sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "lyrics" in lyric_tables
        assert conn.execute(
            "PRAGMA lyrics_db.table_info(lyrics)"
        ).fetchall()[3]["type"] == "BLOB"


def test_get_all_tables_uses_registered_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.create_table("registered_playlist")
    with history_db.get_connection() as conn:
        conn.execute("CREATE TABLE unregistered_table (id INTEGER)")
        conn.commit()

    tables = history_db.get_all_tables()

    assert "registered_playlist" in tables
    assert "unregistered_table" not in tables


def test_delete_table_only_drops_registered_history_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.create_table("registered_playlist")
    with history_db.get_connection() as conn:
        conn.execute("CREATE TABLE unregistered_table (id INTEGER)")
        conn.commit()

    assert not history_db.delete_table("songs")
    assert not history_db.delete_table("history_tables")
    assert not history_db.delete_table("unregistered_table")

    with history_db.get_connection() as conn:
        remaining_tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert {
        "songs",
        "history_tables",
        "unregistered_table",
        "registered_playlist",
    } <= remaining_tables

    assert history_db.delete_table("registered_playlist")
    with history_db.get_connection() as conn:
        remaining_tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert "registered_playlist" not in remaining_tables


def test_history_entry_links_to_canonical_song(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    row_id = history_db.add_entry(
        "history",
        "Cher - Believe",
        "nZXRV4MezEw",
        number_of_listens=2,
    )

    with history_db.get_connection() as conn:
        history_row = conn.execute(
            "SELECT song_pk FROM history WHERE id = ?", (row_id,)
        ).fetchone()
        song = conn.execute(
            "SELECT youtube_id, track_name FROM songs WHERE id = ?",
            (history_row["song_pk"],),
        ).fetchone()

    assert song["youtube_id"] == "nZXRV4MezEw"
    assert song["track_name"] == "Cher - Believe"


def test_record_played_song_uses_musicbrainz_metadata(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    def get_recording_metadata(track, artist):
        assert (track, artist) == ("Cher - Believe (Official Music Video)", None)
        return {
            "track_name": "Believe",
            "artist_name": "Cher",
            "album_name": "Believe",
            "duration_ms": 238000,
            "tags": ["pop"],
        }

    monkeypatch.setattr(
        musicbrainz_service,
        "get_recording_metadata",
        get_recording_metadata,
    )

    history_db.record_played_song({
        "title": "Cher - Believe (Official Music Video)",
        "videoId": "nZXRV4MezEw",
        "record_history": True,
    })

    with history_db.get_connection() as conn:
        song = conn.execute(
            """
            SELECT track_name, artist_name, album_name, duration_ms, tags
            FROM songs WHERE youtube_id = ?
            """,
            ("nZXRV4MezEw",),
        ).fetchone()

    assert song["track_name"] == "Believe"
    assert song["artist_name"] == "Cher"
    assert song["album_name"] == "Believe"
    assert song["duration_ms"] == 238000
    assert song["tags"] == '["pop"]'


def test_record_played_song_saves_search_artist_and_album_without_lookup(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    monkeypatch.setattr(
        musicbrainz_service,
        "get_recording_metadata",
        lambda *_args: pytest.fail("Complete search metadata should avoid lookup"),
    )
    history_db.init_db()

    history_db.record_played_song({
        "title": "Believe",
        "track_name": "Believe",
        "videoId": "nZXRV4MezEw",
        "artists": [{"name": "Cher"}],
        "album": {"name": "Believe"},
        "record_history": True,
    })

    with history_db.get_connection() as conn:
        song = conn.execute(
            """
            SELECT track_name, artist_name, album_name
            FROM songs WHERE youtube_id = ?
            """,
            ("nZXRV4MezEw",),
        ).fetchone()

    assert tuple(song) == ("Believe", "Cher", "Believe")


def test_record_played_song_falls_back_when_musicbrainz_is_unavailable(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    def unavailable(*_args):
        raise musicbrainz_service.requests.HTTPError("503 Service Unavailable")

    monkeypatch.setattr(
        musicbrainz_service,
        "get_recording_metadata",
        unavailable,
    )
    song = {
        "title": "Cher - Believe",
        "videoId": "nZXRV4MezEw",
        "record_history": True,
    }

    history_db.record_played_song(song)

    with history_db.get_connection() as conn:
        row = conn.execute(
            "SELECT track_name, artist_name, album_name FROM songs WHERE youtube_id = ?",
            ("nZXRV4MezEw",),
        ).fetchone()
    assert tuple(row) == ("Believe", "Cher", "Unknown Album")

    history_db.record_played_song({
        **song,
        "title": "Uncredited Track",
        "videoId": "J---aiyznGQ",
    })
    with history_db.get_connection() as conn:
        row = conn.execute(
            "SELECT artist_name, album_name FROM songs WHERE youtube_id = ?",
            ("J---aiyznGQ",),
        ).fetchone()
    assert tuple(row) == ("Unknown Artist", "Unknown Album")

    monkeypatch.setattr(
        musicbrainz_service,
        "get_recording_metadata",
        lambda *_args: {
            "track_name": "Believe",
            "artist_name": "Cher",
            "album_name": "Believe",
        },
    )
    history_db.record_played_song(song)

    with history_db.get_connection() as conn:
        row = conn.execute(
            "SELECT artist_name, album_name FROM songs WHERE youtube_id = ?",
            ("nZXRV4MezEw",),
        ).fetchone()
    assert tuple(row) == ("Cher", "Believe")


def test_local_song_merges_with_youtube_song_and_keeps_local_path(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    monkeypatch.setattr(
        history_db,
        "_read_local_song_metadata",
        lambda _path: {"duration_ms": 238000},
    )
    history_db.init_db()
    local_path = str(tmp_path / "Believe.mp3")

    local_id = history_db.upsert_local_song(
        local_path,
        "Believe.mp3",
        track_name="Believe",
        artist_name="Cher",
    )
    youtube_id = history_db.upsert_song(
        "nZXRV4MezEw",
        "Cher - Believe Official Video",
        track_name="Believe",
        artist_name="Cher",
        duration_ms=0,
    )

    assert youtube_id == local_id
    assert history_db.get_preferred_local_path(
        "nZXRV4MezEw", "Cher - Believe"
    ) == local_path
    with history_db.get_connection() as conn:
        song = conn.execute(
            "SELECT youtube_id, local_path, duration_ms FROM songs WHERE id = ?",
            (local_id,),
        ).fetchone()
    assert song["youtube_id"] == "nZXRV4MezEw"
    assert song["local_path"] == local_path
    assert song["duration_ms"] == 238000


def test_deleting_last_history_reference_deletes_song(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    row_id = history_db.add_entry(
        "history",
        "Believe",
        "nZXRV4MezEw",
    )
    assert history_db.delete_entry("history", row_id)

    with history_db.get_connection() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM songs WHERE youtube_id = 'nZXRV4MezEw'"
        ).fetchone()[0] == 0
