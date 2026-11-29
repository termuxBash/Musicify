import sys
import signal
from flask import Flask, redirect, request, url_for, Response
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
def create_app():
    setup_logging()
    app = Flask(__name__)
    Compress(app)
    app.config['song_queue'] = deque()
    app.config['current_song'] = None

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

    @app.route("/favicon.svg")
    def favicon():
        svg = open(app.static_folder + "/music-note.svg").read()
        svg = svg.replace("#b9f", "#6be")
        return Response(svg, mimetype="image/svg+xml")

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