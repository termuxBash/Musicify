import datetime

from flask import Flask

from apps.yt.routes import youtube_bp
from core import history_db
from services import song_of_the_day_service


def _wikidata_binding(qid, title, artist, genre=""):
    return {
        "song": {"value": f"http://www.wikidata.org/entity/{qid}"},
        "songLabel": {"value": title},
        "artistName": {"value": artist},
        "albumName": {"value": ""},
        "genres": {"value": genre},
        "releaseDate": {"value": "2001-12-21T00:00:00Z"},
    }


def test_fetch_songs_by_month_day_parses_wikidata_and_writes_json(tmp_path, monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": {"bindings": [
                _wikidata_binding("Q123", "Test Song", "Test Artist", "Rock, Pop")
            ]}}

    def fake_get(url, *, params, headers, timeout):
        assert url == song_of_the_day_service.WDQS_ENDPOINT
        assert "MONTH(?date) = 12 && DAY(?date) = 21" in params["query"]
        assert "wdt:P175 ?artist" in params["query"]
        assert "LIMIT 7" in params["query"]
        assert headers["Accept"] == "application/sparql-results+json"
        assert timeout == 30
        return FakeResponse()

    monkeypatch.setattr(song_of_the_day_service.requests, "get", fake_get)
    output_path = tmp_path / "song-of-the-day.json"

    payload = song_of_the_day_service.fetch_songs_by_month_day(
        datetime.date(2026, 12, 21),
        limit=7,
        output_path=str(output_path),
    )

    assert payload["date"] == "2026-12-21"
    assert payload["month_day"] == "12-21"
    assert payload["song_of_the_day"]["song_qid"] == "Q123"
    assert payload["tracks"][0]["genres"] == ["Rock", "Pop"]
    assert '"title": "Test Song"' in output_path.read_text(encoding="utf-8")


def test_song_label_qid_is_resolved_to_a_human_readable_label(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "entities": {
                    "Q106831210": {
                        "labels": {"en": {"value": "A Real Song Name"}}
                    }
                }
            }

    def fake_get(url, *, params, headers, timeout):
        assert url == song_of_the_day_service.WIKIDATA_API_ENDPOINT
        assert params["ids"] == "Q106831210"
        assert params["props"] == "labels"
        assert headers["User-Agent"].startswith("Musicify/")
        assert timeout == 30
        return FakeResponse()

    monkeypatch.setattr(song_of_the_day_service.requests, "get", fake_get)
    tracks = [{
        "song_qid": "Q106831210",
        "title": "Q106831210",
        "artist": "Example Artist",
    }]

    song_of_the_day_service._resolve_missing_song_labels(tracks, timeout=30)

    assert tracks[0]["title"] == "A Real Song Name"


def test_daily_pick_is_stable_across_years_for_the_same_month_day(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": {"bindings": [
                _wikidata_binding("Q001", "First Song", "First Artist"),
                _wikidata_binding("Q002", "Second Song", "Second Artist"),
                _wikidata_binding("Q003", "Third Song", "Third Artist"),
            ]}}

    queries = []

    def fake_get(url, *, params, headers, timeout):
        assert url == song_of_the_day_service.WDQS_ENDPOINT
        queries.append(params["query"])
        assert headers["Accept"] == "application/sparql-results+json"
        assert timeout == 30
        return FakeResponse()

    monkeypatch.setattr(song_of_the_day_service.requests, "get", fake_get)

    first_year = song_of_the_day_service.fetch_songs_by_month_day("2025-12-21")
    second_year = song_of_the_day_service.fetch_songs_by_month_day("2026-12-21")

    assert first_year["song_of_the_day"]["song_qid"] == second_year["song_of_the_day"]["song_qid"]
    assert first_year["month_day"] == second_year["month_day"] == "12-21"
    assert all("MONTH(?date) = 12 && DAY(?date) = 21" in query for query in queries)


