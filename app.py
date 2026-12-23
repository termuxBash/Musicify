import sys
import signal
from flask import Flask, redirect, request, url_for, Response, render_template
from flask_compress import Compress

from core.bose_routes import bose_control_bp
from core.stats import stats_bp
from core.bose_worker import BoseSoundTouchWorker
from core.playback_controller import PlaybackController
from core.stream_manager import QueuePlayer
from core import settings
from core.logging_config import setup_logging

from apps.local.routes import local_bp
from apps.yt.routes import youtube_bp
from apps.radio.routes import initialize_radio_playback, radio_bp

from collections import deque
from services.ffmpeg_service import FFmpegService
from services.lyrics_service import LyricsService

ICON_ATTRIBUTES = {
    "checkmark": {
        "viewBox": "0 0 24 24",
        "fill": "none",
        "stroke": "#2b5",
        "stroke-width": "2.5",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
    },
    "delete": {"viewBox": "0 -1 28 33"},
    "favicon": {"width": "800", "height": "800", "viewBox": "0 0 800 800"},
    "folder": {"viewBox": "0 0 48 48"},
    "forward-fast-solid-full": {"viewBox": "0 0 20 20"},
    "lyric-blank": {"viewBox": "0 0 32 32"},
    "music-note": {"viewBox": "0 0 32 32", "fill": "#b9f"},
    "power-off-solid-full": {"viewBox": "0 0 20 20"},
    "queue": {
        "viewBox": "0 0 24 24",
        "fill": "none",
        "stroke": "white",
        "stroke-width": "2",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
    },
    "radio": {"viewBox": "0 0 64 64", "stroke-width": "3"},
    "repeat-solid-full": {"viewBox": "0 0 20 20", "fill": "#fff"},
    "speaker": {"viewBox": "0 0 48 48"},
    "spinner": {"viewBox": "0 0 24 24", "fill": "none"},
}


def create_app():
    setup_logging()
    app = Flask(__name__)
    Compress(app)
    app.config['song_queue'] = deque()
    app.config['current_song'] = None

    @app.context_processor
    def inject_seasonal_theme():
        theme = settings.get_active_theme()
        theme_svg_url = None
        if theme:
            theme_svg_url = (
                url_for("icon_asset", icon_name="favicon")
                if theme["svg"] == "favicon.svg"
                else url_for("static", filename=f"themes/{theme['svg']}")
            )
        return {
            "seasonal_theme": theme,
            "seasonal_theme_svg_url": theme_svg_url,
            "youtube_api_prefix": url_for("youtube.index").rstrip("/"),
        }

    # Instantiate services
    app.lyrics_service = LyricsService(enabled=settings.DEFAULT_LYRICS_ENABLED)
    app.last_known_title = None
    app.incogni_mode = settings.DEFAULT_INCOGNI_MODE

    app.player = QueuePlayer(
        ffmpeg_service=FFmpegService(),
        autoplay_enabled=settings.DEFAULT_AUTOPLAY_ENABLED,
        flask_app=app,
        bose_worker=BoseSoundTouchWorker(
            ip_address=settings.BOSE_IP
        )
    )
    app.player.incogni_mode = app.incogni_mode

    app.player.start()
    app.playback = PlaybackController(app.player)

    @app.route("/")
    def index():
        destination = url_for("youtube.index")
        if request.query_string:
            destination = f"{destination}?{request.query_string.decode('latin-1')}"
        return redirect(destination)

    def render_icon(icon_name, overrides=None):
        attributes = ICON_ATTRIBUTES.get(icon_name)
        if attributes is None:
            return "", 404
        attributes = {**attributes, **(overrides or {})}
        return Response(
            render_template(
                "icons/document.svg",
                icon_template=f"icons/{icon_name}.svg",
                attributes=attributes,
            ),
            mimetype="image/svg+xml",
        )

    @app.route("/icons/<icon_name>.svg")
    def icon_asset(icon_name):
        return render_icon(icon_name)

    @app.route("/favicon.svg")
    def favicon():
        return render_icon("music-note", {"fill": "#6be"})

    app.register_blueprint(bose_control_bp)
    app.register_blueprint(local_bp, url_prefix='/local')
    app.register_blueprint(youtube_bp, url_prefix='/youtube')
    app.register_blueprint(radio_bp, url_prefix='/radio')
    app.register_blueprint(stats_bp)
    initialize_radio_playback(app)
    return app

if __name__ == "__main__":
    app = create_app()

    # Graceful teardown hook on SIGINT / Ctrl+C
    def handle_sigint(signum, frame):
        print("\nShutting down cleanly... Stopping active FFmpeg pipelines.")
        try:
            # Tell your player loop to terminate and join threads
            if hasattr(app, 'player'):
                app.player.stop() 
        except Exception as e:
            print(f"Error during player thread stop: {e}")
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_sigint)
    signal.signal(signal.SIGTERM, handle_sigint)
    print("Music Link: http://127.0.0.1:8000/")
    app.run(host=settings.APP_HOST, port=settings.APP_PORT, debug=False, use_reloader=False)