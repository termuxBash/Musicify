from types import SimpleNamespace

from flask import Flask, jsonify

import core.stats as stats_module
from core.stats import stats_bp


class FakePlayback:
    def __init__(self):
        self.removed_indexes = []
        self.front_indexes = []
        self.reordered_indexes = []

    def remove_from_queue(self, index):
        self.removed_indexes.append(index)
        return {"title": "Queued song"}

    def move_to_front(self, index):
        self.front_indexes.append(index)
        return True

    def move_in_queue(self, source_index, target_index):
        self.reordered_indexes.append((source_index, target_index))
        return True


def create_queue_app():
    app = Flask(__name__)
    app.playback = FakePlayback()
    app.register_blueprint(stats_bp)
    return app


def test_queue_mutations_read_indexes_from_json_body():
    app = create_queue_app()
    client = app.test_client()

    response = client.post("/remove_from_queue", json={"index": 2})
    assert response.status_code == 200
    assert response.json == {"status": "removed", "title": "Queued song"}

    response = client.post("/play_next", json={"index": 3})
    assert response.status_code == 200
    assert response.json == {"status": "moved"}

    response = client.post(
        "/reorder_queue",
        json={"source_index": 1, "target_index": 4},
    )
    assert response.status_code == 200
    assert response.json == {"status": "reordered"}

    assert app.playback.removed_indexes == [2]
    assert app.playback.front_indexes == [3]
    assert app.playback.reordered_indexes == [(1, 4)]


def test_stats_only_returns_public_queue_and_now_playing_metadata(monkeypatch):
    app = Flask(__name__)
    player_status = {
        "queue": [{
            "title": "Queued song",
            "thumbnail": "https://example.com/thumb.jpg",
            "videoId": "video-123",
            "url": "https://googlevideo.example/secret-stream",
            "source_url": "https://youtube.example/watch?v=video-123",
            "video_url": "https://googlevideo.example/queued-video",
            "stream_headers": {"User-Agent": "secret-agent"},
            "cache_path": "/private/cache/song.m4a",
            "_precache_status": "ready",
        }],
        "current_song": {
            "title": "Current song",
            "thumbnail": "https://example.com/current.jpg",
            "videoId": "video-456",
            "url": "https://googlevideo.example/current-secret",
            "source_url": "https://youtube.example/watch?v=video-456",
            "video_url": "https://googlevideo.example/current-video",
            "stream_headers": {"Referer": "https://youtube.example/"},
            "cache_path": "/private/cache/current.m4a",
        },
        "playing": True,
        "autoplay_enabled": False,
        "playback_elapsed": 12,
        "current_duration": 180,
        "playback_remaining": 168,
    }
    app.player = SimpleNamespace(status=lambda: player_status)
    app.playback = SimpleNamespace(owner="youtube")
    app.lyrics_service = SimpleNamespace(
        enabled=False,
        song_start_time=None,
        reset=lambda *args, **kwargs: None,
        get_lyrics_state=lambda *args, **kwargs: {},
    )
    app.incogni_mode = False
    app.last_known_title = None
    app.register_blueprint(stats_bp)
    bose_status = {"volume": 30, "is_on": True, "power_state": "on"}
    monkeypatch.setattr(
        stats_module,
        "get_status",
        lambda: jsonify(bose_status),
    )

    client = app.test_client()
    response = client.get("/stats")

    assert response.status_code == 200
    assert response.json["queue"] == [{
        "title": "Queued song",
        "thumbnail": "https://example.com/thumb.jpg",
        "videoId": "video-123",
        "_precache_status": "ready",
    }]
    assert response.json["now_playing"] == {
        "title": "Current song",
        "thumbnail": "https://example.com/current.jpg",
        "videoId": "video-456",
        "video_url": "https://googlevideo.example/current-video",
    }
    stats_hash = response.json["stats_hash"]

    unchanged_response = client.get("/stats", query_string={"statshash": stats_hash})

    assert unchanged_response.status_code == 200
    assert unchanged_response.json["stats_hash"] == stats_hash
    assert unchanged_response.json["cpu"] is not None
    assert unchanged_response.json["playback_elapsed"] == 12
    assert "queue" not in unchanged_response.json
    assert "now_playing" not in unchanged_response.json
    assert "volume" not in unchanged_response.json

    bose_status["volume"] = 31
    changed_response = client.get("/stats", query_string={"statshash": stats_hash})

    assert changed_response.status_code == 200
    assert changed_response.json["stats_hash"] != stats_hash
    assert changed_response.json["volume"] == 31
    assert changed_response.json["queue"] == response.json["queue"]
    assert changed_response.json["now_playing"] == response.json["now_playing"]


def test_queue_mutations_reject_missing_or_invalid_indexes():
    client = create_queue_app().test_client()

    assert client.post("/remove_from_queue", json={}).status_code == 400
    assert client.post("/play_next", json={"index": -1}).status_code == 400
    assert client.post(
        "/reorder_queue",
        json={"source_index": True, "target_index": 0},
    ).status_code == 400

