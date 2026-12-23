from flask import Flask
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from apps.local.routes import local_bp
from apps.radio.routes import radio_bp
from apps.yt import routes
from core import history_db
from services import yt_service


def test_resolve_combined_stream_info_selects_a_muxed_format(monkeypatch):
    class FakeYoutubeDL:
        def __init__(self, options):
            assert options["format"] == "best[acodec!=none][vcodec!=none]"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download):
            assert url == "https://www.youtube.com/watch?v=abcdefghijk"
            assert download is False
            return {
                "url": "https://rr.example/combined",
                "http_headers": {"User-Agent": "test-agent"},
            }

    monkeypatch.setattr(yt_service, "YoutubeDL", FakeYoutubeDL)

    assert yt_service.YTService.resolve_combined_stream_info(
        "https://www.youtube.com/watch?v=abcdefghijk"
    ) == {
        "url": "https://rr.example/combined",
        "http_headers": {"User-Agent": "test-agent"},
    }


def test_resolve_stream_info_does_not_resolve_video_url(monkeypatch):
    formats = []

    class FakeYoutubeDL:
        def __init__(self, options):
            self.format = options["format"]
            formats.append(self.format)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download):
            assert url == "https://www.youtube.com/watch?v=abcdefghijk"
            assert download is False
            stream_url = (
                "https://rr.example/audio"
                if self.format == "wa[ext=m4a]/ba[ext=m4a]"
                else "https://rr.example/combined"
            )
            return {
                "url": stream_url,
                "http_headers": {"User-Agent": "test-agent"},
            }

    monkeypatch.setattr(yt_service, "YoutubeDL", FakeYoutubeDL)

    assert yt_service.YTService.resolve_stream_info(
        "https://www.youtube.com/watch?v=abcdefghijk"
    ) == {
        "url": "https://rr.example/audio",
        "http_headers": {"User-Agent": "test-agent"},
    }
    assert formats == ["wa[ext=m4a]/ba[ext=m4a]"]


def test_video_stream_resolves_lazily_and_caches_for_current_song(monkeypatch):
    from threading import RLock

    app = Flask(__name__)
    app.player = SimpleNamespace(
        lock=RLock(),
        current_song={"videoId": "abcdefghijk", "title": "Current song"},
    )
    resolve = Mock(return_value={"url": "https://rr.example/combined"})
    monkeypatch.setattr(
        routes.YTService,
        "resolve_combined_stream_info",
        resolve,
    )
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    client = app.test_client()

    first_response = client.post(
        "/youtube/video_stream",
        json={"videoId": "abcdefghijk"},
    )
    second_response = client.post(
        "/youtube/video_stream",
        json={"videoId": "abcdefghijk"},
    )

    assert first_response.status_code == 200
    assert first_response.json == {"video_url": "https://rr.example/combined"}
    assert second_response.status_code == 200
    assert second_response.json == first_response.json
    assert resolve.call_count == 1
    assert app.player.current_song["video_url"] == "https://rr.example/combined"


