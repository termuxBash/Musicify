from types import SimpleNamespace

import requests

from services import musicbrainz_service


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def _recording(
    recording_id,
    title,
    *,
    artist_id="11111111-1111-4111-8111-111111111111",
    artist="Cher",
):
    return {
        "id": recording_id,
        "title": title,
        "length": "238000",
        "artist-credit": [{
            "name": artist,
            "artist": {"id": artist_id, "name": artist},
        }],
        "releases": [{"title": "Believe"}],
        "tags": [{"name": "pop"}],
    }


def test_search_recordings_uses_musicbrainz_query_and_parses_metadata(monkeypatch):
    def fake_get(url, *, params, headers, timeout):
        assert url == musicbrainz_service.MUSICBRAINZ_RECORDING_URL
        assert params == {
            "query": 'recording:"Miku" AND artist:"Anamanaguchi & Hatsune Miku"',
            "inc": "releases+artist-credits+tags",
            "fmt": "json",
            "limit": 5,
        }
        assert headers["User-Agent"] == musicbrainz_service.MUSICBRAINZ_USER_AGENT
        assert timeout == 10
        return FakeResponse({
            "recordings": [{
                **_recording(
                    "recording-mbid",
                    "Miku",
                    artist_id="22222222-2222-4222-8222-222222222222",
                    artist="Anamanaguchi",
                ),
                "artist-credit": [
                    {
                        "name": "Anamanaguchi",
                        "joinphrase": " & ",
                        "artist": {
                            "id": "22222222-2222-4222-8222-222222222222",
                            "name": "Anamanaguchi",
                        },
                    },
                    {
                        "name": "Hatsune Miku",
                        "artist": {
                            "id": "33333333-3333-4333-8333-333333333333",
                            "name": "Hatsune Miku",
                        },
                    },
                ],
            }],
        })

    monkeypatch.setattr(musicbrainz_service.requests, "get", fake_get)

    assert musicbrainz_service.search_recordings(
        "Miku",
        artist="Anamanaguchi & Hatsune Miku",
        limit=5,
    ) == [{
        "id": "recording-mbid",
        "track_name": "Miku",
        "artist_name": "Anamanaguchi & Hatsune Miku",
        "artist_id": "22222222-2222-4222-8222-222222222222",
        "album_name": "Believe",
        "duration_ms": 238000,
        "tags": ["pop"],
    }]


def test_search_recordings_retries_temporary_musicbrainz_errors(monkeypatch):
    calls = []

    class UnavailableResponse:
        def raise_for_status(self):
            raise requests.HTTPError(
                "503 Service Unavailable",
                response=SimpleNamespace(status_code=503),
            )

    def fake_get(*_args, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            return UnavailableResponse()
        return FakeResponse({"recordings": [_recording("recording-id", "Believe")]})

    monkeypatch.setattr(musicbrainz_service.requests, "get", fake_get)
    monkeypatch.setattr(musicbrainz_service.time, "sleep", lambda _delay: None)

    result = musicbrainz_service.search_recordings("Believe", artist="Cher")

    assert len(calls) == 2
    assert result[0]["artist_name"] == "Cher"


def test_recommendations_return_other_recordings_by_seed_artist(monkeypatch):
    responses = [
        FakeResponse({
            "recordings": [
                _recording("seed-mbid", "Believe"),
            ],
        }),
        FakeResponse({
            "recordings": [
                _recording("seed-mbid", "Believe"),
                _recording("other-mbid", "Strong Enough"),
                _recording("duplicate-mbid", "Strong Enough"),
            ],
        }),
    ]
    calls = []

    def fake_get(_url, *, params, **_kwargs):
        calls.append(params)
        return responses.pop(0)

    monkeypatch.setattr(musicbrainz_service.requests, "get", fake_get)
    monkeypatch.setattr(musicbrainz_service.time, "sleep", lambda _delay: None)

    assert musicbrainz_service.get_recommendations("Cher - Believe") == [
        {"title": "Cher - Strong Enough", "videoId": None},
    ]
    assert calls[0]["query"] == 'recording:"Believe" AND artist:"Cher"'
    assert calls[1]["query"] == "arid:11111111-1111-4111-8111-111111111111"
