import xml.etree.ElementTree as ET

import app as musicify_app


def test_root_redirect_preserves_tv_query_parameter(monkeypatch):
    class FakePlayer:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(musicify_app, "setup_logging", lambda: None)
    monkeypatch.setattr(musicify_app, "LyricsService", lambda **_kwargs: object())
    monkeypatch.setattr(musicify_app, "QueuePlayer", FakePlayer)
    monkeypatch.setattr(musicify_app, "FFmpegService", lambda: object())
    monkeypatch.setattr(
        musicify_app,
        "BoseSoundTouchWorker",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        musicify_app,
        "initialize_radio_playback",
        lambda _app: None,
    )

    response = musicify_app.create_app().test_client().get(
        "/?tv&openModal=1&playOnDevice"
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/youtube/?tv&openModal=1&playOnDevice"
    )


def test_root_redirect_preserves_tvm_query_parameter(monkeypatch):
    class FakePlayer:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(musicify_app, "setup_logging", lambda: None)
    monkeypatch.setattr(musicify_app, "LyricsService", lambda **_kwargs: object())
    monkeypatch.setattr(musicify_app, "QueuePlayer", FakePlayer)
    monkeypatch.setattr(musicify_app, "FFmpegService", lambda: object())
    monkeypatch.setattr(
        musicify_app,
        "BoseSoundTouchWorker",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        musicify_app,
        "initialize_radio_playback",
        lambda _app: None,
    )

    response = musicify_app.create_app().test_client().get("/?tvm")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/youtube/?tvm")


def test_icon_fragments_are_served_as_complete_svg_documents(monkeypatch):
    class FakePlayer:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(musicify_app, "setup_logging", lambda: None)
    monkeypatch.setattr(musicify_app, "LyricsService", lambda **_kwargs: object())
    monkeypatch.setattr(musicify_app, "QueuePlayer", FakePlayer)
    monkeypatch.setattr(musicify_app, "FFmpegService", lambda: object())
    monkeypatch.setattr(
        musicify_app,
        "BoseSoundTouchWorker",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        musicify_app,
        "initialize_radio_playback",
        lambda _app: None,
    )
    client = musicify_app.create_app().test_client()

    for icon_name in musicify_app.ICON_ATTRIBUTES:
        response = client.get(f"/icons/{icon_name}.svg")
        assert response.status_code == 200
        assert response.mimetype == "image/svg+xml"
        assert ET.fromstring(response.data).tag.endswith("svg")

    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/icons/not-an-icon.svg").status_code == 404
