import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import requests
from flask import Flask

from core.stats import stats_bp
import core.settings as settings
from services.lyrics_service import (
    LyricsService,
    align_lyrics,
    is_non_english_script,
    parse_synced_lyrics,
    romanize_lyrics,
)


class LyricsServiceTests(unittest.TestCase):
    @patch("core.stats.get_status")
    def test_stats_sends_status_and_lyrics_when_common_hash_changes(self, get_status):
        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.player = SimpleNamespace(status=lambda: {
            "current_song": {
                "title": "Test song",
                "videoId": "test-video",
            },
            "queue": [],
            "playing": True,
            "autoplay_enabled": False,
            "playback_elapsed": 5,
            "current_duration": 30,
        })
        app.playback = SimpleNamespace(owner="youtube")
        lyrics_lines = [{"time": 1.0, "text": "First line"}]
        app.lyrics_service = SimpleNamespace(
            enabled=True,
            song_start_time=100,
            reset=lambda *args, **kwargs: None,
            get_lyrics_state=lambda source="online": {
                "lyrics": lyrics_lines,
                "current_lyric_index": 0,
                "current_lyric": "First line",
                "lyrics_source": "LRCLIB",
                "lyrics_offset_ms": 0,
                "lyrics_offset_online_ms": 0,
                "lyrics_offset_local_ms": 0,
                "lyrics_effort": "LRCLIB",
            },
        )
        app.incogni_mode = False
        app.last_known_title = None
        get_status.return_value = SimpleNamespace(
            get_json=lambda: {"volume": 0, "is_on": False, "power_state": "off"}
        )

        client = app.test_client()
        first_response = client.get("/stats")

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(
            first_response.json["lyrics"],
            [{"time": 1.0, "text": "First line"}],
        )
        stats_hash = first_response.json["stats_hash"]
        self.assertIsInstance(stats_hash, str)
        self.assertEqual(len(stats_hash), 32)
        self.assertNotIn("lyrics_hash", first_response.json)

        unchanged_response = client.get("/stats", query_string={"statshash": stats_hash})

        self.assertEqual(unchanged_response.status_code, 200)
        self.assertEqual(unchanged_response.json["stats_hash"], stats_hash)
        self.assertNotIn("lyrics", unchanged_response.json)
        self.assertEqual(unchanged_response.json["current_lyric"], "First line")
        self.assertNotIn("now_playing", unchanged_response.json)

        lyrics_lines[:] = [{"time": 1.0, "text": "Updated Gemini line"}]
        changed_response = client.get("/stats", query_string={"statshash": stats_hash})

        self.assertNotEqual(changed_response.json["stats_hash"], stats_hash)
        self.assertEqual(
            changed_response.json["lyrics"],
            [{"time": 1.0, "text": "Updated Gemini line"}],
        )
        self.assertEqual(changed_response.json["now_playing"]["title"], "Test song")

    @patch("core.stats.get_status")
    def test_stats_hides_lyrics_in_radio_mode_without_disabling_preference(self, get_status):
        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.player = SimpleNamespace(status=lambda: {
            "current_song": None,
            "queue": [],
            "playing": False,
            "autoplay_enabled": False,
        })
        app.playback = SimpleNamespace(owner="radio")
        app.lyrics_service = LyricsService(enabled=True)
        app.lyrics_service.current_lyrics = [(1.0, "Previous track lyric")]
        app.lyrics_service.song_start_time = 100
        app.incogni_mode = False
        app.last_known_title = None
        get_status.return_value = SimpleNamespace(
            get_json=lambda: {"volume": 0, "is_on": False, "power_state": "off"}
        )

        response = app.test_client().get("/stats")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["show_lyrics"])
        self.assertEqual(response.json["lyrics"], [])
        self.assertEqual(response.json["current_lyric"], "")
        self.assertTrue(app.lyrics_service.enabled)

    @patch("core.stats.get_status")
    def test_stats_caps_local_lyrics_effort_without_changing_preference(self, get_status):
        class FakeLyricsService:
            enabled = True
            song_start_time = None
            lyrics_effort = "GEMINI"

            def reset(
                self,
                title,
                max_effort=None,
                local_path=None,
                video_id=None,
                incognito_mode=False,
            ):
                self.reset_args = (
                    title,
                    max_effort,
                    local_path,
                    video_id,
                    incognito_mode,
                )

            def get_lyrics_state(self, source="online"):
                self.offset_source = source
                return {"lyrics_effort": self.lyrics_effort}

        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.player = SimpleNamespace(status=lambda: {
            "current_song": {
                "title": "Local song",
                "url": "/music/local-song.mp3",
            },
            "queue": [],
            "playing": True,
            "autoplay_enabled": False,
        })
        app.playback = SimpleNamespace(owner="local")
        app.lyrics_service = FakeLyricsService()
        app.incogni_mode = True
        app.last_known_title = None
        get_status.return_value = SimpleNamespace(
            get_json=lambda: {"volume": 0, "is_on": False, "power_state": "off"}
        )

        response = app.test_client().get("/stats")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            app.lyrics_service.reset_args,
            ("Local song", "LRCLIB", "/music/local-song.mp3", None, True),
        )
        self.assertEqual(app.lyrics_service.offset_source, "local")
        self.assertEqual(app.lyrics_service.lyrics_effort, "GEMINI")
        self.assertEqual(response.json["lyrics_effort"], "GEMINI")

    @patch("core.stats.update_user_config")
    def test_lyrics_offset_route_updates_independent_runtime_offsets(self, update_config):
        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.lyrics_service = LyricsService(
            enabled=True,
            offset_ms=-3000,
            local_offset_ms=-5000,
        )

        response = app.test_client().post("/lyrics_offset", json={"offset_ms": 1250})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["lyrics_offset_ms"], 1250)
        self.assertEqual(response.json["lyrics_offset_online_ms"], 1250)
        self.assertEqual(app.lyrics_service.offset_ms, 1250)
        self.assertEqual(app.lyrics_service.get_lyrics_state("local")["lyrics_offset_ms"], -5000)
        update_config.assert_called_once_with("lyrics_offset_online_ms", 1250)

        local_response = app.test_client().post(
            "/lyrics_offset",
            json={"offset_ms": 900, "source": "local"},
        )

        self.assertEqual(local_response.status_code, 200)
        self.assertEqual(app.lyrics_service.get_lyrics_state("online")["lyrics_offset_ms"], 1250)
        self.assertEqual(app.lyrics_service.get_lyrics_state("local")["lyrics_offset_ms"], 900)
        update_config.assert_called_with("lyrics_offset_local_ms", 900)

    def test_lyrics_offset_route_rejects_non_integer_values(self):
        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.lyrics_service = LyricsService(enabled=True, offset_ms=-3000)

        response = app.test_client().post("/lyrics_offset", json={"offset_ms": True})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(app.lyrics_service.offset_ms, -3000)

    @patch("core.stats.update_user_config")
    def test_lyrics_effort_route_persists_and_updates_runtime_service(self, update_config):
        app = Flask(__name__)
        app.register_blueprint(stats_bp)
        app.lyrics_service = LyricsService(enabled=True, lyrics_effort="LRCLIB")

        response = app.test_client().post(
            "/lyrics_effort", json={"lyrics_effort": "LYRICA"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["lyrics_effort"], "LYRICA")
        self.assertEqual(app.lyrics_service.lyrics_effort, "LYRICA")
        update_config.assert_called_once_with("lyrics_effort", "LYRICA")

    @patch("services.lyrics_service.romanize_lyrics")
    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.requests.get")
    def test_lrclib_max_effort_caps_lookup_without_changing_preference(
        self, get, resolve_track, romanize
    ):
        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return [{"syncedLyrics": "[00:01.00] Line", "plainLyrics": "Line"}]

        get.return_value = FakeResponse()
        service = LyricsService(lyrics_effort="GEMINI")

        service._load_lyrics(
            "Rick Astley - Never Gonna Give You Up",
            0,
            max_effort="LRCLIB",
        )

        get.assert_called_once()
        romanize.assert_not_called()
        self.assertEqual(service.lyrics_effort, "GEMINI")
        self.assertEqual(service.lyrics_source, "LRCLIB")

    def test_user_config_update_writes_lyrics_settings(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "userconfig.json"
            original_config = settings._user_config
            try:
                settings._user_config = {
                    "lyrics_offset_online_ms": -13000,
                    "lyrics_offset_local_ms": -10000,
                    "lyrics_effort": "GEMINI",
                }
                with patch.object(settings, "USER_CONFIG_PATH", config_path):
                    settings.update_user_config("lyrics_offset_local_ms", 1250)
                    settings.update_user_config("lyrics_effort", "LYRICA")

                self.assertEqual(
                    json.loads(config_path.read_text(encoding="utf-8")),
                    {
                        "lyrics_offset_online_ms": -13000,
                        "lyrics_offset_local_ms": 1250,
                        "lyrics_effort": "LYRICA",
                    },
                )
            finally:
                settings._user_config = original_config

    def test_legacy_config_migrates_offset_to_online_and_local(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "userconfig.json"
            config_path.write_text(
                json.dumps({"lyrics_offset_ms": -2400}),
                encoding="utf-8",
            )
            with patch.object(settings, "USER_CONFIG_PATH", config_path):
                config = settings._read_user_config()

        self.assertEqual(config["lyrics_offset_online_ms"], -2400)
        self.assertEqual(config["lyrics_offset_local_ms"], -2400)

    def test_parse_synced_lyrics_reads_lrc_timestamps(self):
        parsed = parse_synced_lyrics(
            "[00:01.20] First line\n[00:03.5][00:04.25] Second line\n[00:05.00] "
        )

        self.assertEqual(
            parsed,
            [(1.2, "First line"), (3.5, "Second line"), (4.25, "Second line")],
        )

    def test_align_lyrics_uses_lrclib_timestamps(self):
        aligned = align_lyrics(
            "Translated one\nTranslated two",
            "[00:01.00] Source one\n[00:04.00] Source two\n[00:08.00] Source three",
        )

        self.assertEqual(aligned, [(1.0, "Translated one"), (8.0, "Translated two")])

    def test_align_lyrics_preserves_explicit_transformed_timestamps(self):
        aligned = align_lyrics(
            "[00:02.00] Romanized one\n[00:07.50] Romanized two",
            "[00:01.00] Source one\n[00:04.00] Source two\n[00:08.00] Source three",
        )

        self.assertEqual(
            aligned,
            [(2.0, "Romanized one"), (7.5, "Romanized two")],
        )

    def test_align_lyrics_keeps_unsynced_provider_lines(self):
        aligned = align_lyrics("First line\nSecond line", "")

        self.assertEqual(aligned, [(None, "First line"), (None, "Second line")])

    def test_non_english_script_detection_ignores_latin_diacritics(self):
        self.assertFalse(is_non_english_script("Crème brûlée"))
        self.assertTrue(is_non_english_script("こんにちは"))

    def test_lyrics_state_selects_the_active_lrclib_line(self):
        service = LyricsService(enabled=True, offset_ms=0)
        service.current_lyrics = [(1.0, "First line"), (4.0, "Second line")]
        service.song_start_time = 100

        with patch("services.lyrics_service.time.time", return_value=105):
            state = service.get_lyrics_state()

        self.assertEqual(state["current_lyric_index"], 1)
        self.assertEqual(state["current_lyric"], "Second line")
        self.assertEqual(
            state["lyrics"],
            [
                {"time": 1.0, "text": "First line"},
                {"time": 4.0, "text": "Second line"},
            ],
        )
        self.assertEqual(state["lyrics_offset_ms"], 0)

    def test_online_and_local_lyric_offsets_are_applied_independently(self):
        service = LyricsService(enabled=True, offset_ms=0, local_offset_ms=-3000)
        service.current_lyrics = [(1.0, "First line")]
        service.song_start_time = 100

        with patch("services.lyrics_service.time.time", return_value=102):
            online_state = service.get_lyrics_state("online")
            local_state = service.get_lyrics_state("local")

        self.assertEqual(online_state["current_lyric"], "First line")
        self.assertEqual(online_state["lyrics_offset_ms"], 0)
        self.assertEqual(local_state["current_lyric"], "")
        self.assertEqual(local_state["lyrics_offset_ms"], -3000)

    def test_negative_lyrics_offset_delays_highlighting(self):
        service = LyricsService(enabled=True, offset_ms=-3000)
        service.current_lyrics = [(1.0, "First line"), (4.0, "Second line")]
        service.song_start_time = 100

        with patch("services.lyrics_service.time.time", return_value=105):
            state = service.get_lyrics_state()

        self.assertEqual(state["current_lyric_index"], 0)

    def test_positive_lyrics_offset_advances_highlighting(self):
        service = LyricsService(enabled=True, offset_ms=3000)
        service.current_lyrics = [(1.0, "First line"), (4.0, "Second line")]
        service.song_start_time = 100

        with patch("services.lyrics_service.time.time", return_value=105):
            state = service.get_lyrics_state()

        self.assertEqual(state["current_lyric_index"], 1)

    def test_changing_offset_recalculates_the_current_line(self):
        service = LyricsService(enabled=True, offset_ms=0)
        service.current_lyrics = [(1.0, "First line"), (4.0, "Second line")]
        service.song_start_time = 100

        with patch("services.lyrics_service.time.time", return_value=104.5):
            self.assertEqual(service.get_lyrics_state()["current_lyric"], "Second line")
            service.set_offset(-2000)
            self.assertEqual(service.get_lyrics_state()["current_lyric"], "First line")

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_uses_lastfm_names_and_both_lyrics_sources(
        self, get, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse(
                [
                    {
                        "syncedLyrics": "[00:01.00] Original one\n[00:04.00] Original two",
                        "plainLyrics": "Original one\nOriginal two",
                    }
                ]
            ),
            FakeResponse({"lyrics": "Romanized one\nRomanized two"}),
        ]
        service = LyricsService()

        service._load_lyrics("Rick Astley - Never Gonna Give You Up (Official Video)", 0)

        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)
        self.assertEqual(
            get.call_args_list[0].kwargs["params"],
            {"q": "Rick Astley Never Gonna Give You Up"},
        )
        self.assertEqual(
            get.call_args_list[1].kwargs["params"],
            {
                "artist": "Rick Astley",
                "song": "Never Gonna Give You Up",
                "translate": "true",
                "romanize": "true",
                "language": "en",
            },
        )
        self.assertEqual(
            service.current_lyrics,
            [(1.0, "Romanized one"), (4.0, "Romanized two")],
        )
        self.assertEqual(service.lyrics_source, "Lyrica")

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.requests.get")
    def test_lrclib_effort_stops_after_first_lookup(self, get, resolve_track):
        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return [{"syncedLyrics": "[00:01.00] Line", "plainLyrics": "Line"}]

        get.return_value = FakeResponse()
        service = LyricsService(lyrics_effort="LRCLIB")

        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        get.assert_called_once()
        self.assertEqual(service.lyrics_source, "LRCLIB")

    @patch("services.lyrics_service.romanize_lyrics")
    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.requests.get")
    def test_lyrica_effort_does_not_run_gemini(
        self, get, resolve_track, romanize
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse(
                [{"syncedLyrics": "[00:01.00] 日本語", "plainLyrics": "日本語"}]
            ),
            FakeResponse({"lyrics": "Lyrica output"}),
        ]
        service = LyricsService(lyrics_effort="LYRICA")

        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        self.assertEqual(get.call_count, 2)
        romanize.assert_not_called()
        self.assertEqual(service.lyrics_source, "Lyrica")

    @patch("services.lyrics_service.GEMINI_API_KEY", "test-key")
    @patch("services.lyrics_service.genai")
    def test_romanize_lyrics_trusts_non_latin_gemini_output(self, mock_genai):
        mock_client = MagicMock()
        mock_genai.Client.return_value = mock_client
        mock_response = MagicMock()
        mock_response.text = "Konnichiwa | Hello\nSekai | World"
        mock_client.models.generate_content.return_value = mock_response

        result = romanize_lyrics("こんにちは\n世界")

        self.assertEqual(result, "Konnichiwa | Hello\nSekai | World")
        call_kwargs = mock_client.models.generate_content.call_args
        self.assertIn("romanized lyrics | English translation", call_kwargs.kwargs["contents"])

    @patch("services.lyrics_service.settings.GEMINI_API_KEY", "test-key")
    @patch("services.lyrics_service.genai.Client")
    @patch("services.lyrics_service.log_gemini_usage")
    def test_incognito_romanization_skips_usage_logging(
        self, mock_log_usage, mock_client_cls
    ):
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_response = MagicMock()
        mock_response.text = "Romanized | English"
        mock_response.usage_metadata = MagicMock()
        mock_client.models.generate_content.return_value = mock_response

        result = romanize_lyrics("こんにちは", record_usage=False)

        self.assertEqual(result, "Romanized | English")
        mock_log_usage.assert_not_called()

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.GEMINI_API_KEY", "test-key")
    @patch("services.lyrics_service.genai")
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_displays_gemini_output_even_with_non_latin_characters(
        self, get, mock_genai, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        service = LyricsService(lyrics_effort="GEMINI")

        mock_client = MagicMock()
        mock_genai.Client.return_value = mock_client

        def fake_get(_url, **kwargs):
            if kwargs["params"].get("q"):
                return FakeResponse(
                    [
                        {
                            "syncedLyrics": "[00:01.00] 正しさとは\n[00:04.00] 愚かさとは",
                            "plainLyrics": "正しさとは\n愚かさとは",
                        }
                    ]
                )

            self.assertEqual(service.lyrics_source, "LRCLIB")
            self.assertEqual(service.current_lyrics[0][1], "正しさとは")
            self.assertEqual(kwargs["timeout"], 30)
            return FakeResponse({"lyrics": "Lyrica line one\nLyrica line two"})

        def fake_generate_content(**kwargs):
            self.assertEqual(service.lyrics_source, "Lyrica")
            self.assertEqual(service.current_lyrics[0][1], "Lyrica line one")
            mock_response = MagicMock()
            mock_response.text = (
                "Tadashisa to wa | What is righteousness?\n"
                "Orokasa to wa | What is foolishness?"
            )
            return mock_response

        get.side_effect = fake_get
        mock_client.models.generate_content.side_effect = fake_generate_content
        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        call_kwargs = mock_client.models.generate_content.call_args
        prompt_text = call_kwargs.kwargs["contents"]
        self.assertIn("正しさとは\n愚かさとは", prompt_text)
        self.assertEqual(
            service.current_lyrics,
            [
                (1.0, "Tadashisa to wa | What is righteousness?"),
                (4.0, "Orokasa to wa | What is foolishness?"),
            ],
        )
        self.assertEqual(service.lyrics_source, "Gemini")
        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.GEMINI_API_KEY", None)
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_falls_back_to_lyrica_when_gemini_is_unavailable(
        self, get, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse([{"plainLyrics": "正しさとは", "syncedLyrics": "[00:01.00] 正しさとは"}]),
            FakeResponse({"lyrics": "正しさとは"}),
        ]
        service = LyricsService()

        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        self.assertEqual(service.current_lyrics, [(1.0, "正しさとは")])
        self.assertEqual(service.lyrics_source, "Lyrica")
        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.GEMINI_API_KEY", "test-key")
    @patch("services.lyrics_service.genai")
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_falls_back_to_lyrica_after_gemini_error(
        self, get, mock_genai, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        mock_client = MagicMock()
        mock_genai.Client.return_value = mock_client
        mock_client.models.generate_content.side_effect = Exception("Gemini API error")

        get.side_effect = [
            FakeResponse(
                [
                    {
                        "plainLyrics": "正しさとは",
                        "syncedLyrics": "[00:01.00] 正しさとは",
                    }
                ]
            ),
            FakeResponse({"lyrics": "Lyrica fallback line"}),
        ]
        service = LyricsService(lyrics_effort="GEMINI")

        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        self.assertEqual(service.current_lyrics, [(1.0, "Lyrica fallback line")])
        self.assertEqual(service.lyrics_source, "Lyrica")
        mock_client.models.generate_content.assert_called_once()
        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.GEMINI_API_KEY", None)
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_falls_back_to_lrclib_when_lyrica_has_no_result(
        self, get, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse(
                [
                    {
                        "plainLyrics": "正しさとは",
                        "syncedLyrics": "[00:01.00] 正しさとは",
                    }
                ]
            ),
            FakeResponse({"status": "error", "lyrics": ""}),
        ]
        service = LyricsService()

        service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        self.assertEqual(service.current_lyrics, [(1.0, "正しさとは")])
        self.assertEqual(service.lyrics_source, "LRCLIB")
        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)

    @patch("services.lyrics_service.resolve_track", return_value=("Rick Astley", "Never Gonna Give You Up"))
    @patch("services.lyrics_service.LASTFM_KEY", "test-key")
    @patch("services.lyrics_service.GEMINI_API_KEY", None)
    @patch("services.lyrics_service.requests.get")
    def test_load_lyrics_is_empty_when_all_providers_fail(self, get, resolve_track):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse([]),
            FakeResponse({"status": "error", "lyrics": ""}),
        ]
        service = LyricsService()
        with patch("services.lyrics_service.YTMusic") as ytmusic_cls:
            ytmusic_cls.return_value.search.return_value = []
            service._load_lyrics("Rick Astley - Never Gonna Give You Up", 0)

        self.assertEqual(service.current_lyrics, [])
        self.assertIsNone(service.lyrics_source)
        resolve_track.assert_called_once_with("Rick Astley - Never Gonna Give You Up", ANY)

    @patch(
        "services.lyrics_service.LyricsService._resolve_artist_and_track",
        return_value=("Artist", "Track"),
    )
    @patch("services.lyrics_service.requests.get")
    @patch("services.lyrics_service.YTMusic")
    @patch("services.lyrics_service.romanize_lyrics")
    def test_ytmusic_fallback_feeds_gemini_when_lrclib_has_no_lyrics(
        self, romanize, ytmusic_cls, get, resolve_track
    ):
        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        get.side_effect = [
            FakeResponse([]),
            FakeResponse({"status": "error", "lyrics": ""}),
        ]
        ytmusic = ytmusic_cls.return_value
        ytmusic.search.return_value = [{"videoId": "yt-video-id"}]
        ytmusic.get_watch_playlist.return_value = {"lyrics": "lyrics-browse-id"}
        ytmusic.get_lyrics.return_value = {"lyrics": "日本語の歌詞\n二行目"}
        romanize.return_value = "Nihongo no kashi | Japanese lyrics\nNigyome | Second line"
        service = LyricsService(lyrics_effort="GEMINI")

        with patch("services.lyrics_service.get_lyrics_cache", return_value=None):
            service._load_lyrics("Artist - Track", 0)

        ytmusic.search.assert_called_once_with(
            "Artist - Track", filter="songs", limit=5
        )
        ytmusic.get_watch_playlist.assert_called_once_with(
            videoId="yt-video-id", limit=1
        )
        ytmusic.get_lyrics.assert_called_once_with("lyrics-browse-id")
        romanize.assert_called_once_with(
            "日本語の歌詞\n二行目", record_usage=True
        )
        self.assertEqual(
            service.current_lyrics,
            [
                (None, "Nihongo no kashi | Japanese lyrics"),
                (None, "Nigyome | Second line"),
            ],
        )
        self.assertEqual(service.lyrics_source, "Gemini")


if __name__ == "__main__":
    unittest.main()