def test_index_renders_requested_search_query():
    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
    app.player = SimpleNamespace()
    app.register_blueprint(local_bp, url_prefix="/local")
    app.register_blueprint(radio_bp, url_prefix="/radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    response = app.test_client().get("/youtube/?query=Frank+%26+Nancy")

    assert response.status_code == 200
    assert b'value="Frank &amp; Nancy"' in response.data


def test_auto_pick_records_history_unless_incognito(monkeypatch):
    song = {
        "title": "Believe",
        "thumbnail": "/song.jpg",
        "videoId": "abcdefghijk",
    }
    enqueue = Mock(return_value=True)
    monkeypatch.setattr(routes.YTService, "auto_pick_song", staticmethod(lambda _query: song))
    monkeypatch.setattr(routes.YTService, "enqueue_youtube_result", enqueue)

    for incognito_mode in (False, True):
        app = Flask(__name__)
        app.playback = SimpleNamespace(owner="youtube")
        app.incogni_mode = incognito_mode
        app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

        response = app.test_client().post(
            "/youtube/auto_pick",
            data={"query": "Believe"},
        )

        assert response.status_code == 200
        assert response.json["status"] == "queued"

    assert [call.kwargs["record_history"] for call in enqueue.call_args_list] == [
        True,
        False,
    ]


def test_enqueue_youtube_result_preserves_artist_and_album_metadata(monkeypatch):
    enqueue = Mock(return_value=True)
    app = Flask(__name__)
    app.playback = SimpleNamespace(enqueue=enqueue)
    monkeypatch.setattr(
        yt_service.YTService,
        "resolve_stream_info",
        staticmethod(lambda _url: {"url": "https://example.test/audio"}),
    )

    with app.app_context():
        assert yt_service.YTService.enqueue_youtube_result(
            {
                "title": "Believe",
                "thumbnail": "https://example.test/cover.jpg",
                "videoId": "nZXRV4MezEw",
                "artists": [{"name": "Cher"}],
                "album": {"name": "Believe"},
            },
            record_history=True,
        )

    queued_song = enqueue.call_args.args[1]
    assert queued_song["artists"] == [{"name": "Cher"}]
    assert queued_song["album"] == {"name": "Believe"}


def test_delete_table_route_cannot_drop_core_songs_table(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    response = app.test_client().post(
        "/youtube/hist/api/delete_table",
        json={"table_name": "songs"},
    )

    assert response.status_code == 400
    with history_db.get_connection() as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='songs'"
        ).fetchone()


def test_library_groups_history_tracks_with_listen_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.set_active_table("history")

    tracks = [
        ("abcdefghijk", "Song One", "Imagine Dragons", "Album One", 4),
        ("12345678901", "Song Two", "Imagine Dragons", "Album One", 2),
    ]
    for video_id, title, artist, album, listens in tracks:
        history_db.add_entry("history", title, video_id, number_of_listens=listens)
        history_db.upsert_song(
            video_id,
            title,
            track_name=title,
            artist_name=artist,
            album_name=album,
            duration_ms=185000 if title == "Song One" else 203000,
        )

    history_db.upsert_song(
        "QWERTYUIOP1",
        "Catalog-only song",
        track_name="Catalog-only song",
        artist_name="Imagine Dragons",
        album_name="Album One",
    )

    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    response = app.test_client().get("/youtube/library")

    assert response.status_code == 200
    artist = response.json["artists"][0]
    assert artist["name"] == "Imagine Dragons"
    assert artist["song_count"] == 2
    assert [song["title"] for song in artist["songs"]] == ["Song One", "Song Two"]
    assert [song["listens"] for song in artist["songs"]] == [4, 2]
    assert [song["duration"] for song in artist["songs"]] == ["3:05", "3:23"]

    album = response.json["albums"][0]
    assert album["name"] == "Album One"
    assert album["song_count"] == 3
    assert [song["title"] for song in album["songs"]] == ["Song One", "Song Two"]


def test_artist_detail_shows_history_and_ytmusic_sections(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.set_active_table("history")
    history_db.add_entry("history", "ABBA - History Song", "abcdefghijk")
    history_db.upsert_song(
        "abcdefghijk",
        "ABBA - History Song",
        track_name="History Song",
        artist_name="ABBA",
        duration_ms=214000,
    )

    class FakeYTMusic:
        def search(self, query, filter, limit):
            assert (query, filter, limit) == ("ABBA", "artists", 20)
            return [{"artist": "ABBA", "browseId": "channel-id"}]

        def get_artist(self, browse_id):
            assert browse_id == "channel-id"
            return {
                "name": "ABBA",
                "subscribers": "100K",
                "thumbnails": [{"url": "https://example.test/abba.jpg"}],
                "songs": {"results": [{
                    "videoId": "ZYXWVUTSRQP",
                    "title": "YT Music Song",
                    "duration": "3:20",
                }]},
                "albums": {"results": [{
                    "title": "Arrival",
                    "browseId": "MPREb_arrival",
                }]},
            }

    monkeypatch.setattr(routes, "YTMusic", FakeYTMusic)
    app = Flask(__name__, template_folder="../templates")
    app.player = SimpleNamespace()
    app.register_blueprint(local_bp, url_prefix="/local")
    app.register_blueprint(radio_bp, url_prefix="/radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    response = app.test_client().get("/youtube/artist/ABBA")

    assert response.status_code == 200
    assert b"<title>ABBA - Musicify Pro</title>" in response.data
    assert b"<h3 style=\"color:var(--spotify-green); margin:0;\">Musicify Pro</h3>" in response.data
    assert b"History Song" in response.data
    assert b"3:34" in response.data
    assert b"YT Music Song" in response.data
    assert b"Arrival" in response.data
    assert b"/youtube/album/Arrival" in response.data


def test_album_detail_shows_clickable_tracks(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()

    class FakeYTMusic:
        def search(self, query, filter, limit):
            assert (query, filter, limit) == ("Arrival", "albums", 20)
            return [{"title": "Arrival", "browseId": "MPREb_arrival"}]

        def get_album(self, browse_id):
            assert browse_id == "MPREb_arrival"
            return {
                "title": "Arrival",
                "type": "Album",
                "year": "1976",
                "trackCount": 1,
                "artists": [{"name": "ABBA"}],
                "thumbnails": [{"url": "https://example.test/arrival.jpg"}],
                "tracks": [{
                    "videoId": "ZYXWVUTSRQP",
                    "title": "Dancing Queen",
                    "duration": "3:54",
                    "artists": [{"name": "ABBA"}],
                }],
            }

    monkeypatch.setattr(routes, "YTMusic", FakeYTMusic)
    app = Flask(__name__, template_folder="../templates")
    app.player = SimpleNamespace()
    app.register_blueprint(local_bp, url_prefix="/local")
    app.register_blueprint(radio_bp, url_prefix="/radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    response = app.test_client().get(
        "/youtube/album/Arrival?browseId=MPREb_arrival"
    )

    assert response.status_code == 200
    assert b"<title>Arrival - Musicify Pro</title>" in response.data
    assert b'id="playAlbumButton"' in response.data
    assert b'data-browse-id="MPREb_arrival"' in response.data
    assert b'id="albumTracks"' in response.data
    assert b"Dancing Queen" in response.data
    assert b"3:54" in response.data
    assert b"/youtube/artist/ABBA" in response.data


def test_playlist_detail_uses_album_track_view_and_loads_all_tracks(monkeypatch):
    class FakeYTMusic:
        def get_playlist(self, playlist_id, limit):
            assert playlist_id == "PL1234567890"
            assert limit is None
            return {
                "title": "Road Trip",
                "author": {"name": "Musicify"},
                "trackCount": 2,
                "thumbnails": [{"url": "https://example.test/playlist.jpg"}],
                "tracks": [
                    {"videoId": "ZYXWVUTSRQP", "title": "First Song", "duration": "3:10"},
                    {"videoId": "PQRSTUVWXYZ", "title": "Second Song", "duration": "4:20"},
                ],
            }

    monkeypatch.setattr(routes, "YTMusic", FakeYTMusic)
    app = Flask(__name__, template_folder="../templates")
    app.player = SimpleNamespace()
    app.register_blueprint(local_bp, url_prefix="/local")
    app.register_blueprint(radio_bp, url_prefix="/radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    app.add_url_rule("/favicon.svg", endpoint="favicon", view_func=lambda: "")
    app.add_url_rule(
        "/icons/<icon_name>.svg",
        endpoint="icon_asset",
        view_func=lambda icon_name: "",
    )
    response = app.test_client().get(
        "/youtube/album/Road%20Trip?playlistId=PL1234567890"
    )

    assert response.status_code == 200
    assert b"<title>Road Trip - Musicify Pro</title>" in response.data
    assert b"Playlist \xc2\xb7 Musicify" in response.data
    assert b'id="playAlbumButton"' in response.data
    assert b'data-playlist-id="PL1234567890"' in response.data
    assert b"First Song" in response.data
    assert b"Second Song" in response.data
    assert b"4:20" in response.data


def test_playlist_detail_rejects_invalid_playlist_id(monkeypatch):
    def unexpected_ytmusic():
        raise AssertionError("YT Music should not be called")

    monkeypatch.setattr(routes, "YTMusic", unexpected_ytmusic)
    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    response = app.test_client().get(
        "/youtube/album/Road%20Trip?playlistId=invalid"
    )

    assert response.status_code == 400


def test_artist_metadata_proxies_deezer_results(monkeypatch):
    artist_response = Mock()
    artist_response.json.return_value = {
        "total": 18,
        "data": [{
            "id": 416239,
            "picture_medium": "https://cdn.example/artist.jpg",
            "nb_fan": 9575705,
        }]
    }
    deezer_get = Mock(return_value=artist_response)
    monkeypatch.setattr(routes.requests, "get", deezer_get)

    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    response = app.test_client().get(
        "/youtube/artist_metadata?name=Imagine%20Dragons"
    )

    assert response.status_code == 200
    assert response.json == {
        "picture_medium": "https://cdn.example/artist.jpg",
        "nb_fans": 9575705,
        "total": 18,
    }
    assert deezer_get.call_args_list[0].kwargs["params"] == {
        "q": "Imagine Dragons",
        "limit": 1,
    }
    deezer_get.assert_called_once()


def test_enqueue_reports_radio_ownership_before_resolving_song(monkeypatch):
    app = Flask(__name__)
    app.playback = SimpleNamespace(owner="radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    def enqueue_youtube_result(*args, **kwargs):
        raise AssertionError("A song should not be resolved before takeover.")

    monkeypatch.setattr(
        routes.YTService,
        "enqueue_youtube_result",
        staticmethod(enqueue_youtube_result),
    )

    response = app.test_client().post(
        "/youtube/enqueue",
        json={"title": "Test Song", "videoId": "test-video"},
    )

    assert response.status_code == 403
    assert response.json["owner"] == "radio"


def test_search_falls_back_to_video_and_playlist_ids(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    monkeypatch.setattr(
        routes.YTService,
        "get_youtube_search_results",
        staticmethod(lambda query, max_results: ({"items": []}, 200)),
    )
    monkeypatch.setattr(
        routes.YTService,
        "get_youtube_id_metadata",
        staticmethod(lambda video_id, playlist_id: [
            {"kind": "video", "title": "Video title", "thumbnail": "/video.jpg", "videoId": video_id},
            {"kind": "playlist", "title": "Playlist title", "thumbnail": "/playlist.jpg", "playlistId": playlist_id},
        ]),
    )

    response = app.test_client().post(
        "/youtube/search",
        data={
            "query": (
                "https://music.youtube.com/watch?v=2pQKqQ9sG50"
                "&list=OLAK5uy_mjNB8hu_s5goDncwoopQoSRXjmRjEPq54"
            )
        },
    )

    assert response.status_code == 200
    assert [item["title"] for item in response.json] == ["Video title", "Playlist title"]
    assert [(item["kind"], item.get("videoId"), item.get("playlistId"))
            for item in response.json] == [
        ("video", "2pQKqQ9sG50", None),
        ("playlist", None, "OLAK5uy_mjNB8hu_s5goDncwoopQoSRXjmRjEPq54"),
    ]


def test_search_falls_back_to_playlist_id_without_video(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    monkeypatch.setattr(
        routes.YTService,
        "get_youtube_search_results",
        staticmethod(lambda query, max_results: ({"items": []}, 200)),
    )
    monkeypatch.setattr(
        routes.YTService,
        "get_youtube_id_metadata",
        staticmethod(lambda video_id, playlist_id: [
            {"kind": "playlist", "title": "Playlist title", "thumbnail": "/playlist.jpg", "playlistId": playlist_id},
        ]),
    )

    response = app.test_client().post(
        "/youtube/search",
        data={"query": "https://www.youtube.com/playlist?list=PLxCzCOWd7aiFAN6I8CuViBuCdJgiOkT2Y"},
    )

    assert response.status_code == 200
    assert len(response.json) == 1
    assert response.json[0]["kind"] == "playlist"
    assert response.json[0]["playlistId"] == "PLxCzCOWd7aiFAN6I8CuViBuCdJgiOkT2Y"


def test_search_uses_ytmusic_metadata(monkeypatch):
    class FakeYTMusic:
        def search(self, query):
            assert query == "Blinding Lights"
            return [
                {
                    "artist": "The Artist",
                    "category": "Artists",
                    "resultType": "artist",
                    "browseId": "UC1234567890123456789012",
                    "thumbnails": [{"url": "/artist.jpg"}],
                },
                {
                    "title": "The Playlist",
                    "category": "Community playlists",
                    "resultType": "playlist",
                    "playlistId": "PL12345678901234567890",
                    "thumbnails": [{"url": "/playlist.jpg"}],
                },
                {
                    "title": "Official Video",
                    "category": "Videos",
                    "resultType": "video",
                    "videoId": "12345678901",
                    "thumbnails": [{"url": "/video.jpg"}],
                },
                {
                    "title": "After Hours",
                    "category": "Albums",
                    "resultType": "album",
                    "browseId": "MPREb_after_hours",
                    "artists": [{"name": "The Weeknd"}],
                    "year": "2020",
                    "thumbnails": [{"url": "/album.jpg"}],
                },
                {
                    "title": "Blinding Lights",
                    "category": "Songs",
                    "resultType": "song",
                    "artists": [{"name": "The Weeknd"}],
                    "album": {"name": "After Hours", "id": "MPREb_after_hours"},
                    "videoId": "abcdefghijk",
                    "duration": "3:20",
                    "views": "1.2M views",
                    "thumbnails": [{"url": "/song.jpg"}],
                },
                {
                    "title": "Top result",
                    "category": "Top result",
                    "resultType": "song",
                    "videoId": "zyxwvutsrqp",
                    "thumbnails": [{"url": "/top.jpg"}],
                },
            ]

    monkeypatch.setattr(yt_service, "YTMusic", FakeYTMusic)
    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    response = app.test_client().post(
        "/youtube/search",
        data={"query": "Blinding Lights"},
    )

    assert response.status_code == 200
    assert [item["title"] for item in response.json] == [
        "Top result",
        "Blinding Lights",
        "After Hours",
        "Official Video",
        "The Playlist",
        "The Artist",
    ]
    assert [item["kind"] for item in response.json] == [
        "video", "video", "album", "video", "playlist", "artist",
    ]
    assert response.json[2]["artists"] == [{"name": "The Weeknd"}]
    assert response.json[2]["year"] == "2020"
    song = response.json[1]
    assert song["videoId"] == "abcdefghijk"
    assert song["thumbnail"] == "https://img.youtube.com/vi/abcdefghijk/hqdefault.jpg"
    assert song["artists"] == [{"name": "The Weeknd"}]
    assert song["album"] == {"name": "After Hours", "id": "MPREb_after_hours"}
    assert song["duration"] == "3:20"
    assert song["views"] == "1.2M views"


def test_ytmusic_track_uses_video_id_thumbnail():
    track = routes._ytmusic_track({
        "videoId": "abcdefghijk",
        "title": "Track",
        "thumbnails": [{"url": "/ytmusic-thumbnail.jpg"}],
    })

    assert track["thumbnail"] == "https://img.youtube.com/vi/abcdefghijk/hqdefault.jpg"


def test_search_uses_youtube_api_when_ytmusic_fails(monkeypatch):
    class BrokenYTMusic:
        def search(self, query):
            raise RuntimeError("YT Music unavailable")

    class FakeResponse:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {
                "items": [{
                    "id": {"videoId": "abcdefghijk"},
                    "snippet": {
                        "title": "Fallback song",
                        "thumbnails": {"high": {"url": "/fallback.jpg"}},
                        "channelTitle": "Fallback artist",
                    },
                }]
            }

    monkeypatch.setattr(yt_service, "YTMusic", BrokenYTMusic)
    monkeypatch.setattr(yt_service, "YOUTUBE_API_KEYS", ["fallback-key"])
    monkeypatch.setattr(yt_service.requests, "get", lambda *args, **kwargs: FakeResponse())

    result, status = yt_service.YTService.get_youtube_search_results("Fallback song")

    assert status == 200
    assert result["items"][0]["snippet"]["title"] == "Fallback song"


def test_search_more_uses_youtube_api_page_and_maps_results(monkeypatch):
    calls = []

    def search_youtube(query, max_results, page_token):
        calls.append((query, max_results, page_token))
        return {
            "items": [{
                "id": {"videoId": "abcdefghijk"},
                "snippet": {
                    "title": "More song",
                    "thumbnails": {"high": {"url": "/more.jpg"}},
                    "channelTitle": "Artist",
                },
            }],
            "nextPageToken": "next-page",
        }, 200

    monkeypatch.setattr(
        routes.YTService,
        "get_youtube_data_api_search_results",
        staticmethod(search_youtube),
    )
    app = Flask(__name__)
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    response = app.test_client().post(
        "/youtube/search/more",
        json={"query": "More song", "pageToken": "current-page"},
    )

    assert response.status_code == 200
    assert calls == [("More song", 12, "current-page")]
    assert response.json == {
        "results": [{
            "kind": "video",
            "title": "More song",
            "thumbnail": "/more.jpg",
            "videoId": "abcdefghijk",
            "channel": "Artist",
            "resultType": "video",
            "category": "Videos",
        }],
        "nextPageToken": "next-page",
    }


def test_youtube_data_api_search_bypasses_ytmusic_and_uses_page_token(monkeypatch):
    class UnexpectedYTMusic:
        def search(self, query):
            raise AssertionError("This search must bypass YT Music.")

    class FakeResponse:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"items": [], "nextPageToken": "next-page"}

    monkeypatch.setattr(yt_service, "YTMusic", UnexpectedYTMusic)
    monkeypatch.setattr(yt_service, "YOUTUBE_API_KEYS", ["api-key"])
    calls = []

    def get(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResponse()

    monkeypatch.setattr(yt_service.requests, "get", get)

    result, status = yt_service.YTService.get_youtube_data_api_search_results(
        "More song",
        page_token="current-page",
    )

    assert status == 200
    assert result["nextPageToken"] == "next-page"
    assert calls[0][1]["params"]["pageToken"] == "current-page"


def test_auto_pick_ignores_non_video_search_categories(monkeypatch):
    results = [
        {
            "id": {},
            "snippet": {"title": "Artist profile"},
        },
        {
            "id": {"videoId": "abcdefghijk"},
            "snippet": {
                "title": "A song",
                "thumbnails": {"high": {"url": "/song.jpg"}},
                "channelTitle": "Artist",
            },
        },
    ]
    monkeypatch.setattr(
        yt_service.YTService,
        "get_youtube_search_results",
        staticmethod(lambda query, max_results: ({"items": results}, 200)),
    )
    monkeypatch.setattr(yt_service, "is_blacklisted_rick_roll", lambda *_args: False)

    assert yt_service.YTService.auto_pick_song("A song") == {
        "title": "A song",
        "thumbnail": "/song.jpg",
        "videoId": "abcdefghijk",
        "channel": "Artist",
    }


def test_enqueue_youtube_playlist_expands_entries_with_yt_dlp(monkeypatch):
    app = Flask(__name__)
    playback = Mock()
    playback.enqueue_many.return_value = True
    app.playback = playback

    class FakeYoutubeDL:
        def __init__(self, options):
            assert options["extract_flat"] == "in_playlist"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download):
            assert url == "https://www.youtube.com/playlist?list=PL1234567890"
            assert download is False
            return {
                "entries": [
                    {"id": "abcdefghijk", "title": "First track"},
                    {"url": "https://music.youtube.com/watch?v=12345678901", "title": "Second track"},
                ]
            }

    monkeypatch.setattr(yt_service, "YoutubeDL", FakeYoutubeDL)

    with app.app_context():
        assert yt_service.YTService.enqueue_youtube_playlist(
            "PL1234567890",
            record_history=False,
        )

    playback.enqueue_many.assert_called_once_with(
        "youtube",
        [
            {
                "title": "First track",
                "thumbnail": "https://img.youtube.com/vi/abcdefghijk/hqdefault.jpg",
                "url": None,
                "source_url": "https://www.youtube.com/watch?v=abcdefghijk",
                "videoId": "abcdefghijk",
                "record_history": False,
            },
            {
                "title": "Second track",
                "thumbnail": "https://img.youtube.com/vi/12345678901/hqdefault.jpg",
                "url": None,
                "source_url": "https://www.youtube.com/watch?v=12345678901",
                "videoId": "12345678901",
                "record_history": False,
            },
        ],
    )


def test_enqueue_playlist_respects_playback_owner(monkeypatch):
    app = Flask(__name__)
    app.playback = SimpleNamespace(owner="radio")
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    def enqueue_playlist(*args, **kwargs):
        raise AssertionError("A playlist should not be resolved before takeover.")

    monkeypatch.setattr(
        routes.YTService,
        "enqueue_youtube_playlist",
        staticmethod(enqueue_playlist),
    )

    response = app.test_client().post(
        "/youtube/enqueue_playlist",
        json={"playlistId": "PL1234567890"},
    )

    assert response.status_code == 403
    assert response.json["owner"] == "radio"


def test_enqueue_collection_batches_all_playlist_tracks(monkeypatch):
    class FakeYTMusic:
        def get_playlist(self, playlist_id, limit):
            assert playlist_id == "PL1234567890"
            assert limit is None
            return {
                "tracks": [
                    {"videoId": "ZYXWVUTSRQP", "title": "First Song"},
                    {"videoId": "PQRSTUVWXYZ", "title": "Second Song"},
                    {"title": "Unavailable track"},
                ]
            }

    playback = SimpleNamespace(
        owner="youtube",
        enqueue_many=Mock(return_value=True),
    )
    app = Flask(__name__)
    app.playback = playback
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")
    monkeypatch.setattr(routes, "YTMusic", FakeYTMusic)

    response = app.test_client().post(
        "/youtube/enqueue_collection_incognito",
        json={"playlistId": "PL1234567890"},
    )

    assert response.status_code == 200
    assert response.json == {"status": "queued", "count": 2}
    playback.enqueue_many.assert_called_once_with("youtube", [
        {
            "title": "First Song",
            "thumbnail": "https://img.youtube.com/vi/ZYXWVUTSRQP/hqdefault.jpg",
            "url": None,
            "source_url": "https://www.youtube.com/watch?v=ZYXWVUTSRQP",
            "videoId": "ZYXWVUTSRQP",
            "record_history": False,
        },
        {
            "title": "Second Song",
            "thumbnail": "https://img.youtube.com/vi/PQRSTUVWXYZ/hqdefault.jpg",
            "url": None,
            "source_url": "https://www.youtube.com/watch?v=PQRSTUVWXYZ",
            "videoId": "PQRSTUVWXYZ",
            "record_history": False,
        },
    ])


def test_enqueue_collection_rejects_invalid_id_before_loading(monkeypatch):
    app = Flask(__name__)
    app.playback = SimpleNamespace(owner="youtube", enqueue_many=Mock())
    app.register_blueprint(routes.youtube_bp, url_prefix="/youtube")

    def unexpected_ytmusic():
        raise AssertionError("YT Music should not be called for an invalid ID")

    monkeypatch.setattr(routes, "YTMusic", unexpected_ytmusic)
    response = app.test_client().post(
        "/youtube/enqueue_collection",
        json={"browseId": "not-an-album"},
    )

    assert response.status_code == 400
    app.playback.enqueue_many.assert_not_called()