def test_song_of_the_day_prefers_history_and_returns_playable_recommendations(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.set_active_table("history")
    history_db.add_entry("history", "Favorite Track", "ZYXWVUTSRQP", number_of_listens=4)
    history_db.upsert_song(
        "ZYXWVUTSRQP",
        "Favorite Track",
        track_name="Favorite Track",
        artist_name="Favorite Artist",
        tags=["indie"],
    )

    bindings = [
        _wikidata_binding("Q001", "Unfamiliar Song", "Unfamiliar Artist", "Indie"),
        _wikidata_binding("Q002", "Favorite Artist Song", "Favorite Artist", "Jazz"),
        _wikidata_binding("Q003", "Jazz Song", "Jazz Artist", "Jazz"),
        _wikidata_binding("Q004", "Another Song", "Another Artist", "Indie"),
        _wikidata_binding("Q005", "Fifth Song", "Fifth Artist", "Pop"),
        _wikidata_binding("Q006", "Sixth Song", "Sixth Artist", "Rock"),
    ]

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": {"bindings": bindings}}

    def fake_get(url, *, params, headers, timeout):
        assert url == song_of_the_day_service.WDQS_ENDPOINT
        assert "MONTH(?date)" in params["query"]
        assert headers["Accept"] == "application/sparql-results+json"
        assert timeout == 30
        return FakeResponse()

    monkeypatch.setattr(song_of_the_day_service.requests, "get", fake_get)

    class FakeYTMusic:
        def search(self, query, *, filter, limit):
            assert filter == "songs"
            assert limit == 10
            matching_track = next(
                track for track in bindings if track["songLabel"]["value"] in query
            )
            matching_title = matching_track["songLabel"]["value"]
            matching_artist = matching_track["artistName"]["value"]
            video_id = {
                "Favorite Artist Song": "abcdefghijk",
                "Unfamiliar Song": "12345678901",
                "Jazz Song": "PQRSTUVWXYZ",
                "Another Song": "MNBVCXZLKJH",
                "Fifth Song": "ABCDEFGH123",
                "Sixth Song": "12345ABCDEF",
            }[matching_title]
            assert filter == "songs"
            assert limit == 10
            return [{
                "videoId": video_id,
                "title": matching_title,
                "artists": [{"name": matching_artist}],
                "duration": "3:20",
            }]

    monkeypatch.setattr(song_of_the_day_service, "YTMusic", FakeYTMusic)
    app = Flask(__name__)
    app.register_blueprint(youtube_bp, url_prefix="/youtube")

    response = app.test_client().get("/youtube/song_of_the_day")

    assert response.status_code == 200
    data = response.get_json()
    assert data["personalized"] is True
    assert data["song_of_the_day"]["artist"] == "Favorite Artist"
    assert data["song_of_the_day"]["videoId"] == "abcdefghijk"
    assert len(data["recommendations"]) == 5
    assert data["recommendations"][1]["title"] == "Unfamiliar Song"
    assert data["recommendations"][2]["title"] == "Another Song"


def test_song_of_the_day_route_accepts_a_month_day_without_a_year(monkeypatch):
    received_dates = []

    def get_song_of_the_day(target_date=None):
        received_dates.append(target_date)
        return {"month_day": target_date.strftime("%m-%d")}

    monkeypatch.setattr(
        song_of_the_day_service,
        "get_song_of_the_day",
        get_song_of_the_day,
    )
    app = Flask(__name__)
    app.register_blueprint(youtube_bp, url_prefix="/youtube")

    response = app.test_client().get("/youtube/song_of_the_day?month_day=02-29")

    assert response.status_code == 200
    assert response.get_json()["month_day"] == "02-29"
    assert received_dates == [datetime.date(2000, 2, 29)]


def test_song_of_the_day_route_rejects_invalid_month_day(monkeypatch):
    def unexpected_call(target_date=None):
        raise AssertionError(f"invalid input unexpectedly called service with {target_date!r}")

    monkeypatch.setattr(
        song_of_the_day_service,
        "get_song_of_the_day",
        unexpected_call,
    )
    app = Flask(__name__)
    app.register_blueprint(youtube_bp, url_prefix="/youtube")

    response = app.test_client().get("/youtube/song_of_the_day?month_day=02-30")

    assert response.status_code == 400
    assert response.get_json()["error"] == "Choose a valid month and day."


def test_youtube_lookup_rejects_a_result_when_artist_does_not_match():
    class FakeYTMusic:
        def search(self, query, *, filter, limit):
            assert query == "Expected Artist Same Song"
            assert filter == "songs"
            assert limit == 10
            return [{
                "videoId": "abcdefghijk",
                "title": "Same Song",
                "artists": [{"name": "Different Artist"}],
            }]

    result = song_of_the_day_service._ytmusic_track(
        {"title": "Same Song", "artist": "Expected Artist"},
        FakeYTMusic(),
    )

    assert result is None


def test_youtube_title_does_not_replace_wikidata_song_label():
    class FakeYTMusic:
        def search(self, query, *, filter, limit):
            assert query == "Expected Artist Wikidata Song Label"
            assert filter == "songs"
            assert limit == 10
            return [{
                "videoId": "abcdefghijk",
                "title": "Alternative YouTube Title",
                "artists": [{"name": "Expected Artist"}],
            }]

    result = song_of_the_day_service._ytmusic_track(
        {"title": "Wikidata Song Label", "artist": "Expected Artist"},
        FakeYTMusic(),
    )

    assert result["title"] == "Wikidata Song Label"


def test_youtube_lookup_finds_artist_match_and_displays_wikidata_artist():
    class FakeYTMusic:
        def search(self, query, *, filter, limit):
            assert query == "Adele Hello"
            assert filter == "songs"
            assert limit == 10
            wrong_artist_results = [
                {
                    "videoId": f"{index:011d}",
                    "title": "Hello",
                    "artists": [{"name": "Stella Mwangi"}],
                }
                for index in range(5)
            ]
            return wrong_artist_results + [
                {
                    "videoId": "abcdefghijk",
                    "title": "Hello - Live",
                    "artists": [{"name": "Adele"}],
                },
            ]

    result = song_of_the_day_service._ytmusic_track(
        {"title": "Hello", "artist": "Adele"},
        FakeYTMusic(),
    )

    assert result["videoId"] == "abcdefghijk"
    assert result["artists"] == [{"name": "Adele"}]


def test_youtube_lookup_displays_the_wikidata_primary_artist_for_known_songs():
    tracks = [
        ("Usseewa", "Ado", "Genry Taylord"),
        ("Money", "Lisa", "Ronika"),
        ("Hello", "Adele", "SHINee"),
    ]

    for title, primary_artist, wrong_artist in tracks:
        class FakeYTMusic:
            def search(self, query, *, filter, limit):
                assert query == f"{primary_artist} {title}"
                assert filter == "songs"
                assert limit == 10
                return [
                    {
                        "videoId": "abcdefghijk",
                        "title": title,
                        "artists": [{"name": wrong_artist}],
                    },
                    {
                        "videoId": "Z2345678901",
                        "title": title,
                        "artists": [{"name": primary_artist}],
                    },
                ]

        result = song_of_the_day_service._ytmusic_track(
            {"title": title, "artist": primary_artist},
            FakeYTMusic(),
        )

        assert result["artists"] == [{"name": primary_artist}]


def test_history_artist_and_tag_preferences_allow_partial_name_matches():
    tracks = [
        {"title": "Recommended", "artist": "The Artist Live", "genres": ["Indie Rock"]},
        {"title": "Unrelated", "artist": "Other", "genres": ["Pop"]},
    ]

    ranked = song_of_the_day_service._rank_tracks(
        tracks,
        {},
        {"the artist": 3},
        {},
        {"indie": 2},
    )

    assert ranked[0]["title"] == "Recommended"


def test_history_preferences_fuzzy_match_all_wikidata_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(history_db, "PLAYLIST_DIR", str(tmp_path))
    history_db.init_db()
    history_db.set_active_table("history")
    history_db.add_entry(
        "history",
        "The Artist - Favorite Song",
        "ZYXWVUTSRQP",
        number_of_listens=6,
    )
    history_db.upsert_song(
        "ZYXWVUTSRQP",
        "The Artist - Favorite Song",
        track_name="Favorite Song",
        album_name="Blue Album",
        tags=["Indie Pop"],
    )

    title_weights, artist_weights, album_weights, tag_weights = (
        song_of_the_day_service._history_preferences()
    )
    ranked = song_of_the_day_service._rank_tracks(
        [
            {"title": "Artist Song", "artist": "The Artist Live", "album": "", "genres": []},
            {"title": "Favorite Song (Remastered)", "artist": "Someone Else", "album": "", "genres": []},
            {"title": "Album Song", "artist": "Someone Else", "album": "Blue Album Deluxe", "genres": []},
            {"title": "Genre Song", "artist": "Someone Else", "album": "", "genres": ["Indie Pop Rock"]},
        ],
        title_weights,
        artist_weights,
        album_weights,
        tag_weights,
    )

    assert [track["title"] for track in ranked] == [
        "Artist Song",
        "Favorite Song (Remastered)",
        "Album Song",
        "Genre Song",
    ]


def test_song_of_the_day_prioritizes_history_matches_and_fills_five(monkeypatch):
    tracks = [
        {"title": "First Song", "artist": "First Artist", "genres": ["Rock"]},
        {"title": "Second Song", "artist": "Second Artist", "genres": ["Pop"]},
        {"title": "Third Song", "artist": "Third Artist", "genres": ["Jazz"]},
        {"title": "Artist Favorite", "artist": "Favorite Artist", "genres": []},
        {"title": "Indie Favorite", "artist": "Indie Band", "genres": ["Indie"]},
    ]
    monkeypatch.setattr(
        song_of_the_day_service,
        "fetch_songs_by_month_day",
        lambda target_date: {
            "date": "2026-12-21",
            "month_day": "12-21",
            "count": len(tracks),
            "tracks": tracks,
        },
    )
    preferences = ({}, {"favorite artist": 5}, {}, {"indie": 3})
    monkeypatch.setattr(
        song_of_the_day_service,
        "_history_preferences",
        lambda: preferences,
    )

    class FakeYTMusic:
        def search(self, query, *, filter, limit):
            track = next(track for track in tracks if track["title"] in query)
            return [{
                "videoId": f"{tracks.index(track):011d}",
                "title": track["title"],
                "artists": [{"name": track["artist"]}],
            }]

    monkeypatch.setattr(song_of_the_day_service, "YTMusic", FakeYTMusic)

    personalized = song_of_the_day_service.get_song_of_the_day("2026-12-21")

    assert [track["title"] for track in personalized["recommendations"]] == [
        "Artist Favorite",
        "Indie Favorite",
        "First Song",
        "Second Song",
        "Third Song",
    ]
    assert personalized["personalized"] is True

    preferences = ({}, {}, {}, {})
    unpersonalized = song_of_the_day_service.get_song_of_the_day("2026-12-21")

    assert [track["title"] for track in unpersonalized["recommendations"]] == [
        "First Song",
        "Second Song",
        "Third Song",
        "Artist Favorite",
        "Indie Favorite",
    ]
    assert unpersonalized["personalized"] is False
